"""Configuration -> plan -> review -> generation -> artifacts, through the HTTP API.

The AI provider is scripted (no network). Background tasks run synchronously inside the
TestClient request, so every state below is real database state, not mocked responses.
"""

from __future__ import annotations

import uuid

import pytest

from app.ai.base import AIError
from app.models import ApiSpecVersion, Integration
from app.models.enums import IntegrationStatus
from tests.codegen_fixtures import calendly_spec_json, plan_json, reference_module

H = {"X-Actor": "reviewer@example.com"}


def _integration_with_spec(client, session) -> str:
    r = client.post(
        "/api/integrations",
        json={"name": "Calendly", "doc_url": "https://developer.calendly.com/"},
        headers=H,
    )
    integration_id = r.json()["id"]
    session.add(
        ApiSpecVersion(
            integration_id=uuid.UUID(integration_id), version=1, spec_json=calendly_spec_json()
        )
    )
    integration = session.get(Integration, uuid.UUID(integration_id))
    integration.status = IntegrationStatus.ANALYZED
    integration.app_name = "Calendly API"
    session.commit()
    return integration_id


def _configure(client, iid, **extra):
    body = {"data_categories": ["users", "usage"], **extra}
    return client.put(f"/api/integrations/{iid}/config", json=body, headers=H)


def _audit_actions(client):
    return [e["action"] for e in client.get("/api/audit-logs?limit=200").json()["items"]]


def test_full_flow_config_plan_approve_generate(client, session, scripted):
    iid = _integration_with_spec(client, session)
    assert _configure(client, iid).status_code == 200

    provider = scripted([plan_json()])
    r = client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    assert r.status_code == 202, r.text
    plan = client.get(f"/api/integrations/{iid}/plan").json()
    assert plan["status"] == "pending_review" and plan["version"] == 1
    assert plan["inferred_items"] == [{"where": "usage", "assumption_id": "A1"}]
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "plan_review"
    # The planner saw the real catalog and the requested categories.
    assert (
        "organizations_list-organization-memberships" in provider.calls[0]["messages"][0]["content"]
    )

    # Generation is refused before approval.
    scripted([])
    r = client.post(f"/api/integrations/{iid}/generate", json={}, headers=H)
    assert r.status_code == 409 and "approved plan" in r.json()["detail"]

    # Approval requires every assumption to be accepted explicitly.
    r = client.post(f"/api/integrations/{iid}/plans/1/approve", json={}, headers=H)
    assert r.status_code == 409 and r.json()["detail"]["missing"] == ["A1"]
    r = client.post(
        f"/api/integrations/{iid}/plans/1/approve",
        json={"accepted_assumptions": ["A1"], "note": "Scheduled events are fine as usage."},
        headers=H,
    )
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert r.json()["reviewed_by"] == H["X-Actor"]

    provider = scripted([reference_module("users"), reference_module("usage")])
    r = client.post(f"/api/integrations/{iid}/generate", json={}, headers=H)
    assert r.status_code == 202, r.text
    # Static validation (Stage 5) runs automatically after generation.
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "validated"
    # The coder prompt carries the accepted assumption.
    assert '"id": "A1"' in provider.calls[1]["messages"][0]["content"]

    listing = client.get(f"/api/integrations/{iid}/artifacts").json()
    assert listing["package"] == "calendly_integration"
    by_path = {f["path"]: f for f in listing["files"]}
    assert by_path["calendly_integration/users.py"]["generated_by"] == "ai"
    assert by_path["calendly_integration/client.py"]["generated_by"] == "template"
    assert by_path["calendly_integration/usage.py"]["endpoints_used"] == [
        "scheduledEvents_list-scheduled-events",
        "users_get-current-user",
    ]
    content = client.get(
        f"/api/integrations/{iid}/artifacts/file",
        params={"path": "calendly_integration/users.py"},
    ).json()
    assert "def fetch_users(" in content["content"]
    assert (
        client.get(
            f"/api/integrations/{iid}/artifacts/file", params={"path": "../etc/passwd"}
        ).status_code
        == 404
    )

    runs = client.get(f"/api/integrations/{iid}/runs").json()
    assert [r["kind"] for r in runs] == ["validation", "generation", "planning"]
    assert all(r["status"] == "succeeded" for r in runs)
    actions = _audit_actions(client)
    for expected in (
        "config.saved",
        "planning.started",
        "planning.completed",
        "plan.approved",
        "generation.started",
        "generation.completed",
        "validation.started",
        "validation.completed",
    ):
        assert expected in actions


