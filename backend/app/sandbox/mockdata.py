"""Mock API fixtures built from the documented response schemas (runs on the host).

Only endpoints in the approved plan are mocked. Every value is synthesised
deterministically from the documented schema (type, format, enum), so the sandbox can
later compare what the integration output against exactly what the mock served.
Paginated endpoints are served as two pages (2 + 1 records) to prove pagination works.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan

MOCK_ORIGIN = "https://mock.invalid"  # used inside data values; never contacted
PAGE_TWO_TOKEN = "mock-page-2"  # noqa: S105 - pagination cursor, not a credential
FIRST_PAGE_ITEMS = 2
SECOND_PAGE_ITEMS = 1
UNPAGINATED_LIST_ITEMS = 2
MAX_DEPTH = 6


def _first_type(schema: dict) -> str | None:
    t = schema.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        return non_null[0] if non_null else None
    return t


def synthesize(schema: Any, name: str, n: int, depth: int = 0) -> Any:
    """A deterministic example value for ``schema``; ``n`` distinguishes records."""
    if not isinstance(schema, dict) or depth > MAX_DEPTH or schema.get("x-truncated"):
        return None
    for key in ("oneOf", "anyOf", "allOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            if key == "allOf":
                merged: dict = {}
                for part in options:
                    value = synthesize(part, name, n, depth + 1)
                    if isinstance(value, dict):
                        merged.update(value)
                return merged
            return synthesize(options[0], name, n, depth + 1)
    if "enum" in schema and schema["enum"]:
        values = [v for v in schema["enum"] if v is not None]
        return values[(n - 1) % len(values)] if values else None
    kind = _first_type(schema) or ("object" if "properties" in schema else None)
    if kind == "object":
        props = schema.get("properties") or {}
        return {k: synthesize(v, k, n, depth + 1) for k, v in props.items()}
    if kind == "array":
        return [synthesize(schema.get("items") or {}, name, n, depth + 1)]
    if kind == "string":
        fmt = schema.get("format")
        if fmt == "date-time":
            return f"2026-01-{n:02d}T10:00:00.000000Z"
        if fmt == "date":
            return f"2026-01-{n:02d}"
        if fmt == "email":
            return f"{name.replace('_', '.')}{n}@example.com"
        if fmt in {"uri", "url"}:
            return f"{MOCK_ORIGIN}/{name}/{n}"
        if fmt == "uuid":
            return f"00000000-0000-4000-8000-{n:012d}"
        return f"{name}-{n}"
    if kind == "integer":
        return n
    if kind == "number":
        return float(n)
    if kind == "boolean":
        return n % 2 == 1
    return None


def _set_path(data: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = data.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            data[part] = nxt
        data = nxt
    data[parts[-1]] = value


def _success_schema(endpoint) -> dict | None:
    for response in endpoint.responses:
        if response.status.startswith("2") and isinstance(response.schema_, dict):
            return response.schema_
    return None


def _items_schema(schema: dict, items_field: str) -> dict:
    node: Any = schema
    for part in items_field.split("."):
        node = (node.get("properties") or {}).get(part) if isinstance(node, dict) else None
    return (node or {}).get("items") or {} if isinstance(node, dict) else {}


def path_regex(path: str) -> str:
    """'/users/{uuid}' -> '^/users/(?P<uuid>[^/]+)$'"""
    out, pos = "^", 0
    for m in re.finditer(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", path):
        out += re.escape(path[pos : m.start()]) + f"(?P<{m.group(1)}>[^/]+)"
        pos = m.end()
    return out + re.escape(path[pos:]) + "$"


def endpoint_fixture(index: SpecIndex, endpoint_id: str) -> dict:
    facts = index.endpoints[endpoint_id]
    ep = facts.endpoint
    schema = _success_schema(ep) or {}
    pagination = ep.pagination.model_dump(exclude={"provenance"}) if ep.pagination else None
    documented = sorted(p.name for p in ep.parameters if p.location == "query")
    required = sorted(p.name for p in ep.parameters if p.location == "query" and p.required)
    fixture: dict[str, Any] = {
        "method": ep.method,
        "path": ep.path,
        "path_regex": path_regex(ep.path),
        "query_params": documented,
        "required_query_params": required,
        "pagination": pagination,
    }
    items_field = (pagination or {}).get("items_field")
    if items_field:
        item_schema = _items_schema(schema, items_field)
        base = synthesize(schema, "response", 1) or {}
        base = base if isinstance(base, dict) else {}
        first = [synthesize(item_schema, "item", n) for n in range(1, FIRST_PAGE_ITEMS + 1)]
        second = [
            synthesize(item_schema, "item", n)
            for n in range(FIRST_PAGE_ITEMS + 1, FIRST_PAGE_ITEMS + SECOND_PAGE_ITEMS + 1)
        ]
        pages = []
        for items in (first, second):
            body = _clear_pagination(dict(base), pagination)
            _set_path(body, items_field, items)
            pages.append(body)
        fixture["pages"] = pages
    elif ep.returns_list and _first_type(schema) == "array":
        fixture["body"] = [
            synthesize(schema.get("items") or {}, "item", n)
            for n in range(1, UNPAGINATED_LIST_ITEMS + 1)
        ]
    else:
        fixture["body"] = synthesize(schema, "response", 1)
    return fixture


def _clear_pagination(body: dict, pagination: dict) -> dict:
    """Remove synthesised next-page markers; the mock server sets real ones per page."""
    for key in ("next_token_field", "next_url_field"):
        dotted = pagination.get(key)
        if dotted:
            _set_path(body, dotted, None)
    return body


def build_fixtures(index: SpecIndex, plan: IntegrationPlan, auth: dict) -> dict:
    """Everything the mock server needs, plus the fake credentials the code will use."""
    endpoint_ids = sorted({s.endpoint_id for c in plan.categories for s in c.steps})
    config_values = {}
    for key in plan.config_keys:
        if key.secret:
            config_values[key.name] = "sandbox-fake-" + secrets.token_hex(12)
        else:
            config_values[key.name] = f"mock-{key.name.lower()}"
    return {
        "endpoints": {eid: endpoint_fixture(index, eid) for eid in endpoint_ids},
        "auth": {**auth, "values": [config_values[k] for k in auth.get("config_keys", [])]},
        "config_values": config_values,
        "page_two_token": PAGE_TWO_TOKEN,
    }
