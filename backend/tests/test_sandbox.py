"""Stage 6 without Docker: mock data, mock server rules, and the verifier's judgements.

Runs use tests/local_sandbox.py (local processes) with the hand-written reference modules
and deliberately broken variants of them - never AI output. Docker isolation itself is
tested in tests/test_sandbox_docker.py (marked ``docker``).
"""

from __future__ import annotations

from functools import cache

from app.codegen.render import auth_info
from app.sandbox import verify
from app.sandbox.mock_server import MockApi
from app.sandbox.mockdata import build_fixtures, path_regex, synthesize
from app.sandbox.runner import run_sandbox
from app.validation.findings import SourceFile
from tests.codegen_fixtures import calendly_index, reference_plan
from tests.local_sandbox import LocalSandbox
from tests.test_validation import PKG, _clean_files

USERS = f"{PKG}/users.py"


@cache
def _fixtures() -> dict:
    idx, plan = calendly_index(), reference_plan()
    return build_fixtures(idx, plan, auth_info(idx, plan))


def _with(path: str, old: str, new: str) -> list[SourceFile]:
    out = []
    for f in _clean_files():
        if f.path == path:
            assert old in f.content, old
            f = SourceFile(f.path, f.content.replace(old, new, 1), f.generated_by)
        out.append(f)
    return out


def _run(files):
    report = run_sandbox(
        files,
        package=PKG,
        index=calendly_index(),
        plan=reference_plan(),
        sandbox_factory=LocalSandbox,
    )
    return report, {j.job: j for j in report.jobs}


def _failed(job: verify.JobResult) -> set[str]:
    return {c.name for c in job.checks if not c.passed}


# ------------------------------------------------------------------ mock data and server


def test_synthesized_values_follow_documented_formats():
    schema = {
        "type": "object",
        "properties": {
            "at": {"type": "string", "format": "date-time"},
            "mail": {"type": "string", "format": "email"},
            "link": {"type": ["string", "null"], "format": "uri"},
            "role": {"type": "string", "enum": ["user", "admin"]},
            "n": {"type": "integer"},
            "skipped": {"x-ref": "Thing", "x-truncated": True},
        },
    }
    value = synthesize(schema, "root", 2)
    assert value["at"] == "2026-01-02T10:00:00.000000Z"
    assert value["mail"] == "mail2@example.com"
    assert value["link"].startswith("https://mock.invalid/")
    assert value["role"] == "admin" and value["n"] == 2 and value["skipped"] is None


def test_paginated_fixtures_have_two_pages_without_next_markers():
    ep = _fixtures()["endpoints"]["organizations_list-organization-memberships"]
    assert [len(p["collection"]) for p in ep["pages"]] == [2, 1]
    assert ep["pages"][0]["pagination"]["next_page_token"] is None  # set by the server
    assert path_regex("/users/{uuid}/events") == r"^/users/(?P<uuid>[^/]+)/events$"


def test_fake_credentials_are_random_and_marked_fake():
    a = build_fixtures(
        calendly_index(), reference_plan(), auth_info(calendly_index(), reference_plan())
    )
    value = a["config_values"]["CALENDLY_ACCESS_TOKEN"]
    assert (
        value.startswith("sandbox-fake-")
        and value != _fixtures()["config_values"]["CALENDLY_ACCESS_TOKEN"]
    )


def _api(scenario="normal") -> MockApi:
    return MockApi(_fixtures(), scenario)


def _auth() -> dict:
    return {"Authorization": "Bearer " + _fixtures()["auth"]["values"][0]}


def test_mock_server_rules():
    api = _api()
    status, body, _ = api.handle("GET", "/users/me", _auth(), "mock:8080")
    assert status == 200 and body["resource"]["current_organization"]
    status, _, _ = api.handle("GET", "/users/me", {"Authorization": "Bearer wrong"}, "m")
    assert status == 401
    status, _, _ = api.handle("GET", "/not/planned", _auth(), "m")
    assert status == 404
    status, _, _ = api.handle("DELETE", "/users/me", _auth(), "m")
    assert status == 405
    status, _, _ = api.handle("GET", "/organization_memberships?secret_flag=1", _auth(), "m")
    assert status == 400


