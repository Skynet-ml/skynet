"""Tests for the async Apple container sandbox provider.

A fake ``container`` script replaces the real CLI. It keeps each container
as a JSON record and a directory in ``tmp_path``, and runs ``container exec``
commands on this machine inside that directory. No test starts a VM.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import shutil
import stat
import sys
import textwrap
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from core.sandbox import factory
from core.sandbox.capabilities import NetworkMode, SandboxSpecError
from core.sandbox.environment import JOB_TAG, SandboxEnvironment
from core.sandbox.errors import SandboxFatalError, SandboxInfraError, StartTimeoutError
from core.sandbox.factory import PROVIDERS, ProductionNotAllowedError, create_environment, load_provider
from core.sandbox.providers import apple_container as apple_provider
from core.sandbox.providers.apple_container import (
    DEFAULT_CONTAINER_BIN,
    AppleContainerEnvironment,
    _cli,
    _container_name,
    _job_label,
    _listed_containers,
    _run_to_end,
)
from core.sandbox.resources import HostMount, ResourceMode, ResourceRequest, SandboxSpec
from core.sandbox.tests.test_environment import SandboxEnvironmentContract
from core.storage.models import Base
from core.storage.run_call_store import PostgresRunCallStore
from core.worker.scoped_relay import CallRecorder

IMAGE = "docker.io/library/python:3.12-slim"
MOUNT_ARGS = [
    "--tmpfs",
    "/workspace:rw,exec,nosuid,mode=1777,size=4g",
    "--tmpfs",
    "/tmp:rw,exec,nosuid,mode=1777,size=1g",
    "--tmpfs",
    "/etc/codex:rw,noexec,nosuid,mode=0755,size=1m",
    "--tmpfs",
    "/run/skynet-exec:rw,noexec,nosuid,mode=1733,size=1m",
    "--workdir",
    "/workspace",
]
STATE_ENV = "SKYNET_FAKE_CONTAINER_STATE"

FAKE_CONTAINER = textwrap.dedent(
    """
    import json, os, sys, time
    from pathlib import Path

    state = Path(os.environ["SKYNET_FAKE_CONTAINER_STATE"])
    boxes = state / "containers"
    boxes.mkdir(parents=True, exist_ok=True)
    args = sys.argv[1:]
    with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
        log.write(json.dumps(args) + "\\n")
    verb = args[0] if args else ""

    def fail(name):
        path = state / name
        if path.exists():
            sys.stderr.write(path.read_text())
            sys.exit(1)

    def missing(name):
        if not (boxes / f"{name}.json").exists():
            sys.stderr.write(f"Error: notFound: container {name} not found\\n")
            sys.exit(1)

    if verb == "system" and args[1:2] == ["status"]:
        fail("status_fail")
        print("apiserver is running")
    elif verb == "image" and args[1:2] == ["pull"]:
        fail("pull_error")
        if (state / "pull_hang").exists():
            time.sleep(30)
        print(args[-1])
    elif verb == "run":
        fail("run_error")
        late = state / "run_late"
        if late.exists():
            # Model the client and API server split: the client hangs until
            # it is killed, and the server creates the container later.
            if os.fork():
                time.sleep(30)
                sys.exit(0)
            os.setsid()
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
            delay = late.read_text()
            if delay == "never":
                sys.exit(0)
            time.sleep(float(delay))
        name = args[args.index("--name") + 1]
        labels = {}
        for index, arg in enumerate(args):
            if arg == "--label":
                key, value = args[index + 1].split("=", 1)
                labels[key] = value
        record = {"configuration": {"id": name, "labels": labels}, "status": "running", "args": args}
        (boxes / f"{name}.json").write_text(json.dumps(record))
        (state / "root" / name / "tmp").mkdir(parents=True, exist_ok=True)
        (state / "root" / name / "run" / "skynet-exec").mkdir(parents=True, exist_ok=True)
        print(name)
    elif verb == "list":
        print(json.dumps([json.loads(path.read_text()) for path in sorted(boxes.glob("*.json"))]))
    elif verb == "stop":
        missing(args[-1])
        print(args[-1])
    elif verb == "delete":
        fail("delete_fail")
        missing(args[-1])
        (boxes / f"{args[-1]}.json").unlink()
        print(args[-1])
    elif verb == "network":
        networks = state / "networks"
        networks.mkdir(exist_ok=True)
        name = args[-1]
        if args[1] == "create":
            fail("network_create_error")
            late = state / "network_create_late"
            if late.exists():
                # As for run: the client hangs, the server creates the network later.
                if os.fork():
                    time.sleep(30)
                    sys.exit(0)
                os.setsid()
                devnull = os.open(os.devnull, os.O_RDWR)
                for fd in (0, 1, 2):
                    os.dup2(devnull, fd)
                time.sleep(float(late.read_text()))
            (networks / f"{name}.json").write_text(json.dumps(args))
            print(name)
        elif args[1] == "inspect":
            if not (networks / f"{name}.json").exists():
                sys.stderr.write(f"Error: notFound: network {name} not found\\n")
                sys.exit(1)
            gateway = state / "gateway"
            address = gateway.read_text() if gateway.exists() else "127.0.0.1"
            subnet = state / "subnet"
            cidr = subnet.read_text() if subnet.exists() else "127.0.0.0/8"
            print(json.dumps([{"id": name, "status": {"ipv4Gateway": address, "ipv4Subnet": cidr}}]))
        elif args[1] == "delete":
            if not (networks / f"{name}.json").exists():
                sys.stderr.write(f"Error: notFound: network {name} not found\\n")
                sys.exit(1)
            (networks / f"{name}.json").unlink()
            print(name)
    elif verb == "exec":
        rest = args[1:]
        while rest and rest[0].startswith("--"):
            rest = rest[2:] if rest[0] == "--user" else rest[1:]
        name, command = rest[0], rest[1:]
        missing(name)
        fail("exec_error")
        root = state / "root" / name
        os.chdir(root)
        env = {"PATH": os.environ["PATH"], "TMPDIR": str(root / "tmp")}
        # The host cannot write /run; map the exec state mount into this
        # container's root, as the VM's tmpfs does.
        command = [arg.replace("/run/skynet-exec", str(root / "run" / "skynet-exec")) for arg in command]
        os.execvpe(command[0], command, env)
    else:
        sys.stderr.write(f"fake container: unknown call {args}\\n")
        sys.exit(2)
    """
)


@pytest.fixture
def container_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``container`` and point the provider at it.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Sets the class defaults, the host platform and the fake's state directory.

    Returns:
        The fake's state directory.
    """
    state = tmp_path / "container-state"
    state.mkdir()
    container_bin = tmp_path / "container"
    container_bin.write_text(f"#!{sys.executable}\n{FAKE_CONTAINER}")
    container_bin.chmod(container_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv(STATE_ENV, str(state))
    monkeypatch.setattr(AppleContainerEnvironment, "default_container_bin", str(container_bin))
    monkeypatch.setattr(AppleContainerEnvironment, "poll_seconds", 0.0)
    monkeypatch.setattr(apple_provider.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple_provider.platform, "machine", lambda: "arm64")
    return state


def _calls(state: Path) -> list[list[str]]:
    """Read every ``container`` call that the fake logged.

    Args:
        state: The fake's state directory.

    Returns:
        The argument lists, in order.
    """
    path = state / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _verbs(state: Path) -> list[str]:
    """Return the verb of every logged ``container`` call.

    Args:
        state: The fake's state directory.

    Returns:
        The verbs, in order.
    """
    return [call[0] for call in _calls(state)]


def _spec(**overrides: Any) -> SandboxSpec:
    """Return a small deny-all spec with an image.

    Args:
        **overrides: Spec fields to replace.

    Returns:
        The spec.
    """
    fields: dict[str, Any] = {
        "lifetime_seconds": 300,
        "resources": ResourceRequest(cpus=1),
        "image": IMAGE,
        "network_disabled": True,
    }
    return SandboxSpec(**{**fields, **overrides})


def _run_args(state: Path) -> list[str]:
    """Return the arguments of the one ``container run`` call.

    Args:
        state: The fake's state directory.

    Returns:
        The ``run`` arguments.
    """
    runs = [call for call in _calls(state) if call[0] == "run"]
    assert len(runs) == 1
    return runs[0]


@pytest.mark.usefixtures("container_state")
class TestAppleContainerEnvironmentContract(SandboxEnvironmentContract):
    """Run the provider contract against the fake ``container``."""

    provider_cls = AppleContainerEnvironment

    def make_spec(self, **overrides: Any) -> SandboxSpec:
        """Return the contract spec with the test image and no network.

        Args:
            **overrides: Spec fields to replace.

        Returns:
            The spec.
        """
        return super().make_spec(**{"image": IMAGE, "network_disabled": True, **overrides})

    async def test_upload_then_download_round_trips(self, sandbox: SandboxEnvironment) -> None:
        """Read back the exact text, through a path relative to the container's cwd.

        The fake runs on this machine, so ``/tmp`` would be the host's ``/tmp``.
        """
        await sandbox.upload_files({"contract/a.txt": "alpha\r\nבטא\n"})
        assert await sandbox.download_file("contract/a.txt") == "alpha\r\nבטא\n"
        assert (await sandbox.exec("cat contract/a.txt")).stdout == "alpha\r\nבטא\n"

    async def test_download_missing_file_returns_none(self, sandbox: SandboxEnvironment) -> None:
        """Return None for a relative path that does not exist."""
        assert await sandbox.download_file("contract/missing.txt") is None


def test_factory_registers_apple_container_for_development_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register the provider with no extra and refuse it in production."""
    monkeypatch.setattr(factory.settings, "app_environment", "")
    entry = PROVIDERS["apple_container"]
    assert (entry.module, entry.cls, entry.extra, entry.production_allowed) == (
        "core.sandbox.providers.apple_container",
        "AppleContainerEnvironment",
        None,
        False,
    )
    assert load_provider("apple_container") is AppleContainerEnvironment
    monkeypatch.setattr(factory.settings, "app_environment", "production")
    with pytest.raises(ProductionNotAllowedError):
        load_provider("apple_container")


def test_factory_creates_the_provider_with_its_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass provider kwargs through ``create_environment``."""
    monkeypatch.setattr(factory.settings, "app_environment", "")
    env = create_environment("apple_container", _spec(image=None), image=IMAGE, container_bin="/opt/container")
    assert isinstance(env, AppleContainerEnvironment)
    assert env._image == IMAGE
    assert env._bin == "/opt/container"


def test_preflight_passes_when_the_service_runs(container_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run ``container system status`` through the factory and return when it succeeds."""
    monkeypatch.setattr(factory.settings, "app_environment", "")
    factory.preflight("apple_container")
    assert _calls(container_state) == [["system", "status"]]


def test_preflight_fails_when_the_service_is_stopped(container_state: Path) -> None:
    """Raise SandboxFatalError when ``container system status`` fails."""
    (container_state / "status_fail").write_text("Error: apiserver is not running\n")
    with pytest.raises(SandboxFatalError, match="container system start"):
        AppleContainerEnvironment.preflight()


def test_preflight_uses_the_given_cli(container_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the CLI that the caller names, for example the Mac app's bundled copy."""
    monkeypatch.setattr(factory.settings, "app_environment", "")
    bundled = AppleContainerEnvironment.default_container_bin
    monkeypatch.setattr(AppleContainerEnvironment, "default_container_bin", str(container_state / "no-container"))
    factory.preflight("apple_container", container_bin=bundled)
    assert _calls(container_state) == [["system", "status"]]
    with pytest.raises(SandboxFatalError, match="no-bundled-container"):
        AppleContainerEnvironment.preflight(str(container_state / "no-bundled-container"))


def test_preflight_fails_when_the_cli_is_missing(container_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise SandboxFatalError when no ``container`` is on PATH."""
    monkeypatch.setattr(AppleContainerEnvironment, "default_container_bin", str(container_state / "no-container"))
    with pytest.raises(SandboxFatalError, match="needs the container CLI"):
        AppleContainerEnvironment.preflight()


@pytest.mark.parametrize(("system", "machine"), [("Darwin", "x86_64"), ("Linux", "arm64"), ("Linux", "x86_64")])
def test_preflight_fails_off_apple_silicon(
    container_state: Path, monkeypatch: pytest.MonkeyPatch, system: str, machine: str
) -> None:
    """Raise SandboxFatalError on any host that is not macOS on arm64, before any CLI call."""
    monkeypatch.setattr(apple_provider.platform, "system", lambda: system)
    monkeypatch.setattr(apple_provider.platform, "machine", lambda: machine)
    with pytest.raises(SandboxFatalError, match="Apple silicon"):
        AppleContainerEnvironment.preflight()
    assert _calls(container_state) == []


def test_an_image_is_required() -> None:
    """Refuse a sandbox with no image: the provider builds none."""
    with pytest.raises(SandboxSpecError, match="needs an image"):
        AppleContainerEnvironment(_spec(image=None))


def test_open_egress_is_refused() -> None:
    """Refuse a spec that asks for open egress: the provider cannot restrict it (SKY-878)."""
    with pytest.raises(SandboxSpecError):
        AppleContainerEnvironment(_spec(network_disabled=False))


def test_the_provider_has_only_the_modes_it_enforces() -> None:
    """Offer deny-all and allowlist, never open egress (SKY-878)."""
    assert AppleContainerEnvironment.capabilities.network_modes == frozenset(
        {NetworkMode.DENY_ALL, NetworkMode.ALLOWLIST}
    )


def test_the_spec_image_wins_over_the_provider_image() -> None:
    """Use the spec's image when both name one."""
    assert AppleContainerEnvironment(_spec(), image="other:1")._image == IMAGE


async def test_run_bounds_the_container_and_carries_the_job_label(container_state: Path) -> None:
    """Start a detached container with the job and owner labels, the image and an idle process bounded by the lifetime."""
    spec = _spec(lifetime_seconds=90.2, tags={JOB_TAG: "job-1"}, name="My Task")
    async with AppleContainerEnvironment(spec) as env:
        name = env.container_name
    args = _run_args(container_state)
    assert name is not None
    assert name.startswith("my-task-")
    assert args[:4] == ["run", "--detach", "--name", name]
    assert args[4:6] == ["--label", "skynet=sandbox"]
    assert args[6:8] == ["--label", "skynet.job=job-1"]
    assert args[8:10] == ["--label", f"skynet.owner={os.getpid()}"]
    assert args[10:13] == ["--network", "none", "--no-dns"]
    image_at = args.index(IMAGE)
    assert args[image_at + 1 : image_at + 3] == ["sh", "-c"]
    assert args[-1] == "91"
    assert _verbs(container_state)[-2:] == ["stop", "delete"]


async def test_a_named_desktop_copy_marks_its_vms(container_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Carry the app name with and without a job, so another desktop copy leaves the VM alone."""
    monkeypatch.setattr(factory.settings, "sandbox_app_name", "two")
    async with AppleContainerEnvironment(_spec(tags={JOB_TAG: "job-1"})):
        pass
    assert _run_args(container_state)[4:10] == [
        "--label", "skynet=sandbox", "--label", "skynet.app=two", "--label", "skynet.job=job-1",
    ]  # fmt: skip
    assert AppleContainerEnvironment(_spec())._labels() == {"skynet": "sandbox", "skynet.app": "two"}


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (ResourceMode.REQUEST, ["--cpus", "2", "--memory", "512M"]),
        (ResourceMode.AUTO, ["--cpus", "2", "--memory", "512M"]),
        (ResourceMode.LIMIT, ["--cpus", "2", "--memory", "512M"]),
        (ResourceMode.GUARANTEE, ["--cpus", "2", "--memory", "512M"]),
        (ResourceMode.IGNORE, ["--memory", "4096M"]),
    ],
)
def test_resources_follow_the_resource_mode(mode: ResourceMode, expected: list[str]) -> None:
    """Size the VM in every mode, keep the CLI's CPU count for IGNORE, and never pass a disk size."""
    spec = _spec(resources=ResourceRequest(cpus=2, memory_mb=512, disk_mb=1024, mode=mode))
    args = AppleContainerEnvironment(spec)._run_args("box-1")
    image_at = args.index(IMAGE)
    assert args[6:image_at] == ["--network", "none", "--no-dns", *expected, *MOUNT_ARGS]
    assert "1024" not in " ".join(args)


def test_host_mounts_become_virtiofs_binds_after_the_tmpfs_mounts() -> None:
    """Pass one ``-v host:guest`` for each spec mount, after the tmpfs mounts and before the image (SKY-1215)."""
    mounts = (HostMount("/Users/me/login copy", "/home/user"), HostMount("/Users/me/other", "/data"))
    args = AppleContainerEnvironment(_spec(mounts=mounts))._run_args("box-1")
    tail = args[args.index(MOUNT_ARGS[-3]) + 1 : args.index(IMAGE)]
    assert tail == ["-v", "/Users/me/login copy:/home/user", "-v", "/Users/me/other:/data", "--workdir", "/workspace"]
    assert AppleContainerEnvironment.capabilities.host_mounts is True


@pytest.mark.parametrize(
    "mount",
    [
        HostMount("relative/dir", "/home/user"),
        HostMount("/host", "home/user"),
        HostMount("/host:/etc", "/home/user"),
        HostMount("/host", "/home/user,readonly"),
        HostMount("/host\x00", "/home/user"),
        HostMount("/host", "/"),
        HostMount("/host", "/workspace"),
        HostMount("/host", "/tmp/x"),
        HostMount("/host", "/run"),
        HostMount("/host", "/home/../workspace"),
        HostMount("/host", "/home/.."),
        HostMount("/host", "//workspace"),
        HostMount("/host", "//tmp"),
    ],
)
def test_unsafe_host_mounts_are_refused(mount: HostMount) -> None:
    """Refuse a relative path, a path the ``-v`` value cannot carry, the root, and a clash with a tmpfs mount."""
    with pytest.raises(SandboxSpecError):
        AppleContainerEnvironment(_spec(mounts=(mount,)))


async def test_env_values_stay_off_the_command_line(container_state: Path) -> None:
    """Send spec and exec env values on stdin only."""
    async with AppleContainerEnvironment(_spec(env={"SPEC_SECRET": "spec-value-123"})) as env:
        result = await env.exec('printf "%s %s" "$SPEC_SECRET" "$EXEC_SECRET"', env={"EXEC_SECRET": "exec-value-456"})
    assert result.stdout == "spec-value-123 exec-value-456"
    logged = json.dumps(_calls(container_state))
    for value in ("spec-value-123", "exec-value-456"):
        assert value not in logged


async def test_exec_runs_in_the_cwd(container_state: Path) -> None:
    """Change into the working directory before the command runs."""
    async with AppleContainerEnvironment(_spec()) as env:
        await env.upload_files({"work dir/x.txt": "x"})
        result = await env.exec("cat x.txt", cwd="work dir")
    assert result.stdout == "x"


async def test_sudo_runs_the_command_as_root(container_state: Path) -> None:
    """Pass ``--user root`` only for a sudo command."""
    async with AppleContainerEnvironment(_spec()) as env:
        await env.exec("true", sudo=True)
        await env.exec("echo plain")
    commands = [call for call in _calls(container_state) if call[0] == "exec" and "--interactive" in call]
    assert commands[0][2:4] == ["--user", "root"]
    assert "--user" not in commands[1]


async def test_only_a_root_mailbox_file_is_written_as_root(
    container_state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Write into a folder that root made as root, and refuse a link that the box user put at its name."""
    monkeypatch.setattr(apple_provider, "_ROOT_MODEL_PREFIX", f"{tmp_path}/.app-root-model-")
    folder, link, elsewhere = (tmp_path / name for name in (".app-root-model-1", ".app-root-model-2", "elsewhere"))
    folder.mkdir()
    elsewhere.mkdir()
    link.symlink_to(elsewhere)
    async with AppleContainerEnvironment(_spec()) as env:
        await env.upload_files({f"{folder}/proxy.py": "x", f"{folder}/../a.txt": "y"})
        with pytest.raises(SandboxInfraError):
            await env.upload_files({f"{link}/proxy.py": "z"})
    writes = [call for call in _calls(container_state) if "skynet-write" in call]
    assert [call[2:4] == ["--user", "root"] for call in writes] == [True, False, True]
    assert (folder / "proxy.py").read_text() == "x"
    assert not (elsewhere / "proxy.py").exists()


async def test_exec_timeout_kills_the_command_and_reports_timed_out(container_state: Path) -> None:
    """Kill the command at its limit and return ``timed_out=True``."""
    async with AppleContainerEnvironment(_spec()) as env:
        started = time.monotonic()
        result = await env.exec("sleep 30", timeout_sec=1)
        elapsed = time.monotonic() - started
        assert result.timed_out
        assert result.exit_code == 124
        assert elapsed < 10
        plain = await env.exec("exit 124", timeout_sec=5)
        assert plain.exit_code == 124
        assert not plain.timed_out


async def test_exec_state_stays_off_the_workload_tmp(container_state: Path) -> None:
    """Keep the wrapper state in its own mount, so a full or locked /tmp still times out cleanly."""
    async with AppleContainerEnvironment(_spec()) as env:
        root = container_state / "root" / str(env.container_name)
        (root / "tmp").chmod(0o555)
        try:
            result = await env.exec("sleep 30", timeout_sec=1)
        finally:
            (root / "tmp").chmod(0o755)
        assert result.timed_out
        assert result.exit_code == 124
        assert list((root / "tmp").iterdir()) == []
    assert apple_provider.EXEC_STATE_DIR == "/run/skynet-exec"
    assert "/run/skynet-exec:rw,noexec,nosuid,mode=1733,size=1m" in apple_provider.TMPFS_MOUNTS
    assert 'state="/run/skynet-exec/$1"' in apple_provider._EXEC_WRAPPER


def _alive(pid: int) -> bool:
    """Say whether a process still runs.

    Args:
        pid: The process id.

    Returns:
        True while the process exists.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_cancelled_exec_kills_the_command(container_state: Path) -> None:
    """Kill the command's process group when the caller cancels the exec."""
    async with AppleContainerEnvironment(_spec()) as env:
        pid_file = container_state / "root" / str(env.container_name) / "pid"
        task = asyncio.create_task(env.exec("echo $$ > pid; exec sleep 30"))
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            await asyncio.sleep(0.05)
        pid = int(pid_file.read_text())
        assert _alive(pid)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(100):
            if not _alive(pid):
                break
            await asyncio.sleep(0.05)
        assert not _alive(pid)
        assert (await env.exec("echo still")).stdout.strip() == "still"


async def test_exec_before_start_raises(container_state: Path) -> None:
    """Refuse to run a command before start."""
    with pytest.raises(RuntimeError, match="not running"):
        await AppleContainerEnvironment(_spec()).exec("true")


async def test_upload_refuses_an_empty_path(container_state: Path) -> None:
    """Refuse an empty sandbox path."""
    async with AppleContainerEnvironment(_spec()) as env:
        with pytest.raises(SandboxSpecError):
            await env.upload_files({"": "x"})


@pytest.mark.parametrize(
    "stderr",
    [
        "Error: XPC connection error: Connection invalid\n",
        "Error: failed to connect to the apiserver. Ensure it is running with container system start\n",
    ],
)
async def test_a_stopped_service_is_fatal(container_state: Path, stderr: str) -> None:
    """Raise SandboxFatalError once, with no retry, when the system service is down."""
    (container_state / "run_error").write_text(stderr)
    with pytest.raises(SandboxFatalError, match="container system start"):
        async with AppleContainerEnvironment(_spec()):
            pass
    assert _verbs(container_state).count("run") == 1


async def test_start_pulls_the_image_with_a_long_deadline_before_run(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pull the image first, under the long pull deadline, so the run deadline covers only the boot."""
    deadlines: dict[str, float] = {}
    real_cli = apple_provider._cli

    async def spy(container_bin: str, args: list[str], **kwargs: Any) -> Any:
        """Record the deadline of each verb, then run the fake CLI."""
        deadlines.setdefault(args[0], kwargs.get("cli_seconds", apple_provider._CLI_TIMEOUT_SECONDS))
        return await real_cli(container_bin, args, **kwargs)

    monkeypatch.setattr(apple_provider, "_cli", spy)
    async with AppleContainerEnvironment(_spec()):
        pass
    calls = _calls(container_state)
    assert calls[0] == ["image", "pull", "--progress", "none", IMAGE]
    assert calls[1][0] == "run"
    assert deadlines["image"] == apple_provider._PULL_TIMEOUT_SECONDS
    assert deadlines["run"] == apple_provider._CLI_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "image",
    ["skynet-local-sandbox:0.4.1", "skynet-local-sandbox@sha256:" + "a" * 64],
)
async def test_the_mac_app_image_boots_with_no_pull(container_state: Path, image: str) -> None:
    """Boot the Mac app's loaded image with no pull: no registry holds it (SKY-877)."""
    async with AppleContainerEnvironment(_spec(image=image)):
        pass
    calls = _calls(container_state)
    assert "image" not in _verbs(container_state)
    assert calls[0][0] == "run"
    assert image in calls[0]


@pytest.mark.parametrize(("cpus", "memory"), [(1, "2048M"), (2, "4096M"), (4, "8192M")])
def test_memory_defaults_to_two_gib_for_each_cpu(cpus: int, memory: str) -> None:
    """Give the VM 2 GiB for each CPU when the spec asks for no memory, as Docker does."""
    spec = _spec(resources=ResourceRequest(cpus=cpus, mode=ResourceMode.REQUEST))
    args = AppleContainerEnvironment(spec)._run_args("box-1")
    assert args[args.index("--memory") + 1] == memory


async def test_run_mounts_the_harness_paths_and_works_in_the_workspace(container_state: Path) -> None:
    """Mount the same sized tmpfs paths as the Docker box and start in /workspace."""
    async with AppleContainerEnvironment(_spec()):
        pass
    args = _run_args(container_state)
    image_at = args.index(IMAGE)
    assert args[image_at - len(MOUNT_ARGS) : image_at] == MOUNT_ARGS


async def test_a_failed_pull_raises_before_any_run(container_state: Path) -> None:
    """Raise SandboxInfraError for a failed pull and create no container."""
    (container_state / "pull_error").write_text("Error: failed to pull image: manifest unknown\n")
    with pytest.raises(SandboxInfraError, match="could not pull the image"):
        async with AppleContainerEnvironment(_spec()):
            pass
    assert _verbs(container_state) == ["image"]


async def test_a_container_that_a_killed_run_creates_late_is_removed(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Remove the container that the server creates after the run client was killed at its deadline."""
    (container_state / "run_late").write_text("1.5")
    real_cli = apple_provider._cli

    async def short_run(container_bin: str, args: list[str], **kwargs: Any) -> Any:
        """Give ``run`` a 0.5 s deadline and leave every other call alone."""
        if args[0] == "run":
            kwargs["cli_seconds"] = 0.5
        return await real_cli(container_bin, args, **kwargs)

    monkeypatch.setattr(apple_provider, "_cli", short_run)
    monkeypatch.setattr(AppleContainerEnvironment, "late_run_seconds", 10.0)
    monkeypatch.setattr(apple_provider, "_LATE_POLL_SECONDS", 0.1)
    with pytest.raises(SandboxInfraError, match="did not finish"):
        async with AppleContainerEnvironment(_spec()):
            pass
    verbs = _verbs(container_state)
    assert "list" in verbs[verbs.index("run") :]
    assert list((container_state / "containers").glob("*.json")) == []


async def test_a_killed_run_gives_up_when_no_container_appears(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop the late-container search after ``late_run_seconds`` when the server creates nothing."""
    (container_state / "run_late").write_text("never")
    real_cli = apple_provider._cli

    async def short_run(container_bin: str, args: list[str], **kwargs: Any) -> Any:
        """Give ``run`` a 0.5 s deadline and leave every other call alone."""
        if args[0] == "run":
            kwargs["cli_seconds"] = 0.5
        return await real_cli(container_bin, args, **kwargs)

    monkeypatch.setattr(apple_provider, "_cli", short_run)
    # A loaded CI runner can spend more than 0.3 s on one fake ``list`` call,
    # so the window must hold at least two calls (SKY-1134).
    monkeypatch.setattr(AppleContainerEnvironment, "late_run_seconds", 2.0)
    monkeypatch.setattr(apple_provider, "_LATE_POLL_SECONDS", 0.1)
    started = time.monotonic()
    with pytest.raises(SandboxInfraError, match="did not finish"):
        async with AppleContainerEnvironment(_spec()):
            pass
    assert time.monotonic() - started < 10
    assert _verbs(container_state).count("list") >= 2


async def test_a_cancel_during_the_pull_kills_it_at_once(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End a cancelled start at once when the pull hangs, not at the pull deadline."""
    (container_state / "pull_hang").touch()
    monkeypatch.setattr(apple_provider, "_PULL_TIMEOUT_SECONDS", 6.0)
    task = asyncio.create_task(AppleContainerEnvironment(_spec()).start())
    for _ in range(200):
        if "image" in _verbs(container_state):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 2
    assert "run" not in _verbs(container_state)


def _short_run(monkeypatch: pytest.MonkeyPatch, run_seconds: float) -> None:
    """Give ``run`` a short deadline and a fast late-container search.

    Args:
        monkeypatch: Replaces the provider's ``_cli`` and the search timing.
        run_seconds: The ``run`` deadline.
    """
    real_cli = apple_provider._cli

    async def short_run(container_bin: str, args: list[str], **kwargs: Any) -> Any:
        """Give ``run`` the short deadline and leave every other call alone."""
        if args[0] == "run":
            kwargs["cli_seconds"] = run_seconds
        return await real_cli(container_bin, args, **kwargs)

    monkeypatch.setattr(apple_provider, "_cli", short_run)
    monkeypatch.setattr(AppleContainerEnvironment, "late_run_seconds", 10.0)
    monkeypatch.setattr(apple_provider, "_LATE_POLL_SECONDS", 0.1)


async def _open_and_close(env: AppleContainerEnvironment) -> None:
    """Start and stop the sandbox through ``async with``.

    Args:
        env: The sandbox.
    """
    async with env:
        pass


async def test_a_cancel_during_a_run_that_hits_its_deadline_removes_the_late_container(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Search for the late container after a cancel, when the run client then ran past its deadline."""
    (container_state / "run_late").write_text("2.0")
    _short_run(monkeypatch, 0.8)
    task = asyncio.create_task(_open_and_close(AppleContainerEnvironment(_spec())))
    for _ in range(200):
        if "run" in _verbs(container_state):
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The fake server creates the container 2 s after the run; wait past it.
    await asyncio.sleep(2.5)
    verbs = _verbs(container_state)
    assert "list" in verbs[verbs.index("run") :]
    assert list((container_state / "containers").glob("*.json")) == []


async def test_repeat_cancels_during_the_late_container_search_do_not_stop_it(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finish the late-container search when cancels arrive during it, then raise the cancel."""
    (container_state / "run_late").write_text("2.0")
    _short_run(monkeypatch, 0.5)
    task = asyncio.create_task(_open_and_close(AppleContainerEnvironment(_spec())))
    for _ in range(200):
        if "list" in _verbs(container_state):
            break
        await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The fake server creates the container 2 s after the run; wait past it.
    await asyncio.sleep(2.5)
    assert list((container_state / "containers").glob("*.json")) == []


async def test_other_run_failures_are_infra_errors_without_a_retry(container_state: Path) -> None:
    """Raise SandboxInfraError for a refusal that is not about the service, after one run."""
    (container_state / "run_error").write_text("Error: failed to pull image: manifest unknown\n")
    with pytest.raises(SandboxInfraError, match="manifest unknown"):
        async with AppleContainerEnvironment(_spec()):
            pass
    verbs = _verbs(container_state)
    assert verbs.count("run") == 1
    assert verbs[-1] == "delete"


async def test_a_container_that_never_answers_times_out(container_state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise StartTimeoutError when no command runs in time, then remove the container."""
    monkeypatch.setattr(AppleContainerEnvironment, "ready_seconds", 0.2)
    monkeypatch.setattr(AppleContainerEnvironment, "poll_seconds", 0.05)
    (container_state / "exec_error").write_text("Error: container is not running\n")
    with pytest.raises(StartTimeoutError):
        async with AppleContainerEnvironment(_spec()):
            pass
    verbs = _verbs(container_state)
    assert verbs.count("run") == 1
    assert verbs[-2:] == ["stop", "delete"]


async def test_start_twice_raises(container_state: Path) -> None:
    """Refuse a second start of the same sandbox."""
    async with AppleContainerEnvironment(_spec()) as env:
        with pytest.raises(RuntimeError, match="already started"):
            await env.start()


async def test_stop_deletes_once_and_logs_a_failure(container_state: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Delete the container once; log a failed delete and do not raise."""
    env = AppleContainerEnvironment(_spec())
    await env.start()
    (container_state / "delete_fail").write_text("Error: connection refused\n")
    await env.stop()
    await env.stop()
    assert _verbs(container_state).count("delete") == 1
    assert "connection refused" in caplog.text


async def test_stop_of_a_gone_container_succeeds(container_state: Path) -> None:
    """Treat a container that is already gone as removed."""
    assert await apple_provider._remove_container(AppleContainerEnvironment.default_container_bin, "never-existed")


async def test_stop_job_sandboxes_continues_after_a_failure(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Count only the confirmed removals, try every container of the job, and skip other containers."""
    job_id = f"job-{uuid.uuid4().hex}"
    envs = [AppleContainerEnvironment(_spec(tags={JOB_TAG: job_id})) for _ in range(3)]
    other = AppleContainerEnvironment(_spec(tags={JOB_TAG: "other-job"}))
    for env in [*envs, other]:
        await env.start()
    failing = envs[0].container_name
    real_remove = apple_provider._remove_container

    async def flaky_remove(container_bin: str, name: str) -> bool:
        """Fail the removal of the first container only."""
        if name == failing:
            return False
        return await real_remove(container_bin, name)

    monkeypatch.setattr(apple_provider, "_remove_container", flaky_remove)
    assert await AppleContainerEnvironment.stop_job_sandboxes(job_id) == 2
    assert _verbs(container_state).count("delete") == 2
    remaining = {path.stem for path in (container_state / "containers").glob("*.json")}
    assert remaining == {failing, other.container_name}
    monkeypatch.undo()
    for env in [*envs, other]:
        await env.stop()


async def test_stop_job_sandboxes_logs_a_failed_list(container_state: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Return 0 and log when the CLI cannot list the containers."""
    missing = str(container_state / "no-container")
    assert await AppleContainerEnvironment.stop_job_sandboxes("j", container_bin=missing) == 0
    assert "Could not list" in caplog.text


def test_listed_containers_read_both_snapshot_shapes() -> None:
    """Read the id and labels at the top level or under ``configuration``, and skip bad rows."""
    payload = json.dumps(
        [
            {"configuration": {"id": "a", "labels": {"skynet": "sandbox"}}},
            {"id": "b", "labels": {}},
            {"configuration": {"id": "c"}},
            "junk",
        ]
    ).encode()
    assert _listed_containers(payload) == [("a", {"skynet": "sandbox"}), ("b", {})]
    with pytest.raises(TypeError):
        _listed_containers(b'{"not": "a list"}')
    with pytest.raises(ValueError):
        _listed_containers(b"not json")


def test_container_names_are_safe() -> None:
    """Turn any stem into a short ``[a-z0-9-]`` name with a random suffix."""
    name = _container_name("Hello_World!!" + "x" * 80)
    assert name.startswith("hello-world-")
    assert len(name) <= 59
    assert all(char in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in name)
    assert _container_name(None).startswith("skynet-")
    assert _container_name("***").startswith("skynet-")
    assert _container_name("a") != _container_name("a")


def test_job_labels_are_plain_tokens() -> None:
    """Keep a plain job id, and hash one that a label argument should not carry."""
    assert _job_label("job-1") == "job-1"
    hashed = _job_label("job/with spaces")
    assert hashed.startswith("sha256-")
    assert len(hashed) == 63
    assert _job_label("x" * 64) != _job_label("x" * 65)
    assert _job_label("job/with spaces") == hashed


async def test_run_to_end_logs_a_cleanup_error_that_a_cancel_replaces(caplog: pytest.LogCaptureFixture) -> None:
    """Log the cleanup error and raise the cancel when both happen."""

    async def _failing_cleanup() -> None:
        """Fail after a short wait, so the cancel lands first.

        Raises:
            OSError: Always.
        """
        await asyncio.sleep(0.1)
        raise OSError("cleanup failed")

    task = asyncio.create_task(_run_to_end(_failing_cleanup()))
    await asyncio.sleep(0.02)
    task.cancel()
    with caplog.at_level(logging.WARNING, logger=apple_provider.__name__), pytest.raises(asyncio.CancelledError):
        await task
    assert "cleanup failed during a cancel: OSError" in caplog.text


async def test_cli_raises_the_first_of_two_cancels() -> None:
    """Wait for the CLI through two cancels, then raise the first cancel."""
    seen: list[tuple[object, ...]] = []

    async def _call() -> None:
        """Run a short CLI and record the cancel that it raises.

        Raises:
            asyncio.CancelledError: The cancel from ``_cli``.
        """
        try:
            await _cli(sys.executable, ["-c", "import time; time.sleep(0.4)"])
        except asyncio.CancelledError as error:
            seen.append(error.args)
            raise

    task = asyncio.create_task(_call())
    await asyncio.sleep(0.1)
    task.cancel("first")
    await asyncio.sleep(0.05)
    task.cancel("second")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == [("first",)]


PROXY_PROBE = (
    "import http.client, os, urllib.parse\n"
    "proxy = urllib.parse.urlparse(os.environ['HTTPS_PROXY'])\n"
    "connection = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=10)\n"
    "connection.request('CONNECT', 'example.org:443')\n"
    "print(connection.getresponse().status)\n"
)


def _allowlist_spec(**overrides: Any) -> SandboxSpec:
    """Return a spec that may reach ``pypi.org`` only.

    Args:
        **overrides: Spec fields to replace.

    Returns:
        The spec.
    """
    return _spec(**{"network_disabled": False, "allowed_hosts": ("pypi.org",), "tags": {JOB_TAG: "job-1"}, **overrides})


def _network_calls(state: Path) -> list[list[str]]:
    """Return every logged ``container network`` call.

    Args:
        state: The fake's state directory.

    Returns:
        The argument lists, in order.
    """
    return [call for call in _calls(state) if call[0] == "network"]


def _networks_left(state: Path) -> list[str]:
    """Return the networks that the fake still holds.

    Args:
        state: The fake's state directory.

    Returns:
        The file names of the network records.
    """
    networks = state / "networks"
    return sorted(path.name for path in networks.glob("*.json")) if networks.exists() else []


async def test_a_deny_all_box_has_no_network_attachment(container_state: Path) -> None:
    """Run a deny-all box with ``--network none --no-dns`` and create no network (SKY-878)."""
    async with AppleContainerEnvironment(_spec()) as env:
        assert env.network_policy is not None
        assert env.network_policy.disabled
    args = _run_args(container_state)
    at = args.index("--network")
    assert args[at : at + 3] == ["--network", "none", "--no-dns"]
    assert _network_calls(container_state) == []


async def test_an_allowlist_box_goes_out_only_through_the_host_proxy(container_state: Path) -> None:
    """Put the box on its own host-only network, give it the proxy, and remove both at stop (SKY-878)."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    store = PostgresRunCallStore(engine)
    recorder = CallRecorder(store, "job-1", "cand-1", "solver")
    env = AppleContainerEnvironment(_allowlist_spec(), recorder=recorder)
    await env.start()
    try:
        name = env.container_name
        assert name is not None
        network = f"{name}-net"
        assert _network_calls(container_state)[:2] == [
            [
                "network",
                "create",
                "--internal",
                "--label",
                "skynet=sandbox",
                "--label",
                "skynet.job=job-1",
                "--label",
                f"skynet.owner={os.getpid()}",
                network,
            ],
            ["network", "inspect", network],
        ]
        args = _run_args(container_state)
        at = args.index("--network")
        assert args[at : at + 3] == ["--network", network, "--no-dns"]
        proxy = env._proxy
        assert proxy is not None
        assert proxy.address == "127.0.0.1"
        assert (await env.exec("printenv HTTPS_PROXY")).stdout.strip() == proxy.url
        probe = await env.exec(f"{sys.executable} -c {shlex.quote(PROXY_PROBE)}")
        assert probe.stdout.strip() == "403"
        process = proxy._process
    finally:
        await env.stop()
    assert process is not None
    assert process.returncode == 0
    verbs = [call[:2] for call in _calls(container_state)]
    assert verbs.index(["delete", name]) < verbs.index(["network", "delete"])
    assert _networks_left(container_state) == []
    [row] = store.list_calls("job-1", "cand-1")
    assert (row["kind"], row["target"], row["status"]) == ("egress", "example.org", "refused")


async def test_the_spec_env_wins_over_the_proxy_env(container_state: Path) -> None:
    """Let a box that names its own proxy variable keep it."""
    async with AppleContainerEnvironment(_allowlist_spec(env={"NO_PROXY": "internal.example"})) as env:
        assert (await env.exec("printenv NO_PROXY")).stdout.strip() == "internal.example"


async def test_a_refused_network_create_stops_the_start(container_state: Path) -> None:
    """Raise an infra error, start no container and try the network delete (macOS before 26)."""
    (container_state / "network_create_error").write_text("Error: unsupported: macOS 26 is required\n")
    with pytest.raises(SandboxInfraError, match="could not create the network"):
        await AppleContainerEnvironment(_allowlist_spec()).start()
    assert "run" not in _verbs(container_state)
    assert [call[1] for call in _network_calls(container_state)] == ["create", "delete"]


@pytest.mark.parametrize(
    ("gateway", "message"),
    [
        ("8.8.8.8", "public gateway"),
        ("0.0.0.0", "public gateway"),
        ("not-an-address", "no gateway"),
        ("203.0.113.7", "did not start"),
    ],
)
async def test_a_failed_proxy_start_removes_the_container_and_the_network(
    container_state: Path, gateway: str, message: str
) -> None:
    """Raise an infra error and leave no container and no network when the proxy cannot start.

    Args:
        container_state: The fake's state directory.
        gateway: The gateway address that the fake reports.
        message: Part of the expected error.
    """
    (container_state / "gateway").write_text(gateway)
    env = AppleContainerEnvironment(_allowlist_spec())
    with pytest.raises(SandboxInfraError, match=message):
        await env.start()
    assert env._proxy is None
    assert not list((container_state / "containers").glob("*.json"))
    assert _networks_left(container_state) == []


async def test_a_failed_run_removes_the_network(container_state: Path) -> None:
    """Delete the box network when the container does not start."""
    (container_state / "run_error").write_text("Error: invalidArgument: bad\n")
    with pytest.raises(SandboxInfraError):
        await AppleContainerEnvironment(_allowlist_spec()).start()
    assert _networks_left(container_state) == []


async def test_a_public_subnet_stops_the_start(container_state: Path) -> None:
    """Refuse a network whose subnet is public, so the proxy never serves the internet."""
    (container_state / "subnet").write_text("0.0.0.0/0")
    with pytest.raises(SandboxInfraError, match="public subnet"):
        await AppleContainerEnvironment(_allowlist_spec()).start()
    assert _networks_left(container_state) == []


async def test_a_network_that_a_killed_create_makes_late_is_deleted(
    container_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delete the network that the server creates after the create client was killed at its deadline."""
    (container_state / "network_create_late").write_text("1.5")
    real_cli = apple_provider._cli

    async def short_create(container_bin: str, args: list[str], **kwargs: Any) -> Any:
        """Give ``network create`` a 0.5 s deadline and leave every other call alone."""
        if args[:2] == ["network", "create"]:
            kwargs["cli_seconds"] = 0.5
        return await real_cli(container_bin, args, **kwargs)

    monkeypatch.setattr(apple_provider, "_cli", short_create)
    monkeypatch.setattr(AppleContainerEnvironment, "late_run_seconds", 10.0)
    monkeypatch.setattr(apple_provider, "_LATE_POLL_SECONDS", 0.1)
    with pytest.raises(SandboxInfraError, match="did not finish"):
        await AppleContainerEnvironment(_allowlist_spec()).start()
    assert "run" not in _verbs(container_state)
    assert "inspect" in [call[1] for call in _network_calls(container_state)]
    # The fake server creates the network 1.5 s after the create; wait past it.
    await asyncio.sleep(1.5)
    assert _networks_left(container_state) == []


DIRECT_PROBE = "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), timeout=5)\""
PROXIED_PROBE = (
    "python3 -c \"import urllib.request; print(urllib.request.urlopen('https://pypi.org/simple/', timeout=20).status)\""
)


@pytest.mark.skipif(
    shutil.which(DEFAULT_CONTAINER_BIN) is None or os.environ.get("SKYNET_APPLE_CONTAINER_E2E") != "1",
    reason="Needs the real container CLI on macOS 26 and SKYNET_APPLE_CONTAINER_E2E=1.",
)
async def test_real_vms_reach_no_ip_directly_and_listed_hosts_only_through_the_proxy() -> None:
    """Fail a direct-IP connect from a deny-all and an allowlist VM, and reach a listed host through the proxy.

    The isolation of the host-only network depends on the Mac's packet
    forwarding, which no fake can show (SKY-878).
    """
    async with AppleContainerEnvironment(_spec(tags={JOB_TAG: "e2e-878"})) as deny_all:
        assert not (await deny_all.exec(DIRECT_PROBE, timeout_sec=30)).ok
    async with AppleContainerEnvironment(_allowlist_spec(tags={JOB_TAG: "e2e-878"})) as allowlist:
        assert not (await allowlist.exec(DIRECT_PROBE, timeout_sec=30)).ok
        proxied = await allowlist.exec(PROXIED_PROBE, timeout_sec=60)
        assert proxied.ok, proxied.stderr
        assert proxied.stdout.strip() == "200"
