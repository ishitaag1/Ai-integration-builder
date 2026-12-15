"""Stage 1: documentation discovery and extraction.

Given the URL a user pasted (often a human-facing docs page, not a spec), find the
machine-readable OpenAPI description(s) and the few prose pages that matter for building
an integration (authentication, rate limits, pagination conventions, errors).

Discovery sources, in order (all restricted to the same site as the entry page):

1. The entry URL itself (it may already be a spec).
2. ``/.well-known/api-catalog`` (RFC 9727 linkset) -> ``service-desc`` links.
3. ``/llms.txt`` -> spec links and relevant documentation pages.
4. Links on the entry page that look like spec files.
5. Conventional spec paths (only if nothing was found above).

Index pages (e.g. an HTML page listing several specs) are followed one level deep.
No AI is used in this stage; every decision is recorded in ``DocBundle.attempts``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from app.docs.safe_fetch import FetchError, FetchResult, UnsafeURLError
from app.docs.spec_loader import LoadedSpec, SpecParseError, load_openapi
from app.schemas.docs import DiscoveryAttempt, DocBundle, DocSourceRef

WELL_KNOWN_SPEC_PATHS = (
    "/openapi.json",
    "/openapi.yaml",
    "/swagger.json",
    "/v3/api-docs",
    "/api-docs.json",
    "/docs/openapi.json",
)

# Supplementary pages worth reading, in priority order.
SUPPLEMENTARY_TOPICS: list[tuple[str, re.Pattern[str]]] = [
    ("rate_limits", re.compile(r"rate[\s_-]?limit", re.I)),
    ("authentication", re.compile(r"\bauthenticat|personal access token|api key", re.I)),
    ("conventions", re.compile(r"convention|pagination|paginat", re.I)),
    ("scopes", re.compile(r"\bscopes?\b", re.I)),
    ("errors", re.compile(r"\berrors?\b|error handling|status codes", re.I)),
]
SUPPLEMENTARY_EXCLUDE = re.compile(r"webhook|\bmcp\b|embed|changelog|release", re.I)

_MD_LINK_RE = re.compile(r"\[([^\]]{1,200})\]\((https?://[^\s)]+|/[^\s)]*|[^\s):]+)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s)\]>\"']+")


class Fetcher(Protocol):
    async def fetch(self, url: str) -> FetchResult: ...


@dataclass
class FetchedDocument:
    ref: DocSourceRef
    content: bytes
    spec: LoadedSpec | None = None


@dataclass
class DiscoveryResult:
    bundle: DocBundle
    documents: list[FetchedDocument] = field(default_factory=list)

    @property
    def specs(self) -> list[FetchedDocument]:
        return [d for d in self.documents if d.spec is not None]

    @property
    def supplementary(self) -> list[FetchedDocument]:
        return [d for d in self.documents if d.ref.role == "supplementary"]


@dataclass
class _Link:
    url: str
    text: str = ""


# ----------------------------------------------------------------------- helpers


def _site_key(host: str) -> str:
    """Naive registrable domain: last two labels (good enough for same-site checks here)."""
    labels = host.lower().rstrip(".").split(".")
    return ".".join(labels[-2:])


def _same_site(url: str, host: str) -> bool:
    try:
        other = urlsplit(url).hostname or ""
    except ValueError:
        return False
    return _site_key(other) == _site_key(host)


def _normalize(url: str) -> str:
    return url.split("#", 1)[0]


def _stem(url: str) -> str:
    path = urlsplit(url).path.lower()
    return re.sub(r"\.(json|ya?ml)$", "", path)


def looks_like_spec_link(url: str) -> bool:
    path = urlsplit(url).path.lower()
    if path.endswith("/v3/api-docs") or path.endswith("/swagger.json"):
        return True
    has_ext = path.endswith((".json", ".yaml", ".yml"))
    return has_ext and any(k in path for k in ("openapi", "swagger", "api-docs", "spec"))


def extract_links(content: bytes, content_type: str, base_url: str) -> list[_Link]:
    text = content.decode("utf-8", errors="replace")
    links: list[_Link] = []
    if "html" in content_type:
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup.find_all(["a", "link"], href=True):
            links.append(_Link(urljoin(base_url, tag["href"]), tag.get_text(" ", strip=True)))
    else:
        for title, href in _MD_LINK_RE.findall(text):
            links.append(_Link(urljoin(base_url, href), title))
        for bare in _BARE_URL_RE.findall(text):
            links.append(_Link(bare.rstrip(".,;"), ""))
    seen: set[str] = set()
    out = []
    for link in links:
        u = _normalize(link.url)
        if urlsplit(u).scheme in ("http", "https") and u not in seen:
            seen.add(u)
            out.append(_Link(u, link.text))
    return out


def parse_api_catalog(content: bytes) -> list[str]:
    """RFC 9727 linkset -> service-desc hrefs."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, RecursionError):
        return []
    hrefs: list[str] = []
    for entry in data.get("linkset", []) if isinstance(data, dict) else []:
        if not isinstance(entry, dict):
            continue
        for desc in entry.get("service-desc", []) or []:
            if isinstance(desc, dict) and isinstance(desc.get("href"), str):
                hrefs.append(desc["href"])
    return hrefs


