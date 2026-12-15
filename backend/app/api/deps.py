"""Shared request dependencies."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from app.docs.safe_fetch import SafeFetcher


def get_fetcher() -> SafeFetcher:
    """The SSRF-safe fetcher used for documentation. Overridden in tests."""
    return SafeFetcher.from_settings()


@dataclass(frozen=True)
class Actor:
    name: str
    ip: str | None


def get_actor(request: Request) -> Actor:
    """Identify who is acting.

    Authentication is out of scope for the prototype, so the actor comes from the
    ``X-Actor`` header (set by the frontend) and defaults to ``demo-user``. Every audit
    entry records it, so plugging in real auth later only changes this function.
    """
    raw = request.headers.get("x-actor", "demo-user").strip()[:200] or "demo-user"
    ip = request.client.host if request.client else None
    return Actor(name=raw, ip=ip)
