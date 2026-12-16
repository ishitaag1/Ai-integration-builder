"""Stage 5: static validation of the latest generated code.

Checks run on the stored artifacts only: nothing is imported or executed. One
``ValidationResult`` row is stored per check. The integration ends ``validated`` when no
check reports an error, otherwise ``validation_failed`` (which blocks sandbox testing).
"""

from __future__ import annotations

import logging
import time
import uuid

from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import (
    Integration,
    PipelineRun,
    ValidationResult,
)
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, RunKind, RunStatus
from app.pipeline.code_context import current_code, load_code
from app.pipeline.common import (
    IntegrationNotFound,
    NotReady,
    claim,
    fail_run,
    finish_stage,
    start_stage,
)
from app.security.audit import record_audit
from app.validation.runner import validate_package

logger = logging.getLogger(__name__)


def claim_validation(
    session: Session, integration_id: uuid.UUID, *, actor: str, ip: str | None
) -> tuple[PipelineRun, uuid.UUID, int]:
    """Returns (validation run, generation run id, artifact version)."""
    if session.get(Integration, integration_id) is None:
        raise IntegrationNotFound
    code = current_code(session, integration_id)
    generation_id, version = code.generation_run_id, code.version
    run = claim(
        session,
        integration_id,
        to_status=IntegrationStatus.VALIDATING,
        stage=PipelineStage.STATIC_VALIDATION,
        kind=RunKind.VALIDATION,
        actor=actor,
        ip=ip,
        action="validation.started",
        metadata={"generation_run_id": str(generation_id), "artifact_version": version},
    )
    run.source_run_id = generation_id
    return run, generation_id, version


def run_validation(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    generation_run_id: uuid.UUID,
    artifact_version: int,
    actor: str,
) -> bool | None:
    """Background task. Never raises. Returns whether the code passed (None on error)."""
    started = time.perf_counter()
    stage_id = start_stage(
        run_id,
        PipelineStage.STATIC_VALIDATION,
        {"generation_run_id": str(generation_run_id), "artifact_version": artifact_version},
    )
    try:
        code = load_code(integration_id, generation_run_id, artifact_version)
        files = code.files
        report = validate_package(
            files,
            package=code.package,
            app_name=code.app_name,
            index=code.index,
            plan=code.plan,
            plan_version=code.plan_version,
            accepted=code.accepted,
        )
    except Exception as exc:  # noqa: BLE001 - recorded on the run, never a silent pass
        logger.exception("Validation failed to run")
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Validation could not run ({exc.__class__.__name__}: {exc})",
            actor=actor,
            started=started,
            action="validation.failed",
        )
        return None

    summary = report.summary()
    with session_scope() as s:
        for check in report.checks:
            s.add(
                ValidationResult(
                    run_id=run_id,
                    artifact_version=artifact_version,
                    tool=check.tool,
                    passed=check.passed,
                    findings_json=check.stored_findings(),
                )
            )
        finish_stage(s, stage_id, started, {**summary, "files": len(files)})
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = (
            IntegrationStatus.VALIDATED if report.passed else IntegrationStatus.VALIDATION_FAILED
        )
        integration.current_stage = None
        integration.last_error = (
            None
            if report.passed
            else f"Static validation found {summary['errors']} blocking problem(s)."
        )
        record_audit(
            s,
            actor=actor,
            action="validation.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={
                "run_id": str(run_id),
                "generation_run_id": str(generation_run_id),
                "artifact_version": artifact_version,
                "passed": report.passed,
                "errors": summary["errors"],
                "warnings": summary["warnings"],
            },
        )
    return report.passed


async def generate_then_validate(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    plan_version: int,
    generator,
    actor: str,
) -> None:
    """Background task for POST /generate: Stage 4, then Stage 5 if generation succeeded."""
    import asyncio

    from app.pipeline.generation import run_generation

    await run_generation(integration_id, run_id, plan_version, generator, actor)
    with session_scope() as s:
        integration = s.get(Integration, integration_id)
        if integration is None or integration.status != IntegrationStatus.GENERATED:
            return
        try:
            run, generation_id, version = claim_validation(s, integration_id, actor=actor, ip=None)
        except NotReady as exc:
            logger.info("Automatic validation skipped: %s", exc)
            return
        except Exception:  # noqa: BLE001 - the user can still start validation manually
            logger.exception("Automatic validation could not start")
            return
        validation_run_id = run.id
    await asyncio.to_thread(
        run_validation, integration_id, validation_run_id, generation_id, version, actor
    )
