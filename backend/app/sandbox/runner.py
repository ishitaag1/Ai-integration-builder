"""Stage 6: run a generated package in the Docker sandbox against the mock API.

Jobs (each in fresh containers, removed afterwards):
  unit_tests              generated pytest suite, no network at all
  connectivity:<category> the integration's CLI against the mock API (normal scenario)
  errors:rate_limit       429 + Retry-After on the first call to each endpoint
  errors:unauthorized     401 on every call
  errors:server_error     500 on every call
Only fake credentials are used; nothing can reach the internet.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.codegen.render import auth_info
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan
from app.sandbox import verify
from app.sandbox.docker_runner import Sandbox, check_docker, ensure_image
from app.sandbox.mockdata import build_fixtures
from app.security.redaction import redact_text
from app.validation.findings import SourceFile
from app.validation.workspace import materialize

UNIT_TEST_TIMEOUT = 180
CLI_TIMEOUT = 90
MAX_RETRIES_IN_SANDBOX = 2
MOCK_BASE_URL = "http://mock:8080"
LOG_LIMIT = 20_000


@dataclass
class SandboxReport:
    jobs: list[verify.JobResult]
    docker_version: str
    image: str

    @property
    def passed(self) -> bool:
        return bool(self.jobs) and all(j.passed for j in self.jobs)

    def summary(self) -> dict:
        return {
            "passed": self.passed,
            "jobs": [
                {
                    "job": j.job,
                    "kind": j.kind,
                    "passed": j.passed,
                    "failed_checks": [c.name for c in j.checks if not c.passed],
                }
                for j in self.jobs
            ],
            "docker_version": self.docker_version,
            "image": self.image,
            "mode": "mock",
        }


def _logs(*parts: str, secrets: list[str]) -> str:
    text = "\n".join(p for p in parts if p)
    for value in secrets:
        if value:
            text = text.replace(value, "[REDACTED]")
    text = redact_text(text)
    if len(text) > LOG_LIMIT:
        text = text[: LOG_LIMIT // 2] + "\n…[truncated]…\n" + text[-LOG_LIMIT // 2 :]
    return text


def run_sandbox(
    files: list[SourceFile],
    *,
    package: str,
    index: SpecIndex,
    plan: IntegrationPlan,
    progress: Callable[[str], None] | None = None,
    sandbox_factory: Callable[[], Any] | None = None,
) -> SandboxReport:
    """``sandbox_factory`` is for tests only; by default every job runs in Docker."""
    progress = progress or (lambda _msg: None)
    if sandbox_factory is None:
        docker_version = check_docker()
        progress("Preparing the sandbox image")
        image = ensure_image()

        def sandbox_factory():
            return Sandbox(image)
    else:
        docker_version, image = "not used (test sandbox)", "none"
    fixtures = build_fixtures(index, plan, auth_info(index, plan))
    secrets = list(fixtures["auth"]["values"])
    code_env = {
        **fixtures["config_values"],
        "INTEGRATION_BASE_URL": MOCK_BASE_URL,
        "INTEGRATION_MAX_RETRIES": str(MAX_RETRIES_IN_SANDBOX),
        "INTEGRATION_TIMEOUT_SECONDS": "10",
    }
    supported = [c for c in plan.categories if c.supported and c.steps]
    jobs: list[verify.JobResult] = []

    with (
        materialize(files) as code_dir,
        tempfile.TemporaryDirectory(prefix="studio-fixtures-") as fx_dir,
        sandbox_factory() as sandbox,
    ):
        (Path(fx_dir) / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")

        # 1. Generated unit tests: no network at all.
        progress("Running the generated unit tests")
        job = verify.JobResult("unit_tests", "unit_tests", None, None)
        result = sandbox.run_code(
            code_dir,
            [
                "python",
                "-m",
                "pytest",
                "-q",
                "-rfE",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                "--color=no",
            ],
            env={},
            with_mock=False,
            timeout=UNIT_TEST_TIMEOUT,
        )
        job.exit_code, job.duration_ms, job.timed_out = (
            result.exit_code,
            result.duration_ms,
            result.timed_out,
        )
        job.logs = _logs(result.stdout, result.stderr, secrets=secrets)
        verify.judge_unit_tests(job, result.stdout + "\n" + result.stderr)
        jobs.append(job)

        # 2. Each category against the mock API.
        counts: dict[str, int] = {}
        for cat in supported:
            progress(f"Calling the mock API for '{cat.category}'")
            job, stdout = _cli_job(
                sandbox, Path(fx_dir), code_dir, package, cat.category, "normal", code_env, secrets
            )
            log = job.details.pop("_log")
            verify.judge_connectivity(
                job,
                category=cat,
                plan=plan,
                fixtures=fixtures,
                log=log,
                stdout=stdout,
                stderr=job.details.pop("_stderr"),
            )
            counts[cat.category] = sum(1 for ln in stdout.splitlines() if ln.strip())
            jobs.append(job)

        # 3. Error handling, using the first supported category.
        if supported:
            cat = supported[0]
            for scenario in ("rate_limit", "unauthorized", "server_error"):
                progress(f"Checking error handling: {scenario.replace('_', ' ')}")
                job, stdout = _cli_job(
                    sandbox,
                    Path(fx_dir),
                    code_dir,
                    package,
                    cat.category,
                    scenario,
                    code_env,
                    secrets,
                )
                verify.judge_error_scenario(
                    job,
                    scenario=scenario,
                    fixtures=fixtures,
                    log=job.details.pop("_log"),
                    stdout=stdout,
                    stderr=job.details.pop("_stderr"),
                    max_retries=MAX_RETRIES_IN_SANDBOX,
                    normal_record_count=counts.get(cat.category),
                )
                jobs.append(job)

    return SandboxReport(jobs, docker_version, image)


def _cli_job(sandbox, fx_dir, code_dir, package, category, scenario, env, secrets):
    kind = "connectivity" if scenario == "normal" else "error_handling"
    name = f"connectivity:{category}" if scenario == "normal" else f"errors:{scenario}"
    job = verify.JobResult(name, kind, category, scenario)
    mock = sandbox.start_mock(fx_dir, scenario)
    try:
        result = sandbox.run_code(
            code_dir,
            ["python", "-m", package, category],
            env=env,
            with_mock=True,
            timeout=CLI_TIMEOUT,
        )
        log = sandbox.mock_log(mock)
    finally:
        sandbox.stop(mock)
    job.exit_code, job.duration_ms, job.timed_out = (
        result.exit_code,
        result.duration_ms,
        result.timed_out,
    )
    job.logs = _logs(
        f"$ python -m {package} {category}   (mock scenario: {scenario})",
        "--- stderr ---",
        result.stderr,
        "--- stdout (first 40 lines) ---",
        "\n".join(result.stdout.splitlines()[:40]),
        "--- mock API requests ---",
        "\n".join(json.dumps(e, sort_keys=True) for e in log if e.get("event") == "request"),
        secrets=secrets,
    )
    job.details = {"_log": log, "_stderr": result.stderr}
    return job, result.stdout
