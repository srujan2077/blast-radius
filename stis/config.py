"""Configuration management for STIS using pydantic-settings."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    NEO4J_URI: str = "bolt://localhost:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "password"
    NEO4J_DATABASE: str = "neo4j"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_FALLBACK_MODELS: str = "gemini-2.0-flash,gemini-1.5-flash"

    @property
    def gemini_models(self) -> list[str]:
        """Return deduplicated ordered list of primary + fallback Gemini models."""
        models: list[str] = []
        for entry in (self.GEMINI_MODEL, *self.GEMINI_FALLBACK_MODELS.split(",")):
            cleaned = entry.strip()
            if cleaned and cleaned not in models:
                models.append(cleaned)
        return models or ["gemini-3.5-flash-lite"]

    GITHUB_APP_ID: str = ""
    GITHUB_PRIVATE_KEY: str = ""
    GITHUB_WEBHOOK_SECRET: str = ""
    GITHUB_TOKEN: str = ""

    STIS_DEFAULT_REPO_PATH: str = "."


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance loaded from the environment."""
    return Settings()
