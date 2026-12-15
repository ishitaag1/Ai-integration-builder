"""Stage 2: build a structured ``ApiSpec`` from OpenAPI documents and doc pages.

Deterministic: no AI. Everything comes from the spec (provenance ``openapi`` with a JSON
pointer) or is quoted from a documentation page (provenance ``doc_page``). Anything the
documents do not establish becomes a ``Gap`` rather than a guess.

Supports OpenAPI 3.0/3.1 fully and Swagger 2.0 at the level needed here (servers, auth,
parameters, request bodies, response schemas).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from app.docs.doc_text import find_sections, to_sections
from app.docs.spec_loader import LoadedSpec
from app.schemas.api_spec import (
    ApiSpec,
    AuthScheme,
    BaseUrl,
    DocExcerpt,
    EndpointSpec,
    FieldInfo,
    Gap,
    PaginationSpec,
    ParameterSpec,
    Provenance,
    RateLimitInfo,
    ResourceGroup,
    ResponseSpec,
    SecurityRequirement,
    SpecSource,
    SpecStats,
)

HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
READ_METHODS = {"get", "head", "options"}

TOKEN_PARAMS = {
    "page_token",
    "pagetoken",
    "cursor",
    "next_token",
    "nexttoken",
    "starting_after",
    "after",
    "continuation_token",
    "continuationtoken",
    "next_cursor",
    "marker",
}
SIZE_PARAMS = {
    "count",
    "limit",
    "page_size",
    "pagesize",
    "per_page",
    "perpage",
    "max_results",
    "maxresults",
    "size",
}
PAGE_PARAMS = {"page", "page_number", "pagenumber"}
OFFSET_PARAMS = {"offset", "skip", "start"}
NEXT_TOKEN_FIELDS = {
    "next_page_token",
    "nextpagetoken",
    "next_cursor",
    "nextcursor",
    "next_token",
    "nexttoken",
    "cursor",
}
NEXT_URL_FIELDS = {"next_page", "nextpage", "next", "next_url", "nexturl", "next_link"}
LIST_FIELD_NAMES = {
    "collection",
    "data",
    "items",
    "results",
    "records",
    "entries",
    "values",
    "list",
    "elements",
}

MAX_DESCRIPTION = 600
SUCCESS_REF_DEPTH = 3
ERROR_REF_DEPTH = 1
FIELD_DEPTH = 3

RATE_LIMIT_RE = re.compile(r"rate[\s_-]?limit|\b429\b|too many requests|throttl", re.I)
RATE_HEADER_RE = re.compile(r"\b(X-RateLimit-[A-Za-z-]+|RateLimit-[A-Za-z-]+|Retry-After)\b", re.I)
NOTE_TOPICS: dict[str, re.Pattern[str]] = {
    "authentication": re.compile(r"authenticat|access token|bearer|api key|oauth", re.I),
    "pagination": re.compile(r"paginat|page_token|next_page|cursor", re.I),
    "errors": re.compile(r"\berrors?\b|status code", re.I),
}


def _trim(text: Any, limit: int = MAX_DESCRIPTION) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _pointer(*parts: str) -> str:
    return "/" + "/".join(p.replace("~", "~0").replace("/", "~1") for p in parts)


# ----------------------------------------------------------------- $ref handling


class RefResolver:
    """Resolves local ``#/...`` references with cycle and depth protection."""

    def __init__(self, document: dict[str, Any]):
        self.document = document
        self.unresolved: set[str] = set()

    def lookup(self, ref: str) -> Any:
        if not ref.startswith("#/"):
            self.unresolved.add(ref)
            return None
        node: Any = self.document
        for raw in ref[2:].split("/"):
            key = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                self.unresolved.add(ref)
                return None
        return node

    def resolve_shallow(self, node: Any, limit: int = 10) -> Any:
        """Follow a chain of $ref at the top level only."""
        seen = 0
        while isinstance(node, dict) and "$ref" in node and seen < limit:
            target = self.lookup(node["$ref"])
            if target is None:
                return {}
            node, seen = target, seen + 1
        return node

    def deref(self, node: Any, max_depth: int, _stack: tuple[str, ...] = ()) -> Any:
        if isinstance(node, dict):
            if "$ref" in node and isinstance(node["$ref"], str):
                ref = node["$ref"]
                name = ref.rsplit("/", 1)[-1]
                if ref in _stack or len(_stack) >= max_depth:
                    return {"x-ref": name, "x-truncated": True}
                target = self.lookup(ref)
                if target is None:
                    return {"x-ref": name, "x-unresolved": True}
                resolved = self.deref(target, max_depth, _stack + (ref,))
                siblings = {k: v for k, v in node.items() if k != "$ref"}
                if siblings and isinstance(resolved, dict):
                    resolved = {**resolved, **self.deref(siblings, max_depth, _stack)}
                return resolved
            out = {}
            for k, v in node.items():
                if k in ("example", "examples"):
                    continue  # keep stored schemas small; has_example is tracked separately
                if k == "description":
                    out[k] = _trim(v, 300)
                else:
                    out[k] = self.deref(v, max_depth, _stack)
            return out
        if isinstance(node, list):
            return [self.deref(v, max_depth, _stack) for v in node]
        return node


