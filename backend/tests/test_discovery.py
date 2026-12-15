"""Stage 1 discovery, driven by a fake fetcher that mimics real site layouts."""

from __future__ import annotations

import json

import pytest

from app.docs.discovery import DocDiscovery, extract_links, looks_like_spec_link
from app.docs.safe_fetch import FetchError, UnsafeURLError
from tests.fixtures import AUTH_MD, RATE_LIMIT_MD, FakeFetcher, sample_spec, sample_spec_bytes

SITE = "https://developer.example-sched.test"


def _calendly_like_site() -> FakeFetcher:
    """Layout observed on developer.calendly.com (Dec 2026): the pasted URL redirects to a
    prose page; /openapi.json is an HTML index; api-catalog lists YAML specs; llms.txt
    lists docs pages and the index."""
    oauth_spec = {
        "openapi": "3.1.0",
        "info": {"title": "Example OAuth", "version": "1"},
        "servers": [{"url": "https://auth.example-sched.test"}],
        "paths": {"/oauth/token": {"post": {"responses": {"200": {"description": "ok"}}}}},
    }
    catalog = {
        "linkset": [
            {
                "anchor": f"{SITE}/api",
                "service-desc": [
                    {"href": f"{SITE}/openapi/main-api.yaml", "type": "application/yaml"}
                ],
            },
            {
                "anchor": f"{SITE}/oauth",
                "service-desc": [
                    {"href": f"{SITE}/openapi/oauth.yaml", "type": "application/yaml"}
                ],
            },
        ]
    }
    llms = f"""# Example Docs

## Docs
- [Authentication]({SITE}/docs/authentication/overview.md): How to authenticate
- [Webhooks]({SITE}/docs/webhooks/overview.md): Webhook rate limits and retries
- [API Conventions]({SITE}/docs/api-conventions.md): Pagination and errors
- [Rate Limits]({SITE}/docs/rate-limits.md): Limits
- [Calendly MCP]({SITE}/docs/mcp.md): MCP server

## OpenAPI Specification
- [OpenAPI JSON]({SITE}/openapi.json): whole definition
""".encode()
    index_html = b"""<html><body><ul>
<li><a href="openapi/main-api.json">Main API</a></li>
<li><a href="openapi/oauth.json">OAuth</a></li></ul></body></html>"""
    return FakeFetcher(
        routes={
            f"{SITE}/api-docs/introduction": ("text/html", b"<html><title>Intro</title></html>"),
            f"{SITE}/.well-known/api-catalog": (
                "application/linkset+json",
                json.dumps(catalog).encode(),
            ),
            f"{SITE}/llms.txt": ("text/plain", llms),
            f"{SITE}/openapi.json": ("text/html", index_html),
            f"{SITE}/openapi/main-api.json": ("application/json", sample_spec_bytes()),
            f"{SITE}/openapi/main-api.yaml": ("application/yaml", b"openapi: 3.1.0\npaths: {}"),
            f"{SITE}/openapi/oauth.json": ("application/json", json.dumps(oauth_spec).encode()),
            f"{SITE}/openapi/oauth.yaml": ("application/yaml", b"openapi: 3.1.0\npaths: {}"),
            f"{SITE}/docs/authentication/overview.md": ("text/markdown", AUTH_MD),
            f"{SITE}/docs/api-conventions.md": ("text/markdown", b"# Conventions\n\nCursor."),
            f"{SITE}/docs/rate-limits.md": ("text/markdown", RATE_LIMIT_MD),
        },
        redirects={f"{SITE}/api-docs/abc123-old-link": f"{SITE}/api-docs/introduction"},
    )


async def test_calendly_like_layout_finds_both_specs_and_relevant_docs():
    fetcher = _calendly_like_site()
    result = await DocDiscovery(fetcher).discover(f"{SITE}/api-docs/abc123-old-link")

    spec_urls = sorted(d.ref.final_url for d in result.specs)
    assert spec_urls == [f"{SITE}/openapi/main-api.json", f"{SITE}/openapi/oauth.json"]
    # JSON preferred; the YAML twins are never downloaded.
    assert f"{SITE}/openapi/main-api.yaml" not in fetcher.calls
    assert f"{SITE}/openapi/oauth.yaml" not in fetcher.calls
    skipped = [a for a in result.bundle.attempts if a.outcome == "skipped"]
    assert any("another format" in (a.detail or "") for a in skipped)

    supplementary = {d.ref.final_url for d in result.supplementary}
    assert supplementary == {
        f"{SITE}/docs/rate-limits.md",
        f"{SITE}/docs/authentication/overview.md",
        f"{SITE}/docs/api-conventions.md",
    }  # webhooks and MCP pages excluded

    roles = {d.ref.role for d in result.documents}
    assert {"entry", "api_catalog", "llms_index", "openapi", "supplementary"} <= roles
    assert result.bundle.final_entry_url == f"{SITE}/api-docs/introduction"
    assert result.specs[0].ref.title in ("Example Scheduling API", "Example OAuth")


async def test_entry_url_that_is_a_spec():
    url = f"{SITE}/spec.json"
    fetcher = FakeFetcher(routes={url: ("application/json", sample_spec_bytes())})
    result = await DocDiscovery(fetcher).discover(url)
    assert [d.ref.final_url for d in result.specs] == [url]
    assert result.bundle.attempts[0].outcome == "spec"
    # Well-known paths are not probed once a spec is found.
    assert f"{SITE}/swagger.json" not in fetcher.calls


