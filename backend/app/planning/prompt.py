"""Builds the Stage 3 (planning) prompt from the parsed spec.

The model sees a compact catalog of the documented *read* endpoints: parameters,
pagination, and the response field paths it may reference. Descriptions are shortened for
size; nothing else is dropped. The catalog is derived from third-party documentation, so
it is wrapped as untrusted content.
"""

from __future__ import annotations

import json
import re

from app.ai.prompts import system_prompt, untrusted_block
from app.planning.context import PlanContext, auth_kind

PLANNER_ROLE = """\
You are an integration architect. You plan read-only data integrations against a SaaS API,
using only what its documentation establishes. A person reviews your plan before any code
is written, and every assumption you make will be shown to them for explicit approval."""

PLANNER_RULES = """\
Planning rules:
- Use only endpoints from the catalog, by their exact id. Only read (GET) endpoints are
  allowed; the integration must never change data in the vendor system.
- Chain calls when a required parameter comes from another response (for example, look up
  the current account or organization first). Reference fields by the exact paths listed
  for that endpoint. For paginated endpoints the paths are relative to one record.
- Do not bind pagination parameters; the generated client pages through results itself.
  Set collect_all_pages to true exactly for endpoints that document pagination.
- Prefer endpoints that return all records for the organization or account over ones that
  return only the authenticated user's own data, when both are documented.
- If the documentation does not define a requested data category directly (for example
  there is no endpoint named "usage"), choose the documented data that best represents it,
  set the category's basis to "inferred" and explain the choice in an assumption. If no
  documented data fits, set supported to false and explain why in limitations.
- Anything not established by the documentation (an inferred field meaning, a parameter
  value, a category interpretation) must be marked basis "inferred" with an assumption.
- Name configuration keys in UPPER_SNAKE_CASE with the application name as prefix. Mark
  credentials as secret. Never put credential values in the plan.
- Keep assumptions few, specific and checkable."""


def _short(text: str | None, limit: int = 200) -> str | None:
    if not text:
        return None
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_catalog(ctx: PlanContext) -> dict:
    idx = ctx.index
    spec = idx.spec
    endpoints = []
    for eid, facts in idx.endpoints.items():
        ep = facts.endpoint
        if ep.method.upper() != "GET" or not ep.read_only:
            continue
        pagination = None
        if ep.pagination:
            pagination = {
                "style": ep.pagination.style,
                "items_field": ep.pagination.items_field,
                "page_size_max": ep.pagination.size_max,
                "client_handles_params": sorted(facts.pagination_params),
            }
        endpoints.append(
            {
                "id": eid,
                "method": ep.method,
                "path": ep.path,
                "resource": ep.resource,
                "summary": _short(ep.summary or ep.description),
                "deprecated": ep.deprecated,
                "auth": sorted({s.scheme for s in ep.security}),
                "parameters": [
                    {
                        "name": p.name,
                        "in": p.location,
                        "required": p.required,
                        "description": _short(p.description, 160),
                    }
                    for p in ep.parameters
                    if p.location in ("query", "path")
                ],
                "pagination": pagination,
                "result_fields": sorted(facts.available_fields),
                "result_fields_are_per_record": facts.record_fields is not None,
            }
        )
    return {
        "api_title": spec.api_title,
        "api_version": spec.api_version,
        "base_urls": idx.base_urls,
        "auth_schemes": [
            {
                "name": a.name,
                "type": a.type,
                "scheme": a.scheme,
                "usable_by_generated_client": auth_kind(a) is not None,
                "used_by_endpoints": a.used_by_endpoints,
                "description": _short(a.description, 300),
            }
            for a in spec.auth_schemes
        ],
        "rate_limits": {
            "documented": spec.rate_limits.documented,
            "headers": spec.rate_limits.headers,
        },
        "known_documentation_gaps": [
            {"severity": g.severity, "message": g.message} for g in spec.gaps
        ],
        "read_endpoints": endpoints,
    }


def build_planning_prompt(
    ctx: PlanContext, *, app_name: str | None, feedback: str | None
) -> tuple[str, str]:
    """Returns (system, user) prompts."""
    system = system_prompt(PLANNER_ROLE, PLANNER_RULES)
    catalog = json.dumps(build_catalog(ctx), indent=1, ensure_ascii=False)
    notes = [
        untrusted_block(f"documentation note: {n.topic}", n.text, source_url=n.source_url)
        for n in ctx.index.spec.doc_notes + ctx.index.spec.rate_limits.excerpts
    ]
    parts = [
        f"Plan a read-only integration for {app_name or 'this API'}.",
        "Requested data categories (plan each exactly once): "
        + ", ".join(f'"{c}"' for c in ctx.categories)
        + ".",
    ]
    if ctx.preferred_auth:
        parts.append(f'The user chose the auth scheme "{ctx.preferred_auth}"; use it.')
    if feedback:
        parts.append(
            "The reviewer rejected the previous plan with this feedback (from the user, "
            f"not from the documentation):\n{feedback.strip()}"
        )
    parts.append("API catalog derived from the documentation:")
    parts.append(untrusted_block("endpoint catalog", catalog, max_chars=400_000))
    if notes:
        parts.append("Relevant documentation excerpts:")
        parts.extend(notes)
    return system, "\n\n".join(parts)
