"""Tests for the Mosaic sandbox provider, against an in-memory fake of the SDK.

No test reaches Mosaic: an autouse fixture swaps the SDK classes, its error
classes and its token lookup for fakes, so the suite needs no network, no
API token and no ``mosaic`` extra.
"""

from __future__ import annotations

import asyncio
import itertools
import shlex
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest

from core.billing.runtime import UsagePendingError
from core.sandbox import factory
from core.sandbox.capabilities import SandboxSpecError
from core.sandbox.environment import JOB_TAG
from core.sandbox.errors import (
    SandboxError,
    SandboxFatalError,
    SandboxInfraError,
    SandboxRejectedError,
    SandboxTransientError,
    StartTimeoutError,
)
from core.sandbox.metering import usage_adapter
from core.sandbox.providers import mosaic
from core.sandbox.providers.mosaic import BOX_TAG, MosaicEnvironment
from core.sandbox.resources import ResourceMode, ResourceRequest, SandboxSpec
from core.sandbox.timeouts import PhaseTimeouts

from .test_environment import SandboxEnvironmentContract


class FakeMosaicError(Exception):
    """Stand in for ``mosaic_sandbox.MosaicError``."""

    def __init__(self, message: str = "", *, status: int | None = None, code: str | None = None) -> None:
        """Keep the HTTP status and the error code.

        Args:
            message: The error message.
            status: The HTTP status, or ``None``.
            code: The SDK error code, or ``None``.
        """
        super().__init__(message)
        self.status = status
        self.code = code


class FakeAuthenticationError(FakeMosaicError):
    """Stand in for ``AuthenticationError``."""


class FakePermissionError(FakeMosaicError):
    """Stand in for ``mosaic_sandbox.PermissionError``."""


class FakeNotFoundError(FakeMosaicError):
    """Stand in for ``NotFoundError``."""


class FakeRateLimitError(FakeMosaicError):
    """Stand in for ``RateLimitError``."""


class FakeTimeoutError(FakeMosaicError):
    """Stand in for ``mosaic_sandbox.TimeoutError``."""


class FakeUnknownFieldError(FakeMosaicError):
    """Stand in for ``UnknownFieldError``."""


class FakeUnsupportedShapeError(FakeMosaicError):
    """Stand in for ``UnsupportedShapeError``."""


class FakeUnsupportedTemplateError(FakeMosaicError):
    """Stand in for ``UnsupportedTemplateError``."""


@dataclass
class BoxState:
    """Hold one fake sandbox in the fake cloud."""

    id: str
    params: dict[str, Any]
    state: str = "running"
    files: dict[str, str] = field(default_factory=dict)
    writers: dict[str, str | None] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=lambda: {"/", "/tmp"})


@dataclass
class FakeCloud:
    """Hold the shared state of the fake Mosaic account."""

    boxes: dict[str, BoxState] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    killed: list[str] = field(default_factory=list)
    token: str | None = "fake-token-for-tests"
    create_error: BaseException | None = None
    create_error_after_box: bool = False
    create_delay: float = 0.0
    list_error: BaseException | None = None
    list_delay: float = 0.0
    page_size: int | None = None
    page_limits: list[int | None] = field(default_factory=list)
    list_states: list[str | None] = field(default_factory=list)
    users: list[str | None] = field(default_factory=list)
    destroy_fails: set[str] = field(default_factory=set)
    exec_hangs: bool = False
    exit_code_in_info: bool = False
    no_exit_code: bool = False
    ids: Any = field(default_factory=lambda: itertools.count(1))

    def run(self, box: BoxState, command: str) -> tuple[int, str, str]:
        """Run the provider's wrapper line in a tiny shell model.

        Args:
            box: The sandbox.
            command: The full wrapper line that ``process.start`` received.

        Returns:
            The exit code, stdout and stderr.
        """
        tokens = shlex.split(command)
        if tokens[0] == "cd":
            tokens = tokens[3:]
        env: dict[str, str] = {}
        while "=" in tokens[0] and tokens[0] != "bash":
            key, _, value = tokens.pop(0).partition("=")
            env[key] = value
        assert tokens[:2] == ["bash", "-c"]
        words = shlex.split(tokens[2])
        verb, args = words[0], words[1:]
        if verb == "true":
            return 0, "", ""
        if verb == "false":
            return 1, "", ""
        if verb == "exit":
            return int(args[0]), "", ""
        if verb == "echo":
            return 0, " ".join(args) + "\n", ""
        if verb == "printenv":
            return (0, env[args[0]] + "\n", "") if args[0] in env else (1, "", "")
        if verb == "cat":
            return (0, box.files[args[0]], "") if args[0] in box.files else (1, "", "No such file\n")
        if verb == "mkdir" and args[0] == "-p":
            for path in args[1:]:
                parts = path.strip("/").split("/")
                box.dirs.update("/" + "/".join(parts[: n + 1]) for n in range(len(parts)))
            return 0, "", ""
        return 127, "", f"{verb}: command not found\n"


CLOUD = FakeCloud()


class FakeSyncSandbox:
    """Stand in for the sync ``mosaic_sandbox.Sandbox`` instance."""

    def __init__(self, box: BoxState) -> None:
        """Wrap one fake box.

        Args:
            box: The box state.
        """
        self.id = box.id
        self.box = box

    def destroy(self) -> None:
        """Destroy the box, or fail when the cloud says so.

        Raises:
            FakeMosaicError: The cloud fails this destroy.
        """
        CLOUD.calls.append(f"destroy:{self.id}")
        if self.id in CLOUD.destroy_fails:
            raise FakeMosaicError("boom", status=500)
        self.box.state = "destroyed"


