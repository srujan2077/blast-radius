"""Phase 1 smoke test: verify Neo4j Bolt connection, schema DDL, and File CRUD."""

from __future__ import annotations

import sys
import traceback

from stis.config import get_settings
from stis.graph.client import Neo4jClient


def main() -> int:
    """Run the Neo4j graph client smoke test."""
    settings = get_settings()
    print(f"NEO4J_URI={settings.NEO4J_URI}")
    print(f"NEO4J_USER={settings.NEO4J_USER}")
    print(f"NEO4J_PASSWORD_NON_EMPTY={bool(settings.NEO4J_PASSWORD)}")

    client: Neo4jClient | None = None
    try:
        client = Neo4jClient(
            uri=settings.NEO4J_URI,
            user=settings.NEO4J_USER,
            password=settings.NEO4J_PASSWORD,
            database=settings.NEO4J_DATABASE,
        )
        server_agent = client.verify_connectivity()
        print(f"Neo4j server version: {server_agent}")

        client.init_schema()
        print("Schema initialized successfully.")

        client.run_query(
            """
            MERGE (f:File {path: $path})
            SET f.language = 'python', f.last_modified = '2026-12-05T00:00:00Z', f.is_test = false
            RETURN f
            """,
            {"path": "__smoke_test__.py"},
        )
        read_back = client.run_query(
            "MATCH (f:File {path: $path}) RETURN f.path AS path, f.language AS language",
            {"path": "__smoke_test__.py"},
        )
        print(f"Read back File node: {read_back}")
        if not read_back or read_back[0].get("path") != "__smoke_test__.py":
            raise RuntimeError(f"Expected __smoke_test__.py back from Neo4j, got: {read_back}")

        client.run_query(
            "MATCH (f:File {path: $path}) DETACH DELETE f",
            {"path": "__smoke_test__.py"},
        )
        client.close()
        client = None
        print("GRAPH SMOKE OK")
        return 0
    except Exception:
        traceback.print_exc()
        if client is not None:
            client.close()
        return 1


if __name__ == "__main__":
    sys.exit(main())