# ------------------------------------------------------------------ schema views


def _type_info(schema: dict[str, Any]) -> tuple[str, bool]:
    """(type label, nullable) handling 3.0 ``nullable`` and 3.1 type arrays."""
    t = schema.get("type")
    nullable = bool(schema.get("nullable"))
    if isinstance(t, list):
        nullable = nullable or "null" in t
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if len(non_null) == 1 else "|".join(non_null) or "null"
    if t is None:
        if "properties" in schema:
            t = "object"
        elif "items" in schema:
            t = "array"
        elif any(k in schema for k in ("oneOf", "anyOf")):
            t = "oneOf" if "oneOf" in schema else "anyOf"
        elif "x-ref" in schema:
            t = f"ref:{schema['x-ref']}"
        else:
            t = "any"
    return str(t), nullable


def _merge_all_of(schema: dict[str, Any]) -> dict[str, Any]:
    if "allOf" not in schema:
        return schema
    merged: dict[str, Any] = {k: v for k, v in schema.items() if k != "allOf"}
    props: dict[str, Any] = dict(merged.get("properties", {}))
    required = list(merged.get("required", []))
    for part in schema.get("allOf") or []:
        if isinstance(part, dict):
            part = _merge_all_of(part)
            props.update(part.get("properties", {}))
            required += part.get("required", [])
            merged.setdefault("type", part.get("type"))
    if props:
        merged["properties"] = props
    if required:
        merged["required"] = required
    return merged


def flatten_fields(schema: Any, prefix: str = "", depth: int = 0) -> list[FieldInfo]:
    if not isinstance(schema, dict) or depth > FIELD_DEPTH:
        return []
    schema = _merge_all_of(schema)
    fields: list[FieldInfo] = []
    t, _ = _type_info(schema)
    if t == "array" and isinstance(schema.get("items"), dict):
        return flatten_fields(schema["items"], f"{prefix}[]", depth)
    required = set(schema.get("required") or [])
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        prop = _merge_all_of(prop)
        ptype, nullable = _type_info(prop)
        path = f"{prefix}.{name}" if prefix else name
        fields.append(
            FieldInfo(
                path=path,
                type=ptype,
                required=name in required,
                nullable=nullable,
                format=prop.get("format"),
                description=_trim(prop.get("description"), 200),
            )
        )
        if ptype == "object" or "properties" in prop:
            fields += flatten_fields(prop, path, depth + 1)
        elif ptype == "array" and isinstance(prop.get("items"), dict):
            fields += flatten_fields(prop["items"], f"{path}[]", depth + 1)
    return fields


