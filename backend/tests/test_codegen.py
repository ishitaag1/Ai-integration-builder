"""Stage 4: rendering, checks on AI-written modules, and the complete generated package.

The "AI" output here is scripted (hand-written reference modules in tests/data), so these
tests check the generator and its guardrails, not a model's quality.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.ai.service import GenerationFailed, StructuredGenerator
from app.codegen.ai_modules import GeneratedModule, ModuleContext, build_module_prompt
from app.codegen.generator import generate_package
from app.codegen.render import package_name, render_static_files
from tests.codegen_fixtures import calendly_index, reference_module, reference_plan
from tests.test_ai_service import ScriptedProvider

PKG = "calendly_integration"


def _ctx(category: str = "users") -> ModuleContext:
    plan = reference_plan()
    cat = next(c for c in plan.categories if c.category == category)
    return ModuleContext(
        package=PKG, category=cat, all_endpoint_ids=set(calendly_index().endpoints)
    )


def _validate(data: dict, category: str = "users"):
    return GeneratedModule.model_validate(data, context=_ctx(category))


def _problems(data: dict, category: str = "users") -> str:
    with pytest.raises(ValidationError) as exc_info:
        _validate(data, category)
    return str(exc_info.value)


@pytest.mark.parametrize(
    ("app_name", "expected"),
    [
        ("Calendly API", "calendly_integration"),
        ("Calendly", "calendly_integration"),
        ("Acme HR v2", "acme_hr_integration"),
        ("123 Corp", "app_123_corp_integration"),
        (None, "api_integration"),
    ],
)
def test_package_name(app_name, expected):
    assert package_name(app_name) == expected


def test_static_files_are_templates_with_only_planned_endpoints():
    files = render_static_files(
        package=PKG,
        app_name="Calendly",
        index=calendly_index(),
        plan=reference_plan(),
        plan_version=3,
        accepted=["A1"],
    )
    paths = {f.path for f in files}
    for required in (
        "client",
        "auth",
        "pagination",
        "errors",
        "logging_setup",
        "config",
        "spec_data",
        "__main__",
    ):
        assert f"{PKG}/{required}.py" in paths
    assert {
        "tests/conftest.py",
        "tests/test_client.py",
        ".env.example",
        "README.md",
        "requirements.txt",
        "ruff.toml",
    } <= paths
    assert {f.generated_by for f in files} == {"template"}
    by_path = {f.path: f for f in files}
    spec_data = by_path[f"{PKG}/spec_data.py"].content
    namespace: dict = {}
    exec(compile(ast.parse(spec_data), "spec_data", "exec"), namespace)  # noqa: S102 - our own render
    assert set(namespace["ENDPOINTS"]) == {
        "users_get-current-user",
        "organizations_list-organization-memberships",
        "scheduledEvents_list-scheduled-events",
    }
    assert namespace["AUTH"]["kind"] == "bearer"
    assert namespace["BASE_URL"] == "https://api.calendly.com"
    readme = by_path["README.md"].content
    assert "**A1** (accepted)" in readme and "plan version 3" in readme
    env = by_path[".env.example"].content
    assert "CALENDLY_ACCESS_TOKEN=\n" in env


def test_reference_modules_pass_the_checks():
    _validate(reference_module("users"), "users")
    _validate(reference_module("usage"), "usage")


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda m: m.replace("from typing import Any", "from typing import Any\nimport httpx"),
            "import of 'httpx' is not allowed",
        ),
        (
            lambda m: m.replace(
                'CURRENT_USER = "users_get-current-user"',
                'CURRENT_USER = "https://api.calendly.com/users/me"',
            ),
            "looks like a URL or path",
        ),
        (
            lambda m: m.replace(
                '"organizations_list-organization-memberships"',
                '"scheduledEvents_list-scheduled-events"',
            ),
            "is not in the approved plan for 'users'",
        ),
        (
            lambda m: m.replace('"timezone": get_path', '"tz": get_path'),
            "does not produce output field 'timezone'",
        ),
        (
            lambda m: m.replace("def fetch_users(", "def get_users("),
            "must define a top-level function fetch_users",
        ),
        (
            lambda m: m.replace(
                "me = client.call(CURRENT_USER)", "me = client.call(CURRENT_USER)\n    eval('1')"
            ),
            "'eval()' is not allowed",
        ),
        (lambda m: m + "\ndef broken(:\n", "syntax error"),
        (
            lambda m: m.replace(
                "from .pagination import paginate",
                "from .pagination import paginate\nfrom ..secrets import x",
            ),
            "relative import",
        ),
    ],
)
def test_module_checks_reject_unsafe_or_off_plan_code(mutate, expected):
    data = reference_module("users")
    data["module_code"] = mutate(data["module_code"])
    assert expected in _problems(data)


def test_test_code_checks():
    data = reference_module("users")
    data["test_code"] = "def test_one():\n    assert True\n"
    msg = _problems(data)
    assert "at least 2 test functions (found 1)" in msg
    assert "must use the fake_api fixture" in msg
    data = reference_module("users")
    data["test_code"] = data["test_code"].replace("import pytest", "import pytest\nimport socket")
    assert "import of 'socket' is not allowed" in _problems(data)


@pytest.mark.parametrize(
    "line",
    [
        f"import {PKG}",
        f"import {PKG}.users",
        f"import {PKG}.users as users_module",
        f"from {PKG}.errors import ApiError",
    ],
)
def test_tests_may_import_package_by_absolute_name(line):
    """Stage 4 accepts what Stage 5's POL001 accepts (seen with a live model run)."""
    data = reference_module("users")
    data["test_code"] = data["test_code"].replace("import pytest", f"import pytest\n{line}", 1)
    _validate(data, "users")


