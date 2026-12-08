"""Neo4j database client for STIS (neo4j driver 6.x)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, LiteralString, cast

from neo4j import Driver, GraphDatabase, basic_auth
from neo4j.exceptions import Neo4jError

from stis.graph.schema import SCHEMA_CONSTRAINTS

logger = logging.getLogger(__name__)


class Neo4jClient:
    """Wrapper around the official Neo4j 6.x Python driver."""

    def __init__(
        self,
        uri: str = "bolt://localhost:7687",
        user: str = "neo4j",
        password: str = "password",
        database: str = "neo4j",
        driver: Driver | None = None,
    ) -> None:
        """Initialize the Neo4j database connection.

        Args:
            uri: Bolt URI for Neo4j (e.g. ``bolt://localhost:7687``).
            user: Username for authentication.
            password: Password for authentication.
            database: Target Neo4j database name.
            driver: Optional pre-configured driver instance (useful for testing).
        """
        self.uri = uri
        self.database = database
        if driver is not None:
            self._driver = driver
        else:
            auth = basic_auth(user, password) if (user or password) else None
            self._driver = GraphDatabase.driver(uri, auth=auth)

    def __enter__(self) -> Neo4jClient:
        """Support context manager entry."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Close the driver cleanly on context exit."""
        self.close()

    def close(self) -> None:
        """Close the underlying Neo4j driver."""
        if self._driver is not None:
            try:
                self._driver.close()
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.warning("Failed to close Neo4j driver cleanly: %s", exc)

    def verify_connectivity(self) -> str:
        """Verify Bolt connectivity and return the Neo4j server version/agent string."""
        self._driver.verify_connectivity()
        info = self._driver.get_server_info()
        return str(getattr(info, "agent", "unknown"))

    def _open_session(self) -> Any:
        """Open a Neo4j session configured for the target database."""
        if self.database:
            return self._driver.session(database=self.database)
        return self._driver.session()

    def run_query(
        self,
        query: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a Cypher query synchronously and return records as dictionaries."""
        parameters = params or {}
        try:
            with self._open_session() as session:
                result = session.run(cast(LiteralString, query), parameters)
                if hasattr(result, "data"):
                    return result.data()
                return [dict(record) for record in result]
        except Neo4jError as exc:
            logger.error("Cypher query failed: %s | query=%s", exc, query.strip())
            raise
        except Exception as exc:
            logger.error("Unexpected database error: %s", exc)
            raise

    async def arun_query(
        self,
        query: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a Cypher query asynchronously via a worker thread."""
        return await asyncio.to_thread(self.run_query, query, params)

    def init_schema(self) -> None:
        """Create uniqueness constraints and indexes using Neo4j 5+ DDL with Memgraph fallback."""
        for label, prop in SCHEMA_CONSTRAINTS:
            constraint_name = f"stis_uniq_{label.lower()}_{prop}"
            stmt = (
                f"CREATE CONSTRAINT {constraint_name} IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE"
            )
            try:
                self.run_query(stmt)
            except Exception:
                self.run_query(
                    f"CREATE CONSTRAINT ON (n:{label}) ASSERT n.{prop} IS UNIQUE"
                )

        extra_indexes = [
            ("File", "is_test"),
            ("Function", "file_path"),
            ("Class", "file_path"),
            ("Issue", "state"),
        ]
        for label, prop in extra_indexes:
            idx_name = f"stis_idx_{label.lower()}_{prop}"
            stmt = (
                f"CREATE INDEX {idx_name} IF NOT EXISTS "
                f"FOR (n:{label}) ON (n.{prop})"
            )
            try:
                self.run_query(stmt)
            except Exception:
                self.run_query(f"CREATE INDEX ON :{label}({prop})")

    def clear_database(self) -> None:
        """Delete all nodes and relationships from the database (for testing)."""
        self.run_query("MATCH (n) DETACH DELETE n")
