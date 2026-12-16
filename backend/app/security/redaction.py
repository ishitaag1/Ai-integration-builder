"""Secret redaction for logs, audit metadata and sandbox output.

Two complementary mechanisms:

1. **Pattern rules** catch common secret shapes (bearer tokens, provider API keys, JWTs,
   ``password=...`` style pairs) even if we never saw the value before.
2. **Known-value registry**: when a credential is decrypted (e.g. to inject into the sandbox)
   its exact value is registered, so it is scrubbed from any later output verbatim.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

# Keys whose values are always secret, wherever they appear in structured data.
# Matched on whole words of the key ("api_key", "x-api-key", "accessToken"), so that
# harmless keys such as "passed", "author" or "input_tokens" keep their values.
SENSITIVE_KEY_WORDS = {
    "password",
    "passwd",
    "pass",
    "pwd",
    "passphrase",
    "secret",
    "secrets",
    "token",
    "auth",
    "authorization",
    "credential",
    "credentials",
    "cookie",
    "cookies",
    "session",
    "apikey",
    "bearer",
    "signature",
    "privatekey",
}
# Matched anywhere in the key with separators removed ("clientsecret", "sessionid").
SENSITIVE_KEY_FRAGMENTS = (
    "apikey",
    "privatekey",
    "clientsecret",
    "accesskey",
    "secretkey",
    "password",
    "passwd",
    "accesstoken",
    "refreshtoken",
    "authtoken",
    "idtoken",
    "session",
    "cookie",
    "credential",
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_SEPARATORS = re.compile(r"[^a-z0-9]+")


def is_sensitive_key(key: str) -> bool:
    words = [w for w in _SEPARATORS.split(_CAMEL.sub(r"\1_\2", key).lower()) if w]
    joined = "".join(words)
    return any(w in SENSITIVE_KEY_WORDS for w in words) or any(
        f in joined for f in SENSITIVE_KEY_FRAGMENTS
    )


_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization: Bearer xxx / Basic xxx
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]{8,}=*"), r"\1 " + REDACTED),
    # Anthropic / OpenAI style keys
    (re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{10,}"), REDACTED),
    (re.compile(r"\bsk-(proj-)?[A-Za-z0-9\-_]{20,}"), REDACTED),
    # JWTs (Calendly personal access tokens are JWTs)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
    # key=value / "key": "value" pairs with sensitive key names
    (
        re.compile(
            r"""(?ix)
            (["']?\b[\w-]*(?:password|passwd|secret|token|api[_-]?key|client[_-]?secret)[\w-]*["']?
            \s*[:=]\s*)
            (["']?)([^\s"',;&}]{3,})(["']?)
            """
        ),
        r"\1\2" + REDACTED + r"\4",
    ),
]

_known_secrets: set[str] = set()
_known_lock = threading.Lock()


def register_secret(value: str | None) -> None:
    """Remember a concrete secret value so it is scrubbed verbatim from future output."""
    if value and len(value) >= 6:
        with _known_lock:
            _known_secrets.add(value)


def forget_secret(value: str | None) -> None:
    if value:
        with _known_lock:
            _known_secrets.discard(value)


def redact_text(text: str) -> str:
    if not text:
        return text
    with _known_lock:
        known = sorted(_known_secrets, key=len, reverse=True)
    for secret in known:
        text = text.replace(secret, REDACTED)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def redact_data(value: Any, _depth: int = 0) -> Any:
    """Recursively redact a JSON-like structure (dict/list/str)."""
    if _depth > 20:
        return REDACTED
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if is_sensitive_key(key) and v not in (None, "", [], {}):
                out[key] = REDACTED
            else:
                out[key] = redact_data(v, _depth + 1)
        return out
    if isinstance(value, list | tuple):
        return [redact_data(v, _depth + 1) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class RedactingFilter(logging.Filter):
    """Logging filter that renders the message, redacts it, and freezes the result."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - malformed log args must not crash logging
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = None
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


def install_log_redaction() -> None:
    """Attach the redacting filter to every handler on the root logger."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO)
    for handler in root.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