async def test_spec_links_on_entry_page_are_followed():
    page = b'<html><a href="/files/openapi.yaml">Download OpenAPI</a></html>'
    yaml_spec = b"openapi: 3.0.0\ninfo: {title: Y, version: '1'}\npaths:\n  /a:\n    get: {}\n"
    fetcher = FakeFetcher(
        routes={
            f"{SITE}/docs": ("text/html", page),
            f"{SITE}/files/openapi.yaml": ("application/yaml", yaml_spec),
        }
    )
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    assert [d.ref.final_url for d in result.specs] == [f"{SITE}/files/openapi.yaml"]
    assert result.specs[0].spec.format == "yaml"


async def test_cross_site_spec_links_are_not_fetched():
    page = b'<html><a href="https://evil.example.org/openapi.json">spec</a></html>'
    fetcher = FakeFetcher(routes={f"{SITE}/docs": ("text/html", page)})
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    assert "https://evil.example.org/openapi.json" not in fetcher.calls
    assert any(a.detail == "different site" for a in result.bundle.attempts)


async def test_no_spec_anywhere_probes_well_known_paths_and_reports_it():
    fetcher = FakeFetcher(routes={f"{SITE}/docs": ("text/html", b"<html>prose</html>")})
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    assert result.specs == []
    assert f"{SITE}/openapi.json" in fetcher.calls
    probes = [a for a in result.bundle.attempts if a.method == "well_known_path"]
    assert probes and all(a.outcome == "error" for a in probes)  # all 404


async def test_malformed_spec_is_recorded_not_used():
    page = b'<html><a href="/openapi.json">spec</a></html>'
    fetcher = FakeFetcher(
        routes={
            f"{SITE}/docs": ("text/html", page),
            f"{SITE}/openapi.json": ("application/json", b'{"openapi": "3.1.0", "paths": '),
        }
    )
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    assert result.specs == []
    errors = [a for a in result.bundle.attempts if a.url == f"{SITE}/openapi.json"]
    assert errors[0].outcome == "error" and "could not be parsed" in errors[0].detail


async def test_unsafe_candidate_is_recorded_and_skipped():
    page = b'<html><a href="/openapi.json">spec</a></html>'
    fetcher = FakeFetcher(
        routes={f"{SITE}/docs": ("text/html", page)},
        errors={
            f"{SITE}/openapi.json": UnsafeURLError(
                "resolves_to_private_address", "resolves to 10.0.0.1"
            )
        },
    )
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    attempt = next(a for a in result.bundle.attempts if a.url == f"{SITE}/openapi.json")
    assert attempt.outcome == "error"
    assert attempt.detail.startswith("resolves_to_private_address")


async def test_fetch_budget_is_enforced():
    links = "".join(f'<a href="/s{i}/openapi.json">s</a>' for i in range(30))
    routes = {f"{SITE}/docs": ("text/html", f"<html>{links}</html>".encode())}
    fetcher = FakeFetcher(routes=routes)
    result = await DocDiscovery(fetcher, max_fetches=5).discover(f"{SITE}/docs")
    assert len(fetcher.calls) <= 5
    assert any(a.detail == "fetch budget exhausted" for a in result.bundle.attempts)


async def test_duplicate_spec_content_is_loaded_once():
    body = sample_spec_bytes()
    page = b'<html><a href="/a/openapi.json">a</a><a href="/b/swagger-copy.json">b</a></html>'
    fetcher = FakeFetcher(
        routes={
            f"{SITE}/docs": ("text/html", page),
            f"{SITE}/a/openapi.json": ("application/json", body),
            f"{SITE}/b/swagger-copy.json": ("application/json", body),
        }
    )
    result = await DocDiscovery(fetcher).discover(f"{SITE}/docs")
    assert len(result.specs) == 1


async def test_entry_failure_propagates():
    fetcher = FakeFetcher(errors={f"{SITE}/docs": FetchError("timeout", "too slow")})
    with pytest.raises(FetchError):
        await DocDiscovery(fetcher).discover(f"{SITE}/docs")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://x.test/openapi.json", True),
        ("https://x.test/openapi/calendly-api.yaml", True),
        ("https://x.test/v3/api-docs", True),
        ("https://x.test/swagger.json", True),
        ("https://x.test/api-docs/calendly-api/users/get-user", False),
        ("https://x.test/docs/openapi-guide", False),
        ("https://x.test/package.json", False),
    ],
)
def test_looks_like_spec_link(url, expected):
    assert looks_like_spec_link(url) is expected


def test_extract_links_markdown_and_bare_urls():
    md = b"> OpenAPI: https://x.test/openapi/a.yaml\n- [Auth](/docs/auth.md): text\n"
    links = {link.url for link in extract_links(md, "text/markdown", "https://x.test/llms.txt")}
    assert links == {"https://x.test/openapi/a.yaml", "https://x.test/docs/auth.md"}


def test_sample_spec_is_untouched_by_tests():
    assert sample_spec()["info"]["title"] == "Example Scheduling API"
