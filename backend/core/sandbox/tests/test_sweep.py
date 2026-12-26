"""Tests for the sync job-box sweep, the idle Docker network cleanup and the orphan box cleanups.

A fake provider stands in for Vercel, and fake Docker and ``container`` CLI
calls stand in for the daemon and the Mac service, so no test opens a network
connection or starts a container or a VM.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from core.platform_compat import IS_WINDOWS
from core.sandbox import factory, sweep
from core.sandbox.errors import SandboxFatalError
from core.sandbox.factory import PROVIDERS, ProviderEntry
from core.sandbox.providers import apple_container as apple_provider
from core.sandbox.providers import docker as docker_provider
from core.sandbox.providers.apple_container import JOB_LABEL, OWNER_LABEL, AppleContainerEnvironment
from core.sandbox.providers.docker import DOCKER_JOB_LABEL, DockerEnvironment, _CliResult
from core.sandbox.resources import SandboxSpec
from core.sandbox.tests.fake_provider import InMemorySandbox
from core.service_gateway.agents import command_groups
from core.worker import engine

_INSPECT = "network inspect --format {{len .Containers}} {{.Created.Unix}}"


class SweepSandbox(InMemorySandbox):
    """Record each job sweep and answer with a fixed count."""

    swept: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    unavailable: ClassVar[bool] = False

    @classmethod
    def preflight(cls) -> None:
        """Refuse to run when the test marks the provider unavailable.

        Raises:
            SandboxFatalError: The test marked the provider unavailable.
        """
        if cls.unavailable:
            raise SandboxFatalError("The fake credentials are not configured.")

    @classmethod
    async def stop_job_sandboxes(cls, job_id: str, **options: Any) -> int:
        """Record the job and its options.

        Args:
            job_id: The job whose boxes to stop.
            **options: The provider options the sweep passed.

        Returns:
            Always ``2``.
        """
        cls.swept.append((job_id, options))
        return 2


class _FakeDocker:
    """Record Docker CLI calls and answer them from a script."""

    def __init__(self, answers: dict[str, _CliResult]) -> None:
        """Keep the scripted answers.

        Args:
            answers: Maps a space-joined argument prefix to its answer.
        """
        self.calls: list[tuple[str, list[str]]] = []
        self.answers = answers

    async def __call__(
        self, docker_bin: str, args: Sequence[str], *, stdin: bytes | None = None, cli_seconds: float = 0
    ) -> _CliResult:
        """Record one call and return the answer for the longest matching prefix.

        Args:
            docker_bin: The Docker CLI path.
            args: The CLI arguments.
            stdin: The stdin bytes.
            cli_seconds: The CLI time limit.

        Returns:
            The scripted answer, or a success with no output.
        """
        del stdin, cli_seconds
        self.calls.append((docker_bin, list(args)))
        joined = " ".join(args)
        matches = [prefix for prefix in self.answers if joined.startswith(prefix)]
        if not matches:
            return _CliResult(0, b"", b"")
        return self.answers[max(matches, key=len)]


@pytest.fixture(autouse=True)
def _fake_vercel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the fake provider in the Vercel slot, outside production.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(factory.settings, "app_environment", "")
    monkeypatch.setitem(PROVIDERS, "vercel", ProviderEntry(__name__, "SweepSandbox", None, True))
    monkeypatch.setattr(SweepSandbox, "swept", [])
    monkeypatch.setattr(SweepSandbox, "unavailable", False)


def _install_docker(monkeypatch: pytest.MonkeyPatch, answers: dict[str, _CliResult]) -> _FakeDocker:
    """Replace the Docker CLI call with a recorder.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        answers: The scripted CLI answers.

    Returns:
        The recorder.
    """
    fake = _FakeDocker(answers)
    monkeypatch.setattr(docker_provider, "_docker", fake)
    return fake


def test_vercel_sweep_stops_the_job_boxes_without_docker_options() -> None:
    """Outside local mode the sweep runs the Vercel provider with no Docker CLI path."""
    assert sweep.stop_job_sandboxes("job-1", local_mode=False, docker_bin="/opt/docker") == 2
    assert SweepSandbox.swept == [("job-1", {})]


def test_unavailable_provider_skips_the_sweep() -> None:
    """A provider without its SDK or credentials sweeps nothing and reports ``None``."""
    SweepSandbox.unavailable = True

    assert sweep.stop_job_sandboxes("job-1", local_mode=False, docker_bin="docker") is None
    assert SweepSandbox.swept == []


def test_local_sweep_removes_the_job_boxes_then_its_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode removes every container of the job, then the job's networks."""
    fake = _install_docker(
        monkeypatch,
        {
            "ps": _CliResult(0, b"box1 \nproxy1 egress\n", b""),
            "network ls": _CliResult(0, b"net1\n", b""),
        },
    )

    assert sweep.stop_job_sandboxes("job-1", local_mode=True, docker_bin="/opt/docker") == 1

    assert {docker_bin for docker_bin, _ in fake.calls} == {"/opt/docker"}
    args = [call for _, call in fake.calls]
    assert f"label={DOCKER_JOB_LABEL}=job-1" in args[0]
    assert ["rm", "-f", "box1"] in args
    assert ["rm", "-f", "proxy1"] in args
    assert args[-1] == ["network", "rm", "net1"]
    assert SweepSandbox.swept == []


