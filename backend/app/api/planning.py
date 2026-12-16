"""Configuration, planning (Stage 3), plan review, code generation (Stage 4), artifacts."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.api.ai import get_generator_factory
from app.api.deps import Actor, get_actor
from app.db import get_session
from app.models import (
    GeneratedArtifact,
    Integration,
    IntegrationConfig,
    IntegrationPlan,
    PipelineRun,
)
from app.models.enums import IntegrationStatus, RunKind
from app.pipeline.common import (
    BUSY_STATES,
    IntegrationBusy,
    IntegrationNotFound,
    NotReady,
    latest_artifact_version,
    latest_generation_run,
    latest_plan,
    latest_spec,
)
from app.pipeline.generation import claim_generation
from app.pipeline.planning import (
    ReviewError,
    approve_plan,
    claim_planning,
    reject_plan,
    run_planning,
    supersede_open_plans,
)
from app.pipeline.validation import generate_then_validate
from app.planning.schemas import IntegrationPlan as PlanModel
from app.schemas.planning import (
    AIRunRequest,
    ApproveIn,
    ArtifactContent,
    ArtifactList,
    ArtifactOut,
    ConfigIn,
    ConfigOut,
    PlanOut,
    PlanRequest,
    PlanSummary,
    RejectIn,
    RunOut,
    RunStarted,
)
from app.security.audit import record_audit
from app.security.rate_limit import SlidingWindowLimiter, rate_limited

router = APIRouter(prefix="/api/integrations/{integration_id}", tags=["planning"])

pipeline_limiter = SlidingWindowLimiter(limit=5, window_seconds=60)


def _integration(session: Session, integration_id: uuid.UUID) -> Integration:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    return integration


def _config_out(integration: Integration, superseded: int = 0) -> ConfigOut:
    c = integration.config
    return ConfigOut(
        integration_id=integration.id,
        data_categories=list(c.selected_resources),
        language=c.language,
        auth_scheme=c.auth_type,
        read_only=c.read_only,
        updated_at=c.updated_at,
        superseded_plans=superseded,
    )


def _generator(factory, provider: str | None):
    try:
        return factory(provider)
    except AIError as exc:
        raise HTTPException(status_code=503, detail=exc.to_dict()) from None


# --------------------------------------------------------------------- configuration


@router.get("/config", response_model=ConfigOut)
def get_config(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    integration = _integration(session, integration_id)
    if integration.config is None:
        raise HTTPException(status_code=404, detail="Not configured yet")
    return _config_out(integration)


@router.put("/config", response_model=ConfigOut)
def put_config(
    integration_id: uuid.UUID,
    body: ConfigIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    integration = _integration(session, integration_id)
    if integration.status in BUSY_STATES:
        raise HTTPException(status_code=409, detail=f"Integration is {integration.status.value}")
    spec_row = latest_spec(session, integration_id)
    if spec_row is None:
        raise HTTPException(status_code=409, detail="Analyse the documentation first")
    if body.auth_scheme is not None:
        documented = {a.get("name") for a in spec_row.spec_json.get("auth_schemes", [])}
        if body.auth_scheme not in documented:
            raise HTTPException(
                status_code=422,
                detail=f"Auth scheme '{body.auth_scheme}' is not documented; "
                f"documented: {sorted(documented)}",
            )
    config = integration.config
    if config is None:
        config = IntegrationConfig(integration_id=integration_id)
        session.add(config)
        integration.config = config
    config.selected_resources = body.data_categories
    config.language = body.language
    config.auth_type = body.auth_scheme
    config.read_only = True
    config.confirmed_inferences = []
    superseded = supersede_open_plans(session, integration_id)
    integration.status = IntegrationStatus.CONFIGURED
    record_audit(
        session,
        actor=actor.name,
        action="config.saved",
        entity_type="integration",
        entity_id=str(integration_id),
        metadata={**body.model_dump(), "superseded_plans": superseded},
        ip_address=actor.ip,
    )
    session.flush()
    session.refresh(config)
    return _config_out(integration, superseded)


# --------------------------------------------------------------------- planning


@router.post(
    "/plan",
    response_model=RunStarted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(pipeline_limiter, "ai_pipeline"))],
)
def start_planning(
    integration_id: uuid.UUID,
    body: PlanRequest,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    factory=Depends(get_generator_factory),
):
    _integration(session, integration_id)
    generator = _generator(factory, body.provider)
    try:
        run, request = claim_planning(
            session,
            integration_id,
            actor=actor.name,
            ip=actor.ip,
            feedback=body.feedback,
            generator=generator,
        )
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except NotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except IntegrationBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    session.commit()
    background.add_task(run_planning, integration_id, run.id, request, generator, actor.name)
    return RunStarted(
        integration_id=integration_id,
        run_id=run.id,
        status=IntegrationStatus.PLANNING,
        provider=generator.provider.name,
        model=generator.provider.model,
    )


def _plan_out(row: IntegrationPlan) -> PlanOut:
    plan = PlanModel.model_validate(row.plan_json)
    return PlanOut(
        version=row.version,
        status=row.status,
        spec_version=row.spec_version,
        created_at=row.created_at,
        ai_provider=row.ai_provider,
        ai_model=row.ai_model,
        request=row.request_json,
        plan=row.plan_json,
        inferred_items=plan.inferred_items(),
        accepted_assumptions=list(row.accepted_assumptions),
        reviewed_by=row.reviewed_by,
        reviewed_at=row.reviewed_at,
        review_note=row.review_note,
    )


@router.get("/plan", response_model=PlanOut)
def get_latest_plan(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _integration(session, integration_id)
    row = latest_plan(session, integration_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No plan yet")
    return _plan_out(row)


@router.get("/plans", response_model=list[PlanSummary])
def list_plans(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _integration(session, integration_id)
    rows = session.scalars(
        select(IntegrationPlan)
        .where(IntegrationPlan.integration_id == integration_id)
        .order_by(IntegrationPlan.version.desc())
    ).all()
    return [
        PlanSummary(
            version=r.version,
            status=r.status,
            spec_version=r.spec_version,
            created_at=r.created_at,
            ai_provider=r.ai_provider,
            ai_model=r.ai_model,
            assumptions=len(r.plan_json.get("assumptions", [])),
            reviewed_by=r.reviewed_by,
        )
        for r in rows
    ]


@router.get("/plans/{version}", response_model=PlanOut)
def get_plan(integration_id: uuid.UUID, version: int, session: Session = Depends(get_session)):
    _integration(session, integration_id)
    row = session.scalar(
        select(IntegrationPlan).where(
            IntegrationPlan.integration_id == integration_id, IntegrationPlan.version == version
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Plan version not found")
    return _plan_out(row)


@router.post("/plans/{version}/approve", response_model=PlanOut)
def approve(
    integration_id: uuid.UUID,
    version: int,
    body: ApproveIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    integration = _integration(session, integration_id)
    if integration.status in BUSY_STATES:
        raise HTTPException(status_code=409, detail=f"Integration is {integration.status.value}")
    try:
        row = approve_plan(
            session,
            integration_id,
            plan_version=version,
            accepted_assumptions=body.accepted_assumptions,
            actor=actor.name,
            ip=actor.ip,
            note=body.note,
        )
    except ReviewError as exc:
        raise HTTPException(
            status_code=409, detail={"message": exc.message, "missing": exc.missing}
        ) from None
    return _plan_out(row)


@router.post("/plans/{version}/reject", response_model=PlanOut)
def reject(
    integration_id: uuid.UUID,
    version: int,
    body: RejectIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    integration = _integration(session, integration_id)
    if integration.status in BUSY_STATES:
        raise HTTPException(status_code=409, detail=f"Integration is {integration.status.value}")
    try:
        row = reject_plan(
            session,
            integration_id,
            plan_version=version,
            feedback=body.feedback,
            actor=actor.name,
            ip=actor.ip,
        )
    except ReviewError as exc:
        raise HTTPException(status_code=409, detail={"message": exc.message}) from None
    return _plan_out(row)


# --------------------------------------------------------------------- generation


@router.post(
    "/generate",
    response_model=RunStarted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(pipeline_limiter, "ai_pipeline"))],
)
def start_generation(
    integration_id: uuid.UUID,
    body: AIRunRequest,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    factory=Depends(get_generator_factory),
):
    _integration(session, integration_id)
    generator = _generator(factory, body.provider)
    try:
        run, plan_version = claim_generation(
            session, integration_id, actor=actor.name, ip=actor.ip, generator=generator
        )
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except NotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except IntegrationBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    session.commit()
    background.add_task(
        generate_then_validate, integration_id, run.id, plan_version, generator, actor.name
    )
    return RunStarted(
        integration_id=integration_id,
        run_id=run.id,
        status=IntegrationStatus.GENERATING,
        provider=generator.provider.name,
        model=generator.provider.model,
    )


@router.get("/runs", response_model=list[RunOut])
def list_runs(
    integration_id: uuid.UUID,
    session: Session = Depends(get_session),
    kind: RunKind | None = None,
    limit: int = Query(20, ge=1, le=100),
):
    _integration(session, integration_id)
    query = select(PipelineRun).where(PipelineRun.integration_id == integration_id)
    if kind is not None:
        query = query.where(PipelineRun.kind == kind)
    return session.scalars(query.order_by(PipelineRun.started_at.desc()).limit(limit)).all()


def _latest_generation(session: Session, integration_id: uuid.UUID) -> PipelineRun:
    run = latest_generation_run(session, integration_id)
    if run is None:
        raise HTTPException(status_code=404, detail="No generated code yet")
    return run


def _artifact_out(a: GeneratedArtifact) -> dict:
    return {
        "path": a.path,
        "version": a.version,
        "generated_by": a.generated_by,
        "purpose": a.purpose,
        "sha256": a.sha256,
        "size_bytes": len(a.content.encode()),
        "endpoints_used": list(a.endpoints_used),
        "plan_version": a.plan_version,
    }


@router.get("/artifacts", response_model=ArtifactList)
def list_artifacts(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _integration(session, integration_id)
    run = _latest_generation(session, integration_id)
    version = latest_artifact_version(session, run.id)
    rows = session.scalars(
        select(GeneratedArtifact)
        .where(GeneratedArtifact.run_id == run.id, GeneratedArtifact.version == version)
        .order_by(GeneratedArtifact.path)
    ).all()
    package = next(
        (
            r.path.split("/")[0]
            for r in rows
            if r.path.endswith("/__init__.py") and not r.path.startswith("tests/")
        ),
        None,
    )
    return ArtifactList(
        run_id=run.id,
        created_at=run.started_at,
        package=package,
        files=[ArtifactOut(**_artifact_out(r)) for r in rows],
    )


@router.get("/artifacts/file", response_model=ArtifactContent)
def get_artifact(
    integration_id: uuid.UUID,
    path: str = Query(min_length=1, max_length=500),
    session: Session = Depends(get_session),
):
    _integration(session, integration_id)
    run = _latest_generation(session, integration_id)
    version = latest_artifact_version(session, run.id)
    row = session.scalar(
        select(GeneratedArtifact).where(
            GeneratedArtifact.run_id == run.id,
            GeneratedArtifact.version == version,
            GeneratedArtifact.path == path,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    return ArtifactContent(**_artifact_out(row), content=row.content)