@pytest.mark.parametrize(
    ("code_key", "line", "expected"),
    [
        ("test_code", f"import {PKG}.secrets", f"import of '{PKG}.secrets' is not allowed"),
        ("test_code", f"from {PKG}.usage import x", f"import from '{PKG}.usage' is not allowed"),
        (
            "module_code",
            f"from {PKG}.client import ApiClient",
            "use relative imports such as 'from .client import ApiClient'",
        ),
        ("module_code", f"import {PKG}", f"import of '{PKG}' is not allowed"),
    ],
)
def test_package_import_rules_match_stage_5(code_key, line, expected):
    data = reference_module("users")
    data[code_key] = data[code_key].replace(
        "from typing import Any" if code_key == "module_code" else "import pytest",
        ("from typing import Any" if code_key == "module_code" else "import pytest") + "\n" + line,
        1,
    )
    assert expected in _problems(data)


def test_import_error_says_which_form_to_use():
    data = reference_module("users")
    data["test_code"] = data["test_code"].replace("import pytest", "import pytest\nimport os", 1)
    assert f"in tests use 'from {PKG}.<module> import name'" in _problems(data)


def test_module_prompt_contains_plan_and_package_api():
    plan = reference_plan()
    system, user = build_module_prompt(
        ctx=_ctx("usage"),
        plan=plan,
        index=calendly_index(),
        spec_data_source="ENDPOINTS = {}",
        accepted=["A1"],
    )
    assert "Do not invent endpoints" in system
    assert "fetch_usage(client: ApiClient, settings: Settings)" in user
    assert '"id": "A1"' in user
    assert "def paginate(" in user and "class FakeApi" in user


async def _generate(outputs):
    provider = ScriptedProvider(outputs)
    result = await generate_package(
        app_name="Calendly API",
        index=calendly_index(),
        plan=reference_plan(),
        plan_version=1,
        accepted=["A1"],
        generator=StructuredGenerator(provider, max_validation_retries=1),
    )
    return result, provider


async def test_generate_package_repairs_invalid_module_then_succeeds():
    bad = reference_module("users")
    bad["module_code"] = bad["module_code"].replace(
        "import ApiClient", "import ApiClient\nimport os"
    )
    result, provider = await _generate([bad, reference_module("users"), reference_module("usage")])
    assert len(provider.calls) == 3
    repair_prompt = provider.calls[1]["messages"][-1]["content"]
    assert "import of 'os' is not allowed" in repair_prompt
    ai_files = {f.path: f for f in result.files if f.generated_by == "ai"}
    assert set(ai_files) == {
        f"{PKG}/users.py",
        "tests/test_users.py",
        f"{PKG}/usage.py",
        "tests/test_usage.py",
    }
    assert ai_files[f"{PKG}/users.py"].content.startswith(
        "# Written by AI (anthropic/served-model)"
    )
    assert [u["category"] for u in result.usages] == ["users", "usage"]


async def test_generation_fails_when_module_stays_invalid():
    bad = reference_module("users")
    bad["module_code"] = "def fetch_users(client, settings):\n    return []\n"
    with pytest.raises(GenerationFailed) as exc_info:
        await _generate([bad, bad])
    assert exc_info.value.code == "invalid_output"


async def test_complete_generated_package_passes_its_own_tests_and_lint(tmp_path: Path):
    """Writes the generated package to disk and runs its tests and ruff in a subprocess.

    The data modules are the hand-written reference modules, so this checks the
    templates and the generator end to end, not model output.
    """
    result, _ = await _generate([reference_module("users"), reference_module("usage")])
    for f in result.files:
        target = tmp_path / f.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f.content, encoding="utf-8")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.endswith(("_KEY", "_TOKEN", "_SECRET")) and not k.startswith("CALENDLY")
    }
    tests = subprocess.run(  # noqa: S603 - fixed arguments, our own interpreter
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert tests.returncode == 0, tests.stdout[-3000:] + tests.stderr[-2000:]
    assert " passed" in tests.stdout
    ruff = Path(sys.executable).with_name("ruff.exe" if os.name == "nt" else "ruff")
    lint = subprocess.run(  # noqa: S603
        [str(ruff), "check", ".", "--no-cache", "--output-format", "concise"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert lint.returncode == 0, lint.stdout
    fmt = subprocess.run(  # noqa: S603
        [str(ruff), "format", "--check", ".", "--no-cache"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert fmt.returncode == 0, fmt.stdout
    json.dumps([f.path for f in result.files])
