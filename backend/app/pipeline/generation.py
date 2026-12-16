"""Stage 4: code generation from the approved plan.

Generation only starts from a plan a person approved. The plan is re-checked against the
exact spec version it was made from, then the package is rendered (templates) and the
data modules are written by AI and checked. Files are stored as immutable artifacts
(version 1 for a fresh generation; Stage 7 corrections create later versions).
Generated code is never executed here.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.ai.service import GenerationFailed, StructuredGenerator
from app.codegen.generator import generate_package
from app.db import session_scope
from app.models import ApiSpecVersion, GeneratedArtifact, Integration, IntegrationPlan, PipelineRun
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, PlanStatus, RunKind, RunStatus
from app.pipeline.common import (
    IntegrationNotFound,
    NotReady,
    claim,
    fail_run,
    finish_stage,
    start_stage,
    sum_usage,
)
from app.planning.context import PlanContext, SpecIndex
from app.planning.schemas import IntegrationPlan as PlanModel
from app.schemas.api_spec import ApiSpec
from app.security.audit import record_audit

logger = logging.getLogger(__name__)


def approved_plan(session: Session, integration_id: uuid.UUID) -> IntegrationPlan | None:
    return session.scalar(
        select(IntegrationPlan)
        .where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.status == PlanStatus.APPROVED,
        )
        .order_by(IntegrationPlan.version.desc())
        .limit(1)
    )


def claim_generation(
    session: Session,
    integration_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    generator: StructuredGenerator,
) -> tuple[PipelineRun, int]:
    if session.get(Integration, integration_id) is None:
        raise IntegrationNotFound
    plan = approved_plan(session, integration_id)
    if plan is None:
        raise NotReady("Code generation needs an approved plan. Review and approve one first.")
    run = claim(
        session,
        integration_id,
        to_status=IntegrationStatus.GENERATING,
        stage=PipelineStage.CODE_GENERATION,
        kind=RunKind.GENERATION,
        actor=actor,
        ip=ip,
        action="generation.started",
        metadata={"plan_version": plan.version},
        ai=(generator.provider.name, generator.provider.model),
    )
    return run, plan.version


async def run_generation(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    plan_version: int,
    generator: StructuredGenerator,
    actor: str,
) -> None:
    """Background task. Never raises; outcomes are recorded."""
    started = time.perf_counter()
    with session_scope() as s:
        integration = s.get(Integration, integration_id)
        app_name = integration.app_name or integration.name
        plan_row = s.scalar(
            select(IntegrationPlan).where(
                IntegrationPlan.integration_id == integration_id,
                IntegrationPlan.version == plan_version,
            )
        )
        plan_json, spec_version = plan_row.plan_json, plan_row.spec_version
        accepted = list(plan_row.accepted_assumptions)
        spec_row = s.scalar(
            select(ApiSpecVersion).where(
                ApiSpecVersion.integration_id == integration_id,
                ApiSpecVersion.version == spec_version,
            )
        )
        spec_json = spec_row.spec_json if spec_row else None
        request = dict(plan_row.request_json)

    stage_id = start_stage(
        run_id,
        PipelineStage.CODE_GENERATION,
        {"plan_version": plan_version, "spec_version": spec_version},
    )
    action = "generation.failed"
    if spec_json is None:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Spec version {spec_version} is missing.",
            actor=actor,
            started=started,
            action=action,
        )
        return
    try:
        index = SpecIndex.build(ApiSpec.model_validate(spec_json))
        # Defence in depth: the approved plan must still match the spec it was made from.
        plan = PlanModel.model_validate(
            plan_json,
            context=PlanContext(
                index=index,
                categories=request.get("categories", []),
                preferred_auth=request.get("preferred_auth"),
            ),
        )
        result = await generate_package(
            app_name=app_name,
            index=index,
            plan=plan,
            plan_version=plan_version,
            accepted=accepted,
            generator=generator,
        )
    except GenerationFailed as exc:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Code generation failed ({exc.code}): {exc.message}",
            actor=actor,
            started=started,
            action=action,
            output={"attempts": [a.__dict__ for a in exc.attempts]},
        )
        return
    except AIError as exc:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Code generation failed ({exc.code}): {exc.message}",
            actor=actor,
            started=started,
            action=action,
        )
        return
    except Exception as exc:  # noqa: BLE001 - recorded, not swallowed silently
        logger.exception("Code generation failed")
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Internal error during code generation ({exc.__class__.__name__})",
            actor=actor,
            started=started,
            action=action,
        )
        return

    usage = sum_usage(result.usages)
    with session_scope() as s:
        for f in result.files:
            s.add(
                GeneratedArtifact(
                    run_id=run_id,
                    version=1,
                    path=f.path,
                    content=f.content,
                    sha256=hashlib.sha256(f.content.encode()).hexdigest(),
                    purpose=f.purpose,
                    generated_by=f.generated_by,
                    plan_version=plan_version,
                    endpoints_used=f.endpoints_used,
                )
            )
        summary = {
            "package": result.package,
            "plan_version": plan_version,
            "files": len(result.files),
            "ai_files": sorted(f.path for f in result.files if f.generated_by == "ai"),
            "notes": result.notes,
        }
        finish_stage(s, stage_id, started, {**summary, "usage": usage}, usage)
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = IntegrationStatus.GENERATED
        integration.current_stage = None
        record_audit(
            s,
            actor=actor,
            action="generation.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={"run_id": str(run_id), **{k: v for k, v in summary.items() if k != "notes"}},
        )
