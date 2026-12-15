"""End-to-end Stage 1-2 through the HTTP API, with a fake fetcher (no network)."""

from __future__ import annotations

import json
import uuid

import pytest

from app.api.deps import get_fetcher
from app.docs.safe_fetch import FetchError, UnsafeURLError
from app.models import Integration
from app.models.enums import IntegrationStatus
from app.security.rate_limit import analysis_limiter
from tests.fixtures import RATE_LIMIT_MD, FakeFetcher, sample_spec_bytes

SITE = "https://developer.example-sched.test"
DOC_URL = f"{SITE}/docs/intro"


@pytest.fixture(autouse=True)
def _reset_limiter():
    analysis_limiter.reset()
    yield
    analysis_limiter.reset()


def _site_fetcher() -> FakeFetcher:
    llms = f"- [Rate Limits]({SITE}/docs/rate-limits.md): limits\n".encode()
    return FakeFetcher(
        routes={
            DOC_URL: ("text/html", b'<html><title>Intro</title><a href="/openapi.json">spec</a>'),
            f"{SITE}/openapi.json": ("application/json", sample_spec_bytes()),
            f"{SITE}/llms.txt": ("text/plain", llms),
            f"{SITE}/docs/rate-limits.md": ("text/markdown", RATE_LIMIT_MD),
        }
    )


def _use_fetcher(client, fetcher):
    client.app.dependency_overrides[get_fetcher] = lambda: fetcher


def _create(client) -> str:
    r = client.post(
        "/api/integrations",
        json={"name": "Example", "doc_url": DOC_URL},
        headers={"X-Actor": "alice"},
    )
    assert r.status_code == 201
    return r.json()["id"]


def test_full_analysis_flow(client):
    _use_fetcher(client, _site_fetcher())
    iid = _create(client)

    r = client.post(f"/api/integrations/{iid}/analyze", headers={"X-Actor": "alice"})
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]

    status = client.get(f"/api/integrations/{iid}/analysis").json()
    assert status["integration_status"] == "analyzed"
    assert status["last_error"] is None
    run = status["latest_run"]
    assert run["id"] == run_id and run["status"] == "succeeded"
    stages = {s["stage"]: s for s in run["stages"]}
    assert stages["doc_extraction"]["status"] == "succeeded"
    assert stages["api_understanding"]["status"] == "succeeded"
    bundle = stages["doc_extraction"]["output_json"]
    assert any(src["role"] == "openapi" for src in bundle["sources"])
    assert stages["api_understanding"]["output_json"]["stats"]["endpoint_count"] == 7

    integration = client.get(f"/api/integrations/{iid}").json()
    assert integration["app_name"] == "Example Scheduling API"  # identified from the spec

    summary = client.get(f"/api/integrations/{iid}/spec").json()
    assert summary["version"] == 1 and summary["view"] == "summary"
    assert all(r["schema"] is None for e in summary["spec"]["endpoints"] for r in e["responses"])
    assert summary["spec"]["rate_limits"]["documented"] is True

    full = client.get(f"/api/integrations/{iid}/spec", params={"view": "full"}).json()
    memberships = next(e for e in full["spec"]["endpoints"] if e["id"] == "list-memberships")
    assert memberships["responses"][0]["schema"] is not None

    one = client.get(f"/api/integrations/{iid}/spec/endpoints/list-memberships").json()
    assert one["endpoint"]["pagination"]["style"] == "cursor"
    assert client.get(f"/api/integrations/{iid}/spec/endpoints/missing").status_code == 404

    sources = client.get(f"/api/integrations/{iid}/sources").json()
    kinds = {s["kind"] for s in sources}
    assert {"html", "openapi", "llms_index", "markdown"} <= kinds
    assert all("content" not in s for s in sources)

    actions = [
        e["action"]
        for e in client.get("/api/audit-logs", params={"entity_id": iid}).json()["items"]
    ]
    assert actions[:2] == ["analysis.completed", "analysis.started"]


def test_reanalysis_creates_new_spec_version(client):
    _use_fetcher(client, _site_fetcher())
    iid = _create(client)
    client.post(f"/api/integrations/{iid}/analyze")
    client.post(f"/api/integrations/{iid}/analyze")
    assert client.get(f"/api/integrations/{iid}/spec").json()["version"] == 2


