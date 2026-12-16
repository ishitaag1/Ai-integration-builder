"""Result types shared by every Stage 5 check."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Severity = Literal["error", "warning"]

MAX_FINDINGS_STORED = 200


@dataclass(frozen=True)
class SourceFile:
    path: str
    content: str
    generated_by: str  # "template" | "ai"


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    message: str
    file: str | None = None
    line: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CheckResult:
    tool: str
    description: str
    findings: list[Finding] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    # A check that could not run (e.g. ruff missing) is a failure, never a silent pass.
    error: str | None = None

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warnings(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def passed(self) -> bool:
        return self.error is None and self.errors == 0

    def stored_findings(self) -> list[dict]:
        ordered = sorted(
            self.findings,
            key=lambda f: (f.severity != "error", f.file or "", f.line or 0, f.rule),
        )
        return [f.to_dict() for f in ordered[:MAX_FINDINGS_STORED]]

    def summary(self) -> dict:
        return {
            "tool": self.tool,
            "description": self.description,
            "passed": self.passed,
            "errors": self.errors,
            "warnings": self.warnings,
            "findings_total": len(self.findings),
            "error": self.error,
            "details": self.details,
        }
