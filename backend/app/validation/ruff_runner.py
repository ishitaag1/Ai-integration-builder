"""Lint and format checks with ruff, using the server's rules, never the package's own config.

Ruff parses source files; it does not import or execute them. It still runs as a separate
process with a minimal environment and a timeout.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from app.validation.findings import CheckResult, Finding

SELECT = "E,F,W,I,B,UP,S,BLE,N"
TEST_IGNORES = 'lint.per-file-ignores = {"tests/**" = ["S101", "S105", "S106"]}'
COMMON = ["--isolated", "--no-cache", "--line-length", "100", "--target-version", "py311"]
# Rule prefixes that block (correctness and security); the rest are style warnings.
ERROR_PREFIXES = ("F", "E9", "S", "BLE", "B")
TIMEOUT_SECONDS = 60


class RuffUnavailable(RuntimeError):
    pass


def ruff_executable() -> str:
    exe = "ruff.exe" if os.name == "nt" else "ruff"
    beside = Path(sys.executable).with_name(exe)
    if beside.exists():
        return str(beside)
    found = shutil.which("ruff")
    if found:
        return found
    raise RuffUnavailable("ruff is not installed on the server; static lint cannot run")


def _env() -> dict[str, str]:
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA")
    return {k: v for k, v in os.environ.items() if k in keep}


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed executable and arguments, no shell
        args,
        cwd=cwd,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )


def ruff_version() -> str:
    try:
        out = _run([ruff_executable(), "--version"], Path.cwd())
    except (RuffUnavailable, OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return out.stdout.strip()


def _relative(root: Path, filename: str) -> str:
    try:
        return Path(filename).resolve().relative_to(root).as_posix()
    except ValueError:
        return filename


def run_lint(root: Path) -> CheckResult:
    result = CheckResult(
        "ruff_lint",
        f"Ruff lint ({SELECT}); correctness and security rules block, style rules warn.",
    )
    try:
        proc = _run(
            [
                ruff_executable(),
                "check",
                *COMMON,
                "--select",
                SELECT,
                "--config",
                TEST_IGNORES,
                "--output-format",
                "json",
                ".",
            ],
            root,
        )
    except (RuffUnavailable, OSError, subprocess.TimeoutExpired) as exc:
        result.error = f"ruff could not run: {exc}"
        return result
    if proc.returncode not in (0, 1):
        result.error = f"ruff failed (exit {proc.returncode}): {proc.stderr.strip()[:500]}"
        return result
    try:
        items = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        result.error = "ruff output could not be read"
        return result
    for item in items:
        code = item.get("code")  # None for syntax errors, which always block
        blocking = code is None or code.startswith(ERROR_PREFIXES)
        result.findings.append(
            Finding(
                code or "syntax-error",
                "error" if blocking else "warning",
                item.get("message", ""),
                _relative(root, item.get("filename", "")),
                (item.get("location") or {}).get("row"),
            )
        )
    result.details = {"rules": SELECT}
    return result


def run_format_check(root: Path) -> CheckResult:
    result = CheckResult("ruff_format", "Code follows the standard ruff format (warnings only).")
    try:
        proc = _run(
            [ruff_executable(), "format", "--check", *COMMON, "--output-format", "json", "."],
            root,
        )
    except (RuffUnavailable, OSError, subprocess.TimeoutExpired) as exc:
        result.error = f"ruff could not run: {exc}"
        return result
    if proc.returncode not in (0, 1):
        result.error = f"ruff format failed (exit {proc.returncode}): {proc.stderr.strip()[:500]}"
        return result
    try:
        items = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        result.error = "ruff format output could not be read"
        return result
    seen: set[str] = set()
    for item in items:
        path = _relative(root, item.get("filename", ""))
        if path in seen:
            continue
        seen.add(path)
        result.findings.append(
            Finding(
                "FMT001",
                "warning",
                "file is not formatted (run `ruff format`)",
                path,
                (item.get("location") or {}).get("row"),
            )
        )
    if proc.returncode == 1 and not result.findings:
        # ruff says something is unformatted but we could not read what: never pass silently.
        result.error = "ruff reported unformatted files, but its output could not be read"
    return result
