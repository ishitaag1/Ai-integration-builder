"""Stage 4 (AI part): one data module + its unit tests per planned category.

The model writes ``<package>/<category>.py`` (``fetch_<category>(client, settings)``) and
``tests/test_<category>.py`` against the fixed template API. Before anything is accepted,
the code is parsed and checked (see ``check_module``): syntax, allowed imports, no raw URLs
(endpoints are addressed only by plan-approved ids), every planned endpoint and output field
present, no dangerous built-ins. Failures go back to the model through the repair loop.
Deeper static analysis (ruff, security rules) is Stage 5.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationInfo, model_validator

from app.ai.prompts import system_prompt
from app.codegen.render import INFRA_MODULES, template
from app.planning.context import SpecIndex
from app.planning.schemas import CategoryPlan, IntegrationPlan

STDLIB_ALLOWED = {
    "__future__",
    "typing",
    "collections",
    "collections.abc",
    "dataclasses",
    "datetime",
    "logging",
    "itertools",
    "functools",
    "re",
    "json",
    "decimal",
    "enum",
    "math",
}
TEST_EXTRA_ALLOWED = {"pytest"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"}
PACKAGE_MODULES = {*INFRA_MODULES, "spec_data"}


class GeneratedModule(BaseModel):
    module_code: str = Field(description="Complete source of <package>/<category>.py.")
    test_code: str = Field(description="Complete source of tests/test_<category>.py.")
    notes: list[str] = Field(
        description="Anything the reviewer should know: limitations, edge cases handled."
    )

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> GeneratedModule:
        ctx = info.context
        if isinstance(ctx, ModuleContext):
            problems = check_module(self, ctx)
            if problems:
                raise ValueError(
                    "The generated code does not meet the requirements:\n"
                    + "\n".join(f"- {p}" for p in problems)
                )
        return self


@dataclass
class ModuleContext:
    package: str
    category: CategoryPlan
    all_endpoint_ids: set[str]
    # Stage 7: a correction may not drop tests (no passing by deleting checks).
    min_test_functions: int = 2

    @property
    def function(self) -> str:
        return f"fetch_{self.category.category}"

    @property
    def endpoint_ids(self) -> set[str]:
        return {s.endpoint_id for s in self.category.steps}


def _parse(code: str, label: str, problems: list[str]) -> ast.Module | None:
    try:
        return ast.parse(code)
    except SyntaxError as exc:
        problems.append(f"{label} line {exc.lineno}: syntax error: {exc.msg}")
        return None


def _check_imports(
    tree: ast.Module, label: str, ctx: ModuleContext, *, tests: bool, problems: list[str]
) -> None:
    # Same rules as Stage 5's POL001 (app/validation/policy.py), so code accepted here is
    # not rejected later: tests import package code by absolute name, the module itself
    # imports package code relatively.
    allowed = STDLIB_ALLOWED | (TEST_EXTRA_ALLOWED if tests else set())
    package_subs = PACKAGE_MODULES | ({ctx.category.category} if tests else set())
    how = (
        f"in tests use 'from {ctx.package}.<module> import name' with <module> one of "
        f"{sorted(package_subs)}"
        if tests
        else f"use relative imports such as 'from .client import ApiClient' "
        f"(modules: {sorted(PACKAGE_MODULES)})"
    )

    def package_ok(module: str) -> bool:
        parts = module.split(".")
        return (
            tests
            and parts[0] == ctx.package
            and (len(parts) == 1 or (len(parts) == 2 and parts[1] in package_subs))
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in allowed and not package_ok(alias.name):
                    problems.append(
                        f"{label} line {node.lineno}: import of '{alias.name}' is not "
                        f"allowed; {how}."
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:  # relative import
                target = module.split(".")[0] if module else ""
                ok = target in PACKAGE_MODULES or (
                    not target and all(a.name in PACKAGE_MODULES for a in node.names)
                )
                if tests:
                    ok = target == "conftest"
                if not ok:
                    problems.append(
                        f"{label} line {node.lineno}: relative import "
                        f"'{'.' * node.level}{module}' is not allowed."
                    )
            elif module.split(".")[0] == ctx.package:
                if not package_ok(module):
                    problems.append(
                        f"{label} line {node.lineno}: import from '{module}' is not allowed; {how}."
                    )
            elif module not in allowed:
                problems.append(
                    f"{label} line {node.lineno}: import from '{module}' is not allowed."
                )


def _check_calls(tree: ast.Module, label: str, problems: list[str]) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_CALLS:
                problems.append(f"{label} line {node.lineno}: '{node.func.id}()' is not allowed.")


def _strings(tree: ast.Module) -> list[tuple[str, int]]:
    return [
        (node.value, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def check_module(gen: GeneratedModule, ctx: ModuleContext) -> list[str]:
    problems: list[str] = []
    module = _parse(gen.module_code, "module_code", problems)
    tests = _parse(gen.test_code, "test_code", problems)

    if module is not None:
        _check_imports(module, "module_code", ctx, tests=False, problems=problems)
        _check_calls(module, "module_code", problems)
        funcs = {n.name: n for n in module.body if isinstance(n, ast.FunctionDef)}
        fn = funcs.get(ctx.function)
        if fn is None:
            problems.append(f"module_code must define a top-level function {ctx.function}.")
        else:
            names = [a.arg for a in fn.args.args]
            if names[:2] != ["client", "settings"]:
                problems.append(
                    f"{ctx.function} must take (client, settings) as its first "
                    f"parameters, got {names}."
                )
        strings = _strings(module)
        values = {s for s, _ in strings}
        for s, line in strings:
            if s.startswith(("http://", "https://")) or (
                s.startswith("/") and len(s) > 1 and " " not in s
            ):
                problems.append(
                    f"module_code line {line}: '{s[:60]}' looks like a URL or path; "
                    "address endpoints only by id through client.call/paginate."
                )
            if s in ctx.all_endpoint_ids and s not in ctx.endpoint_ids:
                problems.append(
                    f"module_code line {line}: endpoint '{s}' is not in the approved "
                    f"plan for '{ctx.category.category}'."
                )
        for eid in sorted(ctx.endpoint_ids - values):
            problems.append(f"module_code never uses planned endpoint '{eid}'.")
        for f in ctx.category.output_fields:
            if f.name not in values:
                problems.append(f"module_code does not produce output field '{f.name}'.")

    if tests is not None:
        _check_imports(tests, "test_code", ctx, tests=True, problems=problems)
        _check_calls(tests, "test_code", problems)
        test_funcs = [
            n
            for n in ast.walk(tests)
            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
        ]
        if len(test_funcs) < ctx.min_test_functions:
            problems.append(
                f"test_code must contain at least {ctx.min_test_functions} test functions "
                f"(found {len(test_funcs)})."
            )
        if ctx.function not in gen.test_code:
            problems.append(f"test_code must exercise {ctx.function}.")
        if "fake_api" not in gen.test_code:
            problems.append("test_code must use the fake_api fixture (no network access).")
    return problems


# --------------------------------------------------------------------------- prompt

CODER_ROLE = """\
You are a senior Python engineer writing one module of a generated, read-only API
integration. The surrounding package (client, pagination, configuration, errors, logging,
test fixtures) is fixed and reviewed; you write only the data module for one category and
its unit tests, following an approved plan exactly."""

CODER_RULES = """\
Code rules:
- Implement the plan's steps in order. Call endpoints only by their id with
  client.call(endpoint_id, path_params=..., params=...) or, when collect_all_pages is true,
  paginate(client, endpoint_id, path_params=..., params=...). Never build URLs.
