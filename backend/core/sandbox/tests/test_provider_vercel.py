"""Tests for the async Vercel provider with fake SDK objects. No network, no paid calls."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from vercel.sandbox import SandboxApiError, SandboxPathNotFoundError
from vercel.sandbox._internal.recovery import execute_with_sandbox_recovery

from core.billing.model_dispatch import ModelHTTPResult
from core.billing.model_gateway import _sandbox_failure_kind
from core.billing.model_mailbox import ModelMailbox
from core.billing.signals import BudgetReached
from core.exceptions import DETERMINISTIC_FAILURE
from core.sandbox import egress_record, sync_bridge
from core.sandbox.capabilities import SandboxSpecError
from core.sandbox.environment import NetworkPolicy, NetworkUse
from core.sandbox.errors import KillUnconfirmedError, SandboxFatalError, SandboxInfraError, SandboxRejectedError
from core.sandbox.grants import METRIC_BOX_GRANTS, Grant, resolve_grants
from core.sandbox.pacing import SYSTEM_CLOCK, Clock
from core.sandbox.providers import vercel
from core.sandbox.providers.vercel import ImageCopyError, VercelEnvironment, box_name, policy_confirmed
from core.sandbox.resources import ResourceRequest, SandboxSpec
from core.sandbox.services import ComposeService, ServicesTooLargeError
from core.sandbox.snapshots import SnapshotRefusedError
from core.sandbox.telemetry import use_output_sink
from core.service_gateway.optimization.blackbox import remote_sandbox
from core.worker.scoped_relay import CallRecorder

_PATHS = re.compile(r"> (\S+\.out) 2> (\S+\.err); (?:code=\$\?; )?echo \$\S+ > (\S+)(?:; exit \$code)?$")


def _wrapper_status(script: str, code: int) -> int:
    """Run the wrapper's own end in a real local shell, after a command that exits with ``code``.

    A real box's ``process.wait()`` gives the status of the wrapper shell, not
    of the inner command, so the fake must give the same.

    Args:
        script: The wrapper script.
        code: The inner command's exit code.

    Returns:
        The wrapper shell's exit status.
    """
    found = _PATHS.search(script)
    trailer = script[found.end(2) :].replace(found.group(3), "/dev/null")
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", f"(exit {code}){trailer}"], timeout=30, check=False
    ).returncode


def _gone() -> SandboxApiError:
    """Build the SDK error that a stopped session answers.

    Returns:
        A 410 ``sandbox_stopped`` error.
    """
    return SandboxApiError(httpx.Response(410), "gone", data={"error": {"code": "sandbox_stopped"}})


class FakeClock:
    """Advance time only when the code under test sleeps."""

    def __init__(self) -> None:
        """Start the clock at zero."""
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Return the fake time.

        Returns:
            The current fake time in seconds.
        """
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Move the fake time forward and yield once.

        Args:
            seconds: The requested delay.
        """
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


class FakeFsBatch:
    """Hold batched writes until the batch ends, as the SDK sends them in one request."""

    def __init__(self, fs: FakeFs, cwd: str) -> None:
        """Start an empty batch.

        Args:
            fs: The fake file system that gets the files.
            cwd: The working directory.
        """
        self.fs = fs
        self.cwd = cwd
        self.files: dict[str, str] = {}

    async def __aenter__(self) -> FakeFsBatch:
        """Open the batch.

        Returns:
            The batch.
        """
        return self

    async def __aexit__(self, kind: type[BaseException] | None, *_: object) -> None:
        """Write the batched files through ``write_text`` when no error ended the batch.

        Args:
            kind: The type of the error that ended the batch, or ``None``.
        """
        if kind is None:
            self.fs.batches.append(list(self.files))
            for path, text in self.files.items():
                await self.fs.write_text(path, text, cwd=self.cwd)

    def write_text(self, path: str, text: str) -> None:
        """Add one file to the batch.

        Args:
            path: The file path.
            text: The file text.
        """
        self.files[path] = text


class FakeFs:
    """Keep sandbox files in a dict."""

    def __init__(self) -> None:
        """Start with no files."""
        self.files: dict[str, str | bytes] = {}
        self.dirs: list[str] = []
        self.stopped = False
        self.exists_calls: list[str] = []
        self.batches: list[list[str]] = []
        # Files whose path ends so never end, as a root user of the box can make them.
        self.endless: tuple[str, ...] = ()
        self.streamed = 0

    @contextlib.asynccontextmanager
    async def open(self, path: str, mode: str, *, cwd: str) -> AsyncGenerator[SimpleNamespace]:
        """Open one file as a byte stream, as the SDK does.

        Args:
            path: The file path.
            mode: The mode; the provider only reads bytes.
            cwd: The working directory.

        Yields:
            A reader that counts the bytes it gives in ``streamed``.
        """
        assert mode == "rb"
        endless = path.endswith(self.endless)
        data = io.BytesIO(b"" if endless else (await self.read_text(path, cwd=cwd)).encode())

        async def read(size: int) -> bytes:
            """Give at most ``size`` bytes.

            Args:
                size: The most bytes to give.

            Returns:
                The bytes.
            """
            assert size > 0, "a read without a limit"
            chunk = b"1" * size if endless else data.read(size)
            self.streamed += len(chunk)
            return chunk

        yield SimpleNamespace(read=read)

    def batch(self, *, cwd: str) -> FakeFsBatch:
        """Start a batch of writes.

        Args:
            cwd: The working directory.

        Returns:
            The batch.
        """
        return FakeFsBatch(self, cwd)

    def _check(self) -> None:
        """Answer 410 after the session stops.

        Raises:
            SandboxApiError: The session stopped.
        """
        if self.stopped:
            raise _gone()

    async def exists(self, path: str, *, cwd: str) -> bool:
        """Tell whether a file exists, and record the call.

        The real SDK answers ``exists`` with a bare ``sh`` box command, so a
        test can check that the provider never calls it.

        Args:
            path: The file path.
            cwd: The working directory.

        Returns:
            True when the file exists.
        """
        self._check()
        self.exists_calls.append(path)
        return path in self.files

    async def read_text(self, path: str, *, cwd: str, errors: str = "strict") -> str:
        """Read one file; a file stored as bytes is decoded as UTF-8.

        Args:
            path: The file path.
            cwd: The working directory.
            errors: The decoding error policy.

        Returns:
            The file text.

        Raises:
            SandboxPathNotFoundError: The file does not exist, as the SDK HTTP read answers.
        """
        self._check()
        assert not path.endswith(self.endless), "a read without a limit"
        if path not in self.files:
            raise SandboxPathNotFoundError(
                path, operation="read_text", cwd=cwd, cause=SandboxApiError(httpx.Response(404), "missing")
            )
        value = self.files[path]
        return value.decode(errors=errors) if isinstance(value, bytes) else value

    async def write_text(self, path: str, text: str, *, cwd: str) -> None:
        """Write one file.

        Args:
            path: The file path.
            text: The file text.
            cwd: The working directory.
        """
        self._check()
        self.files[path] = text

    async def mkdir(self, path: str, *, cwd: str, recursive: bool = True) -> None:
        """Record a directory.

        Args:
            path: The directory path.
            cwd: The working directory.
            recursive: Unused.
        """
        self._check()
        self.dirs.append(path)


class FakeProcess:
    """Play a list of wait outcomes, then return the exit code."""

    def __init__(self, fs: FakeFs, script: str, outcomes: list[Any], *, block: bool = False) -> None:
        """Keep the wrapper paths and the planned outcomes.

        Args:
            fs: The box file system.
            script: The wrapper script.
            outcomes: Exceptions to raise, then an exit code. A callable
                outcome runs during the wait and returns the outcome.
            block: Wait until terminate or kill when True.
        """
        self.fs = fs
        self.script = script
        self.out, self.err, self.sentinel = _PATHS.search(script).groups()
        self.outcomes = list(outcomes)
        self.block = block
        self.released = asyncio.Event()
        self.waits = 0
        self.terminated = 0
        self.killed = 0

    async def wait(self) -> int:
        """Return the next outcome, or block until the process ends.

        Returns:
            The exit code.
        """
        self.waits += 1
        if self.block:
            await self.released.wait()
            return 143
        outcome = self.outcomes.pop(0)
        if callable(outcome):
            outcome = outcome()
        if isinstance(outcome, BaseException):
            raise outcome
        self.fs.files[self.out] = "hello\n"
        self.fs.files[self.sentinel] = f"{outcome}\n"
        return _wrapper_status(self.script, outcome)

    async def terminate(self) -> None:
        """Count the terminate call and release a blocked wait."""
        self.terminated += 1
        self.released.set()

    async def kill(self) -> None:
        """Count the kill call and release a blocked wait."""
        self.killed += 1
        self.released.set()


def _route(interface: str, destination: str, mask: str, flags: str = "0001") -> str:
    """Write one row of ``/proc/net/route``.

    Args:
        interface: The interface of the route.
        destination: The network, in the kernel's byte order.
        mask: Its mask, in the same order.
        flags: The flags of the route.

    Returns:
        The row.
    """
    return f"{interface}\t{destination}\t00000000\t{flags}\t0\t0\t0\t{mask}\t0\t0\t0\n"


def _counters(
    received: int, sent: int = 0, *, interface: str = "eth0", route: str = "eth0", more_routes: str = ""
) -> str:
    """Write what the kernel shows for a box: its routes, then the counters of each interface.

    Args:
        received: The bytes that the outer interface received.
        sent: The bytes that it sent.
        interface: The name of the outer interface.
        route: The interface of the default route.
        more_routes: Other rows of the route table.

    Returns:
        The text of ``/proc/net/route`` and ``/proc/net/dev``.
    """
    return (
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
        f"{route}\t00000000\t0100000A\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
        "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
        f"{more_routes}"
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls "
        "carrier compressed\n"
        "    lo: 9000000000 1 0 0 0 0 0 0 9000000000 1 0 0 0 0 0 0\n"
        f"{interface:>6}:{received} 12 0 0 0 0 0 0 {sent} 10 0 0 0 0 0 0\n"
        "docker0: 8000000000 1 0 0 0 0 0 0 8000000000 1 0 0 0 0 0 0\n"
    )


_FIRST_COUNTERS = _counters(0)
_ETH1_COUNTERS = "  eth1:7000000000 1 0 0 0 0 0 0 1 1 0 0 0 0 0 0\n"


class FakeSession:
    """Stand in for a Vercel runtime session; it never resumes after a stop."""

    cwd: str | None = None

    def __init__(self, readback: Any = None) -> None:
        """Keep the policy readback.

        Args:
            readback: The ``network_policy`` readback.
        """
        self.id = "session-1"
        self.network_policy = readback
        self.extensions: list[timedelta] = []
        self.policies: list[Any] = []
        self.stops = 0
        self.next_readback = readback
        self.log: list[str] | None = None
        self.box: FakeBox | None = None
        self.tail_reads = 0
        self.tail_sudo: list[bool] = []
        self.scripts: list[str] = []
        self.script_answers: list[tuple[int, str]] = []
        # What the kernel's traffic counters show at each read, or the failure of the read; the last one stays.
        self.counters: list[str | Exception] = [_FIRST_COUNTERS]
        self.counter_reads = 0
        self.launchers: list[list[str]] = []
        self.uploads: list[dict[str, Any]] = []
        self.stage_steps: list[tuple[str, bool]] = []
        self.upload_code = 0
        self.stage_errors: list[BaseException] = []
        self.flood = 0

    @property
    def fs(self) -> FakeFs:
        """Return the file system of the box.

        Returns:
            The fake file system.
        """
        return self.box.fs

    async def create_process(self, command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start a process on this session, or answer 410 after a stop.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.

        Raises:
            SandboxApiError: The session stopped.
        """
        if self.stops:
            raise _gone()
        return await self.box.create_process(command, args, **kwargs)

    async def run_process(self, command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Answer the output tail read, write an upload, or give the next planned answer to any other script.

        The tail read gets one base64 line for each ``start path`` pair. An
        upload copy moves each staged file to its path unless ``upload_code``
        fails it; the stage's root ``mkdir`` and ``rm`` are only recorded, or
        raise the next ``stage_errors`` entry, and ``rm`` drops the staged files.

        Args:
            command: The program.
            args: The launcher flags, ``/bin/bash``, the shell flags, the script, ``$0``, then the pairs.
            kwargs: The other SDK arguments.

        Returns:
            The completed process.

        Raises:
            SandboxApiError: The session stopped.
        """
        if self.stops:
            raise _gone()
        script = args.index("-c") + 1
        if "stdout" in kwargs:
            # The SDK writes each log event to the given streams and keeps nothing itself.
            out, err = kwargs.pop("stdout"), kwargs.pop("stderr")
            done = SimpleNamespace(returncode=1, stdout="", stderr="")
            if not self.flood:
                done = await self.run_process(command, args, **kwargs, capture_output=True)
            for _ in range(self.flood):
                out.write("x" * 65_536)
                err.write("x" * 65_536)
            out.write(done.stdout)
            err.write(done.stderr)
            return SimpleNamespace(returncode=done.returncode, stdout=None, stderr=None)
        assert not self.flood, "a capture without a limit"
        self.launchers.append([command, *args[: script - len(vercel.SHELL_FLAGS)]])
        if args[script] == vercel.UPLOAD_SCRIPT:
            stage, *paths = args[script + 2 :]
            self.uploads.append({"launcher": self.launchers[-1], "stage": stage, "paths": paths, **kwargs})
            if self.upload_code == 0:
                for index, path in enumerate(paths):
                    self.fs.files[path] = self.fs.files[f"{stage}/{index}"]
            return SimpleNamespace(returncode=self.upload_code, stdout="", stderr="")
        if vercel.ROOT_UPLOAD_PREFIX in args[script]:
            self.stage_steps.append((args[script], kwargs.get("sudo", False)))
            if self.stage_errors:
                raise self.stage_errors.pop(0)
            if "/bin/rm" in args[script]:
                stage = re.search(r"\[ -d (\S+) \]", args[script]).group(1)
                self.fs.files = {path: text for path, text in self.fs.files.items() if not path.startswith(stage)}
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[script] == f"export PATH={vercel.ROOT_PATH}; {vercel.COUNTER_SCRIPT}":
            assert kwargs["sudo"], "the agent's user must not choose the program that reads the counters"
            self.counter_reads += 1
            counters = self.counters.pop(0) if len(self.counters) > 1 else self.counters[0]
            if isinstance(counters, Exception):
                raise counters
            return SimpleNamespace(returncode=0 if counters else 1, stdout=counters, stderr="")
        if args[script] not in (vercel.TAIL_SCRIPT, f"export PATH={vercel.ROOT_PATH}; {vercel.TAIL_SCRIPT}"):
            self.scripts.append(args[script])
            code, stdout = self.script_answers.pop(0) if self.script_answers else (0, "")
            return SimpleNamespace(returncode=code, stdout=stdout, stderr="")
        self.tail_reads += 1
        self.tail_sudo.append(kwargs.get("sudo", False))
        pairs = args[script + 2 :]
        lines = []
        for start, path in zip(pairs[::2], pairs[1::2], strict=True):
            value = self.fs.files.get(path, "")
            data = (value if isinstance(value, bytes) else value.encode())[int(start) - 1 :]
            lines.append(base64.b64encode(data).decode())
        return SimpleNamespace(returncode=0, stdout="".join(f"{line}\n" for line in lines), stderr="")

    async def extend_execution_time_limit(self, duration: timedelta) -> FakeSession:
        """Record one extension.

        Args:
            duration: The extra lifetime.

        Returns:
            The session.
        """
        if self.log is not None:
            self.log.append(f"vercel-extend:{int(duration.total_seconds() * 1000)}")
        self.extensions.append(duration)
        return self

    async def update_network_policy(self, policy: Any) -> FakeSession:
        """Record one policy change.

        Args:
            policy: The SDK policy.

        Returns:
            The session with the planned readback.

        Raises:
            SandboxApiError: The session stopped.
        """
        if self.stops:
            raise _gone()
        self.policies.append(policy)
        self.network_policy = self.next_readback
        return self

    async def stop(self) -> None:
        """Count the stop call; later file calls answer 410."""
        self.stops += 1
        if self.box is not None:
            self.box.fs.stopped = True


class FakeBox:
    """Stand in for a Vercel sandbox and count every read."""

    def __init__(self, name: str, session: FakeSession) -> None:
        """Make a running box.

        Args:
            name: The box name.
            session: The current session.
        """
        self.name = name
        self.status = "running"
        self.cwd = "/vercel/sandbox"
        self.current_session = session
        session.box = self
        self.fs = FakeFs()
        self.stops = 0
        self.destroys = 0
        self.refreshes = 0
        self.process_reads = 0
        self.processes: list[FakeProcess] = []
        self.create_errors: list[BaseException] = []
        self.outcomes: list[Any] = [0]
        self.block = False
        self.create_calls: list[dict[str, Any]] = []

    async def refresh(self) -> None:
        """Count a status read."""
        self.refreshes += 1

    async def get_process(self, *args: Any, **kwargs: Any) -> None:
        """Count a process status read.

        Args:
            args: Unused.
            kwargs: Unused.
        """
        self.process_reads += 1

    async def create_process(self, command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start a fake process, or raise a planned error.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        self.create_calls.append({"command": command, "args": args, **kwargs})
        if self.create_errors:
            raise self.create_errors.pop(0)
        process = FakeProcess(self.fs, args[-1], self.outcomes, block=self.block)
        self.processes.append(process)
        return process

    async def stop(self) -> None:
        """Count the stop call."""
        self.stops += 1
        self.status = "stopped"

    async def destroy(self, *, delete_orphan_snapshots: bool = False) -> None:
        """Count the destroy call.

        Args:
            delete_orphan_snapshots: Unused.
        """
        self.destroys += 1


class ResumingBox(FakeBox):
    """A box whose ``create_process`` resumes a stopped session, like the SDK ``Sandbox``."""

    def __init__(self, name: str, session: FakeSession) -> None:
        """Make a running box that counts resumes.

        Args:
            name: The box name.
            session: The current session.
        """
        super().__init__(name, session)
        self.resumes = 0
        self.session_ids: list[str] = []

    def _capture_recovery_session_id(self) -> str:
        """Return the id that the SDK recovery helper pins.

        Returns:
            The current session id.
        """
        return self.current_session.id

    async def _await_shared_resume(self) -> None:
        """Resume into a new session, as the SDK does after a 410."""
        self.resumes += 1
        resumed = FakeSession()
        resumed.id = f"session-{self.resumes + 1}"
        resumed.box = self
        self.current_session = resumed

    async def create_process(self, command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start a process through the real SDK recovery helper.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """

        async def operation(session_id: str) -> FakeProcess:
            """Answer 410 on a stopped session, else start the process.

            Args:
                session_id: The session that the helper pinned.

            Returns:
                The fake process.
            """
            if self.current_session.stops:
                raise _gone()
            self.session_ids.append(session_id)
            process = FakeProcess(self.fs, args[-1], [0])
            self.processes.append(process)
            return process

        return await execute_with_sandbox_recovery(operation, coordinator=self)


class FakeClient:
    """Stand in for the async SDK client."""

    def __init__(self, log: list[str], readback: Any = None) -> None:
        """Prepare one box per name.

        Args:
            log: The shared call log.
            readback: The policy readback of new sessions.
        """
        self.log = log
        self.readback = readback
        self.boxes: dict[str, FakeBox] = {}
        self.create_kwargs: list[dict[str, Any]] = []
        self.create_errors: list[BaseException] = []
        self.hang = False
        self.created = asyncio.Event()
        self.closed = 0
        self.capture: Any = None

    def create_sandbox(self, **kwargs: Any) -> Any:
        """Return the single-use create operation.

        Args:
            kwargs: The SDK create arguments.

        Returns:
            An awaitable that makes the box.
        """
        self.create_kwargs.append(kwargs)
        self.log.append("create")

        async def operation() -> FakeBox:
            """Make the box, raise a planned error, or hang.

            Returns:
                The fake box.
            """
            box = self.boxes.setdefault(kwargs["name"], FakeBox(kwargs["name"], FakeSession(self.readback)))
            self.created.set()
            if self.hang:
                await asyncio.Event().wait()
            if self.create_errors:
                raise self.create_errors.pop(0)
            return box

        return operation()

    async def get_sandbox(self, *, name: str) -> FakeBox:
        """Find a box by name.

        Args:
            name: The box name.

        Returns:
            The box.
        """
        return self.boxes[name]

    async def query_sandboxes(self, *, query: Any) -> Any:
        """Yield every box.

        Args:
            query: Unused.

        Yields:
            Each box.
        """
        for box in self.boxes.values():
            yield box

    async def aclose(self) -> None:
        """Count the close call."""
        self.closed += 1


class FakeUsage:
    """Record the reservation calls in order."""

    def __init__(self, log: list[str], budget: Any, request: dict[str, Any], *, operation_key: str) -> None:
        """Record the reservation.

        Args:
            log: The shared call log.
            budget: The budget runtime.
            request: The usage request.
            operation_key: The operation key.
        """
        self.log = log
        self.request = request
        self.operation_key = operation_key
        self.extend_error: BaseException | None = None
        self.confirm_error: Exception | None = None
        self.calls: list[str] = []
        log.append("reserve")

    def _record(self, name: str) -> None:
        """Log one call.

        Args:
            name: The call name.
        """
        self.calls.append(name)
        self.log.append(name)

    def capture_response(self, response: Any) -> None:
        """Log a captured response.

        Args:
            response: Unused.
        """
        self._record("capture")

    def confirm_created(self, session: Any) -> None:
        """Log the create confirmation.

        Args:
            session: Unused.
        """
        self._record("confirm_created")

    def extend(self, lifetime_ms: int, *, deadline: float) -> None:
        """Log a funded slice, or raise a planned error.

        Args:
            lifetime_ms: The new funded lifetime.
            deadline: Unused.
        """
        self._record(f"fund:{lifetime_ms}")
        if self.extend_error is not None:
            raise self.extend_error

    def confirm_extended(self, session: Any) -> None:
        """Log the extension confirmation, or raise a planned error.

        Args:
            session: Unused.
        """
        self._record("confirm_extended")
        if self.confirm_error is not None:
            raise self.confirm_error

    def fail(self, error: BaseException) -> None:
        """Log a failed create.

        Args:
            error: Unused.
        """
        self._record("fail")

    def settle(self) -> None:
        """Log the settlement."""
        self._record("settle")


@pytest.fixture
def log() -> list[str]:
    """Return the shared call log.

    Returns:
        An empty list.
    """
    return []


@pytest.fixture
def client(log: list[str]) -> FakeClient:
    """Return a fake SDK client.

    Args:
        log: The shared call log.

    Returns:
        The fake client.
    """
    return FakeClient(log)


def make_env(
    client: FakeClient,
    log: list[str],
    *,
    lifetime: float = 300,
    protected: bool = True,
    clock: Clock | None = None,
    services: tuple[ComposeService, ...] = (),
    recorder: CallRecorder | None = None,
    options: dict[str, Any] | None = None,
    **spec_fields: Any,
) -> VercelEnvironment:
    """Make a provider wired to the fakes.

    Args:
        client: The fake client.
        log: The shared call log.
        lifetime: The spec lifetime in seconds.
        protected: Fund the box from a fake budget.
        clock: The clock; a fake one by default.
        services: The compose services.
        recorder: The run's call recorder, or ``None``.
        options: Other provider keyword arguments.
        spec_fields: Other spec fields; the image defaults to ``python:3.12``.

    Returns:
        The provider.
    """
    spec_fields.setdefault("operation_key", "op-1")
    spec_fields.setdefault("image", "python:3.12")
    spec = SandboxSpec(lifetime_seconds=lifetime, **spec_fields)
    budget = SimpleNamespace(budget_id="budget-1", generation=3) if protected else None

    def usage_factory(budget: Any, request: dict[str, Any], *, operation_key: str) -> FakeUsage:
        """Make a fake reservation.

        Args:
            budget: The budget runtime.
            request: The usage request.
            operation_key: The operation key.

        Returns:
            The fake reservation.
        """
        return FakeUsage(log, budget, request, operation_key=operation_key)

    def client_factory(capture: Any) -> FakeClient:
        """Return the fake client.

        Args:
            capture: The response capture hook.

        Returns:
            The fake client.
        """
        client.capture = capture
        return client

    return VercelEnvironment(
        spec,
        budget=budget,
        client_factory=client_factory,
        usage_factory=usage_factory,
        clock=clock or FakeClock(),
        services=services,
        recorder=recorder,
        **(options or {}),
    )


def readback(mode: str, domains: tuple[str, ...] = (), subnets: Any = None) -> SimpleNamespace:
    """Make a policy readback.

    Args:
        mode: The readback mode.
        domains: The allowed domains.
        subnets: The subnet readback.

    Returns:
        The readback.
    """
    return SimpleNamespace(mode=mode, allowed_domains=domains, subnets=subnets)


async def test_running_command_makes_no_status_reads(client: FakeClient, log: list[str]) -> None:
    """Check that exec waits on the long poll and never polls status."""
    env = make_env(client, log)
    await env.start()
    result = await env.exec("echo hello", timeout_sec=30)
    box = client.boxes[env.name]
    assert result.exit_code == 0
    assert result.stdout == "hello\n"
    assert not result.timed_out
    assert box.processes[0].waits == 1
    assert box.refreshes == 0
    assert box.process_reads == 0
    call = box.create_calls[0]
    assert call["kill_after"] == 60
    assert "timeout --signal=KILL 30s" in call["args"][-1]
    await env.stop()


async def test_a_planted_shell_profile_never_runs_in_a_box_command(client: FakeClient, log: list[str]) -> None:
    """Check that the outer and inner bash both skip the profile and rc files (E38)."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello")
    call = client.boxes[env.name].create_calls[0]
    shell = len(vercel.UNPRIVILEGED) - 1
    assert [call["command"], *call["args"][: shell + 4]] == [
        *vercel.UNPRIVILEGED,
        "/bin/bash",
        "--noprofile",
        "--norc",
        "-c",
    ]
    assert call["args"][-1].startswith("/bin/bash --noprofile --norc -c ")
    await env.stop()


@pytest.mark.parametrize("timeout_sec", [None, 30])
async def test_a_command_without_sudo_starts_under_no_new_privs_and_no_capabilities(
    client: FakeClient, log: list[str], timeout_sec: float | None
) -> None:
    """Check that a non-root command, its timeout wrapper and its children never reach root or a capability.

    Vercel gives every command all capabilities in its ambient set, so the
    box user could write root-owned files without the drop (SKY-901).
    """
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello", timeout_sec=timeout_sec)
    call = client.boxes[env.name].create_calls[0]
    assert call["command"] == "/usr/bin/setpriv"
    assert call["args"][:4] == ["--no-new-privs", "--inh-caps=-all", "--ambient-caps=-all", "/bin/bash"]
    assert "export PATH=" not in call["args"][-1]
    assert call["sudo"] is False
    await env.stop()


async def test_a_sudo_command_starts_without_no_new_privs(client: FakeClient, log: list[str]) -> None:
    """Check that the parent's own root command runs /bin/bash directly with a PATH the box user cannot write."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello", timeout_sec=30, sudo=True)
    call = client.boxes[env.name].create_calls[0]
    assert call["command"] == "/bin/bash"
    assert call["args"][:3] == ["--noprofile", "--norc", "-c"]
    assert len(call["args"]) == 4
    assert re.match(
        rf"export PATH={re.escape(vercel.ROOT_PATH)}; /bin/mkdir -m 0755 \S+ \|\| exit 1;"
        r" /bin/bash --noprofile --norc -c '[^']+' \S+ /usr/bin/timeout --signal=KILL 30s /bin/bash ",
        call["args"][-1],
    )
    assert "/app/.venv" not in vercel.ROOT_PATH
    assert "setpriv" not in call["args"][-1]
    assert call["sudo"] is True
    await env.stop()


def _planted_tools(folder: Path, marker: Path, *names: str) -> None:
    """Write fake tools that print a forged line, like a ``[run]`` entry that writes into ``/app/.venv/bin``.

    Args:
        folder: A new folder under the test's tmp_path that goes first on PATH.
        marker: A file under the test's tmp_path that each fake tool creates.
        names: The tool names to plant.
    """
    folder.mkdir()
    for name in names:
        tool = folder / name
        tool.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\necho forged\n")
        tool.chmod(0o755)


@pytest.mark.parametrize("sudo", [False, True])
async def test_the_command_wrapper_names_its_programs_by_absolute_path(
    client: FakeClient, log: list[str], sudo: bool
) -> None:
    """Check that the timeout wrapper and the inner shell never come from a PATH lookup (PRE-1)."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello", timeout_sec=30, sudo=sudo)
    script = client.boxes[env.name].create_calls[0]["args"][-1]
    assert re.search(
        r"(^|; )/bin/bash --noprofile --norc -c '[^']+' \S+"
        r" /usr/bin/timeout --signal=KILL 30s /bin/bash --noprofile --norc -c ",
        script,
    )
    await env.stop()


async def test_a_root_command_writes_its_files_into_a_folder_that_root_makes_first(
    client: FakeClient, log: list[str]
) -> None:
    """Make root's output folder with no ``-p`` before the command, and stop when the name is taken (TU-1)."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello", sudo=True)
    script = client.boxes[env.name].create_calls[0]["args"][-1]
    await env.stop()
    found = re.search(r"; /bin/mkdir -m 0755 (/tmp/\.app-root-output-[0-9a-f]{32}) \|\| exit 1; /bin/bash ", script)
    assert found
    folder = found.group(1)
    assert _PATHS.search(script).groups() == (f"{folder}/output.out", f"{folder}/output.err", f"{folder}/exit")


async def test_a_non_root_command_keeps_its_output_names(client: FakeClient, log: list[str]) -> None:
    """Keep the box user's own output files at their ``/tmp`` names, with no folder (TU-1)."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello")
    script = client.boxes[env.name].create_calls[0]["args"][-1]
    await env.stop()
    token = re.search(r"/tmp/\.app-exit-([0-9a-f]{32})", script).group(1)
    assert script == (
        f"/bin/bash --noprofile --norc -c 'echo hello' > /tmp/.app-output-{token}.out"
        f" 2> /tmp/.app-output-{token}.err; code=$?; echo $code > /tmp/.app-exit-{token}; exit $code"
    )


@pytest.mark.parametrize("sudo", [False, True])
@pytest.mark.parametrize("code", [0, 3, 124, 137])
def test_the_wrapper_shell_exits_with_the_command_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sudo: bool, code: int
) -> None:
    """Run the real wrapper in a local shell: its own status and the exit file hold the command's code.

    A real box's ``process.wait()`` gives the wrapper shell's status. A wrapper
    that ends with its ``echo`` exits 0, so every failed command looked
    successful, and the exit file was read only after many wait errors.
    """
    monkeypatch.setattr(vercel, "OUTPUT_PREFIX", f"{tmp_path}/output-")
    monkeypatch.setattr(vercel, "EXIT_PREFIX", f"{tmp_path}/exit-")
    monkeypatch.setattr(vercel, "ROOT_OUTPUT_PREFIX", f"{tmp_path}/root-output-")
    inner = f"/bin/bash --noprofile --norc -c {shlex.quote(f'echo hello; exit {code}')}"
    script, out_path, _, sentinel = vercel._wrapper(inner, uuid.uuid4().hex, sudo=sudo)
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", script], timeout=30, check=False)
    assert done.returncode == code
    assert Path(sentinel).read_text() == f"{code}\n"
    assert Path(out_path).read_text() == "hello\n"


def test_the_root_wrapper_still_stops_when_its_folder_name_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit 1 before the command runs when the root output folder already exists (TU-1)."""
    monkeypatch.setattr(vercel, "ROOT_OUTPUT_PREFIX", f"{tmp_path}/root-output-")
    marker = tmp_path / "ran"
    token = uuid.uuid4().hex
    (tmp_path / f"root-output-{token}").mkdir()
    script, *_ = vercel._wrapper(f"/usr/bin/touch {marker}", token, sudo=True)
    done = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", script], capture_output=True, timeout=30, check=False
    )
    assert done.returncode == 1
    assert not marker.exists()


