"""Ring 1 simulation: code dependency and co-change graph traversal."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from stis.graph import queries
from stis.graph.client import Neo4jClient

logger = logging.getLogger(__name__)

_TEST_MARKERS = ("/tests/", "tests/", "test_", "_test.", ".spec.", ".test.")
_SERVICE_MARKERS = (
    "api/",
    "routes",
    "worker",
    "service",
    "server",
    "handler",
    "consumer",
    "entrypoint",
    "app.",
    "main.",
)


@dataclass
class CodeImpactResult:
    """Result of Ring 1 code impact traversal."""

    affected_files: list[str] = field(default_factory=list)
    affected_functions: list[str] = field(default_factory=list)
    affected_tests: list[str] = field(default_factory=list)
    downstream_services: list[str] = field(default_factory=list)
    target_file: str = ""
    target_symbol: str | None = None


def _is_test_file(path: str) -> bool:
    """Return True if a normalized file path represents a test file."""
    lowered = path.lower()
    return any(marker in lowered for marker in _TEST_MARKERS)


def _is_service_entrypoint(path: str) -> bool:
    """Return True if a file path appears to be an API/worker/service entrypoint."""
    if _is_test_file(path):
        return False
    lowered = path.lower()
    return any(marker in lowered for marker in _SERVICE_MARKERS)


def run_code_impact(
    graph_client: Neo4jClient,
    target_file: str,
    target_symbol: str | None = None,
    max_depth: int = 3,
) -> CodeImpactResult:
    """Traverse CALLS, IMPORTS, and CO_CHANGED_WITH edges to compute Ring 1 impact.

    Args:
        graph_client: Active Neo4jClient instance.
        target_file: Repository-relative path of the file being changed.
        target_symbol: Optional function or class symbol name being changed.
        max_depth: Maximum graph traversal depth (default 3, clamped 1-10).

    Returns:
        CodeImpactResult populated with affected files, functions, tests, and services.
    """
    normalized_target = target_file.replace("\\", "/").lstrip("./")
    query, params = queries.find_code_impact(normalized_target, max_depth=max_depth)

    try:
        rows = graph_client.run_query(query, params)
    except Exception as exc:
        logger.error("Code impact query failed for %s: %s", normalized_target, exc)
        rows = []

    raw_files: set[str] = {normalized_target} if normalized_target else set()
    raw_functions: set[str] = set()

    for row in rows:
        for path in row.get("affected_files") or []:
            if path:
                raw_files.add(str(path))
        for fn_name in row.get("affected_functions") or []:
            if fn_name:
                raw_functions.add(str(fn_name))

    if target_symbol:
        raw_functions.add(target_symbol)

    sorted_files = sorted(raw_files)
    affected_tests = [p for p in sorted_files if _is_test_file(p)]
    downstream_services = [p for p in sorted_files if _is_service_entrypoint(p)]

    return CodeImpactResult(
        affected_files=sorted_files,
        affected_functions=sorted(raw_functions),
        affected_tests=affected_tests,
        downstream_services=downstream_services,
        target_file=normalized_target,
        target_symbol=target_symbol,
    )
