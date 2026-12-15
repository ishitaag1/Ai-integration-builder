"""AI provider status and an explicit, user-triggered connectivity test."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.ai.factory import build_generator, provider_status
from app.ai.prompts import system_prompt
from app.api.deps import Actor, get_actor
from app.db import get_session
from app.security.audit import record_audit
from app.security.rate_limit import SlidingWindowLimiter, rate_limited

router = APIRouter(prefix="/api/ai", tags=["ai"])

ai_test_limiter = SlidingWindowLimiter(limit=5, window_seconds=60)

CHECK_TOKEN = "integration-studio-check"  # noqa: S105 - not a secret


class ProviderStatus(BaseModel):
    name: str
    default: bool
    model: str | None
    effort: str | None
    fallbacks_enabled: bool
    credential_source: str
    configured: bool | None
    note: str | None


class ConnectivityCheck(BaseModel):
    """Tiny schema used to prove structured output works end to end."""

    ok: bool
    echo: str = Field(max_length=100)


class ConnectivityRequest(BaseModel):
    provider: Literal["anthropic", "openai"] | None = None


class ConnectivityResult(BaseModel):
    provider: str | None
    ok: bool
    model: str | None = None
    requested_model: str | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    notes: list[str] = []
    error: dict | None = None


def get_generator_factory():
    """Overridden in tests to avoid real API calls."""
    return build_generator


@router.get("/providers", response_model=list[ProviderStatus])
def list_providers() -> list[dict]:
    return provider_status()


@router.post(
    "/test",
    response_model=ConnectivityResult,
    dependencies=[Depends(rate_limited(ai_test_limiter, "ai_test"))],
)
async def connectivity_test(
    body: ConnectivityRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    factory=Depends(get_generator_factory),
) -> ConnectivityResult:
    """Makes one small, billable request to the chosen provider and validates the reply."""
    try:
        generator = factory(body.provider)
        result = await generator.generate(
            task="connectivity_test",
            system=system_prompt("You are a connectivity check for an integration platform."),
            prompt=f'Return ok=true and echo="{CHECK_TOKEN}".',
            output_model=ConnectivityCheck,
            max_output_tokens=2_000,
        )
    except AIError as exc:
        outcome = ConnectivityResult(
            provider=exc.provider or body.provider, ok=False, error=exc.to_dict()
        )
    else:
        verified = result.data.ok and result.data.echo == CHECK_TOKEN
        notes = [n for a in result.attempts for n in a.notes]
        outcome = ConnectivityResult(
            provider=result.provider,
            ok=verified,
            model=result.model,
            requested_model=result.requested_model,
            latency_ms=round(result.latency_ms, 1),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            notes=notes,
            error=None
            if verified
            else {
                "code": "invalid_output",
                "retryable": False,
                "message": "Reply validated but did not echo the check token.",
                "provider": result.provider,
                "request_id": None,
            },
        )
    record_audit(
        session,
        actor=actor.name,
        action="ai.connectivity_test",
        entity_type="ai",
        entity_id=outcome.provider,
        metadata=outcome.model_dump(exclude={"notes"}),
        ip_address=actor.ip,
    )
    return outcome
