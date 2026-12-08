"""Simulate a GitHub Pull Request webhook event and print the exact PR markdown comment."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from stis.config import get_settings
from stis.github_app.pr_comment import format_pr_comment
from stis.graph.client import Neo4jClient
from stis.llm.gemini_client import GeminiClient
from stis.simulate.report import build_report, normalize_target_path

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
logging.getLogger("google_genai").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


def simulate_pr_comment(
    target_file: str = "payments/processor.py",
    pr_number: int = 101,
    pr_title: str = "Refactor PaymentProcessor.authorize error handling",
    changed_files: list[str] | None = None,
    sender: str = "alice-chen",
    offline: bool = False,
) -> str:
    """Build a SimulationReport from Neo4j (+ Gemini if online) and render PR markdown."""
    settings = get_settings()
    files = changed_files or [target_file, "payments/refund.py"]
    normalized_target = normalize_target_path(target_file)

    graph_client = Neo4jClient(
        uri=settings.NEO4J_URI,
        user=settings.NEO4J_USER,
        password=settings.NEO4J_PASSWORD,
        database=settings.NEO4J_DATABASE,
    )

    gemini_client: GeminiClient | None = None
    if not offline and settings.GEMINI_API_KEY:
        gemini_client = GeminiClient(
            api_key=settings.GEMINI_API_KEY,
            model=settings.gemini_models,
        )

    try:
        question = (
            f"PR #{pr_number}: {pr_title} "
            f"(changed files: {', '.join(files[:10])})"
        )
        report = build_report(
            graph_client=graph_client,
            gemini_client=gemini_client,
            target_file=normalized_target,
            user_question=question,
        )
    finally:
        graph_client.close()

    return format_pr_comment(report, triggered_by=sender)


def main() -> int:
    """CLI entrypoint printing the exact GitHub PR comment markdown."""
    parser = argparse.ArgumentParser(
        description="Simulate a GitHub pull_request webhook and print the formatted PR comment."
    )
    parser.add_argument(
        "--target-file",
        default="payments/processor.py",
        help="Primary changed file path in the simulated PR (default: payments/processor.py).",
    )
    parser.add_argument("--pr-number", type=int, default=101, help="Simulated PR number.")
    parser.add_argument(
        "--pr-title",
        default="Refactor PaymentProcessor.authorize error handling",
        help="Simulated PR title.",
    )
    parser.add_argument(
        "--sender",
        default="alice-chen",
        help="GitHub username that triggered the PR event.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Force deterministic synthesis without calling Gemini.",
    )
    args = parser.parse_args()

    comment_md = simulate_pr_comment(
        target_file=args.target_file,
        pr_number=args.pr_number,
        pr_title=args.pr_title,
        sender=args.sender,
        offline=args.offline,
    )
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(comment_md.rstrip() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
