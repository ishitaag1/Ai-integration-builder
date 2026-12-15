"""Tests for the SSRF-safe fetcher.

The local-server tests use a real HTTP server bound to 127.0.0.1. That address must always
be refused by the production resolver; tests that need to *reach* it substitute a resolver
that pretends a fake public hostname maps there, which lets us exercise redirects, size
limits and content-type checks end to end through the real guarded transport.
"""

from __future__ import annotations

import http.server
import json
import threading

import httpcore
import pytest

from app.docs.safe_fetch import (
    FetchError,
    GuardedNetworkBackend,
    SafeFetcher,
    UnsafeURLError,
    is_public_ip,
    resolve_public_addresses,
    validate_url,
)

# ------------------------------------------------------------------ is_public_ip


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:169.254.169.254",
        "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
        "2002:7f00:1::",  # 6to4 of 127.0.0.1
        "not-an-ip",
    ],
)
def test_non_public_ips_rejected(ip):
    assert is_public_ip(ip) is False


@pytest.mark.parametrize("ip", ["8.8.8.8", "104.18.20.1", "2606:4700::6810:1"])
def test_public_ips_accepted(ip):
    assert is_public_ip(ip) is True


# ------------------------------------------------------------------ validate_url


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("", "empty_url"),
        ("http://developer.calendly.com/", "scheme_not_allowed"),
        ("ftp://example.com/spec", "scheme_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("gopher://example.com/", "scheme_not_allowed"),
        ("https://user:pass@example.com/", "credentials_in_url"),
        ("https://localhost/", "internal_hostname"),
        ("https://api.localhost/", "internal_hostname"),
        ("https://metadata.google.internal/", "internal_hostname"),
        ("https://printer.local/", "internal_hostname"),
        ("https://host.docker.internal/", "internal_hostname"),
        ("https://intranet/", "unqualified_hostname"),
        ("https://127.0.0.1/", "private_address"),
        ("https://10.1.2.3/", "private_address"),
        ("https://169.254.169.254/latest/meta-data/", "private_address"),
        ("https://[::1]/", "private_address"),
        ("https://[::ffff:127.0.0.1]/", "private_address"),
        ("https://2130706433/", "ambiguous_host"),  # decimal 127.0.0.1
        ("https://0x7f.1/", "ambiguous_host"),
        ("https://127.1/", "ambiguous_host"),
        ("https://example.com:8443/", "port_not_allowed"),
        ("https://example.com:22/", "port_not_allowed"),
        ("https://exa mple.com/\n", "invalid_characters"),
        ("https://" + "a" * 2100 + ".com/", "url_too_long"),
    ],
)
def test_validate_url_rejects(url, code):
    with pytest.raises(UnsafeURLError) as exc_info:
        validate_url(url)
    assert exc_info.value.code == code


def test_validate_url_accepts_public_https():
    result = validate_url(
        "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer"
    )
    assert result.host == "developer.calendly.com"
    assert result.port == 443
    assert result.scheme == "https"


def test_validate_url_allows_http_only_when_enabled():
    assert validate_url("http://example.com/", allow_http=True).port == 80


# --------------------------------------------------------- connection-time guard


class _RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.calls.append((host, port))
        return object()  # never used further in these tests

    async def sleep(self, seconds):  # pragma: no cover
        return None


def _resolver_returning(*ips):
    """Resolver that returns fixed IPs but still applies the production public-IP check."""

    async def _resolve(host, port):
        blocked = [ip for ip in ips if not is_public_ip(ip)]
        if blocked:
            raise UnsafeURLError("resolves_to_private_address", f"{host} -> {blocked}")
        return list(ips)

    return _resolve


async def test_guard_blocks_hostname_resolving_to_private_ip():
    inner = _RecordingBackend()
    backend = GuardedNetworkBackend(inner=inner, resolver=_resolver_returning("10.0.0.7"))
    with pytest.raises(UnsafeURLError) as exc_info:
        await backend.connect_tcp("evil.example.com", 443)
    assert exc_info.value.code == "resolves_to_private_address"
    assert inner.calls == []  # never connected


async def test_guard_blocks_if_any_resolved_address_is_private():
    """A name returning one public and one private record (a rebinding trick) is refused."""
    inner = _RecordingBackend()
    backend = GuardedNetworkBackend(
        inner=inner, resolver=_resolver_returning("93.184.216.34", "127.0.0.1")
    )
    with pytest.raises(UnsafeURLError):
        await backend.connect_tcp("rebind.example.com", 443)
    assert inner.calls == []


async def test_guard_connects_to_the_vetted_ip_not_the_hostname():
    inner = _RecordingBackend()
    backend = GuardedNetworkBackend(inner=inner, resolver=_resolver_returning("93.184.216.34"))
    await backend.connect_tcp("docs.example.com", 443)
    assert inner.calls == [("93.184.216.34", 443)]
    assert backend.connected_addresses == [("docs.example.com", "93.184.216.34", 443)]


async def test_production_resolver_refuses_localhost_name():
    with pytest.raises(UnsafeURLError):
        await resolve_public_addresses("localhost", 443)


# ---------------------------------------------------------- end-to-end, local server