class FakeSandbox:
    """Stand in for the ``mosaic_sandbox.Sandbox`` class methods."""

    @classmethod
    def create(cls, **params: Any) -> FakeSyncSandbox:
        """Create a box, block for a short time and return it.

        Args:
            **params: The create parameters.

        Returns:
            The sync sandbox.

        Raises:
            BaseException: The cloud's create error.
        """
        CLOUD.calls.append("create")
        if CLOUD.create_error is not None and not CLOUD.create_error_after_box:
            raise CLOUD.create_error
        box = BoxState(id=f"sbx-{next(CLOUD.ids)}", params=params)
        CLOUD.boxes[box.id] = box
        if CLOUD.create_delay:
            time.sleep(CLOUD.create_delay)
        if CLOUD.create_error is not None:
            raise CLOUD.create_error
        return FakeSyncSandbox(box)

    @classmethod
    def list_page(
        cls,
        *,
        metadata: dict[str, str],
        limit: int | None = None,
        cursor: str | None = None,
        state: str | None = None,
    ) -> tuple[list[SimpleNamespace], str | None]:
        """Return one page of the boxes whose metadata holds every given pair.

        Like the server, the list leaves out destroyed boxes unless ``state``
        names them. Ended boxes that it lists count against the page.

        Args:
            metadata: The metadata filter.
            limit: The page size the caller asks for.
            cursor: The offset of this page, or ``None`` for the first page.
            state: The comma-separated states to list, or ``None`` for every box that still exists.

        Returns:
            Sandbox summaries and the cursor of the next page, or ``None``.

        Raises:
            BaseException: The cloud's list error.
        """
        CLOUD.calls.append("list")
        CLOUD.page_limits.append(limit)
        CLOUD.list_states.append(state)
        if CLOUD.list_delay:
            time.sleep(CLOUD.list_delay)
        if CLOUD.list_error is not None:
            raise CLOUD.list_error
        matches = [
            SimpleNamespace(id=box.id, state=box.state, metadata=dict(box.params["metadata"]))
            for box in list(CLOUD.boxes.values())
            if metadata.items() <= box.params["metadata"].items()
            and (box.state in state.split(",") if state is not None else box.state != "destroyed")
        ]
        size = min(n for n in (limit, CLOUD.page_size, len(matches) or 1) if n is not None)
        start = int(cursor or 0)
        end = start + size
        return matches[start:end], str(end) if end < len(matches) else None

    @classmethod
    def connect(cls, sandbox_id: str) -> FakeSyncSandbox:
        """Return the sync sandbox of an id.

        Args:
            sandbox_id: The sandbox id.

        Returns:
            The sync sandbox.

        Raises:
            FakeNotFoundError: The id is unknown.
        """
        if sandbox_id not in CLOUD.boxes:
            raise FakeNotFoundError(sandbox_id, status=404)
        return FakeSyncSandbox(CLOUD.boxes[sandbox_id])


class FakeProcess:
    """Stand in for ``AsyncProcessHandle``."""

    def __init__(self, process_id: str, outcome: tuple[int, str, str]) -> None:
        """Keep the outcome of the command.

        Args:
            process_id: The process id.
            outcome: The exit code, stdout and stderr.
        """
        self.id = process_id
        self._outcome = outcome
        self._read = False

    async def logs(self) -> dict[str, Any]:
        """Return the new output, and the finished state unless the command hangs.

        Returns:
            A payload like the SDK's ``logs()``.
        """
        if CLOUD.exec_hangs:
            return {"stdout": "", "stderr": "", "state": "running"}
        code, out, err = self._outcome
        payload: dict[str, Any] = {"state": "finished"}
        if not self._read:
            payload.update(stdout=out, stderr=err)
            self._read = True
        if not (CLOUD.exit_code_in_info or CLOUD.no_exit_code):
            payload["exit_code"] = code
        return payload

    async def info(self) -> SimpleNamespace:
        """Return the process info.

        Returns:
            An object with the exit code, or ``None`` when the cloud gives none.
        """
        return SimpleNamespace(exit_code=None if CLOUD.no_exit_code else self._outcome[0])

    async def kill(self) -> None:
        """Record that the command was killed."""
        CLOUD.killed.append(self.id)


class FakeAsyncSandbox:
    """Stand in for ``mosaic_sandbox.AsyncSandbox``."""

    def __init__(self, sync: FakeSyncSandbox) -> None:
        """Wrap one sync sandbox.

        Args:
            sync: The sync sandbox.
        """
        self.id = sync.id
        self._sync = sync
        self._box = sync.box
        self.process = SimpleNamespace(start=self._start)
        self.files = SimpleNamespace(write=self._write, read_bytes=self._read_bytes)

    async def _start(self, command: str, *, user: str | None = None) -> FakeProcess:
        """Run the command in the shell model.

        Args:
            command: The wrapper line.
            user: The user to run as, or ``None`` for the sandbox default.

        Returns:
            The process handle.
        """
        CLOUD.calls.append(f"exec:{command}")
        CLOUD.users.append(user)
        return FakeProcess(f"proc-{next(CLOUD.ids)}", CLOUD.run(self._box, command))

    async def _write(self, path: str, content: str, *, create_parents: bool = False, user: str | None = None) -> None:
        """Write a file whose parent directory exists.

        Args:
            path: The absolute path.
            content: The text.
            create_parents: Must be true; the provider always sets it.
            user: The writer; ``None`` is the box user.

        Raises:
            FakeMosaicError: The parent directory does not exist.
        """
        assert create_parents is True
        if str(PurePosixPath(path).parent) not in self._box.dirs:
            raise FakeMosaicError("no parent directory", status=400)
        self._box.files[path] = content
        self._box.writers[path] = user

    async def _read_bytes(self, path: str) -> bytes:
        """Return the file bytes.

        Args:
            path: The absolute path.

        Returns:
            The UTF-8 bytes.

        Raises:
            FakeNotFoundError: The file does not exist.
        """
        if path not in self._box.files:
            raise FakeNotFoundError(path, status=404)
        return self._box.files[path].encode("utf-8")

    async def destroy(self) -> None:
        """Destroy the box."""
        await asyncio.to_thread(self._sync.destroy)


def _resolve_token() -> tuple[str | None, str]:
    """Return the fake cloud's token, like ``credentials.resolve_token``.

    Returns:
        The token and its source.
    """
    return CLOUD.token, "env"


