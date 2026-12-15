"""Stage 2 output contract: the structured, provenance-tagged API specification.

Every fact the later stages can act on (base URL, auth, endpoints, pagination, rate limits)
carries a ``Provenance`` that says where it came from. Only ``openapi``, ``doc_page`` and
``user_confirmed`` facts may be turned into code; ``ai_inferred`` facts are shown to the user
with a warning and stay out of generated code until confirmed.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ProvenanceSource = Literal["openapi", "doc_page", "ai_inferred", "user_confirmed"]


class Provenance(BaseModel):
    source: ProvenanceSource
    source_url: str | None = None
    pointer: str | None = None  # JSON pointer into the spec, e.g. /paths/~1users~1me/get
    excerpt: str | None = None  # short quote from a doc page


class FieldInfo(BaseModel):
    """Flattened view of a schema property, for the API Explorer."""

    path: str  # e.g. "collection[].email"
    type: str
    required: bool = False
    nullable: bool = False
    format: str | None = None
    description: str | None = None


class ParameterSpec(BaseModel):
    name: str
    location: Literal["query", "path", "header", "cookie"]
    required: bool = False
    description: str | None = None
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    provenance: Provenance

    model_config = {"populate_by_name": True}


class ResponseSpec(BaseModel):
    status: str
    description: str | None = None
    content_type: str | None = None
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    fields: list[FieldInfo] = Field(default_factory=list)
    headers: list[str] = Field(default_factory=list)
    has_example: bool = False

    model_config = {"populate_by_name": True}


class PaginationSpec(BaseModel):
    style: Literal["cursor", "page", "offset", "link_header"]
    token_param: str | None = None  # cursor style
    page_param: str | None = None  # page style
    offset_param: str | None = None  # offset style
    size_param: str | None = None
    size_default: int | None = None
    size_max: int | None = None
    items_field: str | None = None  # response field holding the list, e.g. "collection"
    next_token_field: str | None = None  # e.g. "pagination.next_page_token"
    next_url_field: str | None = None  # e.g. "pagination.next_page"
    provenance: Provenance


class SecurityRequirement(BaseModel):
    scheme: str
    scopes: list[str] = Field(default_factory=list)


class EndpointSpec(BaseModel):
    id: str
    method: str
    path: str
    operation_id: str | None = None
    summary: str | None = None
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    resource: str
    deprecated: bool = False
    read_only: bool
    parameters: list[ParameterSpec] = Field(default_factory=list)
    request_body_schema: dict[str, Any] | None = None
    responses: list[ResponseSpec] = Field(default_factory=list)
    security: list[SecurityRequirement] = Field(default_factory=list)
    pagination: PaginationSpec | None = None
    returns_list: bool = False
    spec_source: str
    provenance: Provenance


class AuthScheme(BaseModel):
    name: str
    type: str  # http | apiKey | oauth2 | openIdConnect | mutualTLS
    scheme: str | None = None  # bearer | basic (type=http)
    bearer_format: str | None = None
    api_key_name: str | None = None
    api_key_location: str | None = None
    flows: dict[str, Any] | None = None
    description: str | None = None
    used_by_endpoints: int = 0
    provenance: Provenance


class BaseUrl(BaseModel):
    url: str
    description: str | None = None
    provenance: Provenance


class DocExcerpt(BaseModel):
    """Verbatim quote from a documentation page (provenance: doc_page)."""

    topic: str
    source_url: str
    heading: str | None = None
    text: str


class RateLimitInfo(BaseModel):
    documented: bool
    status_codes: list[int] = Field(default_factory=list)
    headers: list[str] = Field(default_factory=list)
    excerpts: list[DocExcerpt] = Field(default_factory=list)
    endpoints_declaring_429: int = 0


class ResourceGroup(BaseModel):
    name: str
    description: str | None = None
    endpoint_ids: list[str] = Field(default_factory=list)
    read_count: int = 0
    write_count: int = 0


class Gap(BaseModel):
    """Something the documentation does not establish. Never silently filled in."""

    id: str
    severity: Literal["blocking", "warning", "info"]
    category: Literal["spec", "base_url", "auth", "pagination", "rate_limit", "schema", "endpoint"]
    message: str
    related: list[str] = Field(default_factory=list)


class SpecSource(BaseModel):
    url: str
    format: Literal["json", "yaml"]
    spec_version: str  # e.g. "3.1.0" or "2.0"
    title: str | None = None
    version: str | None = None


class SpecStats(BaseModel):
    endpoint_count: int
    read_endpoint_count: int
    write_endpoint_count: int
    paginated_endpoint_count: int
    resource_count: int
    schema_count: int


class ApiSpec(BaseModel):
    schema_version: Literal["1"] = "1"
    extraction_method: Literal["openapi", "none"]
    api_title: str | None = None
    api_version: str | None = None
    description: str | None = None
    spec_sources: list[SpecSource] = Field(default_factory=list)
    base_urls: list[BaseUrl] = Field(default_factory=list)
    auth_schemes: list[AuthScheme] = Field(default_factory=list)
    resources: list[ResourceGroup] = Field(default_factory=list)
    endpoints: list[EndpointSpec] = Field(default_factory=list)
    rate_limits: RateLimitInfo
    doc_notes: list[DocExcerpt] = Field(default_factory=list)  # auth, conventions, errors
    gaps: list[Gap] = Field(default_factory=list)
    stats: SpecStats
