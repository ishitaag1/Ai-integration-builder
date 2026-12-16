"""Judge sandbox jobs (runs on the host; pure functions, no Docker needed).

Evidence used:
  * the mock server's request log: the trusted record of what the integration did
    (generated code runs in a different container and cannot write to it);
  * the integration's exit code and output, checked against the exact data the mock
    served (so a hard-coded or invented result cannot pass);
  * pytest's exit code and summary for the generated unit tests.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.planning.schemas import CategoryPlan, IntegrationPlan


@dataclass
class Check:
    name: str
    passed: bool
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class JobResult:
    job: str
    kind: str  # unit_tests | connectivity | error_handling
    category: str | None
    scenario: str | None
    checks: list[Check] = field(default_factory=list)
    exit_code: int | None = None
    duration_ms: float = 0.0
    timed_out: bool = False
    logs: str = ""
    requests: int = 0
    details: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def add(self, name: str, passed: bool, message: str) -> None:
        self.checks.append(Check(name, bool(passed), message))

    def summary(self) -> dict:
        return {
            "job": self.job,
            "kind": self.kind,
            "category": self.category,
            "scenario": self.scenario,
            "passed": self.passed,
            "checks": [c.to_dict() for c in self.checks],
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "requests": self.requests,
            "details": self.details,
        }


def get_path(data: Any, dotted: str) -> Any:
    """Same semantics as the generated package's fields.get_path."""
    current = data
    for part in dotted.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


# --------------------------------------------------------------------------- unit tests

_SUMMARY = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")
_FAILED_LINE = re.compile(r"^(FAILED|ERROR) (\S+)", re.MULTILINE)


def parse_pytest(output: str) -> dict:
    counts: dict[str, int] = {}
    lines = [ln for ln in output.splitlines() if ln.strip()]
    summary_line = next(
        (ln for ln in reversed(lines) if re.search(r"\d+ (passed|failed|error)", ln)), ""
    )
    for number, word in _SUMMARY.findall(summary_line):
        key = "errors" if word.startswith("error") else word
        counts[key] = counts.get(key, 0) + int(number)
    return {
        "counts": counts,
        "failed_tests": sorted({m.group(2) for m in _FAILED_LINE.finditer(output)}),
    }


def judge_unit_tests(job: JobResult, output: str) -> None:
    parsed = parse_pytest(output)
    counts = parsed["counts"]
    job.details = parsed
    if job.timed_out:
        job.add("finished", False, "The unit tests did not finish before the time limit.")
        return
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0) + counts.get("errors", 0)
    job.add("tests_ran", passed + failed > 0, f"{passed + failed} tests ran.")
    job.add(
        "all_passed",
        job.exit_code == 0 and failed == 0 and passed > 0,
        f"{passed} passed, {failed} failed (pytest exit code {job.exit_code}).",
    )


# --------------------------------------------------------------------------- mock evidence


def _requests(log: list[dict]) -> list[dict]:
    return [e for e in log if e.get("event") == "request"]


