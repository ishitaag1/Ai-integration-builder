"""Persistent entities for AI Integration Studio.

Overview of the lifecycle these tables record:

    Integration ─┬─ DocumentSource*      (Stage 1 raw inputs, content-hashed)
                 ├─ ApiSpecVersion*      (Stage 2 structured spec + documented gaps)
                 ├─ IntegrationConfig    (user's data selection / auth choice)
                 ├─ IntegrationPlan*     (Stage 3 plan; a person approves it before codegen)
                 ├─ PipelineRun* ── StageRun*   (every AI/tool stage, inputs and outputs)
                 │        └─ GeneratedArtifact* ── ValidationResult*, TestRun*
                 ├─ Credential*          (encrypted at rest, only last4 ever readable)
                 └─ Deployment*          (human approval + rollback history)
    AuditLog (append-only, every state-changing action)
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, IdMixin, JsonType, TimestampMixin, utcnow
from app.models.enums import (
    CredentialKind,
    DeploymentStatus,
    DocSourceKind,
    IntegrationStatus,
    PipelineStage,
    PlanStatus,
    RunKind,
    RunStatus,
)


def _enum(e: type) -> Enum:
    return Enum(e, native_enum=False, length=32, values_callable=lambda x: [m.value for m in x])


class Integration(IdMixin, TimestampMixin, Base):
    __tablename__ = "integrations"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    app_name: Mapped[str | None] = mapped_column(String(200))
    doc_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[IntegrationStatus] = mapped_column(
        _enum(IntegrationStatus), default=IntegrationStatus.DRAFT, nullable=False, index=True
    )
    current_stage: Mapped[PipelineStage | None] = mapped_column(_enum(PipelineStage))
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)

    doc_sources: Mapped[list[DocumentSource]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )
    spec_versions: Mapped[list[ApiSpecVersion]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )
    config: Mapped[IntegrationConfig | None] = relationship(
        back_populates="integration", cascade="all, delete-orphan", uselist=False
    )
    runs: Mapped[list[PipelineRun]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )
    plans: Mapped[list[IntegrationPlan]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )
    credentials: Mapped[list[Credential]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )
    deployments: Mapped[list[Deployment]] = relationship(
        back_populates="integration", cascade="all, delete-orphan"
    )


class DocumentSource(IdMixin, Base):
    """A single fetched documentation resource (spec file, markdown page, HTML page)."""

    __tablename__ = "document_sources"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    final_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    kind: Mapped[DocSourceKind] = mapped_column(_enum(DocSourceKind), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(200))
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    integration: Mapped[Integration] = relationship(back_populates="doc_sources")


class ApiSpecVersion(IdMixin, Base):
    """Structured API specification (Stage 2 output). Every item carries provenance."""

    __tablename__ = "api_spec_versions"
    __table_args__ = (UniqueConstraint("integration_id", "version"),)

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec_json: Mapped[dict] = mapped_column(JsonType, nullable=False)
    gaps_json: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    ai_provider: Mapped[str | None] = mapped_column(String(32))
    ai_model: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    integration: Mapped[Integration] = relationship(back_populates="spec_versions")


class IntegrationConfig(IdMixin, TimestampMixin, Base):
    __tablename__ = "integration_configs"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    selected_resources: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="python")
    auth_type: Mapped[str | None] = mapped_column(String(64))
    scopes: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Items the user explicitly accepted although they were not backed by documentation.
    confirmed_inferences: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)

    integration: Mapped[Integration] = relationship(back_populates="config")


class IntegrationPlan(IdMixin, Base):
    """Stage 3 output. Immutable once written; review changes only its status fields."""

    __tablename__ = "integration_plans"
    __table_args__ = (UniqueConstraint("integration_id", "version"),)

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec_version: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="SET NULL")
    )
    status: Mapped[PlanStatus] = mapped_column(
        _enum(PlanStatus), default=PlanStatus.PENDING_REVIEW, nullable=False
    )
    plan_json: Mapped[dict] = mapped_column(JsonType, nullable=False)
    # Inputs the plan was made for (data selection, preferred auth, reviewer feedback).
    request_json: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    ai_provider: Mapped[str | None] = mapped_column(String(32))
    ai_model: Mapped[str | None] = mapped_column(String(100))
    accepted_assumptions: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    reviewed_by: Mapped[str | None] = mapped_column(String(200))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    integration: Mapped[Integration] = relationship(back_populates="plans")


class PipelineRun(IdMixin, Base):
    __tablename__ = "pipeline_runs"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[RunKind] = mapped_column(
        _enum(RunKind), default=RunKind.ANALYSIS, nullable=False, index=True
    )
    status: Mapped[RunStatus] = mapped_column(
        _enum(RunStatus), default=RunStatus.PENDING, nullable=False
    )
    ai_provider: Mapped[str | None] = mapped_column(String(32))
    ai_model: Mapped[str | None] = mapped_column(String(100))
    # For validation and testing runs: the generation run whose files were checked.
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="SET NULL"), index=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    integration: Mapped[Integration] = relationship(back_populates="runs")
    stages: Mapped[list[StageRun]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="StageRun.started_at"
    )
    artifacts: Mapped[list[GeneratedArtifact]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class StageRun(IdMixin, Base):
    """One execution of one pipeline stage, with its JSON input/output for traceability."""

    __tablename__ = "stage_runs"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage: Mapped[PipelineStage] = mapped_column(_enum(PipelineStage), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[RunStatus] = mapped_column(
        _enum(RunStatus), default=RunStatus.PENDING, nullable=False
    )
    input_json: Mapped[dict | None] = mapped_column(JsonType)
    output_json: Mapped[dict | None] = mapped_column(JsonType)
    ai_provider: Mapped[str | None] = mapped_column(String(32))
    ai_model: Mapped[str | None] = mapped_column(String(100))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    run: Mapped[PipelineRun] = relationship(back_populates="stages")


class GeneratedArtifact(IdMixin, Base):
    """One generated file. Versions are immutable; rollback re-points a deployment."""

    __tablename__ = "generated_artifacts"
    __table_args__ = (UniqueConstraint("run_id", "version", "path"),)

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str | None] = mapped_column(Text)
    generated_by: Mapped[str] = mapped_column(String(16), nullable=False, default="template")
    plan_version: Mapped[int | None] = mapped_column(Integer)
    endpoints_used: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    run: Mapped[PipelineRun] = relationship(back_populates="artifacts")


class ValidationResult(IdMixin, Base):
    __tablename__ = "validation_results"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    tool: Mapped[str] = mapped_column(String(64), nullable=False)  # ruff, ast, policy, ...
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    findings_json: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TestRun(IdMixin, Base):
    __tablename__ = "test_runs"
    __test__ = False  # stop pytest trying to collect this class

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)  # "mock" | "live_readonly"
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus), nullable=False)
    summary_json: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    logs: Mapped[str] = mapped_column(Text, nullable=False, default="")  # already redacted
    exit_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Credential(IdMixin, Base):
    """Encrypted credential. The plaintext is only decrypted to inject into a sandbox."""

    __tablename__ = "credentials"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[CredentialKind] = mapped_column(_enum(CredentialKind), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    encrypted_value: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    last4: Mapped[str] = mapped_column(String(4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    integration: Mapped[Integration] = relationship(back_populates="credentials")


class Deployment(IdMixin, TimestampMixin, Base):
    __tablename__ = "deployments"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="RESTRICT"), nullable=False
    )
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[DeploymentStatus] = mapped_column(
        _enum(DeploymentStatus), default=DeploymentStatus.PENDING_APPROVAL, nullable=False
    )
    readiness_json: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    requested_by: Mapped[str] = mapped_column(String(200), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(200))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rolled_back_from_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("deployments.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(Text)

    integration: Mapped[Integration] = relationship(back_populates="deployments")


class AuditLog(IdMixin, Base):
    """Append-only audit trail. Updates/deletes are rejected by the ORM and, on PostgreSQL,
    by a database trigger created in the initial migration."""

    __tablename__ = "audit_logs"

    actor: Mapped[str] = mapped_column(String(200), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), index=True)
    metadata_json: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    ip_address: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
