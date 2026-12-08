"""Ingestion pipeline modules for Git history, GitHub metadata, and Tree-sitter ASTs."""

from stis.ingest.ast_ingest import ASTIngestor
from stis.ingest.git_ingest import GitIngestor
from stis.ingest.github_ingest import GitHubIngestor

__all__ = ["ASTIngestor", "GitHubIngestor", "GitIngestor"]
