"""SimulationReport assembly and GitHub-flavored markdown formatting."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from stis.graph import queries
from stis.graph.client import Neo4jClient
from stis.simulate.business_impact import BusinessImpactResult, run_business_impact
from stis.simulate.code_impact import CodeImpactResult, run_code_impact
from stis.simulate.human_impact import HumanImpactResult, run_human_impact

if TYPE_CHECKING:
    from stis.llm.gemini_client import GeminiClient

logger = logging.getLogger(__name__)

_RISK_EMOJI: dict[str, str] = {
    "LOW": "🟢",
    "MEDIUM": "🟡",
    "HIGH": "🟠",
    "CRITICAL": "🔴",
}


@dataclass
class SimulationReport:
    """Complete socio-technical impact simulation report."""

    executive_summary: str
    code_blast_radius: str
    human_blast_radius: str
    business_blast_radius: str
    stakeholder_checklist: list[dict[str, str]] = field(default_factory=list)
    recommended_action: str = ""
    overall_risk: str = "LOW"
    target_file: str = ""
    user_question: str = ""
    code_impact: CodeImpactResult | None = None
    human_impact: HumanImpactResult | None = None
    business_impact: BusinessImpactResult | None = None


def _build_fallback_checklist(human_impact: HumanImpactResult) -> list[dict[str, str]]:
    """Build a deterministic stakeholder checklist strictly from discovered experts."""
    checklist: list[dict[str, str]] = []
    for idx, expert in enumerate(human_impact.experts[:5]):
        urgency = "IMMEDIATE" if idx == 0 else ("BEFORE_MERGE" if idx < 3 else "FYI")
        reason = (
            f"Expertise score {expert.expertise_score:.1f} "
            f"(commits={expert.signals.get('authorship_count', 0)}, "
            f"reviews={expert.signals.get('review_count', 0)}, "
            f"incidents={expert.signals.get('incident_count', 0)})"
        )
        if expert.is_on_owning_team and expert.team:
            reason += f" on owning team {expert.team}"
        checklist.append(
            {
                "person": expert.github_handle,
                "reason": reason,
                "urgency": urgency,
            }
        )
    return checklist


def _build_deterministic_report(
    target_file: str,
    user_question: str,
    code_impact: CodeImpactResult,
    human_impact: HumanImpactResult,
    business_impact: BusinessImpactResult,
) -> SimulationReport:
    """Construct a complete SimulationReport when Gemini is skipped or fails."""
    checklist = _build_fallback_checklist(human_impact)
    top_experts = ", ".join(e.github_handle for e in human_impact.experts[:3]) or "none found"
    tests_str = ", ".join(code_impact.affected_tests) or "none detected"
    services_str = ", ".join(code_impact.downstream_services) or "none detected"
    proc_str = (
        "; ".join(f"{p.name} ({p.risk_level})" for p in business_impact.processes)
        or "no explicit business processes mapped"
    )

    executive_summary = (
        f"Changing `{target_file}` affects {len(code_impact.affected_files)} file(s), "
        f"{len(code_impact.affected_tests)} test suite(s), and carries "
        f"{business_impact.overall_risk} overall business risk. "
        f"Primary experts: {top_experts}."
    )
    code_blast = (
        f"Affected files ({len(code_impact.affected_files)}): "
        f"{', '.join(code_impact.affected_files) or target_file}. "
        f"Affected functions ({len(code_impact.affected_functions)}): "
        f"{', '.join(code_impact.affected_functions[:12]) or 'none indexed'}. "
        f"Downstream services: {services_str}. Affected tests: {tests_str}."
    )
    warnings_str = " | ".join(human_impact.team_load_warnings) or "No team load warnings."
    teams_str = (
        ", ".join(f"{t.name} (P1s={t.open_p1_count})" for t in human_impact.owning_teams)
        or "none mapped"
    )
    human_blast = (
        f"Ranked experts: {top_experts}. Involved teams: {teams_str}. {warnings_str}"
    )
    business_blast = (
        f"Overall risk: {business_impact.overall_risk}. "
        f"Impacted processes: {proc_str}. Rationale: {business_impact.rationale}"
    )
    recommended_action = (
        f"Run targeted tests ({tests_str}) and obtain review from {top_experts} "
        f"before merging changes to `{target_file}`."
    )

    return SimulationReport(
        executive_summary=executive_summary,
        code_blast_radius=code_blast,
        human_blast_radius=human_blast,
        business_blast_radius=business_blast,
        stakeholder_checklist=checklist,
        recommended_action=recommended_action,
        overall_risk=business_impact.overall_risk,
        target_file=target_file,
        user_question=user_question,
        code_impact=code_impact,
        human_impact=human_impact,
        business_impact=business_impact,
    )


def _fetch_unstructured_context(
    graph_client: Neo4jClient,
    affected_files: list[str],
) -> list[dict[str, Any]]:
    """Fetch issue titles and PR descriptions linked to affected files."""
    if not affected_files:
        return []
    context: list[dict[str, Any]] = []
    try:
        q_i, p_i = queries.find_issues_for_files(affected_files)
        for row in graph_client.run_query(q_i, p_i):
            context.append({"type": "issue", **row})
    except Exception as exc:
        logger.debug("Skipping issue context fetch: %s", exc)

    try:
        q_pr, p_pr = queries.find_prs_for_files(affected_files)
        for row in graph_client.run_query(q_pr, p_pr):
            context.append({"type": "pr", **row})
    except Exception as exc:
        logger.debug("Skipping PR context fetch: %s", exc)
    return context


def normalize_target_path(target_file: str) -> str:
    """Normalize an exact repository-relative file path for graph lookup."""
    return target_file.strip().strip("`\"'").replace("\\", "/").lstrip("./")


def build_report(
    graph_client: Neo4jClient,
    gemini_client: GeminiClient | None,
    target_file: str,
    user_question: str,
    target_symbol: str | None = None,
    max_depth: int = 3,
) -> SimulationReport:
    """Orchestrate Ring 1, Ring 2, Ring 3, and Gemini synthesis into a SimulationReport.

    Args:
        graph_client: Active Neo4jClient instance.
        gemini_client: Optional GeminiClient instance for natural-language synthesis.
        target_file: Repository-relative path to simulate changing.
        user_question: Natural-language question or change description.
        target_symbol: Optional function or class symbol name.
        max_depth: Traversal depth for Ring 1 graph search.

    Returns:
        Populated SimulationReport dataclass.
    """
    code_impact = run_code_impact(
        graph_client,
        target_file=target_file,
        target_symbol=target_symbol,
        max_depth=max_depth,
    )
    human_impact = run_human_impact(graph_client, code_impact.affected_files)
    business_impact = run_business_impact(
        graph_client,
        code_impact.affected_files,
        gemini_client=gemini_client,
    )

    if gemini_client is None:
        return _build_deterministic_report(
            target_file=code_impact.target_file,
            user_question=user_question,
            code_impact=code_impact,
            human_impact=human_impact,
            business_impact=business_impact,
        )

    unstructured = _fetch_unstructured_context(graph_client, code_impact.affected_files)
    try:
        raw_json = gemini_client.generate_simulation_report(
            code_impact=code_impact,
            human_impact=human_impact,
            business_impact=business_impact,
            user_question=user_question,
            unstructured_context=unstructured,
        )
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict):
            raise ValueError("Simulation report JSON must be an object.")

        allowed_handles = {e.github_handle for e in human_impact.experts}
        raw_checklist = parsed.get("stakeholder_checklist") or []
        sanitized_checklist: list[dict[str, str]] = []
        for item in raw_checklist:
            if not isinstance(item, dict):
                continue
            person = str(item.get("person") or "").strip().lstrip("@")
            if allowed_handles and person not in allowed_handles:
                continue
            sanitized_checklist.append(
                {
                    "person": person,
                    "reason": str(item.get("reason") or ""),
                    "urgency": str(item.get("urgency") or "BEFORE_MERGE").upper(),
                }
            )
        if not sanitized_checklist and human_impact.experts:
            sanitized_checklist = _build_fallback_checklist(human_impact)

        return SimulationReport(
            executive_summary=str(parsed.get("executive_summary") or ""),
            code_blast_radius=str(parsed.get("code_blast_radius") or ""),
            human_blast_radius=str(parsed.get("human_blast_radius") or ""),
            business_blast_radius=str(parsed.get("business_blast_radius") or ""),
            stakeholder_checklist=sanitized_checklist,
            recommended_action=str(parsed.get("recommended_action") or ""),
            overall_risk=business_impact.overall_risk,
            target_file=code_impact.target_file,
            user_question=user_question,
            code_impact=code_impact,
            human_impact=human_impact,
            business_impact=business_impact,
        )
    except Exception as exc:
        logger.warning(
            "Gemini simulation synthesis failed (%s); returning deterministic report.",
            exc,
        )
        return _build_deterministic_report(
            target_file=code_impact.target_file,
            user_question=user_question,
            code_impact=code_impact,
            human_impact=human_impact,
            business_impact=business_impact,
        )


def format_report_markdown(report: SimulationReport) -> str:
    """Render a SimulationReport as GitHub-flavored markdown with tables and risk badges."""
    risk = (report.overall_risk or "LOW").upper()
    emoji = _RISK_EMOJI.get(risk, "⚪")

    lines: list[str] = [
        f"## {emoji} STIS Impact Simulation Report — `{risk}` Risk",
        "",
    ]
    if report.target_file:
        lines.append(f"**Target:** `{report.target_file}`")
    if report.user_question:
        lines.append(f"**Change / Question:** {report.user_question}")
    if report.target_file or report.user_question:
        lines.append("")

    lines.extend(
        [
            "### Executive Summary",
            report.executive_summary or "_No summary available._",
            "",
            "### Ring 1: Code Blast Radius",
            report.code_blast_radius or "_No code impact details._",
            "",
            "### Ring 2: Human & Team Blast Radius",
            report.human_blast_radius or "_No human impact details._",
            "",
            "### Ring 3: Business Blast Radius",
            report.business_blast_radius or "_No business impact details._",
            "",
            "### Stakeholder Checklist",
            "",
        ]
    )

    if report.stakeholder_checklist:
        lines.extend(
            [
                "| Person | Reason | Urgency |",
                "| :--- | :--- | :--- |",
            ]
        )
        for item in report.stakeholder_checklist:
            person = str(item.get("person", "")).replace("|", "\\|")
            reason = str(item.get("reason", "")).replace("|", "\\|")
            urgency = str(item.get("urgency", "BEFORE_MERGE")).replace("|", "\\|")
            lines.append(f"| `@{person}` | {reason} | **{urgency}** |")
    else:
        lines.append("_No specific domain experts identified in the graph._")

    lines.extend(
        [
            "",
            "### Recommended Action",
            report.recommended_action or "_No recommended actions specified._",
            "",
        ]
    )
    return "\n".join(lines)