@pytest.fixture(autouse=True)
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> FakeCloud:
    """Swap the Mosaic SDK for the fake and reset the fake cloud.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The fresh fake cloud.
    """
    global CLOUD
    CLOUD = FakeCloud()
    fakes = {
        "AsyncSandbox": FakeAsyncSandbox,
        "Sandbox": FakeSandbox,
        "MosaicError": FakeMosaicError,
        "AuthenticationError": FakeAuthenticationError,
        "MosaicPermissionError": FakePermissionError,
        "NotFoundError": FakeNotFoundError,
        "RateLimitError": FakeRateLimitError,
        "MosaicTimeoutError": FakeTimeoutError,
        "UnknownFieldError": FakeUnknownFieldError,
        "UnsupportedShapeError": FakeUnsupportedShapeError,
        "UnsupportedTemplateError": FakeUnsupportedTemplateError,
        "resolve_token": _resolve_token,
    }
    for name, value in fakes.items():
        monkeypatch.setattr(mosaic, name, value)
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 1.0)
    monkeypatch.setattr(mosaic, "KILL_TIMEOUT", 1.0)
    monkeypatch.setattr(mosaic, "POLL_INTERVAL", 0.001)
    return CLOUD


class TestMosaicEnvironmentContract(SandboxEnvironmentContract):
    """Run the shared provider contract against the fake Mosaic cloud."""

    provider_cls = MosaicEnvironment


def _spec(**overrides: Any) -> SandboxSpec:
    """Return a small spec.

    Args:
        **overrides: Spec fields to replace.

    Returns:
        The spec.
    """
    return SandboxSpec(**{"lifetime_seconds": 300, "resources": ResourceRequest(cpus=1), **overrides})


def _timeouts(*, start: float = 30, run: float = 30) -> PhaseTimeouts:
    """Return phase timeouts with these start and run limits.

    Args:
        start: The start limit in seconds.
        run: The run limit in seconds.

    Returns:
        The phase timeouts.
    """
    return PhaseTimeouts(start=start, setup=30, run=run, score=30)


def test_mosaic_is_not_allowed_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse the Mosaic provider in production before its import (D1).

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    assert factory.PROVIDERS["mosaic"].production_allowed is False
    assert factory.PROVIDERS["mosaic"].extra == "mosaic"
    monkeypatch.setattr(factory.settings, "app_environment", "production")
    with pytest.raises(factory.ProductionNotAllowedError, match="mosaic"):
        factory.load_provider("mosaic")


def test_factory_loads_mosaic_outside_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load the Mosaic class from the registry outside production.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(factory.settings, "app_environment", "staging")
    assert factory.load_provider("mosaic") is MosaicEnvironment


def test_preflight_needs_the_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Name the extra when the SDK is not installed.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "Sandbox", None)
    with pytest.raises(SandboxFatalError, match="`mosaic` extra"):
        MosaicEnvironment.preflight()


def test_preflight_needs_a_token(fake_sdk: FakeCloud) -> None:
    """Name the variable when Mosaic finds no API token.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.token = None
    with pytest.raises(SandboxFatalError, match=mosaic.API_TOKEN_ENV):
        MosaicEnvironment.preflight()


async def test_start_without_a_token_creates_nothing(fake_sdk: FakeCloud) -> None:
    """Fail the start before any create call when the token is missing.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.token = None
    with pytest.raises(SandboxFatalError):
        await MosaicEnvironment(_spec()).start()
    assert "create" not in fake_sdk.calls


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FakeRateLimitError("429", status=429), SandboxTransientError),
        (FakeTimeoutError("slow"), SandboxTransientError),
        (FakeMosaicError("down", code="transport"), SandboxTransientError),
        (FakeMosaicError("late", code="client_timeout"), SandboxTransientError),
        (FakeMosaicError("500", status=503), SandboxTransientError),
        (FakeAuthenticationError("401", status=401), SandboxFatalError),
        (FakePermissionError("403", status=403), SandboxFatalError),
        (FakeUnknownFieldError("field"), SandboxRejectedError),
        (FakeUnsupportedShapeError("shape"), SandboxRejectedError),
        (FakeUnsupportedTemplateError("template"), SandboxRejectedError),
        (FakeMosaicError("400", status=400), SandboxRejectedError),
        (FakeMosaicError("422", status=422), SandboxRejectedError),
        (FakeMosaicError("failed"), SandboxInfraError),
    ],
)
async def test_sdk_errors_map_to_sandbox_errors(
    fake_sdk: FakeCloud, error: Exception, expected: type[Exception]
) -> None:
    """Map each SDK error group to its sandbox error, keep the cause and never retry.

    Args:
        fake_sdk: The fake Mosaic account.
        error: The SDK error that the create raises.
        expected: The sandbox error group that the error maps to.
    """
    fake_sdk.create_error = error
    with pytest.raises(expected) as caught:
        await MosaicEnvironment(_spec()).start()
    assert caught.value.__cause__ is error
    assert fake_sdk.calls.count("create") == 1


async def test_create_sends_the_tags_ttl_and_idempotency_key(fake_sdk: FakeCloud) -> None:
    """Tag the box, round the lifetime up and use the box tag as the idempotency key.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    env = MosaicEnvironment(_spec(tags={JOB_TAG: "job-1"}, lifetime_seconds=10.5))
    async with env:
        (box,) = fake_sdk.boxes.values()
    params = box.params
    assert params["metadata"] == {JOB_TAG: "job-1", BOX_TAG: env._box_tag}
    assert params["idempotency_key"] == env._box_tag
    assert params["ttl_seconds"] == 11
    assert params["name"] == f"skynet-{env._box_tag[:12]}"
    assert box.state == "destroyed"


def test_resources_map_to_vcpu_and_memory() -> None:
    """Send the vCPUs and the memory, and no size in ignore mode."""
    params = MosaicEnvironment(_spec(resources=ResourceRequest(cpus=2, memory_mb=4096)))._create_params
    assert (params["vcpu"], params["memory_mb"]) == (2, 4096)
    assert "memory_mb" not in MosaicEnvironment(_spec())._create_params
    ignored = MosaicEnvironment(_spec(resources=ResourceRequest(cpus=64, mode=ResourceMode.IGNORE)))._create_params
    assert "vcpu" not in ignored
    assert "memory_mb" not in ignored


def test_network_modes_map_to_the_create_fields() -> None:
    """Send no network field for open egress, and the flag and hosts otherwise."""
    open_params = MosaicEnvironment(_spec())._create_params
    assert "network_enabled" not in open_params
    assert "network_allow" not in open_params
    denied = MosaicEnvironment(_spec(network_disabled=True))._create_params
    assert denied["network_enabled"] is False
    assert "network_allow" not in denied
    allowed = MosaicEnvironment(_spec(allowed_hosts=("b.example", "a.example", "b.example")))._create_params
    assert allowed["network_enabled"] is True
    assert allowed["network_allow"] == ["b.example", "a.example"]


async def test_a_second_start_is_refused(fake_sdk: FakeCloud) -> None:
    """Refuse a second start, while the box runs and after the stop.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    env = MosaicEnvironment(_spec())
    await env.start()
    with pytest.raises(SandboxInfraError, match="cannot start again"):
        await env.start()
    await env.stop()
    with pytest.raises(SandboxInfraError, match="cannot start again"):
        await env.start()
    assert fake_sdk.calls.count("create") == 1


