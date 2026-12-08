"""GitHub Check Run creation based on STIS simulation risk scores."""

from __future__ import annotations

import logging
from typing import Any

import httpx

try:
    from githubkit import GitHub, TokenAuthStrategy
except ImportError:  # pragma: no cover - fallback to httpx when githubkit missing
    GitHub = None  # type: ignore[assignment]
    TokenAuthStrategy = None  # type: ignore[assignment]

from stis.config import get_settings
from stis.simulate.report import SimulationReport, format_report_markdown

logger = logging.getLogger(__name__)

_RISK_TO_CONCLUSION: dict[str, str] = {
    "CRITICAL": "failure",
    "HIGH": "neutral",
    "MEDIUM": "success",
    "LOW": "success",
}


def map_risk_to_conclusion(overall_risk: str) -> str:
    """Map STIS risk tier (LOW/MEDIUM/HIGH/CRITICAL) to GitHub Check Run conclusion."""
    return _RISK_TO_CONCLUSION.get((overall_risk or "LOW").upper(), "success")


def create_check_run(
    owner: str,
    repo: str,
    head_sha: str,
    report: SimulationReport,
    token: str | None = None,
    github_client: Any | None = None,
) -> dict[str, Any]:
    """Create a GitHub Check Run named 'STIS Impact Simulation' for a commit SHA.

    Args:
        owner: Repository owner/organization.
        repo: Repository name.
        head_sha: Commit SHA on the PR branch.
        report: Completed SimulationReport.
        token: Optional GitHub installation/access token.
        github_client: Optional pre-configured githubkit client.

    Returns:
        Check Run payload or GitHub API response dictionary.
    """
    risk = (report.overall_risk or "LOW").upper()
    conclusion = map_risk_to_conclusion(risk)
    title = f"STIS Risk: {risk} — {report.target_file or 'Change Simulation'}"
    summary = format_report_markdown(report)[:65000]

    payload: dict[str, Any] = {
        "name": "STIS Impact Simulation",
        "head_sha": head_sha,
        "status": "completed",
        "conclusion": conclusion,
        "output": {
            "title": title,
            "summary": summary,
        },
    }

    if github_client is not None:
        try:
            resp = github_client.rest.checks.create(owner, repo, data=payload)
            parsed = getattr(resp, "parsed_data", None)
            if parsed is not None and hasattr(parsed, "model_dump"):
                return parsed.model_dump()
            return payload
        except Exception as exc:
            logger.error("Failed to create check run via githubkit client: %s", exc)
            return payload

    auth_token = token or get_settings().GITHUB_TOKEN
    if not auth_token:
        logger.warning(
            "No GitHub token configured; returning dry-run Check Run payload for %s/%s@%s.",
            owner,
            repo,
            head_sha,
        )
        return payload

    if GitHub is not None and TokenAuthStrategy is not None:
        try:
            gh = GitHub(TokenAuthStrategy(auth_token))
            resp = gh.rest.checks.create(owner, repo, data=payload)
            parsed = getattr(resp, "parsed_data", None)
            if parsed is not None and hasattr(parsed, "model_dump"):
                return parsed.model_dump()
        except Exception as exc:
            logger.warning("githubkit check run call failed (%s); falling back to httpx.", exc)

    try:
        response = httpx.post(
            f"https://api.github.com/repos/{owner}/{repo}/check-runs",
            headers={
                "Authorization": f"Bearer {auth_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json=payload,
            timeout=15.0,
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        logger.error("Failed to POST GitHub check run for %s/%s: %s", owner, repo, exc)
        return payload
