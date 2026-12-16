"""API contracts for Stage 5 (static validation)."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel

from app.models.enums import IntegrationStatus, RunStatus
from app.schemas.integration import UtcDatetime


class ValidationStarted(BaseModel):
    integration_id: uuid.UUID
    run_id: uuid.UUID
    generation_run_id: uuid.UUID
    artifact_version: int
    status: IntegrationStatus


class CheckOut(BaseModel):
    tool: str
    description: str | None
    passed: bool
    errors: int
    warnings: int
    findings_total: int
    error: str | None
    details: dict[str, Any]
    findings: list[dict[str, Any]]


class ValidationReportOut(BaseModel):
    integration_id: uuid.UUID
    run_id: uuid.UUID
    run_status: RunStatus
    integration_status: IntegrationStatus
    generation_run_id: uuid.UUID | None
    artifact_version: int | None
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    passed: bool | None
    errors: int
    warnings: int
    ruff_version: str | None
    run_error: str | None
    checks: list[CheckOut]
