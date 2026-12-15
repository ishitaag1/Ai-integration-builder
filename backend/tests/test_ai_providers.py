"""Provider tests through the real SDKs with a mocked HTTP layer (no network, no cost).

These check what is actually sent on the wire (structured-output config, effort, fallback
beta, no thinking parameter) and how real response shapes are interpreted.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic
import httpx2
import openai
import pytest
from pydantic import BaseModel, Field

from app.ai.anthropic_provider import FALLBACK_BETA, AnthropicProvider, extract_output
from app.ai.base import AIError
from app.ai.openai_provider import OpenAIProvider


class Answer(BaseModel):
    title: str
    count: int = Field(ge=0)
    note: str | None = None


GOOD = json.dumps({"title": "ok", "count": 2, "note": None})


# ------------------------------------------------------------------ Anthropic


def _sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _anthropic_stream(
    text: str,
    *,
    stop_reason: str = "end_turn",
    model="claude-opus-5-5",
    extra_delta: dict | None = None,
) -> bytes:
    delta = {"stop_reason": stop_reason, "stop_sequence": None, **(extra_delta or {})}
    return _sse(
        [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 1,
                        "cache_read_input_tokens": 100,
                    },
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 42}},
            {"type": "message_stop"},
        ]
    )


class Recorder:
    def __init__(self, responder):
        self.requests: list[httpx2.Request] = []
        self.responder = responder

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.responder(request)

    @property
    def last_body(self) -> dict:
        return json.loads(self.requests[-1].content)


def _anthropic(responder, **kw) -> tuple[AnthropicProvider, Recorder]:
    rec = Recorder(responder)
    client = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(rec))
    provider = AnthropicProvider(
        model="claude-opus-5-5",
        api_key="sk-ant-test-0000000000",
        max_retries=0,
        http_client=client,
        **kw,
    )
    return provider, rec


def _stream_ok(body: bytes):
    return lambda req: httpx2.Response(
        200, content=body, headers={"content-type": "text/event-stream", "request-id": "req_1"}
    )


async def _call(provider):
    return await provider.complete_json(
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        output_model=Answer,
        max_output_tokens=1000,
    )


async def test_anthropic_request_shape_and_result():
    provider, rec = _anthropic(_stream_ok(_anthropic_stream(GOOD)), effort="high")
    raw = await _call(provider)

    assert raw.text == GOOD
    assert raw.provider == "anthropic" and raw.model == "claude-opus-5-5"
    assert raw.input_tokens == 120 and raw.output_tokens == 42 and raw.cache_read_tokens == 100
    assert raw.stop_reason == "end_turn"

    req = rec.requests[-1]
    body = rec.last_body
    assert req.url.path == "/v1/messages"
    assert FALLBACK_BETA in req.headers.get("anthropic-beta", "")
    assert body["fallbacks"] == "default"
    assert body["stream"] is True
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 1000
    assert body["system"] == "sys"
    assert "thinking" not in body  # Opus 5.5: thinking is always on; never send disabled
    assert "temperature" not in body
    assert body["output_config"]["effort"] == "high"
    fmt = body["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["properties"]) == {"title", "count", "note"}


async def test_anthropic_without_fallbacks_uses_plain_endpoint():
    provider, rec = _anthropic(_stream_ok(_anthropic_stream(GOOD)), fallbacks_enabled=False)
    await _call(provider)
    assert "fallbacks" not in rec.last_body
    assert FALLBACK_BETA not in rec.requests[-1].headers.get("anthropic-beta", "")


async def test_anthropic_max_tokens_is_truncated_error():
    provider, _ = _anthropic(
        _stream_ok(_anthropic_stream('{"title": "o', stop_reason="max_tokens"))
    )
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "truncated"


async def test_anthropic_refusal_is_reported():
    body = _anthropic_stream(
        "",
        stop_reason="refusal",
        extra_delta={"stop_details": {"type": "refusal", "category": "cyber", "explanation": "x"}},
    )
    provider, _ = _anthropic(_stream_ok(body))
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "refusal"


def _error(status: int, etype: str):
    return lambda req: httpx2.Response(
        status,
        json={"type": "error", "error": {"type": etype, "message": "nope"}},
        headers={"request-id": "req_err"},
    )


@pytest.mark.parametrize(
    ("status", "etype", "code", "retryable"),
    [
        (401, "authentication_error", "authentication", False),
        (403, "permission_error", "permission", False),
        (404, "not_found_error", "bad_request", False),
        (400, "invalid_request_error", "bad_request", False),
        (429, "rate_limit_error", "rate_limited", True),
        (529, "overloaded_error", "overloaded", True),
        (500, "api_error", "provider_error", True),
    ],
)
async def test_anthropic_error_mapping(status, etype, code, retryable):
    provider, _ = _anthropic(_error(status, etype))
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == code
    assert exc_info.value.retryable is retryable
    assert exc_info.value.provider == "anthropic"


async def test_anthropic_connection_error():
    def boom(request):
        raise httpx2.ConnectError("down", request=request)

    provider, _ = _anthropic(boom)
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "connection" and exc_info.value.retryable


def test_extract_output_keeps_only_text_after_fallback_switch():
    content = [
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text='{"partial'),
        SimpleNamespace(
            type="fallback",
            from_=SimpleNamespace(model="claude-opus-5-5"),
            to=SimpleNamespace(model="claude-opus-4-8"),
        ),
        SimpleNamespace(type="text", text=GOOD),
    ]
    text, notes = extract_output(content)
    assert text == GOOD
    assert notes == ["claude-opus-5-5 declined; claude-opus-4-8 continued (server-side fallback)"]


# --------------------------------------------------------------------- OpenAI


def _openai_response(output: list[dict], *, status="completed", incomplete=None) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-test-model",
        "status": status,
        "incomplete_details": incomplete,
        "error": None,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 80,
            "output_tokens": 30,
            "total_tokens": 110,
            "input_tokens_details": {"cached_tokens": 64},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }


def _message(text: str) -> dict:
    return {
        "type": "message",
        "id": "m1",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _openai(responder) -> tuple[OpenAIProvider, Recorder]:
    rec = Recorder(responder)
    client = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(rec))
    provider = OpenAIProvider(
        model="gpt-test-model",
        api_key="sk-test-000000000000000000000",
        max_retries=0,
        http_client=client,
    )
    return provider, rec


async def test_openai_request_shape_and_result():
    provider, rec = _openai(
        lambda r: httpx2.Response(
            200, json=_openai_response([_message(GOOD)]), headers={"x-request-id": "req_o"}
        )
    )
    raw = await _call(provider)
    assert raw.text == GOOD
    assert raw.provider == "openai" and raw.model == "gpt-test-model"
    assert raw.input_tokens == 80 and raw.output_tokens == 30 and raw.cache_read_tokens == 64

    req, body = rec.requests[-1], rec.last_body
    assert req.url.path.endswith("/responses")
    assert body["model"] == "gpt-test-model"
    assert body["instructions"] == "sys"
    assert body["store"] is False
    assert body["max_output_tokens"] == 1000
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["name"] == "Answer"
    assert fmt["schema"]["required"] == ["title", "count", "note"]  # strict: all required
    assert fmt["schema"]["additionalProperties"] is False


async def test_openai_refusal():
    refusal = {
        "type": "message",
        "id": "m1",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "refusal", "refusal": "I can't help with that."}],
    }
    provider, _ = _openai(lambda r: httpx2.Response(200, json=_openai_response([refusal])))
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "refusal"


async def test_openai_incomplete_is_truncated():
    provider, _ = _openai(
        lambda r: httpx2.Response(
            200,
            json=_openai_response(
                [_message('{"ti')], status="incomplete", incomplete={"reason": "max_output_tokens"}
            ),
        )
    )
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "truncated"


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (401, "authentication", False),
        (429, "rate_limited", True),
        (400, "bad_request", False),
        (503, "provider_error", True),
    ],
)
async def test_openai_error_mapping(status, code, retryable):
    provider, _ = _openai(
        lambda r: httpx2.Response(
            status, json={"error": {"message": "nope", "type": "x", "code": None}}
        )
    )
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == code and exc_info.value.retryable is retryable


def test_openai_requires_explicit_model():
    with pytest.raises(AIError) as exc_info:
        OpenAIProvider(model="", api_key="sk-test")
    assert exc_info.value.code == "not_configured"


async def test_anthropic_without_any_credentials_is_not_configured(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", "/nonexistent-anthropic-config")
    calls = []
    client = anthropic.DefaultAsyncHttpxClient(
        transport=httpx2.MockTransport(lambda r: calls.append(r) or httpx2.Response(500))
    )
    try:
        provider = AnthropicProvider(model="claude-opus-5-5", max_retries=0, http_client=client)
    except AIError as exc:  # some SDK versions fail at construction instead
        assert exc.code == "not_configured"
        return
    with pytest.raises(AIError) as exc_info:
        await _call(provider)
    assert exc_info.value.code == "not_configured"
    assert calls == []  # nothing was sent without credentials
