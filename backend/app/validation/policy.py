"""Product policy rules for generated code (AST only; nothing is imported or executed).

Rules (all errors unless noted):
  SYN001  file does not parse
  POL001  import not allowed for this file
  POL002  dangerous built-in call (eval, exec, open, ...)
  POL003  `os` used for anything but os.environ (config.py only)
  POL004  filesystem / process method call in package code
  POL005  access to interpreter internals (__globals__, __subclasses__, ...)
  POL006  URL literal outside spec_data.py
  POL007  endpoint id passed to the client is not in spec_data.ENDPOINTS
  POL008  endpoint id passed to the client cannot be checked (warning)
  POL009  spec_data declares a non-GET endpoint, or cannot be read
  POL010  Python file outside the package or tests directory
"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from app.validation.findings import CheckResult, Finding, SourceFile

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
    "argparse",
    "sys",
    "base64",
    "time",
    "email.utils",
    "urllib.parse",
}
# Extra imports a specific file may use, keyed by file name inside the package.
PACKAGE_EXTRA = {"client.py": {"httpx"}, "config.py": {"os"}}
TEST_EXTRA = {"pytest"}
TEST_FILE_EXTRA = {"conftest.py": {"httpx"}}

FORBIDDEN_CALLS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "memoryview",
}
FORBIDDEN_METHODS = {
    "write_text",
    "write_bytes",
    "unlink",
    "rmdir",
    "mkdir",
    "touch",
    "chmod",
    "symlink_to",
    "system",
    "popen",
    "spawn",
    "fork",
    "kill",
    "rmtree",
}
DUNDER_ATTRS = {
    "__globals__",
    "__subclasses__",
    "__builtins__",
    "__code__",
    "__closure__",
    "__bases__",
    "__mro__",
    "__dict__",
    "__loader__",
    "__spec__",
    "__getattribute__",
}
ENDPOINT_CALL_METHODS = {"call", "request"}  # client.call(endpoint_id, ...)
# Package modules that implement the generic client; endpoint ids there are variables.
GENERIC_MODULES = {"client.py", "pagination.py", "__main__.py"}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def read_spec_endpoints(tree: ast.Module) -> dict | None:
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "ENDPOINTS"
        ):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                return None
            return value if isinstance(value, dict) else None
    return None


class _FileChecker:
    def __init__(
        self,
        path: str,
        tree: ast.Module,
        package: str,
        package_modules: set[str],
        endpoints: dict | None,
    ):
        self.path = path
        self.tree = tree
        self.package = package
        self.package_modules = package_modules
        self.endpoints = endpoints
        parts = PurePosixPath(path).parts
        self.name = parts[-1]
        self.is_test = parts[0] == "tests"
        self.findings: list[Finding] = []
        self.constants = {
            n.targets[0].id: n.value.value
            for n in tree.body
            if isinstance(n, ast.Assign)
            and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name)
            and isinstance(n.value, ast.Constant)
            and isinstance(n.value.value, str)
        }

    def add(self, rule: str, message: str, node: ast.AST | None = None, severity="error"):
        self.findings.append(
            Finding(rule, severity, message, self.path, getattr(node, "lineno", None))
        )

    # ------------------------------------------------------------------ imports
    def _allowed_absolute(self) -> set[str]:
        if self.is_test:
            return STDLIB_ALLOWED | TEST_EXTRA | TEST_FILE_EXTRA.get(self.name, set())
        return STDLIB_ALLOWED | PACKAGE_EXTRA.get(self.name, set())

    def _package_import_ok(self, module: str) -> bool:
        parts = module.split(".")
        if parts[0] != self.package or not self.is_test:
            return False
        return len(parts) == 1 or (len(parts) == 2 and parts[1] in self.package_modules)

    def check_imports(self) -> None:
        allowed = self._allowed_absolute()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name not in allowed and not self._package_import_ok(alias.name):
                        self.add("POL001", f"import of '{alias.name}' is not allowed here", node)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level == 0:
                    if module not in allowed and not self._package_import_ok(module):
                        self.add("POL001", f"import from '{module}' is not allowed here", node)
                    continue
                if node.level != 1:
                    self.add("POL001", "imports may not reach outside the package", node)
                elif self.is_test:
                    if module != "conftest":
                        self.add(
                            "POL001", f"tests may only import '.conftest', not '.{module}'", node
                        )
                elif module:
                    if module.split(".")[0] not in self.package_modules:
                        self.add("POL001", f"'.{module}' is not a module of the package", node)
                else:
                    bad = [a.name for a in node.names if a.name not in self.package_modules]
                    if bad:
                        self.add("POL001", f"'{', '.join(bad)}' not in the package", node)

    # ------------------------------------------------------------------ calls and attributes
    def check_calls_and_attributes(self) -> None:
        docstrings = _docstring_nodes(self.tree)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in FORBIDDEN_CALLS:
                    self.add("POL002", f"'{func.id}()' is not allowed", node)
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in FORBIDDEN_METHODS
                    and not self.is_test
                ):
                    self.add(
                        "POL004", f"'.{func.attr}()' (filesystem/process) is not allowed", node
                    )
                self._check_endpoint_call(node)
            elif isinstance(node, ast.Attribute):
                if node.attr in DUNDER_ATTRS:
                    self.add("POL005", f"access to '{node.attr}' is not allowed", node)
                if isinstance(node.value, ast.Name) and node.value.id == "os":
                    if node.attr != "environ" or self.name != "config.py" or self.is_test:
                        self.add("POL003", f"'os.{node.attr}' is not allowed here", node)
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and not self.is_test
                and self.name != "spec_data.py"
                and node.value.strip().lower().startswith(("http://", "https://"))
            ):
                self.add("POL006", f"URL literal '{node.value[:60]}' outside spec_data.py", node)

    def _endpoint_arg(self, node: ast.Call) -> ast.expr | None:
        for kw in node.keywords:
            if kw.arg == "endpoint_id":
                return kw.value
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ENDPOINT_CALL_METHODS:
            return node.args[0] if node.args else None
        name = (
            func.id
            if isinstance(func, ast.Name)
            else (func.attr if isinstance(func, ast.Attribute) else None)
        )
        if name == "paginate":
            return node.args[1] if len(node.args) > 1 else None
        return None

    def _check_endpoint_call(self, node: ast.Call) -> None:
        if self.is_test or self.name in GENERIC_MODULES or self.endpoints is None:
            return
        func = node.func
        is_client_call = (
            isinstance(func, ast.Attribute) and func.attr in ENDPOINT_CALL_METHODS
        ) or (
            isinstance(func, ast.Name | ast.Attribute)
            and getattr(func, "id", getattr(func, "attr", None)) == "paginate"
        )
        if not is_client_call:
            return
        arg = self._endpoint_arg(node)
        value = None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            value = arg.value
        elif isinstance(arg, ast.Name):
            value = self.constants.get(arg.id)
        if value is None:
            self.add(
                "POL008",
                "endpoint id is not a constant, so it cannot be checked against the approved plan",
                node,
                severity="warning",
            )
        elif value not in self.endpoints:
            self.add(
                "POL007",
                f"endpoint '{value}' is not in spec_data.ENDPOINTS (not part of the approved plan)",
                node,
            )


def check_policy(files: list[SourceFile], package: str) -> tuple[CheckResult, CheckResult]:
    """Returns (syntax result, policy result)."""
    syntax = CheckResult("syntax", "Every Python file parses.")
    policy = CheckResult(
        "policy",
        "Product rules: allowed imports, network only through the client, read-only "
        "endpoints from the approved plan, no URLs outside spec_data, no dangerous calls.",
    )
    trees: dict[str, ast.Module] = {}
    for f in files:
        if not f.path.endswith(".py"):
            continue
        try:
            trees[f.path] = ast.parse(f.content, filename=f.path)
        except SyntaxError as exc:
            syntax.findings.append(
                Finding("SYN001", "error", f"syntax error: {exc.msg}", f.path, exc.lineno)
            )
    syntax.details = {"python_files": sum(1 for f in files if f.path.endswith(".py"))}

    package_modules = {
        PurePosixPath(p).stem for p in trees if PurePosixPath(p).parts[0] == package
    } | {
        PurePosixPath(f.path).stem
        for f in files
        if f.path.startswith(f"{package}/") and f.path.endswith(".py")
    }

    spec_path = f"{package}/spec_data.py"
    endpoints = read_spec_endpoints(trees[spec_path]) if spec_path in trees else None
    if endpoints is None:
        policy.findings.append(
            Finding(
                "POL009",
                "error",
                "spec_data.ENDPOINTS is missing or not a plain literal",
                spec_path,
            )
        )
    else:
        for eid, ep in endpoints.items():
            method = ep.get("method") if isinstance(ep, dict) else None
            if method != "GET":
                policy.findings.append(
                    Finding(
                        "POL009",
                        "error",
                        f"endpoint '{eid}' uses {method}; only GET is allowed",
                        spec_path,
                    )
                )

    for path, tree in trees.items():
        top = PurePosixPath(path).parts[0]
        if top not in {package, "tests"} or len(PurePosixPath(path).parts) != 2:
            policy.findings.append(
                Finding(
                    "POL010", "error", "Python file outside the package or tests directory", path
                )
            )
            continue
        checker = _FileChecker(path, tree, package, package_modules, endpoints)
        checker.check_imports()
        checker.check_calls_and_attributes()
        policy.findings.extend(checker.findings)
    policy.details = {
        "files_checked": len(trees),
        "endpoints_declared": sorted(endpoints or {}),
    }
    return syntax, policy