def test_idle_network_cleanup_removes_only_old_unused_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cleanup removes a network with no container that is old enough."""
    now = int(time.time())
    fake = _install_docker(
        monkeypatch,
        {
            "network ls": _CliResult(0, b"old used young\n", b""),
            f"{_INSPECT} old": _CliResult(0, f"0 {now - 3600}".encode(), b""),
            f"{_INSPECT} used": _CliResult(0, f"1 {now - 3600}".encode(), b""),
            f"{_INSPECT} young": _CliResult(0, f"0 {now}".encode(), b""),
        },
    )

    assert sweep.remove_idle_sandbox_networks("/opt/docker") == 1

    assert [call for _, call in fake.calls if call[:2] == ["network", "rm"]] == [["network", "rm", "old"]]
    assert {docker_bin for docker_bin, _ in fake.calls} == {"/opt/docker"}


def test_production_never_loads_the_docker_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production refuses the dev-only Docker provider, so neither call reaches the CLI."""
    monkeypatch.setattr(factory.settings, "app_environment", "production")
    fake = _install_docker(monkeypatch, {})

    assert sweep.stop_job_sandboxes("job-1", local_mode=True, docker_bin="docker") is None
    assert sweep.remove_idle_sandbox_networks("docker") == 0
    assert fake.calls == []


class _FakeContainer:
    """Record ``container`` CLI calls; list a fixed set of containers and remove any."""

    def __init__(self, listed: list[dict[str, Any]]) -> None:
        """Keep the containers that ``container list`` reports.

        Args:
            listed: The container snapshots, as ``container list --format json`` sends them.
        """
        self.calls: list[tuple[str, list[str]]] = []
        self.listed = listed

    async def __call__(self, container_bin: str, args: Sequence[str], **_: Any) -> apple_provider._CliResult:
        """Record one call and answer it.

        Args:
            container_bin: The ``container`` CLI path.
            args: The CLI arguments.
            **_: The stdin and time-limit options, which the fake ignores.

        Returns:
            The listed containers for ``list``, a not-found error for a
            network delete, and a success for every other call.
        """
        self.calls.append((container_bin, list(args)))
        if args[0] == "list":
            return apple_provider._CliResult(0, json.dumps(self.listed).encode(), b"")
        if args[:2] == ["network", "delete"]:
            return apple_provider._CliResult(1, b"", b"Error: network not found")
        return apple_provider._CliResult(0, b"", b"")

    def removed(self) -> list[str]:
        """Return the containers that the fake deleted, in order.

        Returns:
            The container names of each ``delete`` call.
        """
        return [args[1] for _, args in self.calls if args[0] == "delete"]