def test_fetch_failure_is_recorded_as_failure(client):
    _use_fetcher(client, FakeFetcher(errors={DOC_URL: FetchError("timeout", "took too long")}))
    iid = _create(client)
    assert client.post(f"/api/integrations/{iid}/analyze").status_code == 202

    status = client.get(f"/api/integrations/{iid}/analysis").json()
    assert status["integration_status"] == "failed"
    assert "timeout" in status["last_error"]
    stage = status["latest_run"]["stages"][0]
    assert stage["stage"] == "doc_extraction" and stage["status"] == "failed"
    assert len(status["latest_run"]["stages"]) == 1  # Stage 2 never ran
    assert client.get(f"/api/integrations/{iid}/spec").status_code == 404
    stats = client.get("/api/dashboard/stats").json()
    assert stats["failed_integrations"] == 1


def test_ssrf_at_fetch_time_is_recorded(client):
    _use_fetcher(
        client,
        FakeFetcher(
            errors={
                DOC_URL: UnsafeURLError(
                    "resolves_to_private_address",
                    "Host resolves to a non-public address (10.0.0.1)",
                )
            }
        ),
    )
    iid = _create(client)
    client.post(f"/api/integrations/{iid}/analyze")
    status = client.get(f"/api/integrations/{iid}/analysis").json()
    assert status["integration_status"] == "failed"
    assert "resolves_to_private_address" in status["last_error"]


def test_no_spec_found_reports_blocking_gap(client):
    _use_fetcher(client, FakeFetcher(routes={DOC_URL: ("text/html", b"<html>prose</html>")}))
    iid = _create(client)
    client.post(f"/api/integrations/{iid}/analyze")
    spec = client.get(f"/api/integrations/{iid}/spec").json()["spec"]
    assert spec["extraction_method"] == "none"
    assert any(g["id"] == "no_openapi_spec" and g["severity"] == "blocking" for g in spec["gaps"])


def test_concurrent_analysis_rejected(client, session):
    _use_fetcher(client, _site_fetcher())
    iid = _create(client)
    integration = session.get(Integration, uuid.UUID(iid))
    integration.status = IntegrationStatus.ANALYZING
    session.commit()
    r = client.post(f"/api/integrations/{iid}/analyze")
    assert r.status_code == 409


def test_analyze_unknown_integration_404(client):
    _use_fetcher(client, _site_fetcher())
    r = client.post("/api/integrations/00000000-0000-0000-0000-000000000000/analyze")
    assert r.status_code == 404


def test_spec_before_analysis_404(client):
    iid = _create(client)
    assert client.get(f"/api/integrations/{iid}/spec").status_code == 404
    assert client.get(f"/api/integrations/{iid}/analysis").json()["latest_run"] is None


def test_analyze_is_rate_limited(client):
    _use_fetcher(client, _site_fetcher())
    iid = _create(client)
    codes = [client.post(f"/api/integrations/{iid}/analyze").status_code for _ in range(11)]
    assert codes[:10] == [202] * 10
    assert codes[10] == 429


def test_bad_view_parameter_422(client):
    iid = _create(client)
    assert client.get(f"/api/integrations/{iid}/spec", params={"view": "all"}).status_code == 422


def test_endpoint_lookup_for_ids_without_operation_id(client):
    """Without an operationId the id is "METHOD /path", which contains a space and slashes."""
    spec = json.loads(sample_spec_bytes())
    spec["paths"]["/teams/{team_id}/members"] = {
        "get": {"responses": {"200": {"description": "ok"}}}
    }
    _use_fetcher(
        client, FakeFetcher(routes={DOC_URL: ("application/json", json.dumps(spec).encode())})
    )
    iid = _create(client)
    client.post(f"/api/integrations/{iid}/analyze")
    r = client.get(f"/api/integrations/{iid}/spec/endpoints/GET%20/teams/%7Bteam_id%7D/members")
    assert r.status_code == 200, r.text
    assert r.json()["endpoint"]["path"] == "/teams/{team_id}/members"
