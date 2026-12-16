"""Application settings, loaded from environment variables (and backend/.env in development).

No secret has a default value. Anything secret is typed as ``SecretStr`` so it is never
printed by ``repr()`` or accidentally serialised into logs or API responses.
"""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "AI Integration Studio"
    environment: str = Field(default="development", pattern="^(development|test|production)$")

    # Database. Default points at a local PostgreSQL; tests override with SQLite.
    database_url: str = "postgresql+psycopg://postgres@localhost:5432/integration_studio"

    # Fernet key for encrypting stored credentials. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    credential_encryption_key: SecretStr | None = None

    # AI providers. Claude is the default; GPT can be selected or used for comparison.
    ai_provider: str = Field(default="anthropic", pattern="^(anthropic|openai)$")
    # Optional: without a key the Anthropic SDK also resolves ANTHROPIC_AUTH_TOKEN or an
    # `ant auth login` profile.
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = Field(default="high", pattern="^(low|medium|high|xhigh|max)$")
    anthropic_fallbacks_enabled: bool = True  # server-side refusal fallbacks (beta)
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None  # no default on purpose: name the model you compare
    ai_timeout_seconds: float = 600.0
    ai_max_validation_retries: int = Field(default=1, ge=0, le=3)

    # Documentation fetching limits (SSRF guard lives in app/docs/safe_fetch.py).
    fetch_timeout_seconds: float = 20.0
    fetch_max_bytes: int = 15 * 1024 * 1024  # Calendly's openapi.json is a few MB
    fetch_max_redirects: int = 5

    cors_origins: list[str] = ["http://localhost:3000"]
    # Where approved releases are published (prototype production target). Never executed
    # by the backend; each release is an immutable bundle with a hash manifest.
    release_dir: str = "var/releases"

    @field_validator(
        "credential_encryption_key",
        "anthropic_api_key",
        "openai_api_key",
        "openai_model",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value):
        # `KEY=` copied from .env.example means "not set", not an empty secret.
        if isinstance(value, str) and not value.strip():
            return None
        return value


# Unit tests set this so a developer's backend/.env cannot change their results.
IGNORE_DOTENV = "STUDIO_IGNORE_DOTENV"


@lru_cache
def get_settings() -> Settings:
    if os.environ.get(IGNORE_DOTENV) == "1":
        return Settings(_env_file=None)
    return Settings()
