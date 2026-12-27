"""A chat sandbox for tests: real bash commands in a temporary folder, and no provider (SKY-1403)."""

from __future__ import annotations

import asyncio
import base64
import math
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.vercel_usage import sandbox_hold_cents
from core.sandbox.environment import ExecResult, NetworkPolicy, NetworkUse
from core.service_gateway.agents.chat_network import host_is_listed
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingCustomerModel,
    ExecutionOperationModel,
    UserModel,
    WalletLedgerModel,
)

_TAG = re.compile(r"SKYNET_COMMAND_ID=([0-9a-f]{32})")
# The sandbox has GNU stat. This gives its output on a Mac too.
_STAT = """#!/bin/bash
/usr/bin/stat --version > /dev/null 2>&1 && exec /usr/bin/stat "$@"
shift 2
case "$*" in *$'\\n'*)
  for name; do /usr/bin/stat -f '%Xp|%z|%Fc|%i|' "$name" | tr -d '\\n'; printf '%s\\0' "$name"; done
  exit ;;
esac
/usr/bin/stat -f '%Xp|%z|%Fc|%i|%N' "$@" | tr '\\n' '\\0'
"""
# The sandbox has GNU find. A Mac's find has no -readable and no -executable.
_FIND = """#!/bin/bash
/usr/bin/find --version > /dev/null 2>&1 && exec /usr/bin/find "$@"
args=()
for arg; do
  case "$arg" in
    -readable) args+=(-exec test -r '{}' ';') ;;
    -executable) args+=(-exec test -x '{}' ';') ;;
    *) args+=("$arg") ;;
  esac
done
exec /usr/bin/find "${args[@]}"
"""


def without_root_rights(argv: Sequence[str]) -> list[str]:
    """Return the command line that runs a command with no right of root over files, users and processes.

    A box runs its commands as an ordinary user, and CI runs the PostgreSQL tests as root. Root with no capability
    is bound by file modes too, and unlike another user it can enter pytest's private folders.

    Args:
        argv: The command line.
    """
    if os.geteuid() != 0:
        return list(argv)
    return ["/usr/bin/setpriv", "--bounding-set=-all", "--inh-caps=-all", "--", *argv]


def _running_test() -> str:
    """Return the id of the test that runs now, or an empty string between tests."""
    return os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]


def _run_during_test(
    test: str, args: Sequence[str], *, cwd: Path, env: Mapping[str, str]
) -> subprocess.CompletedProcess[bytes]:
    """Run a command in a shell, and end the shell when its test is over.

    pytest deletes the folder of a passed test. A command that waits for a file there would then run for ever, and
    the thread that waits for it would keep pytest open.

    Args:
        test: The id of the command's test.
        args: The command line.
        cwd: The folder.
        env: The variables.

    Returns:
        The exit code and the output.
    """
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.5)
            except subprocess.TimeoutExpired:
                if _running_test() != test:
                    process.kill()
            else:
                return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


