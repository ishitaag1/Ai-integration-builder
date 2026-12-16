"""Read-only index over an ``ApiSpec`` used to ground plans and generated code.

Everything the planner may reference (endpoints, parameters, response fields, auth
schemes, base URLs) is looked up here. Anything not found here is, by definition, not
documented.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.schemas.api_spec import ApiSpec, AuthScheme, EndpointSpec

# Auth scheme shapes the generated client knows how to apply.
SUPPORTED_AUTH = {
    ("http", "bearer"): "bearer",
    ("http", "basic"): "basic",
    ("apiKey", None): "api_key",
    ("oauth2", None): "bearer",  # an OAuth access token is sent as a bearer token
}
AUTH_KEY_COUNT = {"bearer": 1, "basic": 2, "api_key": 1}


def auth_kind(scheme: AuthScheme) -> str | None:
    if scheme.type == "http":
        return SUPPORTED_AUTH.get(("http", (scheme.scheme or "").lower()))
    if scheme.type == "apiKey":
        return "api_key" if scheme.api_key_location in ("header", "query") else None
    return SUPPORTED_AUTH.get((scheme.type, None))


@dataclass
class EndpointFacts:
    endpoint: EndpointSpec
    response_fields: set[str]  # absolute dotted paths of the success response
    record_fields: set[str] | None  # item-relative paths when the endpoint is paginated
    query_params: dict[str, bool]  # name -> required
    path_params: dict[str, bool]

    @property
    def available_fields(self) -> set[str]:
        """Field paths a plan may reference for one result of this endpoint: per record for
        paginated endpoints, otherwise the whole response body."""
        return self.record_fields if self.record_fields is not None else self.response_fields

    @property
    def pagination_params(self) -> set[str]:
        p = self.endpoint.pagination
        if not p:
            return set()
        return {x for x in (p.token_param, p.page_param, p.offset_param, p.size_param) if x}


@dataclass
class SpecIndex:
    spec: ApiSpec
    endpoints: dict[str, EndpointFacts] = field(default_factory=dict)
    auth_schemes: dict[str, AuthScheme] = field(default_factory=dict)
    base_urls: list[str] = field(default_factory=list)

    @classmethod
    def build(cls, spec: ApiSpec) -> SpecIndex:
        index = cls(spec=spec)
        for ep in spec.endpoints:
            success = next((r for r in ep.responses if r.status.startswith("2")), None)
            fields = {f.path for f in success.fields} if success else set()
            record = None
            if ep.pagination and ep.pagination.items_field:
                prefix = f"{ep.pagination.items_field}[]."
                record = {f[len(prefix) :] for f in fields if f.startswith(prefix)}
            index.endpoints[ep.id] = EndpointFacts(
                endpoint=ep,
                response_fields=fields,
                record_fields=record,
                query_params={p.name: p.required for p in ep.parameters if p.location == "query"},
                path_params={p.name: p.required for p in ep.parameters if p.location == "path"},
            )
        index.auth_schemes = {a.name: a for a in spec.auth_schemes}
        index.base_urls = [b.url for b in spec.base_urls]
        return index


@dataclass
class PlanContext:
    """Validation context for an ``IntegrationPlan`` produced for a given request."""

    index: SpecIndex
    categories: list[str]
    preferred_auth: str | None = None
