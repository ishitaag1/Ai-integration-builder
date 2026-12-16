"""Stage 5: run every static check over one generated package. Nothing here executes it."""

from __future__ import annotations

from dataclasses import dataclass

from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan
from app.validation.findings import CheckResult, SourceFile
from app.validation.integrity import check_integrity
from app.validation.policy import check_policy
from app.validation.ruff_runner import ruff_version, run_format_check, run_lint
from app.validation.secrets_scan import scan_secrets
from app.validation.workspace import UnsafePath, check_relative_path, materialize


@dataclass
class ValidationReport:
    checks: list[CheckResult]
    ruff_version: str

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def summary(self) -> dict:
        return {
            "passed": self.passed,
            "errors": sum(c.errors for c in self.checks),
            "warnings": sum(c.warnings for c in self.checks),
            "checks": [c.summary() for c in self.checks],
            "ruff_version": self.ruff_version,
        }


def validate_package(
    files: list[SourceFile],
    *,
    package: str,
    app_name: str,
    index: SpecIndex,
    plan: IntegrationPlan,
    plan_version: int,
    accepted: list[str],
) -> ValidationReport:
    for f in files:
        try:
            check_relative_path(f.path)
        except UnsafePath as exc:  # should be impossible: paths come from our generator
            bad = CheckResult("integrity", "File paths are safe.")
            bad.error = str(exc)
            return ValidationReport([bad], ruff_version())

    syntax, policy = check_policy(files, package)
    secret_keys = {k.name for k in plan.config_keys if k.secret}
    checks = [
        syntax,
        policy,
        scan_secrets(files, secret_keys),
        check_integrity(
            files,
            package=package,
            app_name=app_name,
            index=index,
            plan=plan,
            plan_version=plan_version,
            accepted=accepted,
        ),
    ]
    with materialize(files) as root:
        checks.append(run_lint(root))
        checks.append(run_format_check(root))
    return ValidationReport(checks, ruff_version())
