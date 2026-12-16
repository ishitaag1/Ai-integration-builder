"""Is the current code ready for production? Computed from stored results, never assumed.

Blocking checks must all pass before a deployment can be requested or approved. Warnings
are shown to the approver but do not block (for example: tested against a mock API only).
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deployment.permissions import permission_summary
from app.deployment.registry import sha256
from app.models import (
    ApiSpecVersion,
    GeneratedArtifact,
    Integration,
    IntegrationPlan,
    TestRun,
)
from app.models.enums import RunKind, RunStatus
from app.pipeline.code_context import current_code, latest_run_for, stage_output
from app.pipeline.common import BUSY_STATES, NotReady
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan as PlanModel
from app.schemas.api_spec import ApiSpec


@dataclass
class ReadinessCheck:
    name: str
    passed: bool
    message: str
    blocking: bool = True


@dataclass
class Readiness:
    ready: bool
    checks: list[ReadinessCheck]
    generation_run_id: uuid.UUID | None = None
    artifact_version: int | None = None
    plan_version: int | None = None
    validation_run_id: uuid.UUID | None = None
    testing_run_id: uuid.UUID | None = None
    permissions: dict | None = None
    manifest: list[dict] = field(default_factory=list)

    def snapshot(self) -> dict:
        """What the approver saw; stored on the deployment."""
        data = asdict(self)
        for key in ("generation_run_id", "validation_run_id", "testing_run_id"):
            data[key] = str(data[key]) if data[key] else None
        return data


def compute_readiness(session: Session, integration_id: uuid.UUID) -> Readiness:
    integration = session.get(Integration, integration_id)
    checks: list[ReadinessCheck] = []

    def add(name: str, passed: bool, message: str, blocking: bool = True) -> None:
        checks.append(ReadinessCheck(name, passed, message, blocking))

    add(
        "not_busy",
        integration.status not in BUSY_STATES,
        "No pipeline step is running."
        if integration.status not in BUSY_STATES
        else f"A pipeline step is running ({integration.status.value}); wait for it to finish.",
    )
    try:
        code = current_code(session, integration_id)
    except NotReady as exc:
        add("code", False, str(exc))
        return Readiness(ready=False, checks=checks)
    result = Readiness(
        ready=False,
        checks=checks,
        generation_run_id=code.generation_run_id,
        artifact_version=code.version,
        plan_version=code.plan_version,
    )
    add("plan_approved", True, f"Code comes from approved plan version {code.plan_version}.")

    plan_row = session.scalar(
        select(IntegrationPlan).where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.version == code.plan_version,
        )
    )
    plan = PlanModel.model_validate(plan_row.plan_json)
    open_assumptions = sorted({a.id for a in plan.assumptions} - set(plan_row.accepted_assumptions))
    add(
        "assumptions_accepted",
        not open_assumptions,
        f"All {len(plan.assumptions)} assumption(s) were accepted by a reviewer."
        if not open_assumptions
        else f"Assumptions not accepted: {', '.join(open_assumptions)}.",
    )

    validation = latest_run_for(session, integration_id, RunKind.VALIDATION, code)
    v_passed = bool(
        validation
        and validation.status == RunStatus.SUCCEEDED
        and stage_output(validation).get("passed") is True
    )
    result.validation_run_id = validation.id if validation else None
    add(
        "static_validation",
        v_passed,
        f"Code version {code.version} passed static validation."
        if v_passed
        else f"Code version {code.version} has not passed static validation.",
    )

    testing = latest_run_for(session, integration_id, RunKind.TESTING, code)
    jobs = (
        session.scalars(select(TestRun).where(TestRun.run_id == testing.id)).all()
        if testing
        else []
    )
    t_passed = bool(
        testing
        and testing.status == RunStatus.SUCCEEDED
        and stage_output(testing).get("passed") is True
        and jobs
        and all(j.status == RunStatus.SUCCEEDED for j in jobs)
    )
    result.testing_run_id = testing.id if testing else None
    add(
        "sandbox_tests",
        t_passed,
        f"All {len(jobs)} sandbox jobs passed for code version {code.version}."
        if t_passed
        else f"Code version {code.version} has not passed sandbox tests"
        + (" (the latest run failed)." if testing else " (not tested yet)."),
    )

    rows = session.scalars(
        select(GeneratedArtifact)
        .where(
            GeneratedArtifact.run_id == code.generation_run_id,
            GeneratedArtifact.version == code.version,
        )
        .order_by(GeneratedArtifact.path)
    ).all()
    tampered = [r.path for r in rows if sha256(r.content) != r.sha256]
    add(
        "file_integrity",
        bool(rows) and not tampered,
        f"{len(rows)} files match their recorded hashes."
        if not tampered
        else f"Stored files changed after generation: {', '.join(tampered[:5])}.",
    )
    result.manifest = [
        {"path": r.path, "sha256": r.sha256, "generated_by": r.generated_by} for r in rows
    ]

    spec_row = session.scalar(
        select(ApiSpecVersion).where(
            ApiSpecVersion.integration_id == integration_id,
            ApiSpecVersion.version == plan_row.spec_version,
        )
    )
    index = SpecIndex.build(ApiSpec.model_validate(spec_row.spec_json))
    permissions = permission_summary(index, plan)
    result.permissions = permissions
    read_only = permissions["access"] == "read-only"
    add(
        "read_only",
        read_only,
        f"Only GET requests to {len(permissions['endpoints'])} documented endpoint(s)."
        if read_only
        else "The plan includes write operations, which this studio does not deploy.",
    )

    add(
        "live_api_check",
        False,
        "Tested against a mock API built from the documentation, not the live API. "
        "Run it once with a read-only credential before relying on its output.",
        blocking=False,
    )
    if plan.documentation_gaps:
        add(
            "documentation_gaps",
            False,
            "Documentation gaps recorded in the plan: " + "; ".join(plan.documentation_gaps),
            blocking=False,
        )
    unsupported = [c.category for c in plan.categories if not c.supported]
    if unsupported:
        add(
            "unsupported_categories",
            False,
            f"Not supported by the documented API and not deployed: {', '.join(unsupported)}.",
            blocking=False,
        )

    result.ready = all(c.passed for c in checks if c.blocking)
    return result