async def test_a_stop_before_the_start_still_lets_the_box_stop(fake_sdk: FakeCloud) -> None:
    """Start after an early stop, then destroy the box at the next stop.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    env = MosaicEnvironment(_spec())
    await env.stop()
    await env.start()
    await env.stop()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"


async def test_exec_wraps_cwd_and_env() -> None:
    """Run in the cwd with quoted env values and the spec env."""
    async with MosaicEnvironment(_spec(env={"BASE": "1"})) as env:
        result = await env.exec("printenv X", cwd="/tmp", env={"X": "a b'c"})
        base = await env.exec("printenv BASE")
    assert result.stdout == "a b'c\n"
    assert base.stdout == "1\n"
    assert MosaicEnvironment._wrap("ls", "/w d", {"K": "v"}) == "cd '/w d' && K=v bash -c ls"


async def test_exec_rejects_a_bad_env_name() -> None:
    """Reject an env name that the shell cannot set."""
    async with MosaicEnvironment(_spec()) as env:
        with pytest.raises(SandboxRejectedError):
            await env.exec("true", env={"A;rm": "x"})


async def test_exec_before_start_is_an_infra_error() -> None:
    """Refuse a command before the box runs."""
    with pytest.raises(SandboxInfraError, match="not running"):
        await MosaicEnvironment(_spec()).exec("true")


async def test_exec_reads_the_exit_code_from_info(fake_sdk: FakeCloud) -> None:
    """Ask for the process info when the logs give no exit code.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.exit_code_in_info = True
    async with MosaicEnvironment(_spec()) as env:
        assert (await env.exec("exit 4")).exit_code == 4


async def test_a_missing_exit_code_is_an_infra_error(fake_sdk: FakeCloud) -> None:
    """Raise when neither the logs nor the info give an exit code.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.no_exit_code = True
    async with MosaicEnvironment(_spec()) as env:
        with pytest.raises(SandboxInfraError, match="no exit code"):
            await env.exec("true")
    assert fake_sdk.killed == []


async def test_a_timed_out_command_is_killed(fake_sdk: FakeCloud) -> None:
    """Kill the command and return a timed-out result at the time limit.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    async with MosaicEnvironment(_spec()) as env:
        fake_sdk.exec_hangs = True
        result = await env.exec("true", timeout_sec=0.05)
        assert (result.exit_code, result.timed_out) == (124, True)
    assert len(fake_sdk.killed) == 1


async def test_the_run_timeout_is_the_default_limit(fake_sdk: FakeCloud) -> None:
    """Use the run phase timeout when the call sets no limit.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    async with MosaicEnvironment(_spec(), timeouts=_timeouts(run=0.05)) as env:
        fake_sdk.exec_hangs = True
        result = await env.exec("true")
        assert (result.exit_code, result.timed_out) == (124, True)
    assert len(fake_sdk.killed) == 1


async def test_a_cancelled_command_is_killed(fake_sdk: FakeCloud) -> None:
    """Kill the command when the caller cancels the exec.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    async with MosaicEnvironment(_spec()) as env:
        fake_sdk.exec_hangs = True
        task = asyncio.ensure_future(env.exec("true"))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(fake_sdk.killed) == 1


async def test_upload_makes_the_parent_directories_once(fake_sdk: FakeCloud) -> None:
    """Make every parent directory in one command before the writes.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    async with MosaicEnvironment(_spec()) as env:
        await env.upload_files({"/w/a/x.txt": "x", "/w/b/y.txt": "y", "/top.txt": "t"})
        assert await env.download_file("/w/b/y.txt") == "y"
        assert await env.download_file("/top.txt") == "t"
    assert sum(call.startswith("exec:") and "mkdir" in call for call in fake_sdk.calls) == 1


async def test_only_a_root_mailbox_file_is_written_as_root(fake_sdk: FakeCloud) -> None:
    """Write into the root model mailbox as root, so the box user cannot change a file that root runs.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    mailbox, plain = "/tmp/.app-root-model-1/proxy.py", "/tmp/.app-root-model-1/../a.txt"
    async with MosaicEnvironment(_spec()) as env:
        await env.upload_files({mailbox: "x", plain: "y"})
        box = next(iter(fake_sdk.boxes.values()))
        assert box.writers == {mailbox: "root", plain: None}


async def test_a_read_error_other_than_not_found_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise the mapped error when a read fails for another reason.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """

    async def failing(self: FakeAsyncSandbox, path: str) -> bytes:
        """Fail every read.

        Args:
            self: The fake box.
            path: The file path.
        """
        raise FakeMosaicError("500", status=500)

    monkeypatch.setattr(FakeAsyncSandbox, "_read_bytes", failing)
    async with MosaicEnvironment(_spec()) as env:
        with pytest.raises(SandboxTransientError):
            await env.download_file("/tmp/a.txt")


async def test_start_timeout_destroys_the_lost_box(fake_sdk: FakeCloud) -> None:
    """Raise StartTimeoutError and destroy the box that the create thread made.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.create_delay = 0.3
    env = MosaicEnvironment(_spec(), timeouts=_timeouts(start=0.05))
    with pytest.raises(StartTimeoutError):
        await env.start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"