def test_mock_server_paginates_and_never_logs_the_credential(capsys):
    api = _api()
    status, body, _ = api.handle("GET", "/organization_memberships?count=100", _auth(), "mock:8080")
    assert status == 200 and body["pagination"]["next_page_token"] == "mock-page-2"
    assert body["pagination"]["next_page"].startswith("http://mock:8080/organization_memberships?")
    status, body, _ = api.handle(
        "GET", "/organization_memberships?count=100&page_token=mock-page-2", _auth(), "m"
    )
    assert len(body["collection"]) == 1 and body["pagination"]["next_page_token"] is None
    status, _, _ = api.handle("GET", "/organization_memberships?page_token=forged", _auth(), "m")
    assert status == 400
    assert _fixtures()["auth"]["values"][0] not in capsys.readouterr().out


def test_rate_limit_scenario_limits_first_call_per_endpoint():
    api = _api("rate_limit")
    first = api.handle("GET", "/users/me", _auth(), "m")
    second = api.handle("GET", "/users/me", _auth(), "m")
    assert first[0] == 429 and first[2]["Retry-After"] == "1" and second[0] == 200


def test_parse_pytest_summary_and_failures():
    output = (
        "FAILED tests/test_users.py::test_pages - AssertionError\n"
        "ERROR tests/test_usage.py::test_x\n"
        "==== 2 failed, 25 passed, 1 error in 1.2s ===="
    )
    parsed = verify.parse_pytest(output)
    assert parsed["counts"] == {"failed": 2, "passed": 25, "errors": 1}
    assert parsed["failed_tests"] == [
        "tests/test_usage.py::test_x",
        "tests/test_users.py::test_pages",
    ]


# ------------------------------------------------------------------ end to end (local)


def test_reference_package_passes_every_job():
    report, jobs = _run(list(_clean_files()))
    assert list(jobs) == [
        "unit_tests",
        "connectivity:users",
        "connectivity:usage",
        "errors:rate_limit",
        "errors:unauthorized",
        "errors:server_error",
    ]
    assert report.passed, {j: _failed(job) for j, job in jobs.items()}
    assert jobs["unit_tests"].details["counts"]["passed"] == 27
    assert jobs["connectivity:users"].requests == 3


def test_fetching_only_the_first_page_is_caught():
    files = _with(
        USERS,
        'for membership in paginate(client, MEMBERSHIPS, params={"organization": organization}):',
        'for membership in client.call(MEMBERSHIPS, params={"organization": '
        'organization})["collection"]:',
    )
    report, jobs = _run(files)
    assert not report.passed
    assert {"pagination:memberships", "page_size:memberships", "record_count"} <= _failed(
        jobs["connectivity:users"]
    )
    assert not jobs["unit_tests"].passed  # the module's own two-page test fails too
    assert any("test_users.py" in t for t in jobs["unit_tests"].details["failed_tests"])
    assert jobs["connectivity:usage"].passed


def test_invented_values_are_caught():
    files = _with(USERS, '"role": get_path(membership, "role"),', '"role": "admin",')
    _, jobs = _run(files)
    assert _failed(jobs["connectivity:users"]) >= {"output_values"}


def test_swallowing_errors_is_caught():
    files = _with(
        USERS,
        "    me = client.call(CURRENT_USER)\n",
        "    try:\n        me = client.call(CURRENT_USER)\n"
        "    except Exception:  # noqa: BLE001\n        return []\n",
    )
    _, jobs = _run(files)
    assert "fails_cleanly" in _failed(jobs["errors:unauthorized"])
    assert "retries_then_fails" in _failed(jobs["errors:server_error"])


def test_leaking_the_credential_is_caught():
    files = _with(
        USERS,
        '    log.info("Fetched %d users", len(records))',
        '    print(settings.secret("CALENDLY_ACCESS_TOKEN"))',
    )
    report, jobs = _run(files)
    assert "no_secret_in_output" in _failed(jobs["connectivity:users"])
    # The stored logs never contain the value either.
    secret_prefix = "sandbox-fake-"
    assert all(secret_prefix not in j.logs for j in report.jobs)


def test_wrong_data_flow_is_caught():
    files = _with(
        USERS,
        'params={"organization": organization}',
        'params={"organization": "https://mock.invalid/organization/999"}',
    )
    _, jobs = _run(files)
    assert "data_flow" in _failed(jobs["connectivity:users"])