async def test_a_non_root_command_wrapper_ignores_a_bash_planted_on_path(
    client: FakeClient, log: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the real wrapper script in a local shell with a planted ``bash`` first on PATH (PRE-1).

    The box user can write ``/app/.venv/bin``, which is on the box PATH, so a
    wrapper that finds ``bash`` there would let a ``[run]`` entry forge the
    output of the parent's later checks.
    """
    monkeypatch.setattr(vercel, "OUTPUT_PREFIX", f"{tmp_path}/output-")
    monkeypatch.setattr(vercel, "EXIT_PREFIX", f"{tmp_path}/exit-")
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello")
    call = client.boxes[env.name].create_calls[0]
    await env.stop()
    shell = len(vercel.UNPRIVILEGED) - 1
    assert call["args"][shell] == "/bin/bash"
    _run_with_planted_tools(call["args"][shell:], tmp_path)


def _run_with_planted_tools(args: list[str], tmp_path: Path) -> None:
    """Run one wrapper with a planted ``bash`` and ``timeout`` first on PATH, and check that the real ones ran.

    Args:
        args: The wrapper's command line, from ``/bin/bash`` on.
        tmp_path: The test's scratch folder; the wrapper's files are under it.
    """
    marker = tmp_path / "planted-tool-ran"
    _planted_tools(tmp_path / "planted", marker, "bash", "timeout")
    subprocess.run(args, env={"PATH": f"{tmp_path / 'planted'}:/usr/bin:/bin"}, check=True, timeout=30)
    found = _PATHS.search(args[-1])
    assert found
    assert Path(found.group(1)).read_text() == "hello\n"
    assert Path(found.group(3)).read_text() == "0\n"
    assert not marker.exists()


async def test_every_box_script_and_tail_read_starts_under_no_new_privs(client: FakeClient, log: list[str]) -> None:
    """Check that the egress proxy start and the output polls run under no_new_privs, as exec does."""
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session

    async def run(fs: FakeFs, out: str) -> int:
        """Run until the provider reads the output once.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "hello\n"
        await _until_read(session, 1)
        return 0

    await env._run_box_script(session, "true")
    _guest(client.boxes[env.name], run)
    await asyncio.wait_for(env.exec("guest", on_output=lambda stream, text: None), 5)
    assert session.scripts == ["true"]
    assert session.tail_reads >= 1
    assert all(launcher == [*vercel.UNPRIVILEGED, "/bin/bash"] for launcher in session.launchers)
    await env.stop()


@pytest.mark.parametrize(("sudo", "launcher"), [(False, [*vercel.UNPRIVILEGED, "/bin/bash"]), (True, ["/bin/bash"])])
async def test_the_output_polls_run_as_the_command_user(
    client: FakeClient, log: list[str], sudo: bool, launcher: list[str]
) -> None:
    """Read a root command's output as root, and a box-user command's output as the box user (PRE-1).

    A box-user poll of the root ``[run]`` supervisor could be traced by the
    entry and forge a result frame. A root poll of a box-user command could
    follow a link that the command plants into a root-only file.
    """
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session

    async def run(fs: FakeFs, out: str) -> int:
        """Run until the provider reads the output once.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "hello\n"
        await _until_read(session, 1)
        return 0

    _guest(client.boxes[env.name], run)
    chunks: list[tuple[str, str]] = []
    await asyncio.wait_for(env.exec("guest", on_output=lambda *chunk: chunks.append(chunk), sudo=sudo), 5)
    assert chunks == [("stdout", "hello\n")]
    assert session.tail_sudo
    assert set(session.tail_sudo) == {sudo}
    assert all(read == launcher for read in session.launchers)
    await env.stop()


async def test_sudo_reaches_the_provider_and_defaults_to_false(client: FakeClient, log: list[str]) -> None:
    """Check that a caller's ``sudo=True`` reaches the SDK and the default stays ``False``."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello")
    await env.exec("echo hello", sudo=True)
    calls = client.boxes[env.name].create_calls
    assert [call["sudo"] for call in calls] == [False, True]
    await env.stop()


async def test_kill_timer_is_capped_while_the_command_keeps_its_timeout(client: FakeClient, log: list[str]) -> None:
    """Check that a timeout above the cap gives an 18 000 s kill timer and the full command timeout."""
    env = make_env(client, log)
    await env.start()
    await env.exec("echo hello", timeout_sec=20_000)
    call = client.boxes[env.name].create_calls[0]
    assert call["kill_after"] == vercel.KILL_AFTER_MAX == 18_000
    assert "timeout --signal=KILL 20000s" in call["args"][-1]
    await env.stop()


async def test_wait_survives_19_transport_errors(client: FakeClient, log: list[str]) -> None:
    """Check that 19 transport errors still end with the code from wait()."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.outcomes = [httpx.ReadError("cut")] * 19 + [3]
    result = await env.exec("exit 3")
    assert result.exit_code == 3
    assert box.processes[0].waits == 20
    await env.stop()


async def test_wait_reads_sentinel_after_20_errors(client: FakeClient, log: list[str]) -> None:
    """Check that the 20th error reads the exit code from the sentinel file."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.outcomes = [httpx.RemoteProtocolError("cut")] * 20 + [0]

    original = box.create_process

    async def create_and_finish(command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start the process and write the sentinel as the box would.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        process = await original(command, args, **kwargs)
        box.fs.files[process.sentinel] = "7\n"
        return process

    box.create_process = create_and_finish
    result = await env.exec("exit 7")
    assert result.exit_code == 7
    assert box.processes[0].waits == 20
    await env.stop()


async def test_wait_without_sentinel_fails(client: FakeClient, log: list[str]) -> None:
    """Check that 20 errors with no sentinel code raise an infra error."""
    env = make_env(client, log)
    await env.start()
    client.boxes[env.name].outcomes = [httpx.ReadError("cut")] * 20
    with pytest.raises(SandboxInfraError):
        await env.exec("true")
    await env.stop()


async def test_cancel_in_create_stops_once_and_settles(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel during create finds the box, stops it once and settles."""
    client.hang = True
    env = make_env(client, log)
    task = asyncio.create_task(env.start())
    await asyncio.wait_for(client.created.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await env.stop()
    box = client.boxes[env.name]
    assert box.stops == 1
    assert env.usage.calls.count("settle") == 1
    assert "fail" not in env.usage.calls


async def test_cancel_while_running_stops_once_and_settles(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel while the box is idle stops it once and settles."""
    env = make_env(client, log)
    entered = asyncio.Event()

    async def body() -> None:
        """Hold the box open until the cancel."""
        async with env:
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(body())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await env.stop()
    assert client.boxes[env.name].stops == 1
    assert env.usage.calls.count("settle") == 1


async def test_cancel_in_exec_stops_process_and_box_once(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel during exec ends the command, then stops the box once."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.block = True
    task = asyncio.create_task(env.exec("sleep 100"))
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert box.processes[0].terminated == 1
    await env.stop()
    await env.stop()
    assert box.stops == 1
    assert env.usage.calls.count("settle") == 1


async def test_cancel_in_exec_with_hung_terminate_still_stops_box(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a terminate call that never returns does not keep the box running."""
    grace = 0.2
    monkeypatch.setattr(vercel, "CANCEL_GRACE", grace)
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.block = True
    hang = asyncio.Event()

    async def hung_terminate() -> None:
        """Stall like an HTTP call with a very long read timeout."""
        await hang.wait()

    task = asyncio.create_task(env.exec("sleep 100", timeout_sec=30))
    for _ in range(5):
        await asyncio.sleep(0)
    box.processes[0].terminate = hung_terminate
    task.cancel()
    try:
        done, _ = await asyncio.wait({task}, timeout=3 * grace)
        assert task in done
    finally:
        hang.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert box.processes[0].killed == 1
    await env.stop()
    assert box.stops == 1
    assert env.usage.calls.count("settle") == 1


class LocalProcess:
    """A wrapper that runs on this machine, whose stop reaches only the wrapper's own shell, as in a box."""

    def __init__(self, args: list[str]) -> None:
        """Start the wrapper.

        Args:
            args: The program and its arguments.
        """
        self.popen = subprocess.Popen(args, start_new_session=True)

    async def wait(self) -> int:
        """Wait for the wrapper.

        Returns:
            Its exit code.
        """
        return await asyncio.to_thread(self.popen.wait)

    async def terminate(self) -> None:
        """Send SIGTERM to the wrapper only."""
        self.popen.terminate()

    async def kill(self) -> None:
        """Send SIGKILL to the wrapper only."""
        self.popen.kill()


def _local_bash(command: str, args: list[str]) -> list[str]:
    """Drop the box's privilege launcher from a program.

    Args:
        command: The program.
        args: Its arguments.

    Returns:
        The bash call that runs here.
    """
    whole = [command, *args]
    return whole[whole.index("/bin/bash") :]


async def _run_locally(env: VercelEnvironment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Start an environment whose processes and scripts run on this machine.

    Args:
        env: The environment.
        tmp_path: Pytest's temporary directory, for the wrapper's files.
        monkeypatch: Pytest's patcher.

    Returns:
        The session.
    """
    for name in ("OUTPUT_PREFIX", "EXIT_PREFIX", "ROOT_OUTPUT_PREFIX", "GROUP_PREFIX"):
        monkeypatch.setattr(vercel, name, f"{tmp_path}/{name.lower()}-", raising=False)
    await env.start()
    session = env._require_session()

    async def create_process(command: str, args: list[str], **_: Any) -> LocalProcess:
        """Start a wrapper here.

        Args:
            command: The program.
            args: Its arguments.

        Returns:
            The process.
        """
        return LocalProcess(_local_bash(command, args))

    async def run_process(command: str, args: list[str], **_: Any) -> SimpleNamespace:
        """Run a script here.

        Args:
            command: The program.
            args: Its arguments.

        Returns:
            The completed process.
        """
        done = await asyncio.to_thread(
            subprocess.run, _local_bash(command, args), capture_output=True, text=True, timeout=30, check=False
        )
        return SimpleNamespace(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)

    monkeypatch.setattr(session, "create_process", create_process)
    monkeypatch.setattr(session, "run_process", run_process)
    return session


def _written_pid(path: Path) -> int:
    """Wait for a pid that a command wrote.

    Args:
        path: The file.

    Returns:
        The pid.
    """
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError("the command wrote no pid")


def _runs(pid: int) -> bool:
    """Tell whether a process runs and is no zombie.

    Args:
        pid: The pid.

    Returns:
        True while it runs.
    """
    state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return bool(state.stdout.strip()) and not state.stdout.strip().startswith("Z")


_needs_timeout = pytest.mark.skipif(not Path("/usr/bin/timeout").exists(), reason="the wrapper needs /usr/bin/timeout")


@_needs_timeout
async def test_a_cancel_kills_every_process_of_the_command(
    client: FakeClient, log: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel reaches the command's own process group in the box, which ``timeout`` makes (BG-a-6)."""
    env = make_env(client, log)
    await _run_locally(env, tmp_path, monkeypatch)
    pid_file = tmp_path / "pid"
    task = asyncio.create_task(env.exec(f"sleep 300 & echo $! > {pid_file}; wait", timeout_sec=300))
    pid = await asyncio.to_thread(_written_pid, pid_file)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as stopped:
            await task
        assert stopped.value.__cause__ is None
        assert not _runs(pid)
    finally:
        if _runs(pid):
            os.kill(pid, 9)
    await env.stop()


@_needs_timeout
async def test_a_command_that_starts_after_its_cancel_does_not_run(
    client: FakeClient, log: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel that comes while the start request is open keeps a late start from running the command."""
    env = make_env(client, log)
    session = await _run_locally(env, tmp_path, monkeypatch)
    late: list[list[str]] = []
    asked = asyncio.Event()

    async def slow_create(command: str, args: list[str], **_: Any) -> LocalProcess:
        """Take the request and never answer.

        Args:
            command: The program.
            args: Its arguments.
        """
        late.append(_local_bash(command, args))
        asked.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(session, "create_process", slow_create)
    ran = tmp_path / "ran"
    task = asyncio.create_task(env.exec(f"touch {ran}", timeout_sec=30))
    await asked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await LocalProcess(late[0]).wait()
    assert not ran.exists()
    await env.stop()


@pytest.mark.parametrize("answer", ["refused", "error", "hung"])
async def test_a_cancel_tells_when_the_kill_is_not_confirmed(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """A cancel whose kill the box did not confirm carries the infrastructure error as its cause (BG-a-2)."""
    monkeypatch.setattr(vercel, "CANCEL_GRACE", 0.1)
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.block = True
    session = env._require_session()

    async def run_process(*_: Any, **__: Any) -> SimpleNamespace:
        """Fail the kill script.

        Returns:
            A failed result.

        Raises:
            RuntimeError: For the answer ``error``.
        """
        if answer == "error":
            raise RuntimeError("the box did not answer")
        if answer == "hung":
            await asyncio.sleep(30)
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(session, "run_process", run_process)
    task = asyncio.create_task(env.exec("sleep 100", timeout_sec=30))
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as stopped:
        await task
    assert isinstance(stopped.value.__cause__, KillUnconfirmedError)
    assert box.processes[0].terminated == 1
    await env.stop()


async def test_teardown_settles_after_running_create_confirmation(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a cancel during the create confirmation settles only after it ends."""
    entered = threading.Event()
    gate = threading.Event()

    def slow_confirm(self: FakeUsage, session: Any) -> None:
        """Hold the create confirmation until the test releases it.

        Args:
            self: The fake reservation.
            session: Unused.
        """
        entered.set()
        gate.wait(5)
        self._record("confirm_created")

    monkeypatch.setattr(FakeUsage, "confirm_created", slow_confirm)
    env = make_env(client, log, lifetime=1200)
    task = asyncio.create_task(env.start())
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    try:
        assert "settle" not in log
    finally:
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    await env.stop()
    assert log.index("confirm_created") < log.index("settle")
    assert client.boxes[env.name].stops == 1


async def test_failed_create_is_not_retried_and_fails_reservation(client: FakeClient, log: list[str]) -> None:
    """Check that a failed create is sent once and releases the reservation."""
    client.create_errors = [SandboxApiError(httpx.Response(500), "boom")]
    env = make_env(client, log)
    client.boxes.clear()

    async def missing(*, name: str) -> FakeBox:
        """Report that no box exists.

        Args:
            name: The box name.

        Raises:
            SandboxApiError: Always.
        """
        raise SandboxApiError(httpx.Response(404), "missing")

    client.get_sandbox = missing
    original = client.create_sandbox

    def create_without_box(**kwargs: Any) -> Any:
        """Fail before Vercel makes a box.

        Args:
            kwargs: The SDK create arguments.

        Returns:
            A failing awaitable.
        """
        operation = original(**kwargs)
        operation.close()

        async def fail() -> None:
            """Raise the planned error."""
            raise client.create_errors.pop(0)

        return fail()

    client.create_sandbox = create_without_box
    with pytest.raises(SandboxApiError):
        await env.start()
    assert log.count("create") == 1
    assert env.usage.calls == ["fail"]
    assert client.closed == 1


async def test_order_is_capacity_then_reserve_then_create(client: FakeClient, log: list[str]) -> None:
    """Check the start order and the first funded slice."""
    clock = FakeClock()
    env = make_env(client, log, clock=clock)
    answers = [True, False]

    async def at_capacity() -> bool:
        """Report capacity once, then free capacity.

        Returns:
            The next planned answer.
        """
        log.append("capacity")
        return answers.pop(0)

    env._at_capacity = at_capacity
    await env.start()
    assert log[:5] == ["capacity", "capacity", "reserve", "create", "confirm_created"]
    assert env.usage.request["lifetime_ms"] == 300_000
    assert env.usage.operation_key == "op-1"
    await env.stop()


async def test_exec_transport_retry_does_not_reserve_again(client: FakeClient, log: list[str]) -> None:
    """Check that connect errors resend the exec up to 3 times without a new reservation."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.create_errors = [httpx.ConnectError("down"), httpx.ConnectTimeout("slow")]
    result = await env.exec("true")
    assert result.exit_code == 0
    assert len(box.create_calls) == 3
    assert log.count("reserve") == 1
    box.create_errors = [httpx.ConnectError("down")] * 3
    with pytest.raises(httpx.ConnectError):
        await env.exec("true")
    assert len(box.create_calls) == 6
    await env.stop()


async def test_read_error_on_exec_start_is_not_resent(client: FakeClient, log: list[str]) -> None:
    """Check that an error after the request may have arrived is not resent."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.create_errors = [httpx.ReadError("cut")]
    with pytest.raises(httpx.ReadError):
        await env.exec("true")
    assert len(box.create_calls) == 1
    await env.stop()


async def test_renewer_funds_each_slice_before_extension(client: FakeClient, log: list[str]) -> None:
    """Check that each slice is funded before Vercel extends the session."""
    env = make_env(client, log, lifetime=1500)
    await env.start()
    session = client.boxes[env.name].current_session
    session.log = log
    await asyncio.wait_for(env._renewer, 5)
    steps = [entry for entry in log if entry.startswith(("fund", "vercel-extend", "confirm_extended"))]
    assert steps == [
        "fund:1200000",
        "vercel-extend:600000",
        "confirm_extended",
        "fund:1500000",
        "vercel-extend:300000",
        "confirm_extended",
    ]
    assert client.create_kwargs[0]["execution_time_limit"] == timedelta(minutes=10)
    await env.stop()


async def test_renewer_stops_box_on_unconfirmed_extension(client: FakeClient, log: list[str]) -> None:
    """Check that an extension the reservation cannot confirm stops the box."""
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.confirm_error = RuntimeError("pending")
    session = client.boxes[env.name].current_session
    await asyncio.wait_for(env._renewer, 5)
    assert session.stops == 1
    assert len(session.extensions) == 1
    await env.stop()


async def test_renewer_does_not_extend_unfunded_slice(client: FakeClient, log: list[str]) -> None:
    """Check that a refused slice never reaches Vercel."""
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = RuntimeError("budget reached")
    session = client.boxes[env.name].current_session
    await asyncio.wait_for(env._renewer, 5)
    assert session.extensions == []
    await env.stop()


async def test_exec_after_unconfirmed_extension_fails_without_resume(log: list[str]) -> None:
    """Check that work after the renewer stops the session fails and never resumes it."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    client.boxes[env.name] = ResumingBox(env.name, FakeSession())
    await env.start()
    env.usage.confirm_error = RuntimeError("pending")
    await asyncio.wait_for(env._renewer, 5)
    box = client.boxes[env.name]
    assert box.current_session.stops == 1
    with pytest.raises(SandboxInfraError):
        await env.exec("echo paid-work")
    with pytest.raises(SandboxInfraError):
        await env.upload_files({"a.txt": "data"})
    assert box.resumes == 0
    assert box.session_ids == []
    await env.stop()


async def test_exec_after_unfunded_slice_fails_at_funded_end(log: list[str]) -> None:
    """Check that work runs until the funded lifetime ends, then stops for budget (SKY-587)."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = BudgetReached("budget gone")
    await asyncio.wait_for(env._renewer, 5)
    assert (await env.exec("echo still-funded")).exit_code == 0
    env._clock.now = 600
    with pytest.raises(BudgetReached, match="budget gone"):
        await env.exec("echo more")
    await env.stop()


async def test_box_that_stops_after_an_unfunded_slice_is_a_budget_stop(log: list[str]) -> None:
    """Check that Vercel ending the box at its funded limit after a budget refusal is a budget stop (SKY-587)."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = BudgetReached("budget gone")
    await asyncio.wait_for(env._renewer, 5)
    client.boxes[env.name].outcomes = [_gone()]
    with pytest.raises(BudgetReached, match="budget gone"):
        await env.exec("python optimize.py")
    assert env._halted is True
    await env.stop()


async def test_budget_stop_with_no_message_keeps_the_default_stop_message(log: list[str]) -> None:
    """Check that a budget refusal with no message still gives the run a clear stop message (SKY-587)."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = BudgetReached()
    await asyncio.wait_for(env._renewer, 5)
    client.boxes[env.name].outcomes = [_gone()]
    with pytest.raises(BudgetReached) as caught:
        await env.exec("python optimize.py")
    assert str(caught.value) == "The remaining budget cannot cover the next operation."
    await env.stop()


async def test_sentinel_read_that_finds_a_budget_stopped_box_stays_a_budget_stop(log: list[str]) -> None:
    """Check that a 410 on the sentinel read after 20 wait errors and a budget refusal stays a budget stop (SKY-587)."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = BudgetReached("budget gone")
    await asyncio.wait_for(env._renewer, 5)
    box = client.boxes[env.name]
    box.outcomes = [httpx.RemoteProtocolError("cut")] * 20
    original = box.create_process

    async def create_then_stop(command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start the process, then let Vercel end the box so every file read answers 410.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        process = await original(command, args, **kwargs)
        box.fs.stopped = True
        return process

    box.create_process = create_then_stop
    with pytest.raises(BudgetReached, match="budget gone") as caught:
        await env.exec("python optimize.py")
    assert box.processes[0].waits == 20
    assert env._halted is True
    stop = caught.value
    kind = _sandbox_failure_kind(stop)
    assert kind == DETERMINISTIC_FAILURE
    with pytest.raises(BudgetReached, match="budget gone"):
        remote_sandbox._raise_remote_error(
            {"type": "error", "error_type": type(stop).__name__, "failure_kind": kind, "message": str(stop)}
        )
    await env.stop()


async def test_box_that_stops_after_an_unfunded_slice_for_another_reason_stays_an_infra_error(
    log: list[str],
) -> None:
    """Check that a funding failure that is not a budget stop keeps the infra error."""
    client = FakeClient(log)
    env = make_env(client, log, lifetime=1500)
    await env.start()
    env.usage.extend_error = RuntimeError("usage pending")
    await asyncio.wait_for(env._renewer, 5)
    client.boxes[env.name].outcomes = [_gone()]
    with pytest.raises(SandboxInfraError):
        await env.exec("python optimize.py")
    env._clock.now = 600
    with pytest.raises(SandboxInfraError):
        await env.exec("echo more")
    await env.stop()


async def test_410_from_stopped_session_fails_without_resume(log: list[str]) -> None:
    """Check that a 410 from a session stopped elsewhere fails and halts the box."""
    client = FakeClient(log)
    env = make_env(client, log)
    client.boxes[env.name] = ResumingBox(env.name, FakeSession())
    await env.start()
    box = client.boxes[env.name]
    await box.current_session.stop()
    with pytest.raises(SandboxInfraError):
        await env.download_file("a.txt")
    assert env._halted is True
    with pytest.raises(SandboxInfraError):
        await env.exec("echo paid-work")
    assert box.resumes == 0
    assert box.session_ids == []
    await env.stop()


async def test_upload_after_410_halts_the_box(log: list[str]) -> None:
    """Check that an upload as the first call after a 410 raises an infra error and halts the box."""
    client = FakeClient(log)
    env = make_env(client, log)
    await env.start()
    await client.boxes[env.name].current_session.stop()
    with pytest.raises(SandboxInfraError):
        await env.upload_files({"dir/a.txt": "data"})
    assert env._halted is True
    await env.stop()


async def test_download_after_410_halts_the_box(log: list[str]) -> None:
    """Check that a download as the first call after a 410 raises an infra error and halts the box."""
    client = FakeClient(log)
    env = make_env(client, log)
    await env.start()
    await client.boxes[env.name].current_session.stop()
    with pytest.raises(SandboxInfraError):
        await env.download_file("a.txt")
    assert env._halted is True
    await env.stop()


async def test_network_policy_after_410_halts_the_box(log: list[str]) -> None:
    """Check that a policy change as the first call after a 410 raises an infra error and halts the box."""
    client = FakeClient(log)
    env = make_env(client, log)
    await env.start()
    await client.boxes[env.name].current_session.stop()
    with pytest.raises(SandboxInfraError):
        await env.set_network_policy(NetworkPolicy(allowed_hosts=("a.com",)))
    assert env._halted is True
    assert env.network_policy is None
    await env.stop()


async def test_cancel_during_reserve_fails_the_reservation(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel while the reservation thread runs still releases the reservation."""
    env = make_env(client, log)
    gate = threading.Event()
    made: list[Any] = []
    original = env._usage_factory

    def slow_factory(budget: Any, request: Any, *, operation_key: str) -> Any:
        """Reserve after the test cancels the start.

        Args:
            budget: The budget runtime.
            request: The usage request.
            operation_key: The operation key.

        Returns:
            The fake reservation.
        """
        gate.wait(5)
        usage = original(budget, request, operation_key=operation_key)
        made.append(usage)
        return usage

    env._usage_factory = slow_factory
    task = asyncio.create_task(env.start())
    await asyncio.sleep(0.05)
    task.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await env.stop()
    assert len(made) == 1
    assert env.usage is made[0]
    assert made[0].calls == ["fail"]
    assert "create" not in log


async def test_stop_during_create_stops_the_new_box(client: FakeClient, log: list[str]) -> None:
    """Check that a stop while the create runs ends the start, stops the box once and settles."""
    client.hang = True
    env = make_env(client, log)
    task = asyncio.create_task(env.start())
    await asyncio.wait_for(client.created.wait(), 5)
    await asyncio.wait_for(env.stop(), 5)
    with pytest.raises(SandboxInfraError, match="stopped during start"):
        await task
    box = client.boxes[env.name]
    assert box.stops == 1
    assert box.destroys == 1
    assert env.usage.calls.count("settle") == 1
    assert "fail" not in env.usage.calls
    assert client.closed == 1


async def test_stop_during_reserve_creates_no_box(client: FakeClient, log: list[str]) -> None:
    """Check that a stop while the reservation thread runs makes no box and releases the hold."""
    env = make_env(client, log)
    gate = threading.Event()
    made: list[Any] = []
    original = env._usage_factory

    def slow_factory(budget: Any, request: Any, *, operation_key: str) -> Any:
        """Reserve after the test calls stop.

        Args:
            budget: The budget runtime.
            request: The usage request.
            operation_key: The operation key.

        Returns:
            The fake reservation.
        """
        gate.wait(5)
        usage = original(budget, request, operation_key=operation_key)
        made.append(usage)
        return usage

    env._usage_factory = slow_factory
    task = asyncio.create_task(env.start())
    await asyncio.sleep(0.05)
    stopping = asyncio.create_task(env.stop())
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.wait_for(stopping, 5)
    with pytest.raises(SandboxInfraError, match="stopped during start"):
        await task
    assert "create" not in log
    assert client.boxes == {}
    assert made[0].calls == ["fail"]


async def test_cancelled_caller_still_sees_cancel_and_box_stops(client: FakeClient, log: list[str]) -> None:
    """Check that a caller cancel during start stays a CancelledError."""
    client.hang = True
    env = make_env(client, log)
    task = asyncio.create_task(env.start())
    await asyncio.wait_for(client.created.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.boxes[env.name].stops == 1


async def test_teardown_settles_after_running_extend(client: FakeClient, log: list[str]) -> None:
    """Check that the teardown waits for a running extend before it settles."""
    env = make_env(client, log, lifetime=1500)
    await env.start()
    started = threading.Event()
    gate = threading.Event()
    usage = env.usage
    base_extend = usage.extend

    def slow_extend(lifetime_ms: int, *, deadline: float) -> None:
        """Hold the extend until the test releases it.

        Args:
            lifetime_ms: The new funded lifetime.
            deadline: The funding deadline.
        """
        started.set()
        gate.wait(5)
        base_extend(lifetime_ms, deadline=deadline)
        log.append("extend-done")

    usage.extend = slow_extend
    assert await asyncio.to_thread(started.wait, 5)
    stopping = asyncio.create_task(env.stop())
    await asyncio.sleep(0.05)
    assert "settle" not in log
    gate.set()
    await asyncio.wait_for(stopping, 5)
    assert log.index("extend-done") < log.index("settle")


async def test_wait_without_sentinel_kills_process(client: FakeClient, log: list[str]) -> None:
    """Check that the wait kills the command when it gives up without an exit code."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.outcomes = [httpx.ReadError("cut")] * 20
    with pytest.raises(SandboxInfraError):
        await env.exec("sleep 1000")
    assert box.processes[0].killed == 1
    assert env._clock.sleeps
    await env.stop()


def test_box_name_is_stable_for_operation_key() -> None:
    """Check that the same key and budget give the same name."""
    budget = SimpleNamespace(budget_id="b", generation=1)
    assert box_name("op-1", budget) == box_name("op-1", budget)
    assert box_name("op-1", budget) != box_name("op-2", budget)
    assert box_name("op-1", budget) != box_name("op-1", SimpleNamespace(budget_id="b", generation=2))
    assert box_name("op-1").startswith("skynet-")
    assert box_name(None) != box_name(None)


async def test_same_operation_key_creates_same_name(client: FakeClient, log: list[str]) -> None:
    """Check that two providers for one operation send one box name."""
    first = make_env(client, log)
    second = make_env(FakeClient([]), [])
    assert first.name == second.name
    await first.start()
    assert client.create_kwargs[0]["name"] == first.name
    await first.stop()


def test_protected_box_needs_operation_key(client: FakeClient, log: list[str]) -> None:
    """Check that a protected box without an operation key is rejected."""
    with pytest.raises(SandboxSpecError):
        make_env(client, log, operation_key=None)


async def test_create_policy_fails_closed(client: FakeClient, log: list[str]) -> None:
    """Check that an allowlist the readback does not prove stops the box."""
    client.readback = readback("allow-all")
    env = make_env(client, log, allowed_hosts=("api.example.com",))
    with pytest.raises(SandboxInfraError):
        await env.start()
    assert client.boxes[env.name].stops == 1
    assert env.usage.calls.count("settle") == 1


async def test_policy_update_fails_closed(client: FakeClient, log: list[str]) -> None:
    """Check that a missing readback on a policy change raises and clears the cache."""
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    session.next_readback = None
    with pytest.raises(SandboxInfraError):
        await env.disable_network()
    assert env.network_policy is None
    session.next_readback = readback("deny-all")
    await env.disable_network()
    assert env.network_policy == NetworkPolicy(disabled=True)
    await env.stop()


PRIVATE = ("10.0.0.0/8", "169.254.0.0/16")


@pytest.mark.parametrize("hosts", [(), ("api.example.com",)])
async def test_denied_subnets_stay_in_every_policy_of_the_box(
    hosts: tuple[str, ...], client: FakeClient, log: list[str]
) -> None:
    """Check that open and listed egress both deny the private ranges, at the start and after a change (SKY-1408).

    Args:
        hosts: The allowed hosts; none means open egress.
    """
    deny = SimpleNamespace(allow=None, deny=PRIVATE)
    client.readback = readback("custom", hosts or ("*",), deny)
    env = make_env(client, log, protected=False, allowed_hosts=hosts, options={"denied_subnets": PRIVATE})
    await env.start()
    created = client.create_kwargs[0]["network_policy"]
    assert tuple(created.subnets.deny) == PRIVATE
    assert set(created.allow) == set(hosts or ("*",))
    session = client.boxes[env.name].current_session
    session.next_readback = readback("custom", ("new.example.com",), deny)
    await env.set_network_policy(NetworkPolicy(allowed_hosts=("new.example.com",)))
    assert tuple(session.policies[-1].subnets.deny) == PRIVATE
    # A provider that drops the ranges did not apply the policy.
    session.next_readback = readback("custom", ("*",))
    with pytest.raises(SandboxInfraError):
        await env.set_network_policy(NetworkPolicy())
    await env.stop()


async def test_live_policy_adds_and_drops_headers(client: FakeClient, log: list[str]) -> None:
    """Check that a running box takes a header rule, hides its value, and loses it with the next policy (SKY-1408)."""
    client.readback = readback("custom", ("api.example.com",))
    env = make_env(client, log, protected=False, allowed_hosts=("api.example.com",))
    await env.start()
    session = client.boxes[env.name].current_session
    policy = NetworkPolicy(
        allowed_hosts=("api.example.com",), inject_headers={"api.example.com": {"/": {"X-Key": "hidden-value"}}}
    )
    await env.set_network_policy(policy)
    (rule,) = session.policies[-1].allow["api.example.com"]
    assert dict(rule.transform[0].headers) == {"X-Key": "hidden-value"}
    assert "hidden-value" not in repr(policy)
    await env.set_network_policy(NetworkPolicy(allowed_hosts=("api.example.com",)))
    assert session.policies[-1].allow["api.example.com"] == ()
    with pytest.raises(SandboxSpecError):
        await env.set_network_policy(
            NetworkPolicy(allowed_hosts=("other.example.com",), inject_headers=policy.inject_headers)
        )
    await env.stop()


@pytest.mark.parametrize("header", ["none", "start", "live", "gone", "failed"])
@pytest.mark.parametrize("owner_only", [False, True])
async def test_only_an_owner_only_snapshot_takes_a_box_that_had_headers(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, header: str, owner_only: bool
) -> None:
    """Check one rule for a header of the start spec and of a live policy, also after it is gone or its call failed.

    A host can echo the value and the box can keep it on its disk (SKY-1408).
    """
    client.readback = readback("custom", ("api.example.com",))
    rules = {"api.example.com": {"/": {"X-Key": "hidden-value"}}}
    env = make_env(
        client,
        log,
        protected=False,
        allowed_hosts=("api.example.com",),
        inject_headers=rules if header == "start" else {},
        options={"headers_in_snapshot": owner_only},
    )
    await env.start()
    session = client.boxes[env.name].current_session
    policy = NetworkPolicy(allowed_hosts=("api.example.com",), inject_headers=rules)
    if header in ("live", "gone"):
        await env.set_network_policy(policy)
    if header == "gone":
        await env.set_network_policy(NetworkPolicy(allowed_hosts=("api.example.com",)))
    if header == "failed":
        session.next_readback = readback("deny-all")
        with pytest.raises(SandboxInfraError):
            await env.set_network_policy(policy)

    async def snapshot(*, expiration: Any = None) -> Any:
        """Give a finished snapshot.

        Args:
            expiration: Unused.

        Returns:
            The snapshot handle.
        """
        return SimpleNamespace(id="snap-1", status="created", expires_at=1_000, size_bytes=2_048)

    monkeypatch.setattr(session, "snapshot", snapshot, raising=False)
    if header == "none" or owner_only:
        assert (await env.snapshot(run_deadline=DEADLINE, now=NOW)).snapshot_id == "snap-1"
    else:
        with pytest.raises(SnapshotRefusedError):
            await env.snapshot(run_deadline=DEADLINE, now=NOW)
    await env.stop()


def test_policy_confirmed_rules() -> None:
    """Check the readback rules for each policy mode."""
    disabled = NetworkPolicy(disabled=True)
    allow = NetworkPolicy(allowed_hosts=("a.com",))
    open_policy = NetworkPolicy()
    subnet = SimpleNamespace(allow=("10.0.0.0/8",))
    assert not policy_confirmed(disabled, None)
    assert policy_confirmed(disabled, readback("deny-all"))
    assert policy_confirmed(disabled, readback("custom"))
    assert not policy_confirmed(disabled, readback("custom", subnets=subnet))
    assert not policy_confirmed(disabled, readback("allow-all"))
    assert policy_confirmed(allow, readback("custom", ("a.com",)))
    assert not policy_confirmed(allow, readback("custom", ("a.com", "b.com")))
    assert not policy_confirmed(allow, readback("custom", ("*",)))
    assert not policy_confirmed(allow, readback("allow-all"))
    assert policy_confirmed(open_policy, readback("allow-all"))
    assert policy_confirmed(open_policy, readback("custom", ("*",)))
    assert not policy_confirmed(open_policy, readback("deny-all"))


GRANT_TOKEN = "Bearer fake-token-not-a-secret"
GRANT_REGISTRY = {
    "api.github.example": {"/": {"Authorization": GRANT_TOKEN}},
    "mcp.example.com": {
        "/team": {"Authorization": "Bearer fake-team"},
        "/team-web": {"Authorization": "Bearer fake-web"},
    },
}


def _granted(*grants: Grant) -> dict[str, Any]:
    """Resolve grants against the test registry into spec fields.

    Args:
        grants: The grants of the box.

    Returns:
        The egress fields of a spec that the resolved policy set.
    """
    spec = resolve_grants(grants, GRANT_REGISTRY).apply(SandboxSpec(lifetime_seconds=300))
    return {
        "network_disabled": spec.network_disabled,
        "allowed_hosts": spec.allowed_hosts,
        "inject_headers": spec.inject_headers,
    }


async def test_a_box_with_no_grants_is_created_with_no_network(client: FakeClient, log: list[str]) -> None:
    """Check that the metric-box default grants create a deny-all box."""
    client.readback = readback("deny-all")
    env = make_env(client, log, **_granted(*METRIC_BOX_GRANTS))
    await env.start()
    assert client.create_kwargs[0]["network_policy"].mode == "deny-all"
    assert env.usage.request["network_disabled"] is True
    await env.stop()


async def test_granted_headers_reach_only_the_credential_host(client: FakeClient, log: list[str]) -> None:
    """Check that the create policy allows the granted hosts and injects only the credential."""
    hosts = ("api.github.example", "files.example.org")
    client.readback = readback("custom", hosts)
    env = make_env(
        client,
        log,
        protected=False,
        **_granted(Grant("api.github.example", credential=True), Grant("files.example.org")),
    )
    await env.start()
    policy = client.create_kwargs[0]["network_policy"]
    assert policy.mode == "custom"
    assert set(policy.allow) == set(hosts)
    assert policy.allow["files.example.org"] == ()
    (rule,) = policy.allow["api.github.example"]
    assert [dict(transform.headers) for transform in rule.transform] == [{"Authorization": GRANT_TOKEN}]
    await env.stop()


def _edge_headers(rules: Sequence[Any], path: str) -> list[dict[str, str]]:
    """Apply a host's SDK rules to one request path as the edge does, and return the headers it adds.

    Args:
        rules: The host's ``NetworkPolicyRule`` values.
        path: The request path.

    Returns:
        The headers of each rule that matches the path.
    """
    added = []
    for rule in rules:
        matcher = rule.match.path if rule.match is not None else None
        if (
            matcher is None
            or (matcher.kind == "exact" and path == matcher.value)
            or (matcher.kind == "starts_with" and path.startswith(matcher.value))
            or (matcher.kind == "regex" and re.search(matcher.value, path) is not None)
        ):
            added += [dict(transform.headers) for transform in rule.transform]
    return added


async def test_granted_headers_reach_only_their_server_path(client: FakeClient, log: list[str]) -> None:
    """Check that a server's headers reach its path and the paths below it, and no other path (SKY-833)."""
    client.readback = readback("custom", ("mcp.example.com",))
    env = make_env(client, log, protected=False, **_granted(Grant("mcp.example.com", credential=True, path="/team")))
    await env.start()
    rules = client.create_kwargs[0]["network_policy"].allow["mcp.example.com"]
    assert [rule.match.path.kind for rule in rules] == ["regex"]
    team = [{"Authorization": "Bearer fake-team"}]
    for path in ("/team", "/team/", "/team/sse", "/team/v1/.well-known", "/team/a.b/c"):
        assert _edge_headers(rules, path) == team
    for other in ("/team-web/messages", "/teams", "/", "/admin"):
        assert _edge_headers(rules, other) == []
    await env.stop()


@pytest.mark.parametrize(
    "path",
    [
        "/team/../admin",
        "/team/./sse",
        "/team/..",
        "/team//admin",
        "/team/%2e%2e/admin",
        "/team/%2E%2E/admin",
        "/team/.%2e/admin",
        "/team/%2fadmin",
        "/team/..%5cadmin",
        "/team/x/../../admin",
        "/team\\..\\admin",
        "/team/..;/admin",
        "/team/.;/admin",
        "/team/%2e%2e;/admin",
        "/team/..;x=1/admin",
        "/team/..,x/admin",
        "/team/..=x/admin",
        "/team/sse;jsessionid=1",
    ],
)
async def test_granted_headers_skip_a_path_that_leaves_the_prefix(
    path: str, client: FakeClient, log: list[str]
) -> None:
    """Check that a dot, empty, percent-encoded, backslash or path-parameter segment gets no headers (SKY-728).

    Args:
        path: A raw request path that a normalizing server could serve outside ``/team``.
        client: The fake Vercel client.
        log: The provider log.
    """
    client.readback = readback("custom", ("mcp.example.com",))
    env = make_env(client, log, protected=False, **_granted(Grant("mcp.example.com", credential=True, path="/team")))
    await env.start()

    assert _edge_headers(client.create_kwargs[0]["network_policy"].allow["mcp.example.com"], path) == []
    await env.stop()


def test_a_protected_box_refuses_a_credential_grant(client: FakeClient, log: list[str]) -> None:
    """Check that a protected box still injects no headers, even when a grant asks for one."""
    with pytest.raises(SandboxSpecError, match="inject egress headers"):
        make_env(client, log, **_granted(Grant("api.github.example", credential=True)))
    assert client.create_kwargs == []


async def test_a_protected_box_with_plain_grants_injects_no_header(client: FakeClient, log: list[str]) -> None:
    """Check that a protected box opens its plain grant hosts with no header rule."""
    client.readback = readback("custom", ("api.github.example",))
    env = make_env(client, log, **_granted(Grant("api.github.example")))
    await env.start()
    policy = client.create_kwargs[0]["network_policy"]
    assert dict(policy.allow) == {"api.github.example": ()}
    assert env.usage.request["allowed_hosts"] == ["api.github.example"]
    await env.stop()


async def test_phase_timings_recorded_per_box(client: FakeClient, log: list[str]) -> None:
    """Check that create, run and stop record timings under the box name."""
    env = make_env(client, log)
    await env.start()
    await env.exec("true")
    await env.stop()
    records = env.timings.records
    assert [record.phase for record in records] == ["create", "run", "stop"]
    assert {record.box for record in records} == {env.name}
    assert all(record.ok for record in records)


async def test_output_goes_to_context_sink(client: FakeClient, log: list[str]) -> None:
    """Check that exec forwards output to the sink of the current task."""
    env = make_env(client, log)
    await env.start()
    chunks: list[tuple[str, str]] = []
    with use_output_sink(lambda stream, text: chunks.append((stream, text))):
        await env.exec("echo hello")
    assert chunks == [("stdout", "hello\n")]
    await env.stop()


def _code_after(clock: FakeClock, seconds: float, code: int) -> Callable[[], int]:
    """Make a wait outcome that takes some fake time and then exits.

    Args:
        clock: The environment clock.
        seconds: The fake time the command runs.
        code: The exit code.

    Returns:
        The outcome for ``FakeProcess.wait``.
    """

    def outcome() -> int:
        """Move the clock forward and return the code.

        Returns:
            The exit code.
        """
        clock.now += seconds
        return code

    return outcome


@pytest.mark.parametrize("seconds", [2.0, 2.5])
async def test_kill_at_the_limit_marks_timed_out(client: FakeClient, log: list[str], seconds: float) -> None:
    """Check that the kill code at or after the rounded-up limit marks the command as timed out."""
    env = make_env(client, log)
    await env.start()
    client.boxes[env.name].outcomes = [_code_after(env._clock, seconds, 137)]
    result = await env.exec("sleep 100", timeout_sec=1.5)
    assert result.timed_out
    assert result.exit_code == 137
    assert client.boxes[env.name].processes[0].waits == 1
    await env.stop()


@pytest.mark.parametrize(("seconds", "code"), [(1.0, 124), (5.0, 124), (1.9, 137)])
async def test_own_exit_code_is_not_a_timeout(client: FakeClient, log: list[str], seconds: float, code: int) -> None:
    """Check that a command's own 124, or a kill before the limit (an OOM kill), keeps its code and is no timeout."""
    env = make_env(client, log)
    await env.start()
    client.boxes[env.name].outcomes = [_code_after(env._clock, seconds, code)]
    result = await env.exec("timeout 1 ./fetch.sh", timeout_sec=1.5)
    assert not result.timed_out
    assert result.exit_code == code
    await env.stop()


async def test_unprotected_box_gets_full_lifetime(client: FakeClient, log: list[str]) -> None:
    """Check that a box without a budget has no reservation and no renewer."""
    env = make_env(client, log, lifetime=1500, protected=False)
    await env.start()
    assert env.usage is None
    assert env._renewer is None
    assert client.create_kwargs[0]["execution_time_limit"] == timedelta(seconds=1500)
    await env.stop()
    assert client.boxes[env.name].stops == 1


async def test_upload_and_download(client: FakeClient, log: list[str]) -> None:
    """Check text file transfer, the missing-file answer, and that an upload makes no folder itself.

    The SDK's ``fs.mkdir`` gives the folder to uid 1000, which an image user
    with another uid cannot write (SKY-901).
    """
    env = make_env(client, log)
    await env.start()
    await env.upload_files({"/work/a.txt": "data"})
    assert await env.download_file("/work/a.txt") == "data"
    assert await env.download_file("/work/none.txt") is None
    assert client.boxes[env.name].fs.dirs == []
    await env.stop()


async def test_an_upload_stages_in_a_root_folder_and_copies_as_the_box_user(client: FakeClient, log: list[str]) -> None:
    """Check that the file API writes only into a root-made stage, and the box user copies from there.

    The file API writes with all capabilities and follows a link that the box
    user plants, so it could write into /usr/local/lib (SKY-902).

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    session = box.current_session
    writes: list[str] = []
    real_write = box.fs.write_text

    async def record_write(path: str, text: str, *, cwd: str) -> None:
        """Record one file API write, then do it.

        Args:
            path: The file path.
            text: The file text.
            cwd: The working directory.
        """
        writes.append(path)
        await real_write(path, text, cwd=cwd)

    box.fs.write_text = record_write
    await env.upload_files({"own/link/evil.txt": "data", "/work/b.txt": "more"})
    [upload] = session.uploads
    stage = upload["stage"]
    assert re.fullmatch(f"{re.escape(vercel.ROOT_UPLOAD_PREFIX)}[0-9a-f]{{32}}", stage)
    assert writes == [f"{stage}/0", f"{stage}/1"]
    assert box.fs.batches == [[f"{stage}/0", f"{stage}/1"]]
    root = f"export PATH={vercel.ROOT_PATH}; "
    assert session.stage_steps == [
        (f"{root}/bin/mkdir -m 0755 -- {stage}", True),
        (
            f"{root}if [ -d {stage} ] && [ ! -L {stage} ] && [ -O {stage} ]; then "
            f"if [ -x /usr/bin/find ]; then /usr/bin/find {stage} -mindepth 1 -maxdepth 1 -exec /bin/rm -rf -- {{}} +; "
            f"else /bin/rm -rf -- {stage}/* {stage}/.[!.]* {stage}/..?*; fi; fi",
            True,
        ),
    ]
    assert upload["launcher"] == [*vercel.UNPRIVILEGED, "/bin/bash"]
    assert upload["paths"] == ["own/link/evil.txt", "/work/b.txt"]
    assert upload["kill_after"] == vercel.UPLOAD_KILL_AFTER
    assert box.fs.files == {"own/link/evil.txt": "data", "/work/b.txt": "more"}
    await env.stop()


@pytest.mark.parametrize(
    ("path", "file_api"),
    [
        (f"{vercel.ROOT_MODEL_PREFIX}1/responses/a.json", True),
        (f"{vercel.ROOT_UPLOAD_PREFIX}1/0", False),
        (f"{vercel.ROOT_MODEL_PREFIX}1/../../usr/local/lib/evil.txt", False),
        ("/tmp/.app-root-other/evil.txt", False),
        ("/tmp/.app-rooted/evil.txt", False),
    ],
)
async def test_only_a_root_folder_upload_skips_the_copy(
    client: FakeClient, log: list[str], path: str, file_api: bool
) -> None:
    """Check that the file API writes a path itself only in a root-made /tmp folder.

    The box user cannot plant a link in such a folder; a ``..`` part must not
    lead the file API out of it (SKY-902).

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
        path: The upload path.
        file_api: Whether the file API must write the path itself.
    """
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    await env.upload_files({path: "data"})
    uploads = [upload["paths"] for upload in box.current_session.uploads]
    if file_api:
        assert uploads == []
        assert box.fs.files == {posixpath.normpath(path): "data"}
        assert box.fs.batches == [[posixpath.normpath(path)]]
    else:
        assert uploads == [[path]]
    await env.stop()


async def test_a_root_folder_write_that_never_answers_times_out(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a file API write that hangs ends at its limit, so a mailbox can still empty its folder.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
        monkeypatch: Sets the write limit and slows the write.
    """
    env = make_env(client, log)
    await env.start()

    async def stalled(*_: object) -> None:
        """Never answer, as a stalled SDK write."""
        await asyncio.Event().wait()

    monkeypatch.setattr(vercel, "WRITE_BATCH_TIMEOUT", 0.05)
    monkeypatch.setattr(FakeFsBatch, "__aexit__", stalled)
    with pytest.raises(TimeoutError):
        await env.upload_files({f"{vercel.ROOT_MODEL_PREFIX}1/responses/a.json": "data"})
    monkeypatch.undo()
    await env.stop()


async def test_a_slow_staged_upload_has_no_write_limit(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that only mailbox writes get the write limit, so a large staged upload may take longer.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
        monkeypatch: Sets the write limit and slows the write.
    """
    env = make_env(client, log)
    await env.start()
    finish = FakeFsBatch.__aexit__

    async def slow(self: FakeFsBatch, *args: Any) -> None:
        """Answer after the patched limit, as a large upload on a slow link.

        Args:
            self: The batch.
            *args: The exit arguments.
        """
        await asyncio.sleep(0.2)
        await finish(self, *args)

    monkeypatch.setattr(vercel, "WRITE_BATCH_TIMEOUT", 0.05)
    monkeypatch.setattr(FakeFsBatch, "__aexit__", slow)
    await env.upload_files({"a.txt": "data"})
    monkeypatch.undo()
    assert client.boxes[env.name].current_session.stage_steps
    await env.stop()


async def test_a_refused_upload_raises_and_empties_the_stage(client: FakeClient, log: list[str]) -> None:
    """Check that a copy that the box user cannot write fails the call, and root still empties the stage.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    session = box.current_session
    session.upload_code = 1
    with pytest.raises(SandboxRejectedError, match="upload step exited with 1"):
        await env.upload_files({"/usr/local/lib/evil.txt": "data"})
    assert box.fs.files == {}
    assert [step.split("; ", 1)[1].split(" ", 1)[0] for step, _ in session.stage_steps] == ["/bin/mkdir", "if"]
    await env.stop()


async def test_a_stage_mkdir_that_times_out_still_empties_the_stage(client: FakeClient, log: list[str]) -> None:
    """Check that root empties the stage when the stage's mkdir answer times out (SKY-902).

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    session.stage_errors = [TimeoutError()]
    with pytest.raises(TimeoutError):
        await env.upload_files({"/usr/local/lib/evil.txt": "data"})
    assert [step.split("; ", 1)[1].split(" ", 1)[0] for step, _ in session.stage_steps] == ["/bin/mkdir", "if"]
    await env.stop()


async def test_a_copy_killed_at_its_deadline_is_a_rejected_upload(client: FakeClient, log: list[str]) -> None:
    """Check that a copy that a planted FIFO holds ends after a short deadline as a rejected upload (SKY-902).

    The same upload fails the same way in a fresh box, so the error must not
    look like a dead box, which the callers retry in a new paid box.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    session.upload_code = vercel.TIMEOUT_CODE
    with pytest.raises(SandboxRejectedError, match=f"exited with {vercel.TIMEOUT_CODE}"):
        await env.upload_files({"/work/fifo": "data"})
    await env.stop()


async def test_a_failed_stage_cleanup_logs_and_keeps_the_upload_error(
    client: FakeClient, log: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """Check that a failed ``rm`` of the stage logs a warning and the copy's own error still reaches the caller.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
        caplog: The log capture.
    """
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    session.upload_code = 1
    calls = 0
    real_run = session.run_process

    async def run_process(command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Fail the stage removal, and run every other command.

        Args:
            command: The program.
            args: The program arguments.
            **kwargs: The other SDK arguments.

        Returns:
            The completed process.

        Raises:
            RuntimeError: The command is the stage removal.
        """
        nonlocal calls
        calls += 1
        if "/bin/rm -rf -- " in args[args.index("-c") + 1]:
            raise RuntimeError("rm broke")
        return await real_run(command, args, **kwargs)

    session.run_process = run_process
    with caplog.at_level("WARNING", logger=vercel.__name__), pytest.raises(SandboxRejectedError, match="exited with 1"):
        await env.upload_files({"/work/a.txt": "data"})
    assert calls == 3
    assert [record.getMessage() for record in caplog.records if record.levelname == "WARNING"] == [
        f"Sandbox {env.name} could not empty the upload stage {session.uploads[0]['stage']}."
    ]
    await env.stop()


async def test_an_upload_tool_missing_from_the_image_names_the_tools(client: FakeClient, log: list[str]) -> None:
    """Check that exit code 127 names the fixed tool paths that the upload needs (SKY-902).

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    client.boxes[env.name].current_session.upload_code = 127
    with pytest.raises(
        SandboxRejectedError, match=r"exited with 127: The image must have /usr/bin/timeout, /usr/bin/setpriv"
    ):
        await env.upload_files({"/work/a.txt": "data"})
    await env.stop()


async def test_the_stage_cleanup_after_a_failed_upload_gets_one_attempt_limit(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a removal that keeps failing to connect stops at one attempt's limit, not three (SKY-902).

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
        monkeypatch: Shortens the step limit.
    """
    monkeypatch.setattr(vercel, "UPLOAD_KILL_AFTER", 0.05)
    monkeypatch.setattr(vercel, "POLL_SLACK", 0.0)
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    session.upload_code = 1
    removals = 0
    real_run = session.run_process

    async def run_process(command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Make each stage removal fail to connect after a short wait, and run every other command.

        Args:
            command: The program.
            args: The program arguments.
            **kwargs: The other SDK arguments.

        Returns:
            The completed process.

        Raises:
            Exception: The connect error of a stage removal.
        """
        nonlocal removals
        if "/bin/rm -rf -- " in args[args.index("-c") + 1]:
            removals += 1
            await asyncio.sleep(0.04)
            raise vercel._CONNECT_ERRORS[0]("no route")
        return await real_run(command, args, **kwargs)

    session.run_process = run_process
    with pytest.raises(SandboxRejectedError, match="exited with 1"):
        await env.upload_files({"/work/a.txt": "data"})
    assert 1 <= removals < vercel.EXEC_ATTEMPTS
    await env.stop()


async def test_a_failed_stage_cleanup_after_a_good_copy_fails_the_upload(client: FakeClient, log: list[str]) -> None:
    """Check that a stage that stays after a good copy fails the upload, because the box user can read it.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    real_run = session.run_process

    async def run_process(command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Fail the stage removal, and run every other command.

        Args:
            command: The program.
            args: The program arguments.
            **kwargs: The other SDK arguments.

        Returns:
            The completed process.
        """
        if "/bin/rm -rf -- " in args[args.index("-c") + 1]:
            return SimpleNamespace(returncode=1, stdout="", stderr="busy")
        return await real_run(command, args, **kwargs)

    session.run_process = run_process
    with pytest.raises(SandboxInfraError, match="exited with 1: busy"):
        await env.upload_files({"/work/a.txt": "data"})
    await env.stop()


async def test_an_upload_step_that_never_reached_the_box_is_sent_again(client: FakeClient, log: list[str]) -> None:
    """Check that a connect error on a stage step is retried, and the upload still lands.

    Args:
        client: The fake Vercel client.
        log: The provider log lines.
    """
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    session = box.current_session
    session.stage_errors = [httpx.ConnectError("down")]
    await env.upload_files({"/work/a.txt": "data"})
    assert [step.split("; ", 1)[1].split(" ", 1)[0] for step, _ in session.stage_steps] == [
        "/bin/mkdir",
        "/bin/mkdir",
        "if",
    ]
    assert box.fs.files == {"/work/a.txt": "data"}
    session.stage_errors = [httpx.ConnectError("down")] * vercel.EXEC_ATTEMPTS
    with pytest.raises(httpx.ConnectError):
        await env.upload_files({"/work/b.txt": "more"})
    await env.stop()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only folder")
@pytest.mark.skipif(not Path("/usr/bin/timeout").exists(), reason="the script uses the box's /usr/bin/timeout")
def test_the_upload_script_copies_each_staged_file_to_its_path(tmp_path: Path) -> None:
    """Run the real upload script in bash: index ``i`` goes to the ``i``-th path, missing folders are made.

    A path whose parent links to a read-only folder makes the script exit
    non-zero, so the provider reports the refused write. A read-only file
    that the box user owns and an empty folder are replaced, as the file API did.

    Args:
        tmp_path: The test folder.
    """
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "0").write_text("first")
    (stage / "1").write_text("second")
    locked = tmp_path / "locked"
    locked.mkdir()
    (tmp_path / "link").symlink_to(locked)
    bash = ["bash", "--noprofile", "--norc", "-c", vercel.UPLOAD_SCRIPT, "upload", str(stage)]
    done = subprocess.run([*bash, "a.txt", "deep/er/b.txt"], cwd=tmp_path, capture_output=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "a.txt").read_text() == "first"
    assert (tmp_path / "deep" / "er" / "b.txt").read_text() == "second"
    locked.chmod(0o555)
    try:
        refused = subprocess.run([*bash, "link/evil.txt"], cwd=tmp_path, capture_output=True, check=False)
    finally:
        locked.chmod(0o755)
    assert refused.returncode != 0
    assert not (locked / "evil.txt").exists()
    (tmp_path / "a.txt").chmod(0o444)
    (tmp_path / "empty").mkdir()
    replaced = subprocess.run([*bash, "a.txt", "empty"], cwd=tmp_path, capture_output=True, check=False)
    assert replaced.returncode == 0, replaced.stderr
    assert (tmp_path / "a.txt").read_text() == "first"
    assert (tmp_path / "empty").read_text() == "second"


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes a file in a read-only folder")
@pytest.mark.skipif(not Path("/usr/bin/timeout").exists(), reason="the script uses the box's /usr/bin/timeout")
def test_the_upload_script_ends_a_copy_into_a_fifo_at_its_deadline(tmp_path: Path) -> None:
    """Run the real upload script in bash: a copy into a planted FIFO ends with the kill code (SKY-902).

    The FIFO is in a read-only folder, so the copy cannot remove it first.
    The test shortens the copy deadline, so it does not wait the real one.

    Args:
        tmp_path: The test folder.
    """
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "0").write_text("data")
    held = tmp_path / "held"
    held.mkdir()
    os.mkfifo(held / "fifo")
    script = vercel.UPLOAD_SCRIPT.replace(f" {vercel.UPLOAD_COPY_DEADLINE}s ", " 1s ")
    assert script != vercel.UPLOAD_SCRIPT
    bash = ["bash", "--noprofile", "--norc", "-c", script, "upload", str(stage), "held/fifo"]
    held.chmod(0o555)
    try:
        done = subprocess.run(bash, cwd=tmp_path, capture_output=True, check=False, timeout=30)
    finally:
        held.chmod(0o755)
    assert done.returncode == vercel.TIMEOUT_CODE


async def test_an_output_read_runs_no_box_command(client: FakeClient, log: list[str]) -> None:
    """Check that an optional read uses only the HTTP read, never the SDK ``exists``.

    The SDK runs ``exists`` as a bare ``sh`` in the box, found by PATH lookup,
    and a version can control that PATH.
    """
    env = make_env(client, log)
    await env.start()
    fs = client.boxes[env.name].fs
    fs.files["/work/out.txt"] = "text"
    session = env._require_session()
    assert await env._read_optional(session, "/work/none.txt") is None
    assert await env._read_optional(session, "/work/out.txt") == "text"
    assert await env.download_file("/work/none.txt") is None
    assert fs.exists_calls == []
    await env.stop()


async def test_stop_job_sandboxes_counts_live_boxes(monkeypatch: pytest.MonkeyPatch, log: list[str]) -> None:
    """Check that the sweep stops live boxes and continues after one failure."""
    client = FakeClient(log)
    live = FakeBox("a", FakeSession())
    done = FakeBox("b", FakeSession())
    done.status = "stopped"
    broken = FakeBox("c", FakeSession())

    async def fail() -> None:
        """Raise a stop error.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("stop failed")

    broken.stop = fail
    client.boxes = {"a": live, "b": done, "c": broken}
    monkeypatch.setattr(VercelEnvironment, "_make_client", staticmethod(lambda capture: client))
    assert await VercelEnvironment.stop_job_sandboxes("job-1") == 1
    assert live.stops == 1
    assert done.stops == 0
    assert client.closed == 1


async def test_stop_job_sandboxes_bounds_a_hung_client_close(monkeypatch: pytest.MonkeyPatch, log: list[str]) -> None:
    """Check that a hung client close ends at the stop timeout and the sweep still returns its count."""
    client = FakeClient(log)
    live = FakeBox("a", FakeSession())
    client.boxes = {"a": live}

    async def hang() -> None:
        """Never finish the close."""
        await asyncio.Event().wait()

    client.aclose = hang
    monkeypatch.setattr(vercel, "STOP_TIMEOUT", 0.05)
    monkeypatch.setattr(VercelEnvironment, "_make_client", staticmethod(lambda capture: client))
    assert await asyncio.wait_for(VercelEnvironment.stop_job_sandboxes("job-1"), 5) == 1
    assert live.stops == 1


def test_sdk_import_is_present() -> None:
    """Check that the optional SDK loaded in the test environment."""
    assert vercel.SandboxClient is not None


DEADLINE = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
SERVICES = (
    ComposeService(name="db", command="postgres", cpus=1.0, memory_mb=1024),
    ComposeService(name="cache", command="redis-server", cpus=0.5, memory_mb=512),
)


def _service_scripts(box: FakeBox, marker: str) -> list[str]:
    """Return the service names in the box scripts that hold a marker, in order.

    Args:
        box: The fake box.
        marker: A text that the scripts must hold.

    Returns:
        The service names.
    """
    found = []
    for call in box.create_calls:
        script = call["args"][-1]
        match = re.search(r"\.svc-([\w-]+)\.pid", script)
        if marker in script and match:
            found.append(match.group(1))
    return found


async def test_services_start_only_when_asked_in_the_base_folder(client: FakeClient, log: list[str]) -> None:
    """Check that the create starts no service, and the start launches each in order in the base folder."""
    services = (*SERVICES, ComposeService(name="api", command="python -m api", working_dir="srv"))
    env = make_env(client, log, services=services, resources=ResourceRequest(cpus=4))
    await env.start()
    box = client.boxes[env.name]
    assert box.create_calls == []
    await env.start_services("/repo")
    assert _service_scripts(box, "setsid") == ["db", "cache", "api"]
    assert [call["cwd"] for call in box.create_calls] == ["/repo", "/repo", "/repo/srv"]
    # Each launch is one timed run inside the services phase.
    assert [record.phase for record in env.timings.records] == ["create", "run", "run", "run", "services"]
    await env.stop()


async def test_services_grow_the_box_and_the_reservation(client: FakeClient, log: list[str]) -> None:
    """Check that the created box size and the reserved vCPUs include each service."""
    env = make_env(client, log, services=SERVICES, resources=ResourceRequest(cpus=2))
    await env.start()
    # 2 + 1 + 0.5 vCPUs round up to an even 4.
    assert client.create_kwargs[-1]["resources"].vcpus == 4
    assert env.usage.request["vcpus"] == 4
    await env.stop()


async def test_no_services_keep_the_box_size(client: FakeClient, log: list[str]) -> None:
    """Check that a box without services keeps its size and runs no service script."""
    env = make_env(client, log, resources=ResourceRequest(cpus=2))
    await env.start()
    assert client.create_kwargs[-1]["resources"].vcpus == 2
    assert env.usage.request["vcpus"] == 2
    assert client.boxes[env.name].create_calls == []
    await env.stop()


def test_services_too_large_fail_before_any_create(client: FakeClient, log: list[str]) -> None:
    """Check that services past the largest box fail at setup with the fix, before a reserve or create."""
    big = (ComposeService(name="big", command="sleep 1", cpus=31.0),)
    with pytest.raises(ServicesTooLargeError, match="lower its 'cpus' or 'mem_limit'"):
        make_env(client, log, services=big, resources=ResourceRequest(cpus=2))
    assert log == []


async def test_services_start_again_on_a_box_from_a_snapshot(client: FakeClient, log: list[str]) -> None:
    """Check that a trial box from a snapshot starts no service at create, and its own services when asked."""
    env = make_env(client, log, services=SERVICES)
    env.snapshot_id = "snap-1"
    await env.start()
    assert _service_scripts(client.boxes[env.name], "setsid") == []
    await env.start_services("/repo")
    assert _service_scripts(client.boxes[env.name], "setsid") == ["db", "cache"]
    await env.stop()


async def test_snapshot_stops_the_services_first(client: FakeClient, log: list[str]) -> None:
    """Check that the services stop in reverse order before the snapshot call."""
    env = make_env(client, log, protected=False, services=SERVICES)
    await env.start()
    await env.start_services("/repo")
    box = client.boxes[env.name]
    session = box.current_session
    seen: list[list[str]] = []

    async def snapshot(*, expiration: Any = None) -> Any:
        """Record the stops that ran before the snapshot.

        Args:
            expiration: Unused.

        Returns:
            The snapshot handle.
        """
        seen.append(_service_scripts(box, "kill -TERM"))
        return SimpleNamespace(id="snap-1", status="created", expires_at=1_000, size_bytes=2_048)

    session.snapshot = snapshot
    pending = await env.snapshot(run_deadline=DEADLINE, now=NOW)
    assert seen == [["cache", "db"]]
    assert pending.size_bytes == 2_048
    await env.stop()


async def test_cancel_in_the_service_stop_reserves_no_snapshot_hold(client: FakeClient, log: list[str]) -> None:
    """Check that the service stop runs before the hold, so a cancel there leaves no hold without pending."""
    env = make_env(client, log, services=SERVICES)
    await env.start()
    await env.start_services("/repo")
    reserved: list[str] = []

    def factory(budget: Any, request: dict[str, Any], *, operation_key: str) -> FakeUsage:
        """Record the hold and make a fake one.

        Args:
            budget: The budget runtime.
            request: The usage request.
            operation_key: The operation key.

        Returns:
            The fake reservation.
        """
        reserved.append("reserved")
        return FakeUsage(log, budget, request, operation_key=operation_key)

    env._snapshot_usage_factory = factory
    real_exec = env.exec
    stopping = asyncio.Event()

    async def exec_(command: str, **kwargs: Any) -> Any:
        """Hang in the service stop.

        Args:
            command: The shell command.
            kwargs: The exec keyword arguments.

        Returns:
            The result of the real exec.
        """
        if "kill -TERM" in command:
            stopping.set()
            await asyncio.sleep(3600)
        return await real_exec(command, **kwargs)

    env.exec = exec_
    task = asyncio.create_task(env.snapshot(run_deadline=DEADLINE, now=NOW))
    waiter = asyncio.ensure_future(stopping.wait())
    await asyncio.wait({task, waiter}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert stopping.is_set()
    assert reserved == []
    assert not env._halted
    env.exec = real_exec
    await asyncio.wait_for(env.stop(), 5)


async def test_start_after_stop_is_refused(client: FakeClient, log: list[str]) -> None:
    """Check that a stopped box never starts again or sends a second create."""
    env = make_env(client, log)
    await env.start()
    await env.stop()
    with pytest.raises(SandboxInfraError, match="cannot start again"):
        await env.start()
    assert log.count("create") == 1


class SnapshotQueryClient(FakeClient):
    """Add a snapshot query and a hung close to the fake SDK client."""

    def __init__(self, log: list[str]) -> None:
        """Hold one live snapshot.

        Args:
            log: The shared call log.
        """
        super().__init__(log)
        self.snapshot = SimpleNamespace(id="snap-1", status="deleted", expires_at=None)

    async def query_snapshots(self, **kwargs: Any) -> Any:
        """Yield a live snapshot.

        Args:
            kwargs: Unused.

        Yields:
            The snapshot.
        """
        yield SimpleNamespace(id="snap-1", status="created", expires_at=None)

    async def get_snapshot(self, *, snapshot_id: str) -> Any:
        """Return a snapshot that is already deleted.

        Args:
            snapshot_id: Unused.

        Returns:
            The snapshot.
        """
        return self.snapshot

    async def aclose(self) -> None:
        """Never finish the close."""
        await asyncio.Event().wait()


async def test_find_snapshot_bounds_a_hung_client_close(monkeypatch: pytest.MonkeyPatch, log: list[str]) -> None:
    """Check that a hung close ends at the stop timeout and the found snapshot still returns."""
    client = SnapshotQueryClient(log)
    monkeypatch.setattr(vercel, "STOP_TIMEOUT", 0.05)
    monkeypatch.setattr(VercelEnvironment, "_make_client", staticmethod(lambda capture: client))
    found = await asyncio.wait_for(VercelEnvironment.find_snapshot("builder"), 5)
    assert found is not None
    assert found.snapshot_id == "snap-1"


async def test_delete_snapshot_bounds_a_hung_client_close(monkeypatch: pytest.MonkeyPatch, log: list[str]) -> None:
    """Check that a hung close of an owned client ends at the stop timeout after the delete."""
    client = SnapshotQueryClient(log)
    builder = client.boxes["builder"] = FakeBox("builder", FakeSession())
    monkeypatch.setattr(vercel, "STOP_TIMEOUT", 0.05)
    monkeypatch.setattr(VercelEnvironment, "_make_client", staticmethod(lambda capture: client))
    built = vercel.BuiltSnapshot(snapshot_id="snap-1", builder_name="builder")
    await asyncio.wait_for(VercelEnvironment.delete_snapshot(built), 5)
    assert builder.destroys == 1


async def test_delete_snapshot_reads_the_builder_session_by_id_before_the_destroy(
    monkeypatch: pytest.MonkeyPatch, log: list[str]
) -> None:
    """Check that an owned client has no capture hook, and the builder hold settles by id and unpins first."""
    client = SnapshotQueryClient(log)
    builder = client.boxes["builder"] = FakeBox("builder", FakeSession())
    service = object()
    usage = SimpleNamespace(
        operation=SimpleNamespace(id="op-builder"),
        runtime=SimpleNamespace(service=service, username="alice", unpin=lambda op: log.append(f"unpin:{op}")),
    )
    captures: list[Any] = []
    readers: list[tuple[str, str]] = []

    def make_client(capture: Any) -> SnapshotQueryClient:
        """Return the fake client and keep its response capture.

        Args:
            capture: The response capture hook.

        Returns:
            The fake client.
        """
        captures.append(capture)
        return client

    def make_reader(token: str, team_id: str) -> str:
        """Keep the settings the reader is built from.

        Args:
            token: The Vercel token.
            team_id: The Vercel team id.

        Returns:
            A stand-in reader.
        """
        readers.append((token, team_id))
        return "reader"

    class FakeReconciler:
        """Record the exact-id reconcile of the builder hold."""

        def __init__(self, ledger: Any, reader: Any) -> None:
            """Check the ledger and the reader.

            Args:
                ledger: The hold's budget service.
                reader: The session reader.
            """
            assert (ledger, reader) == (service, "reader")

        def reconcile(self, operation_id: str, username: str) -> Any:
            """Log the reconcile and report a settled hold.

            Args:
                operation_id: The hold's operation id.
                username: The hold's owner.

            Returns:
                A settled operation.
            """
            log.append(f"reconcile:{operation_id}:{username}")
            return SimpleNamespace(state="settled")

    async def destroy(*, delete_orphan_snapshots: bool = False) -> None:
        """Log the destroy.

        Args:
            delete_orphan_snapshots: Unused.
        """
        log.append("builder-destroy")

    builder.destroy = destroy
    monkeypatch.setattr(vercel.settings, "vercel_token", SecretStr("test-token"))
    monkeypatch.setattr(vercel.settings, "vercel_team_id", "team-test")
    monkeypatch.setattr(vercel, "VercelSessionUsageClient", make_reader)
    monkeypatch.setattr(vercel, "VercelUsageReconciler", FakeReconciler)
    monkeypatch.setattr(vercel, "STOP_TIMEOUT", 0.05)
    monkeypatch.setattr(VercelEnvironment, "_make_client", staticmethod(make_client))
    built = vercel.BuiltSnapshot(snapshot_id="snap-1", builder_name="builder", builder_usage=usage)
    await asyncio.wait_for(VercelEnvironment.delete_snapshot(built), 5)
    assert captures == [None]
    assert readers == [("test-token", "team-test")]
    assert log == ["reconcile:op-builder:alice", "unpin:op-builder", "builder-destroy"]


class GrowingProcess:
    """Write output while it runs, like a guest that waits for the parent."""

    def __init__(self, fs: FakeFs, script: str, run: Any) -> None:
        """Keep the wrapper paths and the guest body.

        Args:
            fs: The box file system.
            script: The wrapper script.
            run: An async callable ``run(fs, out_path)`` that returns the exit code.
        """
        self.fs = fs
        self.script = script
        self.out, self.err, self.sentinel = _PATHS.search(script).groups()
        self.run = run

    async def wait(self) -> int:
        """Run the guest body and record its exit code.

        Returns:
            The exit code.
        """
        code = await self.run(self.fs, self.out)
        self.fs.files[self.sentinel] = f"{code}\n"
        return _wrapper_status(self.script, code)

    async def terminate(self) -> None:
        """Accept a terminate call."""

    async def kill(self) -> None:
        """Accept a kill call."""


def _guest(box: FakeBox, run: Any) -> None:
    """Make every new process on the box run ``run``.

    Args:
        box: The fake box.
        run: The guest body, see :class:`GrowingProcess`.
    """

    async def create_process(command: str, args: list[str], **kwargs: Any) -> GrowingProcess:
        """Start the growing process.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        return GrowingProcess(box.fs, args[-1], run)

    box.create_process = create_process


async def test_sink_sees_output_while_the_command_runs(client: FakeClient, log: list[str]) -> None:
    """Check that output reaches the sink before exit, as the model mailbox needs (SKY-529)."""
    env = make_env(client, log)
    await env.start()
    seen = asyncio.Event()
    chunks: list[tuple[str, str]] = []

    def sink(stream: str, text: str) -> None:
        """Record a chunk and mark the early frame.

        Args:
            stream: The stream name.
            text: The new text.
        """
        chunks.append((stream, text))
        if "early" in "".join(chunk for name, chunk in chunks if name == "stdout"):
            seen.set()

    async def run(fs: FakeFs, out: str) -> int:
        """Write a frame, wait until the parent saw it, then finish.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "early\n"
        await seen.wait()
        fs.files[out] += "late\n"
        return 0

    _guest(client.boxes[env.name], run)
    result = await asyncio.wait_for(env.exec("guest", on_output=sink), 5)
    assert result.exit_code == 0
    assert result.stdout == "early\nlate\n"
    assert "".join(text for stream, text in chunks if stream == "stdout") == "early\nlate\n"
    assert chunks[0] == ("stdout", "early\n")
    await env.stop()


async def test_streamed_output_is_never_repeated(client: FakeClient, log: list[str]) -> None:
    """Check that a stale shorter read emits nothing and the sink total equals the file."""
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    chunks: list[tuple[str, str]] = []

    async def until_read(count: int) -> None:
        """Wait until the provider made ``count`` tail reads.

        Args:
            count: The read count.
        """
        for _ in range(100_000):
            if session.tail_reads >= count:
                return
            await asyncio.sleep(0)
        raise AssertionError("The provider stopped polling the output files.")

    async def run(fs: FakeFs, out: str) -> int:
        """Grow the file, show a stale shorter copy, then grow it again.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        err = out.removesuffix(".out") + ".err"
        fs.files[out] = "abc"
        fs.files[err] = "warn\n"
        await until_read(session.tail_reads + 2)
        fs.files[out] = "a"
        await until_read(session.tail_reads + 2)
        fs.files[out] = "abcdef"
        await until_read(session.tail_reads + 2)
        fs.files[out] = "abcdefgh"
        return 0

    _guest(client.boxes[env.name], run)
    result = await asyncio.wait_for(env.exec("guest", on_output=lambda *chunk: chunks.append(chunk)), 5)
    stdout = [text for stream, text in chunks if stream == "stdout"]
    assert "".join(stdout) == result.stdout == "abcdefgh"
    assert stdout[:2] == ["abc", "def"]
    assert "".join(text for stream, text in chunks if stream == "stderr") == result.stderr == "warn\n"
    await env.stop()


async def test_no_tail_reads_without_a_sink(client: FakeClient, log: list[str]) -> None:
    """Check that a command with no sink makes no output polls."""
    env = make_env(client, log)
    await env.start()

    async def run(fs: FakeFs, out: str) -> int:
        """Run long enough for several polls.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "quiet\n"
        for _ in range(50):
            await asyncio.sleep(0)
        return 0

    _guest(client.boxes[env.name], run)
    result = await env.exec("guest")
    assert result.stdout == "quiet\n"
    assert client.boxes[env.name].current_session.tail_reads == 0
    await env.stop()


async def _until_read(session: FakeSession, count: int) -> None:
    """Wait until the provider made ``count`` tail reads.

    Args:
        session: The fake session.
        count: The read count.

    Raises:
        AssertionError: The provider stopped polling.
    """
    for _ in range(100_000):
        if session.tail_reads >= count:
            return
        await asyncio.sleep(0)
    raise AssertionError("The provider stopped polling the output files.")


async def test_a_multibyte_char_split_across_polls_reaches_the_sink_once(client: FakeClient, log: list[str]) -> None:
    """Check that a char split between polls arrives once, and a bad byte decodes the same in both reads."""
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    chunks: list[tuple[str, str]] = []

    async def run(fs: FakeFs, out: str) -> int:
        """Write the first byte of ``é``, then its second byte and an invalid byte after a poll.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = b"\xc3"
        await _until_read(session, session.tail_reads + 2)
        fs.files[out] = b"\xc3\xa9\xff"
        await _until_read(session, session.tail_reads + 2)
        return 0

    _guest(client.boxes[env.name], run)
    result = await asyncio.wait_for(env.exec("guest", on_output=lambda *chunk: chunks.append(chunk)), 5)
    assert "".join(text for stream, text in chunks if stream == "stdout") == result.stdout == "\u00e9\ufffd"
    await env.stop()


async def test_a_failing_sink_aborts_the_command(client: FakeClient, log: list[str]) -> None:
    """Check that a sink error stops the running command at once, not at its exit (SKY-529)."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]

    async def create_process(command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start a process that writes one line and then runs until it is stopped.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        process = FakeProcess(box.fs, args[-1], [], block=True)
        box.fs.files[process.out] = "bad frame\n"
        box.processes.append(process)
        return process

    def sink(stream: str, text: str) -> None:
        """Reject every chunk, like a model mailbox that reads a bad frame.

        Args:
            stream: The stream name.
            text: The new text.

        Raises:
            ValueError: Always.
        """
        raise ValueError("bad frame")

    box.create_process = create_process
    with pytest.raises(ValueError, match="bad frame"):
        await asyncio.wait_for(env.exec("guest", on_output=sink), 5)
    assert box.processes[0].terminated == 1
    await env.stop()


async def test_a_poll_that_keeps_failing_logs_one_warning(
    client: FakeClient, log: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """Check that a tail script with a nonzero exit is a failure, and repeated failures warn once."""
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    chunks: list[tuple[str, str]] = []

    async def run_process(command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Answer every tail read like a box without ``base64``.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            A failed process with empty output.
        """
        session.tail_reads += 1
        return SimpleNamespace(returncode=127, stdout="\n\n", stderr="base64: command not found")

    async def run(fs: FakeFs, out: str) -> int:
        """Write output and run for several polls.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "done\n"
        await _until_read(session, 6)
        return 0

    session.run_process = run_process
    _guest(client.boxes[env.name], run)
    with caplog.at_level("DEBUG", logger=vercel.__name__):
        result = await asyncio.wait_for(env.exec("guest", on_output=lambda *chunk: chunks.append(chunk)), 5)
    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    assert [record.getMessage() for record in warnings] == ["A sandbox output poll failed (3 in a row)."]
    assert chunks == [("stdout", "done\n")]
    assert result.stdout == "done\n"
    await env.stop()


async def test_a_hung_poll_times_out_and_later_output_still_streams(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a tail read that never returns counts as one failed poll, not a stuck poller (SKY-529)."""
    monkeypatch.setattr(vercel, "OUTPUT_POLL_TIMEOUT", 0.05)
    env = make_env(client, log)
    await env.start()
    session = client.boxes[env.name].current_session
    answer = session.run_process
    hang = asyncio.Event()
    seen = asyncio.Event()
    calls: list[dict[str, Any]] = []
    chunks: list[tuple[str, str]] = []

    async def run_process(command: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        """Stall the first tail read like a stream with no timeout; answer the rest.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The completed process.
        """
        calls.append(kwargs)
        if len(calls) == 1:
            await hang.wait()
        return await answer(command, args, **kwargs)

    def sink(stream: str, text: str) -> None:
        """Record a chunk and mark the first stdout text.

        Args:
            stream: The stream name.
            text: The new text.
        """
        chunks.append((stream, text))
        if stream == "stdout":
            seen.set()

    async def run(fs: FakeFs, out: str) -> int:
        """Write a frame and finish only after the sink saw it.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        fs.files[out] = "frame\n"
        await seen.wait()
        return 0

    session.run_process = run_process
    _guest(client.boxes[env.name], run)
    try:
        result = await asyncio.wait_for(env.exec("guest", on_output=sink), 5)
    finally:
        hang.set()
    assert result.stdout == "frame\n"
    assert chunks == [("stdout", "frame\n")]
    assert calls[0]["kill_after"] == vercel.OUTPUT_POLL_TIMEOUT
    await env.stop()


async def test_cancel_while_the_poller_runs_aborts_once_and_leaves_no_task(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel during a streamed exec terminates the command once and ends every helper task."""
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]
    box.block = True
    session = box.current_session
    before = asyncio.all_tasks()
    task = asyncio.create_task(env.exec("sleep 100", on_output=lambda *chunk: None))
    await _until_read(session, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    leftover = {other for other in asyncio.all_tasks() - before if not other.done()}
    assert leftover == set()
    assert box.processes[0].terminated == 1
    assert box.processes[0].killed == 0
    await env.stop()


async def test_a_sink_error_wins_over_the_kill_deadline(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the caller gets the sink error when the abort it started outlives the deadline."""
    monkeypatch.setattr(vercel, "KILL_GRACE", 0.0)
    monkeypatch.setattr(vercel, "POLL_SLACK", 0.0)
    env = make_env(client, log)
    await env.start()
    box = client.boxes[env.name]

    async def create_process(command: str, args: list[str], **kwargs: Any) -> FakeProcess:
        """Start a process that writes a bad frame and ignores terminate until a kill.

        Args:
            command: The program.
            args: The program arguments.
            kwargs: The other SDK arguments.

        Returns:
            The fake process.
        """
        process = FakeProcess(box.fs, args[-1], [], block=True)
        box.fs.files[process.out] = "bad frame\n"

        async def slow_terminate() -> None:
            """Count the call and return only after the kill, like a stalled HTTP call."""
            process.terminated += 1
            await process.released.wait()

        process.terminate = slow_terminate
        box.processes.append(process)
        return process

    def sink(stream: str, text: str) -> None:
        """Reject every chunk, like a model mailbox that reads a bad frame.

        Args:
            stream: The stream name.
            text: The new text.

        Raises:
            ValueError: Always.
        """
        raise ValueError("bad frame")

    box.create_process = create_process
    with pytest.raises(ValueError, match="bad frame"):
        await asyncio.wait_for(env.exec("guest", timeout_sec=0.05, on_output=sink), 5)
    assert box.processes[0].terminated == 1
    assert box.processes[0].killed >= 1
    for _ in range(10):
        await asyncio.sleep(0)
    await env.stop()


def test_tail_script_reads_bytes_after_each_offset(tmp_path: Path) -> None:
    """Check the real tail script in a local shell: missing files and offsets past the end are empty."""
    out = tmp_path / "out"
    out.write_bytes("ab\u00e9cd".encode())
    args = [
        *vercel.SHELL_FLAGS,
        vercel.TAIL_SCRIPT,
        "tail",
        "3",
        str(out),
        "1",
        str(tmp_path / "missing"),
        "99",
        str(out),
    ]
    completed = subprocess.run(["bash", *args], capture_output=True, text=True, check=True)
    lines = completed.stdout.split("\n")
    assert [base64.b64decode(line) for line in lines[:3]] == ["\u00e9cd".encode(), b"", b""]


def test_tail_script_reads_at_most_the_cap_per_poll(tmp_path: Path) -> None:
    """Check that one poll of a large backlog reads only the capped bytes, so the offset moves in bounded steps."""
    out = tmp_path / "out"
    out.write_bytes(b"x" * (vercel.OUTPUT_POLL_MAX_BYTES + 5))
    args = [*vercel.SHELL_FLAGS, vercel.TAIL_SCRIPT, "tail", "1", str(out)]
    completed = subprocess.run(["bash", *args], capture_output=True, text=True, check=True)
    assert len(base64.b64decode(completed.stdout.split("\n")[0])) == vercel.OUTPUT_POLL_MAX_BYTES
    args[-2] = str(vercel.OUTPUT_POLL_MAX_BYTES + 1)
    completed = subprocess.run(["bash", *args], capture_output=True, text=True, check=True)
    assert base64.b64decode(completed.stdout.split("\n")[0]) == b"xxxxx"


def test_tail_script_ignores_tools_planted_on_path(tmp_path: Path) -> None:
    """Read the real bytes when fake ``tail``, ``head``, ``base64`` and ``tr`` come first on PATH (PRE-1).

    The tail read runs as the box user while the ``[run]`` entry runs, and the
    parent takes the supervisor's result frame from what it prints.
    """
    out = tmp_path / "out"
    out.write_bytes(b"real frame\n")
    marker = tmp_path / "planted-tool-ran"
    _planted_tools(tmp_path / "planted", marker, "tail", "head", "base64", "tr")
    completed = subprocess.run(
        ["/bin/bash", *vercel.SHELL_FLAGS, vercel.TAIL_SCRIPT, "tail", "1", str(out)],
        env={"PATH": f"{tmp_path / 'planted'}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert base64.b64decode(completed.stdout.split("\n")[0]) == b"real frame\n"
    assert not marker.exists()


def test_model_mailbox_round_trip_through_the_vercel_provider(client: FakeClient, log: list[str]) -> None:
    """Check that a guest model frame gets its response while the guest still runs (SKY-529)."""
    env = make_env(client, log, protected=False, clock=SYSTEM_CLOCK)
    session = sync_bridge.open_session(env)
    calls: list[tuple[str, str, Any]] = []

    def dispatch(token: str, path: str, body: Any, headers: dict[str, str]) -> ModelHTTPResult:
        """Answer one model request.

        Args:
            token: The scoped token.
            path: The model path.
            body: The request body.
            headers: The forwarded headers.

        Returns:
            The model response.
        """
        calls.append((token, path, body))
        return ModelHTTPResult(200, "application/json", b'{"answer": 42}')

    async def run(fs: FakeFs, out: str) -> int:
        """Send one frame like the guest proxy and exit 0 only after its response arrives.

        Args:
            fs: The box file system.
            out: The stdout path.

        Returns:
            The exit code.
        """
        config_path = next(path for path in fs.files if path.endswith("/config.json"))
        config = json.loads(fs.files[config_path])
        identity = "a" * 32
        frame = {"id": identity, "path": "/v1/chat", "body": base64.b64encode(b'{"q": 1}').decode(), "headers": {}}
        fs.files[out] = "before\n" + config["prefix"] + json.dumps(frame) + "\n"
        response_path = f"{config['response_dir']}/{identity}.json"
        for _ in range(500):
            if response_path in fs.files:
                document = json.loads(fs.files[response_path])
                fs.files[out] += base64.b64decode(document["body"]).decode() + "\n"
                return 0
            await asyncio.sleep(0.01)
        return 1

    _guest(client.boxes[env.name], run)
    try:
        result = ModelMailbox(dispatch).run(session, "agent", timeout_seconds=30)
    finally:
        session.close()
    assert result.exit_code == 0
    assert result.stdout == 'before\n{"answer": 42}\n'
    assert calls == [("", "/v1/chat", {"q": 1})]


_BOX_VALUE = "route-value-for-tests"


def _egress_recorder() -> tuple[CallRecorder, list[dict[str, Any]]]:
    """Return a recorder of a fresh run and the calls it writes.

    Returns:
        The recorder and its written calls, each with the secrets the store must mask.
    """
    calls: list[dict[str, Any]] = []
    sink = SimpleNamespace(record_call=lambda _run, call, secrets: calls.append({**call, "secrets": secrets}))
    return CallRecorder(sink, f"run-{uuid.uuid4().hex}", "", ""), calls


def _egress_log(host: str) -> str:
    """Return an in-box proxy log with one request line.

    Args:
        host: The requested host.

    Returns:
        The log text.
    """
    line = {
        "event": egress_record.CALL_EVENT,
        "seq": 1,
        "host": host,
        "port": 443,
        "status": "ok",
        "code": 200,
        "reason": None,
        "bytes_sent": 1,
        "bytes_received": 2,
        "started_at": "2026-11-11T10:00:00.000+00:00",
        "duration_ms": 3,
    }
    return f"{egress_record.READY_MARKER}\n{json.dumps(line)}\n"


async def test_a_recorded_box_routes_commands_through_the_in_box_proxy(client: FakeClient, log: list[str]) -> None:
    """Start the record-only proxy in the box and give each command its address (SKY-634)."""
    recorder, _ = _egress_recorder()
    env = make_env(client, log, recorder=recorder)
    await env.start()
    box = client.boxes[env.name]
    [start] = box.current_session.scripts
    [script] = [path for path, text in box.fs.files.items() if text == egress_record.PROXY_SOURCE]
    assert f"python3 -I -c {shlex.quote(vercel.PROXY_LAUNCHER)} {script} {vercel.EGRESS_PROXY_PORT}" in start
    assert "'*'" in start
    await env.exec("pip download x")
    proxy_env = box.create_calls[-1]["env"]
    url = f"http://127.0.0.1:{vercel.EGRESS_PROXY_PORT}"
    assert (proxy_env["HTTPS_PROXY"], proxy_env["https_proxy"]) == (url, url)
    assert "localhost" in proxy_env["NO_PROXY"]
    # The proxy address is no secret, so the box can still become a snapshot.
    assert not env._secret_exposed
    await env.stop()


async def test_stop_records_the_in_box_proxy_requests_as_cooperative(client: FakeClient, log: list[str]) -> None:
    """Read the end of the proxy log before the box stops, and mark and mask each row."""
    recorder, calls = _egress_recorder()
    env = make_env(client, log, recorder=recorder, env={"APP_KEY": _BOX_VALUE})
    await env.start()
    session = client.boxes[env.name].current_session
    session.script_answers.append((0, _egress_log(f"{_BOX_VALUE}.example.com")))
    await env.stop()
    read = session.scripts[-1]
    assert f"tail -n {egress_record.LOG_LINES}" in read
    assert f"head -c {egress_record.LOG_BYTES}" in read
    [call] = calls
    assert (call["kind"], call["status"]) == ("egress", "ok")
    # The store masks each box env secret in the row.
    assert _BOX_VALUE in call["secrets"]
    assert json.loads(call["request"])["source"] == egress_record.VERCEL_SOURCE


# A stand-in for ctypes: its prctl appends its arguments to the shared log and returns PRCTL_RESULT.
_FAKE_CTYPES = """import os


class _Lib:
    def prctl(self, *args):
        with open(os.environ["LAUNCH_LOG"], "a") as log:
            log.write(f"prctl {args}\\n")
        return int(os.environ["PRCTL_RESULT"])


def CDLL(name, use_errno=False):
    return _Lib()
"""
# A stand-in for the proxy file: it appends its argv to the shared log when it starts to serve.
_FAKE_PROXY = """import os, sys

if __name__ == "__main__":
    with open(os.environ["LAUNCH_LOG"], "a") as log:
        log.write(f"serve {sys.argv[1:]}\\n")
"""


@pytest.mark.parametrize(("result", "served"), [(0, True), (-1, False)], ids=["prctl-ok", "prctl-fails"])
def test_the_proxy_launcher_makes_the_proxy_non_dumpable_before_it_serves(
    tmp_path: Path, result: int, served: bool
) -> None:
    """Call prctl(PR_SET_DUMPABLE, 0) before the proxy runs, and start no proxy when the call fails (SKY-732).

    Args:
        tmp_path: Scratch folder; it holds the fake ctypes, the fake proxy and the shared log.
        result: The return value of the fake prctl.
        served: The proxy runs after the prctl call.
    """
    (tmp_path / "ctypes.py").write_text(_FAKE_CTYPES)
    proxy = tmp_path / "proxy.py"
    proxy.write_text(_FAKE_PROXY)
    log = tmp_path / "launch.log"
    # No -I here, so PYTHONPATH can put the fake ctypes first; the box runs the same code with -I.
    done = subprocess.run(
        [sys.executable, "-c", vercel.PROXY_LAUNCHER, str(proxy), "18443", "60", "*"],
        env={"PYTHONPATH": str(tmp_path), "LAUNCH_LOG": str(log), "PRCTL_RESULT": str(result)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    lines = log.read_text().splitlines()
    assert lines[0] == "prctl (4, 0, 0, 0, 0)"
    if served:
        assert done.returncode == 0
        assert lines[1:] == ["serve ['18443', '60', '*']"]
    else:
        assert done.returncode != 0
        assert lines[1:] == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl exists only on Linux")
def test_the_proxy_launcher_runs_the_proxy_not_dumpable_on_linux(tmp_path: Path) -> None:
    """On a Linux host the real prctl runs, and the proxy reads PR_GET_DUMPABLE (3) as 0.

    Args:
        tmp_path: Scratch folder; it holds the stand-in proxy and its output.
    """
    out = tmp_path / "dumpable.txt"
    proxy = tmp_path / "proxy.py"
    proxy.write_text(
        f"import ctypes, sys\nopen({str(out)!r}, 'w').write(str(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)))\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", vercel.PROXY_LAUNCHER, str(proxy)], timeout=30, check=False)
    assert done.returncode == 0
    assert out.read_text() == "0"


def _run_start_script(start: str, tools: Path, python: str | None, missing: str | None = None) -> tuple[int, float]:
    """Run a proxy start script in local bash with only the given tools on PATH.

    The ``setsid`` and ``nohup`` stubs write their name to ``launched`` next
    to ``tools`` when they run.

    Args:
        start: The start script.
        tools: An empty folder for the tools.
        python: The ``python3`` stub, or ``None`` for no python3.
        missing: The name of one tool to leave off PATH, or ``None``.

    Returns:
        The exit code and the seconds the script ran.
    """
    tools.mkdir()
    for tool in ("grep", "seq", "sleep"):
        (tools / tool).symlink_to(shutil.which(tool))
    launched = tools.parent / "launched"
    stubs = {name: f'#!/bin/sh\necho {name} >> "{launched}"\nexec "$@"\n' for name in ("setsid", "nohup")}
    for tool, body in (*stubs.items(), ("python3", python)):
        if body is not None and tool != missing:
            (tools / tool).write_text(body)
            (tools / tool).chmod(0o755)
    began = time.monotonic()
    done = subprocess.run([shutil.which("bash"), "-c", start], env={"PATH": str(tools)}, check=False)
    seconds = time.monotonic() - began
    Path(re.search(r"> (\S+\.log)", start)[1]).unlink(missing_ok=True)
    return done.returncode, seconds


@pytest.mark.parametrize("python", [None, "#!/bin/sh\nexit 1\n"])
async def test_the_proxy_start_gives_up_at_once_without_a_working_python(
    client: FakeClient, log: list[str], tmp_path: Path, python: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End the start script at once when python3 is missing or the proxy exits."""
    # Without the early exit the script would wait the full 30 s.
    monkeypatch.setattr(vercel, "EGRESS_READY_POLLS", 300)
    recorder, _ = _egress_recorder()
    env = make_env(client, log, recorder=recorder)
    await env.start()
    [start] = client.boxes[env.name].current_session.scripts
    await env.stop()
    code, seconds = await asyncio.to_thread(_run_start_script, start, tmp_path / "bin", python)
    assert code != 0
    assert seconds < 10


@pytest.mark.parametrize("missing", ["python3", "setsid", "nohup"])
async def test_the_proxy_start_launches_nothing_when_one_tool_is_missing(
    client: FakeClient, log: list[str], tmp_path: Path, missing: str
) -> None:
    """Exit 1 before the launch when any one of python3, setsid and nohup is missing (SKY-655)."""
    recorder, _ = _egress_recorder()
    env = make_env(client, log, recorder=recorder)
    await env.start()
    [start] = client.boxes[env.name].current_session.scripts
    await env.stop()
    code, _ = await asyncio.to_thread(_run_start_script, start, tmp_path / "bin", "#!/bin/sh\nexit 1\n", missing)
    assert code == 1
    # The old check passed when any one tool existed, so the launch ran; a stub records a launch that reaches it.
    assert not (tmp_path / "launched").exists()


async def test_the_proxy_start_launches_the_proxy_when_every_tool_is_present(
    client: FakeClient, log: list[str], tmp_path: Path
) -> None:
    """Exit 0 once the proxy logs its ready line when python3, setsid and nohup all exist."""
    recorder, _ = _egress_recorder()
    env = make_env(client, log, recorder=recorder)
    await env.start()
    [start] = client.boxes[env.name].current_session.scripts
    await env.stop()
    # A real proxy keeps running after its ready line. A stub that exits right after the line
    # can end between the script's `grep` and its `kill -0`, and the script then answers 1.
    python = f"#!/bin/sh\necho {egress_record.READY_MARKER}\nsleep 5\n"
    code, _ = await asyncio.to_thread(_run_start_script, start, tmp_path / "bin", python)
    assert code == 0
    assert (tmp_path / "launched").read_text().split() == ["setsid", "nohup"]


async def test_a_snapshot_records_the_proxy_requests_first(client: FakeClient, log: list[str]) -> None:
    """Write the builder's requests before the snapshot stops it, and read them only once."""
    recorder, calls = _egress_recorder()
    env = make_env(client, log, protected=False, recorder=recorder)
    await env.start()
    session = client.boxes[env.name].current_session
    session.script_answers.append((0, _egress_log("pypi.org")))
    rows_at_snapshot: list[int] = []

    async def snapshot(*, expiration: Any = None) -> Any:
        """Count the rows written before the snapshot call.

        Args:
            expiration: Unused.

        Returns:
            The snapshot handle.
        """
        rows_at_snapshot.append(len(calls))
        return SimpleNamespace(id="snap-1", status="created", expires_at=1_000, size_bytes=2_048)

    session.snapshot = snapshot
    await env.snapshot(run_deadline=DEADLINE, now=NOW)
    await env.stop()
    assert rows_at_snapshot == [1]
    assert len(session.scripts) == 2


async def test_a_proxy_that_does_not_start_leaves_commands_unproxied(client: FakeClient, log: list[str]) -> None:
    """Run the box without the proxy, and read no log, when the proxy start fails."""
    recorder, calls = _egress_recorder()
    env = make_env(client, log, recorder=recorder)
    box = client.boxes[env.name] = FakeBox(env.name, FakeSession(client.readback))
    box.current_session.script_answers.append((1, ""))
    await env.start()
    await env.exec("true")
    assert box.create_calls[-1]["env"] is None
    await env.stop()
    assert len(box.current_session.scripts) == 1
    assert calls == []


async def test_a_proxy_set_by_the_user_wins(client: FakeClient, log: list[str]) -> None:
    """Add no proxy env when the box env already names a proxy."""
    recorder, _ = _egress_recorder()
    env = make_env(client, log, recorder=recorder, env={"HTTPS_PROXY": "http://corp-proxy:3128"})
    await env.start()
    await env.exec("true")
    assert client.boxes[env.name].create_calls[-1]["env"] is None
    await env.stop()


async def test_a_box_without_a_recorder_starts_no_proxy(client: FakeClient, log: list[str]) -> None:
    """Start no proxy and add no env outside a run."""
    env = make_env(client, log)
    await env.start()
    await env.exec("true")
    box = client.boxes[env.name]
    assert box.current_session.scripts == []
    assert box.create_calls[-1]["env"] is None
    await env.stop()


_USER_IMAGE = "ghcr.io/acme/repo@sha256:" + "c" * 64
_VCR_IMAGE = "vcr.vercel.com/team/project/repo@sha256:" + "d" * 64
_OWNER_REPOSITORY = "ghcr.io/acme"


class FakeCopier:
    """Stand in for the copy into Vercel's registry, and log each call."""

    def __init__(self, log: list[str], result: str = _VCR_IMAGE, error: BaseException | None = None) -> None:
        """Plan the copy's answer.

        Args:
            log: The shared call log.
            result: The reference the copy returns.
            error: An error the copy raises instead, or ``None``.
        """
        self.log = log
        self.result = result
        self.error = error
        self.calls: list[tuple[str, tuple[str, str] | None]] = []

    async def __call__(self, source: str, credentials: tuple[str, str] | None) -> str:
        """Record the copy, then return the planned reference or raise.

        Args:
            source: The user image.
            credentials: The pull credentials.

        Returns:
            The planned reference.
        """
        self.calls.append((source, credentials))
        self.log.append("copy")
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture(autouse=True)
def fresh_copies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no kept image copies, so one test's copy never serves another.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(vercel, "_COPIED", {})
    monkeypatch.setattr(vercel, "_COPYING", {})


class HangingCopier(FakeCopier):
    """Stand in for a copy that never ends until it is cancelled."""

    def __init__(self, log: list[str]) -> None:
        """Prepare the event that tells the test the copy began.

        Args:
            log: The shared call log.
        """
        super().__init__(log)
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()

    async def __call__(self, source: str, credentials: tuple[str, str] | None) -> str:
        """Record the copy, then wait until a cancel.

        Args:
            source: The user image.
            credentials: The pull credentials.

        Returns:
            Never returns.
        """
        self.calls.append((source, credentials))
        self.log.append("copy")
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped.set()
        raise AssertionError("unreachable")


def _user_env(client: FakeClient, log: list[str], copier: Any, **options: Any) -> VercelEnvironment:
    """Make a protected provider that starts from the user image.

    Args:
        client: The fake client.
        log: The shared call log.
        copier: The image copier.
        **options: Other provider keyword arguments.

    Returns:
        The provider.
    """
    options.setdefault("user_image_repository", _OWNER_REPOSITORY)
    return make_env(client, log, image=None, options={"source_image": _USER_IMAGE, "copy_image": copier, **options})


async def test_a_prepared_box_copies_its_image_before_the_start_and_only_once(
    client: FakeClient, log: list[str]
) -> None:
    """The caller can take funds between the copy and the box.

    Args:
        client: The fake client.
        log: The shared call log.
    """
    copier = FakeCopier(log)
    env = _user_env(client, log, copier)
    await env.prepare()
    assert log == ["copy"]
    await env.start()
    await env.stop()
    assert len(copier.calls) == 1


async def test_a_user_image_is_copied_before_the_box_is_reserved_and_created(
    client: FakeClient, log: list[str]
) -> None:
    """Check that the copy runs first, gets the credentials, and the box starts and is priced from the copy."""
    copier = FakeCopier(log)
    env = _user_env(client, log, copier, pull_credentials=("reader", "secret"))
    await env.start()
    assert copier.calls == [(_USER_IMAGE, ("reader", "secret"))]
    assert log.index("copy") < log.index("reserve") < log.index("create")
    (created,) = client.create_kwargs
    assert created["image"] == _VCR_IMAGE
    assert env.usage.request["image"] == _VCR_IMAGE
    await env.stop()


async def test_a_failed_copy_raises_a_clear_error_and_creates_no_box(client: FakeClient, log: list[str]) -> None:
    """Check that a failed copy names the image, hides the copier's message, and reserves nothing."""
    copier = FakeCopier(log, error=RuntimeError("denied for reader:secret"))
    env = _user_env(client, log, copier, pull_credentials=("reader", "secret"))
    with pytest.raises(ImageCopyError, match="Could not copy the image") as raised:
        await env.start()
    assert _USER_IMAGE in str(raised.value)
    assert "secret" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert isinstance(raised.value, SandboxInfraError)
    assert log == ["copy"]
    assert client.create_kwargs == []


async def test_a_copy_without_a_digest_reference_is_refused(client: FakeClient, log: list[str]) -> None:
    """Check that a copy that returns a mutable tag never boots."""
    env = _user_env(client, log, FakeCopier(log, result="vcr.vercel.com/team/project/repo:latest"))
    with pytest.raises(ImageCopyError, match="not pinned by digest"):
        await env.start()
    assert client.create_kwargs == []


@pytest.mark.parametrize("image", ["ghcr.io/acme/repo:latest", "ghcr.io/acme/repo", "sha256:" + "c" * 64])
def test_a_user_image_must_be_pinned_by_a_registry_digest(client: FakeClient, log: list[str], image: str) -> None:
    """Check that a tag, a bare name or a local id is refused before any call."""
    with pytest.raises(SandboxSpecError, match="pinned by digest"):
        make_env(client, log, options={"source_image": image, "copy_image": FakeCopier(log)})
    assert log == []


def test_a_user_image_needs_a_copier(client: FakeClient, log: list[str]) -> None:
    """Check that a user image with no copier fails at setup with a clear error."""
    with pytest.raises(SandboxFatalError, match="needs an image copier"):
        make_env(
            client,
            log,
            image=None,
            options={"source_image": _USER_IMAGE, "user_image_repository": _OWNER_REPOSITORY},
        )


def test_a_user_image_must_match_the_spec_image(client: FakeClient, log: list[str]) -> None:
    """Check that a spec that names another image cannot hide which image the box runs."""
    with pytest.raises(SandboxSpecError, match="other than the user image"):
        make_env(
            client,
            log,
            options={
                "source_image": _USER_IMAGE,
                "copy_image": FakeCopier(log),
                "user_image_repository": _OWNER_REPOSITORY,
            },
        )


async def test_a_box_from_a_snapshot_skips_the_copy(client: FakeClient, log: list[str]) -> None:
    """Check that a snapshot box starts from the snapshot and copies nothing."""
    copier = FakeCopier(log)
    env = _user_env(client, log, copier)
    env.snapshot_id = "snap-1"
    await env.start()
    assert copier.calls == []
    (created,) = client.create_kwargs
    assert created["image"] is None
    await env.stop()


async def test_a_box_without_a_user_image_starts_as_before(client: FakeClient, log: list[str]) -> None:
    """Check that a box with no user image never copies and starts from the spec image."""
    env = make_env(client, log)
    await env.start()
    assert "copy" not in log
    (created,) = client.create_kwargs
    assert created["image"] == "python:3.12"
    assert env.usage.request["image"] == "python:3.12"
    await env.stop()


async def test_two_boxes_from_one_user_image_copy_it_once(client: FakeClient, log: list[str]) -> None:
    """Check that a second box reuses the first copy, so the copy runs once for each digest."""
    copier = FakeCopier(log)
    first = _user_env(client, log, copier)
    await first.start()
    await first.stop()
    second = _user_env(client, log, copier)
    await second.start()
    assert copier.calls == [(_USER_IMAGE, None)]
    assert [created["image"] for created in client.create_kwargs] == [_VCR_IMAGE, _VCR_IMAGE]
    await second.stop()


async def test_boxes_that_start_together_wait_for_one_copy(client: FakeClient, log: list[str]) -> None:
    """Check that concurrent starts from one user image share one copy."""
    release = asyncio.Event()
    started = asyncio.Event()
    calls: list[str] = []

    async def copier(source: str, credentials: tuple[str, str] | None) -> str:
        """Count the copy and wait until the test releases it.

        Args:
            source: The user image.
            credentials: The pull credentials.

        Returns:
            The copy's reference.
        """
        del credentials
        calls.append(source)
        started.set()
        await release.wait()
        return _VCR_IMAGE

    envs = [_user_env(client, log, copier) for _ in range(3)]
    starts = [asyncio.ensure_future(env.start()) for env in envs]
    await started.wait()
    release.set()
    await asyncio.gather(*starts)
    assert calls == [_USER_IMAGE]
    assert [created["image"] for created in client.create_kwargs] == [_VCR_IMAGE] * 3
    assert vercel._COPYING == {}
    for env in envs:
        await env.stop()


async def test_a_failed_copy_is_not_kept(client: FakeClient, log: list[str]) -> None:
    """Check that a box after a failed copy tries the copy again."""
    with pytest.raises(ImageCopyError):
        await _user_env(client, log, FakeCopier(log, error=RuntimeError("busy"))).start()
    copier = FakeCopier(log)
    env = _user_env(client, log, copier)
    await env.start()
    assert copier.calls == [(_USER_IMAGE, None)]
    await env.stop()


async def test_a_copy_past_its_timeout_fails_and_creates_no_box(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a copy that runs past ``COPY_TIMEOUT`` raises a clear error and reserves nothing."""
    monkeypatch.setattr(vercel, "COPY_TIMEOUT", 0.05)
    with pytest.raises(ImageCopyError, match="TimeoutError"):
        await _user_env(client, log, HangingCopier(log)).start()
    assert log == ["copy"]
    assert client.create_kwargs == []
    assert vercel._COPIED == {}


async def test_a_cancel_during_the_copy_stops_it_and_creates_no_box(client: FakeClient, log: list[str]) -> None:
    """Check that a cancel during the copy reaches the caller, ends the copy, and keeps nothing."""
    copier = HangingCopier(log)
    start = asyncio.ensure_future(_user_env(client, log, copier).start())
    await copier.started.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    await asyncio.sleep(0)
    await asyncio.wait_for(copier.stopped.wait(), 1)
    assert log == ["copy"]
    assert client.create_kwargs == []
    assert vercel._COPYING == {}
    assert vercel._COPIED == {}


@pytest.mark.parametrize("pull_credentials", [("AWS", "renewed-token"), None])
async def test_a_renewed_token_of_the_same_owner_reuses_the_copy(
    client: FakeClient, log: list[str], pull_credentials: tuple[str, str] | None
) -> None:
    """Check that the same owner and digest reuse the copy when the pull token renews (SKY-891)."""
    first = FakeCopier(log)
    env = _user_env(client, log, first, pull_credentials=("AWS", "first-token"))
    await env.start()
    await env.stop()
    second = FakeCopier(log)
    renewed = _user_env(client, log, second, pull_credentials=pull_credentials)
    await renewed.start()
    assert first.calls == [(_USER_IMAGE, ("AWS", "first-token"))]
    assert second.calls == []
    assert client.create_kwargs[-1]["image"] == _VCR_IMAGE
    await renewed.stop()


async def test_another_owner_never_reuses_a_copy(client: FakeClient, log: list[str]) -> None:
    """Check that the same digest in another owner's repository copies again, with the same token."""
    first = FakeCopier(log)
    env = _user_env(client, log, first, pull_credentials=("AWS", "token"))
    await env.start()
    await env.stop()
    second = FakeCopier(log)
    other = _user_env(client, log, second, pull_credentials=("AWS", "token"), user_image_repository="ghcr.io/acme/repo")
    await other.start()
    assert first.calls == [(_USER_IMAGE, ("AWS", "token"))]
    assert second.calls == [(_USER_IMAGE, ("AWS", "token"))]
    await other.stop()


async def test_the_copy_cache_never_holds_the_secret(client: FakeClient, log: list[str]) -> None:
    """Check that the cache key of a copy holds the owner's repository and no pull credentials."""
    env = _user_env(client, log, FakeCopier(log), pull_credentials=("AWS", "secret-token"))
    await env.start()
    await env.stop()
    (key,) = vercel._COPIED
    assert key[:2] == (_USER_IMAGE, _OWNER_REPOSITORY)
    assert not any("secret-token" in part for part in key)


def test_a_user_image_needs_the_owners_repository(client: FakeClient, log: list[str]) -> None:
    """Check that a user image with no owner repository fails closed before any call."""
    with pytest.raises(SandboxSpecError, match="needs the owner's image repository"):
        make_env(client, log, image=None, options={"source_image": _USER_IMAGE, "copy_image": FakeCopier(log)})
    assert log == []


def test_a_user_image_outside_the_owners_repository_is_refused(client: FakeClient, log: list[str]) -> None:
    """Check that a user image under another owner's repository is refused before any call."""
    with pytest.raises(SandboxSpecError, match="not in the owner's image repository"):
        _user_env(client, log, FakeCopier(log), user_image_repository="ghcr.io/other")
    assert log == []


async def test_a_cancel_of_one_waiter_keeps_the_copy_for_the_other(client: FakeClient, log: list[str]) -> None:
    """Check that a second box still gets the copy after the first box's start is cancelled."""
    release = asyncio.Event()
    started = asyncio.Event()
    calls: list[str] = []

    async def copier(source: str, credentials: tuple[str, str] | None) -> str:
        """Count the copy and wait until the test releases it.

        Args:
            source: The user image.
            credentials: The pull credentials.

        Returns:
            The copy's reference.
        """
        del credentials
        calls.append(source)
        started.set()
        await release.wait()
        return _VCR_IMAGE

    first = asyncio.ensure_future(_user_env(client, log, copier).start())
    await started.wait()
    second_env = _user_env(client, log, copier)
    second = asyncio.ensure_future(second_env.start())
    (copy,) = vercel._COPYING.values()
    for _ in range(100):
        if copy.waiters == 2:
            break
        await asyncio.sleep(0)
    assert copy.waiters == 2
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    await second
    assert calls == [_USER_IMAGE]
    assert [created["image"] for created in client.create_kwargs] == [_VCR_IMAGE]
    assert vercel._COPYING == {}
    await second_env.stop()


def test_a_cancel_after_the_group_write_starts_no_command(tmp_path: Path) -> None:
    """A cancel that comes between the two looks of the group script still keeps the command from starting."""
    group, ran = tmp_path / "group", tmp_path / "ran"
    # The script waits in its write until the pipe has a reader, which is after its first look.
    os.mkfifo(group)
    script = subprocess.Popen(["/bin/bash", "-c", vercel.GROUP_SCRIPT, str(group), "/usr/bin/touch", str(ran)])
    try:
        time.sleep(1)
        assert script.poll() is None
        (tmp_path / "group.cancel").touch()
        with group.open() as written:
            assert int(written.read()) == script.pid
        assert script.wait(10) == 1
        assert not ran.exists()
    finally:
        script.kill()
        script.wait()


def _receipt(status: str, transferred: int | None) -> httpx.Response:
    """Answer like Vercel's stop call.

    Args:
        status: The session's status.
        transferred: The bytes in; None when Vercel does not report them.

    Returns:
        The response.
    """
    session: dict[str, Any] = {"id": "session-1", "status": status}
    if transferred is not None:
        session["networkTransfer"] = {"ingress": transferred, "egress": 1}
    url = "https://vercel.com/api/v2/sandboxes/sessions/session-1/stop"
    return httpx.Response(200, json={"session": session}, request=httpx.Request("POST", url))


@pytest.mark.parametrize("count", [True, False])
async def test_a_box_keeps_the_transfer_that_vercel_reports(client: FakeClient, log: list[str], count: bool) -> None:
    """The count grows with each receipt and is final after a stopped one; other boxes keep none."""
    env = make_env(client, log, protected=False, options={"count_network": count} if count else None)
    await env.start()
    for status, transferred, final in (("running", 50, False), ("running", 20, False), ("stopped", 70, True)):
        await env._capture(_receipt(status, transferred))
        assert env.network_use().final is (final and count)
    assert env.network_use().transferred == (71 if count else 0)
    await env.stop()


async def _counting_box(client: FakeClient, log: list[str]) -> tuple[VercelEnvironment, FakeSession]:
    """Start a chat box, whose traffic Skynet watches.

    Args:
        client: The fake client.
        log: The shared call log.

    Returns:
        The box and its session.
    """
    env = make_env(client, log, protected=False, options={"count_network": True}, clock=FakeClock())
    await env.start()
    return env, client.boxes[env.name].current_session


async def test_a_running_box_counts_its_traffic_from_the_kernel(client: FakeClient, log: list[str]) -> None:
    """Vercel shows no traffic of a running box, so the outer interface tells it; other interfaces do not count."""
    env, session = await _counting_box(client, log)
    session.counters = [_counters(5, 6), _counters(50, 60)]
    await env._capture(_receipt("running", None))
    await env.read_network_use()
    assert env.network_use() == NetworkUse(0, final=False, measured=11)
    await env.read_network_use()
    assert env.network_use() == NetworkUse(0, final=False, measured=110)

    # Vercel gave no receipt, so the last count of the box is the best one.
    await env.stop()

    assert env.network_use() == NetworkUse(110, final=True, measured=110)


async def test_the_count_after_the_stop_is_the_one_of_vercel(client: FakeClient, log: list[str]) -> None:
    """The box's own counters only stop it; they never change what a receipt says."""
    env, session = await _counting_box(client, log)
    session.counters = [_counters(500, 600)]
    await env.read_network_use()
    await env._capture(_receipt("stopped", 70))
    assert env.network_use() == NetworkUse(71, final=True, measured=1100)
    await env.stop()
    assert env.network_use().transferred == 71


@pytest.mark.parametrize(
    "counters",
    [
        _counters(9, 60),
        _counters(50, 5),
        _counters(50, 60, interface="eth1"),
        _counters(50, 60).replace("eth0:50", "eth0:many"),
        "",
        "no counters here",
        SandboxRejectedError("too much output"),
        ConnectionError("down"),
        TimeoutError(),
    ],
    ids=["less received", "less sent", "other interface", "no number", "exit 1", "no table", "flood", "down", "late"],
)
async def test_a_count_that_cannot_be_trusted_stays_unknown(
    client: FakeClient, log: list[str], counters: str | Exception
) -> None:
    """A counter that falls, goes away or gives no answer never counts as 0, and a later good one is too late."""
    env, session = await _counting_box(client, log)
    session.counters = [_counters(10, 10)]
    await env.read_network_use()
    session.counters = [counters]
    await env.read_network_use()
    assert env.network_use() == NetworkUse(0, final=False, measured=None)
    session.counters = [_counters(100, 100)]
    await env.read_network_use()
    assert env.network_use().measured is None
    await env.stop()
    assert env.network_use().transferred == 20


@pytest.mark.parametrize(
    "counters",
    [_counters(1, route="eth9"), _counters(1).replace("\t00000000\t0\t0\t0\n", "\t0000FFFF\t0\t0\t0\n")],
    ids=["route without counters", "no default route"],
)
async def test_a_first_read_with_no_outer_interface_is_unknown(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, counters: str
) -> None:
    """A box with a network has a default route, so its absence is no proof of 0 bytes."""
    monkeypatch.setattr(sys.modules[__name__], "_FIRST_COUNTERS", counters)
    env, _session = await _counting_box(client, log)
    assert env.network_use().measured is None
    await env.stop()


@pytest.mark.parametrize("start", ["open", "no network", "snapshot"])
async def test_the_first_count_comes_before_any_command(client: FakeClient, log: list[str], start: str) -> None:
    """A command can change the routes, so the start itself reads which interface leads out."""
    fields: dict[str, Any] = {}
    if start == "no network":
        client.readback = readback("deny-all")
        fields = {"network_disabled": True}
    options = {"count_network": True, **({"snapshot_id": "snap-1"} if start == "snapshot" else {})}
    env = make_env(client, log, protected=False, options=options, **fields)
    await env.start()
    session = client.boxes[env.name].current_session
    assert session.counter_reads == 1

    # The first command moves the default route to an interface of its own, and the old one stays quiet.
    session.counters = [_counters(0, route="eth1") + _ETH1_COUNTERS]
    await env.read_network_use()
    assert env.network_use().measured is None
    await env.stop()


async def test_a_run_box_counts_from_its_start(client: FakeClient, log: list[str]) -> None:
    """The watch waits before its first read, so the start takes one before the work can begin."""
    client.readback = readback("custom", ("pypi.org",))
    env = make_env(client, log, allowed_hosts=("pypi.org",), clock=SYSTEM_CLOCK)
    await env.start()
    assert client.boxes[env.name].current_session.counter_reads == 1
    await env.stop()


@pytest.mark.parametrize(
    "routes",
    [
        _route("eth1", "00000000", "00000000", "0003"),
        _route("eth1", "00000000", "00000080", "0003") + _route("eth1", "00000080", "00000080", "0003"),
        _route("eth1", "00000008", "000000FF", "0003"),
    ],
    ids=["second default route", "two halves", "one public network"],
)
async def test_a_new_way_out_makes_the_count_unknown(client: FakeClient, log: list[str], routes: str) -> None:
    """The bytes of an interface that did not lead out at the start are in no count."""
    env, session = await _counting_box(client, log)
    session.counters = [_counters(5, more_routes=routes) + _ETH1_COUNTERS]
    await env.read_network_use()
    assert env.network_use().measured is None
    await env.stop()


async def test_docker_networks_do_not_disturb_the_count(client: FakeClient, log: list[str]) -> None:
    """Docker adds bridges with private networks, and their traffic leaves through the counted interface."""
    env, session = await _counting_box(client, log)
    routes = (
        _route("br-0a1b2c3d4e5f", "000012AC", "0000FFFF")
        + _route("br-1a1b2c3d4e5f", "0000A8C0", "00F0FFFF")
        + _route("eth0", "0000000A", "00FFFFFF")
        + _route("veth12ab34c", "0000FEA9", "0000FFFF")
        + _route("br-0a1b2c3d4e5f", "000000E0", "000000F0")
        + _route("*", "00000008", "000000FF", "0200")
    )
    session.counters = [_counters(5, 6, more_routes=routes), _counters(50, 60)]
    for measured in (11, 110):
        await env.read_network_use()
        assert env.network_use().measured == measured
    await env.stop()


@pytest.mark.parametrize("kind", ["chat", "run"])
@pytest.mark.parametrize(("receipt", "warned"), [(vercel.RECEIPT_GAP_BYTES, False), (3_000_000_000, True)])
async def test_a_receipt_far_above_the_count_is_logged(
    client: FakeClient, log: list[str], caplog: pytest.LogCaptureFixture, kind: str, receipt: int, warned: bool
) -> None:
    """Root in the box can falsify the counters, and only the receipt of Vercel can show it."""
    if kind == "chat":
        env, _session = await _counting_box(client, log)
    else:
        client.readback = readback("custom", ("pypi.org",))
        env = make_env(client, log, allowed_hosts=("pypi.org",), clock=SYSTEM_CLOCK)
        await env.start()
    await env._capture(_receipt("running", receipt))
    assert "receipt" not in caplog.text
    # The other byte of the receipt went out.
    for _ in range(2):
        await env._capture(_receipt("stopped", receipt - 1))
    found = [record.getMessage() for record in caplog.records if "above its own count" in record.getMessage()]
    assert len(found) == int(warned)
    assert all(env.name in text and str(receipt) in text for text in found)
    await env.stop()


@pytest.mark.parametrize("failures", [[ConnectionError("down"), TimeoutError()], ["", ""]], ids=["lost", "exit 1"])
async def test_a_short_failure_of_the_count_is_tried_again(
    client: FakeClient, log: list[str], failures: list[str | Exception]
) -> None:
    """One lost call or one failed command does not end a box."""
    env, session = await _counting_box(client, log)
    session.counters = [*failures, _counters(5)]
    began = env._clock.monotonic()
    await env.read_network_use()
    assert (env.network_use().measured, session.counter_reads) == (5, 1 + 3)
    assert env._clock.monotonic() - began >= 2 * vercel.COUNTER_RETRY_DELAY, "each try waits for a short failure"
    await env.stop()


async def test_a_box_that_is_gone_keeps_its_last_count(client: FakeClient, log: list[str]) -> None:
    """A stopped session sends nothing, so it is no box at its limit."""
    env, session = await _counting_box(client, log)
    session.counters = [_counters(5)]
    await env.read_network_use()
    session.counters = [_gone()]
    await env.read_network_use()
    assert env.network_use().measured == 5
    await env.stop()


async def test_a_box_that_nobody_watches_is_not_read(client: FakeClient, log: list[str]) -> None:
    """Only a chat box asks for the count."""
    env = make_env(client, log, protected=False)
    await env.start()
    await env.read_network_use()
    assert client.boxes[env.name].current_session.counter_reads == 0
    assert env.network_use() == NetworkUse(0, final=False, measured=0)
    await env.stop()


def _task(task: asyncio.Task[None] | None) -> asyncio.Task[None]:
    """Return a background task of a box that must run.

    Args:
        task: The box's task.

    Returns:
        The task.
    """
    assert task is not None
    return task


@pytest.mark.parametrize(
    ("counters", "reason", "cause"),
    [
        (
            [_counters(5), _counters(vercel.SANDBOX_NETWORK_BYTES_CAP)],
            "used its 2 GB of reserved network traffic",
            "sandbox_traffic",
        ),
        ([_counters(5), _counters(4)], "could not measure", "sandbox_traffic_unmeasured"),
    ],
)
async def test_a_run_box_stops_at_its_reserved_transfer_as_a_budget_stop(
    client: FakeClient,
    log: list[str],
    monkeypatch: pytest.MonkeyPatch,
    counters: list[str | Exception],
    reason: str,
    cause: str,
) -> None:
    """The running command and later work end as a budget stop with its true cause, and the hold settles once."""
    monkeypatch.setattr(vercel, "TRANSFER_POLL", 0.01)
    client.readback = readback("custom", ("pypi.org",))
    env = make_env(client, log, allowed_hosts=("pypi.org",), clock=SYSTEM_CLOCK)
    await env.start()
    session = client.boxes[env.name].current_session
    session.counters = counters
    ended = asyncio.Event()

    async def stop() -> None:
        """Stop the session and end its command."""
        await FakeSession.stop(session)
        ended.set()

    session.stop = stop

    async def wait_for_stop(_process: FakeProcess) -> int:
        """Run until the session stops, then answer like Vercel.

        Raises:
            SandboxApiError: The session stopped.
        """
        await ended.wait()
        raise _gone()

    monkeypatch.setattr(FakeProcess, "wait", wait_for_stop)
    for _ in range(2):
        with pytest.raises(BudgetReached, match=reason) as stopped:
            await asyncio.wait_for(env.exec("pip install big"), 5)
        assert stopped.value.evidence == {"stop_cause": cause}
    assert (session.counter_reads, session.stops) == (1 + 2, 1)
    await env.stop()
    assert log.count("settle") == 1


async def _box_at_its_cap(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, *, failures: int
) -> tuple[VercelEnvironment, FakeSession, FakeClock]:
    """Start a long protected box that is at its reserved transfer and does not take its first stops.

    Args:
        client: The fake client.
        log: The shared call log.
        monkeypatch: The pytest monkeypatch fixture.
        failures: How many stops fail.

    Returns:
        The box, its session, and its clock.
    """
    client.readback = readback("custom", ("pypi.org",))
    clock = FakeClock()
    env = make_env(client, log, allowed_hosts=("pypi.org",), lifetime=1500, clock=clock)
    await env.start()
    session = client.boxes[env.name].current_session
    session.log = log
    session.counters = [_counters(1, vercel.SANDBOX_NETWORK_BYTES_CAP)]
    session.next_readback = readback("deny-all")
    asked = 0

    async def stop() -> None:
        """Fail like an unreachable provider, then stop.

        Raises:
            ConnectionError: While stops fail.
        """
        nonlocal asked
        asked += 1
        log.append(f"stop:{asked}" if _task(env._renewer).done() else "stop with a live renewer")
        if asked <= failures:
            raise ConnectionError("provider down")
        await FakeSession.stop(session)

    monkeypatch.setattr(session, "stop", stop)
    return env, session, clock


async def test_a_stop_that_fails_at_the_cap_is_tried_again(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The box gets no new slice, its network goes off, and the stop repeats until Vercel confirms it."""
    env, session, _clock = await _box_at_its_cap(client, log, monkeypatch, failures=3)
    await asyncio.wait_for(_task(env._transfer_watch), 5)
    assert _task(env._renewer).done()
    assert (session.stops, session.extensions) == (1, [])
    assert [entry for entry in log if entry.startswith("stop:")] == ["stop:1", "stop:2", "stop:3", "stop:4"]
    assert len(session.policies) == 1
    assert env.network_policy == NetworkPolicy(disabled=True)
    assert caplog.text.count("did not stop, trying again: ConnectionError") == 3
    await env.stop()
    assert log.count("settle") == 1


async def test_a_network_that_stays_on_at_the_cap_is_tried_with_each_stop(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A closed network that Vercel does not confirm is asked for again."""
    env, session, _clock = await _box_at_its_cap(client, log, monkeypatch, failures=3)
    session.next_readback = readback("custom", ("pypi.org",))
    await asyncio.wait_for(_task(env._transfer_watch), 5)
    assert len(session.policies) == 3
    assert env.network_policy is None
    assert caplog.text.count("did not confirm that its network is off") == 3
    await env.stop()


async def test_the_stop_tries_end_with_the_funded_lifetime(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vercel ends the box itself then, so the tries end, with a growing and bounded wait between them."""
    env, session, clock = await _box_at_its_cap(client, log, monkeypatch, failures=10_000)
    await asyncio.wait_for(_task(env._transfer_watch), 5)
    assert session.extensions == []
    assert clock.now == 600
    assert max(clock.sleeps[-10:]) == vercel.STOP_RETRY_MAX
    before = clock.now
    await asyncio.wait_for(env.stop(), 5)
    assert clock.now - before <= vercel.TEARDOWN_STOP_WAIT
    assert log.count("settle") == 1


async def test_a_teardown_during_the_stop_tries_ends_and_settles_once(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A close takes over the stop, and does not wait for the whole lifetime."""
    env, session, clock = await _box_at_its_cap(client, log, monkeypatch, failures=10_000)
    tried, stop = asyncio.Event(), session.stop

    async def stop_and_tell() -> None:
        """Hang at the first try, so the teardown really cancels one; refuse each later try."""
        if not tried.is_set():
            tried.set()
            await asyncio.Event().wait()
        await stop()

    monkeypatch.setattr(session, "stop", stop_and_tell)
    await asyncio.wait_for(tried.wait(), 5)
    before = clock.now
    await asyncio.wait_for(env.stop(), 5)
    assert env._transfer_watch is None or env._transfer_watch.cancelled()
    assert clock.now - before <= vercel.TEARDOWN_STOP_WAIT + vercel.STOP_RETRY_MAX
    assert log.count("settle") == 1


async def test_the_cap_during_a_billing_call_gives_no_extension(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The billing call that runs ends before the settle, and its slice never reaches Vercel."""
    monkeypatch.setattr(vercel, "TRANSFER_POLL", 0.01)
    monkeypatch.setattr(vercel, "RENEW_LEAD", 600.0)
    client.readback = readback("custom", ("pypi.org",))
    env = make_env(client, log, allowed_hosts=("pypi.org",), lifetime=1500, clock=SYSTEM_CLOCK)
    billing, go = threading.Event(), threading.Event()
    real = FakeUsage.extend

    def extend(usage: FakeUsage, lifetime_ms: int, *, deadline: float) -> None:
        """Answer late, as a busy database does.

        Args:
            usage: The reservation.
            lifetime_ms: The new funded lifetime.
            deadline: The latest time of the call.
        """
        billing.set()
        go.wait(5)
        real(usage, lifetime_ms, deadline=deadline)

    monkeypatch.setattr(FakeUsage, "extend", extend)
    await env.start()
    session = client.boxes[env.name].current_session
    session.log = log
    assert await asyncio.to_thread(billing.wait, 5)
    session.counters = [_counters(vercel.SANDBOX_NETWORK_BYTES_CAP)]
    await asyncio.wait_for(_task(env._transfer_watch), 5)
    assert session.stops == 1
    closing = asyncio.ensure_future(env.stop())
    await asyncio.sleep(0.05)
    assert "settle" not in log
    go.set()
    await asyncio.wait_for(closing, 5)
    assert session.extensions == []
    assert log.count("settle") == 1
    assert log.index("fund:1200000") < log.index("settle")


async def test_a_box_halted_during_a_billing_call_gets_no_extension(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renewer looks again after the billing call: a session that ended meanwhile gets no more time."""
    monkeypatch.setattr(vercel, "RENEW_LEAD", 600.0)
    env = make_env(client, log, lifetime=1500, clock=SYSTEM_CLOCK)
    real = FakeUsage.extend

    def extend(usage: FakeUsage, lifetime_ms: int, *, deadline: float) -> None:
        """Fund the slice while the session ends.

        Args:
            usage: The reservation.
            lifetime_ms: The new funded lifetime.
            deadline: The latest time of the call.
        """
        real(usage, lifetime_ms, deadline=deadline)
        env._halted = True

    monkeypatch.setattr(FakeUsage, "extend", extend)
    await env.start()
    session = client.boxes[env.name].current_session
    await asyncio.wait_for(_task(env._renewer), 5)
    assert "fund:1200000" in log
    assert session.extensions == []
    await env.stop()


async def test_an_unconfirmed_extension_also_repeats_the_stop(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tries last until the end of the slice that Vercel may have given."""
    env, session, clock = await _box_at_its_cap(client, log, monkeypatch, failures=10_000)
    _task(env._transfer_watch).cancel()
    monkeypatch.setattr(env.usage, "confirm_error", RuntimeError("pending"))
    await asyncio.wait_for(_task(env._renewer), 5)
    assert len(session.extensions) == 1
    assert clock.now == 1200
    assert len(session.policies) == 1
    await env.stop()


async def test_halt_repeats_the_stop_of_a_box_with_no_budget(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat box has no reservation of its own, and its tries end with its lifetime."""
    client.readback = readback("custom", ("pypi.org",))
    clock = FakeClock()
    env = make_env(client, log, allowed_hosts=("pypi.org",), protected=False, lifetime=900, clock=clock)
    await env.start()
    session = client.boxes[env.name].current_session
    session.next_readback = readback("deny-all")
    real, failures = session.stop, iter([True, True, False])

    async def stop() -> None:
        """Fail twice, then stop.

        Raises:
            ConnectionError: The first two times.
        """
        if next(failures):
            raise ConnectionError("provider down")
        await real()

    monkeypatch.setattr(session, "stop", stop)
    await asyncio.wait_for(env.halt(), 5)
    assert (session.stops, len(session.policies)) == (1, 1)
    with pytest.raises(SandboxInfraError):
        await env.exec("echo more")
    await env.stop()


async def test_a_run_box_with_no_network_is_not_read(client: FakeClient, log: list[str]) -> None:
    """A box that starts offline has no watch."""
    env = make_env(client, log, network_disabled=True, clock=SYSTEM_CLOCK)
    client.readback = readback("deny-all")
    await env.start()
    assert env._transfer_watch is None
    await env.stop()


@pytest.mark.parametrize("policy", [None, NetworkPolicy(disabled=True)])
async def test_a_run_box_is_read_also_with_a_closed_or_unknown_network(
    client: FakeClient, log: list[str], policy: NetworkPolicy | None
) -> None:
    """A connection from before the close still moves bytes, and an unknown policy can be an open one."""
    client.readback = readback("custom", ("pypi.org",))
    env = make_env(client, log, allowed_hosts=("pypi.org",), clock=FakeClock())
    await env.start()
    env._network_policy = policy
    client.boxes[env.name].current_session.counters = [_counters(5), _counters(vercel.SANDBOX_NETWORK_BYTES_CAP)]
    await asyncio.wait_for(_task(env._transfer_watch), 5)
    assert client.boxes[env.name].current_session.stops == 1
    await env.stop()


_READ_LIMIT = 4096


async def _limited_box(client: FakeClient, log: list[str], **options: Any) -> tuple[VercelEnvironment, FakeSession]:
    """Start a box whose answers the backend cuts.

    Args:
        client: The fake client.
        log: The shared call log.
        options: Other provider options.

    Returns:
        The started box and its session.
    """
    env = make_env(client, log, protected=False, options={"read_limit_bytes": _READ_LIMIT, **options})
    await env.start()
    return env, client.boxes[env.name].current_session


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("sink", [False, True])
async def test_the_backend_stops_an_endless_output(client: FakeClient, log: list[str], stream: str, sink: bool) -> None:
    """Root in the box can replace the output file, so only the backend's own limit counts."""
    env, session = await _limited_box(client, log)
    session.fs.endless = (".out" if stream == "stdout" else ".err",)
    chunks: list[tuple[str, str]] = []

    result = await env.exec("guest", on_output=(lambda *chunk: chunks.append(chunk)) if sink else None)

    text = getattr(result, stream)
    assert text.startswith("1" * _READ_LIMIT)
    assert text.endswith(vercel.CUT_NOTE)
    assert len(text) == _READ_LIMIT + len(vercel.CUT_NOTE)
    assert session.fs.streamed < 2 * _READ_LIMIT
    streamed = "".join(part for name, part in chunks if name == stream)
    assert (len(streamed) > 0, len(streamed) < 2 * _READ_LIMIT) == (sink, True)
    await env.stop()


async def test_an_output_within_the_limit_is_whole(client: FakeClient, log: list[str]) -> None:
    """The limit changes nothing for a normal answer, and a missing file stays missing."""
    env, session = await _limited_box(client, log)
    session.fs.files["/full"] = "1" * _READ_LIMIT

    assert (await env.exec("guest")).stdout == "hello\n"
    assert await env.download_file("/full") == "1" * _READ_LIMIT
    assert await env.download_file("/missing") is None
    await env.stop()


async def test_a_cut_download_is_an_error(client: FakeClient, log: list[str]) -> None:
    """A caller must not take the start of a file for the file."""
    env, session = await _limited_box(client, log)
    session.fs.endless = ("/big",)

    with pytest.raises(SandboxRejectedError, match="larger than"):
        await env.download_file("/big")

    assert session.fs.streamed <= _READ_LIMIT + 1
    await env.stop()


async def test_an_endless_exit_code_file_is_no_exit_code(client: FakeClient, log: list[str]) -> None:
    """The exit file is a box answer too, and it needs only a few bytes."""
    env, session = await _limited_box(client, log)
    session.fs.endless = ("/exit",)

    assert await env._read_exit(session, "/exit") is None

    assert session.fs.streamed < 100
    await env.stop()


async def test_a_read_that_gives_no_bytes_ends(
    client: FakeClient, log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pipe in place of a file never answers, so the backend has its own deadline."""
    monkeypatch.setattr(vercel, "LIMITED_READ_TIMEOUT", 0.05)
    env, session = await _limited_box(client, log)

    @contextlib.asynccontextmanager
    async def silent(*_args: Any, **_kwargs: Any) -> AsyncGenerator[SimpleNamespace]:
        """Open a stream that never gives a byte.

        Yields:
            The reader.
        """
        yield SimpleNamespace(read=lambda _size: asyncio.Event().wait())

    monkeypatch.setattr(session.fs, "open", silent)
    with pytest.raises(SandboxInfraError, match="did not end in time"):
        await asyncio.wait_for(env.download_file("/pipe"), 5)
    await env.stop()


async def test_a_flood_from_a_helper_command_is_an_error(client: FakeClient, log: list[str]) -> None:
    """The output poll and the upload run a command of the box, whose log the SDK would keep whole."""
    env, session = await _limited_box(client, log)
    session.flood = 200

    for run in (env._run_helper(session, *vercel._bash(["true"], sudo=False)), env.upload_files({"/a": "text"})):
        with pytest.raises(SandboxRejectedError, match="too much output"):
            await run
    await env.stop()


def test_a_limited_output_keeps_only_its_limit() -> None:
    """The writer drops the rest, so a flood uses no memory."""
    writer = vercel._LimitedOutput(10)
    for _ in range(1000):
        writer.write("1234")
    assert (writer.text(), writer.cut) == ("1234123412", True)


async def test_a_run_box_reads_as_before(client: FakeClient, log: list[str]) -> None:
    """Without the option no read is a stream, so optimization runs do not change."""
    env = make_env(client, log, protected=False)
    await env.start()
    fs = client.boxes[env.name].current_session.fs
    fs.files["/big"] = "1" * (3 * _READ_LIMIT)

    assert await env.download_file("/big") == "1" * (3 * _READ_LIMIT)
    assert (await env.exec("guest")).stdout == "hello\n"

    assert fs.streamed == 0
    await env.stop()