# ---------------------------------------------------------------- the parser


@dataclass
class SupplementaryDoc:
    url: str
    content: bytes
    content_type: str


class OpenApiParser:
    def __init__(self) -> None:
        self.gaps: list[Gap] = []
        self._gap_ids: set[str] = set()

    def _gap(
        self,
        gap_id: str,
        severity: str,
        category: str,
        message: str,
        related: list[str] | None = None,
    ) -> None:
        if gap_id in self._gap_ids:
            return
        self._gap_ids.add(gap_id)
        self.gaps.append(
            Gap(
                id=gap_id,
                severity=severity,
                category=category,  # type: ignore[arg-type]
                message=message,
                related=related or [],
            )
        )

    # ------------------------------------------------------------------ entry

    def build(
        self,
        specs: list[tuple[str, LoadedSpec]],
        supplementary: list[SupplementaryDoc] | None = None,
    ) -> ApiSpec:
        supplementary = supplementary or []
        if not specs:
            self._gap(
                "no_openapi_spec",
                "blocking",
                "spec",
                "No machine-readable OpenAPI/Swagger description was found. Extracting "
                "endpoints from prose documentation needs the AI stage; nothing has been "
                "guessed.",
            )
            return ApiSpec(
                extraction_method="none",
                rate_limits=self._rate_limits([], supplementary),
                doc_notes=self._doc_notes(supplementary),
                gaps=self.gaps,
                stats=SpecStats(
                    endpoint_count=0,
                    read_endpoint_count=0,
                    write_endpoint_count=0,
                    paginated_endpoint_count=0,
                    resource_count=0,
                    schema_count=0,
                ),
            )

        sources: list[SpecSource] = []
        base_urls: list[BaseUrl] = []
        auth: dict[str, AuthScheme] = {}
        endpoints: list[EndpointSpec] = []
        tag_descriptions: dict[str, str | None] = {}
        schema_count = 0

        for url, loaded in specs:
            doc = loaded.data
            info = doc.get("info") or {}
            sources.append(
                SpecSource(
                    url=url,
                    format=loaded.format,
                    spec_version=loaded.spec_version,
                    title=info.get("title"),
                    version=str(info.get("version")) if info.get("version") is not None else None,
                )
            )
            resolver = RefResolver(doc)
            is_v2 = loaded.spec_version == "2.0"
            spec_base_urls = self._base_urls(doc, url, is_v2)
            base_urls += [b for b in spec_base_urls if b.url not in {x.url for x in base_urls}]
            for scheme in self._auth_schemes(doc, url, is_v2, resolver):
                auth.setdefault(scheme.name, scheme)
            for tag in doc.get("tags") or []:
                if isinstance(tag, dict) and tag.get("name"):
                    tag_descriptions.setdefault(tag["name"], _trim(tag.get("description"), 300))
            components = (
                doc.get("definitions") if is_v2 else (doc.get("components") or {}).get("schemas")
            )
            schema_count += len(components or {})
            endpoints += self._endpoints(doc, url, is_v2, resolver)
            if resolver.unresolved:
                self._gap(
                    f"unresolved_refs:{url}",
                    "warning",
                    "schema",
                    f"{len(resolver.unresolved)} schema reference(s) could not be resolved "
                    "(external or missing); affected schemas are marked x-unresolved.",
                    sorted(resolver.unresolved)[:20],
                )

        self._dedupe_ids(endpoints)
        self._count_auth_usage(auth, endpoints)
        self._spec_level_gaps(base_urls, auth, endpoints)
        resources = self._resources(endpoints, tag_descriptions)
        first = specs[0][1].data.get("info") or {}

        return ApiSpec(
            extraction_method="openapi",
            api_title=first.get("title"),
            api_version=str(first["version"]) if first.get("version") is not None else None,
            description=_trim(first.get("description")),
            spec_sources=sources,
            base_urls=base_urls,
            auth_schemes=list(auth.values()),
            resources=resources,
            endpoints=endpoints,
            rate_limits=self._rate_limits(endpoints, supplementary),
            doc_notes=self._doc_notes(supplementary),
            gaps=self.gaps,
            stats=SpecStats(
                endpoint_count=len(endpoints),
                read_endpoint_count=sum(e.read_only for e in endpoints),
                write_endpoint_count=sum(not e.read_only for e in endpoints),
                paginated_endpoint_count=sum(e.pagination is not None for e in endpoints),
                resource_count=len(resources),
                schema_count=schema_count,
            ),
        )

    # ------------------------------------------------------------ servers & auth

    def _base_urls(self, doc: dict, spec_url: str, is_v2: bool) -> list[BaseUrl]:
        out: list[BaseUrl] = []
        if is_v2:
            host = doc.get("host")
            if host:
                schemes = doc.get("schemes") or ["https"]
                scheme = "https" if "https" in schemes else schemes[0]
                out.append(
                    BaseUrl(
                        url=f"{scheme}://{host}{doc.get('basePath') or ''}".rstrip("/"),
                        provenance=Provenance(
                            source="openapi", source_url=spec_url, pointer="/host"
                        ),
                    )
                )
            return out
        for i, server in enumerate(doc.get("servers") or []):
            if not isinstance(server, dict) or not server.get("url"):
                continue
            raw = server["url"]
            if "{" in raw:
                self._gap(
                    f"server_variables:{raw}",
                    "warning",
                    "base_url",
                    f"Server URL '{raw}' contains variables; the value must be configured "
                    "explicitly.",
                )
            url = urljoin(spec_url, raw) if raw.startswith("/") else raw
            out.append(
                BaseUrl(
                    url=url.rstrip("/"),
                    description=_trim(server.get("description"), 200),
                    provenance=Provenance(
                        source="openapi", source_url=spec_url, pointer=_pointer("servers", str(i))
                    ),
                )
            )
        return out

    def _auth_schemes(
        self, doc: dict, spec_url: str, is_v2: bool, resolver: RefResolver
    ) -> list[AuthScheme]:
        raw = (
            doc.get("securityDefinitions")
            if is_v2
            else (doc.get("components") or {}).get("securitySchemes")
        )
        base = "securityDefinitions" if is_v2 else "components/securitySchemes"
        out = []
        for name, scheme in (raw or {}).items():
            scheme = resolver.resolve_shallow(scheme)
            if not isinstance(scheme, dict):
                continue
            stype = scheme.get("type", "unknown")
            http_scheme = scheme.get("scheme")
            if is_v2 and stype == "basic":
                stype, http_scheme = "http", "basic"
            flows = scheme.get("flows")
            if is_v2 and stype == "oauth2":
                flows = {
                    scheme.get("flow", "unknown"): {
                        k: scheme.get(k)
                        for k in ("authorizationUrl", "tokenUrl", "scopes")
                        if scheme.get(k) is not None
                    }
                }
            out.append(
                AuthScheme(
                    name=name,
                    type=stype,
                    scheme=http_scheme.lower() if isinstance(http_scheme, str) else None,
                    bearer_format=scheme.get("bearerFormat"),
                    api_key_name=scheme.get("name") if stype == "apiKey" else None,
                    api_key_location=scheme.get("in") if stype == "apiKey" else None,
                    flows=flows,
                    description=_trim(scheme.get("description"), 300),
                    provenance=Provenance(
                        source="openapi",
                        source_url=spec_url,
                        pointer="/" + base + "/" + name.replace("/", "~1"),
                    ),
                )
            )
        return out

    # -------------------------------------------------------------- endpoints

    def _endpoints(
        self, doc: dict, spec_url: str, is_v2: bool, resolver: RefResolver
    ) -> list[EndpointSpec]:
        out: list[EndpointSpec] = []
        global_security = doc.get("security")
        for path, item in (doc.get("paths") or {}).items():
            item = resolver.resolve_shallow(item)
            if not isinstance(item, dict):
                continue
            shared_params = item.get("parameters") or []
            for method in HTTP_METHODS:
                op = item.get(method)
                if not isinstance(op, dict):
                    continue
                pointer = _pointer("paths", path, method)
                prov = Provenance(source="openapi", source_url=spec_url, pointer=pointer)
                params, body = self._parameters(
                    shared_params, op.get("parameters") or [], resolver, prov, is_v2
                )
                if not is_v2 and op.get("requestBody"):
                    body = self._request_body(op["requestBody"], resolver)
                responses = self._responses(
                    op.get("responses") or {},
                    resolver,
                    is_v2,
                    op.get("produces") or doc.get("produces"),
                )
                security_raw = op.get("security", global_security)
                security = [
                    SecurityRequirement(scheme=name, scopes=list(scopes or []))
                    for req in (security_raw or [])
                    if isinstance(req, dict)
                    for name, scopes in req.items()
                ]
                tags = [t for t in op.get("tags") or [] if isinstance(t, str)]
                resource = tags[0] if tags else (path.strip("/").split("/")[0] or "root")
                endpoint = EndpointSpec(
                    id=op.get("operationId") or f"{method.upper()} {path}",
                    method=method.upper(),
                    path=path,
                    operation_id=op.get("operationId"),
                    summary=_trim(op.get("summary"), 200),
                    description=_trim(op.get("description")),
                    tags=tags,
                    resource=resource,
                    deprecated=bool(op.get("deprecated")),
                    read_only=method in READ_METHODS,
                    parameters=params,
                    request_body_schema=body,
                    responses=responses,
                    security=security,
                    spec_source=spec_url,
                    provenance=prov,
                )
                self._detect_pagination(endpoint)
                out.append(endpoint)
        return out

    def _parameters(
        self, shared: list, own: list, resolver: RefResolver, prov: Provenance, is_v2: bool
    ) -> tuple[list[ParameterSpec], dict | None]:
        merged: dict[tuple[str, str], dict] = {}
        for raw in list(shared) + list(own):  # operation-level overrides path-level
            p = resolver.resolve_shallow(raw)
            if isinstance(p, dict) and p.get("name") and p.get("in"):
                merged[(p["name"], p["in"])] = p
        params: list[ParameterSpec] = []
        body: dict | None = None
        for (name, location), p in merged.items():
            if is_v2 and location == "body":
                body = resolver.deref(p.get("schema"), SUCCESS_REF_DEPTH)
                continue
            if location not in ("query", "path", "header", "cookie"):
                continue  # formData etc. are not relevant for read integrations
            schema = (
                p.get("schema")
                if not is_v2
                else {
                    k: p[k]
                    for k in ("type", "format", "enum", "default", "minimum", "maximum", "items")
                    if k in p
                }
            )
            params.append(
                ParameterSpec(
                    name=name,
                    location=location,
                    required=bool(p.get("required")),
                    description=_trim(p.get("description"), 300),
                    schema=resolver.deref(schema, 2) if schema else None,
                    provenance=prov,
                )
            )
        return params, body

    def _request_body(self, body: Any, resolver: RefResolver) -> dict | None:
        body = resolver.resolve_shallow(body)
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, dict) or not content:
            return None
        media = "application/json" if "application/json" in content else next(iter(content))
        schema = (content.get(media) or {}).get("schema")
        return resolver.deref(schema, SUCCESS_REF_DEPTH) if schema else None

    def _responses(
        self, responses: dict, resolver: RefResolver, is_v2: bool, produces: list | None
    ) -> list[ResponseSpec]:
        out = []
        for status, resp in responses.items():
            resp = resolver.resolve_shallow(resp)
            if not isinstance(resp, dict):
                continue
            status = str(status)
            success = status.startswith("2")
            depth = SUCCESS_REF_DEPTH if success else ERROR_REF_DEPTH
            content_type, schema_raw, has_example = None, None, False
            if is_v2:
                schema_raw = resp.get("schema")
                content_type = (produces or ["application/json"])[0]
                has_example = bool(resp.get("examples"))
            else:
                content = resp.get("content") or {}
                if content:
                    content_type = (
                        "application/json" if "application/json" in content else next(iter(content))
                    )
                    media = content.get(content_type) or {}
                    schema_raw = media.get("schema")
                    has_example = "example" in media or "examples" in media
            schema = resolver.deref(schema_raw, depth) if schema_raw else None
            if isinstance(schema_raw, dict) and not has_example:
                target = resolver.resolve_shallow(schema_raw)
                has_example = isinstance(target, dict) and "example" in target
            out.append(
                ResponseSpec(
                    status=status,
                    description=_trim(resp.get("description"), 300),
                    content_type=content_type,
                    schema=schema,
                    fields=flatten_fields(schema) if success and schema else [],
                    headers=sorted((resp.get("headers") or {}).keys()),
                    has_example=has_example,
                )
            )
        return out

    # ------------------------------------------------------------- pagination

    @staticmethod
    def _success_response(endpoint: EndpointSpec) -> ResponseSpec | None:
        for r in endpoint.responses:
            if r.status in ("200", "2XX", "2xx") or (r.status.startswith("2") and r.schema_):
                return r
        return None

    def _detect_pagination(self, endpoint: EndpointSpec) -> None:
        if endpoint.method != "GET":
            return
        query = {p.name.lower(): p for p in endpoint.parameters if p.location == "query"}
        success = self._success_response(endpoint)
        schema = _merge_all_of(success.schema_) if success and success.schema_ else {}
        fields = success.fields if success else []

        items_field = None
        if _type_info(schema)[0] == "array":
            items_field = ""
        else:
            arrays = [
                name
                for name, prop in (schema.get("properties") or {}).items()
                if isinstance(prop, dict) and _type_info(prop)[0] == "array"
            ]
            preferred = [a for a in arrays if a.lower() in LIST_FIELD_NAMES]
            items_field = (preferred or arrays or [None])[0]

        token = next((query[n].name for n in query if n in TOKEN_PARAMS), None)
        size = next((query[n] for n in query if n in SIZE_PARAMS), None)
        page = next((query[n].name for n in query if n in PAGE_PARAMS), None)
        offset = next((query[n].name for n in query if n in OFFSET_PARAMS), None)
        next_token = next(
            (
                f.path
                for f in fields
                if "[]" not in f.path and f.path.rsplit(".", 1)[-1].lower() in NEXT_TOKEN_FIELDS
            ),
            None,
        )
        next_url = next(
            (
                f.path
                for f in fields
                if "[]" not in f.path and f.path.rsplit(".", 1)[-1].lower() in NEXT_URL_FIELDS
            ),
            None,
        )
        link_header = success is not None and any(h.lower() == "link" for h in success.headers)

        style = (
            "cursor"
            if token
            else "page"
            if page
            else "offset"
            if offset
            else "link_header"
            if link_header
            else None
        )
        has_list_signal = bool(style or next_token or next_url)
        endpoint.returns_list = items_field is not None and (
            items_field == "" or has_list_signal or (items_field or "").lower() in LIST_FIELD_NAMES
        )

        if style is None:
            if endpoint.returns_list:
                self._gap(
                    "list_without_pagination",
                    "warning",
                    "pagination",
                    "Some list endpoints document no pagination parameters; the "
                    "integration will fetch a single page for these and say so.",
                    [endpoint.id],
                )
                self._append_related("list_without_pagination", endpoint.id)
            return

        size_schema = (size.schema_ or {}) if size else {}
        endpoint.pagination = PaginationSpec(
            style=style,  # type: ignore[arg-type]
            token_param=token,
            page_param=page,
            offset_param=offset,
            size_param=size.name if size else None,
            size_default=size_schema.get("default")
            if isinstance(size_schema.get("default"), int)
            else None,
            size_max=size_schema.get("maximum")
            if isinstance(size_schema.get("maximum"), int)
            else None,
            items_field=items_field or None,
            next_token_field=next_token,
            next_url_field=next_url,
            provenance=endpoint.provenance,
        )
        if style == "cursor" and not (next_token or next_url):
            self._gap(
                "cursor_without_next_field",
                "warning",
                "pagination",
                "Some endpoints accept a cursor parameter but their response schema does "
                "not document where the next cursor is returned.",
                [endpoint.id],
            )
            self._append_related("cursor_without_next_field", endpoint.id)

    def _append_related(self, gap_id: str, endpoint_id: str) -> None:
        for gap in self.gaps:
            if gap.id == gap_id and endpoint_id not in gap.related:
                gap.related.append(endpoint_id)

    # ----------------------------------------------------- whole-spec checks

    @staticmethod
    def _dedupe_ids(endpoints: list[EndpointSpec]) -> None:
        counts: Counter[str] = Counter()
        for e in endpoints:
            counts[e.id] += 1
            if counts[e.id] > 1:
                e.id = f"{e.id}__{counts[e.id]}"

    @staticmethod
    def _count_auth_usage(auth: dict[str, AuthScheme], endpoints: list[EndpointSpec]) -> None:
        usage = Counter(req.scheme for e in endpoints for req in e.security)
        for name, scheme in auth.items():
            scheme.used_by_endpoints = usage.get(name, 0)

    def _spec_level_gaps(
        self,
        base_urls: list[BaseUrl],
        auth: dict[str, AuthScheme],
        endpoints: list[EndpointSpec],
    ) -> None:
        if not base_urls:
            self._gap(
                "no_base_url",
                "blocking",
                "base_url",
                "The spec does not declare a server/base URL. It must be confirmed "
                "before code can call the API.",
            )
        if not auth:
            self._gap(
                "no_auth_schemes",
                "warning",
                "auth",
                "No security schemes are declared in the spec. The authentication "
                "method must be confirmed from the documentation or by the user.",
            )
        for scheme in auth.values():
            if scheme.used_by_endpoints == 0:
                self._gap(
                    f"unused_scheme:{scheme.name}",
                    "info",
                    "auth",
                    f"Security scheme '{scheme.name}' is declared but no operation references it.",
                )
            elif len(endpoints) and scheme.used_by_endpoints < len(endpoints) / 10:
                self._gap(
                    f"rarely_used_scheme:{scheme.name}",
                    "info",
                    "auth",
                    f"Security scheme '{scheme.name}' is referenced by only "
                    f"{scheme.used_by_endpoints} of {len(endpoints)} operations; check "
                    "the authentication guide before relying on it.",
                )
        unauthenticated = [e.id for e in endpoints if not e.security]
        if auth and unauthenticated:
            self._gap(
                "operations_without_security",
                "info",
                "auth",
                f"{len(unauthenticated)} operation(s) declare no security requirement.",
                unauthenticated[:50],
            )
        no_schema = [
            e.id
            for e in endpoints
            if e.read_only and not any(r.status.startswith("2") and r.schema_ for r in e.responses)
        ]
        if no_schema:
            self._gap(
                "read_without_response_schema",
                "warning",
                "schema",
                f"{len(no_schema)} read operation(s) have no documented success response schema.",
                no_schema[:50],
            )
        if endpoints and not any(r.has_example for e in endpoints for r in e.responses):
            self._gap(
                "no_response_examples",
                "info",
                "schema",
                "The spec has no response examples. Sandbox mock responses will be "
                "generated from the response schemas and labelled as synthetic.",
            )
        deprecated = [e.id for e in endpoints if e.deprecated]
        if deprecated:
            self._gap(
                "deprecated_operations",
                "info",
                "endpoint",
                f"{len(deprecated)} operation(s) are marked deprecated and will not be suggested.",
                deprecated[:50],
            )

    @staticmethod
    def _resources(
        endpoints: list[EndpointSpec], tag_descriptions: dict[str, str | None]
    ) -> list[ResourceGroup]:
        groups: dict[str, ResourceGroup] = {}
        for e in endpoints:
            g = groups.setdefault(
                e.resource,
                ResourceGroup(name=e.resource, description=tag_descriptions.get(e.resource)),
            )
            g.endpoint_ids.append(e.id)
            if e.read_only:
                g.read_count += 1
            else:
                g.write_count += 1
        return sorted(groups.values(), key=lambda g: g.name.lower())

    # ------------------------------------------------------------ doc pages

    def _rate_limits(
        self, endpoints: list[EndpointSpec], docs: list[SupplementaryDoc]
    ) -> RateLimitInfo:
        declaring_429 = sum(any(r.status == "429" for r in e.responses) for e in endpoints)
        headers: set[str] = {
            h
            for e in endpoints
            for r in e.responses
            for h in r.headers
            if RATE_HEADER_RE.fullmatch(h) or "ratelimit" in h.lower()
        }
        excerpts: list[DocExcerpt] = []
        for doc in docs:
            sections = to_sections(doc.content, doc.content_type)
            hits = find_sections(sections, RATE_LIMIT_RE)
            for s in hits:
                excerpts.append(
                    DocExcerpt(
                        topic="rate_limits", source_url=doc.url, heading=s.heading, text=s.text
                    )
                )
            if hits:
                # The page is about rate limits: collect header names from all of it, since
                # they are often listed under a differently named heading.
                for s in sections:
                    headers.update(m.group(1) for m in RATE_HEADER_RE.finditer(s.text))
        documented = bool(declaring_429 or headers or excerpts)
        if not documented:
            self._gap(
                "no_rate_limit_docs",
                "warning",
                "rate_limit",
                "No rate-limit information was found. The integration will back off on "
                "HTTP 429 generically, but limits are unknown.",
            )
        elif not declaring_429 and endpoints:
            self._gap(
                "rate_limit_only_in_prose",
                "info",
                "rate_limit",
                "Rate limits are described in documentation pages, not in the spec "
                "(no operation declares a 429 response).",
            )
        # One spelling per header, preferring the documented capitalisation (e.g. Retry-After).
        canonical: dict[str, str] = {}
        for h in sorted(headers, key=lambda x: (x.lower(), x.islower())):
            canonical.setdefault(h.lower(), h)
        return RateLimitInfo(
            documented=documented,
            status_codes=[429] if documented else [],
            headers=sorted(canonical.values(), key=str.lower),
            excerpts=excerpts[:6],
            endpoints_declaring_429=declaring_429,
        )

    @staticmethod
    def _doc_notes(docs: list[SupplementaryDoc]) -> list[DocExcerpt]:
        notes: list[DocExcerpt] = []
        for doc in docs:
            sections = to_sections(doc.content, doc.content_type)
            for topic, pattern in NOTE_TOPICS.items():
                # Headings only: a page that merely mentions OAuth is not an auth note.
                for s in find_sections(
                    sections, pattern, max_sections=2, max_chars=1200, allow_body_matches=False
                ):
                    if not any(n.text == s.text for n in notes):
                        notes.append(
                            DocExcerpt(
                                topic=topic, source_url=doc.url, heading=s.heading, text=s.text
                            )
                        )
        by_topic: dict[str, list[DocExcerpt]] = defaultdict(list)
        for n in notes:
            by_topic[n.topic].append(n)
        return [n for topic in NOTE_TOPICS for n in by_topic[topic][:4]]
