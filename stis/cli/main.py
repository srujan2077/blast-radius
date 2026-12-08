"""Rich-powered Typer CLI for STIS (Socio-Technical Impact Simulator)."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from stis.config import get_settings
from stis.graph.client import Neo4jClient
from stis.ingest.ast_ingest import ASTIngestor
from stis.ingest.git_ingest import GitIngestor
from stis.ingest.github_ingest import GitHubIngestor
from stis.llm.gemini_client import GeminiClient
from stis.mcp_server.server import main as run_mcp_server
from stis.simulate.report import build_report, format_report_markdown, normalize_target_path

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
logging.getLogger("google_genai").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

app = typer.Typer(
    name="stis",
    help="STIS — Socio-Technical Impact Simulator CLI.",
    no_args_is_help=True,
)
console = Console()
err_console = Console(stderr=True)


def _build_graph_client() -> Neo4jClient:
    """Create a Neo4jClient from environment configuration."""
    settings = get_settings()
    return Neo4jClient(
        uri=settings.NEO4J_URI,
        user=settings.NEO4J_USER,
        password=settings.NEO4J_PASSWORD,
        database=settings.NEO4J_DATABASE,
    )


@app.command()
def ingest(
    repo_path: Path = typer.Option(
        Path("."),
        "--repo-path",
        help="Path to the local Git repository to ingest.",
    ),
    github_owner: Optional[str] = typer.Option(
        None,
        "--github-owner",
        help="Optional GitHub organization/user for PR, issue, team, and CODEOWNERS ingestion.",
    ),
    github_repo: Optional[str] = typer.Option(
        None,
        "--github-repo",
        help="Optional GitHub repository name.",
    ),
    months: int = typer.Option(
        12,
        "--months",
        min=1,
        max=60,
        help="Months of Git and PR history to ingest.",
    ),
) -> None:
    """Ingest Git history, Tree-sitter AST dependencies, and optional GitHub metadata."""
    settings = get_settings()
    graph_client = _build_graph_client()

    summary_table = Table(title="STIS Ingestion Summary", show_header=True)
    summary_table.add_column("Stage", style="cyan", no_wrap=True)
    summary_table.add_column("Metrics", style="green")

    try:
        with console.status("[bold cyan]Initializing graph schema..."):
            graph_client.init_schema()
        summary_table.add_row("Schema", "Constraints & indexes initialized")

        with console.status("[bold cyan]Mining Git log, co-changes, and blame..."):
            git_stats = GitIngestor(repo_path, graph_client).ingest_history(months=months)
        summary_table.add_row(
            "Git History",
            ", ".join(f"{k}={v}" for k, v in git_stats.items()),
        )

        with console.status("[bold cyan]Parsing Tree-sitter AST (CALLS / IMPORTS)..."):
            ast_stats = ASTIngestor(repo_path, graph_client).ingest_all()
        summary_table.add_row(
            "Tree-sitter AST",
            ", ".join(f"{k}={v}" for k, v in ast_stats.items()),
        )

        if github_owner and github_repo:
            with console.status(
                f"[bold cyan]Ingesting GitHub metadata for {github_owner}/{github_repo}..."
            ):
                gh_ingestor = GitHubIngestor(
                    neo4j_client=graph_client,
                    token=settings.GITHUB_TOKEN or None,
                    app_id=settings.GITHUB_APP_ID or None,
                    private_key=settings.GITHUB_PRIVATE_KEY or None,
                )
                gh_stats = asyncio.run(
                    gh_ingestor.ingest(github_owner, github_repo, months=months)
                )
            summary_table.add_row(
                "GitHub API",
                ", ".join(f"{k}={v}" for k, v in gh_stats.items()),
            )
    finally:
        graph_client.close()

    console.print(summary_table)


@app.command()
def simulate(
    target_file: str = typer.Argument(
        ...,
        help="Exact repository-relative file path to simulate (e.g. 'payments/processor.py').",
    ),
    repo_path: Path = typer.Option(
        Path("."),
        "--repo-path",
        help="Repository root path for validating target file and context.",
    ),
    question: Optional[str] = typer.Option(
        None,
        "--question",
        "-q",
        help="Optional change description or question to pass into the simulation report.",
    ),
    max_depth: int = typer.Option(
        3,
        "--max-depth",
        min=1,
        max=10,
        help="Maximum graph traversal depth for Ring 1 code impact.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Skip Gemini and render the markdown report solely from deterministic graph rings.",
    ),
) -> None:
    """Run a 3-ring socio-technical impact simulation on an exact file path."""
    settings = get_settings()
    normalized_target = normalize_target_path(target_file)
    if not normalized_target or any(ch.isspace() for ch in normalized_target):
        err_console.print(
            "[red]Error: CLI `stis simulate` requires an exact file path (e.g. `payments/processor.py`). "
            "Natural-language target resolution is available via MCP `simulate_impact`.[/red]"
        )
        raise typer.Exit(code=1)

    graph_client = _build_graph_client()
    try:
        exists_on_disk = (repo_path / normalized_target).is_file()
        exists_in_graph = bool(
            graph_client.run_query(
                "MATCH (f:File {path: $path}) RETURN f.path AS path LIMIT 1",
                {"path": normalized_target},
            )
        )
        if not exists_on_disk and not exists_in_graph:
            err_console.print(
                f"[red]Error: Exact file path `{normalized_target}` was not found in `{repo_path}` "
                "or in the Neo4j graph. Natural-language target resolution is available via MCP only.[/red]"
            )
            raise typer.Exit(code=1)

        gemini_client: GeminiClient | None = None
        if not offline:
            if settings.GEMINI_API_KEY:
                try:
                    gemini_client = GeminiClient(
                        api_key=settings.GEMINI_API_KEY,
                        model=settings.gemini_models,
                    )
                except Exception as exc:
                    err_console.print(
                        f"[yellow]Warning: Gemini unavailable ({exc}); using deterministic synthesis.[/yellow]"
                    )
            else:
                err_console.print(
                    "[yellow]GEMINI_API_KEY not set; running simulation with deterministic synthesis.[/yellow]"
                )

        effective_question = (
            question
            if question
            else f"Impact simulation for `{normalized_target}` (repo: {repo_path})"
        )
        with err_console.status("[bold cyan]Running 3-ring impact simulation..."):
            report = build_report(
                graph_client=graph_client,
                gemini_client=gemini_client,
                target_file=normalized_target,
                user_question=effective_question,
                target_symbol=None,
                max_depth=max_depth,
            )
    finally:
        graph_client.close()

    md_text = format_report_markdown(report)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(md_text.rstrip() + "\n")


@app.command("serve-webhook")
def serve_webhook(
    port: int = typer.Option(8000, "--port", help="Port to bind the webhook server."),
    host: str = typer.Option("0.0.0.0", "--host", help="Host interface to bind."),
) -> None:
    """Start the FastAPI GitHub App webhook server."""
    console.print(
        Panel(
            f"Starting STIS GitHub App webhook server on http://{host}:{port}",
            style="bold green",
        )
    )
    uvicorn.run("stis.github_app.webhook:app", host=host, port=port, log_level="info")


@app.command("mcp-server")
def mcp_server() -> None:
    """Run the STIS Model Context Protocol (MCP) server over stdio."""
    run_mcp_server()


if __name__ == "__main__":
    app()
