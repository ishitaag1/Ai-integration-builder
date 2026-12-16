"""Structured generation with validation, a bounded repair loop, and usage accounting.

Flow for one ``generate`` call:

1. Provider returns JSON text constrained by the schema.
2. The text is parsed and validated with Pydantic (which also enforces constraints the
   provider's strict mode cannot, such as lengths and ranges).
3. If validation fails, the model is shown its own output and the exact validation errors
   and asked once more (``max_validation_retries``). Provider/API errors are not retried
   here: the SDKs already retry transient failures.
4. If it still fails, ``AIError("invalid_output")`` is raised. Invalid output is never
   passed on.

Every attempt is recorded (tokens, latency, served model, error) so stage records and
the provider comparison show real numbers.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.base import AIError, AIProvider
from app.ai.schemas import assert_closed_schema
from app.security.redaction import redact_text

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MAX_ECHOED_OUTPUT_CHARS = 60_000


@dataclass
class AttemptRecord:
    attempt: int
    provider: str
    requested_model: str
    model: str | None = None
    ok: bool = False
    error_code: str | None = None
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    latency_ms: float = 0.0
    request_id: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class StructuredResult(Generic[T]):
    data: T
    provider: str
    model: str
    requested_model: str
    attempts: list[AttemptRecord]

    @property
    def input_tokens(self) -> int:
        return sum(a.input_tokens or 0 for a in self.attempts)

    @property
    def output_tokens(self) -> int:
        return sum(a.output_tokens or 0 for a in self.attempts)

    @property
    def latency_ms(self) -> float:
        return sum(a.latency_ms for a in self.attempts)

    def usage_summary(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "requested_model": self.requested_model,
            "attempts": len(self.attempts),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_ms": round(self.latency_ms, 1),
            "attempt_details": [asdict(a) for a in self.attempts],
        }


class GenerationFailed(AIError):
    """AIError that also carries the attempt history, for recording failed stages."""

    def __init__(self, error: AIError, attempts: list[AttemptRecord]):
        super().__init__(
            error.code,
            error.message,
            retryable=error.retryable,
            provider=error.provider,
            request_id=error.request_id,
        )
        self.attempts = attempts


def _format_validation_errors(exc: ValidationError, limit: int = 25) -> str:
    lines = []
    for err in exc.errors(include_url=False)[:limit]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "(root)"
        lines.append(f"- {loc}: {err.get('msg')}")
    more = len(exc.errors()) - limit
    if more > 0:
        lines.append(f"- ... and {more} more")
    return "\n".join(lines)


class StructuredGenerator:
    def __init__(self, provider: AIProvider, *, max_validation_retries: int = 1):
        self.provider = provider
        self.max_validation_retries = max_validation_retries

    async def generate(
        self,
        *,
        task: str,
        system: str,
        prompt: str,
        output_model: type[T],
        max_output_tokens: int = 16_000,
        validation_context: object | None = None,
    ) -> StructuredResult[T]:
        """``validation_context`` is passed to Pydantic validators (``info.context``), so
        output can be checked against facts such as the parsed spec. Those checks take part
        in the repair loop like any schema error."""
        assert_closed_schema(output_model)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        attempts: list[AttemptRecord] = []

        for attempt_no in range(1, self.max_validation_retries + 2):
            record = AttemptRecord(
                attempt=attempt_no, provider=self.provider.name, requested_model=self.provider.model
            )
            attempts.append(record)
            try:
                raw = await self.provider.complete_json(
                    system=system,
                    messages=messages,
                    output_model=output_model,
                    max_output_tokens=max_output_tokens,
                )
            except AIError as exc:
                record.error_code, record.error = exc.code, redact_text(exc.message)
                record.request_id = exc.request_id
                logger.warning("AI task %s failed (%s): %s", task, exc.code, exc.message)
                raise GenerationFailed(exc, attempts) from exc

            record.model = raw.model
            record.input_tokens = raw.input_tokens
            record.output_tokens = raw.output_tokens
            record.cache_read_tokens = raw.cache_read_tokens
            record.latency_ms = raw.latency_ms
            record.request_id = raw.request_id
            record.notes = raw.notes

            try:
                data = output_model.model_validate(json.loads(raw.text), context=validation_context)
            except json.JSONDecodeError as exc:
                problem = f"The output was not valid JSON ({exc.msg} at position {exc.pos})."
            except ValidationError as exc:
                problem = (
                    "The output did not match the required schema:\n"
                    + _format_validation_errors(exc)
                )
            else:
                record.ok = True
                return StructuredResult(
                    data=data,
                    provider=raw.provider,
                    model=raw.model,
                    requested_model=raw.requested_model,
                    attempts=attempts,
                )

            record.error_code, record.error = "invalid_output", problem[:2000]
            logger.info("AI task %s attempt %d produced invalid output", task, attempt_no)
            echoed = raw.text[:MAX_ECHOED_OUTPUT_CHARS]
            messages = messages + [
                {"role": "assistant", "content": echoed},
                {
                    "role": "user",
                    "content": (
                        f"{problem}\n\nReturn the complete corrected JSON document. Fix only "
                        "what is needed to satisfy the schema; do not add information that is "
                        "not supported by the provided documentation."
                    ),
                },
            ]

        raise GenerationFailed(
            AIError(
                "invalid_output",
                f"Output failed validation after {len(attempts)} attempt(s): {attempts[-1].error}",
                provider=self.provider.name,
            ),
            attempts,
        )
