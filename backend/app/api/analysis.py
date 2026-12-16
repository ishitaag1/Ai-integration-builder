"""Analysis endpoints: start Stage 1-2, poll progress, read the resulting spec."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Actor, get_actor, get_fetcher
from app.db import get_session
from app.docs.discovery import Fetcher
from app.models import ApiSpecVersion, DocumentSource, Integration, PipelineRun
from app.models.enums import IntegrationStatus, RunKind
from app.pipeline.analysis import (
    AnalysisAlreadyRunning,
    IntegrationNotFound,
    claim_analysis,
    run_analysis,
)
from app.schemas.analysis import (
    AnalysisStarted,
    AnalysisStatus,
    DocumentSourceOut,
    EndpointOut,
    PipelineRunOut,
    SpecVersionOut,
)
from app.schemas.api_spec import ApiSpec
from app.security.rate_limit import analysis_limiter, rate_limited

router = APIRouter(prefix="/api/integrations/{integration_id}", tags=["analysis"])


def _integration_or_404(session: Session, integration_id: uuid.UUID) -> Integration:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    return integration


def _latest_spec(session: Session, integration_id: uuid.UUID) -> ApiSpecVersion:
    row = session.scalar(
        select(ApiSpecVersion)
        .where(ApiSpecVersion.integration_id == integration_id)
        .order_by(ApiSpecVersion.version.desc())
        .limit(1)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="No API specification yet; run analysis")
    return row


@router.post(
    "/analyze",
    response_model=AnalysisStarted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited(analysis_limiter, "analysis"))],
)
def start_analysis(
    integration_id: uuid.UUID,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    fetcher: Fetcher = Depends(get_fetcher),
) -> AnalysisStarted:
    try:
        run = claim_analysis(session, integration_id, actor.name, actor.ip)
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except AnalysisAlreadyRunning:
        raise HTTPException(status_code=409, detail="Analysis is already running") from None
    integration = session.get(Integration, integration_id)
    session.commit()  # the background task uses its own sessions and must see the claim
    background.add_task(
        run_analysis, integration_id, run.id, integration.doc_url, fetcher, actor.name
    )
    return AnalysisStarted(
        integration_id=integration_id, run_id=run.id, status=IntegrationStatus.ANALYZING
    )


@router.get("/analysis", response_model=AnalysisStatus)
def analysis_status(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    integration = _integration_or_404(session, integration_id)
    run = session.scalar(
        select(PipelineRun)
        .where(PipelineRun.integration_id == integration_id, PipelineRun.kind == RunKind.ANALYSIS)
        .order_by(PipelineRun.started_at.desc())
        .limit(1)
    )
    return AnalysisStatus(
        integration_id=integration.id,
        integration_status=integration.status,
        current_stage=integration.current_stage,
        last_error=integration.last_error,
        latest_run=PipelineRunOut.model_validate(run) if run else None,
    )


@router.get("/spec", response_model=SpecVersionOut)
def get_spec(
    integration_id: uuid.UUID,
    session: Session = Depends(get_session),
    view: str = Query("summary", pattern="^(summary|full)$"),
) -> SpecVersionOut:
    _integration_or_404(session, integration_id)
    row = _latest_spec(session, integration_id)
    spec = ApiSpec.model_validate(row.spec_json)
    if view == "summary":
        # Drop the (large) schemas; field lists and everything else are kept.
        for endpoint in spec.endpoints:
            endpoint.request_body_schema = None
            for p in endpoint.parameters:
                p.schema_ = None
            for r in endpoint.responses:
                r.schema_ = None
    return SpecVersionOut(version=row.version, created_at=row.created_at, view=view, spec=spec)


@router.get("/spec/endpoints/{endpoint_id:path}", response_model=EndpointOut)
def get_endpoint(
    integration_id: uuid.UUID, endpoint_id: str, session: Session = Depends(get_session)
) -> EndpointOut:
    _integration_or_404(session, integration_id)
    row = _latest_spec(session, integration_id)
    for raw in row.spec_json.get("endpoints", []):
        if raw.get("id") == endpoint_id:
            return EndpointOut(spec_version=row.version, endpoint=raw)
    raise HTTPException(status_code=404, detail="Endpoint not found in the latest spec")


@router.get("/sources", response_model=list[DocumentSourceOut])
def list_sources(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _integration_or_404(session, integration_id)
    return session.scalars(
        select(DocumentSource)
        .where(DocumentSource.integration_id == integration_id)
        .order_by(DocumentSource.fetched_at)
    ).all()
