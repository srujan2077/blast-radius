"""Async GitHub metadata ingestor using githubkit."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, TypeVar

try:
    from githubkit import AppAuthStrategy, GitHub, TokenAuthStrategy
    from githubkit.exception import RequestFailed
except ImportError:  # pragma: no cover - optional at unit-test time
    AppAuthStrategy = None  # type: ignore[assignment]
    GitHub = None  # type: ignore[assignment]
    TokenAuthStrategy = None  # type: ignore[assignment]
    RequestFailed = Exception  # type: ignore[misc,assignment]

from stis.graph import queries
from stis.graph.client import Neo4jClient

logger = logging.getLogger(__name__)

T = TypeVar("T")

_FILE_REF_PATTERN = re.compile(
    r"(?:`|\b)((?:src|app|lib|payments|billing|api|tests|services|packages)/[A-Za-z0-9_./-]+\.(?:py|ts|tsx|js|jsx)|[A-Za-z0-9_./-]+\.(?:py|ts|tsx))(?:`|\b)"
)


def _extract_file_references(text: str) -> list[str]:
    """Extract likely source file path references from issue titles and bodies."""
    if not text:
        return []
    matches = {
        match.strip("`").replace("\\", "/").lstrip("./")
        for match in _FILE_REF_PATTERN.findall(text)
    }
    return sorted(m for m in matches if m)


def _infer_priority(labels: list[str]) -> str:
    """Infer issue priority string (P0/P1/P2/P3) from GitHub labels."""
    lowered = [lbl.lower() for lbl in labels]
    for candidate in ("p0", "critical", "sev0"):
        if any(candidate in lbl for lbl in lowered):
            return "P0"
    for candidate in ("p1", "high", "sev1", "urgent"):
        if any(candidate in lbl for lbl in lowered):
            return "P1"
    for candidate in ("p2", "medium", "sev2"):
        if any(candidate in lbl for lbl in lowered):
            return "P2"
    return "P3"


def _parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp or datetime into a UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    """Safely read an attribute from a Pydantic model or dictionary."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class GitHubIngestor:
    """Ingests PRs, reviews, issues, teams, and CODEOWNERS asynchronously via githubkit."""

    def __init__(
        self,
        neo4j_client: Neo4jClient,
        token: str | None = None,
        app_id: str | None = None,
        private_key: str | None = None,
        github_client: Any | None = None,
    ) -> None:
        """Initialize the GitHub ingestor.

        Args:
            neo4j_client: Active Neo4jClient instance.
            token: Personal access or installation token.
            app_id: Optional GitHub App ID.
            private_key: Optional GitHub App private key PEM.
            github_client: Optional pre-configured githubkit client (useful for testing).
        """
        self.neo4j = neo4j_client
        if github_client is not None:
            self.github = github_client
        else:
            if GitHub is None:
                raise ImportError(
                    "The 'githubkit' package is required for GitHub ingestion. "
                    "Install it with `pip install githubkit`."
                )
            if token:
                self.github = GitHub(TokenAuthStrategy(token))
            elif app_id and private_key:
                self.github = GitHub(AppAuthStrategy(app_id, private_key))
            else:
                self.github = GitHub()

    async def _request_with_retry(
        self,
        call: Callable[[], Awaitable[T]],
        max_retries: int = 3,
    ) -> T:
        """Execute an async GitHub request with X-RateLimit-Reset backoff on 403/429."""
        for attempt in range(max_retries + 1):
            try:
                return await call()
            except RequestFailed as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                headers = getattr(response, "headers", {}) or {}
                reset_raw = headers.get("X-RateLimit-Reset") or headers.get(
                    "x-ratelimit-reset"
                )
                remaining = headers.get("X-RateLimit-Remaining") or headers.get(
                    "x-ratelimit-remaining"
                )
                is_rate_limit = status == 429 or (
                    status == 403 and (remaining == "0" or reset_raw is not None)
                )
                if is_rate_limit and attempt < max_retries:
                    reset_ts = int(reset_raw) if reset_raw else int(time.time()) + 60
                    sleep_seconds = max(1, min(reset_ts - int(time.time()) + 1, 300))
                    logger.warning(
                        "GitHub rate limit hit (HTTP %s). Sleeping %ss before retry %d/%d.",
                        status,
                        sleep_seconds,
                        attempt + 1,
                        max_retries,
                    )
                    await asyncio.sleep(sleep_seconds)
                    continue
                raise

    async def _ingest_prs(
        self,
        owner: str,
        repo: str,
        cutoff: datetime,
    ) -> int:
        """Ingest PRs, modified files, reviews, and review expertise edges."""
        pr_count = 0
        page = 1
        while True:
            resp = await self._request_with_retry(
                lambda p=page: self.github.rest.pulls.async_list(
                    owner, repo, state="all", per_page=100, page=p
                )
            )
            prs = _attr_or_key(resp, "parsed_data", None) or []
            if not prs:
                break

            reached_older = False
            for pr in prs:
                created_dt = _parse_iso_datetime(_attr_or_key(pr, "created_at"))
                if created_dt and created_dt < cutoff:
                    reached_older = True
                    continue

                pr_number = int(_attr_or_key(pr, "number", 0))
                title = str(_attr_or_key(pr, "title", ""))
                body = str(_attr_or_key(pr, "body", "") or "")
                state = str(_attr_or_key(pr, "state", "open"))
                user = _attr_or_key(pr, "user")
                author = str(_attr_or_key(user, "login", "unknown"))
                created_str = created_dt.isoformat() if created_dt else ""

                q_pr, p_pr = queries.upsert_pr(
                    number=pr_number,
                    title=title,
                    body=body,
                    state=state,
                    author=author,
                    created_at=created_str,
                )
                await self.neo4j.arun_query(q_pr, p_pr)
                pr_count += 1

                modified_files: list[str] = []
                try:
                    files_resp = await self._request_with_retry(
                        lambda n=pr_number: self.github.rest.pulls.async_list_files(
                            owner, repo, n, per_page=100
                        )
                    )
                    pr_files = _attr_or_key(files_resp, "parsed_data", None) or []
                    for f_obj in pr_files:
                        filename = str(_attr_or_key(f_obj, "filename", ""))
                        if not filename:
                            continue
                        norm_path = filename.replace("\\", "/").lstrip("./")
                        modified_files.append(norm_path)
                        q_mod, p_mod = queries.link_pr_modifies(
                            pr_number=pr_number,
                            file_path=norm_path,
                            additions=int(_attr_or_key(f_obj, "additions", 0) or 0),
                            deletions=int(_attr_or_key(f_obj, "deletions", 0) or 0),
                        )
                        await self.neo4j.arun_query(q_mod, p_mod)
                except Exception as exc:
                    logger.warning("Failed to list files for PR #%d: %s", pr_number, exc)

                try:
                    rev_resp = await self._request_with_retry(
                        lambda n=pr_number: self.github.rest.pulls.async_list_reviews(
                            owner, repo, n, per_page=100
                        )
                    )
                    reviews = _attr_or_key(rev_resp, "parsed_data", None) or []
                    for rev in reviews:
                        rev_user = _attr_or_key(rev, "user")
                        reviewer = str(_attr_or_key(rev_user, "login", "") or "")
                        if not reviewer:
                            continue
                        rev_state = str(_attr_or_key(rev, "state", "COMMENTED"))
                        submitted_at = str(_attr_or_key(rev, "submitted_at", "") or "")
                        q_rev, p_rev = queries.link_reviewed(
                            person_handle=reviewer,
                            pr_number=pr_number,
                            state=rev_state,
                            submitted_at=submitted_at,
                        )
                        await self.neo4j.arun_query(q_rev, p_rev)

                        review_weight = 10.0 if rev_state == "APPROVED" else 5.0
                        for file_path in modified_files:
                            q_exp, p_exp = queries.link_expertise(
                                person_handle=reviewer,
                                file_path=file_path,
                                score=review_weight,
                                source="review",
                            )
                            await self.neo4j.arun_query(q_exp, p_exp)
                except Exception as exc:
                    logger.warning("Failed to list reviews for PR #%d: %s", pr_number, exc)

            if len(prs) < 100 or reached_older:
                break
            page += 1
        return pr_count

    async def _ingest_issues(self, owner: str, repo: str) -> int:
        """Ingest repository issues and link referenced file paths."""
        issue_count = 0
        page = 1
        while True:
            resp = await self._request_with_retry(
                lambda p=page: self.github.rest.issues.async_list_for_repo(
                    owner, repo, state="all", per_page=100, page=p
                )
            )
            items = _attr_or_key(resp, "parsed_data", None) or []
            if not items:
                break

            for item in items:
                if _attr_or_key(item, "pull_request") is not None:
                    continue
                number = int(_attr_or_key(item, "number", 0))
                issue_id = str(_attr_or_key(item, "id", "") or f"{owner}/{repo}#{number}")
                title = str(_attr_or_key(item, "title", ""))
                body = str(_attr_or_key(item, "body", "") or "")
                state = str(_attr_or_key(item, "state", "open"))
                raw_labels = _attr_or_key(item, "labels", None) or []
                labels = [
                    str(_attr_or_key(lbl, "name", lbl)) for lbl in raw_labels if lbl is not None
                ]
                priority = _infer_priority(labels)

                q_iss, p_iss = queries.upsert_issue(
                    issue_id=issue_id,
                    number=number,
                    title=title,
                    body=body,
                    priority=priority,
                    state=state,
                    labels=labels,
                )
                await self.neo4j.arun_query(q_iss, p_iss)
                issue_count += 1

                for ref_path in _extract_file_references(f"{title}\n{body}"):
                    q_ref, p_ref = queries.link_issue_references(
                        issue_id=issue_id,
                        file_path=ref_path,
                        context="issue_mention",
                    )
                    await self.neo4j.arun_query(q_ref, p_ref)

            if len(items) < 100:
                break
            page += 1
        return issue_count

    async def _ingest_teams(self, owner: str) -> int:
        """Ingest organization teams and MEMBER_OF relationships."""
        team_count = 0
        try:
            resp = await self._request_with_retry(
                lambda: self.github.rest.teams.async_list(owner, per_page=100)
            )
            teams = _attr_or_key(resp, "parsed_data", None) or []
        except Exception as exc:
            logger.warning("Skipping org team ingestion for %s: %s", owner, exc)
            return 0

        for team in teams:
            slug = str(_attr_or_key(team, "slug", "") or _attr_or_key(team, "name", ""))
            name = str(_attr_or_key(team, "name", slug))
            if not name:
                continue
            q_t, p_t = queries.upsert_team(name=name)
            await self.neo4j.arun_query(q_t, p_t)
            team_count += 1

            try:
                members_resp = await self._request_with_retry(
                    lambda s=slug: self.github.rest.teams.async_list_members_in_org(
                        owner, s, per_page=100
                    )
                )
                members = _attr_or_key(members_resp, "parsed_data", None) or []
                for member in members:
                    handle = str(_attr_or_key(member, "login", ""))
                    if not handle:
                        continue
                    q_p, p_p = queries.upsert_person(handle=handle, team=name)
                    await self.neo4j.arun_query(q_p, p_p)
                    q_m, p_m = queries.link_member_of(
                        person_handle=handle,
                        team_name=name,
                    )
                    await self.neo4j.arun_query(q_m, p_m)
            except Exception as exc:
                logger.warning("Failed to list members for team %s: %s", slug, exc)
        return team_count

    async def _ingest_codeowners(self, owner: str, repo: str) -> int:
        """Fetch and parse CODEOWNERS if present, linking Team OWNS edges."""
        content_text: str | None = None
        for candidate in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
            try:
                resp = await self._request_with_retry(
                    lambda c=candidate: self.github.rest.repos.async_get_content(
                        owner, repo, c
                    )
                )
                data = _attr_or_key(resp, "parsed_data", None)
                encoded = _attr_or_key(data, "content", None)
                if encoded:
                    content_text = base64.b64decode(encoded).decode("utf-8", errors="replace")
                    break
            except Exception:
                continue

        if not content_text:
            return 0

        ownership_links = 0
        for raw_line in content_text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            pattern, owners = parts[0], parts[1:]
            for raw_owner in owners:
                if not raw_owner.startswith("@"):
                    continue
                cleaned = raw_owner.lstrip("@")
                team_name = cleaned.split("/", 1)[-1] if "/" in cleaned else cleaned
                q_t, p_t = queries.upsert_team(name=team_name)
                await self.neo4j.arun_query(q_t, p_t)
                q_o, p_o = queries.link_team_owns(
                    team_name=team_name,
                    path_pattern=pattern,
                )
                await self.neo4j.arun_query(q_o, p_o)
                ownership_links += 1
        return ownership_links

    async def ingest(
        self,
        repo_owner: str,
        repo_name: str,
        months: int = 12,
    ) -> dict[str, int]:
        """Ingest PRs, issues, org teams, and CODEOWNERS for a GitHub repository.

        Args:
            repo_owner: GitHub organization or user name.
            repo_name: Repository name.
            months: History window in months for PR ingestion.

        Returns:
            Summary dictionary of ingested entity counts.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, months) * 30)
        stats: dict[str, int] = {
            "prs": 0,
            "issues": 0,
            "teams": 0,
            "codeowner_rules": 0,
        }
        try:
            stats["prs"] = await self._ingest_prs(repo_owner, repo_name, cutoff)
        except Exception as exc:
            logger.warning("PR ingestion failed for %s/%s: %s", repo_owner, repo_name, exc)

        try:
            stats["issues"] = await self._ingest_issues(repo_owner, repo_name)
        except Exception as exc:
            logger.warning("Issue ingestion failed for %s/%s: %s", repo_owner, repo_name, exc)

        stats["teams"] = await self._ingest_teams(repo_owner)
        stats["codeowner_rules"] = await self._ingest_codeowners(repo_owner, repo_name)
        return stats
