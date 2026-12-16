"""Stages 6-7 through the API: sandbox testing, results, and controlled correction.

The sandbox dependency is replaced by tests/local_sandbox.py (local processes), and the
"AI" is scripted with the hand-written reference modules. Docker itself is covered by
tests/test_sandbox_docker.py.
"""

from __future__ import annotations

import pytest

from app.api import testing as testing_api
from app.codegen.correction import collect_evidence
from app.sandbox.docker_runner import DockerUnavailable
from tests.codegen_fixtures import reference_module
from tests.local_sandbox import LocalSandbox
from tests.test_planning_api import H
from tests.test_validation_api import _generate, _module_with_assert


@pytest.fixture()
def local_sandbox(client):
    client.app.dependency_overrides[testing_api.get_sandbox_factory] = lambda: LocalSandbox
    yield
    client.app.dependency_overrides.pop(testing_api.get_sandbox_factory, None)


def _invented_role() -> dict:
    """Passes Stage 4 and Stage 5 but outputs a value the API never returned."""
    module = reference_module("users")
    old = '"role": get_path(membership, "role"),'
    assert old in module["module_code"]
    module["module_code"] = module["module_code"].replace(old, '"role": "admin",')
    return module


def _status(client, iid) -> str:
    return client.get(f"/api/integrations/{iid}").json()["status"]


def test_validated_code_passes_the_sandbox(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted)
    r = client.post(f"/api/integrations/{iid}/test", headers=H)
    assert r.status_code == 202, r.text
    assert r.json()["artifact_version"] == 1
    assert _status(client, iid) == "ready_for_approval"
    report = client.get(f"/api/integrations/{iid}/test-results").json()
    assert report["passed"] is True and report["run_status"] == "succeeded"
    assert report["mode"] == "mock" and report["artifact_version"] == 1
    assert [j["job"] for j in report["jobs"]] == [
        "unit_tests",
        "connectivity:users",
        "connectivity:usage",
        "errors:rate_limit",
        "errors:unauthorized",
        "errors:server_error",
    ]
    assert all(j["passed"] and j["checks"] for j in report["jobs"])
    assert report["jobs"][0]["details"]["counts"]["passed"] == 27
    assert "sandbox-fake-" not in str(report)  # no credential in stored logs or details
    audit = client.get("/api/audit-logs?limit=200").json()["items"]
    done = next(e for e in audit if e["action"] == "testing.completed")
    assert done["metadata_json"]["passed"] is True and done["metadata_json"]["mode"] == "mock"


def test_failing_checks_are_reported(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted, users_module=_invented_role())
    assert _status(client, iid) == "validated"
    client.post(f"/api/integrations/{iid}/test", headers=H)
    integration = client.get(f"/api/integrations/{iid}").json()
    assert integration["status"] == "test_failed"
    assert "connectivity:users" in integration["last_error"]
    report = client.get(f"/api/integrations/{iid}/test-results").json()
    users = next(j for j in report["jobs"] if j["job"] == "connectivity:users")
    failed = {c["name"] for c in users["checks"] if not c["passed"]}
    assert "output_values" in failed and users["passed"] is False
    assert report["passed"] is False


def test_code_that_failed_validation_is_never_run(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted, users_module=_module_with_assert())
    r = client.post(f"/api/integrations/{iid}/test", headers=H)
    assert r.status_code == 409 and "has not passed static validation" in r.json()["detail"]
    assert client.get(f"/api/integrations/{iid}/test-results").status_code == 404


def test_docker_unavailable_is_reported_and_retryable(client, session, scripted, monkeypatch):
    def no_docker():
        raise DockerUnavailable("Docker is not running. Start Docker Desktop and try again.")

    monkeypatch.setattr("app.sandbox.runner.check_docker", no_docker)
    iid = _generate(client, session, scripted)
    assert client.post(f"/api/integrations/{iid}/test", headers=H).status_code == 202
    assert _status(client, iid) == "validated"  # can be retried
    report = client.get(f"/api/integrations/{iid}/test-results").json()
    assert report["run_status"] == "failed" and report["jobs"] == []
    assert "Start Docker Desktop" in report["run_error"]


