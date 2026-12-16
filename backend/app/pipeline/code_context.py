"""The code the later stages work on: the newest artifact version of the newest successful
generation run, which must come from a plan that is still approved."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import (
    ApiSpecVersion,
    GeneratedArtifact,
    Integration,
    IntegrationPlan,
    PipelineRun,
    StageRun,
)
from app.models.enums import PlanStatus, RunKind, RunStatus
from app.pipeline.common import NotReady, latest_artifact_version, latest_generation_run
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan as PlanModel
from app.schemas.api_spec import ApiSpec
from app.validation.findings import SourceFile


@dataclass
class CurrentCode:
    generation_run_id: uuid.UUID
    version: int
    plan_version: int


@dataclass
class LoadedCode:
    files: list[SourceFile]
    package: str
    app_name: str
    plan: PlanModel
    plan_version: int
    accepted: list[str]
    index: SpecIndex


def current_code(session: Session, integration_id: uuid.UUID) -> CurrentCode:
    generation = latest_generation_run(session, integration_id)
    if generation is None:
        raise NotReady("There is no generated code yet. Generate code first.")
    version = latest_artifact_version(session, generation.id)
    plan_version = session.scalar(
        select(GeneratedArtifact.plan_version).where(GeneratedArtifact.run_id == generation.id)
    )
    plan = session.scalar(
        select(IntegrationPlan).where(
            IntegrationPlan.integration_id == integration_id,
            IntegrationPlan.version == plan_version,
        )
    )
    if plan is None or plan.status != PlanStatus.APPROVED:
        raise NotReady(
            f"The generated code comes from plan version {plan_version}, which is no longer "
            "approved. Approve a plan and generate code again."
        )
    return CurrentCode(generation.id, version, plan_version)


def latest_run_for(
    session: Session, integration_id: uuid.UUID, kind: RunKind, code: CurrentCode
) -> PipelineRun | None:
    """Newest run of ``kind`` that checked exactly this generation run and version."""
    runs = session.scalars(
        select(PipelineRun)
        .where(
            PipelineRun.integration_id == integration_id,
            PipelineRun.kind == kind,
            PipelineRun.source_run_id == code.generation_run_id,
        )
        .order_by(PipelineRun.started_at.desc())
    ).all()
    for run in runs:
        stage = run.stages[0] if run.stages else None
        if stage and (stage.input_json or {}).get("artifact_version") == code.version:
            return run
    return None


def stage_output(run: PipelineRun | None) -> dict:
    if run is None or not run.stages:
        return {}
    stage: StageRun = run.stages[-1]
    return stage.output_json or {}


def validation_passed(session: Session, integration_id: uuid.UUID, code: CurrentCode) -> bool:
    run = latest_run_for(session, integration_id, RunKind.VALIDATION, code)
    return bool(
        run is not None
        and run.status == RunStatus.SUCCEEDED
        and stage_output(run).get("passed") is True
    )


def load_code(integration_id: uuid.UUID, generation_run_id: uuid.UUID, version: int) -> LoadedCode:
    with session_scope() as s:
        integration = s.get(Integration, integration_id)
        app_name = integration.app_name or integration.name
        rows = s.scalars(
            select(GeneratedArtifact).where(
                GeneratedArtifact.run_id == generation_run_id,
                GeneratedArtifact.version == version,
            )
        ).all()
        if not rows:
            raise NotReady(f"No files stored for code version {version}.")
        files = [SourceFile(r.path, r.content, r.generated_by) for r in rows]
        plan_version = rows[0].plan_version
        plan_row = s.scalar(
            select(IntegrationPlan).where(
                IntegrationPlan.integration_id == integration_id,
                IntegrationPlan.version == plan_version,
            )
        )
        spec_row = s.scalar(
            select(ApiSpecVersion).where(
                ApiSpecVersion.integration_id == integration_id,
                ApiSpecVersion.version == plan_row.spec_version,
            )
        )
        plan = PlanModel.model_validate(plan_row.plan_json)
        accepted = list(plan_row.accepted_assumptions)
        spec = ApiSpec.model_validate(spec_row.spec_json)
    package = next(
        f.path.split("/")[0]
        for f in files
        if f.path.endswith("/__init__.py") and not f.path.startswith("tests/")
    )
    return LoadedCode(files, package, app_name, plan, plan_version, accepted, SpecIndex.build(spec))
