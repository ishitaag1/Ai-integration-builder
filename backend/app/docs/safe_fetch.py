"""SSRF-safe HTTP fetching for user-supplied documentation URLs.

Threat model: a user submits a "documentation URL" that actually points at something inside
our network (cloud metadata service, internal admin panel, database, localhost), either
directly, through a redirect, or through DNS that resolves to a private address (including
DNS rebinding, where the name resolves to a public IP when checked and a private one when
connected).

Defences, in order:

1. ``validate_url``: syntactic checks before any network activity. https only (http only
   when explicitly allowed), no embedded credentials, standard ports only, no IP literals
   in private ranges, no internal-looking hostnames, no ambiguous numeric hosts.
2. ``GuardedNetworkBackend``: plugged into httpcore *below* httpx. Every TCP connection,
   including those made after redirects, resolves the hostname itself, rejects the
   connection if **any** resolved address is non-public, and then connects to the vetted
   IP address. TLS still verifies the certificate against the original hostname (httpcore
   passes ``server_hostname`` separately), so pinning the IP does not weaken TLS. Because
   the address we check is the address we connect to, DNS rebinding cannot slip through.
3. ``SafeFetcher``: follows redirects manually (re-validating each hop), ignores proxy
   environment variables, enforces a content-type allow-list, a decoded-size cap (so a
   gzip bomb cannot exhaust memory) and an overall deadline (so a slow server cannot
   hold a worker indefinitely).
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field

import certifi
import httpcore
import httpx

USER_AGENT = "AIIntegrationStudio-DocFetcher/0.1 (+documentation analysis)"

DEFAULT_ALLOWED_CONTENT_TYPES = frozenset(
    {
        "application/json",
        "application/vnd.oai.openapi",
        "application/vnd.oai.openapi+json",
        "application/openapi+json",
        "application/openapi+yaml",
        "application/linkset+json",  # RFC 9727 /.well-known/api-catalog
        "application/yaml",
        "application/x-yaml",
        "text/yaml",
        "text/x-yaml",
        "text/plain",
        "text/markdown",
        "text/x-markdown",
        "text/html",
        "application/xhtml+xml",
    }
)

BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "kubernetes.default",
        "host.docker.internal",
        "gateway.docker.internal",
    }
)
BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".intranet",
    ".corp",
    ".lan",
    ".home",
    ".home.arpa",
    ".svc",
    ".cluster.local",
)

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
# Hosts such as "0x7f.1", "017700000001" or "127.1" that some resolvers treat as IPv4.
_NUMERIC_HOST_RE = re.compile(r"^(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+))*$", re.IGNORECASE)


class UnsafeURLError(ValueError):
    """The URL (or an address it resolves/redirects to) is not allowed."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class FetchError(RuntimeError):
    """The URL was allowed but could not be fetched successfully."""

    def __init__(self, code: str, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# --------------------------------------------------------------------------- IP checks


def is_public_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        # Addresses that embed an IPv4 address are judged by the embedded address.
        if ip.ipv4_mapped is not None:
            return is_public_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return is_public_ip(ip.sixtofour)
        if ip.teredo is not None:
            return is_public_ip(ip.teredo[1])
        if ip in _NAT64:
            return is_public_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))

    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


# ------------------------------------------------------------------------ URL checks


@dataclass(frozen=True)
class ValidatedURL:
    url: str
    scheme: str
    host: str
    port: int


