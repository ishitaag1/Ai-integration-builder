"""Stage 1 output contract: what documentation was found and how."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SourceRole = Literal["entry", "openapi", "api_catalog", "llms_index", "index_page", "supplementary"]
DiscoveryMethod = Literal[
    "entry", "api_catalog", "llms_txt", "page_link", "index_page", "well_known_path"
]
DiscoveryOutcome = Literal["spec", "index", "document", "not_spec", "error", "skipped"]


class DocSourceRef(BaseModel):
    url: str
    final_url: str
    role: SourceRole
    kind: Literal["openapi", "markdown", "html", "llms_index", "api_catalog"]
    content_type: str
    sha256: str
    size_bytes: int
    title: str | None = None


class DiscoveryAttempt(BaseModel):
    url: str
    method: DiscoveryMethod
    outcome: DiscoveryOutcome
    detail: str | None = None


class DocBundle(BaseModel):
    """Stage 1 output. Content bytes are stored separately (DocumentSource rows)."""

    schema_version: Literal["1"] = "1"
    entry_url: str
    final_entry_url: str
    sources: list[DocSourceRef] = Field(default_factory=list)
    attempts: list[DiscoveryAttempt] = Field(default_factory=list)

    @property
    def spec_sources(self) -> list[DocSourceRef]:
        return [s for s in self.sources if s.role == "openapi"]
