"""Stage 5 routes: start static validation and read the latest report."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Actor, get_actor
from app.db import get_session
from app.models import Integration, PipelineRun, ValidationResult
from app.models.enums import RunKind
from app.pipeline.common import IntegrationBusy, IntegrationNotFound, NotReady
from app.pipeline.validation import claim_validation, run_validation
from app.schemas.validation import CheckOut, ValidationReportOut, ValidationStarted
from app.security.rate_limit import SlidingWindowLimiter, rate_limited

router = APIRouter(prefix="/api/integrations/{integration_id}", tags=["validation"])

validation_limiter = SlidingWindowLimiter(limit=10, window_seconds=60)


@router.post(
    "/validate",
    response_model=ValidationStarted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(validation_limiter, "validation"))],
)
def start_validation(
    integration_id: uuid.UUID,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    try:
        run, generation_id, version = claim_validation(
            session, integration_id, actor=actor.name, ip=actor.ip
        )
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except (NotReady, IntegrationBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    session.commit()
    background.add_task(run_validation, integration_id, run.id, generation_id, version, actor.name)
    return ValidationStarted(
        integration_id=integration_id,
        run_id=run.id,
        generation_run_id=generation_id,
        artifact_version=version,
        status=session.get(Integration, integration_id).status,
    )


@router.get("/validation", response_model=ValidationReportOut)
def latest_validation(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    run = session.scalar(
        select(PipelineRun)
        .where(
            PipelineRun.integration_id == integration_id,
            PipelineRun.kind == RunKind.VALIDATION,
        )
        .order_by(PipelineRun.started_at.desc())
        .limit(1)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Not validated yet")
    stage = run.stages[-1] if run.stages else None
    output = (stage.output_json if stage else None) or {}
    summaries = {c["tool"]: c for c in output.get("checks", [])}
    rows = session.scalars(select(ValidationResult).where(ValidationResult.run_id == run.id)).all()
    checks = []
    for row in rows:
        summary = summaries.get(row.tool, {})
        checks.append(
            CheckOut(
                tool=row.tool,
                description=summary.get("description"),
                passed=row.passed,
                errors=summary.get("errors", 0),
                warnings=summary.get("warnings", 0),
                findings_total=summary.get("findings_total", len(row.findings_json)),
                error=summary.get("error"),
                details=summary.get("details", {}),
                findings=row.findings_json,
            )
        )
    order = [c["tool"] for c in output.get("checks", [])]
    checks.sort(key=lambda c: order.index(c.tool) if c.tool in order else len(order))
    return ValidationReportOut(
        integration_id=integration_id,
        run_id=run.id,
        run_status=run.status,
        integration_status=integration.status,
        generation_run_id=run.source_run_id,
        artifact_version=(stage.input_json or {}).get("artifact_version") if stage else None,
        started_at=run.started_at,
        finished_at=run.finished_at,
        passed=output.get("passed"),
        errors=output.get("errors", 0),
        warnings=output.get("warnings", 0),
        ruff_version=output.get("ruff_version"),
        run_error=stage.error if stage else None,
        checks=checks,
    )