async def test_a_failed_create_with_a_server_box_is_found_by_its_tag(fake_sdk: FakeCloud) -> None:
    """Find and destroy, by the box tag, a box whose create answer was lost.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.create_error_after_box = True
    with pytest.raises(SandboxTransientError):
        await MosaicEnvironment(_spec()).start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert "list" in fake_sdk.calls


async def test_stop_during_start_destroys_the_box(fake_sdk: FakeCloud) -> None:
    """End a running start from another task and leak no box.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.create_delay = 0.2
    env = MosaicEnvironment(_spec())
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.02)
    await env.stop()
    with pytest.raises(SandboxInfraError, match="during its start"):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"


async def test_cancelled_start_destroys_the_box(fake_sdk: FakeCloud) -> None:
    """Keep the cancel and leak no box when the caller cancels the start.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.create_delay = 0.2
    start = asyncio.ensure_future(MosaicEnvironment(_spec()).start())
    await asyncio.sleep(0.02)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"


async def test_orphan_sweep_leaves_other_boxes_running(fake_sdk: FakeCloud) -> None:
    """Destroy only the box with this provider's own box tag.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    other = MosaicEnvironment(_spec())
    await other.start()
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.create_error_after_box = True
    with pytest.raises(SandboxTransientError):
        await MosaicEnvironment(_spec()).start()
    assert [box.state for box in fake_sdk.boxes.values()] == ["running", "destroyed"]
    fake_sdk.create_error = None
    await other.stop()


async def test_stop_job_sandboxes_skips_ended_boxes(fake_sdk: FakeCloud) -> None:
    """Count only the running boxes of the job.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    envs = [MosaicEnvironment(_spec(tags={JOB_TAG: "job-9"})) for _ in range(2)]
    for env in envs:
        await env.start()
    await envs[0].stop()
    assert await MosaicEnvironment.stop_job_sandboxes("job-9") == 1
    await envs[1].stop()


async def test_stop_job_sandboxes_skips_other_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip a listed box whose job tag does not match, even when the list returns it.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    stray = SimpleNamespace(id="sbx-stray", state="running", metadata={JOB_TAG: "other"})
    monkeypatch.setattr(FakeSandbox, "list_page", classmethod(lambda cls, **_: ([stray], None)))
    assert await MosaicEnvironment.stop_job_sandboxes("job-3") == 0


async def test_stop_job_sandboxes_counts_only_successful_destroys(fake_sdk: FakeCloud) -> None:
    """Leave a failed destroy out of the count and go on.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    envs = [MosaicEnvironment(_spec(tags={JOB_TAG: "job-7"})) for _ in range(2)]
    for env in envs:
        await env.start()
    fake_sdk.destroy_fails = {envs[0]._box.id}
    assert await MosaicEnvironment.stop_job_sandboxes("job-7") == 1
    fake_sdk.destroy_fails = set()
    for env in envs:
        await env.stop()


async def test_stop_job_sandboxes_bounds_the_list(fake_sdk: FakeCloud, monkeypatch: pytest.MonkeyPatch) -> None:
    """Log a list that runs past the limit and destroy nothing.

    Args:
        fake_sdk: The fake Mosaic account.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.05)
    fake_sdk.list_delay = 0.2
    assert await MosaicEnvironment.stop_job_sandboxes("job-5") == 0


async def test_stop_job_sandboxes_raises_a_list_error(fake_sdk: FakeCloud) -> None:
    """Raise the mapped error when the list call fails.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.list_error = FakeAuthenticationError("401", status=401)
    with pytest.raises(SandboxFatalError):
        await MosaicEnvironment.stop_job_sandboxes("job-6")


async def test_sudo_runs_the_command_as_root(fake_sdk: FakeCloud) -> None:
    """Ask Mosaic for the root user with sudo, and for no user without it.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    async with MosaicEnvironment(_spec()) as env:
        await env.exec("true", sudo=True)
        await env.exec("true")
    assert fake_sdk.users == ["root", None]


async def test_stop_job_sandboxes_reads_every_page(fake_sdk: FakeCloud) -> None:
    """Destroy the job boxes of every list page, when ended boxes fill the first page.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.page_size = 2
    for index in range(2):
        fake_sdk.boxes[f"old-{index}"] = BoxState(
            id=f"old-{index}", params={"metadata": {JOB_TAG: "job-p"}}, state="destroying"
        )
    for index in range(3):
        fake_sdk.boxes[f"live-{index}"] = BoxState(id=f"live-{index}", params={"metadata": {JOB_TAG: "job-p"}})
    assert await MosaicEnvironment.stop_job_sandboxes("job-p") == 3
    assert all(fake_sdk.boxes[f"live-{index}"].state == "destroyed" for index in range(3))
    assert fake_sdk.calls.count("list") == 3
    assert set(fake_sdk.page_limits) == {mosaic.LIST_PAGE_SIZE}


async def test_the_orphan_lookup_reads_every_page(fake_sdk: FakeCloud) -> None:
    """Find the lost box by its tag when it is not on the first list page.

    Args:
        fake_sdk: The fake Mosaic account.
    """
    fake_sdk.page_size = 1
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.create_error_after_box = True
    env = MosaicEnvironment(_spec())
    for index in range(2):
        fake_sdk.boxes[f"old-{index}"] = BoxState(
            id=f"old-{index}", params={"metadata": {BOX_TAG: env._box_tag}}, state="destroyed"
        )
    with pytest.raises(SandboxTransientError):
        await env.start()
    assert [box.state for box in fake_sdk.boxes.values()] == ["destroyed"] * 3
    assert fake_sdk.calls.count("list") == 3


async def _wait_for_the_background_cleanup() -> None:
    """Wait until no background cleanup of the provider runs."""
    for _ in range(300):
        if not mosaic._BACKGROUND_CLEANUPS:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("The background cleanup did not end.")


