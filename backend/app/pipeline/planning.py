"""Stage 3: integration planning, then human review.

The plan is produced by the configured AI provider and validated against the parsed spec
(``app.planning.schemas.check_plan``); invalid plans go back to the model with the exact
problems, a bounded number of times. A valid plan is stored as *pending review*: code
generation is blocked until a person approves it and accepts every assumption.
"""

from __future__ import annotations

import logging
import time
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.ai.service import GenerationFailed, StructuredGenerator
from app.db import session_scope
from app.models import Integration, IntegrationPlan, PipelineRun
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, PlanStatus, RunKind, RunStatus
from app.pipeline.common import (
    IntegrationNotFound,
    NotReady,
    claim,
    fail_run,
    finish_stage,
    latest_spec,
    next_plan_version,
    start_stage,
)
from app.planning.context import PlanContext, SpecIndex
from app.planning.prompt import build_planning_prompt
from app.planning.schemas import IntegrationPlan as PlanModel
from app.schemas.api_spec import ApiSpec
from app.security.audit import record_audit

logger = logging.getLogger(__name__)

PLAN_MAX_OUTPUT_TOKENS = 32_000


def claim_planning(
    session: Session,
    integration_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    feedback: str | None,
    generator: StructuredGenerator,
) -> tuple[PipelineRun, dict]:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise IntegrationNotFound
    if latest_spec(session, integration_id) is None:
        raise NotReady("Analyse the documentation before planning.")
    config = integration.config
    if config is None or not config.selected_resources:
        raise NotReady("Save a configuration (data categories) before planning.")
    request = {
        "categories": list(config.selected_resources),
        "preferred_auth": config.auth_type,
        "language": config.language,
        "feedback": feedback,
    }
    run = claim(
        session,
        integration_id,
        to_status=IntegrationStatus.PLANNING,
        stage=PipelineStage.PLANNING,
        kind=RunKind.PLANNING,
        actor=actor,
        ip=ip,
        action="planning.started",
        metadata={"categories": request["categories"]},
        ai=(generator.provider.name, generator.provider.model),
    )
    return run, request


async def run_planning(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    request: dict,
    generator: StructuredGenerator,
    actor: str,
) -> None:
    """Background task. Never raises; outcomes are recorded."""
    started = time.perf_counter()
    with session_scope() as s:
        integration = s.get(Integration, integration_id)
        app_name = integration.app_name or integration.name
        spec_row = latest_spec(s, integration_id)
        spec_version = spec_row.version
        spec = ApiSpec.model_validate(spec_row.spec_json)

    ctx = PlanContext(
        index=SpecIndex.build(spec),
        categories=request["categories"],
        preferred_auth=request.get("preferred_auth"),
    )
    stage_id = start_stage(
        run_id,
        PipelineStage.PLANNING,
        {
            "spec_version": spec_version,
            "categories": ctx.categories,
            "preferred_auth": ctx.preferred_auth,
            "feedback": request.get("feedback"),
        },
    )
    try:
        system, prompt = build_planning_prompt(
            ctx, app_name=app_name, feedback=request.get("feedback")
        )
        result = await generator.generate(
            task="planning",
            system=system,
            prompt=prompt,
            output_model=PlanModel,
            max_output_tokens=PLAN_MAX_OUTPUT_TOKENS,
            validation_context=ctx,
        )
    except GenerationFailed as exc:
        attempts = [a.__dict__ for a in exc.attempts]
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Planning failed ({exc.code}): {exc.message}",
            actor=actor,
            started=started,
            action="planning.failed",
            output={"attempts": attempts},
        )
        return
    except AIError as exc:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Planning failed ({exc.code}): {exc.message}",
            actor=actor,
            started=started,
            action="planning.failed",
        )
        return
    except Exception as exc:  # noqa: BLE001 - recorded, not swallowed silently
        logger.exception("Planning failed")
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Internal error during planning ({exc.__class__.__name__})",
            actor=actor,
            started=started,
            action="planning.failed",
        )
        return

    plan = result.data
    usage = result.usage_summary()
    with session_scope() as s:
        # Older plans that were never used for generation stop being reviewable.
        s.execute(
            update(IntegrationPlan)
            .where(
                IntegrationPlan.integration_id == integration_id,
                IntegrationPlan.status == PlanStatus.PENDING_REVIEW,
            )
            .values(status=PlanStatus.SUPERSEDED)
        )
        version = next_plan_version(s, integration_id)
        s.add(
            IntegrationPlan(
                integration_id=integration_id,
                version=version,
                spec_version=spec_version,
                run_id=run_id,
                status=PlanStatus.PENDING_REVIEW,
                plan_json=plan.model_dump(mode="json"),
                request_json=request,
                ai_provider=result.provider,
                ai_model=result.model,
            )
        )
        summary = {
            "plan_version": version,
            "categories": {c.category: c.supported for c in plan.categories},
            "assumptions": len(plan.assumptions),
            "inferred_items": len(plan.inferred_items()),
            "usage": usage,
        }
        finish_stage(s, stage_id, started, summary, usage)
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        run.ai_model = result.model
        integration = s.get(Integration, integration_id)
        integration.status = IntegrationStatus.PLAN_REVIEW
        integration.current_stage = None
        record_audit(
            s,
            actor=actor,
            action="planning.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={"run_id": str(run_id), **{k: v for k, v in summary.items() if k != "usage"}},
        )


