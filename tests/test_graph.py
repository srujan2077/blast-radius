"""Unit tests for STIS graph schema, Cypher query builders, and Neo4jClient."""

from __future__ import annotations

from typing import Any

import pytest

from stis.graph import queries, schema
from stis.graph.client import Neo4jClient


class _FakeSession:
    """In-memory mock Neo4j/Memgraph session recording executed queries."""

    def __init__(self, fail_on_if_not_exists: bool = False) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.fail_on_if_not_exists = fail_on_if_not_exists

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        return None

    def run(self, query: str, parameters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if self.fail_on_if_not_exists and "IF NOT EXISTS" in query:
            raise RuntimeError("Syntax error near IF NOT EXISTS (Memgraph simulation)")
        self.executed.append((query, parameters or {}))
        return [{"ok": True}]


class _FakeDriver:
    """In-memory mock Bolt driver returning a shared fake session."""

    def __init__(self, fail_on_if_not_exists: bool = False) -> None:
        self.session_obj = _FakeSession(fail_on_if_not_exists=fail_on_if_not_exists)
        self.closed = False

    def session(self, **kwargs: Any) -> _FakeSession:
        return self.session_obj

    def close(self) -> None:
        self.closed = True


def test_schema_constants_and_properties() -> None:
    """Verify all required node types, edge types, and property schemas exist."""
    assert schema.NODE_TYPES == [
        "File",
        "Function",
        "Class",
        "Person",
        "Team",
        "Issue",
        "BusinessProcess",
        "Incident",
        "PR",
    ]
    assert schema.EDGE_TYPES == [
        "CALLS",
        "IMPORTS",
        "AUTHORED",
        "REVIEWED",
        "CO_CHANGED_WITH",
        "EXPERTISE_IN",
        "MEMBER_OF",
        "OWNS",
        "REFERENCES",
        "POWERS",
        "RESOLVED",
        "AFFECTED",
        "MODIFIES",
    ]
    assert "github_handle" in schema.NODE_PROPERTIES["Person"]
    assert "availability_status" in schema.NODE_PROPERTIES["Person"]
    assert "path" in schema.NODE_PROPERTIES["File"]


def test_query_builders_return_parameterized_cypher() -> None:
    """Verify query builder signatures, canonical ordering, and parameter validation."""
    q_file, p_file = queries.upsert_file("./payments\\processor.py", "python", "2026-01-01")
    assert "MERGE (f:File {path: $path})" in q_file
    assert p_file["path"] == "payments/processor.py"
    assert p_file["is_test"] is False

    q_person, p_person = queries.upsert_person("alice-chen", "alice@acme.dev", "payments-core")
    assert "MERGE (p:Person {github_handle: $handle})" in q_person
    assert p_person["team"] == "payments-core"

    q_co, p_co = queries.link_co_changed("payments/refund.py", "payments/processor.py", 3)
    assert "CO_CHANGED_WITH" in q_co
    assert p_co["file_a"] == "payments/processor.py"
    assert p_co["file_b"] == "payments/refund.py"
    assert p_co["weight"] == 3

    q_exp, p_exp = queries.link_expertise("alice-chen", "payments/processor.py", 85.5, "authorship")
    assert "EXPERTISE_IN" in q_exp
    assert p_exp["source"] == "authorship"

    with pytest.raises(ValueError, match="Invalid expertise source"):
        queries.link_expertise("alice-chen", "payments/processor.py", 10.0, "unknown")

    q_impact_default, _ = queries.find_code_impact("payments/processor.py")
    assert "*1..3" in q_impact_default
    assert "LIMIT 500" in q_impact_default
    assert "coalesce(rel.weight, 0) >= 3" in q_impact_default

    q_impact, p_impact = queries.find_code_impact("payments/processor.py", max_depth=99)
    assert "*1..10" in q_impact
    assert p_impact["start_file"] == "payments/processor.py"


def test_neo4j_client_schema_init_and_memgraph_fallback() -> None:
    """Verify Neo4jClient initializes schema, falls back for Memgraph, and clears DB."""
    neo4j_driver = _FakeDriver(fail_on_if_not_exists=False)
    client = Neo4jClient(driver=neo4j_driver)
    client.init_schema()
    executed_sql = "\n".join(sql for sql, _ in neo4j_driver.session_obj.executed)
    assert "stis_uniq_file_path" in executed_sql
    assert "stis_uniq_person_github_handle" in executed_sql
    assert "stis_uniq_issue_id" in executed_sql

    client.clear_database()
    assert neo4j_driver.session_obj.executed[-1][0] == "MATCH (n) DETACH DELETE n"
    client.close()
    assert neo4j_driver.closed is True

    memgraph_driver = _FakeDriver(fail_on_if_not_exists=True)
    mg_client = Neo4jClient(driver=memgraph_driver)
    mg_client.init_schema()
    mg_sql = "\n".join(sql for sql, _ in memgraph_driver.session_obj.executed)
    assert "CREATE CONSTRAINT ON (n:File) ASSERT n.path IS UNIQUE" in mg_sql
