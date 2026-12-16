"""Stage 6: sandbox testing of the current code version.

Only code whose exact version passed static validation is run, and only in the Docker
sandbox against the mock API. One ``TestRun`` row is stored per job. The integration
ends ``ready_for_approval`` when every job passes, otherwise ``test_failed``.
If Docker is unavailable the run fails with an actionable message and the integration
returns to ``validated`` so it can be retried.
"""

from __future__ import annotations

import logging
import time
import uuid

from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Integration, PipelineRun, StageRun, TestRun
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, RunKind, RunStatus
from app.pipeline.code_context import current_code, load_code, validation_passed
from app.pipeline.common import (
    IntegrationNotFound,
    NotReady,
    claim,
    fail_run,
    finish_stage,
    start_stage,
)
from app.sandbox.docker_runner import DockerUnavailable, SandboxError
from app.sandbox.runner import run_sandbox
from app.security.audit import record_audit

logger = logging.getLogger(__name__)


def claim_testing(
    session: Session, integration_id: uuid.UUID, *, actor: str, ip: str | None
) -> tuple[PipelineRun, uuid.UUID, int]:
    if session.get(Integration, integration_id) is None:
        raise IntegrationNotFound
    code = current_code(session, integration_id)
    if not validation_passed(session, integration_id, code):
        raise NotReady(
            f"Code version {code.version} has not passed static validation. "
            "Fix the validation findings first."
        )
    run = claim(
        session,
        integration_id,
        to_status=IntegrationStatus.TESTING,
        stage=PipelineStage.SANDBOX_TESTING,
        kind=RunKind.TESTING,
        actor=actor,
        ip=ip,
        action="testing.started",
        metadata={
            "generation_run_id": str(code.generation_run_id),
            "artifact_version": code.version,
        },
    )
    run.source_run_id = code.generation_run_id
    return run, code.generation_run_id, code.version


def _progress(stage_id: uuid.UUID):
    def report(message: str) -> None:
        with session_scope() as s:
            stage = s.get(StageRun, stage_id)
            stage.output_json = {**(stage.output_json or {}), "progress": message}

    return report


def run_testing(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    generation_run_id: uuid.UUID,
    artifact_version: int,
    actor: str,
    sandbox_factory=None,
) -> bool | None:
    """Background task. Never raises. Returns whether every job passed (None on error).

    ``sandbox_factory`` is None in production (Docker). Tests pass a local stand-in.
    """
    started = time.perf_counter()
    stage_id = start_stage(
        run_id,
        PipelineStage.SANDBOX_TESTING,
        {
            "generation_run_id": str(generation_run_id),
            "artifact_version": artifact_version,
            "mode": "mock",
        },
    )
    try:
        code = load_code(integration_id, generation_run_id, artifact_version)
        report = run_sandbox(
            code.files,
            package=code.package,
            index=code.index,
            plan=code.plan,
            progress=_progress(stage_id),
            sandbox_factory=sandbox_factory,
        )
    except (DockerUnavailable, SandboxError) as exc:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            str(exc),
            actor=actor,
            started=started,
            action="testing.failed",
            integration_status=IntegrationStatus.VALIDATED,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - recorded on the run, never a silent pass
        logger.exception("Sandbox testing failed to run")
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Sandbox testing could not run ({exc.__class__.__name__}: {exc})",
            actor=actor,
            started=started,
            action="testing.failed",
            integration_status=IntegrationStatus.VALIDATED,
        )
        return None

    summary = report.summary()
    with session_scope() as s:
        for job in report.jobs:
            s.add(
                TestRun(
                    run_id=run_id,
                    artifact_version=artifact_version,
                    mode="mock",
                    status=RunStatus.SUCCEEDED if job.passed else RunStatus.FAILED,
                    summary_json=job.summary(),
                    logs=job.logs,
                    exit_code=job.exit_code,
                    duration_ms=job.duration_ms,
                )
            )
        finish_stage(s, stage_id, started, summary)
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.current_stage = None
        if report.passed:
            integration.status = IntegrationStatus.READY_FOR_APPROVAL
            integration.last_error = None
        else:
            failed = [j.job for j in report.jobs if not j.passed]
            integration.status = IntegrationStatus.TEST_FAILED
            integration.last_error = f"Sandbox jobs failed: {', '.join(failed)}."
        record_audit(
            s,
            actor=actor,
            action="testing.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={
                "run_id": str(run_id),
                "generation_run_id": str(generation_run_id),
                "artifact_version": artifact_version,
                "passed": report.passed,
                "mode": "mock",
                "failed_jobs": [j.job for j in report.jobs if not j.passed],
            },
        )
    return report.passed