def _box(name: str, **labels: str) -> dict[str, Any]:
    """Return one ``container list`` snapshot.

    Args:
        name: The container id.
        **labels: The container labels.

    Returns:
        The snapshot, with the id and labels under ``configuration``.
    """
    return {"configuration": {"id": name, "labels": labels}}


_SKYNET = {"skynet": "sandbox"}
_LISTED = [
    _box("job1-a", **_SKYNET, **{JOB_LABEL: "job-1"}),
    _box("job2-a", **_SKYNET, **{JOB_LABEL: "job-2"}),
    _box("probe-a", **_SKYNET),
    _box("user-vm", **{JOB_LABEL: "job-1"}),
]


def _install_container(
    monkeypatch: pytest.MonkeyPatch, listed: list[dict[str, Any]], *, available: bool = True
) -> _FakeContainer:
    """Select the Apple container provider for local mode and replace its CLI call with a recorder.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        listed: The containers that ``container list`` reports.
        available: Whether the provider's preflight passes.

    Returns:
        The recorder.
    """

    def preflight(cls: type[AppleContainerEnvironment], container_bin: str | None = None) -> None:
        """Pass, or fail like a Mac without the container service.

        Args:
            cls: The provider class.
            container_bin: The CLI path the sweep checks.

        Raises:
            SandboxFatalError: The test marked the provider unavailable.
        """
        del cls
        assert container_bin == "/opt/container"
        if not available:
            raise SandboxFatalError("The container system service is not running.")

    monkeypatch.setattr(AppleContainerEnvironment, "preflight", classmethod(preflight))
    monkeypatch.setattr(sweep.settings, "local_sandbox_provider", "apple_container")
    monkeypatch.setattr(sweep.settings, "container_bin", "/opt/container")
    fake = _FakeContainer(listed)
    monkeypatch.setattr(apple_provider, "_cli", fake)
    return fake


def test_apple_container_sweep_removes_only_the_job_vms_and_their_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode on Apple container removes the Skynet VMs of the job, then their networks, and no Docker call runs."""
    fake = _install_container(monkeypatch, _LISTED)
    docker = _install_docker(monkeypatch, {})

    assert sweep.stop_job_sandboxes("job-1", local_mode=True, docker_bin="/opt/docker") == 1

    assert fake.removed() == ["job1-a"]
    assert ["network", "delete", "job1-a-net"] in [args for _, args in fake.calls]
    assert {container_bin for container_bin, _ in fake.calls} == {"/opt/container"}
    assert docker.calls == []
    assert SweepSandbox.swept == []


def test_apple_container_sweep_skips_a_mac_without_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed preflight skips the sweep and reports ``None``, with no CLI call."""
    fake = _install_container(monkeypatch, _LISTED, available=False)

    assert sweep.stop_job_sandboxes("job-1", local_mode=True, docker_bin="docker") is None
    assert fake.calls == []


def test_orphan_cleanup_removes_job_vms_without_an_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A job VM with no owner label, as from an older build, is an orphan; a probe and a user VM stay."""
    fake = _install_container(monkeypatch, _LISTED)

    assert sweep.remove_orphan_container_sandboxes("/opt/container") == 2

    assert fake.removed() == ["job1-a", "job2-a"]


def _dead_pid() -> int:
    """Return the id of a process that ran and was reaped.

    Returns:
        A process id that no process holds, unless the OS reuses it at once.
    """
    child = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, check=True)
    return int(child.stdout)


def test_orphan_cleanup_keeps_the_vms_of_a_live_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """A VM whose owner process runs stays; a dead, missing or bad owner marks an orphan, which the cleanup removes."""
    job = {**_SKYNET, JOB_LABEL: "job-1"}
    listed = [
        _box("live-a", **job, **{OWNER_LABEL: str(os.getpid())}),
        # Pid 4 is the Windows system process.
        _box("other-user-a", **job, **{OWNER_LABEL: "4" if IS_WINDOWS else "1"}),
        _box("dead-a", **job, **{OWNER_LABEL: str(_dead_pid())}),
        _box("old-build-a", **job),
        _box("bad-owner-a", **job, **{OWNER_LABEL: "not-a-pid"}),
        _box("huge-owner-a", **job, **{OWNER_LABEL: "9" * 30}),
    ]
    fake = _install_container(monkeypatch, listed)

    assert sweep.remove_orphan_container_sandboxes("/opt/container") == 4

    assert fake.removed() == ["dead-a", "old-build-a", "bad-owner-a", "huge-owner-a"]
    assert ["network", "delete", "dead-a-net"] in [args for _, args in fake.calls]


def test_orphan_cleanup_sends_no_signal_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows the owner check opens the process, because ``os.kill(pid, 0)`` sends Ctrl+C there."""
    signals: list[tuple[int, int]] = []
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 7,
        WaitForSingleObject=lambda *_: command_groups._WAIT_TIMEOUT,
        CloseHandle=lambda _: 1,
    )
    monkeypatch.setattr(command_groups, "IS_WINDOWS", True)
    monkeypatch.setattr(command_groups, "_kernel32", kernel32)
    monkeypatch.setattr(os, "kill", lambda pid, number: signals.append((pid, number)))
    fake = _install_container(monkeypatch, [_box("live-a", **_SKYNET, **{JOB_LABEL: "job-1", OWNER_LABEL: "4321"})])

    assert sweep.remove_orphan_container_sandboxes("/opt/container") == 0

    assert fake.removed() == []
    assert signals == []


