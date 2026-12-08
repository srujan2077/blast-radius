"""Phase 2 smoke test: verify Git + AST ingestion on the generated demo repository."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from demo.seed_demo_repo import _remove_readonly, seed_demo_repo
from stis.config import get_settings
from stis.graph.client import Neo4jClient
from stis.ingest.ast_ingest import ASTIngestor
from stis.ingest.git_ingest import GitIngestor


def _scalar_count(client: Neo4jClient, cypher: str) -> int:
    """Execute a count query returning alias ``n`` and return it as an int."""
    rows = client.run_query(cypher)
    if not rows:
        return 0
    return int(rows[0].get("n", 0))


def main() -> int:
    """Seed the demo repo into a temp dir, ingest Git + AST, and verify Neo4j counts."""
    settings = get_settings()
    tmp_dir = Path(tempfile.mkdtemp(prefix="stis-smoke-ingest-"))
    client: Neo4jClient | None = None

    try:
        repo_path = seed_demo_repo(output_dir=tmp_dir)
        print(f"Seeded temp demo repo: {repo_path}")

        client = Neo4jClient(
            uri=settings.NEO4J_URI,
            user=settings.NEO4J_USER,
            password=settings.NEO4J_PASSWORD,
            database=settings.NEO4J_DATABASE,
        )
        client.clear_database()
        client.init_schema()

        git_stats = GitIngestor(repo_path, client).ingest_history(months=12)
        print(f"GitIngestor stats: {git_stats}")

        ast_stats = ASTIngestor(repo_path, client).ingest_all()
        print(f"ASTIngestor stats: {ast_stats}")

        counts = {
            "File": _scalar_count(client, "MATCH (n:File) RETURN count(n) AS n"),
            "Function": _scalar_count(client, "MATCH (n:Function) RETURN count(n) AS n"),
            "CALLS": _scalar_count(client, "MATCH ()-[r:CALLS]->() RETURN count(r) AS n"),
            "CO_CHANGED_WITH": _scalar_count(
                client, "MATCH ()-[r:CO_CHANGED_WITH]->() RETURN count(r) AS n"
            ),
            "IMPORTS": _scalar_count(client, "MATCH ()-[r:IMPORTS]->() RETURN count(r) AS n"),
            "Person": _scalar_count(client, "MATCH (n:Person) RETURN count(n) AS n"),
        }

        for label, count in counts.items():
            print(f"{label}: {count}")

        if counts["File"] > 0 and counts["CO_CHANGED_WITH"] > 0:
            print("INGEST SMOKE OK")
            return 0

        print("INGEST SMOKE FAILED: expected File > 0 and CO_CHANGED_WITH > 0", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, onerror=_remove_readonly)


if __name__ == "__main__":
    sys.exit(main())
