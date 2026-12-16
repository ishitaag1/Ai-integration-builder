"""Deployment routes: readiness, request, approve, reject, rollback, history."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Actor, get_actor
from app.db import get_session
from app.deployment import registry
from app.deployment.readiness import compute_readiness
from app.models import Deployment, Integration
from app.models.enums import DeploymentStatus
from app.pipeline.common import IntegrationNotFound, NotReady
from app.pipeline.deployment import (
    DeploymentNotFound,
    NotAllowed,
    active_deployment,
    approve_deployment,
    reject_deployment,
    request_deployment,
    rollback,
)
from app.schemas.integration import UtcDatetime
from app.security.rate_limit import SlidingWindowLimiter, rate_limited

router = APIRouter(prefix="/api/integrations/{integration_id}", tags=["deployment"])

deployment_limiter = SlidingWindowLimiter(limit=20, window_seconds=60)


class ReadinessOut(BaseModel):
    ready: bool
    checks: list[dict[str, Any]]
    generation_run_id: uuid.UUID | None
    artifact_version: int | None
    plan_version: int | None
    validation_run_id: uuid.UUID | None
    testing_run_id: uuid.UUID | None
    permissions: dict[str, Any] | None
    manifest: list[dict[str, Any]]
    active_deployment_id: uuid.UUID | None


class DeploymentRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)


class ApproveRequest(BaseModel):
    acknowledged_permissions: bool = Field(
        description="The approver confirms they reviewed the permission summary."
    )
    notes: str | None = Field(default=None, max_length=2000)


class RejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


class RollbackRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)
    target_deployment_id: uuid.UUID | None = Field(
        default=None, description="Defaults to the release before the active one."
    )


class DeploymentOut(BaseModel):
    id: uuid.UUID
    integration_id: uuid.UUID
    status: DeploymentStatus
    artifact_version: int
    generation_run_id: uuid.UUID
    requested_by: str
    approved_by: str | None
    approved_at: UtcDatetime | None
    deployed_at: UtcDatetime | None
    created_at: UtcDatetime
    rolled_back_from_id: uuid.UUID | None
    restored_from_id: uuid.UUID | None
    notes: str | None
    readiness: dict[str, Any]
    active: bool
    release_path: str | None


def _out(dep: Deployment, active_id: str | None) -> DeploymentOut:
    restored = dep.readiness_json.get("restored_from")
    deployed = dep.deployed_at is not None
    return DeploymentOut(
        id=dep.id,
        integration_id=dep.integration_id,
        status=dep.status,
        artifact_version=dep.artifact_version,
        generation_run_id=dep.run_id,
        requested_by=dep.requested_by,
        approved_by=dep.approved_by,
        approved_at=dep.approved_at,
        deployed_at=dep.deployed_at,
        created_at=dep.created_at,
        rolled_back_from_id=dep.rolled_back_from_id,
        restored_from_id=uuid.UUID(restored) if restored else None,
        notes=dep.notes,
        readiness=dep.readiness_json,
        active=str(dep.id) == active_id,
        release_path=str(registry.release_dir(dep.integration_id, dep.id)) if deployed else None,
    )


def _check_integration(session: Session, integration_id: uuid.UUID) -> None:
    if session.get(Integration, integration_id) is None:
        raise HTTPException(status_code=404, detail="Integration not found")


def _errors(fn):
    try:
        return fn()
    except IntegrationNotFound:
        raise HTTPException(status_code=404, detail="Integration not found") from None
    except DeploymentNotFound:
        raise HTTPException(status_code=404, detail="Deployment not found") from None
    except NotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except NotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/deployment/readiness", response_model=ReadinessOut)
def readiness(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _check_integration(session, integration_id)
    result = compute_readiness(session, integration_id)
    active = active_deployment(session, integration_id)
    data = result.snapshot()
    return ReadinessOut(**data, active_deployment_id=active.id if active else None)


@router.get("/deployments", response_model=list[DeploymentOut])
def list_deployments(integration_id: uuid.UUID, session: Session = Depends(get_session)):
    _check_integration(session, integration_id)
    rows = session.scalars(
        select(Deployment)
        .where(Deployment.integration_id == integration_id)
        .order_by(Deployment.created_at.desc())
    ).all()
    active = registry.active_release(integration_id)
    return [_out(d, active) for d in rows]


@router.get("/deployments/{deployment_id}", response_model=DeploymentOut)
def get_deployment(
    integration_id: uuid.UUID, deployment_id: uuid.UUID, session: Session = Depends(get_session)
):
    dep = session.get(Deployment, deployment_id)
    if dep is None or dep.integration_id != integration_id:
        raise HTTPException(status_code=404, detail="Deployment not found")
    return _out(dep, registry.active_release(integration_id))


@router.post(
    "/deployments",
    response_model=DeploymentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limited(deployment_limiter, "deployment"))],
)
def create_deployment(
    integration_id: uuid.UUID,
    body: DeploymentRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    dep = _errors(
        lambda: request_deployment(
            session, integration_id, actor=actor.name, ip=actor.ip, notes=body.notes
        )
    )
    session.commit()
    return _out(dep, registry.active_release(integration_id))


def _commit_release(session: Session, integration_id: uuid.UUID, previous: str | None) -> None:
    """Files are published before the database commit; undo the pointer if it fails."""
    try:
        session.commit()
    except Exception:
        session.rollback()
        if previous:
            registry.set_active(integration_id, uuid.UUID(previous))
        raise


@router.post(
    "/deployments/{deployment_id}/approve",
    response_model=DeploymentOut,
    dependencies=[Depends(rate_limited(deployment_limiter, "deployment"))],
)
def approve(
    integration_id: uuid.UUID,
    deployment_id: uuid.UUID,
    body: ApproveRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    previous = registry.active_release(integration_id)
    dep = _errors(
        lambda: approve_deployment(
            session,
            integration_id,
            deployment_id,
            actor=actor.name,
            ip=actor.ip,
            acknowledged_permissions=body.acknowledged_permissions,
            notes=body.notes,
        )
    )
    _commit_release(session, integration_id, previous)
    return _out(dep, registry.active_release(integration_id))


@router.post(
    "/deployments/{deployment_id}/reject",
    response_model=DeploymentOut,
    dependencies=[Depends(rate_limited(deployment_limiter, "deployment"))],
)
def reject(
    integration_id: uuid.UUID,
    deployment_id: uuid.UUID,
    body: RejectRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    dep = _errors(
        lambda: reject_deployment(
            session,
            integration_id,
            deployment_id,
            actor=actor.name,
            ip=actor.ip,
            reason=body.reason,
        )
    )
    session.commit()
    return _out(dep, registry.active_release(integration_id))


@router.post(
    "/deployments/rollback",
    response_model=DeploymentOut,
    dependencies=[Depends(rate_limited(deployment_limiter, "deployment"))],
)
def roll_back(
    integration_id: uuid.UUID,
    body: RollbackRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
):
    previous = registry.active_release(integration_id)
    dep = _errors(
        lambda: rollback(
            session,
            integration_id,
            actor=actor.name,
            ip=actor.ip,
            reason=body.reason,
            target_id=body.target_deployment_id,
        )
    )
    _commit_release(session, integration_id, previous)
    return _out(dep, registry.active_release(integration_id))
