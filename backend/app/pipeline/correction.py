"""Stage 7 pipeline: correct AI-written modules after failed checks, then check again.

POST /fix -> claim_correction -> run_correction (new code version) -> static validation
-> sandbox tests (only if validation passed). Every step is recorded and audited.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.base import AIError
from app.ai.service import GenerationFailed, StructuredGenerator
from app.codegen.correction import (
    MAX_CORRECTIONS,
    collect_evidence,
    correct_category,
    strip_header,
    unified_diff,
)
from app.db import session_scope
from app.models import (
    GeneratedArtifact,
    Integration,
    IntegrationPlan,
    PipelineRun,
    TestRun,
    ValidationResult,
)
from app.models.base import utcnow
from app.models.enums import IntegrationStatus, PipelineStage, RunKind, RunStatus
from app.pipeline.code_context import current_code, latest_run_for, load_code, stage_output
from app.pipeline.common import (
    IntegrationNotFound,
    NotReady,
    claim,
    fail_run,
    finish_stage,
    start_stage,
    sum_usage,
)
from app.pipeline.testing import claim_testing, run_testing
from app.pipeline.validation import claim_validation, run_validation
from app.planning.schemas import IntegrationPlan as PlanModel
from app.security.audit import record_audit

logger = logging.getLogger(__name__)

CORRECTABLE = {IntegrationStatus.TEST_FAILED, IntegrationStatus.VALIDATION_FAILED}


def _gather_evidence(session: Session, integration_id: uuid.UUID, code) -> dict:
    rows = session.scalars(
        select(GeneratedArtifact.path).where(
            GeneratedArtifact.run_id == code.generation_run_id,
            GeneratedArtifact.version == code.version,
        )
    ).all()
    package = next(
        p.split("/")[0] for p in rows if p.endswith("/__init__.py") and not p.startswith("tests/")
    )
    plan_row = session.scalar(
        select(IntegrationPlan).where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.version == code.plan_version,
        )
    )
    plan = PlanModel.model_validate(plan_row.plan_json)
    categories = {c.category for c in plan.categories if c.supported}

    findings: list[dict] = []
    validation = latest_run_for(session, integration_id, RunKind.VALIDATION, code)
    if validation is not None and stage_output(validation).get("passed") is False:
        for row in session.scalars(
            select(ValidationResult).where(ValidationResult.run_id == validation.id)
        ):
            findings += [f for f in row.findings_json if f.get("severity") == "error"]
    failed_jobs: list[dict] = []
    testing = latest_run_for(session, integration_id, RunKind.TESTING, code)
    if testing is not None and testing.status == RunStatus.SUCCEEDED:
        for row in session.scalars(
            select(TestRun).where(TestRun.run_id == testing.id, TestRun.status == RunStatus.FAILED)
        ):
            failed_jobs.append({**row.summary_json, "logs": row.logs})
    evidence = collect_evidence(
        package=package,
        categories=categories,
        validation_findings=findings,
        failed_jobs=failed_jobs,
    )
    return evidence.to_dict()


def claim_correction(
    session: Session,
    integration_id: uuid.UUID,
    *,
    actor: str,
    ip: str | None,
    generator: StructuredGenerator,
) -> tuple[PipelineRun, uuid.UUID, int, dict, IntegrationStatus]:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise IntegrationNotFound
    if integration.status not in CORRECTABLE:
        raise NotReady(
            "There is nothing to correct: correction runs after static validation or "
            f"sandbox tests fail (current status: {integration.status.value})."
        )
    previous_status = integration.status
    code = current_code(session, integration_id)
    if code.version - 1 >= MAX_CORRECTIONS:
        raise NotReady(
            f"The limit of {MAX_CORRECTIONS} automatic corrections for this generation was "
            "reached. Review the failures, then revise the plan or generate again."
        )
    evidence = _gather_evidence(session, integration_id, code)
    if not evidence["by_category"]:
        detail = "; ".join(evidence["template_problems"][:3]) or "no failure details found"
        raise NotReady(
            "The failures are not in AI-written code, so they cannot be corrected "
            f"automatically: {detail[:600]}"
        )
    run = claim(
        session,
        integration_id,
        to_status=IntegrationStatus.CORRECTING,
        stage=PipelineStage.ERROR_CORRECTION,
        kind=RunKind.CORRECTION,
        actor=actor,
        ip=ip,
        action="correction.started",
        metadata={"artifact_version": code.version, "categories": sorted(evidence["by_category"])},
        ai=(generator.provider.name, generator.provider.model),
    )
    run.source_run_id = code.generation_run_id
    return run, code.generation_run_id, code.version, evidence, previous_status


async def run_correction(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    generation_run_id: uuid.UUID,
    version: int,
    evidence: dict,
    previous_status: IntegrationStatus,
    generator: StructuredGenerator,
    actor: str,
) -> int | None:
    """Returns the new code version, or None if nothing was stored."""
    started = time.perf_counter()
    stage_id = start_stage(
        run_id,
        PipelineStage.ERROR_CORRECTION,
        {
            "artifact_version": version,
            "generation_run_id": str(generation_run_id),
            "evidence": evidence,
        },
    )
    usages, notes, diffs, changed = [], {}, {}, {}
    try:
        code = load_code(integration_id, generation_run_id, version)
        by_path = {f.path: f for f in code.files}
        spec_data = by_path[f"{code.package}/spec_data.py"].content
        for category, problems in sorted(evidence["by_category"].items()):
            module_path = f"{code.package}/{category}.py"
            test_path = f"tests/test_{category}.py"
            old_module = strip_header(by_path[module_path].content)
            old_tests = strip_header(by_path[test_path].content)
            result, _ = await correct_category(
                generator=generator,
                package=code.package,
                category=category,
                plan=code.plan,
                index=code.index,
                spec_data_source=spec_data,
                accepted=code.accepted,
                module_code=old_module,
                test_code=old_tests,
                problems=problems,
            )
            usage = result.usage_summary()
            usage["category"] = category
            usages.append(usage)
            notes[category] = result.data.notes
            header = (
                f"# Written by AI ({result.provider}/{result.model}) from approved plan version "
                f"{code.plan_version}.\n# Corrected by AI after failed checks "
                f"(code version {version + 1}). Review before use.\n"
            )
            for path, old, new in (
                (module_path, old_module, result.data.module_code.strip() + "\n"),
                (test_path, old_tests, result.data.test_code.strip() + "\n"),
            ):
                if new.strip() != old.strip():
                    changed[path] = header + new
                    diffs[path] = unified_diff(path, old, new)
    except (GenerationFailed, AIError) as exc:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Correction failed ({exc.code}): {exc.message}",
            actor=actor,
            started=started,
            action="correction.failed",
            usage=sum_usage(usages),
            integration_status=previous_status,
            output={"attempts": [a.__dict__ for a in getattr(exc, "attempts", [])]},
        )
        return None
    except Exception as exc:  # noqa: BLE001 - recorded on the run
        logger.exception("Correction failed")
        fail_run(
            integration_id,
            run_id,
            stage_id,
            f"Internal error during correction ({exc.__class__.__name__})",
            actor=actor,
            started=started,
            action="correction.failed",
            integration_status=previous_status,
        )
        return None

    if not changed:
        fail_run(
            integration_id,
            run_id,
            stage_id,
            "The AI made no changes. Its notes: "
            + " | ".join(n for ns in notes.values() for n in ns)[:1500],
            actor=actor,
            started=started,
            action="correction.failed",
            usage=sum_usage(usages),
            integration_status=previous_status,
            output={"notes": notes},
        )
        return None

    new_version = version + 1
    usage = sum_usage(usages)
    with session_scope() as s:
        old_rows = s.scalars(
            select(GeneratedArtifact).where(
                GeneratedArtifact.run_id == generation_run_id,
                GeneratedArtifact.version == version,
            )
        ).all()
        for row in old_rows:
            content = changed.get(row.path, row.content)
            s.add(
                GeneratedArtifact(
                    run_id=generation_run_id,
                    version=new_version,
                    path=row.path,
                    content=content,
                    sha256=hashlib.sha256(content.encode()).hexdigest(),
                    purpose=row.purpose,
                    generated_by=row.generated_by,
                    plan_version=row.plan_version,
                    endpoints_used=row.endpoints_used,
                )
            )
        output = {
            "from_version": version,
            "new_version": new_version,
            "changed_files": sorted(changed),
            "diffs": diffs,
            "notes": notes,
            "template_problems": evidence.get("template_problems", []),
            "usage": usage,
        }
        finish_stage(s, stage_id, started, output, usage)
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = IntegrationStatus.GENERATED
        integration.current_stage = None
        integration.last_error = None
        record_audit(
            s,
            actor=actor,
            action="correction.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={
                "run_id": str(run_id),
                "from_version": version,
                "new_version": new_version,
                "changed_files": sorted(changed),
            },
        )
    return new_version


async def validate_then_test(integration_id: uuid.UUID, actor: str, sandbox_factory=None) -> None:
    """After a correction: static validation, then sandbox tests if validation passed."""
    with session_scope() as s:
        try:
            run, gen_id, version = claim_validation(s, integration_id, actor=actor, ip=None)
        except Exception:  # noqa: BLE001 - the user can start validation manually
            logger.exception("Validation after correction could not start")
            return
        run_id = run.id
    passed = await asyncio.to_thread(run_validation, integration_id, run_id, gen_id, version, actor)
    if not passed:
        return
    with session_scope() as s:
        try:
            run, gen_id, version = claim_testing(s, integration_id, actor=actor, ip=None)
        except Exception:  # noqa: BLE001 - the user can start testing manually
            logger.exception("Testing after correction could not start")
            return
        run_id = run.id
    await asyncio.to_thread(
        run_testing, integration_id, run_id, gen_id, version, actor, sandbox_factory
    )


async def correct_validate_test(
    integration_id,
    run_id,
    generation_run_id,
    version,
    evidence,
    previous_status,
    generator,
    actor,
    sandbox_factory=None,
) -> None:
    new_version = await run_correction(
        integration_id,
        run_id,
        generation_run_id,
        version,
        evidence,
        previous_status,
        generator,
        actor,
    )
    if new_version is not None:
        await validate_then_test(integration_id, actor, sandbox_factory)
