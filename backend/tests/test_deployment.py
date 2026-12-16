"""Step 7: readiness, human approval, release publishing and rollback.

Code reaches ``ready_for_approval`` through the real Stage 5 checks and the local sandbox
stand-in (tests/local_sandbox.py) with the hand-written reference modules.
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from app.deployment.permissions import permission_summary
from app.models import GeneratedArtifact
from tests.codegen_fixtures import calendly_index, reference_module, reference_plan
from tests.local_sandbox import LocalSandbox
from tests.test_planning_api import H
from tests.test_validation_api import _generate

ALICE = {"X-Actor": "alice@example.com"}
BOB = {"X-Actor": "bob@example.com"}
ACK = {"acknowledged_permissions": True}


@pytest.fixture()
def local_sandbox(client):
    from app.api import testing as testing_api

    client.app.dependency_overrides[testing_api.get_sandbox_factory] = lambda: LocalSandbox
    yield
    client.app.dependency_overrides.pop(testing_api.get_sandbox_factory, None)


def _ready(client, session, scripted, users_module=None) -> str:
    iid = _generate(client, session, scripted, users_module=users_module)
    assert client.post(f"/api/integrations/{iid}/test", headers=H).status_code == 202
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "ready_for_approval"
    return iid


def _deploy(client, iid) -> dict:
    r = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE)
    assert r.status_code == 201, r.text
    r = client.post(
        f"/api/integrations/{iid}/deployments/{r.json()['id']}/approve", json=ACK, headers=BOB
    )
    assert r.status_code == 200, r.text
    return r.json()


def _revised_users() -> dict:
    module = reference_module("users")
    module["module_code"] = "# Revised release.\n" + module["module_code"]
    return module


# ------------------------------------------------------------------ permission summary


def test_permission_summary_comes_from_the_plan_and_spec():
    summary = permission_summary(calendly_index(), reference_plan())
    assert summary["access"] == "read-only"
    assert summary["network_destinations"] == ["api.calendly.com"]
    assert summary["authentication"]["config_keys"] == ["CALENDLY_ACCESS_TOKEN"]
    assert summary["authentication"]["credentials_stored_in_release"] is False
    assert {e["method"] for e in summary["endpoints"]} == {"GET"}
    ids = {e["endpoint_id"] for e in summary["endpoints"]}
    assert "organizations_list-organization-memberships" in ids
    users = next(d for d in summary["data_collected"] if d["category"] == "users")
    flags = {f["name"]: f["likely_personal_data"] for f in users["fields"]}
    assert flags["email"] is True and flags["name"] is True and flags["role"] is False
    if not summary["scopes"]["documented"]:
        assert "narrowest credential" in summary["scopes"]["note"]


# ------------------------------------------------------------------ readiness gate


def test_untested_code_is_not_ready(client, session, scripted):
    iid = _generate(client, session, scripted)
    body = client.get(f"/api/integrations/{iid}/deployment/readiness").json()
    assert body["ready"] is False
    checks = {c["name"]: c for c in body["checks"]}
    assert checks["static_validation"]["passed"] is True
    assert checks["sandbox_tests"]["passed"] is False
    assert "not tested yet" in checks["sandbox_tests"]["message"]
    assert checks["read_only"]["passed"] is True
    assert checks["live_api_check"]["blocking"] is False
    assert body["permissions"]["access"] == "read-only"
    r = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE)
    assert r.status_code == 409 and "sandbox tests" in r.json()["detail"]


# ------------------------------------------------------------------ approval and publishing


def test_second_person_approves_and_release_is_published(
    client, session, scripted, local_sandbox, _release_registry
):
    iid = _ready(client, session, scripted)
    body = client.get(f"/api/integrations/{iid}/deployment/readiness").json()
    assert body["ready"] is True and body["artifact_version"] == 1

    r = client.post(f"/api/integrations/{iid}/deployments", json={"notes": "v1"}, headers=ALICE)
    assert r.status_code == 201, r.text
    dep = r.json()
    assert dep["status"] == "pending_approval" and dep["requested_by"] == "alice@example.com"
    assert dep["readiness"]["permissions"]["access"] == "read-only"
    url = f"/api/integrations/{iid}/deployments/{dep['id']}/approve"

    # The requester cannot approve, and the permission summary must be acknowledged.
    r = client.post(url, json=ACK, headers=ALICE)
    assert r.status_code == 403 and "cannot approve" in r.json()["detail"]
    r = client.post(url, json={"acknowledged_permissions": False}, headers=BOB)
    assert r.status_code == 403 and "permission summary" in r.json()["detail"]
    # Only one pending request at a time.
    r = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE)
    assert r.status_code == 409 and "already waiting" in r.json()["detail"]

    r = client.post(url, json={**ACK, "notes": "looks good"}, headers=BOB)
    assert r.status_code == 200, r.text
    dep = r.json()
    assert dep["status"] == "deployed" and dep["approved_by"] == "bob@example.com"
    assert dep["active"] is True and dep["deployed_at"]
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "deployed"

    # The release holds exactly the tested files, with matching hashes.
    release = _release_registry / iid / dep["id"]
    manifest = json.loads((release / "release.json").read_text(encoding="utf-8"))
    rows = session.scalars(select(GeneratedArtifact).where(GeneratedArtifact.version == 1)).all()
    assert {f["path"]: f["sha256"] for f in manifest["files"]} == {r.path: r.sha256 for r in rows}
    assert manifest["approved_by"] == "bob@example.com"
    assert manifest["requested_by"] == "alice@example.com"
    assert (_release_registry / iid / "ACTIVE").read_text() == dep["id"]
    assert "sandbox-fake-" not in (release / ".env.example").read_text(encoding="utf-8")

    # Already deployed: nothing new to request.
    r = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE)
    assert r.status_code == 409 and "already deployed" in r.json()["detail"]

    actions = [e["action"] for e in client.get("/api/audit-logs?limit=200").json()["items"]]
    for action in ("deployment.requested", "deployment.approved", "deployment.deployed"):
        assert action in actions


def test_rejected_request_publishes_nothing(
    client, session, scripted, local_sandbox, _release_registry
):
    iid = _ready(client, session, scripted)
    dep = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE).json()
    r = client.post(
        f"/api/integrations/{iid}/deployments/{dep['id']}/reject",
        json={"reason": "Needs a live check first"},
        headers=BOB,
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert "Needs a live check first" in r.json()["notes"]
    r = client.post(
        f"/api/integrations/{iid}/deployments/{dep['id']}/approve", json=ACK, headers=BOB
    )
    assert r.status_code == 409
    assert not (_release_registry / iid).exists()
    assert client.get(f"/api/integrations/{iid}").json()["status"] == "ready_for_approval"


def test_files_changed_after_the_request_block_approval(
    client, session, scripted, local_sandbox, _release_registry
):
    iid = _ready(client, session, scripted)
    dep = client.post(f"/api/integrations/{iid}/deployments", json={}, headers=ALICE).json()
    row = session.scalar(select(GeneratedArtifact).where(GeneratedArtifact.path.like("%/users.py")))
    row.content += "\n# tampered\n"
    session.commit()
    r = client.post(
        f"/api/integrations/{iid}/deployments/{dep['id']}/approve", json=ACK, headers=BOB
    )
    assert r.status_code == 409 and "changed after generation" in r.json()["detail"]
    assert not (_release_registry / iid).exists()


# ------------------------------------------------------------------ rollback


def test_rollback_restores_the_previous_release(
    client, session, scripted, local_sandbox, _release_registry
):
    iid = _ready(client, session, scripted)
    first = _deploy(client, iid)
    r = client.post(
        f"/api/integrations/{iid}/deployments/rollback", json={"reason": "test"}, headers=BOB
    )
    assert r.status_code == 409 and "no earlier release" in r.json()["detail"]

    # A second, different release.
    scripted([_revised_users(), reference_module("usage")])
    assert client.post(f"/api/integrations/{iid}/generate", json={}, headers=H).status_code == 202
    assert client.post(f"/api/integrations/{iid}/test", headers=H).status_code == 202
    second = _deploy(client, iid)
    history = {d["id"]: d for d in client.get(f"/api/integrations/{iid}/deployments").json()}
    assert history[first["id"]]["status"] == "superseded"
    assert history[second["id"]]["active"] is True

    r = client.post(
        f"/api/integrations/{iid}/deployments/rollback",
        json={"reason": "Revised release misbehaves"},
        headers=BOB,
    )
    assert r.status_code == 200, r.text
    restored = r.json()
    assert restored["status"] == "deployed" and restored["active"] is True
    assert restored["restored_from_id"] == first["id"]
    assert restored["rolled_back_from_id"] == second["id"]
    assert restored["approved_by"] == "bob@example.com"  # original approval carried over
    history = {d["id"]: d for d in client.get(f"/api/integrations/{iid}/deployments").json()}
    assert history[second["id"]]["status"] == "rolled_back"

    def files(dep_id):
        root = _release_registry / iid / dep_id
        manifest = json.loads((root / "release.json").read_text(encoding="utf-8"))
        return {f["path"]: f["sha256"] for f in manifest["files"]}

    assert files(restored["id"]) == files(first["id"]) != files(second["id"])
    users = next(p for p in files(restored["id"]) if p.endswith("/users.py"))
    assert "# Revised release." not in (_release_registry / iid / restored["id"] / users).read_text(
        encoding="utf-8"
    )
    assert (_release_registry / iid / "ACTIVE").read_text() == restored["id"]

    # The rolled-back release is not picked by default...
    r = client.post(
        f"/api/integrations/{iid}/deployments/rollback", json={"reason": "again"}, headers=BOB
    )
    assert r.status_code == 409
    # ...and a release modified on disk is refused.
    (_release_registry / iid / second["id"] / users).write_text("broken", encoding="utf-8")
    r = client.post(
        f"/api/integrations/{iid}/deployments/rollback",
        json={"reason": "roll forward", "target_deployment_id": second["id"]},
        headers=BOB,
    )
    assert r.status_code == 409 and "modified after publishing" in r.json()["detail"]
    audit = client.get("/api/audit-logs?limit=200").json()["items"]
    rolled = next(e for e in audit if e["action"] == "deployment.rolled_back")
    assert rolled["metadata_json"]["restored_from"] == first["id"]


def test_unknown_deployment_is_404(client, session, scripted):
    iid = _generate(client, session, scripted)
    r = client.post(
        f"/api/integrations/{iid}/deployments/{uuid.uuid4()}/approve", json=ACK, headers=BOB
    )
    assert r.status_code == 404