- Bind parameters exactly as planned: source "config" -> settings.value(KEY); "constant"
  -> the given value; "previous_step" -> get_path(result, from_field) of the earlier step.
  If the earlier step returned many records, call the later step once per record and
  combine the results, skipping empty values.
- Return list[dict[str, Any]] where each dict has exactly the plan's output field names,
  in plan order, read with get_path(record, source_field) (None when absent).
- Do not add behaviour the plan does not describe (no extra endpoints, parameters, filters
  or fields). Mention inferred items and their assumption ids in the module docstring.
- Use only the standard library and the package modules shown. In the module, import
  package code relatively (from .client import ApiClient). Log with
  get_logger(__name__); never log record contents or credentials.
- Readable, typed, documented code; Python 3.11; line length 100.
Test rules:
- Import package code by absolute name, one module per import:
  from <package>.<module> import name (for example the function under test from
  <package>.<category>). The only relative import allowed in tests is from .conftest.
- Use the fixtures client, settings and fake_api from tests/conftest.py. Queue responses
  with fake_api.add(endpoint_id, body, path_params=..., params=...); build bodies that match
  the documented result fields. No network access, no real credentials.
- Cover at least: the full happy path across two pages where pagination applies, mapping
  of every output field, a missing optional field becoming None, and an API error
  propagating as the package's exception."""


def _source(name: str, package: str) -> str:
    return template(name).replace("__PACKAGE__", package)


def build_module_prompt(
    *,
    ctx: ModuleContext,
    plan: IntegrationPlan,
    index: SpecIndex,
    spec_data_source: str,
    accepted: list[str],
) -> tuple[str, str]:
    cat = ctx.category
    steps = []
    for step in cat.steps:
        facts = index.endpoints[step.endpoint_id]
        steps.append(
            {
                "step": step.model_dump(),
                "endpoint": {
                    "method": facts.endpoint.method,
                    "path": facts.endpoint.path,
                    "result_fields": sorted(facts.available_fields),
                    "result_fields_are_per_record": facts.record_fields is not None,
                },
            }
        )
    assumptions = [a.model_dump() for a in plan.assumptions if a.id in accepted]
    sources = "\n\n".join(
        f"### {path}\n```python\n{_source(tmpl, ctx.package)}\n```"
        for path, tmpl in [
            (f"{ctx.package}/client.py", "client.py.tmpl"),
            (f"{ctx.package}/pagination.py", "pagination.py.tmpl"),
            (f"{ctx.package}/fields.py", "fields.py.tmpl"),
            (f"{ctx.package}/config.py", "config.py.tmpl"),
            (f"{ctx.package}/errors.py", "errors.py.tmpl"),
            (f"{ctx.package}/logging_setup.py", "logging_setup.py.tmpl"),
            ("tests/conftest.py", "tests/conftest.py.tmpl"),
        ]
    )
    user = "\n\n".join(
        [
            f"Write `{ctx.package}/{cat.category}.py` defining "
            f"`{ctx.function}(client: ApiClient, settings: Settings) -> list[dict[str, Any]]`, "
            f"and `tests/test_{cat.category}.py`. Import the package as `{ctx.package}` in tests "
            "and with relative imports in the module.",
            "Approved plan for this category:\n```json\n"
            + json.dumps({"category": cat.model_dump(), "steps_with_endpoints": steps}, indent=1)
            + "\n```",
            "Assumptions accepted by the reviewer:\n```json\n"
            + json.dumps(assumptions, indent=1)
            + "\n```",
            f"Package modules you may use (fixed, already written):\n\n### {ctx.package}/"
            f"spec_data.py\n```python\n{spec_data_source}\n```\n\n{sources}",
        ]
    )
    return system_prompt(CODER_ROLE, CODER_RULES), user
