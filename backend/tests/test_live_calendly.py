"""Live end-to-end Stage 1-2 against the real Calendly docs (run with: pytest -m network).

Assertions are about structure that the brief depends on (users, usage-related endpoints,
cursor pagination, bearer auth), not about exact counts that Calendly may change.
"""

from __future__ import annotations

import pytest

from app.security.rate_limit import analysis_limiter

CALENDLY_URL = "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer"


@pytest.mark.network
def test_calendly_analysis_end_to_end(client):
    analysis_limiter.reset()
    iid = client.post(
        "/api/integrations", json={"name": "Calendly", "doc_url": CALENDLY_URL}
    ).json()["id"]
    assert client.post(f"/api/integrations/{iid}/analyze").status_code == 202

    status = client.get(f"/api/integrations/{iid}/analysis").json()
    assert status["integration_status"] == "analyzed", status["last_error"]

    spec = client.get(f"/api/integrations/{iid}/spec").json()["spec"]
    assert spec["extraction_method"] == "openapi"
    assert len(spec["spec_sources"]) >= 1
    assert "https://api.calendly.com" in [b["url"] for b in spec["base_urls"]]
    assert any(a["type"] == "http" and a["scheme"] == "bearer" for a in spec["auth_schemes"])

    by_path = {(e["method"], e["path"]): e for e in spec["endpoints"]}
    for path in ("/users/me", "/organization_memberships", "/scheduled_events"):
        assert ("GET", path) in by_path, path
    memberships = by_path[("GET", "/organization_memberships")]
    assert memberships["pagination"]["style"] == "cursor"
    assert memberships["pagination"]["token_param"] == "page_token"
    assert memberships["pagination"]["next_token_field"] == "pagination.next_page_token"

    assert spec["rate_limits"]["documented"] is True
    assert spec["rate_limits"]["excerpts"], "rate-limit doc page should be quoted"
