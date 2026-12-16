"""Integration CRUD, dashboard statistics and audit log endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Actor, get_actor
from app.db import get_session
from app.models import AuditLog, Integration
from app.models.enums import IntegrationStatus
from app.schemas.integration import (
    AuditLogList,
    DashboardStats,
    IntegrationCreate,
    IntegrationList,
    IntegrationOut,
)
from app.security.audit import record_audit

router = APIRouter(prefix="/api", tags=["integrations"])

_SUCCESS = {IntegrationStatus.DEPLOYED}
# Needs attention: the pipeline stopped on an error or on failed checks.
_FAILED = {
    IntegrationStatus.FAILED,
    IntegrationStatus.VALIDATION_FAILED,
    IntegrationStatus.TEST_FAILED,
}


@router.post("/integrations", response_model=IntegrationOut, status_code=status.HTTP_201_CREATED)
def create_integration(
    payload: IntegrationCreate,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
) -> Integration:
    integration = Integration(
        name=payload.name,
        app_name=payload.app_name,
        doc_url=payload.doc_url,
        created_by=actor.name,
    )
    session.add(integration)
    session.flush()
    record_audit(
        session,
        actor=actor.name,
        action="integration.created",
        entity_type="integration",
        entity_id=str(integration.id),
        metadata={"name": integration.name, "doc_url": integration.doc_url},
        ip_address=actor.ip,
    )
    return integration


@router.get("/integrations", response_model=IntegrationList)
def list_integrations(
    session: Session = Depends(get_session),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> IntegrationList:
    total = session.scalar(select(func.count()).select_from(Integration)) or 0
    rows = session.scalars(
        select(Integration).order_by(Integration.created_at.desc()).limit(limit).offset(offset)
    ).all()
    return IntegrationList(items=[IntegrationOut.model_validate(r) for r in rows], total=total)


@router.get("/integrations/{integration_id}", response_model=IntegrationOut)
def get_integration(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise HTTPException(status_code=404, detail="Integration not found")
    return integration


@router.get("/dashboard/stats", response_model=DashboardStats)
def dashboard_stats(session: Session = Depends(get_session)) -> DashboardStats:
    counts = dict(
        session.execute(select(Integration.status, func.count()).group_by(Integration.status)).all()
    )
    total = sum(counts.values())
    success = sum(counts.get(s, 0) for s in _SUCCESS)
    failed = sum(counts.get(s, 0) for s in _FAILED)
    recent = session.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(10)).all()
    return DashboardStats(
        total_integrations=total,
        successful_integrations=success,
        failed_integrations=failed,
        in_progress_integrations=total - success - failed,
        recent_activity=recent,
    )


@router.get("/audit-logs", response_model=AuditLogList)
def list_audit_logs(
    session: Session = Depends(get_session),
    entity_id: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> AuditLogList:
    stmt = select(AuditLog)
    count_stmt = select(func.count()).select_from(AuditLog)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
        count_stmt = count_stmt.where(AuditLog.entity_id == entity_id)
    total = session.scalar(count_stmt) or 0
    rows = session.scalars(
        stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
    ).all()
    return AuditLogList(items=rows, total=total)