def test_invalid_plan_is_repaired_then_failure_is_recorded(client, session, scripted):
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    bad = plan_json()
    bad["categories"][0]["steps"][1]["endpoint_id"] = "users_list-everyone"
    provider = scripted([bad, bad])
    r = client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    assert r.status_code == 202
    assert len(provider.calls) == 2
    assert "users_list-everyone" in provider.calls[1]["messages"][-1]["content"]
    integration = client.get(f"/api/integrations/{iid}").json()
    assert integration["status"] == "failed"
    assert client.get(f"/api/integrations/{iid}/plan").status_code == 404
    run = client.get(f"/api/integrations/{iid}/runs").json()[0]
    assert run["status"] == "failed" and "invalid_output" in run["stages"][-1]["error"]
    assert len(run["stages"][-1]["output_json"]["attempts"]) == 2


def test_reject_returns_to_configured_and_replan_uses_feedback(client, session, scripted):
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    scripted([plan_json()])
    client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    r = client.post(
        f"/api/integrations/{iid}/plans/1/reject",
        json={"feedback": "Use the activity log for usage."},
        headers=H,
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "configured"

    provider = scripted([plan_json()])
    client.post(
        f"/api/integrations/{iid}/plan",
        json={"feedback": "Use the activity log for usage."},
        headers=H,
    )
    assert "Use the activity log for usage." in provider.calls[0]["messages"][0]["content"]
    assert client.get(f"/api/integrations/{iid}/plan").json()["version"] == 2
    versions = client.get(f"/api/integrations/{iid}/plans").json()
    assert [(p["version"], p["status"]) for p in versions] == [
        (2, "pending_review"),
        (1, "rejected"),
    ]


def test_changing_config_supersedes_open_plans(client, session, scripted):
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    scripted([plan_json()])
    client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    r = _configure(client, iid, data_categories=["users"])
    assert r.status_code == 200 and r.json()["superseded_plans"] == 1
    assert client.get(f"/api/integrations/{iid}/plan").json()["status"] == "superseded"
    r = client.post(
        f"/api/integrations/{iid}/plans/1/approve", json={"accepted_assumptions": ["A1"]}, headers=H
    )
    assert r.status_code == 409


def test_planning_needs_spec_and_config(client, session, scripted):
    scripted([])
    r = client.post(
        "/api/integrations", json={"name": "X", "doc_url": "https://example.com/"}, headers=H
    )
    iid = r.json()["id"]
    assert (
        client.put(
            f"/api/integrations/{iid}/config", json={"data_categories": ["users"]}, headers=H
        ).status_code
        == 409
    )
    iid = _integration_with_spec(client, session)
    r = client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    assert r.status_code == 409


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({"data_categories": ["Users!"]}, "lowercase letters"),
        ({"data_categories": ["client"]}, "reserved"),
        ({"data_categories": ["users", "users"]}, "unique"),
        ({"data_categories": []}, "at least 1"),
        ({"data_categories": ["users"], "language": "go"}, "python"),
        ({"data_categories": ["users"], "read_only": False}, "Input should be True"),
    ],
)
def test_config_validation(client, session, body, fragment):
    iid = _integration_with_spec(client, session)
    r = client.put(f"/api/integrations/{iid}/config", json=body, headers=H)
    assert r.status_code == 422
    assert fragment in r.text


def test_config_rejects_undocumented_auth_scheme(client, session):
    iid = _integration_with_spec(client, session)
    r = _configure(client, iid, auth_scheme="magic_link")
    assert r.status_code == 422 and "not documented" in r.text
    r = _configure(client, iid, auth_scheme="personal_access_token")
    assert r.status_code == 200 and r.json()["auth_scheme"] == "personal_access_token"


def test_unconfigured_provider_returns_503(client, session, scripted):
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    scripted(AIError("not_configured", "ANTHROPIC_API_KEY is not set", provider="anthropic"))
    r = client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "not_configured"
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "configured"


def test_plan_endpoint_is_rate_limited(client, session, scripted):
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    scripted([])
    codes = [
        client.post(f"/api/integrations/{iid}/plan", json={}, headers=H).status_code
        for _ in range(7)
    ]
    assert codes[-1] == 429


def test_unknown_integration_404(client):
    missing = uuid.uuid4()
    assert client.get(f"/api/integrations/{missing}/plan").status_code == 404
    assert client.get(f"/api/integrations/{missing}/artifacts").status_code == 404
