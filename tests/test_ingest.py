"""Unit tests for Git, GitHub, and AST ingestion modules."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

import git

from stis.ingest.ast_ingest import ASTIngestor
from stis.ingest.git_ingest import GitIngestor
from stis.ingest.github_ingest import (
    GitHubIngestor,
    _extract_file_references,
    _infer_priority,
)


class _RecordingGraphClient:
    """Mock Neo4jClient recording all executed Cypher statements and parameters."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run_query(
        self,
        query: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        self.calls.append((query, params or {}))
        return []

    async def arun_query(
        self,
        query: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        return self.run_query(query, params)


def _commit_file(
    repo: git.Repo,
    root: Path,
    rel_paths: dict[str, str],
    message: str,
    name: str,
    email: str,
) -> None:
    """Write files and create a commit in a temporary test repository."""
    for rel, content in rel_paths.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    repo.index.add(list(rel_paths.keys()))
    actor = git.Actor(name, email)
    repo.index.commit(message, author=actor, committer=actor)


def test_git_ingest_on_temp_repo_handles_cochanges_blame_and_deletions(
    tmp_path: Path,
) -> None:
    """Run GitIngestor on a real temporary Git repo and inspect emitted graph mutations."""
    repo = git.Repo.init(tmp_path, initial_branch="main")

    _commit_file(
        repo,
        tmp_path,
        {
            "payments/processor.py": "def charge():\n    return True\n",
            "payments/refund.py": "def refund():\n    return True\n",
            "obsolete.py": "x = 1\n",
        },
        "initial commit",
        "Alice Chen",
        "alice-chen@example.com",
    )

    _commit_file(
        repo,
        tmp_path,
        {
            "payments/processor.py": "def charge():\n    return True\n\ndef void():\n    return False\n",
            "payments/refund.py": "def refund():\n    return True\n# updated\n",
        },
        "co-change payments and refund 2",
        "Marcus Reed",
        "marcus-reed@example.com",
    )

    _commit_file(
        repo,
        tmp_path,
        {
            "payments/processor.py": "def charge():\n    return True\n\ndef void():\n    return False\n# v3\n",
            "payments/refund.py": "def refund():\n    return True\n# updated v3\n",
        },
        "co-change payments and refund 3",
        "Marcus Reed",
        "marcus-reed@example.com",
    )

    (tmp_path / "obsolete.py").unlink()
    repo.index.remove(["obsolete.py"])
    repo.index.commit(
        "remove obsolete file",
        author=git.Actor("Alice Chen", "alice-chen@example.com"),
        committer=git.Actor("Alice Chen", "alice-chen@example.com"),
    )

    client = _RecordingGraphClient()
    ingestor = GitIngestor(tmp_path, client)  # type: ignore[arg-type]
    stats = ingestor.ingest_history(months=12)

    assert stats["commits"] == 4
    assert stats["authors"] == 2
    assert stats["co_changes"] == 1
    assert stats["expertise_edges"] >= 2

    co_change_calls = [
        p for q, p in client.calls if "CO_CHANGED_WITH" in q
    ]
    assert len(co_change_calls) == 1
    assert co_change_calls[0]["file_a"] == "payments/processor.py"
    assert co_change_calls[0]["file_b"] == "payments/refund.py"
    assert co_change_calls[0]["weight"] == 3

    authorship_calls = [
        p for q, p in client.calls if "EXPERTISE_IN" in q and p.get("source") == "authorship"
    ]
    assert any(p["person_handle"] == "alice-chen" for p in authorship_calls)
    assert any(p["person_handle"] == "marcus-reed" for p in authorship_calls)


def test_github_ingest_helpers() -> None:
    """Verify file reference extraction regex and priority label inference."""
    refs = _extract_file_references(
        "Checkout fails inside `payments/processor.py` and src/api/routes.ts during retry"
    )
    assert "payments/processor.py" in refs
    assert "src/api/routes.ts" in refs
    assert _infer_priority(["bug", "P1"]) == "P1"
    assert _infer_priority(["critical", "outage"]) == "P0"
    assert _infer_priority(["enhancement"]) == "P3"


def test_github_ingest_with_fake_client() -> None:
    """Verify async GitHubIngestor processes PRs, reviews, issues, teams, and CODEOWNERS."""

    class _FakeResp:
        def __init__(self, parsed_data: Any) -> None:
            self.parsed_data = parsed_data

    class _FakePulls:
        async def async_list(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp(
                [
                    {
                        "number": 42,
                        "title": "Refactor PaymentProcessor",
                        "body": "Updates charge flow",
                        "state": "closed",
                        "user": {"login": "alice-chen"},
                        "created_at": "2026-11-01T10:00:00Z",
                    }
                ]
            )

        async def async_list_files(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp([{"filename": "payments/processor.py", "additions": 10, "deletions": 2}])

        async def async_list_reviews(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp([{"user": {"login": "marcus-reed"}, "state": "APPROVED", "submitted_at": "2026-11-01T12:00:00Z"}])

    class _FakeIssues:
        async def async_list_for_repo(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp(
                [
                    {
                        "id": "iss-1",
                        "number": 7,
                        "title": "Latency spike in payments/processor.py",
                        "body": "Triggered during capture",
                        "state": "open",
                        "labels": [{"name": "P1"}],
                    }
                ]
            )

    class _FakeTeams:
        async def async_list(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp([{"slug": "payments-core", "name": "payments-core"}])

        async def async_list_members_in_org(self, *args: Any, **kwargs: Any) -> _FakeResp:
            return _FakeResp([{"login": "alice-chen"}])

    class _FakeRepos:
        async def async_get_content(self, *args: Any, **kwargs: Any) -> _FakeResp:
            encoded = base64.b64encode(b"/payments/ @acme/payments-core\n").decode("utf-8")
            return _FakeResp({"content": encoded})

    class _FakeRest:
        pulls = _FakePulls()
        issues = _FakeIssues()
        teams = _FakeTeams()
        repos = _FakeRepos()

    class _FakeGitHub:
        rest = _FakeRest()

    client = _RecordingGraphClient()
    ingestor = GitHubIngestor(neo4j_client=client, github_client=_FakeGitHub())  # type: ignore[arg-type]
    stats = asyncio.run(ingestor.ingest("acme", "shop"))

    assert stats["prs"] == 1
    assert stats["issues"] == 1
    assert stats["teams"] == 1
    assert stats["codeowner_rules"] == 1


def test_ast_import_path_resolution() -> None:
    """Verify ASTIngestor resolves Python dotted and TypeScript relative imports."""
    known = {
        "payments/processor.py",
        "payments/refund.py",
        "web/checkout.tsx",
        "web/utils/money.ts",
    }
    assert (
        ASTIngestor._resolve_import_path("payments/refund.py", "payments.processor", known)
        == "payments/processor.py"
    )
    assert (
        ASTIngestor._resolve_import_path("web/checkout.tsx", "./utils/money", known)
        == "web/utils/money.ts"
    )


def test_ast_ingestor_respects_gitignore_and_skip_dirs(tmp_path: Path) -> None:
    """Verify ASTIngestor skips .gitignore matches and standard build/cache directories."""
    (tmp_path / ".gitignore").write_text("generated/\n*.ignored.py\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (tmp_path / "src" / "skip.ignored.py").write_text("def nope():\n    return 0\n", encoding="utf-8")
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "auto.py").write_text("def auto():\n    return 0\n", encoding="utf-8")
    (tmp_path / ".pytest_cache").mkdir()
    (tmp_path / ".pytest_cache" / "cached.py").write_text("def cached():\n    return 0\n", encoding="utf-8")

    client = _RecordingGraphClient()
    stats = ASTIngestor(tmp_path, client).ingest_all()  # type: ignore[arg-type]
    assert stats["files"] == 1
    assert stats["functions"] == 1
    upserted_files = [
        p["path"] for q, p in client.calls if "MERGE (f:File" in q and "path" in p
    ]
    assert upserted_files == ["src/app.py"]
