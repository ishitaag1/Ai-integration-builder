"""API contracts for analysis runs, spec versions and documentation sources."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models.enums import DocSourceKind, IntegrationStatus, PipelineStage, RunStatus
from app.schemas.api_spec import ApiSpec, EndpointSpec
from app.schemas.integration import UtcDatetime


class AnalysisStarted(BaseModel):
    integration_id: uuid.UUID
    run_id: uuid.UUID
    status: IntegrationStatus


class StageRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    stage: PipelineStage
    attempt: int
    status: RunStatus
    input_json: dict[str, Any] | None
    output_json: dict[str, Any] | None
    error: str | None
    latency_ms: float | None
    started_at: UtcDatetime
    finished_at: UtcDatetime | None


class PipelineRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: RunStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    stages: list[StageRunOut]


class AnalysisStatus(BaseModel):
    integration_id: uuid.UUID
    integration_status: IntegrationStatus
    current_stage: PipelineStage | None
    last_error: str | None
    latest_run: PipelineRunOut | None


class SpecVersionOut(BaseModel):
    version: int
    created_at: UtcDatetime
    view: str  # "summary" (schemas omitted) or "full"
    spec: ApiSpec


class DocumentSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    final_url: str
    kind: DocSourceKind
    content_type: str | None
    content_sha256: str
    size_bytes: int
    fetched_at: UtcDatetime


class EndpointOut(BaseModel):
    spec_version: int
    endpoint: EndpointSpec
