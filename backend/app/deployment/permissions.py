"""What an approved integration may do, stated from the plan and the documented spec.

Shown to the approver before deployment. Every item comes from the approved plan or the
parsed documentation; nothing is inferred except the "likely personal data" flag, which
is labelled as a guess from the field name.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.codegen.render import auth_info
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan

PERSONAL_HINT = re.compile(
    r"(^|_)(email|e_mail|name|first_name|last_name|phone|address|avatar|birth|ip)($|_)"
)


def permission_summary(index: SpecIndex, plan: IntegrationPlan) -> dict:
    auth = auth_info(index, plan)
    scheme = index.auth_schemes[plan.auth_scheme]
    endpoints, scopes, scopes_documented = [], set(), False
    seen: set[str] = set()
    for cat in plan.categories:
        if not cat.supported:
            continue
        for step in cat.steps:
            if step.endpoint_id in seen:
                continue
            seen.add(step.endpoint_id)
            ep = index.endpoints[step.endpoint_id].endpoint
            for req in ep.security:
                if req.scheme == plan.auth_scheme and req.scopes:
                    scopes_documented = True
                    scopes.update(req.scopes)
            endpoints.append(
                {
                    "endpoint_id": ep.id,
                    "method": ep.method,
                    "path": ep.path,
                    "read_only": ep.read_only and ep.method.upper() == "GET",
                    "paginated": ep.pagination is not None,
                }
            )
    data = [
        {
            "category": cat.category,
            "fields": [
                {
                    "name": f.name,
                    "source": f"{f.from_step}.{f.source_field}",
                    "basis": f.basis,
                    "likely_personal_data": bool(PERSONAL_HINT.search(f.name.lower())),
                }
                for f in cat.output_fields
            ],
        }
        for cat in plan.categories
        if cat.supported
    ]
    return {
        "api": index.spec.api_title,
        "base_url": plan.base_url,
        "network_destinations": sorted({urlsplit(plan.base_url).hostname or plan.base_url}),
        "access": "read-only"
        if all(e["read_only"] for e in endpoints)
        else "includes write operations",
        "authentication": {
            "scheme": plan.auth_scheme,
            "type": scheme.type,
            "kind": auth["kind"],
            "config_keys": auth["config_keys"],
            "credentials_stored_in_release": False,
        },
        "scopes": {
            "documented": scopes_documented,
            "required": sorted(scopes),
            "note": None
            if scopes_documented
            else "The documentation lists no scopes for these endpoints; the credential's "
            "own permissions decide what it can read. Use the narrowest credential available.",
        },
        "endpoints": endpoints,
        "data_collected": data,
        "personal_data_note": "Fields flagged as likely personal data are a guess from the "
        "field name; review them against your data policy.",
        "config_keys": [
            {"name": c.name, "secret": c.secret, "required": c.required} for c in plan.config_keys
        ],
    }
