"""Human approval, deployment and rollback.

Rules:
  * A deployment can be requested only when every blocking readiness check passes.
  * Someone other than the requester must approve it, after acknowledging the permission
    summary. Readiness is checked again at approval, and the files must be exactly the ones
    the requester saw (same hashes), or the approval is refused.
  * Approval publishes the bundle to the release registry. The backend never runs it.
  * Rollback republishes an earlier approved release after re-verifying its hashes.
  * Every action is audited.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.deployment import registry
from app.deployment.readiness import compute_readiness
from app.models import Deployment, GeneratedArtifact, Integration
from app.models.base import utcnow
from app.models.enums import DeploymentStatus, IntegrationStatus
from app.pipeline.common import IntegrationNotFound, NotReady
from app.security.audit import record_audit

ACTIVE = DeploymentStatus.DEPLOYED


class DeploymentNotFound(Exception):
    pass


class NotAllowed(Exception):
    """The actor may not do this (message is user-facing)."""


def _integration(session: Session, integration_id: uuid.UUID) -> Integration:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise IntegrationNotFound
    return integration


def _deployment(session: Session, integration_id: uuid.UUID, deployment_id) -> Deployment:
    dep = session.get(Deployment, deployment_id)
    if dep is None or dep.integration_id != integration_id:
        raise DeploymentNotFound
    return dep


def active_deployment(session: Session, integration_id: uuid.UUID) -> Deployment | None:
    return session.scalar(
        select(Deployment).where(
            Deployment.integration_id == integration_id, Deployment.status == ACTIVE
        )
    )


def _audit(session, actor, ip, action, integration_id, **metadata) -> None:
    record_audit(
        session,
        actor=actor,
        action=action,
        entity_type="integration",
        entity_id=str(integration_id),
        ip_address=ip,
        metadata=metadata,
    )


def request_deployment(
    session: Session, integration_id: uuid.UUID, *, actor: str, ip: str | None, notes: str | None
) -> Deployment:
    _integration(session, integration_id)
    readiness = compute_readiness(session, integration_id)
    if not readiness.ready:
        failing = [c.message for c in readiness.checks if c.blocking and not c.passed]
        raise NotReady("Not ready for deployment: " + " ".join(failing))
    pending = session.scalar(
        select(Deployment).where(
            Deployment.integration_id == integration_id,
            Deployment.status == DeploymentStatus.PENDING_APPROVAL,
        )
    )
    if pending is not None:
        raise NotReady(
            f"Deployment request {pending.id} is already waiting for approval. Approve or "
            "reject it first."
        )
    active = active_deployment(session, integration_id)
    if (
        active is not None
        and active.run_id == readiness.generation_run_id
        and active.artifact_version == readiness.artifact_version
    ):
        raise NotReady(f"Code version {readiness.artifact_version} is already deployed.")
    dep = Deployment(
        integration_id=integration_id,
        run_id=readiness.generation_run_id,
        artifact_version=readiness.artifact_version,
        status=DeploymentStatus.PENDING_APPROVAL,
        readiness_json=readiness.snapshot(),
        requested_by=actor,
        notes=notes,
    )
    session.add(dep)
    session.flush()
    _audit(
        session,
        actor,
        ip,
        "deployment.requested",
        integration_id,
        deployment_id=str(dep.id),
        artifact_version=dep.artifact_version,
        warnings=[c.name for c in readiness.checks if not c.blocking and not c.passed],
    )
    return dep


def approve_deployment(
    session: Session,
    integration_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    acknowledged_permissions: bool,
    notes: str | None,
) -> Deployment:
    integration = _integration(session, integration_id)
    dep = _deployment(session, integration_id, deployment_id)
    if dep.status != DeploymentStatus.PENDING_APPROVAL:
        raise NotReady(f"This deployment is {dep.status.value}, not waiting for approval.")
    if actor == dep.requested_by:
        raise NotAllowed(
            "The person who requested a deployment cannot approve it. Ask another reviewer."
        )
    if not acknowledged_permissions:
        raise NotAllowed("Review and acknowledge the permission summary before approving.")

    readiness = compute_readiness(session, integration_id)
    seen = dep.readiness_json
    if not readiness.ready:
        failing = [c.message for c in readiness.checks if c.blocking and not c.passed]
        raise NotReady("No longer ready for deployment: " + " ".join(failing))
    if (
        str(readiness.generation_run_id) != seen.get("generation_run_id")
        or readiness.artifact_version != seen.get("artifact_version")
        or readiness.manifest != seen.get("manifest")
    ):
        raise NotReady(
            "The code changed after this deployment was requested. Reject this request and "
            "request a new deployment."
        )

    now = utcnow()
    claimed = session.execute(
        update(Deployment)
        .where(Deployment.id == dep.id, Deployment.status == DeploymentStatus.PENDING_APPROVAL)
        .values(status=DeploymentStatus.APPROVED, approved_by=actor, approved_at=now)
        .execution_options(synchronize_session="fetch")
    )
    if claimed.rowcount == 0:
        raise NotReady("This deployment was handled by someone else just now.")
    _audit(
        session,
        actor,
        ip,
        "deployment.approved",
        integration_id,
        deployment_id=str(dep.id),
        requested_by=dep.requested_by,
        notes=notes,
    )

    rows = session.scalars(
        select(GeneratedArtifact).where(
            GeneratedArtifact.run_id == dep.run_id,
            GeneratedArtifact.version == dep.artifact_version,
        )
    ).all()
    previous = active_deployment(session, integration_id)
    registry.write_release(
        integration_id,
        dep.id,
        [(r.path, r.content) for r in rows],
        {
            "integration_id": str(integration_id),
            "integration_name": integration.name,
            "artifact_version": dep.artifact_version,
            "generation_run_id": str(dep.run_id),
            "plan_version": seen.get("plan_version"),
            "requested_by": dep.requested_by,
            "approved_by": actor,
            "approved_at": now.isoformat(),
            "permissions": seen.get("permissions"),
        },
    )
    if previous is not None:
        previous.status = DeploymentStatus.SUPERSEDED
    dep.status = DeploymentStatus.DEPLOYED
    dep.deployed_at = utcnow()
    if notes:
        dep.notes = (dep.notes + "\n" if dep.notes else "") + f"Approval: {notes}"
    integration.status = IntegrationStatus.DEPLOYED
    integration.last_error = None
    _audit(
        session,
        actor,
        ip,
        "deployment.deployed",
        integration_id,
        deployment_id=str(dep.id),
        artifact_version=dep.artifact_version,
        replaced=str(previous.id) if previous else None,
    )
    return dep


def reject_deployment(
    session: Session,
    integration_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    reason: str,
) -> Deployment:
    _integration(session, integration_id)
    dep = _deployment(session, integration_id, deployment_id)
    if dep.status != DeploymentStatus.PENDING_APPROVAL:
        raise NotReady(f"This deployment is {dep.status.value}, not waiting for approval.")
    dep.status = DeploymentStatus.REJECTED
    dep.notes = (dep.notes + "\n" if dep.notes else "") + f"Rejected: {reason}"
    _audit(
        session,
        actor,
        ip,
        "deployment.rejected",
        integration_id,
        deployment_id=str(dep.id),
        reason=reason,
    )
    return dep


def rollback(
    session: Session,
    integration_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    reason: str,
    target_id: uuid.UUID | None = None,
) -> Deployment:
    integration = _integration(session, integration_id)
    active = active_deployment(session, integration_id)
    if active is None:
        raise NotReady("Nothing is deployed, so there is nothing to roll back.")
    if target_id is None:
        # The newest earlier release that was replaced normally (not one that was itself
        # rolled back) and whose code differs from what is active now.
        candidates = session.scalars(
            select(Deployment)
            .where(
                Deployment.integration_id == integration_id,
                Deployment.status == DeploymentStatus.SUPERSEDED,
                Deployment.deployed_at.is_not(None),
            )
            .order_by(Deployment.deployed_at.desc())
        ).all()
        target = next(
            (
                d
                for d in candidates
                if (d.run_id, d.artifact_version) != (active.run_id, active.artifact_version)
            ),
            None,
        )
        if target is None:
            raise NotReady("There is no earlier release to roll back to.")
    else:
        target = _deployment(session, integration_id, target_id)
        if target.id == active.id:
            raise NotReady("That release is already active.")
        if target.deployed_at is None:
            raise NotReady("Only a release that was deployed before can be restored.")
        if (target.run_id, target.artifact_version) == (active.run_id, active.artifact_version):
            raise NotReady("That release has the same code as the active one.")

    try:
        files = registry.verify_release(integration_id, target.id)
    except registry.ReleaseError as exc:
        raise NotReady(f"Cannot roll back: {exc}") from exc

    now = utcnow()
    restored = Deployment(
        integration_id=integration_id,
        run_id=target.run_id,
        artifact_version=target.artifact_version,
        status=DeploymentStatus.DEPLOYED,
        readiness_json={**target.readiness_json, "restored_from": str(target.id)},
        requested_by=actor,
        approved_by=target.approved_by,
        approved_at=target.approved_at,
        deployed_at=now,
        rolled_back_from_id=active.id,
        notes=f"Rollback to release {target.id}: {reason}",
    )
    session.add(restored)
    session.flush()
    registry.write_release(
        integration_id,
        restored.id,
        files,
        {
            "integration_id": str(integration_id),
            "integration_name": integration.name,
            "artifact_version": target.artifact_version,
            "generation_run_id": str(target.run_id),
            "restored_from": str(target.id),
            "rolled_back_from": str(active.id),
            "rolled_back_by": actor,
            "reason": reason,
            "originally_approved_by": target.approved_by,
        },
    )
    active.status = DeploymentStatus.ROLLED_BACK
    integration.status = IntegrationStatus.DEPLOYED
    _audit(
        session,
        actor,
        ip,
        "deployment.rolled_back",
        integration_id,
        deployment_id=str(restored.id),
        restored_from=str(target.id),
        rolled_back_from=str(active.id),
        artifact_version=target.artifact_version,
        reason=reason,
    )
    return restored
