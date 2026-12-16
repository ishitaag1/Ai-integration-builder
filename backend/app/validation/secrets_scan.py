"""Hardcoded-secret scan over every generated file (code, docs and .env.example).

Findings never contain the matched value, only a short masked prefix.
  SEC001  known credential format (private key, cloud/vendor token, JWT, bearer token)
  SEC002  secret-looking value assigned to a secret-looking name
  SEC003  .env.example gives a value to a secret setting
In tests, values that are obviously fake ("test", "fake", "example", ...) are allowed.
"""

from __future__ import annotations

import re

from app.validation.findings import CheckResult, Finding, SourceFile

KNOWN_FORMATS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("API key (sk-...)", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{24,}")),
]
ASSIGNMENT = re.compile(
    r"""(?ix)
    \b([a-z0-9_]*(?:token|secret|password|passwd|api_?key|access_?key|client_?secret|credential)
       [a-z0-9_]*)
    \s*[:=]\s*
    ["']([^"'\s]{12,})["']
    """
)
FAKE_MARKERS = ("test", "fake", "dummy", "example", "placeholder", "redacted", "xxxx", "changeme")


def _mask(value: str) -> str:
    return value[:4] + "…" if len(value) > 4 else "…"


def _looks_fake(value: str) -> bool:
    lower = value.lower()
    return any(m in lower for m in FAKE_MARKERS)


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def scan_secrets(files: list[SourceFile], secret_keys: set[str]) -> CheckResult:
    result = CheckResult(
        "secrets",
        "No hardcoded credentials in code, docs or .env.example.",
    )
    for f in files:
        is_test = f.path.startswith("tests/")
        for label, pattern in KNOWN_FORMATS:
            for m in pattern.finditer(f.content):
                if is_test and _looks_fake(m.group(0)):
                    continue
                result.findings.append(
                    Finding(
                        "SEC001",
                        "error",
                        f"looks like a hardcoded {label} ({_mask(m.group(0))})",
                        f.path,
                        _line_of(f.content, m.start()),
                    )
                )
        for m in ASSIGNMENT.finditer(f.content):
            name, value = m.group(1), m.group(2)
            if _looks_fake(value) or value.isupper():  # UPPER_SNAKE: a setting name, not a value
                continue
            result.findings.append(
                Finding(
                    "SEC002",
                    "error",
                    f"'{name}' is assigned a literal value ({_mask(value)}); load secrets from "
                    "the environment",
                    f.path,
                    _line_of(f.content, m.start()),
                )
            )
        if f.path.endswith(".env.example"):
            for number, line in enumerate(f.content.splitlines(), 1):
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, _, value = stripped.partition("=")
                if key.strip() in secret_keys and value.strip():
                    result.findings.append(
                        Finding(
                            "SEC003",
                            "error",
                            f"{key.strip()} must be empty in .env.example",
                            f.path,
                            number,
                        )
                    )
    result.details = {"files_scanned": len(files)}
    return result