# --------------------------------------------------------------------------- review


class ReviewError(Exception):
    """User-facing review error (HTTP 409)."""

    def __init__(self, message: str, missing: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.missing = missing or []


def approve_plan(
    session: Session,
    integration_id: uuid.UUID,
    *,
    plan_version: int,
    accepted_assumptions: list[str],
    actor: str,
    ip: str | None,
    note: str | None,
) -> IntegrationPlan:
    plan_row = _reviewable(session, integration_id, plan_version)
    plan = PlanModel.model_validate(plan_row.plan_json)
    required = {a.id for a in plan.assumptions}
    unknown = sorted(set(accepted_assumptions) - required)
    if unknown:
        raise ReviewError(f"Unknown assumption ids: {unknown}")
    missing = sorted(required - set(accepted_assumptions))
    if missing:
        raise ReviewError(
            "Every assumption must be explicitly accepted before approval, or the plan "
            "rejected with feedback.",
            missing,
        )
    now = utcnow()
    plan_row.status = PlanStatus.APPROVED
    plan_row.accepted_assumptions = sorted(required)
    plan_row.reviewed_by = actor
    plan_row.reviewed_at = now
    plan_row.review_note = note
    # Only one approved plan at a time.
    session.execute(
        update(IntegrationPlan)
        .where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.status == PlanStatus.APPROVED,
            IntegrationPlan.id != plan_row.id,
        )
        .values(status=PlanStatus.SUPERSEDED)
    )
    integration = session.get(Integration, integration_id)
    integration.status = IntegrationStatus.PLAN_APPROVED
    config = integration.config
    if config is not None:
        config.confirmed_inferences = [
            {"plan_version": plan_version, "assumption": a.model_dump(), "accepted_by": actor}
            for a in plan.assumptions
        ]
    record_audit(
        session,
        actor=actor,
        action="plan.approved",
        entity_type="integration",
        entity_id=str(integration_id),
        metadata={
            "plan_version": plan_version,
            "accepted_assumptions": sorted(required),
            "note": note,
        },
        ip_address=ip,
    )
    return plan_row


def reject_plan(
    session: Session,
    integration_id: uuid.UUID,
    *,
    plan_version: int,
    feedback: str,
    actor: str,
    ip: str | None,
) -> IntegrationPlan:
    plan_row = _reviewable(session, integration_id, plan_version)
    plan_row.status = PlanStatus.REJECTED
    plan_row.reviewed_by = actor
    plan_row.reviewed_at = utcnow()
    plan_row.review_note = feedback
    integration = session.get(Integration, integration_id)
    integration.status = IntegrationStatus.CONFIGURED
    record_audit(
        session,
        actor=actor,
        action="plan.rejected",
        entity_type="integration",
        entity_id=str(integration_id),
        metadata={"plan_version": plan_version, "feedback": feedback},
        ip_address=ip,
    )
    return plan_row


def _reviewable(session: Session, integration_id: uuid.UUID, version: int) -> IntegrationPlan:
    row = session.scalar(
        select(IntegrationPlan).where(
            IntegrationPlan.integration_id == integration_id, IntegrationPlan.version == version
        )
    )
    if row is None:
        raise ReviewError(f"Plan version {version} not found.")
    if row.status != PlanStatus.PENDING_REVIEW:
        raise ReviewError(f"Plan version {version} is {row.status.value}, not pending review.")
    return row


def supersede_open_plans(session: Session, integration_id: uuid.UUID) -> int:
    """Called when the configuration changes: earlier plans no longer match the request."""
    result = session.execute(
        update(IntegrationPlan)
        .where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.status.in_([PlanStatus.PENDING_REVIEW, PlanStatus.APPROVED]),
        )
        .values(status=PlanStatus.SUPERSEDED)
    )
    return result.rowcount