def test_orphan_cleanup_skips_a_mac_without_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed preflight skips the cleanup with no CLI call."""
    fake = _install_container(monkeypatch, _LISTED, available=False)

    assert sweep.remove_orphan_container_sandboxes("/opt/container") == 0
    assert fake.calls == []


def test_production_never_loads_the_apple_container_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production refuses the dev-only Apple container provider, so neither call reaches the CLI."""
    fake = _install_container(monkeypatch, _LISTED)
    monkeypatch.setattr(factory.settings, "app_environment", "production")

    assert sweep.stop_job_sandboxes("job-1", local_mode=True, docker_bin="docker") is None
    assert sweep.remove_orphan_container_sandboxes("/opt/container") == 0
    assert fake.calls == []


@pytest.mark.parametrize("provider", ["docker", "apple_container"])
def test_first_local_worker_runs_the_cleanup_of_its_provider(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    """The first local worker clears the orphans of its provider; a restarted worker clears only Docker networks."""
    events: list[str] = []

    class _Worker:
        """Stand in for the worker and report dead threads, so the next call restarts it."""

        def __init__(self, **kwargs: object) -> None:
            """Accept the worker's settings."""

        def start(self) -> None:
            """Record the start."""
            events.append("start")

        def threads_alive(self) -> bool:
            """Report the threads as dead.

            Returns:
                Always ``False``.
            """
            return False

    monkeypatch.setattr(engine, "BackgroundWorker", _Worker)
    monkeypatch.setattr(engine, "_worker", None)
    monkeypatch.setattr(engine.settings, "local_mode", True)
    monkeypatch.setattr(engine.settings, "local_sandbox_provider", provider)
    monkeypatch.setattr(engine.settings, "container_bin", "/opt/container")
    monkeypatch.setattr(engine, "remove_idle_sandbox_networks", lambda docker_bin: events.append("networks") or 0)
    monkeypatch.setattr(engine, "remove_orphan_docker_sandboxes", lambda docker_bin: events.append("orphans") or 0)
    monkeypatch.setattr(
        engine, "remove_orphan_container_sandboxes", lambda container_bin: events.append(container_bin) or 0
    )

    engine.get_worker(job_store=None)  # ty: ignore[invalid-argument-type]
    engine.get_worker(job_store=None)  # ty: ignore[invalid-argument-type]

    if provider == "docker":
        assert events == ["orphans", "networks", "start", "networks", "start"]
    else:
        assert events == ["/opt/container", "start", "start"]


@pytest.fixture
def windows_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """Make this process a Windows backend with its own state folder, and release its lock at the end.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        tmp_path: The state folder.

    Yields:
        The state folder.
    """
    monkeypatch.setattr(docker_provider, "IS_WINDOWS", True)
    monkeypatch.setattr(docker_provider.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(sweep, "_owner_lock", None)
    yield tmp_path
    if sweep._owner_lock is not None:
        sweep._owner_lock.close()


def test_a_docker_box_names_its_backend_only_on_windows(monkeypatch: pytest.MonkeyPatch, windows_backend: Path) -> None:
    """A box carries the backend's owner label on Windows, a tag cannot replace it, and a Mac box has none."""
    spec = SandboxSpec(
        name="box", lifetime_seconds=60, network_disabled=True, tags={docker_provider.OWNER_LABEL: "other"}
    )

    labels = DockerEnvironment(spec, image="img")._labels
    assert labels[docker_provider.OWNER_LABEL] == DockerEnvironment.backend_owner()

    monkeypatch.setattr(docker_provider.settings, "local_state_dir", str(windows_backend / "other"))
    assert DockerEnvironment.backend_owner() != labels[docker_provider.OWNER_LABEL]

    monkeypatch.setattr(docker_provider, "IS_WINDOWS", False)
    assert DockerEnvironment.backend_owner() is None
    assert docker_provider.OWNER_LABEL not in DockerEnvironment(spec, image="img")._labels


@pytest.mark.windows
def test_docker_orphan_cleanup_removes_only_the_job_boxes_of_this_backend(
    monkeypatch: pytest.MonkeyPatch, windows_backend: Path
) -> None:
    """The cleanup asks for job boxes with this backend's label, removes them, then their networks."""
    fake = _install_docker(
        monkeypatch,
        {"ps": _CliResult(0, b"box1 \nproxy1 egress\n", b""), "network ls": _CliResult(0, b"net1\n", b"")},
    )

    assert sweep.remove_orphan_docker_sandboxes("/opt/docker") == 1

    args = [call for _, call in fake.calls]
    owner = f"label={docker_provider.OWNER_LABEL}={DockerEnvironment.backend_owner()}"
    for call in (args[0], args[-2]):
        assert [call[i + 1] for i, arg in enumerate(call) if arg == "--filter"] == [owner, f"label={DOCKER_JOB_LABEL}"]
    assert args[1:-2] == [["rm", "-f", "box1"], ["rm", "-f", "proxy1"]]
    assert args[-1] == ["network", "rm", "net1"]


@pytest.mark.windows
def test_docker_orphan_cleanup_keeps_the_boxes_of_a_live_backend(
    monkeypatch: pytest.MonkeyPatch, windows_backend: Path
) -> None:
    """The cleanup does nothing while another process holds the state folder, and works after a kill of it."""
    fake = _install_docker(monkeypatch, {"ps": _CliResult(0, b"box1 \n", b"")})
    code = (
        "import sys\nfrom core.platform_compat import lock_file\n"
        "handle = open(sys.argv[1], 'ab')\nlock_file(handle)\nprint('held', flush=True)\nsys.stdin.read()\n"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", code, str(windows_backend / "sandbox-owner.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=Path(sweep.__file__).parents[2],
    )
    try:
        assert other.stdout is not None
        assert other.stdout.readline().strip() == b"held"
        assert sweep.remove_orphan_docker_sandboxes("docker") == 0
        assert fake.calls == []
    finally:
        other.kill()
        other.communicate()

    assert sweep.remove_orphan_docker_sandboxes("docker") == 1


def test_docker_orphan_cleanup_does_nothing_off_windows(monkeypatch: pytest.MonkeyPatch, windows_backend: Path) -> None:
    """A Mac or Linux backend starts no Docker command and writes no lock file."""
    fake = _install_docker(monkeypatch, {})
    monkeypatch.setattr(docker_provider, "IS_WINDOWS", False)

    assert sweep.remove_orphan_docker_sandboxes("docker") == 0

    assert fake.calls == []
    assert list(windows_backend.iterdir()) == []


def test_docker_orphan_cleanup_lets_the_worker_start_without_docker(windows_backend: Path) -> None:
    """A computer with no Docker program gives no error."""
    assert sweep.remove_orphan_docker_sandboxes(str(windows_backend / "no-docker")) == 0
