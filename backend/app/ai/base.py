"""Provider-neutral contract for AI calls.

Every pipeline stage that uses AI asks for *structured* output: a Pydantic model. Providers
return raw JSON text plus usage; ``app.ai.service.StructuredGenerator`` parses and validates
it and, if needed, asks once more with the validation errors. Nothing a model returns is used
unless it validates against the stage's schema.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel

ProviderName = Literal["anthropic", "openai"]

# Error codes surfaced to the pipeline/UI. ``retryable`` says whether trying again later
# could help (rate limits, overload, timeouts) as opposed to a configuration problem.
ErrorCode = Literal[
    "not_configured",
    "authentication",
    "permission",
    "rate_limited",
    "overloaded",
    "timeout",
    "connection",
    "bad_request",
    "refusal",
    "truncated",
    "empty_response",
    "invalid_output",
    "provider_error",
]


class AIError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool = False,
        provider: str | None = None,
        request_id: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.provider = provider
        self.request_id = request_id

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "provider": self.provider,
            "request_id": self.request_id,
        }


@dataclass
class RawCompletion:
    """What a provider returns for one request: JSON text and accounting."""

    text: str
    provider: ProviderName
    model: str  # the model that actually served the request (may differ after a fallback)
    requested_model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    latency_ms: float = 0.0
    stop_reason: str | None = None
    request_id: str | None = None
    notes: list[str] = field(default_factory=list)  # e.g. "served by fallback model X"


class AIProvider(Protocol):
    name: ProviderName
    model: str

    async def complete_json(
        self,
        *,
        system: str,
        messages: list[dict],
        output_model: type[BaseModel],
        max_output_tokens: int,
    ) -> RawCompletion:
        """Ask for a JSON document matching ``output_model``'s schema (converted to the
        provider's strict format by the provider). ``messages`` alternate user/assistant,
        each ``{"role": ..., "content": str}``. Raises AIError."""
        ...
