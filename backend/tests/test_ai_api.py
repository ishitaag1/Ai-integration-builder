"""AI routes: provider status and the connectivity test (with a scripted provider)."""

from __future__ import annotations

import pytest

from app.ai.base import AIError
from app.ai.service import StructuredGenerator
from app.api import ai as ai_api
from tests.test_ai_service import ScriptedProvider


@pytest.fixture()
def use_provider(client):
    def install(provider_or_error):
        def factory(name=None):
            if isinstance(provider_or_error, AIError):
                raise provider_or_error
            return StructuredGenerator(provider_or_error, max_validation_retries=1)

        client.app.dependency_overrides[ai_api.get_generator_factory] = lambda: factory

    ai_api.ai_test_limiter.reset()
    yield install
    client.app.dependency_overrides.clear()
    ai_api.ai_test_limiter.reset()


def _audit(client):
    return [
        e
        for e in client.get("/api/audit-logs").json()["items"]
        if e["action"] == "ai.connectivity_test"
    ]


def test_list_providers(client):
    r = client.get("/api/ai/providers")
    assert r.status_code == 200
    names = [p["name"] for p in r.json()]
    assert names == ["anthropic", "openai"]


def test_connectivity_success(client, use_provider):
    use_provider(ScriptedProvider([{"ok": True, "echo": ai_api.CHECK_TOKEN}]))
    r = client.post("/api/ai/test", json={"provider": "anthropic"})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True and body["model"] == "served-model"
    assert body["input_tokens"] == 100 and body["notes"] == ["note-a"]
    assert _audit(client)[0]["metadata_json"]["ok"] is True


def test_connectivity_wrong_echo_is_not_ok(client, use_provider):
    use_provider(ScriptedProvider([{"ok": True, "echo": "something else"}]))
    body = client.post("/api/ai/test", json={}).json()
    assert body["ok"] is False and body["error"]["code"] == "invalid_output"


def test_connectivity_reports_configuration_error(client, use_provider):
    use_provider(AIError("not_configured", "Set OPENAI_API_KEY", provider="openai"))
    body = client.post("/api/ai/test", json={"provider": "openai"}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "not_configured" and body["provider"] == "openai"
    assert _audit(client)[0]["metadata_json"]["ok"] is False


def test_connectivity_rejects_unknown_provider(client, use_provider):
    assert client.post("/api/ai/test", json={"provider": "gemini"}).status_code == 422


def test_connectivity_is_rate_limited(client, use_provider):
    use_provider(AIError("not_configured", "x", provider="anthropic"))
    codes = [client.post("/api/ai/test", json={}).status_code for _ in range(6)]
    assert codes[:5] == [200] * 5 and codes[5] == 429