def validate_url(
    url: str,
    *,
    allow_http: bool = False,
    allowed_ports: frozenset[int] | None = frozenset({80, 443}),
) -> ValidatedURL:
    """Static validation of a URL. Does not touch the network."""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("empty_url", "URL is empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url) or "\\" in url:
        raise UnsafeURLError("invalid_characters", "URL contains control characters or '\\'")
    url = url.strip()
    if len(url) > 2048:
        raise UnsafeURLError("url_too_long", "URL is longer than 2048 characters")
    if any(ch.isspace() for ch in url):
        raise UnsafeURLError("invalid_characters", "URL contains whitespace")

    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError) as exc:
        raise UnsafeURLError("invalid_url", f"URL could not be parsed: {exc}") from exc

    scheme = parsed.scheme.lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        raise UnsafeURLError(
            "scheme_not_allowed",
            f"Scheme '{scheme or '(none)'}' is not allowed; use "
            + " or ".join(sorted(allowed_schemes)),
        )

    if parsed.userinfo:
        raise UnsafeURLError("credentials_in_url", "URLs with embedded credentials are not allowed")

    host = (parsed.host or "").lower().rstrip(".")
    if not host:
        raise UnsafeURLError("missing_host", "URL has no host")

    port = parsed.port or (443 if scheme == "https" else 80)
    if allowed_ports is not None and port not in allowed_ports:
        raise UnsafeURLError("port_not_allowed", f"Port {port} is not allowed")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if not is_public_ip(ip):
            raise UnsafeURLError("private_address", f"Address {host} is not publicly routable")
    else:
        if _NUMERIC_HOST_RE.match(host):
            raise UnsafeURLError("ambiguous_host", f"Numeric host '{host}' is not allowed")
        if host in BLOCKED_HOSTNAMES or host.endswith(BLOCKED_SUFFIXES):
            raise UnsafeURLError("internal_hostname", f"Host '{host}' refers to an internal name")
        if "." not in host:
            raise UnsafeURLError("unqualified_hostname", f"Host '{host}' is not fully qualified")

    return ValidatedURL(url=str(parsed), scheme=scheme, host=host, port=port)


# ------------------------------------------------------------- connection-time guard

Resolver = Callable[[str, int], Awaitable[list[str]]]


