"""Stage 5 through the API: automatic validation after generation, manual re-runs, reports."""

from __future__ import annotations

from tests.codegen_fixtures import plan_json, reference_module
from tests.test_planning_api import H, _configure, _integration_with_spec


def _generate(client, session, scripted, users_module=None) -> str:
    iid = _integration_with_spec(client, session)
    _configure(client, iid)
    scripted([plan_json()])
    client.post(f"/api/integrations/{iid}/plan", json={}, headers=H)
    client.post(
        f"/api/integrations/{iid}/plans/1/approve",
        json={"accepted_assumptions": ["A1"]},
        headers=H,
    )
    scripted([users_module or reference_module("users"), reference_module("usage")])
    r = client.post(f"/api/integrations/{iid}/generate", json={}, headers=H)
    assert r.status_code == 202, r.text
    return iid


def _module_with_assert() -> dict:
    """Passes Stage 4's checks (imports, endpoints, fields) but has a lint security issue."""
    module = reference_module("users")
    module["module_code"] = module["module_code"].replace(
        "    me = client.call(CURRENT_USER)\n",
        "    me = client.call(CURRENT_USER)\n    assert me, 'empty response'\n",
    )
    return module


def test_clean_code_is_validated_automatically(client, session, scripted):
    iid = _generate(client, session, scripted)
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "validated"
    report = client.get(f"/api/integrations/{iid}/validation").json()
    assert report["passed"] is True and report["errors"] == 0
    assert report["run_status"] == "succeeded"
    assert report["artifact_version"] == 1 and report["generation_run_id"]
    assert [c["tool"] for c in report["checks"]] == [
        "syntax",
        "policy",
        "secrets",
        "integrity",
        "ruff_lint",
        "ruff_format",
    ]
    assert all(c["passed"] for c in report["checks"])
    assert report["ruff_version"].startswith("ruff ")


def test_blocking_findings_are_reported_with_location(client, session, scripted):
    iid = _generate(client, session, scripted, users_module=_module_with_assert())
    integration = client.get(f"/api/integrations/{iid}").json()
    assert integration["status"] == "validation_failed"
    assert "blocking problem" in integration["last_error"]
    report = client.get(f"/api/integrations/{iid}/validation").json()
    assert report["passed"] is False and report["errors"] >= 1
    lint = next(c for c in report["checks"] if c["tool"] == "ruff_lint")
    assert lint["passed"] is False
    s101 = [f for f in lint["findings"] if f["rule"] == "S101"]
    assert s101 and s101[0]["file"] == "calendly_integration/users.py" and s101[0]["line"]
    assert s101[0]["severity"] == "error"
    audit = client.get("/api/audit-logs?limit=200").json()["items"]
    completed = next(e for e in audit if e["action"] == "validation.completed")
    assert completed["metadata_json"]["passed"] is False


def test_manual_revalidation_creates_a_new_run(client, session, scripted):
    iid = _generate(client, session, scripted)
    first = client.get(f"/api/integrations/{iid}/validation").json()["run_id"]
    r = client.post(f"/api/integrations/{iid}/validate", headers=H)
    assert r.status_code == 202, r.text
    assert r.json()["artifact_version"] == 1
    second = client.get(f"/api/integrations/{iid}/validation").json()
    assert second["run_id"] != first and second["passed"] is True
    runs = client.get(f"/api/integrations/{iid}/runs", params={"kind": "validation"}).json()
    assert len(runs) == 2


def test_validation_needs_generated_code(client, session, scripted):
    iid = _integration_with_spec(client, session)
    r = client.post(f"/api/integrations/{iid}/validate", headers=H)
    assert r.status_code == 409 and "Generate code first" in r.json()["detail"]
    assert client.get(f"/api/integrations/{iid}/validation").status_code == 404


def test_code_from_a_superseded_plan_is_not_validated(client, session, scripted):
    iid = _generate(client, session, scripted)
    _configure(client, iid, data_categories=["users"])  # supersedes the approved plan
    r = client.post(f"/api/integrations/{iid}/validate", headers=H)
    assert r.status_code == 409 and "no longer approved" in r.json()["detail"]


def test_validate_is_rate_limited(client, session, scripted):
    iid = _generate(client, session, scripted)
    codes = [
        client.post(f"/api/integrations/{iid}/validate", headers=H).status_code for _ in range(11)
    ]
    assert codes[:10] == [202] * 10 and codes[10] == 429
