"""Stage 2 parser: structure, provenance, pagination detection and gap reporting."""

from __future__ import annotations

import json

import pytest

from app.docs.openapi_parser import OpenApiParser, RefResolver, SupplementaryDoc, flatten_fields
from app.docs.spec_loader import LoadedSpec
from app.schemas.api_spec import ApiSpec
from tests.fixtures import AUTH_MD, RATE_LIMIT_MD, sample_spec

SPEC_URL = "https://developer.example-sched.test/openapi/main-api.json"


def _build(
    spec: dict | None = None, docs: list[SupplementaryDoc] | None = None, version: str = "3.1.0"
) -> ApiSpec:
    spec = spec if spec is not None else sample_spec()
    loaded = LoadedSpec(data=spec, format="json", spec_version=version)
    return OpenApiParser().build([(SPEC_URL, loaded)], docs or [])


def _ep(api: ApiSpec, endpoint_id: str):
    return next(e for e in api.endpoints if e.id == endpoint_id)


def _gap_ids(api: ApiSpec) -> set[str]:
    return {g.id for g in api.gaps}


def test_basic_structure_and_provenance():
    api = _build()
    assert api.extraction_method == "openapi"
    assert api.api_title == "Example Scheduling API"
    assert [b.url for b in api.base_urls] == ["https://api.example-sched.test"]
    assert api.base_urls[0].provenance.pointer == "/servers/0"
    assert api.stats.endpoint_count == 7
    assert api.stats.write_endpoint_count == 1
    me = _ep(api, "get-current-user")
    assert me.read_only and me.method == "GET"
    assert me.provenance.source == "openapi"
    assert me.provenance.source_url == SPEC_URL
    assert me.provenance.pointer == "/paths/~1users~1me/get"
    assert [s.scheme for s in me.security] == ["oauth2"]


def test_every_fact_has_openapi_or_doc_provenance():
    api = _build(docs=[SupplementaryDoc("https://d.test/rate.md", RATE_LIMIT_MD, "text/markdown")])
    dumped = json.dumps(api.model_dump(mode="json", by_alias=True))
    assert '"ai_inferred"' not in dumped
    for e in api.endpoints:
        assert e.provenance.source == "openapi"
    for a in api.auth_schemes:
        assert a.provenance.source == "openapi" and a.provenance.pointer


def test_auth_schemes_and_usage_counts():
    api = _build()
    schemes = {a.name: a for a in api.auth_schemes}
    assert schemes["oauth2"].type == "http" and schemes["oauth2"].scheme == "bearer"
    assert schemes["oauth2"].used_by_endpoints == 5
    assert schemes["personal_access_token"].used_by_endpoints == 1
    assert schemes["legacy_key"].api_key_name == "X-Api-Key"
    assert schemes["legacy_key"].api_key_location == "header"
    assert "unused_scheme:legacy_key" in _gap_ids(api)


def test_cursor_pagination_detected_from_spec():
    api = _build()
    p = _ep(api, "list-memberships").pagination
    assert p is not None
    assert p.style == "cursor"
    assert p.token_param == "page_token"  # came from a $ref'd parameter
    assert p.size_param == "count" and p.size_default == 20 and p.size_max == 100
    assert p.items_field == "collection"
    assert p.next_token_field == "pagination.next_page_token"
    assert p.next_url_field == "pagination.next_page"
    assert p.provenance.pointer == "/paths/~1memberships/get"


def test_path_level_parameters_are_merged():
    params = {p.name for p in _ep(_build(), "list-events").parameters}
    assert params == {"user", "page_token", "count"}


def test_required_parameters_preserved():
    org = next(p for p in _ep(_build(), "list-memberships").parameters if p.name == "organization")
    assert org.required is True and org.location == "query"


def test_list_without_pagination_is_a_gap_not_a_guess():
    api = _build()
    loc = _ep(api, "list-locations")
    assert loc.returns_list is True
    assert loc.pagination is None
    gap = next(g for g in api.gaps if g.id == "list_without_pagination")
    assert gap.severity == "warning" and "list-locations" in gap.related


def test_single_resource_is_not_a_list():
    me = _ep(_build(), "get-current-user")
    assert me.returns_list is False and me.pagination is None


def test_allof_and_nested_fields_flattened():
    fields = {f.path: f for f in _ep(_build(), "list-memberships").responses[0].fields}
    assert "collection[].role" in fields
    assert "collection[].user.email" in fields
    assert fields["collection[].user.email"].format == "email"
    assert fields["collection[].user.email"].required is True
    assert fields["collection[].user.name"].nullable is True  # 3.1 ["string","null"]


def test_cyclic_refs_are_truncated_not_infinite():
    tree = _ep(_build(), "get-tree")
    schema = tree.responses[0].schema_
    text = json.dumps(schema)
    assert '"x-truncated": true' in text
    assert len(text) < 5000


def test_unresolvable_ref_reported():
    api = _build()
    gap = next(g for g in api.gaps if g.id.startswith("unresolved_refs"))
    assert "other.yaml#/Thing" in gap.related


def test_deprecated_and_unauthenticated_operations_reported():
    ids = _gap_ids(_build())
    assert "deprecated_operations" in ids
    assert "operations_without_security" in ids
    assert "no_response_examples" in ids


def test_missing_servers_is_blocking():
    spec = sample_spec()
    del spec["servers"]
    gap = next(g for g in _build(spec).gaps if g.id == "no_base_url")
    assert gap.severity == "blocking"


