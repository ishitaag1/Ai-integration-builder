"""Docker isolation for running generated code (Stage 6).

Every container runs with:
  * no internet: either ``--network none`` or a per-run ``--internal`` Docker network that
    only joins the code container and the mock API container;
  * a read-only root filesystem, the code mounted read-only, and a small no-exec /tmp;
  * all Linux capabilities dropped, ``no-new-privileges``, a non-root user;
  * limits on memory, CPU and process count, and a wall-clock timeout (then killed).
Containers and the network are removed when the run ends, even after errors.
Only the variables passed explicitly reach a container; host secrets never do.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.codegen.render import HTTPX_VERSION, PYTEST_VERSION

SANDBOX_DIR = Path(__file__).parent
IMAGE_REPO = "integration-studio-sandbox"
SANDBOX_UID = "10001:10001"
LIMITS = [
    "--memory",
    "512m",
    "--memory-swap",
    "512m",
    "--cpus",
    "1",
    "--pids-limit",
    "128",
]
HARDENING = [
    "--read-only",
    "--tmpfs",
    "/tmp:rw,noexec,nosuid,nodev,size=64m",  # noqa: S108 - container-private tmpfs
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--user",
    SANDBOX_UID,
]
# Host variables the docker CLI itself needs; nothing else (no app secrets) is passed on.
CLI_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
)


class DockerUnavailable(RuntimeError):
    pass


class SandboxError(RuntimeError):
    pass


@dataclass
class ContainerResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float
    timed_out: bool


def _cli() -> str:
    found = shutil.which("docker")
    if not found:
        raise DockerUnavailable("The docker command was not found. Install Docker Desktop.")
    return found


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() in CLI_ENV_KEYS}


def _docker(args: list[str], timeout: float, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed executable, argument list, no shell
            [_cli(), *args],
            env=_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"docker {args[0]} timed out after {timeout:.0f}s") from exc
    if check and proc.returncode != 0:
        raise SandboxError(f"docker {args[0]} failed: {proc.stderr.strip()[:500]}")
    return proc


def check_docker() -> str:
    """Server version, or DockerUnavailable with a message the user can act on."""
    try:
        proc = _docker(["version", "--format", "{{.Server.Version}}"], timeout=30, check=False)
    except SandboxError as exc:
        raise DockerUnavailable(f"Docker did not respond: {exc}") from exc
    if proc.returncode != 0:
        raise DockerUnavailable(
            "Docker is not running. Start Docker Desktop and try again. "
            f"({proc.stderr.strip()[:200]})"
        )
    return proc.stdout.strip()


def image_tag() -> str:
    digest = hashlib.sha256()
    for name in ("Dockerfile", "mock_server.py"):
        digest.update((SANDBOX_DIR / name).read_bytes())
    digest.update(f"{HTTPX_VERSION}|{PYTEST_VERSION}".encode())
    return f"{IMAGE_REPO}:{digest.hexdigest()[:12]}"


def ensure_image() -> str:
    """Build the sandbox image once (needs internet on the host for the base image)."""
    tag = image_tag()
    if _docker(["image", "inspect", tag], timeout=30, check=False).returncode == 0:
        return tag
    with tempfile.TemporaryDirectory(prefix="studio-image-") as ctx:
        for name in ("Dockerfile", "mock_server.py"):
            shutil.copy(SANDBOX_DIR / name, Path(ctx) / name)
        _docker(
            [
                "build",
                "--pull",
                "-t",
                tag,
                "--build-arg",
                f"HTTPX_SPEC={HTTPX_VERSION}",
                "--build-arg",
                f"PYTEST_SPEC={PYTEST_VERSION}",
                ctx,
            ],
            timeout=900,
        )
    return tag


class Sandbox:
    """One sandbox run: an internal network plus the containers started in it."""

    def __init__(self, image: str):
        self.image = image
        self.id = uuid.uuid4().hex[:12]
        self.network = f"studio-sbx-{self.id}"
        self._containers: list[str] = []
        self._network_created = False

    def __enter__(self) -> Sandbox:
        _docker(
            ["network", "create", "--internal", "--label", "studio.sandbox=1", self.network],
            timeout=60,
        )
        self._network_created = True
        return self

    def __exit__(self, *exc) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        for name in self._containers:
            _docker(["rm", "-f", name], timeout=60, check=False)
        self._containers.clear()
        if self._network_created:
            _docker(["network", "rm", self.network], timeout=60, check=False)
            self._network_created = False

    def _name(self, role: str) -> str:
        name = f"studio-{role}-{self.id}-{uuid.uuid4().hex[:6]}"
        self._containers.append(name)
        return name

    def start_mock(self, fixtures_dir: Path, scenario: str, ready_timeout: float = 30) -> str:
        name = self._name("mock")
        _docker(
            [
                "run",
                "-d",
                "--name",
                name,
                "--network",
                self.network,
                "--network-alias",
                "mock",
                *HARDENING,
                *LIMITS,
                "--mount",
                f"type=bind,source={fixtures_dir},target=/fixtures,readonly",
                "--label",
                "studio.sandbox=1",
                self.image,
                "python",
                "/opt/studio/mock_server.py",
                "/fixtures/fixtures.json",
                scenario,
            ],
            timeout=120,
        )
        deadline = time.monotonic() + ready_timeout
        while time.monotonic() < deadline:
            if any(e.get("event") == "ready" for e in self.mock_log(name)):
                return name
            time.sleep(0.3)
        raise SandboxError("The mock API did not start in time.")

    def mock_log(self, name: str) -> list[dict]:
        proc = _docker(["logs", name], timeout=60, check=False)
        entries = []
        for line in proc.stdout.splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    def stop(self, name: str) -> None:
        _docker(["rm", "-f", name], timeout=60, check=False)
        if name in self._containers:
            self._containers.remove(name)

    def run_code(
        self,
        code_dir: Path,
        command: list[str],
        *,
        env: dict[str, str],
        with_mock: bool,
        timeout: float,
    ) -> ContainerResult:
        name = self._name("code")
        args = [
            "run",
            "--name",
            name,
            "--network",
            self.network if with_mock else "none",
            *HARDENING,
            *LIMITS,
            "--mount",
            f"type=bind,source={code_dir},target=/work,readonly",
            "--label",
            "studio.sandbox=1",
            "--workdir",
            "/work",
        ]
        for key, value in env.items():
            args += ["--env", f"{key}={value}"]
        args += [self.image, *command]
        started = time.monotonic()
        try:
            proc = subprocess.run(  # noqa: S603 - fixed executable, argument list, no shell
                [_cli(), *args],
                env=_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            result = ContainerResult(
                proc.returncode,
                proc.stdout,
                proc.stderr,
                (time.monotonic() - started) * 1000,
                False,
            )
        except subprocess.TimeoutExpired as exc:
            result = ContainerResult(
                None,
                _text(exc.stdout),
                _text(exc.stderr),
                (time.monotonic() - started) * 1000,
                True,
            )
        finally:
            self.stop(name)
        return result


def _text(value) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def cleanup_stale() -> None:
    """Remove sandbox containers and networks left behind by a crashed server."""
    label = ["--filter", "label=studio.sandbox=1"]
    containers = _docker(["ps", "-aq", *label], timeout=60, check=False).stdout.split()
    for ident in containers:
        _docker(["rm", "-f", ident], timeout=60, check=False)
    networks = _docker(["network", "ls", "-q", *label], timeout=60, check=False).stdout.split()
    for ident in networks:
        _docker(["network", "rm", ident], timeout=60, check=False)
