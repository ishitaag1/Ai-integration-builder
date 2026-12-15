"""Safe parsing of fetched documents into OpenAPI dictionaries.

YAML is loaded with a SafeLoader that additionally refuses aliases, which blocks
"billion laughs" style expansion bombs. JSON nesting depth is bounded by Python's
recursion limit; a RecursionError is reported as a parse failure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

import yaml


class SpecParseError(ValueError):
    pass


class NotStructuredDocument(SpecParseError):
    """The document is not JSON/YAML at all (e.g. markdown or prose)."""


class _NoAliasSafeLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):  # type: ignore[override]
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise SpecParseError(f"YAML aliases are not allowed (line {event.start_mark.line + 1})")
        return super().compose_node(parent, index)


@dataclass
class LoadedSpec:
    data: dict[str, Any]
    format: Literal["json", "yaml"]
    spec_version: str


def _looks_like_yaml(content_type: str, url: str) -> bool:
    return "yaml" in content_type or url.lower().split("?")[0].endswith((".yaml", ".yml"))


def parse_document(content: bytes, content_type: str, url: str) -> tuple[Any, str]:
    """Parse JSON or YAML. Returns (data, format)."""
    text = content.decode("utf-8-sig", errors="strict") if content else ""
    stripped = text.lstrip()
    try:
        if stripped.startswith(("{", "[")):
            return json.loads(text), "json"
        if _looks_like_yaml(content_type, url) or stripped.startswith(("openapi:", "swagger:")):
            return yaml.load(text, Loader=_NoAliasSafeLoader), "yaml"  # noqa: S506 - safe loader
    except SpecParseError:
        raise
    except (json.JSONDecodeError, yaml.YAMLError, RecursionError, UnicodeDecodeError) as exc:
        raise SpecParseError(f"Document could not be parsed: {exc.__class__.__name__}") from exc
    raise NotStructuredDocument("Document is neither JSON nor YAML")


def spec_version_of(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("openapi"), str) and data["openapi"].startswith("3."):
        return data["openapi"]
    if str(data.get("swagger")) == "2.0":
        return "2.0"
    return None


def load_openapi(content: bytes, content_type: str, url: str) -> LoadedSpec | None:
    """Return the parsed spec if the document is OpenAPI 3.x / Swagger 2.0.

    Returns None for documents that are not specs (HTML, prose, other JSON). Raises
    SpecParseError when a JSON/YAML document is malformed or uses blocked YAML features,
    so the caller can report *why* a likely spec was rejected.
    """
    media = content_type.lower()
    if "html" in media:
        return None
    try:
        data, fmt = parse_document(content, media, url)
    except NotStructuredDocument:
        return None
    except UnicodeDecodeError as exc:
        raise SpecParseError("Document is not valid UTF-8") from exc
    version = spec_version_of(data)
    if version is None or not isinstance(data.get("paths"), dict):
        return None
    return LoadedSpec(data=data, format=fmt, spec_version=version)  # type: ignore[arg-type]
