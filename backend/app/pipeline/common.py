"""Helpers shared by the pipeline runners (planning, generation, validation).

A run is claimed atomically (status compare-and-set), each stage gets a ``StageRun`` row
with JSON input/output and AI usage, and failures are recorded with a redacted message.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import (
    ApiSpecVersion,
    GeneratedArtifact,
    Integration,
    IntegrationPlan,
    PipelineRun,
    StageRun,
)
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, RunKind, RunStatus
from app.security.audit import record_audit
from app.security.redaction import redact_text

STALE_AFTER = timedelta(minutes=15)

BUSY_STATES = {
    IntegrationStatus.ANALYZING,
    IntegrationStatus.PLANNING,
    IntegrationStatus.GENERATING,
    IntegrationStatus.VALIDATING,
    IntegrationStatus.TESTING,
    IntegrationStatus.CORRECTING,
}


class IntegrationNotFound(Exception):
    pass


class IntegrationBusy(Exception):
    def __init__(self, status: IntegrationStatus):
        super().__init__(f"Integration is busy ({status.value})")
        self.status = status


class NotReady(Exception):
    """A precondition for the requested step is not met (message is user-facing)."""


def latest_spec(session: Session, integration_id: uuid.UUID) -> ApiSpecVersion | None:
    return session.scalar(
        select(ApiSpecVersion)
        .where(ApiSpecVersion.integration_id == integration_id)
        .order_by(ApiSpecVersion.version.desc())
        .limit(1)
    )


def latest_plan(session: Session, integration_id: uuid.UUID) -> IntegrationPlan | None:
    return session.scalar(
        select(IntegrationPlan)
        .where(IntegrationPlan.integration_id == integration_id)
        .order_by(IntegrationPlan.version.desc())
        .limit(1)
    )


def latest_generation_run(session: Session, integration_id: uuid.UUID) -> PipelineRun | None:
    """The newest successful generation run: the code that later stages work on."""
    return session.scalar(
        select(PipelineRun)
        .where(
            PipelineRun.integration_id == integration_id,
            PipelineRun.kind == RunKind.GENERATION,
            PipelineRun.status == RunStatus.SUCCEEDED,
        )
        .order_by(PipelineRun.started_at.desc())
        .limit(1)
    )


def latest_artifact_version(session: Session, run_id: uuid.UUID) -> int:
    return (
        session.scalar(
            select(func.max(GeneratedArtifact.version)).where(GeneratedArtifact.run_id == run_id)
        )
        or 1
    )


def next_plan_version(session: Session, integration_id: uuid.UUID) -> int:
    current = session.scalar(
        select(func.max(IntegrationPlan.version)).where(
            IntegrationPlan.integration_id == integration_id
        )
    )
    return (current or 0) + 1


def claim(
    session: Session,
    integration_id: uuid.UUID,
    *,
    to_status: IntegrationStatus,
    stage: PipelineStage,
    kind: RunKind,
    actor: str,
    ip: str | None,
    action: str,
    metadata: dict | None = None,
    ai: tuple[str, str] | None = None,
) -> PipelineRun:
    """Atomically move a non-busy integration into ``to_status`` and open a run."""
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise IntegrationNotFound
    now = utcnow()
    busy = [s.value for s in BUSY_STATES]
    result = session.execute(
        update(Integration)
        .where(
            Integration.id == integration_id,
            or_(Integration.status.not_in(busy), Integration.updated_at < now - STALE_AFTER),
        )
        .values(status=to_status, current_stage=stage, last_error=None, updated_at=now)
        .execution_options(synchronize_session="fetch")
    )
    if result.rowcount == 0:
        session.refresh(integration)
        raise IntegrationBusy(integration.status)
    run = PipelineRun(
        integration_id=integration_id,
        kind=kind,
        status=RunStatus.RUNNING,
        ai_provider=ai[0] if ai else None,
        ai_model=ai[1] if ai else None,
    )
    session.add(run)
    session.flush()
    record_audit(
        session,
        actor=actor,
        action=action,
        entity_type="integration",
        entity_id=str(integration_id),
        metadata={"run_id": str(run.id), **(metadata or {})},
        ip_address=ip,
    )
    return run


def start_stage(run_id: uuid.UUID, stage: PipelineStage, input_json: dict) -> uuid.UUID:
    with session_scope() as s:
        row = StageRun(run_id=run_id, stage=stage, status=RunStatus.RUNNING, input_json=input_json)
        s.add(row)
        s.flush()
        return row.id


def record_usage(stage: StageRun, usage: dict | None) -> None:
    if not usage:
        return
    stage.ai_provider = usage.get("provider")
    stage.ai_model = usage.get("model")
    stage.input_tokens = usage.get("input_tokens")
    stage.output_tokens = usage.get("output_tokens")


def sum_usage(usages: Iterable[dict]) -> dict:
    usages = [u for u in usages if u]
    if not usages:
        return {}
    return {
        "provider": usages[-1].get("provider"),
        "model": usages[-1].get("model"),
        "input_tokens": sum(u.get("input_tokens") or 0 for u in usages),
        "output_tokens": sum(u.get("output_tokens") or 0 for u in usages),
        "calls": usages,
    }


def finish_stage(
    s: Session, stage_id: uuid.UUID, started: float, output: dict, usage: dict | None = None
) -> StageRun:
    stage = s.get(StageRun, stage_id)
    stage.status = RunStatus.SUCCEEDED
    stage.output_json = output
    stage.finished_at = utcnow()
    stage.latency_ms = (time.perf_counter() - started) * 1000
    record_usage(stage, usage)
    return stage


def fail_run(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    stage_id: uuid.UUID,
    message: str,
    *,
    actor: str,
    started: float,
    action: str,
    output: dict | None = None,
    usage: dict | None = None,
    integration_status: IntegrationStatus = IntegrationStatus.FAILED,
) -> None:
    message = redact_text(message)[:2000]
    with session_scope() as s:
        stage = s.get(StageRun, stage_id)
        stage.status = RunStatus.FAILED
        stage.error = message
        stage.output_json = output
        stage.finished_at = utcnow()
        stage.latency_ms = (time.perf_counter() - started) * 1000
        record_usage(stage, usage)
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.FAILED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = integration_status
        integration.current_stage = None
        integration.last_error = message
        record_audit(
            s,
            actor=actor,
            action=action,
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={"run_id": str(run_id), "stage": stage.stage.value, "error": message},
        )
