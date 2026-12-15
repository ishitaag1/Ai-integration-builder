"""Claude provider (official Anthropic Python SDK).

- Default model ``claude-opus-5-5``: adaptive thinking is always on for this model, so the
  ``thinking`` parameter is omitted and depth is set with ``output_config.effort`` (the
  model's own default is ``medium``; we set it explicitly from settings).
- Structured output via ``output_config.format`` with a schema from the SDK's
  ``transform_schema`` helper.
- Streaming + ``get_final_message()`` so large outputs (generated code) don't hit HTTP
  timeouts.
- Server-side refusal fallbacks (``fallbacks: "default"``, beta) are on by default: if the
  model declines, the API re-runs the request on a fallback model in the same call. The
  model that actually served the request is recorded.
- The SDK retries rate limits, overload and transient errors itself (``max_retries``).
"""

from __future__ import annotations

import time

import anthropic
from anthropic import transform_schema
from pydantic import BaseModel

from app.ai.base import AIError, RawCompletion

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def extract_output(content: list) -> tuple[str, list[str]]:
    """Final answer text and fallback notes from a message's content blocks.

    Thinking blocks are skipped. Text that precedes a ``fallback`` block was produced by the
    model that declined, so only text after the last switch point is kept.
    """
    notes: list[str] = []
    parts: list[str] = []
    for block in content:
        btype = getattr(block, "type", None)
        if btype == "fallback":
            src = getattr(getattr(block, "from_", None), "model", "?")
            dst = getattr(getattr(block, "to", None), "model", "?")
            notes.append(f"{src} declined; {dst} continued (server-side fallback)")
            parts = []
        elif btype == "text":
            parts.append(block.text)
    return "".join(parts).strip(), notes


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        effort: str = "high",
        fallbacks_enabled: bool = True,
        timeout_seconds: float = 600.0,
        max_retries: int = 2,
        http_client=None,  # tests inject a mock transport here
        base_url: str | None = None,
    ):
        self.model = model
        self.effort = effort
        self.fallbacks_enabled = fallbacks_enabled
        kwargs: dict = {"timeout": timeout_seconds, "max_retries": max_retries}
        if api_key:
            kwargs["api_key"] = api_key
        if http_client is not None:
            kwargs["http_client"] = http_client
        if base_url:
            kwargs["base_url"] = base_url
        try:
            # With no api_key the SDK resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an
            # `ant auth login` profile, in that order.
            self._client = anthropic.AsyncAnthropic(**kwargs)
        except anthropic.AnthropicError as exc:
            raise AIError(
                "not_configured",
                "No Anthropic credentials found. Run `ant auth login`, or set "
                "ANTHROPIC_API_KEY in backend/.env.",
                provider=self.name,
            ) from exc

    async def complete_json(
        self,
        *,
        system: str,
        messages: list[dict],
        output_model: type[BaseModel],
        max_output_tokens: int,
    ) -> RawCompletion:
        params: dict = {
            "model": self.model,
            "max_tokens": max_output_tokens,
            "system": system,
            "messages": messages,
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": transform_schema(output_model)},
            },
        }
        started = time.perf_counter()
        try:
            if self.fallbacks_enabled:
                async with self._client.beta.messages.stream(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                ) as stream:
                    message = await stream.get_final_message()
            else:
                async with self._client.messages.stream(**params) as stream:
                    message = await stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise self._err("authentication", "Anthropic rejected the credentials.", exc) from exc
        except anthropic.PermissionDeniedError as exc:
            raise self._err(
                "permission",
                f"The Anthropic credentials lack permission for model {self.model}.",
                exc,
            ) from exc
        except anthropic.NotFoundError as exc:
            raise self._err("bad_request", f"Model {self.model} was not found.", exc) from exc
        except anthropic.RateLimitError as exc:
            raise self._err(
                "rate_limited",
                "Anthropic rate limit reached (after SDK retries).",
                exc,
                retryable=True,
            ) from exc
        except anthropic.OverloadedError as exc:
            raise self._err(
                "overloaded", "Anthropic API is overloaded.", exc, retryable=True
            ) from exc
        except anthropic.BadRequestError as exc:
            raise self._err(
                "bad_request", f"Anthropic rejected the request: {exc.message}", exc
            ) from exc
        except anthropic.APIStatusError as exc:
            raise self._err(
                "provider_error",
                f"Anthropic API error {exc.status_code}.",
                exc,
                retryable=exc.status_code >= 500,
            ) from exc
        except anthropic.APITimeoutError as exc:
            raise self._err("timeout", "Anthropic request timed out.", exc, retryable=True) from exc
        except anthropic.APIConnectionError as exc:
            raise self._err(
                "connection", "Could not reach the Anthropic API.", exc, retryable=True
            ) from exc
        except anthropic.AnthropicError as exc:
            # e.g. credentials could not be resolved when the request was made
            raise self._err(
                "not_configured",
                "Anthropic client error: "
                f"{exc.__class__.__name__}. Run `ant auth login` or set "
                "ANTHROPIC_API_KEY.",
                exc,
            ) from exc
        except TypeError as exc:
            # The SDK raises a plain TypeError when no credential can be resolved at all.
            if "authentication method" not in str(exc):
                raise
            raise self._err(
                "not_configured",
                "No Anthropic credentials found. Run `ant auth login`, or set "
                "ANTHROPIC_API_KEY in backend/.env.",
                exc,
            ) from exc
        latency_ms = (time.perf_counter() - started) * 1000
        request_id = getattr(message, "_request_id", None)

        text, notes = extract_output(message.content)

        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise AIError(
                "refusal",
                f"The model declined the request (category: {category}).",
                provider=self.name,
                request_id=request_id,
            )
        if message.stop_reason == "max_tokens":
            raise AIError(
                "truncated",
                f"Output hit max_tokens={params['max_tokens']} before finishing.",
                provider=self.name,
                request_id=request_id,
            )
        if not text:
            raise AIError(
                "empty_response",
                "The model returned no text.",
                provider=self.name,
                request_id=request_id,
            )

        usage = message.usage
        return RawCompletion(
            text=text,
            provider="anthropic",
            model=message.model,
            requested_model=self.model,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None),
            latency_ms=latency_ms,
            stop_reason=message.stop_reason,
            request_id=request_id,
            notes=notes,
        )

    def _err(self, code, message, exc, *, retryable=False) -> AIError:
        request_id = getattr(exc, "request_id", None)
        return AIError(
            code, message, retryable=retryable, provider=self.name, request_id=request_id
        )