def _kind_for(content_type: str) -> str:
    return "html" if "html" in content_type else "markdown"


def _title_of(content: bytes, content_type: str) -> str | None:
    text = content[:20000].decode("utf-8", errors="replace")
    if "html" in content_type:
        soup = BeautifulSoup(text, "html.parser")
        if soup.title and soup.title.string:
            return soup.title.string.strip()[:200]
        return None
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return m.group(1).strip()[:200] if m else None


# --------------------------------------------------------------------- discovery


class DocDiscovery:
    def __init__(
        self,
        fetcher: Fetcher,
        *,
        max_fetches: int = 20,
        max_specs: int = 5,
        max_supplementary: int = 6,
    ):
        self.fetcher = fetcher
        self.max_fetches = max_fetches
        self.max_specs = max_specs
        self.max_supplementary = max_supplementary

    async def discover(self, url: str) -> DiscoveryResult:
        self._fetches = 0
        self._attempts: list[DiscoveryAttempt] = []
        self._documents: list[FetchedDocument] = []
        self._seen: set[str] = set()
        self._spec_keys: set[tuple] = set()
        self._spec_stems: set[str] = set()

        # 1. Entry page. Failure here fails the stage (raised to the caller).
        entry = await self._fetch_raw(url)
        self._seen.add(_normalize(url))
        self._seen.add(_normalize(entry.final_url))
        host = urlsplit(entry.final_url).hostname or ""
        origin = f"{urlsplit(entry.final_url).scheme}://{urlsplit(entry.final_url).netloc}"

        entry_spec, entry_error = self._try_load_spec(entry)
        entry_doc = FetchedDocument(
            ref=self._ref(entry, "openapi" if entry_spec else "entry", entry_spec),
            content=entry.content,
            spec=entry_spec,
        )
        self._documents.append(entry_doc)
        if entry_spec:
            self._register_spec(entry.final_url, entry_spec)
            self._attempts.append(DiscoveryAttempt(url=url, method="entry", outcome="spec"))
        else:
            detail = entry.content_type
            if entry.redirects:
                detail += f"; redirected to {entry.final_url}"
            if entry_error:
                detail += f"; {entry_error}"
            self._attempts.append(
                DiscoveryAttempt(url=url, method="entry", outcome="document", detail=detail)
            )

        spec_candidates: list[tuple[str, str]] = []  # (url, method)
        llms_links: list[_Link] = []

        # 2. RFC 9727 API catalog.
        catalog = await self._fetch_optional(origin + "/.well-known/api-catalog", "api_catalog")
        if catalog is not None:
            hrefs = parse_api_catalog(catalog.content)
            if hrefs:
                self._store(catalog, "api_catalog", "api_catalog")
                spec_candidates += [(urljoin(catalog.final_url, h), "api_catalog") for h in hrefs]
            self._mark_last("index" if hrefs else "not_spec", f"{len(hrefs)} service-desc link(s)")

        # 3. llms.txt index.
        llms = await self._fetch_optional(origin + "/llms.txt", "llms_txt")
        if llms is not None and "html" not in llms.content_type:
            llms_links = extract_links(llms.content, llms.content_type, llms.final_url)
            self._store(llms, "llms_index", "llms_index")
            found = [link.url for link in llms_links if looks_like_spec_link(link.url)]
            spec_candidates += [(u, "llms_txt") for u in found]
            self._mark_last("index", f"{len(llms_links)} links, {len(found)} spec link(s)")
        elif llms is not None:
            self._mark_last("not_spec", "served HTML, not an llms.txt index")

        # 4. Links on the entry page.
        if not entry_spec:
            page_links = extract_links(entry.content, entry.content_type, entry.final_url)
            spec_candidates += [
                (link.url, "page_link") for link in page_links if looks_like_spec_link(link.url)
            ]

        await self._try_spec_candidates(spec_candidates, host, follow_index=True)

        # 5. Conventional locations, only if nothing found yet.
        if not self._spec_keys:
            await self._try_spec_candidates(
                [(origin + p, "well_known_path") for p in WELL_KNOWN_SPEC_PATHS],
                host,
                follow_index=True,
            )

        # Supplementary prose pages (auth, rate limits, pagination, errors).
        source_links = llms_links or extract_links(
            entry.content, entry.content_type, entry.final_url
        )
        await self._fetch_supplementary(
            source_links, host, "llms_txt" if llms_links else "page_link"
        )

        bundle = DocBundle(
            entry_url=url,
            final_entry_url=entry.final_url,
            sources=[d.ref for d in self._documents],
            attempts=self._attempts,
        )
        return DiscoveryResult(bundle=bundle, documents=self._documents)

    # ------------------------------------------------------------------ internals

    async def _fetch_raw(self, url: str) -> FetchResult:
        self._fetches += 1
        return await self.fetcher.fetch(url)

    async def _fetch_optional(self, url: str, method: str) -> FetchResult | None:
        """Fetch a URL whose absence is normal. Records the attempt either way."""
        norm = _normalize(url)
        if norm in self._seen:
            return None
        self._seen.add(norm)
        if self._fetches >= self.max_fetches:
            self._attempts.append(
                DiscoveryAttempt(
                    url=url, method=method, outcome="skipped", detail="fetch budget exhausted"
                )
            )
            return None
        try:
            result = await self._fetch_raw(url)
        except (FetchError, UnsafeURLError) as exc:
            self._attempts.append(
                DiscoveryAttempt(
                    url=url, method=method, outcome="error", detail=f"{exc.code}: {exc.message}"
                )
            )
            return None
        self._attempts.append(DiscoveryAttempt(url=url, method=method, outcome="document"))
        return result

    def _mark_last(self, outcome: str, detail: str | None = None) -> None:
        last = self._attempts[-1]
        self._attempts[-1] = last.model_copy(update={"outcome": outcome, "detail": detail})

    @staticmethod
    def _try_load_spec(result: FetchResult) -> tuple[LoadedSpec | None, str | None]:
        """Returns (spec, error). error is set when a JSON/YAML document failed to parse."""
        try:
            return load_openapi(result.content, result.content_type, result.final_url), None
        except SpecParseError as exc:
            return None, f"looked like a spec but could not be parsed: {exc}"

    def _spec_key(self, spec: LoadedSpec) -> tuple:
        info = spec.data.get("info") or {}
        return (info.get("title"), info.get("version"), tuple(sorted(spec.data["paths"])))

    def _register_spec(self, url: str, spec: LoadedSpec) -> None:
        self._spec_keys.add(self._spec_key(spec))
        self._spec_stems.add(_stem(url))

    async def _try_spec_candidates(
        self, candidates: list[tuple[str, str]], host: str, *, follow_index: bool
    ) -> None:
        # Prefer JSON over YAML when both formats of the same document are offered.
        ordered = sorted(
            dict.fromkeys(candidates), key=lambda c: 0 if c[0].endswith(".json") else 1
        )
        for url, method in ordered:
            if len(self._spec_keys) >= self.max_specs:
                break
            if not _same_site(url, host):
                self._attempts.append(
                    DiscoveryAttempt(
                        url=url, method=method, outcome="skipped", detail="different site"
                    )
                )
                continue
            if _stem(url) in self._spec_stems:
                if _normalize(url) not in self._seen:
                    self._seen.add(_normalize(url))
                    self._attempts.append(
                        DiscoveryAttempt(
                            url=url,
                            method=method,
                            outcome="skipped",
                            detail="same document already loaded in another format",
                        )
                    )
                continue
            result = await self._fetch_optional(url, method)
            if result is None:
                continue
            spec, parse_error = self._try_load_spec(result)
            if parse_error:
                self._mark_last("error", parse_error)
                continue
            if spec is not None:
                key = self._spec_key(spec)
                if key in self._spec_keys:
                    self._mark_last("skipped", "duplicate of an already loaded spec")
                    continue
                self._register_spec(result.final_url, spec)
                self._register_spec(url, spec)
                self._documents.append(
                    FetchedDocument(self._ref(result, "openapi", spec), result.content, spec)
                )
                self._mark_last("spec", f"{spec.format}, version {spec.spec_version}")
                continue
            # Not a spec. If it is an index page listing specs, follow one level.
            inner = [
                link.url
                for link in extract_links(result.content, result.content_type, result.final_url)
                if looks_like_spec_link(link.url)
            ]
            if inner and follow_index:
                self._store(result, "index_page", _kind_for(result.content_type))
                self._mark_last("index", f"lists {len(inner)} spec link(s)")
                await self._try_spec_candidates(
                    [(u, "index_page") for u in inner], host, follow_index=False
                )
            else:
                self._mark_last("not_spec", result.content_type)

    async def _fetch_supplementary(self, links: list[_Link], host: str, method: str) -> None:
        picked: list[_Link] = []
        for _topic, pattern in SUPPLEMENTARY_TOPICS:
            for link in links:
                label = f"{link.text} {urlsplit(link.url).path}"
                if (
                    pattern.search(label)
                    and not SUPPLEMENTARY_EXCLUDE.search(label)
                    and not looks_like_spec_link(link.url)
                    and _same_site(link.url, host)
                    and link not in picked
                ):
                    picked.append(link)
                    break  # one page per topic, highest-listed first
        for link in picked[: self.max_supplementary]:
            result = await self._fetch_optional(link.url, method)
            if result is None:
                continue
            self._store(result, "supplementary", _kind_for(result.content_type), title=link.text)
            self._mark_last("document", "supplementary documentation")

    def _ref(
        self,
        result: FetchResult,
        role: str,
        spec: LoadedSpec | None = None,
        kind: str | None = None,
        title: str | None = None,
    ) -> DocSourceRef:
        if spec is not None:
            kind = "openapi"
            title = (spec.data.get("info") or {}).get("title")
        return DocSourceRef(
            url=result.requested_url,
            final_url=result.final_url,
            role=role,  # type: ignore[arg-type]
            kind=kind or _kind_for(result.content_type),  # type: ignore[arg-type]
            content_type=result.content_type,
            sha256=result.sha256,
            size_bytes=len(result.content),
            title=title or _title_of(result.content, result.content_type),
        )

    def _store(self, result: FetchResult, role: str, kind: str, title: str | None = None) -> None:
        self._documents.append(
            FetchedDocument(self._ref(result, role, kind=kind, title=title), result.content)
        )
