"""API contract tests for step 1 endpoints."""

from __future__ import annotations

import uuid

CALENDLY_URL = "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer"


def _create(client, **overrides):
    body = {"name": "Calendly", "doc_url": CALENDLY_URL, "app_name": "Calendly"}
    body.update(overrides)
    return client.post("/api/integrations", json=body, headers={"X-Actor": "alice"})


def test_health_reports_real_db_status(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["database"]["ok"] is True
    assert set(body["config"]) == {
        "ai_provider",
        "anthropic_key_configured",
        "openai_key_configured",
        "credential_encryption_configured",
    }


def test_create_get_list_integration(client):
    r = _create(client)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["status"] == "draft"
    assert created["created_by"] == "alice"
    assert created["doc_url"] == CALENDLY_URL
    uuid.UUID(created["id"])

    r = client.get(f"/api/integrations/{created['id']}")
    assert r.status_code == 200
    assert r.json() == created

    r = client.get("/api/integrations")
    assert r.status_code == 200
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["id"] == created["id"]


def test_get_missing_integration_404(client):
    r = client.get(f"/api/integrations/{uuid.uuid4()}")
    assert r.status_code == 404


def test_invalid_id_422(client):
    assert client.get("/api/integrations/not-a-uuid").status_code == 422


def test_create_rejects_ssrf_urls(client):
    for url in [
        "http://developer.calendly.com/",
        "https://localhost/openapi.json",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/",
        "file:///etc/passwd",
    ]:
        r = _create(client, doc_url=url)
        assert r.status_code == 422, url
    assert client.get("/api/integrations").json()["total"] == 0


def test_create_validates_required_fields(client):
    assert client.post("/api/integrations", json={"doc_url": CALENDLY_URL}).status_code == 422
    assert _create(client, name="").status_code == 422


def test_creation_is_audited(client):
    created = _create(client).json()
    r = client.get("/api/audit-logs", params={"entity_id": created["id"]})
    assert r.status_code == 200
    entries = r.json()["items"]
    assert len(entries) == 1
    assert entries[0]["action"] == "integration.created"
    assert entries[0]["actor"] == "alice"


def test_dashboard_stats_count_real_rows(client):
    empty = client.get("/api/dashboard/stats").json()
    assert empty["total_integrations"] == 0
    assert empty["recent_activity"] == []

    _create(client)
    _create(client, name="Second")
    stats = client.get("/api/dashboard/stats").json()
    assert stats["total_integrations"] == 2
    assert stats["successful_integrations"] == 0
    assert stats["failed_integrations"] == 0
    assert stats["in_progress_integrations"] == 2
    assert len(stats["recent_activity"]) == 2


def test_openapi_schema_lists_step1_routes(client):
    paths = client.get("/openapi.json").json()["paths"]
    for p in [
        "/api/health",
        "/api/integrations",
        "/api/integrations/{integration_id}",
        "/api/dashboard/stats",
        "/api/audit-logs",
    ]:
        assert p in paths
