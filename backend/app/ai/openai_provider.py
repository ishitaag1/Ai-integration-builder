"""GPT provider (official OpenAI Python SDK, Responses API).

Structured output via ``text.format`` = strict JSON schema. The model has no built-in
default here: set OPENAI_MODEL explicitly so comparisons always name the model used.
Responses are not stored on OpenAI's side (``store=False``).
"""

from __future__ import annotations

import time

import openai
from pydantic import BaseModel

from app.ai.base import AIError, RawCompletion
from app.ai.schemas import to_openai_strict_schema


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 600.0,
        max_retries: int = 2,
        http_client=None,
        base_url: str | None = None,
    ):
        if not model:
            raise AIError(
                "not_configured",
                "Set OPENAI_MODEL in backend/.env to use the OpenAI provider.",
                provider=self.name,
            )
        self.model = model
        kwargs: dict = {"timeout": timeout_seconds, "max_retries": max_retries}
        if api_key:
            kwargs["api_key"] = api_key
        if http_client is not None:
            kwargs["http_client"] = http_client
        if base_url:
            kwargs["base_url"] = base_url
        try:
            self._client = openai.AsyncOpenAI(**kwargs)
        except openai.OpenAIError as exc:
            raise AIError(
                "not_configured",
                "No OpenAI credentials found. Set OPENAI_API_KEY in backend/.env.",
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
        started = time.perf_counter()
        try:
            response = await self._client.responses.create(
                model=self.model,
                instructions=system,
                input=messages,
                max_output_tokens=max_output_tokens,
                store=False,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": output_model.__name__[:64],
                        "schema": to_openai_strict_schema(output_model),
                        "strict": True,
                    }
                },
            )
        except openai.AuthenticationError as exc:
            raise self._err("authentication", "OpenAI rejected the credentials.", exc) from exc
        except openai.PermissionDeniedError as exc:
            raise self._err("permission", f"No access to OpenAI model {self.model}.", exc) from exc
        except openai.NotFoundError as exc:
            raise self._err(
                "bad_request", f"OpenAI model {self.model} was not found.", exc
            ) from exc
        except openai.RateLimitError as exc:
            raise self._err(
                "rate_limited",
                "OpenAI rate limit reached (after SDK retries).",
                exc,
                retryable=True,
            ) from exc
        except openai.BadRequestError as exc:
            raise self._err(
                "bad_request", f"OpenAI rejected the request: {exc.message}", exc
            ) from exc
        except openai.APIStatusError as exc:
            raise self._err(
                "provider_error",
                f"OpenAI API error {exc.status_code}.",
                exc,
                retryable=exc.status_code >= 500,
            ) from exc
        except openai.APITimeoutError as exc:
            raise self._err("timeout", "OpenAI request timed out.", exc, retryable=True) from exc
        except openai.APIConnectionError as exc:
            raise self._err(
                "connection", "Could not reach the OpenAI API.", exc, retryable=True
            ) from exc
        latency_ms = (time.perf_counter() - started) * 1000
        request_id = getattr(response, "_request_id", None)

        for item in response.output or []:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", None) == "refusal":
                    raise AIError(
                        "refusal",
                        f"The model declined: {part.refusal[:300]}",
                        provider=self.name,
                        request_id=request_id,
                    )
        if response.status == "incomplete":
            reason = getattr(response.incomplete_details, "reason", None)
            if reason == "content_filter":
                raise AIError(
                    "refusal",
                    "Output was stopped by OpenAI's content filter.",
                    provider=self.name,
                    request_id=request_id,
                )
            raise AIError(
                "truncated",
                f"Output incomplete ({reason}); max_output_tokens={max_output_tokens}.",
                provider=self.name,
                request_id=request_id,
            )
        if response.status == "failed":
            message = getattr(response.error, "message", "unknown error")
            raise AIError(
                "provider_error",
                f"OpenAI response failed: {message}",
                provider=self.name,
                request_id=request_id,
            )

        text = (response.output_text or "").strip()
        if not text:
            raise AIError(
                "empty_response",
                "The model returned no text.",
                provider=self.name,
                request_id=request_id,
            )
        usage = response.usage
        cached = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", None)
        return RawCompletion(
            text=text,
            provider="openai",
            model=response.model or self.model,
            requested_model=self.model,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            cache_read_tokens=cached,
            latency_ms=latency_ms,
            stop_reason=response.status,
            request_id=request_id,
        )

    def _err(self, code, message, exc, *, retryable=False) -> AIError:
        return AIError(
            code,
            message,
            retryable=retryable,
            provider=self.name,
            request_id=getattr(exc, "request_id", None),
        )
