"""Stage 6 (sandbox testing) and Stage 7 (controlled correction) routes."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.api.ai import get_generator_factory
from app.api.deps import Actor, get_actor
from app.db import get_session
from app.models import Integration, PipelineRun, TestRun
from app.models.enums import IntegrationStatus, RunKind, RunStatus
from app.pipeline.common import IntegrationBusy, IntegrationNotFound, NotReady
from app.pipeline.correction import claim_correction, correct_validate_test
from app.pipeline.testing import claim_testing, run_testing
from app.sandbox.docker_runner import DockerUnavailable, check_docker
from app.schemas.integration import UtcDatetime
from app.schemas.planning import AIRunRequest
from app.security.rate_limit import SlidingWindowLimiter, rate_limited

router = APIRouter(prefix="/api/integrations/{integration_id}", tags=["testing"])
status_router = APIRouter(prefix="/api/sandbox", tags=["testing"])

testing_limiter = SlidingWindowLimiter(limit=5, window_seconds=60)


def get_sandbox_factory():
    """None means the real Docker sandbox. Tests override this dependency."""
    return None


class RunAccepted(BaseModel):
    integration_id: uuid.UUID
    run_id: uuid.UUID
    artifact_version: int
    status: IntegrationStatus


class JobOut(BaseModel):
    job: str
    kind: str
    category: str | None
    scenario: str | None
    passed: bool
    checks: list[dict[str, Any]]
    exit_code: int | None
    timed_out: bool
    requests: int
    duration_ms: float | None
    logs: str
    details: dict[str, Any]


class TestReportOut(BaseModel):
    __test__ = False  # not a pytest class

    integration_id: uuid.UUID
    run_id: uuid.UUID
    run_status: RunStatus
    integration_status: IntegrationStatus
    generation_run_id: uuid.UUID | None
    artifact_version: int | None
    mode: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    passed: bool | None
    progress: str | None
    run_error: str | None
    docker_version: str | None
    jobs: list[JobOut]


class CorrectionOut(BaseModel):
    run_id: uuid.UUID
    run_status: RunStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    ai_provider: str | None
    ai_model: str | None
    from_version: int | None
    new_version: int | None
    changed_files: list[str]
    diffs: dict[str, str]
    notes: dict[str, list[str]]
    evidence: dict[str, Any]
    template_problems: list[str]
    error: str | None


def _not_found(session: Session, integration_id: uuid.UUID) -> Integration:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    return integration


@router.post(
    "/test",
    response_model=RunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(testing_limiter, "sandbox"))],
)
def start_testing(
    integration_id: uuid.UUID,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    sandbox_factory=Depends(get_sandbox_factory),
):
    try:
        run, gen_id, version = claim_testing(session, integration_id, actor=actor.name, ip=actor.ip)
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except (NotReady, IntegrationBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    session.commit()
    background.add_task(
        run_testing, integration_id, run.id, gen_id, version, actor.name, sandbox_factory
    )
    return RunAccepted(
        integration_id=integration_id,
        run_id=run.id,
        artifact_version=version,
        status=IntegrationStatus.TESTING,
    )


@router.get("/test-results", response_model=TestReportOut)
def latest_test_results(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    integration = _not_found(session, integration_id)
    run = session.scalar(
        select(PipelineRun)
        .where(PipelineRun.integration_id == integration_id, PipelineRun.kind == RunKind.TESTING)
        .order_by(PipelineRun.started_at.desc())
        .limit(1)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Not tested yet")
    stage = run.stages[-1] if run.stages else None
    output = (stage.output_json if stage else None) or {}
    rows = session.scalars(
        select(TestRun).where(TestRun.run_id == run.id).order_by(TestRun.created_at)
    ).all()
    jobs = [
        JobOut(
            job=r.summary_json.get("job", "?"),
            kind=r.summary_json.get("kind", "?"),
            category=r.summary_json.get("category"),
            scenario=r.summary_json.get("scenario"),
            passed=r.status == RunStatus.SUCCEEDED,
            checks=r.summary_json.get("checks", []),
            exit_code=r.exit_code,
            timed_out=bool(r.summary_json.get("timed_out")),
            requests=r.summary_json.get("requests", 0),
            duration_ms=r.duration_ms,
            logs=r.logs,
            details=r.summary_json.get("details", {}),
        )
        for r in rows
    ]
    return TestReportOut(
        integration_id=integration_id,
        run_id=run.id,
        run_status=run.status,
        integration_status=integration.status,
        generation_run_id=run.source_run_id,
        artifact_version=(stage.input_json or {}).get("artifact_version") if stage else None,
        mode="mock",
        started_at=run.started_at,
        finished_at=run.finished_at,
        passed=output.get("passed"),
        progress=output.get("progress"),
        run_error=stage.error if stage else None,
        docker_version=output.get("docker_version"),
        jobs=jobs,
    )


@router.post(
    "/fix",
    response_model=RunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(testing_limiter, "sandbox"))],
)
def start_correction(
    integration_id: uuid.UUID,
    body: AIRunRequest,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    factory=Depends(get_generator_factory),
    sandbox_factory=Depends(get_sandbox_factory),
):
    _not_found(session, integration_id)
    try:
        generator = factory(body.provider)
    except AIError as exc:
        raise HTTPException(status_code=503, detail=exc.to_dict()) from None
    try:
        run, gen_id, version, evidence, previous = claim_correction(
            session, integration_id, actor=actor.name, ip=actor.ip, generator=generator
        )
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except (NotReady, IntegrationBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    session.commit()
    background.add_task(
        correct_validate_test,
        integration_id,
        run.id,
        gen_id,
        version,
        evidence,
        previous,
        generator,
        actor.name,
        sandbox_factory,
    )
    return RunAccepted(
        integration_id=integration_id,
        run_id=run.id,
        artifact_version=version,
        status=IntegrationStatus.CORRECTING,
    )


@router.get("/corrections", response_model=list[CorrectionOut])
def list_corrections(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _not_found(session, integration_id)
    runs = session.scalars(
        select(PipelineRun)
        .where(PipelineRun.integration_id == integration_id, PipelineRun.kind == RunKind.CORRECTION)
        .order_by(PipelineRun.started_at.desc())
    ).all()
    out = []
    for run in runs:
        stage = run.stages[-1] if run.stages else None
        output = (stage.output_json if stage else None) or {}
        inputs = (stage.input_json if stage else None) or {}
        out.append(
            CorrectionOut(
                run_id=run.id,
                run_status=run.status,
                started_at=run.started_at,
                finished_at=run.finished_at,
                ai_provider=run.ai_provider,
                ai_model=run.ai_model,
                from_version=output.get("from_version", inputs.get("artifact_version")),
                new_version=output.get("new_version"),
                changed_files=output.get("changed_files", []),
                diffs=output.get("diffs", {}),
                notes=output.get("notes", {}),
                evidence=inputs.get("evidence", {}),
                template_problems=output.get("template_problems", []),
                error=stage.error if stage else None,
            )
        )
    return out


class SandboxStatus(BaseModel):
    available: bool
    docker_version: str | None
    message: str | None
    mode: str = "mock"


@status_router.get("/status", response_model=SandboxStatus)
def sandbox_status():
    """Whether sandbox tests can run. The UI shows the message when Docker is missing."""
    try:
        version = check_docker()
    except DockerUnavailable as exc:
        return SandboxStatus(available=False, docker_version=None, message=str(exc))
    return SandboxStatus(available=True, docker_version=version, message=None)
