"""FastAPI GitHub App webhook receiver for PR impact simulations.

Note:
    Automatic incremental graph ingestion on ``push`` events is intentionally disabled
    until a persistent ``last_ingested_sha`` watermark is implemented (re-running
    ``GitIngestor`` without a watermark would double-count commit and co-change
    weights). Run ``stis ingest`` manually to refresh the graph.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request

try:
    from githubkit import GitHub, TokenAuthStrategy
    from githubkit.webhooks import verify as githubkit_verify
except ImportError:  # pragma: no cover - optional in lightweight test environments
    GitHub = None  # type: ignore[assignment]
    TokenAuthStrategy = None  # type: ignore[assignment]
    githubkit_verify = None  # type: ignore[assignment]

from stis.config import get_settings
from stis.graph.client import Neo4jClient
from stis.llm.gemini_client import GeminiClient
from stis.github_app.check_run import create_check_run
from stis.github_app.pr_comment import format_pr_comment
from stis.simulate.report import build_report

logger = logging.getLogger(__name__)

app = FastAPI(
    title="STIS GitHub App Webhook",
    version="0.1.0",
    description="Socio-Technical Impact Simulator webhook receiver.",
)


def verify_github_signature(
    payload: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 HMAC-SHA256 webhook signature."""
    if not secret:
        return True
    if not signature_header:
        return False

    if githubkit_verify is not None:
        try:
            return bool(githubkit_verify(secret, payload, signature_header))
        except Exception:
            pass

    if not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _post_pr_comment(
    owner: str,
    repo: str,
    pr_number: int,
    body: str,
    token: str,
) -> None:
    """Post a markdown comment on a GitHub Pull Request."""
    if not token:
        logger.warning(
            "GITHUB_TOKEN not set; skipping PR comment post for %s/%s#%d.",
            owner,
            repo,
            pr_number,
        )
        return

    if GitHub is not None and TokenAuthStrategy is not None:
        try:
            gh = GitHub(TokenAuthStrategy(token))
            gh.rest.issues.create_comment(owner, repo, pr_number, body=body)
            return
        except Exception as exc:
            logger.warning("githubkit comment failed (%s); falling back to httpx.", exc)

    try:
        response = httpx.post(
            f"https://api.github.com/repos/{owner}/{repo}/issues/{pr_number}/comments",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={"body": body},
            timeout=15.0,
        )
        response.raise_for_status()
    except Exception as exc:
        logger.error(
            "Failed to post PR comment on %s/%s#%d: %s",
            owner,
            repo,
            pr_number,
            exc,
        )


def _fetch_pr_changed_files(
    owner: str,
    repo: str,
    pr_number: int,
    token: str,
) -> list[str]:
    """Fetch changed file paths for a Pull Request from the GitHub REST API."""
    if not token:
        return []
    try:
        response = httpx.get(
            f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}/files",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            params={"per_page": 100},
            timeout=15.0,
        )
        response.raise_for_status()
        items = response.json()
        return [
            str(item["filename"]).replace("\\", "/").lstrip("./")
            for item in items
            if isinstance(item, dict) and item.get("filename")
        ]
    except Exception as exc:
        logger.warning(
            "Failed to fetch PR files for %s/%s#%d: %s",
            owner,
            repo,
            pr_number,
            exc,
        )
        return []


@app.get("/health")
async def health() -> dict[str, str]:
    """Return service health status."""
    return {"status": "ok", "service": "stis"}


@app.post("/webhook")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(default="", alias="X-GitHub-Event"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
) -> dict[str, Any]:
    """Receive and verify GitHub App webhooks for pull_request events.

    Push-triggered auto-ingest is disabled; run ``stis ingest`` manually instead.
    """
    settings = get_settings()
    raw_body = await request.body()

    if settings.GITHUB_WEBHOOK_SECRET and not verify_github_signature(
        raw_body, x_hub_signature_256, settings.GITHUB_WEBHOOK_SECRET
    ):
        raise HTTPException(status_code=401, detail="Invalid X-Hub-Signature-256 signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}") from exc

    repo_info = payload.get("repository") or {}
    full_name = str(repo_info.get("full_name") or "")
    owner_obj = repo_info.get("owner") or {}
    owner = str(owner_obj.get("login") or (full_name.split("/")[0] if "/" in full_name else ""))
    repo_name = str(repo_info.get("name") or (full_name.split("/")[1] if "/" in full_name else ""))

    if x_github_event == "pull_request":
        action = str(payload.get("action") or "")
        if action not in ("opened", "synchronize"):
            return {"status": "ignored", "reason": f"pull_request action={action}"}

        pr = payload.get("pull_request") or {}
        pr_number = int(pr.get("number") or payload.get("number") or 0)
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        pr_title = str(pr.get("title") or f"PR #{pr_number}")
        sender = str((payload.get("sender") or {}).get("login") or "stis-bot")

        changed_files = list(payload.get("changed_files_paths") or [])
        if not changed_files and owner and repo_name and pr_number:
            changed_files = await asyncio.to_thread(
                _fetch_pr_changed_files,
                owner,
                repo_name,
                pr_number,
                settings.GITHUB_TOKEN,
            )

        target_file = changed_files[0] if changed_files else ""
        if not target_file:
            return {"status": "skipped", "reason": "No changed files resolved for PR"}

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
                logger.warning("GeminiClient unavailable during webhook: %s", exc)

        try:
            question = (
                f"PR #{pr_number}: {pr_title} "
                f"(changed files: {', '.join(changed_files[:10])})"
            )
            report = await asyncio.to_thread(
                build_report,
                graph_client,
                gemini_client,
                target_file,
                question,
            )
        finally:
            graph_client.close()

        comment_md = format_pr_comment(report, triggered_by=sender)
        await asyncio.to_thread(
            _post_pr_comment,
            owner,
            repo_name,
            pr_number,
            comment_md,
            settings.GITHUB_TOKEN,
        )
        check_result = await asyncio.to_thread(
            create_check_run,
            owner,
            repo_name,
            head_sha,
            report,
            settings.GITHUB_TOKEN,
        )
        return {
            "status": "processed",
            "event": "pull_request",
            "pr_number": pr_number,
            "overall_risk": report.overall_risk,
            "conclusion": check_result.get("conclusion"),
        }

    if x_github_event == "push":
        # Auto-ingest on push is disabled until last_ingested_sha tracking is implemented.
        logger.info(
            "Ignoring push event for %s/%s: automatic incremental ingest is disabled; run 'stis ingest' manually.",
            owner,
            repo_name,
        )
        return {
            "status": "ignored",
            "event": "push",
            "reason": (
                "Automatic incremental ingest on push is disabled (requires manual `stis ingest`)."
            ),
        }

    return {"status": "ignored", "event": x_github_event}
