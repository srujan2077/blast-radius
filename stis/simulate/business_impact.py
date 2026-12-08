"""Ring 3 simulation: structured business process lookup and Gemini fallback inference."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from stis.graph import queries
from stis.graph.client import Neo4jClient

if TYPE_CHECKING:
    from stis.llm.gemini_client import GeminiClient

logger = logging.getLogger(__name__)

_RISK_ORDER: dict[str, int] = {
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "CRITICAL": 4,
}


@dataclass
class BusinessProcess:
    """A business process potentially impacted by code changes."""

    name: str
    risk_level: str = "MEDIUM"
    rationale: str = ""
    owner_team: str = ""


@dataclass
class BusinessImpactResult:
    """Result of Ring 3 business process and risk analysis."""

    processes: list[BusinessProcess] = field(default_factory=list)
    overall_risk: str = "LOW"
    rationale: str = ""


def _max_risk(levels: list[str]) -> str:
    """Return the highest risk level among valid levels."""
    best = "LOW"
    best_rank = 1
    for lvl in levels:
        norm = lvl.strip().upper()
        rank = _RISK_ORDER.get(norm, 0)
        if rank > best_rank:
            best = norm
            best_rank = rank
    return best


def _heuristic_fallback(
    affected_files: list[str],
    issues: list[dict[str, Any]],
) -> BusinessImpactResult:
    """Derive deterministic business risk when neither graph processes nor Gemini respond."""
    processes: list[BusinessProcess] = []
    joined = " ".join(affected_files).lower()

    if any(k in joined for k in ("payment", "checkout", "charge", "stripe")):
        processes.append(
            BusinessProcess(
                name="Payment Processing & Checkout",
                risk_level="HIGH",
                rationale="Changes touch payment-critical modules.",
            )
        )
    if any(k in joined for k in ("billing", "invoice", "settlement", "refund")):
        processes.append(
            BusinessProcess(
                name="Billing & Merchant Settlement",
                risk_level="HIGH",
                rationale="Changes touch billing, refund, or settlement pipelines.",
            )
        )
    if any(k in joined for k in ("auth", "login", "token", "permission")):
        processes.append(
            BusinessProcess(
                name="Authentication & Access Control",
                risk_level="HIGH",
                rationale="Changes affect identity or authorization components.",
            )
        )

    open_p1s = [
        i
        for i in issues
        if str(i.get("state", "")).lower() == "open"
        and str(i.get("priority", "")).upper() in ("P0", "P1")
    ]
    if open_p1s and not processes:
        processes.append(
            BusinessProcess(
                name="Active Incident Remediation Surface",
                risk_level="HIGH",
                rationale=f"Affected files are referenced by {len(open_p1s)} open P0/P1 issue(s).",
            )
        )

    if not processes:
        return BusinessImpactResult(
            processes=[],
            overall_risk="LOW",
            rationale="No explicit BusinessProcess nodes or high-severity issue indicators found.",
        )

    overall = _max_risk([p.risk_level for p in processes])
    if open_p1s and overall == "HIGH":
        overall = "CRITICAL"
    return BusinessImpactResult(
        processes=processes,
        overall_risk=overall,
        rationale="Inferred deterministically from affected module domains and linked open issues.",
    )


def run_business_impact(
    graph_client: Neo4jClient,
    affected_files: list[str],
    gemini_client: GeminiClient | None = None,
) -> BusinessImpactResult:
    """Determine Ring 3 business impact from BusinessProcess nodes or LLM issue inference.

    Args:
        graph_client: Active Neo4jClient instance.
        affected_files: Affected repository file paths from Ring 1.
        gemini_client: Optional GeminiClient for fallback business inference.

    Returns:
        BusinessImpactResult describing impacted processes, overall risk, and rationale.
    """
    if not affected_files:
        return BusinessImpactResult(
            processes=[],
            overall_risk="LOW",
            rationale="No affected files provided for business impact simulation.",
        )

    try:
        q_bp, p_bp = queries.find_business_processes(affected_files)
        bp_rows = graph_client.run_query(q_bp, p_bp)
    except Exception as exc:
        logger.error("Failed to query business processes: %s", exc)
        bp_rows = []

    if bp_rows:
        processes: list[BusinessProcess] = []
        for row in bp_rows:
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            risk = str(row.get("criticality") or "MEDIUM").upper()
            if risk not in _RISK_ORDER:
                risk = "MEDIUM"
            linked = row.get("linked_files") or []
            desc = str(row.get("description") or "")
            rationale = (
                f"{desc} (Linked files: {', '.join(linked)})".strip()
                if desc
                else f"Linked via graph to {', '.join(linked)}"
            )
            processes.append(
                BusinessProcess(
                    name=name,
                    risk_level=risk,
                    rationale=rationale,
                    owner_team=str(row.get("owner_team") or ""),
                )
            )
        overall = _max_risk([p.risk_level for p in processes])
        return BusinessImpactResult(
            processes=processes,
            overall_risk=overall,
            rationale="Derived directly from BusinessProcess graph relationships.",
        )

    try:
        q_iss, p_iss = queries.find_issues_for_files(affected_files)
        issues = graph_client.run_query(q_iss, p_iss)
    except Exception as exc:
        logger.warning("Failed to fetch issues for business inference: %s", exc)
        issues = []

    if gemini_client is not None and (issues or affected_files):
        try:
            inferred = gemini_client.infer_business_processes(affected_files, issues)
            raw_procs = inferred.get("processes") or []
            inferred_procs = [
                BusinessProcess(
                    name=str(p.get("name", "Unnamed Process")),
                    risk_level=str(p.get("risk_level", "MEDIUM")).upper(),
                    rationale=str(p.get("rationale", "")),
                )
                for p in raw_procs
                if isinstance(p, dict)
            ]
            overall = str(inferred.get("overall_risk", "")).upper()
            if overall not in _RISK_ORDER:
                overall = _max_risk([p.risk_level for p in inferred_procs]) if inferred_procs else "LOW"
            rationale = (
                "Inferred by Gemini from affected files and linked issue history."
                if inferred_procs
                else "Gemini inferred minimal business impact from available context."
            )
            return BusinessImpactResult(
                processes=inferred_procs,
                overall_risk=overall,
                rationale=rationale,
            )
        except Exception as exc:
            logger.warning(
                "Gemini business process inference failed (%s); using heuristic fallback.",
                exc,
            )

    return _heuristic_fallback(affected_files, issues)
