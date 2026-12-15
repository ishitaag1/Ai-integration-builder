"""Build the configured AI provider; report configuration without exposing secrets."""

from __future__ import annotations

from app.ai.base import AIError, AIProvider, ProviderName
from app.ai.service import StructuredGenerator
from app.config import Settings, get_settings


def build_provider(
    name: ProviderName | None = None,
    *,
    model: str | None = None,
    settings: Settings | None = None,
    http_client=None,
) -> AIProvider:
    s = settings or get_settings()
    name = name or s.ai_provider  # type: ignore[assignment]
    if name == "anthropic":
        from app.ai.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            model=model or s.anthropic_model,
            api_key=s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None,
            effort=s.anthropic_effort,
            fallbacks_enabled=s.anthropic_fallbacks_enabled,
            timeout_seconds=s.ai_timeout_seconds,
            http_client=http_client,
        )
    if name == "openai":
        from app.ai.openai_provider import OpenAIProvider

        if not (s.openai_api_key or http_client):
            raise AIError(
                "not_configured",
                "Set OPENAI_API_KEY in backend/.env to use the OpenAI provider.",
                provider="openai",
            )
        return OpenAIProvider(
            model=model or s.openai_model or "",
            api_key=s.openai_api_key.get_secret_value() if s.openai_api_key else None,
            timeout_seconds=s.ai_timeout_seconds,
            http_client=http_client,
        )
    raise AIError("not_configured", f"Unknown AI provider '{name}'.")


def build_generator(
    name: ProviderName | None = None, *, model: str | None = None, settings: Settings | None = None
) -> StructuredGenerator:
    s = settings or get_settings()
    return StructuredGenerator(
        build_provider(name, model=model, settings=s),
        max_validation_retries=s.ai_max_validation_retries,
    )


def provider_status(settings: Settings | None = None) -> list[dict]:
    """Configuration only. Nothing here proves the credentials work; use the
    connectivity test for that."""
    s = settings or get_settings()
    return [
        {
            "name": "anthropic",
            "default": s.ai_provider == "anthropic",
            "model": s.anthropic_model,
            "effort": s.anthropic_effort,
            "fallbacks_enabled": s.anthropic_fallbacks_enabled,
            "credential_source": "api_key" if s.anthropic_api_key else "sdk_default",
            "configured": True if s.anthropic_api_key else None,  # None = unknown until tested
            "note": None
            if s.anthropic_api_key
            else (
                "No ANTHROPIC_API_KEY set; the SDK will try ANTHROPIC_AUTH_TOKEN or an "
                "`ant auth login` profile. Run the connectivity test to confirm."
            ),
        },
        {
            "name": "openai",
            "default": s.ai_provider == "openai",
            "model": s.openai_model,
            "effort": None,
            "fallbacks_enabled": False,
            "credential_source": "api_key" if s.openai_api_key else "missing",
            "configured": bool(s.openai_api_key and s.openai_model),
            "note": None
            if (s.openai_api_key and s.openai_model)
            else ("Set OPENAI_API_KEY and OPENAI_MODEL in backend/.env to enable comparison."),
        },
    ]