async def test_a_create_slower_than_the_stop_limit_is_destroyed_later(
    fake_sdk: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Destroy the box of a stop-during-start create that returns after the stop limit.

    Args:
        fake_sdk: The fake Mosaic account.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.1)
    fake_sdk.create_delay = 0.4
    env = MosaicEnvironment(_spec())
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.02)
    await env.stop()
    with pytest.raises(SandboxInfraError, match="during its start"):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "running"
    assert len(mosaic._BACKGROUND_CLEANUPS) == 1
    await _wait_for_the_background_cleanup()
    assert box.state == "destroyed"


async def test_a_start_timeout_slower_than_the_stop_limit_is_destroyed_later(
    fake_sdk: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Destroy the box of a timed-out create that returns after the stop limit.

    Args:
        fake_sdk: The fake Mosaic account.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.1)
    fake_sdk.create_delay = 0.4
    with pytest.raises(StartTimeoutError):
        await MosaicEnvironment(_spec(), timeouts=_timeouts(start=0.02)).start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "running"
    await _wait_for_the_background_cleanup()
    assert box.state == "destroyed"


class FakeUsage:
    """Stand in for a ``MosaicUsageReservation`` and record its calls."""

    def __init__(self, budget: Any, request: dict[str, Any], *, operation_key: str | None) -> None:
        """Keep the reserve arguments.

        Args:
            budget: The budget runtime.
            request: The priced request.
            operation_key: The operation key.
        """
        self.budget = budget
        self.request = request
        self.operation_key = operation_key
        self.calls: list[str] = []
        self.confirm_delay = 0.0
        self.confirm_error: Exception | None = None
        self.settle_delay = 0.0
        self.sandbox_id: str | None = None
        USAGES.append(self)

    def dispatched(self) -> None:
        """Record the create dispatch."""
        self.calls.append("dispatched")

    def confirm_created(self, sandbox: Any) -> None:
        """Record the confirm, wait or fail when the test says so.

        Args:
            sandbox: The sync sandbox.

        Raises:
            Exception: The test's confirm error.
        """
        self.calls.append(f"confirm:{sandbox.id}")
        self.sandbox_id = sandbox.id
        if self.confirm_delay:
            time.sleep(self.confirm_delay)
        if self.confirm_error is not None:
            raise self.confirm_error

    def accept_sent_shape(self) -> None:
        """Record that the sent shape is charged."""
        self.calls.append("sent_shape")

    def bind(self, sandbox_id: str, handle: Any = None) -> None:
        """Record the box id of a lost create.

        Args:
            sandbox_id: The box id.
            handle: The SDK box, or ``None``.
        """
        self.sandbox_id = sandbox_id
        self.calls.append(f"bind:{sandbox_id}")

    def stopped(self) -> None:
        """Record the confirmed destroy once, like the real reservation keeps the first instant."""
        if "stopped" not in self.calls:
            self.calls.append("stopped")

    def settle(self) -> None:
        """Record the settle, and fail it like the real one when no box id is known.

        Raises:
            UsagePendingError: No box id is known.
        """
        if self.settle_delay:
            time.sleep(self.settle_delay)
        self.calls.append("settle")
        if self.sandbox_id is None:
            raise UsagePendingError("no known box")

    def release(self, reason: str) -> None:
        """Record the release.

        Args:
            reason: The refusal reason.
        """
        self.calls.append(f"release:{reason}")

    def pending(self) -> None:
        """Record that the hold stays pending."""
        self.calls.append("pending")


USAGES: list[FakeUsage] = []


@pytest.fixture
def usages() -> list[FakeUsage]:
    """Clear and return the fake reservations of the test.

    Returns:
        The list that each ``FakeUsage`` adds itself to.
    """
    USAGES.clear()
    return USAGES


def _protected(**overrides: Any) -> MosaicEnvironment:
    """Return a protected environment with the fake usage factory.

    Args:
        **overrides: Spec fields to replace.

    Returns:
        The environment.
    """
    spec = _spec(**{"operation_key": "op-1", **overrides})
    return MosaicEnvironment(spec, budget=object(), usage_factory=FakeUsage)


def test_the_usage_adapter_is_registered() -> None:
    """Find the Mosaic usage adapter by its provider name."""
    assert usage_adapter("mosaic") is not None


def test_a_protected_box_needs_an_operation_key() -> None:
    """Refuse a protected box without an operation key."""
    with pytest.raises(SandboxSpecError, match="operation key"):
        MosaicEnvironment(_spec(), budget=object(), usage_factory=FakeUsage)


def test_a_protected_box_is_billable_and_protected() -> None:
    """Mark a funded box protected and leave the class capabilities unchanged."""
    assert MosaicEnvironment.capabilities.billable
    assert not MosaicEnvironment.capabilities.protected
    assert _protected().capabilities.protected


