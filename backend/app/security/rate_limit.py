"""In-process sliding-window rate limiter for expensive endpoints.

Single-process only (fine for the prototype). A multi-instance deployment would back
this with Redis; the dependency interface stays the same.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, status

from app.api.deps import Actor, get_actor


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until a slot frees up."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return self.window - (now - hits[0])
            hits.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def rate_limited(limiter: SlidingWindowLimiter, scope: str):
    """FastAPI dependency factory: limit per actor and client IP."""

    def _dependency(actor: Actor = Depends(get_actor)) -> None:
        retry_after = limiter.check(f"{scope}:{actor.name}:{actor.ip}")
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {scope}; retry later.",
                headers={"Retry-After": str(max(1, int(retry_after) + 1))},
            )

    return _dependency


analysis_limiter = SlidingWindowLimiter(limit=10, window_seconds=60)
