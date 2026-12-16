"""Integrity: the package is exactly what the approved plan should produce.

INT001  a template file differs from what the approved plan renders
INT002  an expected file is missing
INT003  an unexpected file is present
INT004  a supported category has no AI-written module or tests
"""

from __future__ import annotations

from app.codegen.render import render_static_files
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan
from app.validation.findings import CheckResult, Finding, SourceFile


def check_integrity(
    files: list[SourceFile],
    *,
    package: str,
    app_name: str,
    index: SpecIndex,
    plan: IntegrationPlan,
    plan_version: int,
    accepted: list[str],
) -> CheckResult:
    result = CheckResult(
        "integrity",
        "Template files match the approved plan exactly; each planned category has its "
        "AI-written module and tests; nothing else is present.",
    )
    expected = {
        f.path: f.content
        for f in render_static_files(
            package=package,
            app_name=app_name,
            index=index,
            plan=plan,
            plan_version=plan_version,
            accepted=accepted,
        )
    }
    ai_expected = set()
    for cat in plan.categories:
        if cat.supported:
            ai_expected |= {f"{package}/{cat.category}.py", f"tests/test_{cat.category}.py"}

    by_path = {f.path: f for f in files}
    for path, content in expected.items():
        actual = by_path.get(path)
        if actual is None:
            result.findings.append(Finding("INT002", "error", "expected file is missing", path))
        elif actual.content != content:
            result.findings.append(
                Finding(
                    "INT001",
                    "error",
                    "template file differs from what the approved plan produces",
                    path,
                )
            )
    for path in sorted(ai_expected - set(by_path)):
        result.findings.append(
            Finding("INT004", "error", "planned category has no generated file", path)
        )
    for path in sorted(set(by_path) - set(expected) - ai_expected):
        result.findings.append(Finding("INT003", "error", "unexpected file", path))
    result.details = {
        "template_files": len(expected),
        "ai_files": sorted(ai_expected),
    }
    return result