async def test_a_protected_box_reserves_its_shape_and_settles_after_the_stop(
    fake_sdk: FakeCloud, usages: list[FakeUsage]
) -> None:
    """Reserve the sent shape before the create and settle after a confirmed destroy.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    env = _protected(resources=ResourceRequest(cpus=4))
    await env.start()
    (box,) = fake_sdk.boxes.values()
    assert (box.params["vcpu"], box.params["memory_mb"]) == (4, 8192)
    (usage,) = usages
    assert usage.request == {"vcpu": 4, "memory_mb": 8192, "lifetime_ms": 302_000}
    assert usage.operation_key == "op-1"
    await env.stop()
    await env.stop()
    assert box.state == "destroyed"
    assert usage.calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


async def test_an_ignored_shape_sends_the_default_shape(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Send Mosaic's default shape so the reserved shape is the billed one.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    env = _protected(resources=ResourceRequest(mode=ResourceMode.IGNORE))
    await env.start()
    (box,) = fake_sdk.boxes.values()
    assert (box.params["vcpu"], box.params["memory_mb"]) == (2, 4096)
    await env.stop()


async def test_a_failed_confirm_still_destroys_and_settles(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Settle the hold when the start fails after the create made a box.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation whose confirm fails.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        usage = FakeUsage(*args, **kwargs)
        usage.confirm_error = UsagePendingError("shape mismatch")
        return usage

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    with pytest.raises(UsagePendingError, match="shape mismatch"):
        await env.start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usages[0].calls[-2:] == ["stopped", "settle"]


async def test_an_sdk_error_in_the_confirm_is_mapped(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Raise a sandbox error, not the raw SDK error, when ``info()`` fails during the confirm.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation whose confirm gets an SDK error.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        usage = FakeUsage(*args, **kwargs)
        usage.confirm_error = FakeMosaicError("500", status=500)
        return usage

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    with pytest.raises(SandboxTransientError) as raised:
        await env.start()
    assert isinstance(raised.value.__cause__, FakeMosaicError)
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"


async def test_a_cancelled_start_still_destroys_and_settles(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Wait for the confirm, destroy the box and settle when the start is cancelled.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation whose confirm is slow.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        usage = FakeUsage(*args, **kwargs)
        usage.confirm_delay = 0.2
        return usage

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.05)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


async def test_a_stop_during_a_hanging_confirm_destroys_the_box_first(
    fake_sdk: FakeCloud, usages: list[FakeUsage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Destroy the box before waiting for a hanging confirm, then settle in the background.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.05)

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation whose confirm hangs past the stop limit.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        usage = FakeUsage(*args, **kwargs)
        usage.confirm_delay = 0.5
        return usage

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.1)
    assert usages[0].calls[-1].startswith("confirm:")
    await env.stop()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert "settle" not in usages[0].calls
    with pytest.raises(SandboxInfraError):
        await start
    await _wait_for_the_background_cleanup()
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


@pytest.mark.parametrize(
    ("error", "sent_shape"),
    [
        (FakeNotFoundError("gone", status=404), True),
        (FakeMosaicError("gone", status=410), True),
        (FakeMosaicError("500", status=500), False),
        (FakeRateLimitError("429", status=429), False),
        (UsagePendingError("shape mismatch"), False),
    ],
)
async def test_a_stop_during_a_failing_confirm_charges_the_sent_shape_only_for_a_read_error(
    fake_sdk: FakeCloud, usages: list[FakeUsage], error: Exception, sent_shape: bool
) -> None:
    """Charge the sent shape only when the confirm's read found no box after our destroy.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        error: The confirm's error after the destroy.
        sent_shape: Whether the sent shape is charged.
    """

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation whose confirm is slow, then fails.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        usage = FakeUsage(*args, **kwargs)
        usage.confirm_delay = 0.2
        usage.confirm_error = error
        return usage

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.05)
    await env.stop()
    with pytest.raises(SandboxInfraError):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    expected = ["dispatched", f"confirm:{box.id}", "stopped", *(["sent_shape"] if sent_shape else []), "settle"]
    assert usages[0].calls == expected


async def test_a_reservation_slower_than_the_stop_limit_is_released_later(
    fake_sdk: FakeCloud, usages: list[FakeUsage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return from a stop in time while the reservation write runs, then release its hold.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.05)

    def factory(*args: Any, **kwargs: Any) -> FakeUsage:
        """Make a reservation after a blocking write longer than the stop limit.

        Args:
            *args: The reserve arguments.
            **kwargs: The reserve keyword arguments.

        Returns:
            The reservation.
        """
        time.sleep(0.3)
        return FakeUsage(*args, **kwargs)

    env = MosaicEnvironment(_spec(operation_key="op-1"), budget=object(), usage_factory=factory)
    start = asyncio.ensure_future(env.start())
    await asyncio.sleep(0.05)
    began = time.monotonic()
    await env.stop()
    assert time.monotonic() - began < 0.2
    assert usages == []
    with pytest.raises(SandboxInfraError):
        await start
    await _wait_for_the_background_cleanup()
    assert fake_sdk.boxes == {}
    assert len(usages) == 1
    assert usages[0].calls[-1].startswith("release:")


async def test_the_destroy_and_the_settle_share_one_stop_deadline(
    fake_sdk: FakeCloud, usages: list[FakeUsage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return from the stop within one stop limit when both the destroy and the settle are slow.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.2)
    original = FakeSyncSandbox.destroy

    def slow_destroy(self: FakeSyncSandbox) -> None:
        """Destroy the box after most of the stop limit.

        Args:
            self: The fake box.
        """
        time.sleep(0.15)
        original(self)

    monkeypatch.setattr(FakeSyncSandbox, "destroy", slow_destroy)
    env = _protected()
    await env.start()
    usages[0].settle_delay = 0.5
    stopping = time.monotonic()
    await env.stop()
    assert time.monotonic() - stopping < 0.3
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    await _wait_for_the_background_cleanup()
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


async def test_an_expiry_cancelled_by_the_teardown_ends_cancelled(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Let the expiry task end cancelled when the teardown it started cancels it, not swallow the cancel.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    env = _protected(lifetime_seconds=0.05)
    await env.start()
    expiry = env._expiry
    assert expiry is not None
    await asyncio.wait({expiry}, timeout=2.0)
    assert expiry.cancelled()
    await env.stop()
    assert usages[0].calls[-2:] == ["stopped", "settle"]


async def test_a_slow_settle_goes_on_after_the_stop_limit(
    fake_sdk: FakeCloud, usages: list[FakeUsage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return from the stop at its limit while a slow settle goes on in the background.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(mosaic, "STOP_TIMEOUT", 0.05)
    env = _protected()
    await env.start()
    usages[0].settle_delay = 0.5
    stopping = time.monotonic()
    await env.stop()
    assert time.monotonic() - stopping < 0.4
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert "settle" not in usages[0].calls
    await _wait_for_the_background_cleanup()
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


async def test_a_refused_create_releases_the_hold(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Release the hold when Mosaic refused the create with a 400 answer.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeMosaicError("400", status=400)
    env = _protected()
    with pytest.raises(SandboxRejectedError):
        await env.start()
    assert usages[0].calls == ["dispatched", "release:SandboxRejectedError"]


async def test_a_lost_create_settles_the_box_found_by_its_tag(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Bind, destroy and settle the box of a create that failed after Mosaic made the box.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.create_error_after_box = True
    env = _protected()
    with pytest.raises(SandboxTransientError):
        await env.start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usages[0].calls == ["dispatched", f"bind:{box.id}", "stopped", "settle"]


async def test_a_cancel_during_a_slow_create_settles_the_hold(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Wait for the cancelled create's box, confirm its shape, destroy it and settle its hold.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_delay = 0.2
    start = asyncio.ensure_future(_protected().start())
    await asyncio.sleep(0.02)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "stopped", "settle"]


async def test_a_late_create_binds_its_box_when_the_confirm_fails(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Bind the cancelled create's box by its id, and still destroy and settle it, when its confirm fails.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_delay = 0.2
    start = asyncio.ensure_future(_protected().start())
    await asyncio.sleep(0.02)
    usage = usages[0]

    def failed_confirm(sandbox: Any) -> None:
        """Fail before the box is bound.

        Args:
            sandbox: The sync sandbox.

        Raises:
            FakeMosaicError: Always.
        """
        usage.calls.append(f"confirm:{sandbox.id}")
        raise FakeMosaicError("500", status=500)

    usage.confirm_created = failed_confirm
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usage.calls == ["dispatched", f"confirm:{box.id}", f"bind:{box.id}", "stopped", "settle"]


async def test_a_lost_create_without_a_listed_box_keeps_the_hold_pending(
    fake_sdk: FakeCloud, usages: list[FakeUsage]
) -> None:
    """Keep the hold pending when a lost create lists no box, because the box may appear after the list.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    with pytest.raises(SandboxTransientError):
        await _protected().start()
    assert usages[0].calls == ["dispatched", "pending"]


