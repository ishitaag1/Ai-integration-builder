"""Test-only stand-in for the Docker sandbox: same interface, local processes.

Used to test the mock server, fixtures and verifier without Docker, and ONLY with the
hand-written reference modules in tests/data (never AI output). The real product always
runs generated code in Docker (app/sandbox/docker_runner.py).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.sandbox import mock_server
from app.sandbox.docker_runner import ContainerResult

MOCK_SCRIPT = Path(mock_server.__file__)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalSandbox:
    def __init__(self):
        self._mocks: dict[str, tuple[subprocess.Popen, list[str]]] = {}
        self.port: int | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for name in list(self._mocks):
            self.stop(name)

    def start_mock(self, fixtures_dir: Path, scenario: str) -> str:
        port = _free_port()
        proc = subprocess.Popen(  # noqa: S603 - our own mock server
            [sys.executable, str(MOCK_SCRIPT), str(fixtures_dir / "fixtures.json"), scenario],
            env={**os.environ, "MOCK_PORT": str(port)},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        lines: list[str] = []
        ready = threading.Event()

        def reader():
            for line in proc.stdout:
                lines.append(line)
                ready.set()

        threading.Thread(target=reader, daemon=True).start()
        assert ready.wait(15), "mock server did not start"
        name = f"mock-{port}"
        self._mocks[name] = (proc, lines)
        self.port = port
        return name

    def mock_log(self, name: str) -> list[dict]:
        time.sleep(0.1)  # let the reader thread drain the last lines
        return [json.loads(ln) for ln in list(self._mocks[name][1]) if ln.strip()]

    def stop(self, name: str) -> None:
        proc, _ = self._mocks.pop(name, (None, None))
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)

    def run_code(self, code_dir, command, *, env, with_mock, timeout) -> ContainerResult:
        run_env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")
        }
        run_env.update(env)
        run_env["PYTHONDONTWRITEBYTECODE"] = "1"
        if with_mock:
            run_env["INTEGRATION_BASE_URL"] = f"http://127.0.0.1:{self.port}"
        cmd = [sys.executable if command[0] == "python" else command[0], *command[1:]]
        started = time.monotonic()
        proc = subprocess.run(  # noqa: S603 - reference modules only (see module docstring)
            cmd,
            cwd=code_dir,
            env=run_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return ContainerResult(
            proc.returncode, proc.stdout, proc.stderr, (time.monotonic() - started) * 1000, False
        )
