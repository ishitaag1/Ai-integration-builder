"""API contracts for configuration, planning, review, generation and artifacts."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.codegen.render import RESERVED_MODULE_NAMES
from app.models.enums import IntegrationStatus, PlanStatus, RunKind
from app.schemas.analysis import PipelineRunOut
from app.schemas.integration import UtcDatetime

CATEGORY_PATTERN = r"^[a-z][a-z0-9_]{1,30}$"


class ConfigIn(BaseModel):
    data_categories: list[str] = Field(
        min_length=1, max_length=5, description="Data to integrate, e.g. ['users', 'usage']."
    )
    language: Literal["python"] = "python"
    auth_scheme: str | None = Field(
        default=None, description="Documented auth scheme to use; omit to let the plan choose."
    )
    read_only: Literal[True] = Field(
        default=True, description="Only read-only integrations are supported."
    )

    @field_validator("data_categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        import re

        cleaned = [v.strip().lower() for v in value]
        for v in cleaned:
            if not re.match(CATEGORY_PATTERN, v):
                raise ValueError(
                    f"'{v}' must be 2-31 characters: lowercase letters, digits, underscores."
                )
            if v in RESERVED_MODULE_NAMES:
                raise ValueError(f"'{v}' is reserved; choose another name.")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Categories must be unique.")
        return cleaned


class ConfigOut(BaseModel):
    integration_id: uuid.UUID
    data_categories: list[str]
    language: str
    auth_scheme: str | None
    read_only: bool
    updated_at: UtcDatetime
    superseded_plans: int = 0


class AIRunRequest(BaseModel):
    provider: Literal["anthropic", "openai"] | None = None


class PlanRequest(AIRunRequest):
    feedback: str | None = Field(default=None, max_length=4000)


class RunStarted(BaseModel):
    integration_id: uuid.UUID
    run_id: uuid.UUID
    status: IntegrationStatus
    provider: str
    model: str


class PlanOut(BaseModel):
    version: int
    status: PlanStatus
    spec_version: int
    created_at: UtcDatetime
    ai_provider: str | None
    ai_model: str | None
    request: dict[str, Any]
    plan: dict[str, Any]
    inferred_items: list[dict[str, Any]]
    accepted_assumptions: list[str]
    reviewed_by: str | None
    reviewed_at: UtcDatetime | None
    review_note: str | None


class PlanSummary(BaseModel):
    version: int
    status: PlanStatus
    spec_version: int
    created_at: UtcDatetime
    ai_provider: str | None
    ai_model: str | None
    assumptions: int
    reviewed_by: str | None


class ApproveIn(BaseModel):
    accepted_assumptions: list[str] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=2000)


class RejectIn(BaseModel):
    feedback: str = Field(min_length=3, max_length=4000)


class RunOut(PipelineRunOut):
    kind: RunKind
    ai_provider: str | None
    ai_model: str | None


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    path: str
    version: int
    generated_by: str
    purpose: str | None
    sha256: str
    size_bytes: int
    endpoints_used: list[str]
    plan_version: int | None


class ArtifactList(BaseModel):
    run_id: uuid.UUID
    created_at: UtcDatetime
    package: str | None
    files: list[ArtifactOut]


class ArtifactContent(ArtifactOut):
    content: str