@pytest.mark.parametrize(
    "error",
    [
        FakeRateLimitError("429", status=429),
        FakeMosaicError("in flight", status=409, code="idempotency_key_in_flight"),
        FakeMosaicError("in flight", status=422, code="idempotency_key_in_flight"),
    ],
)
async def test_a_retried_create_without_a_listed_box_keeps_the_hold_pending(
    fake_sdk: FakeCloud, usages: list[FakeUsage], error: Exception
) -> None:
    """Keep the hold pending after a final 429 or in-flight answer, because an earlier SDK retry may have started a box.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        error: The create's final SDK error.
    """
    fake_sdk.create_error = error
    with pytest.raises(SandboxError):
        await _protected().start()
    assert usages[0].calls == ["dispatched", "pending"]


async def test_the_lost_create_lookup_lists_ended_boxes(
    fake_sdk: FakeCloud, usages: list[FakeUsage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask Mosaic for destroyed boxes too, so a lost create's box that already ended is settled, not missed.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
        monkeypatch: The pytest monkeypatch fixture.
    """
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.create_error_after_box = True
    original = FakeSandbox.create

    def create_then_end(**params: Any) -> Any:
        """Make the box, mark it destroyed, then fail like a lost create.

        Args:
            **params: The create arguments.

        Returns:
            Never; the create always raises.
        """
        try:
            return original(**params)
        finally:
            for box in fake_sdk.boxes.values():
                box.state = "destroyed"

    monkeypatch.setattr(FakeSandbox, "create", staticmethod(create_then_end))
    with pytest.raises(SandboxTransientError):
        await _protected().start()
    (box,) = fake_sdk.boxes.values()
    assert fake_sdk.list_states == [mosaic._EVERY_STATE]
    assert usages[0].calls == ["dispatched", f"bind:{box.id}", "stopped", "settle"]


async def test_a_rate_limited_create_with_a_failed_list_keeps_the_hold_pending(
    fake_sdk: FakeCloud, usages: list[FakeUsage]
) -> None:
    """Keep the hold of a 429 create pending when the list fails, because an earlier SDK retry may have made a box.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeRateLimitError("429", status=429)
    fake_sdk.list_error = FakeMosaicError("500", status=500)
    with pytest.raises(SandboxTransientError):
        await _protected().start()
    assert usages[0].calls == ["dispatched", "pending"]


async def test_a_refused_create_with_a_listed_box_settles_the_box(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Bind, destroy and settle a box that the list finds after a refused create, never release its hold.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeMosaicError("400", status=400)
    fake_sdk.create_error_after_box = True
    with pytest.raises(SandboxRejectedError):
        await _protected().start()
    (box,) = fake_sdk.boxes.values()
    assert box.state == "destroyed"
    assert usages[0].calls == ["dispatched", f"bind:{box.id}", "stopped", "settle"]


async def test_a_release_without_a_start_error_uses_the_default_reason(usages: list[FakeUsage]) -> None:
    """Release with the default reason, never "NoneType", when no start error exists.

    Args:
        usages: The fake reservations of the test.
    """
    usage = FakeUsage(None, {}, operation_key=None)
    await _protected()._close_usage(usage, [])
    assert usage.calls == ["release:no_box_created"]


async def test_an_unknown_lost_create_keeps_the_hold_pending(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Keep the hold pending only when neither the create nor the box-tag list tells whether a box exists.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    fake_sdk.create_error = FakeMosaicError("lost", code="transport")
    fake_sdk.list_error = FakeMosaicError("500", status=500)
    with pytest.raises(SandboxTransientError):
        await _protected().start()
    assert usages[0].calls == ["dispatched", "pending"]


async def test_a_failed_destroy_still_settles_the_known_box(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Settle a known box without a confirmed destroy, so the adapter charges the whole hold.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    env = _protected()
    await env.start()
    (box,) = fake_sdk.boxes.values()
    fake_sdk.destroy_fails = {box.id}
    await env.stop()
    assert usages[0].calls == ["dispatched", f"confirm:{box.id}", "settle"]


async def test_the_box_is_destroyed_when_its_funded_lifetime_ends(fake_sdk: FakeCloud, usages: list[FakeUsage]) -> None:
    """Destroy and settle the box at its funded lifetime, because Mosaic's TTL counts only idle time.

    Args:
        fake_sdk: The fake Mosaic account.
        usages: The fake reservations of the test.
    """
    env = _protected(lifetime_seconds=0.05)
    await env.start()
    (box,) = fake_sdk.boxes.values()
    for _ in range(200):
        if "settle" in usages[0].calls:
            break
        await asyncio.sleep(0.01)
    assert box.state == "destroyed"
    assert usages[0].calls[-2:] == ["stopped", "settle"]
    await env.stop()
