"""Ring 2 simulation: human expertise ranking and team operational load."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from stis.graph import queries
from stis.graph.client import Neo4jClient

logger = logging.getLogger(__name__)


@dataclass
class Expert:
    """Ranked domain expert for the impacted codebase surface."""

    github_handle: str
    email: str = ""
    team: str = ""
    expertise_score: float = 0.0
    signals: dict[str, int] = field(
        default_factory=lambda: {
            "authorship_count": 0,
            "review_count": 0,
            "incident_count": 0,
        }
    )
    is_on_owning_team: bool = False
    availability_status: str = "available"


@dataclass
class Team:
    """Engineering team owning or contributing to impacted files."""

    name: str
    open_p1_count: int = 0
    on_call: str = ""
    member_count: int = 0


@dataclass
class HumanImpactResult:
    """Result of Ring 2 human and organizational impact analysis."""

    experts: list[Expert] = field(default_factory=list)
    owning_teams: list[Team] = field(default_factory=list)
    team_load_warnings: list[str] = field(default_factory=list)


def run_human_impact(
    graph_client: Neo4jClient,
    affected_files: list[str],
) -> HumanImpactResult:
    """Identify domain experts, owning teams, and team load warnings for affected files.

    Args:
        graph_client: Active Neo4jClient instance.
        affected_files: List of affected repository-relative file paths.

    Returns:
        HumanImpactResult with ranked experts, owning teams, and bandwidth warnings.
    """
    if not affected_files:
        return HumanImpactResult()

    experts: list[Expert] = []
    owning_teams: list[Team] = []
    warnings: list[str] = []

    try:
        q_exp, p_exp = queries.find_experts_for_files(affected_files)
        expert_rows = graph_client.run_query(q_exp, p_exp)
    except Exception as exc:
        logger.error("Failed to query experts: %s", exc)
        expert_rows = []

    for row in expert_rows:
        handle = str(row.get("github_handle") or "").strip()
        if not handle:
            continue
        experts.append(
            Expert(
                github_handle=handle,
                email=str(row.get("email") or ""),
                team=str(row.get("team") or ""),
                expertise_score=round(float(row.get("expertise_score") or 0.0), 2),
                signals={
                    "authorship_count": int(row.get("authorship_count") or 0),
                    "review_count": int(row.get("review_count") or 0),
                    "incident_count": int(row.get("incident_count") or 0),
                },
                is_on_owning_team=bool(row.get("is_on_owning_team", False)),
                availability_status=str(row.get("availability_status") or "available"),
            )
        )

    try:
        q_team, p_team = queries.find_team_load(affected_files)
        team_rows = graph_client.run_query(q_team, p_team)
    except Exception as exc:
        logger.error("Failed to query team load: %s", exc)
        team_rows = []

    for row in team_rows:
        name = str(row.get("team_name") or "").strip()
        if not name:
            continue
        team_obj = Team(
            name=name,
            open_p1_count=int(row.get("open_p1_count") or 0),
            on_call=str(row.get("on_call") or ""),
            member_count=int(row.get("member_count") or 0),
        )
        owning_teams.append(team_obj)
        if team_obj.open_p1_count >= 2:
            warnings.append(
                f"Team '{team_obj.name}' has {team_obj.open_p1_count} open P1 issues; "
                "review bandwidth is constrained."
            )
        elif team_obj.open_p1_count == 1:
            warnings.append(
                f"Team '{team_obj.name}' currently has 1 open P1 issue."
            )

    if len(experts) == 1:
        warnings.append(
            f"Single-expert bus factor: only '{experts[0].github_handle}' has recorded "
            "expertise across the affected files."
        )
    elif not experts:
        warnings.append(
            "No historical experts found in the graph for the affected files."
        )

    for expert in experts[:3]:
        if expert.availability_status.lower() not in ("available", "active", ""):
            warnings.append(
                f"Top expert '{expert.github_handle}' is marked '{expert.availability_status}'."
            )

    return HumanImpactResult(
        experts=experts,
        owning_teams=owning_teams,
        team_load_warnings=warnings,
    )
