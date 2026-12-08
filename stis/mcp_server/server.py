"""Model Context Protocol (MCP) stdio server for STIS."""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # pragma: no cover - optional when mcp SDK not installed
    FastMCP = None  # type: ignore[misc,assignment]

from stis.config import get_settings
from stis.graph import queries
from stis.graph.client import Neo4jClient
from stis.llm.gemini_client import GeminiClient
from stis.simulate.human_impact import run_human_impact
from stis.simulate.report import build_report, format_report_markdown, normalize_target_path

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
logger = logging.getLogger(__name__)

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "if",
        "i",
        "we",
        "to",
        "in",
        "on",
        "of",
        "for",
        "and",
        "or",
        "refactor",
        "change",
        "modify",
        "update",
        "delete",
        "remove",
        "what",
        "breaks",
        "impact",
    }
)


def resolve_target(
    graph_client: Neo4jClient,
    target_or_question: str,
) -> tuple[str, str | None]:
    """Resolve a file path or natural-language symbol query to ``(file_path, symbol)`` for MCP."""
    cleaned = target_or_question.strip().strip("`\"'")
    if "/" in cleaned or "\\" in cleaned or re.search(r"\.(py|ts|tsx|js|jsx)$", cleaned):
        return normalize_target_path(cleaned), None

    tokens = [
        tok
        for tok in re.findall(r"[A-Za-z0-9_./-]+", cleaned)
        if tok.lower() not in _STOPWORDS and len(tok) > 1
    ]
    if not tokens:
        return cleaned, None

    try:
        q_res, p_res = queries.resolve_target_file(tokens)
        rows = graph_client.run_query(q_res, p_res)
        if rows and rows[0].get("file_path"):
            return str(rows[0]["file_path"]), rows[0].get("symbol")
    except Exception as exc:
        logger.debug("Target resolution query failed for %r: %s", target_or_question, exc)

    return cleaned, None


class _FallbackMCP:
    """Minimal fallback decorator container when the mcp package is not installed."""

    def __init__(self, name: str) -> None:
        self.name = name

    def tool(self) -> Any:
        def decorator(fn: Any) -> Any:
            return fn

        return decorator

    def run(self, transport: str = "stdio") -> None:
        raise ImportError(
            "The 'mcp' package is required to run the STIS MCP server. "
            "Install it with `pip install mcp`."
        )


mcp = FastMCP("stis") if FastMCP is not None else _FallbackMCP("stis")


def _create_clients() -> tuple[Neo4jClient, GeminiClient | None]:
    """Instantiate Neo4jClient and optional GeminiClient from environment settings."""
    settings = get_settings()
    graph_client = Neo4jClient(
        uri=settings.NEO4J_URI,
        user=settings.NEO4J_USER,
        password=settings.NEO4J_PASSWORD,
        database=settings.NEO4J_DATABASE,
    )
    gemini_client: GeminiClient | None = None
    if settings.GEMINI_API_KEY:
        try:
            gemini_client = GeminiClient(
                api_key=settings.GEMINI_API_KEY,
                model=settings.gemini_models,
            )
        except Exception as exc:
            logger.warning("Failed to initialize GeminiClient: %s", exc)
    return graph_client, gemini_client


@mcp.tool()
def simulate_impact(repo: str, target: str, question: str) -> str:
    """Run a full 3-ring socio-technical impact simulation and return markdown.

    Args:
        repo: Repository identifier or path context for the simulation.
        target: Target file path or symbol (e.g. ``payments/processor.py`` or ``PaymentProcessor``).
        question: Natural-language description of the proposed change or question.
    """
    graph_client, gemini_client = _create_clients()
    try:
        resolved_file, resolved_symbol = resolve_target(graph_client, target)
        full_question = f"[{repo}] {question}" if repo else question
        report = build_report(
            graph_client=graph_client,
            gemini_client=gemini_client,
            target_file=resolved_file,
            user_question=full_question,
            target_symbol=resolved_symbol,
        )
        return format_report_markdown(report)
    except Exception as exc:
        logger.error("simulate_impact failed for %s (%s): %s", repo, target, exc)
        return f"Error running STIS impact simulation for `{target}`: {exc}"
    finally:
        graph_client.close()


@mcp.tool()
def find_expert(repo: str, file_path: str) -> str:
    """Return ranked domain experts and signal breakdowns for a repository file.

    Args:
        repo: Repository identifier or path context.
        file_path: Repository-relative file path.
    """
    graph_client, _ = _create_clients()
    try:
        normalized = file_path.replace("\\", "/").lstrip("./")
        human = run_human_impact(graph_client, [normalized])
        if not human.experts:
            return f"No recorded experts found in `{repo}` for `{normalized}`."

        lines = [
            f"### Ranked Experts for `{normalized}` ({repo})",
            "",
            "| Rank | Handle | Team | Score | Commits | Reviews | Incidents | Owning Team |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for idx, exp in enumerate(human.experts, start=1):
            lines.append(
                f"| {idx} | `@{exp.github_handle}` | {exp.team or '-'} | "
                f"{exp.expertise_score:.1f} | {exp.signals.get('authorship_count', 0)} | "
                f"{exp.signals.get('review_count', 0)} | {exp.signals.get('incident_count', 0)} | "
                f"{'Yes' if exp.is_on_owning_team else 'No'} |"
            )
        if human.team_load_warnings:
            lines.append("")
            lines.append("**Warnings:**")
            for warn in human.team_load_warnings:
                lines.append(f"- {warn}")
        return "\n".join(lines)
    except Exception as exc:
        logger.error("find_expert failed for %s (%s): %s", repo, file_path, exc)
        return f"Error finding experts for `{file_path}`: {exc}"
    finally:
        graph_client.close()


@mcp.tool()
def get_team_load(repo: str, team: str) -> str:
    """Return current on-call assignment, member count, and open P1 issue load for a team.

    Args:
        repo: Repository identifier or path context.
        team: Team name or slug (e.g. ``payments-core``).
    """
    graph_client, _ = _create_clients()
    try:
        q_team, p_team = queries.find_team_load_by_name(team)
        rows = graph_client.run_query(q_team, p_team)
        if not rows:
            return f"Team `{team}` was not found in the STIS graph for `{repo}`."

        row = rows[0]
        open_p1 = int(row.get("open_p1_count") or 0)
        on_call = str(row.get("on_call") or "unassigned")
        members = int(row.get("member_count") or 0)
        status = "CRITICAL" if open_p1 >= 3 else ("ELEVATED" if open_p1 >= 1 else "HEALTHY")
        return (
            f"### Team Load: `{row.get('team_name', team)}` ({repo})\n"
            f"- **Load Status:** {status}\n"
            f"- **Open P1 Issues:** {open_p1}\n"
            f"- **Current On-Call:** {on_call}\n"
            f"- **Indexed Members:** {members}\n"
        )
    except Exception as exc:
        logger.error("get_team_load failed for %s (%s): %s", repo, team, exc)
        return f"Error querying team load for `{team}`: {exc}"
    finally:
        graph_client.close()


def main() -> None:
    """Run the STIS MCP server over stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