SPEC = {"openapi": "3.1.0", "info": {"title": "Test", "version": "1"}, "paths": {}}


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status, body=b"", headers=None):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        port = self.server.server_address[1]
        routes = {
            "/spec.json": lambda: self._send(
                200, json.dumps(SPEC).encode(), {"Content-Type": "application/json"}
            ),
            "/redirect-ok": lambda: self._send(302, headers={"Location": "/spec.json"}),
            "/redirect-loopback": lambda: self._send(
                302, headers={"Location": f"http://127.0.0.1:{port}/spec.json"}
            ),
            "/redirect-metadata": lambda: self._send(
                302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
            ),
            "/redirect-file": lambda: self._send(302, headers={"Location": "file:///etc/passwd"}),
            "/loop": lambda: self._send(302, headers={"Location": "/loop"}),
            "/big": lambda: self._send(200, b"x" * 50_000, {"Content-Type": "text/plain"}),
            "/binary": lambda: self._send(
                200, b"\x00\x01", {"Content-Type": "application/octet-stream"}
            ),
            "/missing": lambda: self._send(404, b"nope", {"Content-Type": "text/plain"}),
        }
        routes.get(self.path, lambda: self._send(404))()


@pytest.fixture(scope="module")
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


FAKE_PUBLIC_HOST = "docs.example-public.test"


def _test_resolver():
    """Map one fake public hostname to the local test server; everything else goes through
    the production resolver (which refuses 127.0.0.1)."""

    async def _resolve(host, port):
        if host == FAKE_PUBLIC_HOST:
            return ["127.0.0.1"]
        return await resolve_public_addresses(host, port)

    return _resolve


def _fetcher(**kw):
    defaults = dict(allow_http=True, allowed_ports=None, resolver=_test_resolver())
    defaults.update(kw)
    return SafeFetcher(**defaults)


async def test_guard_is_used_by_real_requests(local_server):
    """The server is genuinely reachable, yet the production resolver refuses it. If this
    ever passes the request through, the httpcore backend swap has stopped working."""
    fetcher = SafeFetcher(allow_http=True, allowed_ports=None)
    with pytest.raises(UnsafeURLError) as exc_info:
        await fetcher.fetch(f"http://127.0.0.1:{local_server}/spec.json")
    assert exc_info.value.code == "private_address"  # rejected statically

    # Bypass static checks to prove the connection-time guard also stops it.
    with pytest.raises(UnsafeURLError) as exc_info:
        async with fetcher._build_client()[0] as client:
            await client.get(f"http://127.0.0.1:{local_server}/spec.json")
    assert exc_info.value.code == "resolves_to_private_address"


async def test_fetch_success(local_server):
    result = await _fetcher().fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/spec.json")
    assert result.status_code == 200
    assert result.content_type == "application/json"
    assert json.loads(result.content) == SPEC
    assert len(result.sha256) == 64
    assert result.redirects == []


async def test_same_host_redirect_is_followed(local_server):
    result = await _fetcher().fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/redirect-ok")
    assert json.loads(result.content) == SPEC
    assert len(result.redirects) == 1


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/redirect-loopback", "private_address"),
        ("/redirect-metadata", "private_address"),
        ("/redirect-file", "scheme_not_allowed"),
    ],
)
async def test_redirect_to_unsafe_target_is_blocked(local_server, path, code):
    with pytest.raises(UnsafeURLError) as exc_info:
        await _fetcher().fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}{path}")
    assert exc_info.value.code == code


async def test_redirect_loop_is_bounded(local_server):
    with pytest.raises(FetchError) as exc_info:
        await _fetcher(max_redirects=3).fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/loop")
    assert exc_info.value.code == "too_many_redirects"


async def test_size_limit_enforced(local_server):
    with pytest.raises(FetchError) as exc_info:
        await _fetcher(max_bytes=10_000).fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/big")
    assert exc_info.value.code == "too_large"


async def test_disallowed_content_type(local_server):
    with pytest.raises(FetchError) as exc_info:
        await _fetcher().fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/binary")
    assert exc_info.value.code == "content_type_not_allowed"


async def test_http_error_status(local_server):
    with pytest.raises(FetchError) as exc_info:
        await _fetcher().fetch(f"http://{FAKE_PUBLIC_HOST}:{local_server}/missing")
    assert exc_info.value.code == "http_error"
    assert exc_info.value.status_code == 404


# ------------------------------------------------------------------- live network


@pytest.mark.network
async def test_live_calendly_doc_url_redirect_and_openapi():
    """Real request: the brief's Calendly URL redirects within developer.calendly.com,
    and the OpenAPI document is fetchable within the size cap."""
    fetcher = SafeFetcher()
    page = await fetcher.fetch(
        "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer"
    )
    assert page.status_code == 200
    assert page.final_url.startswith("https://developer.calendly.com/")

    # /openapi.json is an HTML index (observed Dec 2026) linking to per-API specs;
    # Stage 1 discovery must follow it. The main spec itself:
    index = await fetcher.fetch("https://developer.calendly.com/openapi.json")
    assert "openapi/calendly-api.json" in index.text

    spec = await fetcher.fetch("https://developer.calendly.com/openapi/calendly-api.json")
    data = json.loads(spec.content)
    assert data["openapi"].startswith("3.")
    assert len(data["paths"]) > 10