async def resolve_public_addresses(host: str, port: int) -> list[str]:
    """Resolve ``host`` and return its addresses, refusing if any is non-public."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("dns_failure", f"Could not resolve host '{host}'") from exc

    addresses: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0]).split("%", 1)[0]  # drop IPv6 zone id
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise FetchError("dns_failure", f"Host '{host}' has no addresses")

    blocked = [a for a in addresses if not is_public_ip(a)]
    if blocked:
        raise UnsafeURLError(
            "resolves_to_private_address",
            f"Host '{host}' resolves to a non-public address ({', '.join(blocked)})",
        )
    return addresses


class GuardedNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore network backend that only ever opens sockets to vetted public addresses."""

    def __init__(
        self,
        inner: httpcore.AsyncNetworkBackend | None = None,
        resolver: Resolver = resolve_public_addresses,
    ):
        self._inner = inner or httpcore.AnyIOBackend()
        self._resolver = resolver
        self.connected_addresses: list[tuple[str, str, int]] = []  # (host, ip, port) for audit

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = await self._resolver(host, port)
        last_exc: Exception | None = None
        for ip in addresses:
            try:
                stream = await self._inner.connect_tcp(
                    ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last_exc = exc
                continue
            self.connected_addresses.append((host, ip, port))
            return stream
        raise httpcore.ConnectError(f"Could not connect to {host}:{port}") from last_exc

    async def connect_unix_socket(self, *args, **kwargs):  # pragma: no cover - defensive
        raise UnsafeURLError("unix_socket", "Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


# --------------------------------------------------------------------------- fetcher


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    content: bytes
    sha256: str
    redirects: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


def _media_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


class SafeFetcher:
    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        max_bytes: int = 15 * 1024 * 1024,
        max_redirects: int = 5,
        allow_http: bool = False,
        allowed_ports: frozenset[int] | None = frozenset({80, 443}),
        allowed_content_types: frozenset[str] = DEFAULT_ALLOWED_CONTENT_TYPES,
        resolver: Resolver = resolve_public_addresses,
    ):
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.allow_http = allow_http
        self.allowed_ports = allowed_ports
        self.allowed_content_types = allowed_content_types
        self._resolver = resolver

    @classmethod
    def from_settings(cls) -> SafeFetcher:
        from app.config import get_settings

        s = get_settings()
        return cls(
            timeout_seconds=s.fetch_timeout_seconds,
            max_bytes=s.fetch_max_bytes,
            max_redirects=s.fetch_max_redirects,
        )

    def _validate(self, url: str) -> ValidatedURL:
        return validate_url(url, allow_http=self.allow_http, allowed_ports=self.allowed_ports)

    def _build_client(self) -> tuple[httpx.AsyncClient, GuardedNetworkBackend]:
        backend = GuardedNetworkBackend(resolver=self._resolver)
        transport = httpx.AsyncHTTPTransport(retries=0)
        # httpx does not expose network_backend, so swap in an equivalent pool that uses ours.
        # tests/test_safe_fetch.py::test_guard_is_used_by_real_requests fails if this stops
        # taking effect after an httpx/httpcore upgrade.
        transport._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(cafile=certifi.where()),
            max_connections=4,
            http1=True,
            http2=False,
            network_backend=backend,
        )
        client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,  # never route through env-configured proxies
            timeout=httpx.Timeout(self.timeout_seconds, connect=10.0),
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, application/yaml, text/markdown, text/plain, "
                "text/html;q=0.9, */*;q=0.1",
            },
        )
        return client, backend

    async def fetch(self, url: str) -> FetchResult:
        try:
            return await asyncio.wait_for(self._fetch(url), timeout=self.timeout_seconds)
        except TimeoutError as exc:
            raise FetchError(
                "timeout", f"Fetching took longer than {self.timeout_seconds:.0f}s"
            ) from exc

    async def _fetch(self, url: str) -> FetchResult:
        started = time.perf_counter()
        current = self._validate(url).url
        redirects: list[str] = []
        client, _backend = self._build_client()

        async with client:
            for _hop in range(self.max_redirects + 1):
                try:
                    async with client.stream("GET", current) as response:
                        if response.is_redirect:
                            location = response.headers.get("location")
                            if not location:
                                raise FetchError("bad_redirect", "Redirect without Location")
                            next_url = str(response.url.join(location))
                            current = self._validate(next_url).url
                            redirects.append(current)
                            continue

                        if response.status_code >= 400:
                            raise FetchError(
                                "http_error",
                                f"Server responded with HTTP {response.status_code}",
                                status_code=response.status_code,
                            )

                        media_type = _media_type(response.headers.get("content-type"))
                        if media_type not in self.allowed_content_types:
                            raise FetchError(
                                "content_type_not_allowed",
                                f"Content type '{media_type or '(none)'}' is not accepted",
                            )

                        declared = response.headers.get("content-length")
                        if declared and declared.isdigit() and int(declared) > self.max_bytes:
                            raise FetchError(
                                "too_large", f"Response is larger than {self.max_bytes} bytes"
                            )

                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.aiter_bytes():  # decoded bytes
                            total += len(chunk)
                            if total > self.max_bytes:
                                raise FetchError(
                                    "too_large", f"Response is larger than {self.max_bytes} bytes"
                                )
                            chunks.append(chunk)
                        content = b"".join(chunks)

                        return FetchResult(
                            requested_url=url,
                            final_url=str(response.url),
                            status_code=response.status_code,
                            content_type=media_type,
                            content=content,
                            sha256=hashlib.sha256(content).hexdigest(),
                            redirects=redirects,
                            elapsed_ms=(time.perf_counter() - started) * 1000,
                        )
                except httpx.ConnectError as exc:
                    # Our guard raises UnsafeURLError inside httpcore; surface it unchanged.
                    cause = exc.__cause__ or exc.__context__
                    while cause is not None:
                        if isinstance(cause, UnsafeURLError | FetchError):
                            raise cause from None
                        cause = cause.__cause__ or cause.__context__
                    raise FetchError("connect_failed", f"Could not connect: {exc}") from exc
                except httpx.TimeoutException as exc:
                    raise FetchError("timeout", f"Request timed out: {exc}") from exc
                except httpx.HTTPError as exc:
                    raise FetchError("http_failure", f"HTTP request failed: {exc}") from exc

        raise FetchError("too_many_redirects", f"More than {self.max_redirects} redirects")