class ShellBox:
    """Run a box's commands in a temporary folder, with no network provider."""

    def __init__(self, root: Path, image: Path | None = None) -> None:
        """Use a folder as the box's home.

        Args:
            root: The folder.
            image: The folder of a snapshot to start from.
        """
        self.root = root
        self.image = image
        self.test = _running_test()
        self.seen: list[str] = []
        self.stopped = False
        # A lost sandbox answers no call.
        self.lost = False
        # Loses the sandbox after a command with this text did its work.
        self.dies_after = ""
        # A command with this text leaves a background process.
        self.serves_after = ""
        # A call with this text in its command or path gives no answer until the test clears it.
        self.hangs = ""
        # Replaces the bytes of a read file, as a hostile box can.
        self.forge: Callable[[str, bytes], bytes] | None = None
        self.proc = root.parent / f"{root.name}-proc"
        # The transfer so far, and the part that moves during the stop. As on Vercel, the provider's own count is 0
        # until the box stopped.
        self.transferred = 0
        self.late = 0
        # The last read of the counters in the box, or None after a read that failed.
        self.measured: int | None = 0
        self.counted = 0
        # As on Vercel, only a stop reads the receipt, and the delete of the box removes a receipt that nobody read.
        self.ended = False
        self.receipt = False
        self.deleted = False
        # Run inside the stop, as a slow provider gives other work time to run.
        self.on_stop: Callable[[], None] | None = None
        self.unreadable = False
        # The hosts of the connections that a program opened. As on Vercel, new rules close none of them.
        self._connections: list[str] = []
        self.cut = False
        # How many of the next cuts fail, and how many were asked for.
        self.cut_failures = 0
        self.cut_calls = 0
        self.halts = 0
        # How many of the next single stops fail.
        self.stop_failures = 0
        # The rules that the box has, each change of them, and how many of the next changes fail.
        self.network_policy: NetworkPolicy | None = NetworkPolicy(disabled=True)
        self.policies: list[NetworkPolicy] = []
        self.policy_failures = 0
        # Run inside the image copy and inside the start, as a slow provider gives other work time to run.
        self.on_prepare: Callable[[], None] | None = None
        self.on_start: Callable[[], None] | None = None
        self.prepared = False

    async def prepare(self) -> None:
        """Pretend to copy the box's image, once."""
        if not self.prepared and self.on_prepare is not None:
            # In a thread, because the hook can wait for work that needs the shared event loop.
            await asyncio.to_thread(self.on_prepare)
        self.prepared = True

    def network_use(self) -> NetworkUse:
        """Return the provider's count of the transfer, and the last count from inside the box."""
        # The box's own count stands in for a receipt that never came.
        count = self.transferred + self.late if self.receipt else self.counted if self.ended else 0
        return NetworkUse(count, final=self.ended, measured=self.measured)

    async def read_network_use(self) -> None:
        """Read the counters in the box."""
        if not self.stopped:
            self.measured = None if self.unreadable or self.measured is None else self.transferred
            self.counted = self.measured or self.counted

    def connect(self, host: str) -> bool:
        """Open a connection that lives as long as the box.

        Args:
            host: The host.

        Returns:
            Whether the rules of this moment allow it.
        """
        policy = self.network_policy
        if policy is None or policy.disabled:
            return False
        if policy.allowed_hosts and not host_is_listed(host, policy.allowed_hosts):
            return False
        self._connections.append(host)
        return True

    @property
    def connections(self) -> list[str]:
        """The open connections; only the end of the box closes them."""
        return [] if self.stopped else self._connections

    async def disable_network(self) -> None:
        """Note that the box has no network now.

        Raises:
            ConnectionError: While the provider is down.
        """
        self.cut_calls += 1
        if self.cut_calls <= self.cut_failures:
            raise ConnectionError("provider down")
        self.cut = True
        self.network_policy = NetworkPolicy(disabled=True)

    async def set_network_policy(self, policy: NetworkPolicy) -> None:
        """Take other rules, as ``SandboxEnvironment`` does.

        Args:
            policy: The rules.

        Raises:
            ConnectionError: While the provider is down.
        """
        if policy == self.network_policy:
            return
        if self.policy_failures:
            self.policy_failures -= 1
            self.network_policy = None
            raise ConnectionError("provider down")
        self.network_policy = policy
        self.policies.append(policy)

    def _check(self) -> None:
        """Fail like a provider when the box is gone.

        Raises:
            ConnectionError: When it is.
        """
        if self.lost or self.stopped:
            raise ConnectionError("no such sandbox")

    async def _hang(self, text: str) -> None:
        """Wait while the test wants no answer; the limit ends a test that would wait forever.

        Args:
            text: The call's command or path.

        Raises:
            ConnectionError: When the limit came first.
        """
        for _ in range(250):
            if not self.hangs or self.hangs not in text:
                return
            await asyncio.sleep(0.02)
        raise ConnectionError("no answer")

    def keep_alive(self, command_id: str) -> None:
        """Pretend that a command left a background process.

        Args:
            command_id: The command's id.
        """
        folder = self.proc / str(len(list(self.proc.iterdir())) + 1)
        folder.mkdir()
        (folder / "environ").write_bytes(b"A=1\0SKYNET_COMMAND_ID=" + command_id.encode() + b"\0")

    async def start(self) -> None:
        """Make the folder."""
        # The provider copies the image here when nobody asked for it before.
        await self.prepare()
        if self.on_start is not None:
            await asyncio.to_thread(self.on_start)
        if self.image is not None:
            shutil.copytree(self.image, self.root, symlinks=True)
        else:
            self.root.mkdir(parents=True)
        self.proc.mkdir()
        tools = self.root.parent / f"{self.root.name}-bin"
        tools.mkdir()
        for name, script in (("stat", _STAT), ("find", _FIND)):
            (tools / name).write_text(script)
            (tools / name).chmod(0o755)
        self.path = f"{tools}:/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin"

    async def halt(self) -> None:
        """Stop the box until the provider confirms it, so failed stops do not matter."""
        self.halts += 1
        self.stopped = True
        self._read_receipt()

    def _read_receipt(self) -> None:
        """Take the provider's final count, when the box was not deleted before."""
        self.receipt = self.receipt or not self.deleted
        self.ended = True

    async def stop(self) -> None:
        """Stop answering.

        Raises:
            ConnectionError: While the provider refuses the stop.
        """
        if self.stop_failures:
            self.stop_failures -= 1
            raise ConnectionError("provider down")
        if self.on_stop is not None:
            await asyncio.to_thread(self.on_stop)
        self.stopped = True
        self._read_receipt()

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files.

        Args:
            files: Maps paths to their text.
        """
        self._check()
        for path, text in files.items():
            self.seen += [path, text]
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    async def download_file(self, path: str) -> str | None:
        """Read a text file.

        Args:
            path: The path.

        Returns:
            Its text, or None.
        """
        self._check()
        await self._hang(path)
        target = self.root / path
        if not target.is_file():
            return None
        text = target.read_text(encoding="utf-8")
        if self.forge is not None:
            text = base64.b64encode(self.forge(path, base64.b64decode(text))).decode()
        return text

    async def exec(self, command: str, *, on_output: Any = None, **_: Any) -> ExecResult:
        """Run a command in the folder with bash.

        Args:
            command: The command.
            on_output: Takes the output.

        Returns:
            The result.
        """
        self._check()
        await self._hang(command)
        self.seen.append(command)
        # The box has no Docker unless the test gave it one. With the host's, each new box started a daemon on this
        # computer and waited half a minute for it.
        own_docker = f"[ -x {self.path.split(':')[0]}/dockerd ]"
        script = command.replace("/proc/", f"{self.proc}/").replace("command -v dockerd", own_docker)
        run = partial(
            _run_during_test,
            self.test,
            without_root_rights(["bash", "-c", script]),
            cwd=self.root,
            env={"PATH": self.path, "COPYFILE_DISABLE": "1", "LC_ALL": "C", "HOME": str(self.root.parent)},
        )
        done = await asyncio.to_thread(run)
        stdout, stderr = done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
        self.seen.append(stdout + stderr)
        if self.serves_after and self.serves_after in command and (tag := _TAG.search(command)):
            self.keep_alive(tag[1])
        if self.dies_after and self.dies_after in command:
            self.lost = True
        self._check()
        if on_output is not None and stdout + stderr:
            on_output("stdout", stdout + stderr)
        return ExecResult(exit_code=done.returncode, stdout=stdout, stderr=stderr)


def no_thread(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """Fail the start of each thread with a name, as a process at its thread limit does.

    Args:
        monkeypatch: Replaces the start.
        name: The name.

    Returns:
        The names of the threads that did not start.
    """
    start, failed = threading.Thread.start, []

    def refuse(thread: threading.Thread) -> None:
        """Start only a thread with another name.

        Args:
            thread: The thread.

        Raises:
            RuntimeError: For the refused name.
        """
        if thread.name == name:
            failed.append(name)
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    return failed


class FolderSnapshots:
    """Keep snapshots as copies of a box's folder."""

    def __init__(self, root: Path) -> None:
        """Use a folder for the copies.

        Args:
            root: The folder.
        """
        self.root = root
        self.events: list[str] = []
        self.fails = False
        # The stored bytes that the provider reports; 0 when it reports none.
        self.size = 0
        self._builders: dict[str, Any] = {}

    def take(self, env: Any, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Stop a box and copy its files.

        Args:
            env: The box.
            stopped: Hears that the box is stopped.

        Returns:
            The snapshot.

        Raises:
            ConnectionError: When the test wants a failure.
        """
        self.events.append("take")
        if self.fails:
            raise ConnectionError("no snapshot")
        name = f"snap-{len(self.events)}"
        shutil.copytree(env.root, self.root / name, symlinks=True)
        env.stopped = True
        stopped()
        self._builders[name] = env
        return {"id": name, "builder": "box", "size": self.size}

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete a copy and the box that made it.

        Args:
            snapshot: The snapshot.

        Returns:
            True, because nobody pays here.
        """
        self.events.append(f"drop {snapshot['id']}")
        if snapshot["id"] in self._builders:
            self._builders[snapshot["id"]].deleted = True
        shutil.rmtree(self.root / snapshot["id"], ignore_errors=True)
        return True

    def take_cents(self) -> int:
        """Return 0, because this keeper charges nobody."""
        return 0


def wait_for_deletes() -> None:
    """Wait for the image deletes and box ends that run in the background."""
    for thread in threading.enumerate():
        if thread.name in ("chat-snapshot-delete", "chat-box-work"):
            thread.join(30)
            assert not thread.is_alive()


def chat_database(tmp_path: Path) -> Engine:
    """Make a database with the chat ``chat-1`` of ``alice``.

    Args:
        tmp_path: The test's folder.

    Returns:
        The engine.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-1", username="alice", title="one"))
        for name in ("alice", "bob"):
            session.add(UserModel(email=name, name=name, password_hash="x"))
        session.commit()
    return engine


def fund(engine: Engine, cents: int, username: str = "alice") -> None:
    """Set the balance of a user's wallet.

    Args:
        engine: The database.
        cents: The new balance.
        username: The user.
    """
    with Session(engine) as session:
        session.merge(
            BillingCustomerModel(
                username=username, stripe_customer_id=f"local-{username}", balance_cents=cents, grant_remaining=0
            )
        )
        session.commit()


def wallet_charges(engine: Engine, username: str = "alice") -> list[int]:
    """List what each charge took from a user's wallet.

    Args:
        engine: The database.
        username: The user.

    Returns:
        The cents, oldest first.
    """
    with Session(engine) as session:
        rows = session.scalars(select(WalletLedgerModel).filter_by(username=username).order_by(WalletLedgerModel.id))
        return [-row.delta_cents for row in rows]


def open_holds(engine: Engine) -> int:
    """Count the wallet holds that did not end.

    Args:
        engine: The database.

    Returns:
        The number of holds.
    """
    with Session(engine) as session:
        states = session.scalars(select(ExecutionOperationModel.state)).all()
    return sum(state in ("reserved", "dispatched", "pending") for state in states)


def box_cents(seconds: float, vcpus: int = 2, transferred: int = 0) -> int:
    """Price a chat box's live time and transfer.

    Args:
        seconds: The live time.
        vcpus: The box's virtual CPUs.
        transferred: The bytes in both directions.

    Returns:
        The whole cents.
    """
    return math.ceil(sandbox_hold_cents(lifetime_ms=int(seconds * 1000), vcpus=vcpus, network_cap=transferred))
