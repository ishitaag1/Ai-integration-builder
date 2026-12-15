"""Enumerations shared by models and API schemas.

Stored as plain strings (``native_enum=False``) so adding a value never needs a
PostgreSQL ``ALTER TYPE``.
"""

from __future__ import annotations

from enum import StrEnum


class IntegrationStatus(StrEnum):
    DRAFT = "draft"
    ANALYZING = "analyzing"
    ANALYZED = "analyzed"
    CONFIGURED = "configured"
    GENERATING = "generating"
    GENERATED = "generated"
    VALIDATING = "validating"
    TESTING = "testing"
    READY_FOR_APPROVAL = "ready_for_approval"
    DEPLOYED = "deployed"
    FAILED = "failed"


class PipelineStage(StrEnum):
    DOC_EXTRACTION = "doc_extraction"  # Stage 1
    API_UNDERSTANDING = "api_understanding"  # Stage 2
    PLANNING = "planning"  # Stage 3
    CODE_GENERATION = "code_generation"  # Stage 4
    STATIC_VALIDATION = "static_validation"  # Stage 5
    SANDBOX_TESTING = "sandbox_testing"  # Stage 6
    ERROR_CORRECTION = "error_correction"  # Stage 7


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DocSourceKind(StrEnum):
    OPENAPI = "openapi"
    MARKDOWN = "markdown"
    HTML = "html"
    LLMS_INDEX = "llms_index"
    API_CATALOG = "api_catalog"


class CredentialKind(StrEnum):
    PERSONAL_ACCESS_TOKEN = "personal_access_token"  # noqa: S105 - enum label, not a secret
    OAUTH_CLIENT = "oauth_client"
    API_KEY = "api_key"


class DeploymentStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    DEPLOYED = "deployed"
    ROLLED_BACK = "rolled_back"
