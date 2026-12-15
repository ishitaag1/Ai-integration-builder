"""API request/response contracts for integrations, dashboard and audit log."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.docs.safe_fetch import UnsafeURLError, validate_url
from app.models.enums import IntegrationStatus, PipelineStage


def _as_utc(value: datetime) -> datetime:
    # All timestamps are written in UTC; some drivers (SQLite) return them naive.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


class IntegrationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    doc_url: str = Field(min_length=1, max_length=2048)
    app_name: str | None = Field(default=None, max_length=200)

    @field_validator("name", "app_name")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() if isinstance(v, str) else v

    @field_validator("doc_url")
    @classmethod
    def _safe_url(cls, v: str) -> str:
        # Static SSRF checks up front; DNS/IP checks happen again at fetch time.
        try:
            return validate_url(v).url
        except UnsafeURLError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc


class IntegrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    app_name: str | None
    doc_url: str
    status: IntegrationStatus
    current_stage: PipelineStage | None
    created_by: str
    last_error: str | None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class IntegrationList(BaseModel):
    items: list[IntegrationOut]
    total: int


class ActivityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor: str
    action: str
    entity_type: str
    entity_id: str | None
    metadata_json: dict[str, Any]
    created_at: UtcDatetime


class DashboardStats(BaseModel):
    total_integrations: int
    successful_integrations: int
    failed_integrations: int
    in_progress_integrations: int
    recent_activity: list[ActivityOut]


class AuditLogList(BaseModel):
    items: list[ActivityOut]
    total: int