def test_correction_fixes_ai_code_then_rechecks(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted, users_module=_invented_role())
    client.post(f"/api/integrations/{iid}/test", headers=H)
    assert _status(client, iid) == "test_failed"

    provider = scripted([reference_module("users")])  # the corrected module
    r = client.post(f"/api/integrations/{iid}/fix", json={}, headers=H)
    assert r.status_code == 202, r.text
    assert r.json()["artifact_version"] == 1

    # The evidence reached the model as untrusted data.
    prompt = provider.calls[0]["messages"][0]["content"]
    assert "output_values" in prompt and "<untrusted_document" in prompt
    assert '"role": "admin"' in prompt  # the current (wrong) code was shown

    corrections = client.get(f"/api/integrations/{iid}/corrections").json()
    assert len(corrections) == 1
    c = corrections[0]
    assert c["run_status"] == "succeeded" and c["from_version"] == 1 and c["new_version"] == 2
    assert c["changed_files"] == ["calendly_integration/users.py"]
    diff = c["diffs"]["calendly_integration/users.py"]
    removed = [ln for ln in diff.splitlines() if ln.startswith("-") and "role" in ln]
    added = [ln for ln in diff.splitlines() if ln.startswith("+") and "role" in ln]
    assert removed and '"role": "admin"' in removed[0]
    assert added and '"role": get_path(membership, "role")' in added[0]
    assert "users" in c["evidence"]["by_category"]

    # Re-validated and re-tested automatically on version 2.
    assert _status(client, iid) == "ready_for_approval"
    assert client.get(f"/api/integrations/{iid}/validation").json()["artifact_version"] == 2
    report = client.get(f"/api/integrations/{iid}/test-results").json()
    assert report["artifact_version"] == 2 and report["passed"] is True
    files = client.get(f"/api/integrations/{iid}/artifacts").json()
    assert {f["version"] for f in files["files"]} == {2}
    detail = client.get(
        f"/api/integrations/{iid}/artifacts/file",
        params={"path": "calendly_integration/users.py"},
    ).json()
    assert "# Corrected by AI after failed checks (code version 2)" in detail["content"]


def test_correction_may_not_drop_tests(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted, users_module=_invented_role())
    client.post(f"/api/integrations/{iid}/test", headers=H)
    weakened = reference_module("users")
    tree_tests = weakened["test_code"].split("\ndef test_")
    weakened["test_code"] = tree_tests[0] + "\ndef test_" + tree_tests[1]  # keep one test
    scripted([weakened, weakened])  # first try and the one allowed retry
    client.post(f"/api/integrations/{iid}/fix", json={}, headers=H)
    c = client.get(f"/api/integrations/{iid}/corrections").json()[0]
    assert c["run_status"] == "failed" and "test functions" in c["error"]
    assert c["new_version"] is None
    assert _status(client, iid) == "test_failed"  # unchanged; nothing was stored


def test_nothing_to_correct(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted)
    scripted([])
    r = client.post(f"/api/integrations/{iid}/fix", json={}, headers=H)
    assert r.status_code == 409 and "nothing to correct" in r.json()["detail"]


def test_validation_failures_in_ai_code_can_be_corrected(client, session, scripted, local_sandbox):
    iid = _generate(client, session, scripted, users_module=_module_with_assert())
    assert _status(client, iid) == "validation_failed"
    provider = scripted([reference_module("users")])
    assert client.post(f"/api/integrations/{iid}/fix", json={}, headers=H).status_code == 202
    assert "S101" in provider.calls[0]["messages"][0]["content"]
    assert _status(client, iid) == "ready_for_approval"


def test_sandbox_status_reports_missing_docker(client, monkeypatch):
    def no_docker():
        raise DockerUnavailable("Docker is not running. Start Docker Desktop and try again.")

    monkeypatch.setattr(testing_api, "check_docker", no_docker)
    body = client.get("/api/sandbox/status").json()
    assert body == {
        "available": False,
        "docker_version": None,
        "mode": "mock",
        "message": "Docker is not running. Start Docker Desktop and try again.",
    }


def test_only_ai_written_files_are_correctable():
    evidence = collect_evidence(
        package="calendly_integration",
        categories={"users", "usage"},
        validation_findings=[
            {
                "rule": "S101",
                "file": "calendly_integration/client.py",
                "line": 3,
                "message": "assert",
            },
            {
                "rule": "S101",
                "file": "calendly_integration/users.py",
                "line": 9,
                "message": "assert",
            },
        ],
        failed_jobs=[
            {
                "job": "errors:server_error",
                "kind": "error_handling",
                "category": "users",
                "checks": [{"name": "retries_then_fails", "passed": False, "message": "no"}],
                "logs": "boom",
            },
            {
                "job": "unit_tests",
                "kind": "unit_tests",
                "checks": [],
                "details": {"failed_tests": ["tests/test_client.py::test_retry"]},
                "logs": "",
            },
        ],
    )
    assert sorted(evidence.by_category) == ["users"]
    assert len(evidence.by_category["users"]) == 2
    assert len(evidence.template_problems) == 2  # client.py finding + test_client failure