def test_server_variables_flagged():
    spec = sample_spec()
    spec["servers"] = [{"url": "https://{region}.api.example.test"}]
    assert any(g.id.startswith("server_variables") for g in _build(spec).gaps)


def test_relative_server_url_resolved_against_spec_url():
    spec = sample_spec()
    spec["servers"] = [{"url": "/v2"}]
    assert _build(spec).base_urls[0].url == "https://developer.example-sched.test/v2"


def test_rate_limits_quoted_from_doc_pages():
    docs = [SupplementaryDoc("https://d.test/rate-limits.md", RATE_LIMIT_MD, "text/markdown")]
    api = _build(docs=docs)
    rl = api.rate_limits
    assert rl.documented is True
    assert rl.headers == ["X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"]
    assert rl.endpoints_declaring_429 == 0
    headings = [e.heading for e in rl.excerpts]
    assert "Current Rate Limits" in headings
    assert all(e.source_url == "https://d.test/rate-limits.md" for e in rl.excerpts)
    # The unheaded preamble mentions rate limits but is not quoted.
    assert all(e.heading for e in rl.excerpts)
    assert "rate_limit_only_in_prose" in _gap_ids(api)


def test_no_rate_limit_information_is_a_gap():
    api = _build()
    assert api.rate_limits.documented is False
    assert "no_rate_limit_docs" in _gap_ids(api)


def test_rate_limit_header_spelling_prefers_documented_case():
    md = b"# Rate Limits\n\nSend `retry-after` ... the Retry-After header gives seconds.\n"
    api = _build(docs=[SupplementaryDoc("https://d.test/r.md", md, "text/markdown")])
    assert api.rate_limits.headers == ["Retry-After"]


def test_doc_notes_ignore_passing_mentions():
    # The rate-limit page mentions OAuth in a body; it must not become an auth note.
    md = b"# Current Rate Limits\n\nOnly 8 OAuth tokens per user per minute.\n"
    api = _build(docs=[SupplementaryDoc("https://d.test/r.md", md, "text/markdown")])
    assert not any(n.topic == "authentication" for n in api.doc_notes)


def test_doc_notes_quote_auth_page():
    docs = [SupplementaryDoc("https://d.test/auth.md", AUTH_MD, "text/markdown")]
    notes = _build(docs=docs).doc_notes
    assert any(n.topic == "authentication" and n.heading == "Authentication" for n in notes)


def test_no_specs_yields_blocking_gap_and_no_endpoints():
    api = OpenApiParser().build([], [])
    assert api.extraction_method == "none"
    assert api.endpoints == []
    assert any(g.id == "no_openapi_spec" and g.severity == "blocking" for g in api.gaps)


def test_swagger_2_basic_support():
    spec = {
        "swagger": "2.0",
        "info": {"title": "Old API", "version": "1"},
        "host": "api.old.test",
        "basePath": "/v1",
        "schemes": ["https"],
        "securityDefinitions": {
            "key": {"type": "apiKey", "in": "header", "name": "X-Key"},
            "basic": {"type": "basic"},
        },
        "security": [{"key": []}],
        "definitions": {"User": {"type": "object", "properties": {"id": {"type": "string"}}}},
        "paths": {
            "/users": {
                "get": {
                    "operationId": "listUsers",
                    "parameters": [
                        {"name": "page", "in": "query", "type": "integer"},
                        {"name": "per_page", "in": "query", "type": "integer", "maximum": 50},
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "schema": {"type": "array", "items": {"$ref": "#/definitions/User"}},
                        }
                    },
                },
                "post": {
                    "operationId": "createUser",
                    "parameters": [
                        {"name": "body", "in": "body", "schema": {"$ref": "#/definitions/User"}}
                    ],
                    "responses": {"201": {"description": "created"}},
                },
            }
        },
    }
    api = _build(spec, version="2.0")
    assert [b.url for b in api.base_urls] == ["https://api.old.test/v1"]
    schemes = {a.name: a for a in api.auth_schemes}
    assert schemes["basic"].type == "http" and schemes["basic"].scheme == "basic"
    users = _ep(api, "listUsers")
    assert users.returns_list is True
    assert users.pagination.style == "page"
    assert users.pagination.size_param == "per_page" and users.pagination.size_max == 50
    assert [s.scheme for s in users.security] == ["key"]  # inherited global security
    assert _ep(api, "createUser").request_body_schema["properties"]["id"]["type"] == "string"


def test_duplicate_operation_ids_are_made_unique():
    spec = sample_spec()
    spec["paths"]["/other"] = {"get": {"operationId": "health", "responses": {}}}
    ids = [e.id for e in _build(spec).endpoints]
    assert len(ids) == len(set(ids))


def test_resource_groups_from_tags():
    groups = {g.name: g for g in _build().resources}
    assert groups["Users"].description == "User records"
    assert groups["Users"].read_count == 2
    assert groups["Events"].write_count == 1
    assert "health" in groups  # untagged -> first path segment


def test_ref_resolver_rejects_external_and_missing():
    r = RefResolver({"a": {"b": 1}})
    assert r.lookup("#/a/b") == 1
    assert r.lookup("#/a/missing") is None
    assert r.lookup("https://evil.test/spec.json#/x") is None
    assert r.unresolved == {"#/a/missing", "https://evil.test/spec.json#/x"}


@pytest.mark.parametrize("depth", [5, 50])
def test_flatten_fields_depth_is_bounded(depth):
    schema: dict = {"type": "string"}
    for i in range(depth):
        schema = {"type": "object", "properties": {f"f{i}": schema}}
    assert len(flatten_fields(schema)) <= 4
