"""Git history, blame authorship, and co-change mining ingestor."""

from __future__ import annotations

import itertools
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import git
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from stis.graph import queries
from stis.graph.client import Neo4jClient

logger = logging.getLogger(__name__)

_MIN_CO_CHANGE_COUNT = 3

_EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".md": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".json": "json",
}

_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".woff",
        ".woff2",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".pyc",
    }
)


def _detect_language(file_path: str) -> str:
    """Infer programming language from a file extension."""
    suffix = Path(file_path).suffix.lower()
    return _EXTENSION_LANGUAGE_MAP.get(suffix, "unknown")


def _extract_handle(actor: git.Actor | None) -> str:
    """Derive a clean normalized author handle from a GitPython Actor."""
    if actor is None:
        return "unknown"
    email = (actor.email or "").strip()
    if email and "@" in email:
        local = email.split("@", 1)[0]
        if "+" in local:
            local = local.split("+")[-1]
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", local).strip("-").lower()
        if cleaned:
            return cleaned
    name = (actor.name or "unknown").strip().lower()
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-") or "unknown"


class GitIngestor:
    """Ingests Git commit history, co-change pairs, and blame expertise into Neo4j."""

    def __init__(self, repo_path: str | Path, neo4j_client: Neo4jClient) -> None:
        """Initialize the Git ingestor.

        Args:
            repo_path: Local filesystem path to the Git repository.
            neo4j_client: Active Neo4jClient instance.
        """
        self.repo_path = Path(repo_path)
        self.client = neo4j_client
        try:
            self.repo = git.Repo(self.repo_path)
        except (InvalidGitRepositoryError, NoSuchPathError) as exc:
            raise ValueError(f"Invalid git repository at {self.repo_path}: {exc}") from exc

    def _collect_commit_files(self, commit: git.Commit) -> list[str]:
        """Extract changed non-deleted POSIX file paths for a commit, handling renames."""
        changed: list[str] = []
        if not commit.parents:
            for file_path in commit.stats.files.keys():
                changed.append(Path(str(file_path)).as_posix())
            return sorted(set(changed))

        try:
            diffs = commit.parents[0].diff(commit)
        except Exception as exc:
            logger.warning("Failed to diff commit %s: %s", commit.hexsha[:8], exc)
            return []

        for diff_item in diffs:
            change_type = getattr(diff_item, "change_type", "M")
            if change_type == "D":
                deleted_path = diff_item.a_path or diff_item.b_path
                logger.warning(
                    "Skipping deleted file %s in commit %s",
                    deleted_path,
                    commit.hexsha[:8],
                )
                continue
            if change_type == "R":
                old_path = diff_item.a_path
                new_path = diff_item.b_path
                logger.warning(
                    "Detected file rename %s -> %s in commit %s",
                    old_path,
                    new_path,
                    commit.hexsha[:8],
                )
                if new_path:
                    changed.append(Path(new_path).as_posix())
                continue
            target_path = diff_item.b_path or diff_item.a_path
            if target_path:
                changed.append(Path(target_path).as_posix())
        return sorted(set(changed))

    def _ingest_blame(self) -> int:
        """Compute line-level git blame percentages and update authorship expertise."""
        updated_edges = 0
        try:
            tree = self.repo.head.commit.tree
        except Exception as exc:
            logger.warning("Unable to inspect HEAD tree for blame: %s", exc)
            return 0

        for item in tree.traverse():
            if getattr(item, "type", None) != "blob":
                continue
            file_path = Path(item.path).as_posix()
            if Path(file_path).suffix.lower() in _BINARY_EXTENSIONS:
                continue
            try:
                blame_entries = self.repo.blame("HEAD", file_path)
            except (GitCommandError, UnicodeDecodeError, ValueError) as exc:
                logger.warning("Skipping git blame for %s: %s", file_path, exc)
                continue
            except Exception as exc:
                logger.warning("Unexpected blame error for %s: %s", file_path, exc)
                continue

            line_counts: Counter[str] = Counter()
            total_lines = 0
            for commit, lines in blame_entries:
                if commit is None:
                    continue
                handle = _extract_handle(commit.author)
                count = len(lines)
                line_counts[handle] += count
                total_lines += count

            if total_lines == 0:
                continue

            for handle, count in line_counts.items():
                pct = round((count / total_lines) * 100.0, 2)
                try:
                    q_person, p_person = queries.upsert_person(handle=handle)
                    self.client.run_query(q_person, p_person)
                    q_exp, p_exp = queries.link_expertise(
                        person_handle=handle,
                        file_path=file_path,
                        score=pct,
                        source="authorship",
                    )
                    self.client.run_query(q_exp, p_exp)
                    updated_edges += 1
                except Exception as exc:
                    logger.warning(
                        "Failed to store blame expertise for %s on %s: %s",
                        handle,
                        file_path,
                        exc,
                    )
        return updated_edges

    def ingest_history(self, months: int = 12) -> dict[str, int]:
        """Ingest commits, authorship, co-changes, and blame expertise from Git.

        Args:
            months: Number of months of history to mine.

        Returns:
            Dictionary summarizing ingested counts.
        """
        stats: dict[str, int] = {
            "commits": 0,
            "files": 0,
            "authors": 0,
            "co_changes": 0,
            "expertise_edges": 0,
        }
        since_dt = datetime.now(timezone.utc) - timedelta(days=max(1, months) * 30)

        try:
            commits = list(self.repo.iter_commits(since=since_dt.isoformat()))
        except (GitCommandError, ValueError) as exc:
            logger.warning("No commits found or unable to iterate git log: %s", exc)
            return stats

        seen_files: set[str] = set()
        seen_authors: set[str] = set()
        authored_counts: defaultdict[tuple[str, str], int] = defaultdict(int)
        co_change_counts: defaultdict[tuple[str, str], int] = defaultdict(int)
        file_last_modified: dict[str, str] = {}

        for commit in commits:
            stats["commits"] += 1
            handle = _extract_handle(commit.author)
            email = (commit.author.email or "").strip() if commit.author else ""
            committed_iso = commit.committed_datetime.astimezone(timezone.utc).isoformat()

            if handle not in seen_authors:
                try:
                    q_p, p_p = queries.upsert_person(handle=handle, email=email)
                    self.client.run_query(q_p, p_p)
                    seen_authors.add(handle)
                except Exception as exc:
                    logger.warning("Failed to upsert person %s: %s", handle, exc)

            changed_files = self._collect_commit_files(commit)
            for file_path in changed_files:
                seen_files.add(file_path)
                prev_ts = file_last_modified.get(file_path, "")
                if committed_iso > prev_ts:
                    file_last_modified[file_path] = committed_iso
                authored_counts[(handle, file_path)] += 1

            if 2 <= len(changed_files) <= 10:
                for file_a, file_b in itertools.combinations(sorted(changed_files), 2):
                    co_change_counts[(file_a, file_b)] += 1

        for file_path in sorted(seen_files):
            try:
                q_f, p_f = queries.upsert_file(
                    path=file_path,
                    language=_detect_language(file_path),
                    last_modified=file_last_modified.get(file_path, ""),
                )
                self.client.run_query(q_f, p_f)
            except Exception as exc:
                logger.warning("Failed to upsert file %s: %s", file_path, exc)

        for (handle, file_path), count in authored_counts.items():
            try:
                q_a, p_a = queries.link_authored(
                    person_handle=handle,
                    file_path=file_path,
                    commit_count=count,
                )
                self.client.run_query(q_a, p_a)
            except Exception as exc:
                logger.warning(
                    "Failed to link AUTHORED (%s -> %s): %s", handle, file_path, exc
                )

        for (file_a, file_b), weight in co_change_counts.items():
            if weight < _MIN_CO_CHANGE_COUNT:
                continue
            try:
                q_c, p_c = queries.link_co_changed(
                    file_a=file_a,
                    file_b=file_b,
                    weight=weight,
                )
                self.client.run_query(q_c, p_c)
                stats["co_changes"] += 1
            except Exception as exc:
                logger.warning(
                    "Failed to link CO_CHANGED_WITH (%s <-> %s): %s",
                    file_a,
                    file_b,
                    exc,
                )

        stats["files"] = len(seen_files)
        stats["authors"] = len(seen_authors)
        stats["expertise_edges"] = self._ingest_blame()
        return stats