def _output_records(stdout: str) -> tuple[list[dict], str | None]:
    records = []
    for number, line in enumerate(stdout.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            return records, f"output line {number} is not JSON"
        if not isinstance(value, dict):
            return records, f"output line {number} is not a JSON object"
        records.append(value)
    return records, None


def _available_records(fixtures: dict, endpoint_id: str) -> list[Any]:
    """Every record the API holds for one call: all pages, not just those fetched."""
    ep = fixtures["endpoints"][endpoint_id]
    if "pages" in ep:
        items_field = ep["pagination"]["items_field"]
        return [item for page in ep["pages"] for item in (get_path(page, items_field) or [])]
    body = ep["body"]
    return list(body) if isinstance(body, list) else [body]


def _expected_values(step_id: str, category: CategoryPlan, fixtures: dict, log: list[dict]):
    """What a correct integration must return for the calls it made to ``step_id``.

    Each successful first-page (or unpaginated) request starts one call, and a correct
    integration collects every record of that call across all pages. Comparing against
    this, not against what was fetched, catches integrations that stop after page one.
    """
    step = next(s for s in category.steps if s.step_id == step_id)
    out = []
    for entry in log:
        if (
            entry.get("endpoint_id") == step.endpoint_id
            and entry.get("status") == 200
            and entry.get("page") in (None, 1)
        ):
            out.extend(_available_records(fixtures, step.endpoint_id))
    return out


def _secrets_absent(job: JobResult, fixtures: dict, *texts: str) -> None:
    secret_values = [v for v in fixtures["auth"]["values"] if v]
    leaked = any(v in t for v in secret_values for t in texts)
    job.add(
        "no_secret_in_output",
        not leaked,
        "The credential never appears in the integration's output or logs."
        if not leaked
        else "The credential appeared in the integration's output or logs.",
    )


def judge_connectivity(
    job: JobResult,
    *,
    category: CategoryPlan,
    plan: IntegrationPlan,
    fixtures: dict,
    log: list[dict],
    stdout: str,
    stderr: str,
) -> None:
    """Normal scenario: correct calls, auth, parameters, pagination, data and output."""
    reqs = _requests(log)
    job.requests = len(reqs)
    if job.timed_out:
        job.add("finished", False, "The integration did not finish before the time limit.")
        return
    job.add("exit_code", job.exit_code == 0, f"The integration exited with code {job.exit_code}.")

    planned = [s.endpoint_id for s in category.steps]
    called = {e.get("endpoint_id") for e in reqs}
    missing = [eid for eid in planned if eid not in called]
    job.add(
        "planned_endpoints_called",
        not missing,
        "Every planned endpoint was called."
        if not missing
        else f"Planned endpoints never called: {', '.join(missing)}.",
    )
    unknown = sorted({e["path"] for e in reqs if e.get("endpoint_id") is None})
    job.add(
        "only_planned_endpoints",
        not unknown,
        "No request went to an endpoint outside the plan."
        if not unknown
        else f"Requests to unplanned paths: {', '.join(unknown)}.",
    )
    non_get = sorted({e["method"] for e in reqs if e.get("method") != "GET"})
    job.add(
        "read_only",
        not non_get,
        "Only GET requests were made."
        if not non_get
        else f"Non-read requests were made: {', '.join(non_get)}.",
    )
    bad_auth = sum(1 for e in reqs if not e.get("auth_ok"))
    job.add(
        "authentication",
        bool(reqs) and bad_auth == 0,
        f"All {len(reqs)} requests carried the configured credential correctly."
        if reqs and not bad_auth
        else f"{bad_auth} of {len(reqs)} requests had missing or wrong credentials.",
    )
    undocumented = sorted({p for e in reqs for p in e.get("unknown_params", [])})
    job.add(
        "documented_parameters_only",
        not undocumented,
        "Only documented query parameters were sent."
        if not undocumented
        else f"Undocumented parameters sent: {', '.join(undocumented)}.",
    )
    missing_required = sorted({p for e in reqs for p in e.get("missing_required", [])})
    job.add(
        "required_parameters",
        not missing_required,
        "All required parameters were sent."
        if not missing_required
        else f"Required parameters missing: {', '.join(missing_required)}.",
    )

    _check_bindings(job, category, plan, fixtures, reqs)
    _check_pagination(job, category, fixtures, reqs)
    _check_output(job, category, fixtures, reqs, stdout)
    _secrets_absent(job, fixtures, stdout, stderr)


def _check_bindings(job, category, plan, fixtures, reqs) -> None:
    """Parameters bound from config / constants / earlier steps carried the right values."""
    config_values = fixtures["config_values"]
    problems = []
    checked = 0
    for step in category.steps:
        step_reqs = [e for e in reqs if e.get("endpoint_id") == step.endpoint_id]
        for binding in step.params:
            if binding.source == "config":
                allowed = {config_values.get(binding.config_key)}
            elif binding.source == "constant":
                allowed = {binding.value}
            else:
                earlier = _expected_values(binding.from_step, category, fixtures, reqs)
                allowed = {get_path(r, binding.from_field) for r in earlier}
                if not earlier:
                    continue
            for entry in step_reqs:
                values = (entry.get("query") or {}).get(binding.name)
                if values is None:
                    continue  # path parameters are matched by the route itself
                checked += 1
                if values[0] not in {str(a) for a in allowed if a is not None}:
                    problems.append(f"{step.step_id}.{binding.name}")
    job.add(
        "data_flow",
        not problems,
        f"{checked} bound parameter value(s) matched the plan."
        if not problems
        else "Parameters with values that do not match the plan: "
        + ", ".join(sorted(set(problems)))
        + ".",
    )


def _check_pagination(job, category, fixtures, reqs) -> None:
    for step in category.steps:
        pg = fixtures["endpoints"][step.endpoint_id].get("pagination")
        if not pg or "pages" not in fixtures["endpoints"][step.endpoint_id]:
            continue
        step_reqs = [
            e for e in reqs if e.get("endpoint_id") == step.endpoint_id and e.get("status") == 200
        ]
        second = [e for e in step_reqs if e.get("page") == 2]
        job.add(
            f"pagination:{step.step_id}",
            bool(second),
            f"{step.step_id}: the second page was requested ({pg['style']} pagination)."
            if second
            else f"{step.step_id}: only the first page was fetched; records would be missed.",
        )
        size_param, size_max = pg.get("size_param"), pg.get("size_max")
        if size_param and size_max:
            sizes = {(e.get("query") or {}).get(size_param, [None])[0] for e in step_reqs}
            ok = sizes == {str(size_max)}
            job.add(
                f"page_size:{step.step_id}",
                ok,
                f"{step.step_id}: requested the documented maximum page size ({size_max})."
                if ok
                else f"{step.step_id}: page sizes sent were {sorted(map(str, sizes))},"
                f" expected {size_max}.",
            )


def _check_output(job, category, fixtures, reqs, stdout) -> None:
    records, error = _output_records(stdout)
    if error:
        job.add("output_format", False, f"Output is not JSON lines: {error}.")
        return
    names = [f.name for f in category.output_fields]
    wrong_shape = [i for i, r in enumerate(records) if list(r) != names]
    job.add(
        "output_fields",
        not wrong_shape,
        f"Every record has exactly the planned fields ({', '.join(names)})."
        if not wrong_shape
        else f"{len(wrong_shape)} record(s) do not have exactly the planned fields.",
    )
    final = category.steps[-1]
    expected = _expected_values(final.step_id, category, fixtures, reqs)
    job.add(
        "record_count",
        len(records) == len(expected) and len(expected) > 0,
        f"{len(records)} record(s) output; the API holds {len(expected)} for the calls made.",
    )
    if len(records) != len(expected):
        return
    mismatched = set()
    for field_plan in category.output_fields:
        if field_plan.from_step != final.step_id:
            continue
        for record, served in zip(records, expected, strict=True):
            if record.get(field_plan.name) != get_path(served, field_plan.source_field):
                mismatched.add(field_plan.name)
    job.add(
        "output_values",
        not mismatched,
        "Output values match the data the mock API served."
        if not mismatched
        else f"Fields with values that differ from the API data: {', '.join(sorted(mismatched))}.",
    )


def judge_error_scenario(
    job: JobResult,
    *,
    scenario: str,
    fixtures: dict,
    log: list[dict],
    stdout: str,
    stderr: str,
    max_retries: int,
    normal_record_count: int | None,
) -> None:
    reqs = _requests(log)
    job.requests = len(reqs)
    if job.timed_out:
        job.add("finished", False, "The integration did not finish before the time limit.")
        return
    traceback = "Traceback (most recent call last)" in stderr
    if scenario == "rate_limit":
        limited = {e["endpoint_id"] for e in reqs if e.get("status") == 429}
        retried = {e["endpoint_id"] for e in reqs if e.get("status") == 200} >= limited
        job.add(
            "recovers_from_429",
            job.exit_code == 0 and bool(limited) and retried,
            "After HTTP 429 with Retry-After, requests were retried and succeeded."
            if job.exit_code == 0 and limited and retried
            else f"The integration did not recover from rate limiting (exit {job.exit_code}).",
        )
        if normal_record_count is not None:
            records, _ = _output_records(stdout)
            job.add(
                "same_result_after_retry",
                len(records) == normal_record_count,
                f"{len(records)} record(s), same as without rate limiting ({normal_record_count})."
                if len(records) == normal_record_count
                else f"{len(records)} record(s) instead of {normal_record_count}.",
            )
    elif scenario == "unauthorized":
        job.add(
            "fails_cleanly",
            job.exit_code not in (0, None) and not traceback,
            f"HTTP 401 ended the run with exit code {job.exit_code} and no crash."
            if job.exit_code not in (0, None) and not traceback
            else "HTTP 401 was not reported as a clean failure.",
        )
        job.add(
            "reports_authentication_error",
            "AuthenticationError" in stderr,
            "The error names the authentication problem."
            if "AuthenticationError" in stderr
            else "The error output does not mention AuthenticationError.",
        )
        retried = len(reqs) > 1
        job.add(
            "no_retry_on_401",
            not retried,
            "A 401 was not retried."
            if not retried
            else f"A 401 was retried ({len(reqs)} requests).",
        )
    elif scenario == "server_error":
        first = reqs[0]["endpoint_id"] if reqs else None
        attempts = sum(1 for e in reqs if e.get("endpoint_id") == first)
        job.add(
            "retries_then_fails",
            attempts == max_retries + 1 and job.exit_code not in (0, None) and not traceback,
            f"HTTP 500 was retried {attempts - 1} time(s), then reported (exit {job.exit_code})."
            if attempts == max_retries + 1 and not traceback
            else f"Expected {max_retries + 1} attempts and a clean failure; got {attempts} "
            f"attempt(s), exit {job.exit_code}.",
        )
        job.add(
            "reports_server_error",
            "ServerError" in stderr,
            "The error names the server problem."
            if "ServerError" in stderr
            else "The error output does not mention ServerError.",
        )
    _secrets_absent(job, fixtures, stdout, stderr)
