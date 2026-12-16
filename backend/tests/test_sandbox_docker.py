"""The Docker sandbox: container settings (no Docker needed) and real isolation (``-m docker``)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.sandbox import docker_runner
from app.sandbox.docker_runner import DockerUnavailable, Sandbox, check_docker
from app.sandbox.runner import run_sandbox
from tests.codegen_fixtures import calendly_index, reference_plan
from tests.test_validation import PKG, _clean_files

# ------------------------------------------------------------------ settings (no Docker)


class _Recorder:
    def __init__(self):
        self.calls: list[list[str]] = []

    def docker(self, args, timeout, check=True):
        self.calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    def run(self, cmd, **kwargs):
        self.calls.append(list(cmd[1:]))
        self.env = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, "out", "")


@pytest.fixture()
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(docker_runner, "_docker", rec.docker)
    monkeypatch.setattr(docker_runner.subprocess, "run", rec.run)
    monkeypatch.setattr(docker_runner, "_cli", lambda: "docker")
    return rec


def _pairs(args: list[str]) -> set[tuple[str, str]]:
    return set(zip(args, args[1:], strict=False))


def test_code_runs_hardened_read_only_and_offline(recorder, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-secret-value")
    with Sandbox("img:1") as sbx:
        sbx.run_code(
            tmp_path, ["python", "-m", "pytest"], env={"A": "1"}, with_mock=False, timeout=5
        )
    create = recorder.calls[0]
    assert create[:3] == ["network", "create", "--internal"]
    run = next(c for c in recorder.calls if c[0] == "run")
    pairs = _pairs(run)
    assert ("--network", "none") in pairs
    assert "--read-only" in run and ("--cap-drop", "ALL") in pairs
    assert ("--security-opt", "no-new-privileges") in pairs
    assert ("--user", "10001:10001") in pairs
    assert ("--memory", "512m") in pairs and ("--pids-limit", "128") in pairs
    assert ("--cpus", "1") in pairs
    assert ("--mount", f"type=bind,source={tmp_path},target=/work,readonly") in pairs
    assert "--privileged" not in run and "-v" not in run
    assert not any("docker.sock" in a for a in run)
    assert ("--env", "A=1") in pairs
    # The host's secrets are not passed to the docker CLI, let alone the container.
    assert "ANTHROPIC_API_KEY" not in recorder.env
    assert all("host-secret-value" not in a for a in run)
    # Containers and the network are removed afterwards.
    assert any(c[:2] == ["rm", "-f"] for c in recorder.calls)
    assert recorder.calls[-1][:2] == ["network", "rm"]


def test_code_with_mock_only_joins_the_internal_network(recorder, tmp_path):
    with Sandbox("img:1") as sbx:
        sbx.run_code(tmp_path, ["python"], env={}, with_mock=True, timeout=5)
        network = sbx.network
    run = next(c for c in recorder.calls if c[0] == "run")
    assert ("--network", network) in _pairs(run)
    assert recorder.calls[0] == [
        "network",
        "create",
        "--internal",
        "--label",
        "studio.sandbox=1",
        network,
    ]


def test_missing_docker_gives_an_actionable_message(monkeypatch):
    monkeypatch.setattr(docker_runner.shutil, "which", lambda _name: None)
    with pytest.raises(DockerUnavailable) as err:
        check_docker()
    assert "Install Docker Desktop" in str(err.value)


# ------------------------------------------------------------------ real Docker


def _docker_or_skip() -> None:
    try:
        check_docker()
    except DockerUnavailable as exc:
        pytest.skip(f"Docker is not available: {exc}")


@pytest.mark.docker
def test_reference_package_passes_in_docker():
    _docker_or_skip()
    report = run_sandbox(
        list(_clean_files()), package=PKG, index=calendly_index(), plan=reference_plan()
    )
    failed = {j.job: [c.name for c in j.checks if not c.passed] for j in report.jobs}
    assert report.passed, failed
    assert report.docker_version and report.image.startswith("integration-studio-sandbox:")


@pytest.mark.docker
def test_container_is_isolated(tmp_path: Path):
    _docker_or_skip()
    image = docker_runner.ensure_image()
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import os, socket\n"
        "out = {'uid': os.getuid()}\n"
        "for host, port in (('1.1.1.1', 53), ('host.docker.internal', 8000),"
        " ('api.calendly.com', 443)):\n"
        "    try:\n"
        "        socket.create_connection((host, port), timeout=3).close()\n"
        "        out[host] = 'reachable'\n"
        "    except OSError as e:\n"
        "        out[host] = 'blocked'\n"
        "try:\n"
        "    open('/work/x', 'w')\n"
        "    out['work'] = 'writable'\n"
        "except OSError:\n"
        "    out['work'] = 'read-only'\n"
        "try:\n"
        "    open('/etc/x', 'w')\n"
        "    out['root_fs'] = 'writable'\n"
        "except OSError:\n"
        "    out['root_fs'] = 'read-only'\n"
        "print(out)\n",
        encoding="utf-8",
    )
    for with_mock in (False, True):
        with Sandbox(image) as sbx:
            result = sbx.run_code(
                tmp_path, ["python", "probe.py"], env={}, with_mock=with_mock, timeout=60
            )
        assert result.exit_code == 0, result.stderr
        out = eval(result.stdout.strip())  # noqa: S307 - our own probe's dict literal
        assert out["uid"] == 10001
        assert out["1.1.1.1"] == "blocked" and out["api.calendly.com"] == "blocked"
        assert out["host.docker.internal"] == "blocked"
        assert out["work"] == "read-only" and out["root_fs"] == "read-only"


@pytest.mark.docker
def test_runaway_code_is_stopped(tmp_path: Path):
    _docker_or_skip()
    image = docker_runner.ensure_image()
    (tmp_path / "loop.py").write_text("while True:\n    pass\n", encoding="utf-8")
    with Sandbox(image) as sbx:
        result = sbx.run_code(tmp_path, ["python", "loop.py"], env={}, with_mock=False, timeout=5)
    assert result.timed_out is True
    leftover = subprocess.run(  # noqa: S603
        [docker_runner._cli(), "ps", "-aq", "--filter", "label=studio.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert leftover.stdout.strip() == ""
