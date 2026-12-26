"""Tests for the agent chat's file workspace on the web app."""

from __future__ import annotations

import asyncio
import base64
import gzip
import io
import math
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial, partialmethod
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.api.tests.turn_ends import quiet_background
from core.billing.vercel_usage import sandbox_hold_cents
from core.sandbox.environment import ExecResult
from core.sandbox.errors import KillUnconfirmedError
from core.service_gateway.agents import attachment_sandbox as module
from core.service_gateway.agents import local_command_runner, repo_browser
from core.service_gateway.agents.attachment_sandbox import (
    EXEC_COMMAND_TOOL,
    WRITE_STDIN_TOOL,
    ChatFile,
    SandboxCommandRunner,
    attachment_path,
    chat_file_loader,
    command_tools,
    rewrite_paths,
)
from core.service_gateway.agents.chat_box_hold import BoxHold
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, DurableCopy
from core.service_gateway.agents.generalist import (
    ApprovalRegistry,
    _needs_approval,
    _wrap_tool_with_approval,
    chat_rule_allowed,
)
from core.service_gateway.agents.local_command_runner import LOST_APP_CLOSED, STOPPED_BY_USER
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import (
    ShellBox,
    chat_database,
    fund,
    no_thread,
    open_holds,
    wallet_charges,
)
from core.storage.models import Base, ChatMediaModel
from core.tests.windows_paths import make_junction, make_server_link, on_windows

on_mac = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(), reason="needs macOS sandbox-exec"
)


class FakeBox:
    """Keep a box's files in memory and run the copy command on them."""

    def __init__(self) -> None:
        """Start empty."""
        self.started = False
        self.stopped = False
        self.files: dict[str, str] = {}
        self.written: dict[str, bytes] = {}
        self.commands: list[str] = []
        # Each checkout archive the box unpacked, decoded from its uploaded parts.
        self.archives: list[bytes] = []
        self.gate: asyncio.Event | None = None
        self.dead = False

    async def prepare(self) -> None:
        """Do nothing, because this box has no image to copy."""

    async def start(self) -> None:
        """Mark the box as started."""
        self.started = True

    async def stop(self) -> None:
        """Mark the box as stopped."""
        self.stopped = True

    async def upload_files(self, files: dict[str, str]) -> None:
        """Keep the uploaded text files.

        Args:
            files: Maps paths to their text.
        """
        self.files.update(files)

    async def exec(self, command: str, *, timeout_sec: int = 0, on_output: Any = None, **_: Any) -> ExecResult:
        """Run the copy command, or echo the command.

        Args:
            command: The shell command.
            timeout_sec: Not used.
            on_output: Takes streamed output.

        Returns:
            The result.
        """
        self.commands.append(command)
        if "tar -xzf" in command:
            parts = sorted(k for k in self.files if k.startswith(".skynet-upload/repo."))
            archive = base64.b64decode("".join(self.files.pop(k) for k in parts))
            self.archives.append(archive)
            self.written = {k: v for k, v in self.written.items() if not k.startswith("repo/")}
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
                for member in tar:
                    if member.isfile():
                        self.written[f"repo/{member.name}"] = tar.extractfile(member).read()  # type: ignore[union-attr]
            return ExecResult(exit_code=0, stdout="", stderr="")
        if "base64 -d" in command:
            media_id = command.split(".skynet-upload/")[1].split(".")[0]
            target = command.split("> ")[1].split(" &&")[0].strip("'")
            parts = sorted(k for k in self.files if k.startswith(f".skynet-upload/{media_id}."))
            self.written[target] = base64.b64decode("".join(self.files[k] for k in parts))
            return ExecResult(exit_code=0, stdout="", stderr="")
        if command.startswith("rm -rf "):
            folders = [part.strip("'") + "/" for part in command.split()[2:]]
            self.written = {k: v for k, v in self.written.items() if not k.startswith(tuple(folders))}
            return ExecResult(exit_code=0, stdout="", stderr="")
        if self.dead:
            # Failing after a short wait ends the future on the bridge loop, where its callback then runs.
            await asyncio.sleep(0.05)
            raise RuntimeError("box is gone")
        if self.gate is not None:
            await self.gate.wait()
        if on_output is not None:
            on_output("stdout", f"ran: {command}\n")
        return ExecResult(exit_code=0, stdout=f"ran: {command}\n", stderr="")


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def __call__(self) -> float:
        """Return the time now.

        Returns:
            The time.
        """
        return self.now


def make_runner(
    files: list[ChatFile], boxes: list[FakeBox], clock: Clock, engine: Engine | None = None
) -> SandboxCommandRunner:
    """Build a runner on fake boxes and a fixed file list.

    Args:
        files: The chat's files.
        boxes: Takes each box the runner opens.
        clock: The test clock.
        engine: The database with the owner's wallet; None for a box that nobody pays for.

    Returns:
        The runner.
    """

    def load(skip: set[str]) -> tuple[set[str], list[ChatFile]]:
        """Return the chat's ids and the files not in ``skip``.

        Args:
            skip: The held ids.

        Returns:
            The chat's ids, and the other files.
        """
        return {file.id for file in files}, [file for file in files if file.id not in skip]

    def factory(_conversation_id: str) -> Any:
        """Open a new fake box.

        Args:
            _conversation_id: Not used.

        Returns:
            The box.
        """
        box = FakeBox()
        boxes.append(box)
        return box

    hold = None if engine is None else partial(BoxHold, engine, "alice", 2)
    return SandboxCommandRunner("chat-1", load, environment_factory=factory, clock=clock, hold=hold)


@pytest.fixture
def wallet(tmp_path: Path) -> Iterator[Engine]:
    """Give a database where ``alice`` has a wallet with credit.

    Args:
        tmp_path: The test's folder.

    Yields:
        The engine.
    """
    engine = chat_database(tmp_path)
    fund(engine, 100_000)
    yield engine
    engine.dispose()


def test_attachment_path_and_rewrite() -> None:
    """Check the file path and that a copied file's path names its new id."""
    assert attachment_path("m1", "a b.csv") == "attachments/m1/a b.csv"
    assert attachment_path("m1", "..") == "attachments/m1/file"
    text = "path: attachments/old/a.csv and attachments/keep/b.csv"
    assert rewrite_paths(text, {"old": "new", "keep": "keep"}) == (
        "path: attachments/new/a.csv and attachments/keep/b.csv"
    )
    assert rewrite_paths(text, {}) == text


def test_box_opens_on_first_command_and_copies_files() -> None:
    """Check that the first command opens a box and copies the chat's files in."""
    files = [ChatFile("m1", "a.csv", b"x,y\n1,2\n")]
    boxes: list[FakeBox] = []
    runner = make_runner(files, boxes, Clock())
    assert boxes == []
    result = runner.exec_command("cat attachments/m1/a.csv", variables=True)
    assert len(boxes) == 1
    assert boxes[0].started
    assert boxes[0].written == {"attachments/m1/a.csv": b"x,y\n1,2\n"}
    assert "Process exited with code 0" in result
    assert "ran: cat attachments/m1/a.csv" in result
    files.append(ChatFile("m2", "b.txt", b"hi"))
    runner.exec_command("ls", variables=True)
    assert len(boxes) == 1
    assert set(boxes[0].written) == {"attachments/m1/a.csv", "attachments/m2/b.txt"}
    copies = [c for c in boxes[0].commands if "base64 -d" in c]
    assert len(copies) == 2
    runner.close()
    assert boxes[0].stopped


def test_file_that_left_the_chat_leaves_the_box() -> None:
    """Check that a deleted file is removed from the live box before the next command."""
    files = [ChatFile("m1", "a.txt", b"a"), ChatFile("m2", "b.txt", b"b")]
    boxes: list[FakeBox] = []
    runner = make_runner(files, boxes, Clock())
    runner.exec_command("true", variables=True)
    del files[0]
    runner.exec_command("ls", variables=True)
    assert set(boxes[0].written) == {"attachments/m2/b.txt"}
    assert "rm -rf attachments/m1" in boxes[0].commands
    runner.exec_command("ls", variables=True)
    assert boxes[0].commands.count("rm -rf attachments/m1") == 1
    runner.close()


def test_file_that_left_the_chat_leaves_the_mac_workspace(tmp_path: Path) -> None:
    """Check that a deleted file is removed from the Mac workspace before the next command."""
    workspace = tmp_path / "ws"
    files = [ChatFile("m1", "a.txt", b"a"), ChatFile("m2", "b.txt", b"b")]
    runner = module._LocalFilesRunner(
        workspace, lambda skip: ({f.id for f in files}, [f for f in files if f.id not in skip])
    )
    runner.exec_command("true", variables=True)
    assert (workspace / "attachments" / "m1" / "a.txt").exists()
    del files[0]
    runner.exec_command("true", variables=True)
    assert not (workspace / "attachments" / "m1").exists()
    assert (workspace / "attachments" / "m2" / "b.txt").read_bytes() == b"b"
    runner.close()


def test_large_file_goes_in_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a file larger than one part arrives whole."""
    monkeypatch.setattr(module, "_UPLOAD_PART_CHARS", 8)
    data = bytes(range(256)) * 4
    boxes: list[FakeBox] = []
    runner = make_runner([ChatFile("m1", "blob.bin", data)], boxes, Clock())
    runner.exec_command("true", variables=True)
    assert len([k for k in boxes[0].files if k.startswith(".skynet-upload/m1.")]) > 1
    assert boxes[0].written["attachments/m1/blob.bin"] == data
    runner.close()


def test_workdir_runs_in_folder_and_must_stay_inside(tmp_path: Path) -> None:
    """Check that a workdir becomes a cd, a missing one runs no part, and an outside one is refused.

    Args:
        tmp_path: A folder with no ``missing`` subfolder, for the real shell.
    """
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    assert "must stay inside" in runner.exec_command("ls", workdir="../x", variables=True)
    assert "must stay inside" in runner.exec_command("ls", workdir="/etc", variables=True)
    assert boxes == []
    runner.exec_command("ls", workdir="attachments/m 1", variables=True)
    assert boxes[0].commands[-1] == "cd -- 'attachments/m 1' && {\nls\n}"
    runner.exec_command("ls", workdir="..data", variables=True)
    assert boxes[0].commands[-1] == "cd -- ..data && {\nls\n}"
    runner.exec_command("echo one; echo two || echo three", workdir="missing", variables=True)
    shell = subprocess.run(
        ["sh", "-c", boxes[0].commands[-1]], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert shell.stdout == ""
    assert shell.returncode != 0
    runner.close()


def test_running_command_gives_session_and_more_output() -> None:
    """Check that a slow command returns a session and that empty chars read on."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    runner.exec_command("true", variables=True)
    gate = asyncio.Event()
    boxes[0].gate = gate
    first = runner.exec_command("sleep 5", yield_time_ms=50, variables=True)
    assert "Process running with session ID" in first
    session_id = int(first.split("session ID ")[1].split()[0])
    refused = runner.write_stdin(session_id, chars="y\n")
    assert "cannot send input" in refused
    module.sync_bridge.run(_set, gate)
    second = runner.write_stdin(session_id, chars="", yield_time_ms=5000)
    assert "Process exited with code 0" in second
    assert "ran: sleep 5" in second
    assert "Unknown session" in runner.write_stdin(session_id, yield_time_ms=10)
    runner.close()


async def _set(event: asyncio.Event) -> None:
    """Set an event on the bridge's loop.

    Args:
        event: The event.
    """
    event.set()


def _cents(seconds: float) -> int:
    """Price a box's live time as the runner does.

    Args:
        seconds: The live time.

    Returns:
        The whole cents.
    """
    return math.ceil(sandbox_hold_cents(lifetime_ms=int(seconds * 1000), vcpus=2))


def test_charge_counts_live_time_once_per_box(wallet: Engine) -> None:
    """Check that each charge takes only the new cents and the creation cost once."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, clock, wallet)
    assert runner.take_charge_cents() == 0
    runner.exec_command("true", variables=True)
    clock.now = 100
    first = runner.take_charge_cents()
    assert first == _cents(100)
    clock.now = 280
    second = runner.take_charge_cents()
    assert second == _cents(280) - _cents(100)
    assert runner.take_charge_cents() == 0
    runner.close()


def test_box_reopens_near_its_end_and_keeps_old_cents(wallet: Engine) -> None:
    """Check that a box near its lifetime end closes and the next command opens a new one."""
    clock = Clock()
    boxes: list[FakeBox] = []
    files = [ChatFile("m1", "a.txt", b"a")]
    runner = make_runner(files, boxes, clock, wallet)
    lifetime = module.sandbox_lifetime_seconds()
    runner.exec_command("true", variables=True)
    clock.now = lifetime - 60
    runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    assert boxes[0].stopped
    assert boxes[1].written == {"attachments/m1/a.txt": b"a"}
    clock.now = lifetime
    # No timer ran in this test, so the end of the first box takes the time after its first interval too.
    assert runner.take_charge_cents() == _cents(lifetime - 60) + _cents(60)
    runner.close()


def test_box_opens_again_before_a_command_could_outlive_it() -> None:
    """Check that a command never starts in a box that could end before the command timeout."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, clock)
    lifetime = module.sandbox_lifetime_seconds()
    runner.exec_command("true", variables=True)
    clock.now = lifetime - module.COMMAND_TIMEOUT_SECONDS + 1
    runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    runner.close()


def test_closed_runner_opens_no_new_box() -> None:
    """Check that a turn still running after its chat is deleted cannot open a box nobody stops."""
    boxes: list[FakeBox] = []
    runner = make_runner([ChatFile("m1", "a.txt", b"a")], boxes, Clock())
    runner.exec_command("true", variables=True)
    runner.close()
    result = runner.exec_command("true", variables=True)
    assert result.startswith("Error: this chat was deleted")
    assert len(boxes) == 1
    assert boxes[0].stopped


def test_closed_mac_runner_writes_no_files_again(tmp_path: Path) -> None:
    """Check that a Mac turn still running after its chat is deleted does not write the files back."""
    workspace = tmp_path / "ws"
    runner = module._LocalFilesRunner(workspace, lambda skip: ({"m1"}, [ChatFile("m1", "a.txt", b"a")]))
    runner.close()
    assert runner.exec_command("true", variables=True).startswith("Error: this chat was deleted")
    assert not (workspace / "attachments").exists()


def test_file_loader_reads_one_file_at_a_time(tmp_path: Path) -> None:
    """Check that the loader yields only the chat owner's new files and reads their bytes lazily."""
    engine = create_engine(f"sqlite:///{tmp_path / 'media.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for media_id, owner, chat in (("m1", "a@x.com", "c1"), ("m2", "a@x.com", "c1"), ("m3", "b@x.com", "c1")):
            session.add(
                ChatMediaModel(
                    id=media_id,
                    username=owner,
                    conversation_id=chat,
                    filename=f"{media_id}.txt",
                    kind="document",
                    mime_type="text/plain",
                    byte_size=2,
                    data=media_id.encode(),
                )
            )
        session.commit()
    held, files = chat_file_loader(engine, "a@x.com", "c1")({"m1"})
    assert held == {"m1", "m2"}
    assert isinstance(files, Iterator)
    assert [(f.id, f.name, f.data) for f in files] == [("m2", "m2.txt", b"m2")]
    engine.dispose()


def test_dead_box_reopens_and_keeps_its_cents(wallet: Engine) -> None:
    """Check that a box that stopped early is dropped, and the next command opens a new one."""
    clock = Clock()
    boxes: list[FakeBox] = []
    files = [ChatFile("m1", "a.txt", b"a")]
    runner = make_runner(files, boxes, clock, wallet)
    runner.exec_command("true", variables=True)
    clock.now = 300
    boxes[0].dead = True
    assert "The command failed in the workspace" in runner.exec_command("true", variables=True)
    deadline = time.monotonic() + 5
    while not boxes[0].stopped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert boxes[0].stopped
    clock.now = 900
    assert "ran: true" in runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    assert boxes[1].written == {"attachments/m1/a.txt": b"a"}
    clock.now = 1000
    assert runner.take_charge_cents() == _cents(300) + _cents(100)
    runner.close()


def test_file_write_refuses_a_link_out_of_the_workspace(tmp_path: Path) -> None:
    """Check that a link a command put in the workspace cannot move a file write outside it."""
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "attachments").symlink_to(outside)
    with pytest.raises(OSError):
        module._write_inside(workspace, "attachments/m1/a.txt", b"x")
    assert not any(outside.iterdir())
    (workspace / "attachments").unlink()
    module._write_inside(workspace, "attachments/m1/a.txt", b"x")
    assert (workspace / "attachments" / "m1" / "a.txt").read_bytes() == b"x"


def test_file_write_replaces_a_hard_link_and_keeps_its_target(tmp_path: Path) -> None:
    """Check that a hard link a command put at a file's path never lets the write reach the linked file."""
    workspace, outside = tmp_path / "ws", tmp_path / "secret.txt"
    (workspace / "attachments" / "m1").mkdir(parents=True)
    outside.write_bytes(b"keep")
    (workspace / "attachments" / "m1" / "a.txt").hardlink_to(outside)
    module._write_inside(workspace, "attachments/m1/a.txt", b"new")
    assert outside.read_bytes() == b"keep"
    assert (workspace / "attachments" / "m1" / "a.txt").read_bytes() == b"new"
    assert sorted(p.name for p in (workspace / "attachments" / "m1").iterdir()) == ["a.txt"]


def _stop_and_wait(conversation_id: str) -> None:
    """Stop a chat's runner and wait for the close.

    Args:
        conversation_id: The chat.
    """
    stopping = module.stop_chat_runner(conversation_id)
    assert stopping is not None
    stopping.join(timeout=10)


def test_stop_chat_runner_deletes_a_mac_workspace_with_no_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check that a Mac chat deleted after an app restart still loses its workspace folder."""
    monkeypatch.setattr(module.settings, "local_mode", True)
    monkeypatch.setattr(module.settings, "local_state_dir", str(tmp_path))
    folder = module.local_workspace("chat-1") / "attachments" / "m1"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"a")
    _stop_and_wait("chat-1")
    assert not module.local_workspace("chat-1").exists()


def test_a_turn_after_a_mac_chat_delete_leaves_no_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Check that a turn that runs on after its chat's delete writes no files and starts no command."""
    monkeypatch.setattr(module.settings, "local_mode", True)
    monkeypatch.setattr(module.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(module, "_RUNNERS", {})
    files = [module.ChatFile("m1", "a.txt", b"a")]
    monkeypatch.setattr(module, "chat_file_loader", lambda *_args: lambda _skip: ({"m1"}, iter(files)))
    module.write_local_chat_files(None, "alice@example.com", "chat-1")
    assert (module.local_workspace("chat-1") / "attachments" / "m1" / "a.txt").exists()
    _stop_and_wait("chat-1")
    module.write_local_chat_files(None, "alice@example.com", "chat-1")
    result = module.chat_runner(None, "alice@example.com", "chat-1").exec_command("true", variables=True)
    assert "this chat was deleted" in result
    assert not module.local_workspace("chat-1").exists()
    assert module._RUNNERS == {}


def test_a_turn_after_a_web_chat_delete_opens_no_box(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a turn that runs on after its chat's delete cannot open a new paid box (BG-j-1)."""
    monkeypatch.setattr(module.settings, "local_mode", False)
    monkeypatch.setattr(module, "_RUNNERS", {})
    boxes: list[FakeBox] = []
    monkeypatch.setattr(module, "SandboxCommandRunner", lambda *_args, **_kwargs: make_runner([], boxes, Clock()))
    module.chat_runner(None, "alice@example.com", "chat-1").exec_command("true", variables=True)
    assert len(boxes) == 1
    _stop_and_wait("chat-1")
    result = module.chat_runner(None, "alice@example.com", "chat-1").exec_command("true", variables=True)
    assert "this chat was deleted" in result
    assert len(boxes) == 1
    assert module._RUNNERS == {}


@pytest.mark.parametrize("refused", ["", "chat-sandbox-sweep"])
def test_web_runner_unused_for_a_lifetime_is_closed(monkeypatch: pytest.MonkeyPatch, refused: str) -> None:
    """Check that a web chat's runner leaves memory and stops its box after a lifetime, also when no thread starts."""
    no_thread(monkeypatch, refused)
    monkeypatch.setattr(module.settings, "local_mode", False)
    monkeypatch.setattr(module, "_RUNNERS", {})
    monkeypatch.setattr(module, "_RUNNERS_USED", {})
    boxes: list[FakeBox] = []
    old = make_runner([], boxes, Clock())
    old.exec_command("true", variables=True)
    module._RUNNERS["old"] = old
    module._RUNNERS_USED["old"] = time.monotonic() - module.sandbox_lifetime_seconds() - 1
    module._RUNNERS["recent"] = recent = make_runner([], [], Clock())
    module._RUNNERS_USED["recent"] = time.monotonic()
    module.chat_runner(None, "alice@example.com", "new")
    assert set(module._RUNNERS) == {"recent", "new"}
    assert module._RUNNERS["recent"] is recent
    deadline = time.monotonic() + 5
    while not boxes[0].stopped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert boxes[0].stopped


def test_a_runner_made_for_another_owner_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a chat's runner made for its old owner closes, and the new owner gets a new one."""
    monkeypatch.setattr(module.settings, "local_mode", False)
    monkeypatch.setattr(module, "_RUNNERS", {})
    monkeypatch.setattr(module, "_RUNNERS_USED", {})
    monkeypatch.setattr(module, "_RUNNER_OWNERS", {})
    old = module.chat_runner(None, "alice", "chat-1")
    assert module.chat_runner(None, "alice", "chat-1") is old
    new = module.chat_runner(None, "bob", "chat-1")
    assert new is not old
    assert module._RUNNERS["chat-1"] is new


def test_a_transfer_stop_keeps_the_new_owners_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a stop for the old owner leaves a runner that the new owner's turn already made."""
    monkeypatch.setattr(module.settings, "local_mode", False)
    monkeypatch.setattr(module, "_RUNNERS", {})
    monkeypatch.setattr(module, "_RUNNERS_USED", {})
    monkeypatch.setattr(module, "_RUNNER_OWNERS", {})
    new = module.chat_runner(None, "bob", "chat-1")
    assert module.stop_chat_runner("chat-1", "alice") is None
    assert module._RUNNERS["chat-1"] is new
    assert module._RUNNER_OWNERS["chat-1"] == "bob"
    boxes: list[FakeBox] = []
    old = make_runner([], boxes, Clock())
    old.exec_command("true", variables=True)
    module._RUNNERS["chat-1"] = old
    module._RUNNER_OWNERS["chat-1"] = "alice"
    stopping = module.stop_chat_runner("chat-1", "alice")
    assert stopping is not None
    stopping.join(timeout=10)
    assert "chat-1" not in module._RUNNERS
    assert boxes[0].stopped


def test_stop_chat_runner_closes_the_box(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that stopping a chat's runner stops its box and forgets it."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    runner.exec_command("true", variables=True)
    monkeypatch.setitem(module._RUNNERS, "chat-1", runner)
    _stop_and_wait("chat-1")
    assert "chat-1" not in module._RUNNERS
    assert boxes[0].stopped


def test_a_chat_deleted_mid_turn_still_charges_the_turn(monkeypatch: pytest.MonkeyPatch, wallet: Engine) -> None:
    """Check that a box closed by a chat delete keeps its live time for the turn's cost."""
    clock = Clock()
    runner = make_runner([], [], clock, wallet)
    runner.exec_command("true", variables=True)
    clock.now = 200
    monkeypatch.setitem(module._RUNNERS, "chat-1", runner)
    _stop_and_wait("chat-1")
    clock.now = 900
    assert module.charge_chat_sandbox(runner) == _cents(200)
    assert module.charge_chat_sandbox(runner) == 0
    assert sum(wallet_charges(wallet)) == _cents(200)


def test_a_runner_without_a_box_costs_nothing(tmp_path: Path) -> None:
    """Check that the Mac app's runner, which has no cloud sandbox, has no charge."""
    assert module.charge_chat_sandbox(module._LocalFilesRunner(tmp_path, lambda skip: (set(), []))) == 0


def test_commands_ask_only_in_ask_mode() -> None:
    """Check that a command and its input ask first in Ask mode, and run without a prompt in the other modes."""
    for name in (EXEC_COMMAND_TOOL, WRITE_STDIN_TOOL):
        assert _needs_approval(name, "supervised") is True
        assert _needs_approval(name, "auto") is False
        assert _needs_approval(name, "full_access") is False
        assert chat_rule_allowed(name) is True


def test_failed_start_stops_the_box() -> None:
    """Check that a box whose start fails is stopped, and the next command opens a new one."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())

    async def broken_start() -> None:
        """Fail like a provider that made the box but timed out."""
        raise RuntimeError("start timed out")

    def factory(_conversation_id: str) -> Any:
        """Open a fake box whose first start fails.

        Args:
            _conversation_id: Not used.

        Returns:
            The box.
        """
        box = FakeBox()
        if not boxes:
            box.start = broken_start  # type: ignore[method-assign]
        boxes.append(box)
        return box

    runner._factory = factory
    assert runner.exec_command("true", variables=True).startswith("Error: the file workspace did not open")
    assert boxes[0].stopped
    assert "ran: true" in runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    runner.close()


def test_close_before_the_command_is_sent_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a chat deleted after the box is ready but before the command goes gets no command."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    open_session = runner.open

    def open_then_close() -> Any:
        """Open the session, then close the runner as a chat delete would.

        Returns:
            The session.
        """
        session = open_session()
        runner.close()
        return session

    monkeypatch.setattr(runner, "open", open_then_close)
    result = runner.exec_command("echo hi", variables=True)
    assert "the file workspace closed before the command started" in result
    assert "echo hi" not in boxes[0].commands
    assert boxes[0].stopped


def test_mac_removal_never_leaves_the_workspace(tmp_path: Path) -> None:
    """Check that a link in place of the attachments folder keeps a removal inside the workspace."""
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    files = [ChatFile("m1", "a.txt", b"a")]
    runner = module._LocalFilesRunner(
        workspace, lambda skip: ({f.id for f in files}, [f for f in files if f.id not in skip])
    )
    runner.exec_command("true", variables=True)
    (outside / "m1").mkdir(parents=True)
    shutil.rmtree(workspace / "attachments")
    (workspace / "attachments").symlink_to(outside)
    files.clear()
    runner.exec_command("true", variables=True)
    assert (outside / "m1").is_dir()
    runner.close()


@on_mac
def test_mac_close_during_the_file_copy_ends_the_new_command(tmp_path: Path) -> None:
    """Check that a chat deleted while files are copied still ends the command that then starts."""
    workspace = tmp_path / "ws"
    closer: list[threading.Thread] = []

    def load(skip: set[str]) -> tuple[set[str], list[ChatFile]]:
        """Start a chat delete in another thread while the files are copied.

        Args:
            skip: Not used.

        Returns:
            One file.
        """
        thread = threading.Thread(target=runner.close)
        thread.start()
        closer.append(thread)
        time.sleep(0.1)
        return {"m1"}, [ChatFile("m1", "a.txt", b"a")]

    runner = module._LocalFilesRunner(workspace, load)
    started: list[Any] = []
    start = runner.start

    def record(cmd: str, workdir: str | None = None, wrap: Any = None) -> Any:
        """Start the command and keep its session.

        Args:
            cmd: The shell command.
            workdir: The directory to run in.
            wrap: The change to the command line, if any.

        Returns:
            The session.
        """
        started.append(start(cmd, workdir, wrap))
        return started[-1]

    runner.start = record  # type: ignore[method-assign]
    runner.exec_command("sleep 30", yield_time_ms=250, variables=True)
    closer[0].join(timeout=10)
    assert not closer[0].is_alive()
    assert started[0].process.wait(timeout=5) != 0


def test_a_file_that_cannot_be_copied_leaves_the_others_working() -> None:
    """Check that one failed copy skips that file, and commands still run on the other files."""
    files = [ChatFile("bad", "x" * 300, b"a"), ChatFile("m2", "b.txt", b"b")]
    boxes: list[FakeBox] = []
    runner = make_runner(files, boxes, Clock())
    put = runner._put
    tried: list[str] = []

    def put_or_fail(env: Any, file: ChatFile) -> None:
        """Fail on the long name, as a file system does.

        Args:
            env: The box.
            file: The file.

        Raises:
            RuntimeError: For the long name.
        """
        tried.append(file.id)
        if file.id == "bad":
            raise RuntimeError("File name too long")
        put(env, file)

    runner._put = put_or_fail  # type: ignore[method-assign]
    assert "ran: ls" in runner.exec_command("ls", variables=True)
    assert set(boxes[0].written) == {"attachments/m2/b.txt"}
    assert "rm -rf .skynet-upload/bad.* attachments/bad" in boxes[0].commands
    runner.exec_command("ls", variables=True)
    assert tried == ["bad", "m2"]
    runner.close()


def test_a_failed_removal_closes_the_box() -> None:
    """Check that a file that left the chat but stays in the box closes that box, and the next box lacks it."""
    files = [ChatFile("m1", "a.txt", b"a"), ChatFile("m2", "b.txt", b"b")]
    boxes: list[FakeBox] = []
    runner = make_runner(files, boxes, Clock())
    runner.exec_command("true", variables=True)
    exec_ = boxes[0].exec

    async def fail_rm(command: str, **kwargs: Any) -> ExecResult:
        """Fail the removal, and run any other command.

        Args:
            command: The shell command.
            **kwargs: The other arguments.

        Returns:
            The result.
        """
        if command.startswith("rm -rf attachments/"):
            return ExecResult(exit_code=1, stdout="", stderr="busy")
        return await exec_(command, **kwargs)

    boxes[0].exec = fail_rm  # type: ignore[method-assign]
    del files[0]
    assert "did not open" in runner.exec_command("ls", variables=True)
    assert boxes[0].stopped
    assert "ran: ls" in runner.exec_command("ls", variables=True)
    assert set(boxes[1].written) == {"attachments/m2/b.txt"}
    runner.close()


def test_mac_restart_writes_a_file_whose_folder_is_empty(tmp_path: Path) -> None:
    """Check that a file folder left empty or half written by a failed write does not count as a copied file."""
    workspace = tmp_path / "ws"
    (workspace / "attachments" / "m1").mkdir(parents=True)
    (workspace / "attachments" / "m2").mkdir(parents=True)
    # A write that stopped before its rename leaves only its temp file.
    (workspace / "attachments" / "m2" / f".b.txt.{'0' * 32}").write_bytes(b"part")
    files = [ChatFile("m1", "a.txt", b"a"), ChatFile("m2", "b.txt", b"b")]
    runner = module._LocalFilesRunner(
        workspace, lambda skip: ({f.id for f in files}, [f for f in files if f.id not in skip])
    )
    runner.exec_command("true", variables=True)
    assert (workspace / "attachments" / "m1" / "a.txt").read_bytes() == b"a"
    assert (workspace / "attachments" / "m2" / "b.txt").read_bytes() == b"b"
    runner.close()


def test_a_running_command_keeps_its_box_until_near_its_end() -> None:
    """Check that a reopen waits for a running command, unless the box is near its end."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, clock)
    runner.exec_command("true", variables=True)
    boxes[0].gate = asyncio.Event()
    runner.exec_command("sleep 600", yield_time_ms=0, variables=True)
    clock.now = runner._reopen_after
    runner.exec_command("ls", yield_time_ms=0, variables=True)
    assert len(boxes) == 1
    clock.now = runner._reopen_by
    runner.exec_command("ls", yield_time_ms=0, variables=True)
    assert len(boxes) == 2
    assert boxes[0].stopped
    runner.close()


def test_mac_restart_still_removes_files_that_left_the_chat(tmp_path: Path) -> None:
    """Check that a file copied before a restart leaves the workspace when it leaves the chat."""
    workspace = tmp_path / "ws"
    files = [ChatFile("m1", "a.txt", b"a")]

    def load(skip: set[str]) -> tuple[set[str], list[ChatFile]]:
        """Return the chat's ids and its other files.

        Args:
            skip: The held ids.

        Returns:
            The ids, and the other files.
        """
        return {f.id for f in files}, [f for f in files if f.id not in skip]

    module._LocalFilesRunner(workspace, load).exec_command("true", variables=True)
    assert (workspace / "attachments" / "m1" / "a.txt").exists()
    files.clear()
    module._LocalFilesRunner(workspace, load).exec_command("true", variables=True)
    assert not (workspace / "attachments" / "m1").exists()


class _EchoRunner:
    """A command runner that answers at once and records the thread it ran on."""

    def __init__(self) -> None:
        """Start with no recorded calls."""
        self.threads: list[int] = []

    def exec_command(
        self,
        cmd: str,
        workdir: str | None = None,
        yield_time_ms: int | None = None,
        max_output_tokens: int | None = None,
        *,
        variables: bool = True,
    ) -> str:
        """Record the thread and echo the command.

        Args:
            cmd: The shell command.
            workdir: Not used.
            yield_time_ms: Not used.
            max_output_tokens: Not used.
            variables: Not used.

        Returns:
            A text that names the command.
        """
        self.threads.append(threading.get_ident())
        return f"ran {cmd}"

    def write_stdin(
        self,
        session_id: int,
        chars: str | None = None,
        yield_time_ms: int | None = None,
        max_output_tokens: int | None = None,
    ) -> str:
        """Record the thread and echo the session id.

        Args:
            session_id: The session id.
            chars: Not used.
            yield_time_ms: Not used.
            max_output_tokens: Not used.

        Returns:
            A text that names the session.
        """
        self.threads.append(threading.get_ident())
        return f"read {session_id}"


def test_command_tools_run_through_the_approval_wrapper() -> None:
    """Check that the wrapped tools return the runner's text and run it off the request loop."""
    runner = _EchoRunner()

    async def turn() -> tuple[list[str], list[dict[str, Any]], int]:
        """Call each wrapped tool from a worker thread, as DSPy does.

        Returns:
            The results, the emitted events and the loop's thread id.
        """
        events: list[dict[str, Any]] = []
        tools = [
            _wrap_tool_with_approval(
                tool,
                trust_mode="full_access",
                registry=ApprovalRegistry(),
                emit=events.append,
                outer_loop=asyncio.get_running_loop(),
            )
            for tool in command_tools(runner, variables=True)  # type: ignore[arg-type]
        ]
        results = [
            await asyncio.to_thread(tools[0].func, cmd="echo hi"),
            await asyncio.to_thread(tools[1].func, session_id=3),
        ]
        return results, events, threading.get_ident()

    results, events, loop_thread = asyncio.run(turn())
    assert results == ["ran echo hi", "read 3"]
    assert [e["data"]["status"] for e in events if e["event"] == "tool_end"] == ["ok", "ok"]
    assert loop_thread not in runner.threads


class _StreamingBox(FakeBox):
    """A box whose command prints two lines with a pause between them."""

    async def exec(self, command: str, *, timeout_sec: int = 0, on_output: Any = None, **_: Any) -> ExecResult:
        """Stream two lines, as a slow command does.

        Args:
            command: The shell command.
            timeout_sec: Not used.
            on_output: Takes streamed output.

        Returns:
            The result.
        """
        self.commands.append(command)
        on_output("stdout", "one\n")
        await asyncio.sleep(0.4)
        on_output("stderr", "two\n")
        return ExecResult(exit_code=0, stdout="one\n", stderr="two\n")


def test_web_command_output_streams_between_tool_start_and_tool_end() -> None:
    """Check that a web chat command's output reaches the chat while it runs, and the result stays the same."""
    runner = SandboxCommandRunner("chat-1", lambda skip: (set(), []), environment_factory=lambda _: _StreamingBox())

    async def turn() -> tuple[str, list[tuple[float, dict[str, Any]]], float]:
        """Call the wrapped exec_command from a worker thread, as DSPy does.

        Returns:
            The result, each event with its time, and the time the call returned.
        """
        events: list[tuple[float, dict[str, Any]]] = []
        [tool, *_] = [
            _wrap_tool_with_approval(
                tool,
                trust_mode="full_access",
                registry=ApprovalRegistry(),
                emit=lambda event: events.append((time.monotonic(), event)),
                outer_loop=asyncio.get_running_loop(),
            )
            for tool in command_tools(runner, variables=True)
        ]
        result = await asyncio.to_thread(tool.func, cmd="slow", yield_time_ms=5000)
        return result, events, time.monotonic()

    result, events, returned = asyncio.run(turn())
    runner.close()
    names = [event["event"] for _, event in events]
    assert names[0] == "tool_start"
    assert names[-1] == "tool_end"
    outputs = [(at, event["data"]) for at, event in events if event["event"] == "tool_output"]
    call_id = events[0][1]["data"]["id"]
    assert {data["id"] for _, data in outputs} == {call_id}
    assert "".join(data["chunk"] for _, data in outputs) == "one\ntwo\n"
    # The first line reached the chat while the command still waited.
    assert returned - outputs[0][0] > 0.2
    assert result.endswith("Process exited with code 0\nOutput:\none\ntwo\n")
    assert events[-1][1]["data"]["result"] == result


TOKEN = "ghp_secret_token_value"


def github_tarball(files: dict[str, bytes]) -> bytes:
    """Build a tarball shaped like GitHub's: a global header and one top folder.

    Args:
        files: Maps paths in the repository to their bytes.

    Returns:
        The gzip tar archive.
    """
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "abc123"}) as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"acme-shop-abc123/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Serve fake GitHub tarballs to the checkout download, and record each request.

    Args:
        monkeypatch: Replaces the download.

    Returns:
        ``refs`` maps a ref to its files; ``calls`` holds each request's URL and headers.
    """
    fake: dict[str, Any] = {"refs": {"main": {"README.md": b"hello"}}, "calls": []}

    def download(url: str, *, provider: str, headers: dict[str, str], max_bytes: int) -> tuple[bytes, bool]:
        """Return the ref's tarball.

        Args:
            url: The tarball URL; it ends with the ref.
            provider: Not used.
            headers: The request headers.
            max_bytes: Not used.

        Returns:
            The archive, not cut.
        """
        fake["calls"].append((url, headers))
        return github_tarball(fake["refs"][url.rsplit("/", 1)[1]]), False

    monkeypatch.setattr(repo_browser.transport, "download", download)
    return fake


def _set_repo(runner: Any, ref: str) -> None:
    """Choose ``acme/shop`` at ``ref`` as the runner's checkout, with the test token.

    Args:
        runner: A command runner.
        ref: The branch.
    """
    runner.set_repo(f"acme/shop@{ref}", repo_browser.checkout_fetcher(lambda: TOKEN, "acme/shop", ref))


def test_the_first_command_finds_the_checkout_and_the_token_never_enters_the_box(
    monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]
) -> None:
    """Check that the first command sees ``repo/`` at the chosen ref, and no part of the box holds the token."""
    specs: list[Any] = []
    boxes: list[FakeBox] = []

    def create_environment(_kind: str, spec: Any, **options: Any) -> FakeBox:
        """Record the box's spec and open a fake box.

        Args:
            _kind: The provider.
            spec: The box's spec, with its env.
            options: The provider options.

        Returns:
            The box.
        """
        specs.append((spec, options))
        boxes.append(FakeBox())
        return boxes[-1]

    monkeypatch.setattr(module, "create_environment", create_environment)
    runner = SandboxCommandRunner("chat-1", lambda skip: (set(), []))
    _set_repo(runner, "main")
    result = runner.exec_command("cat repo/README.md", variables=True)
    assert "ran: cat repo/README.md" in result
    assert boxes[0].written == {"repo/README.md": b"hello"}
    assert boxes[0].commands.index(next(c for c in boxes[0].commands if "tar -xzf" in c)) == 0
    [(url, headers)] = github["calls"]
    assert url == "https://api.github.com/repos/acme/shop/tarball/main"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    unpacked = [gzip.decompress(archive) for archive in boxes[0].archives]
    box_text = [*boxes[0].files.values(), *boxes[0].commands, result, repr(specs), repr(boxes[0].written)]
    assert all(TOKEN not in text for text in box_text)
    assert all(TOKEN.encode() not in data for data in [*unpacked, *boxes[0].archives])
    assert "Note:" not in result
    runner.close()


def test_an_oversize_repository_gives_a_clear_error_and_no_partial_copy(
    monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]
) -> None:
    """Check that a ref above the workspace cap copies no file, removes the old ref, and says why once."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert boxes[0].written == {"repo/README.md": b"hello"}
    github["refs"]["big"] = {"a.bin": b"a" * 600, "b.bin": b"b" * 600}
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", 1000)
    _set_repo(runner, "big")
    result = runner.exec_command("ls repo", variables=True)
    assert result.startswith("Note: the repository checkout is not in the workspace at repo/:")
    assert "too large for the chat workspace" in result
    assert boxes[0].written == {}
    assert len(boxes[0].archives) == 1
    assert not [k for k in boxes[0].files if k.startswith(".skynet-upload/repo.")]
    assert "Note:" not in runner.exec_command("ls repo", variables=True)
    assert len(github["calls"]) == 2
    runner.close()


def test_a_failed_download_shows_no_detail_from_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a download error says only that GitHub sent nothing, and the command still runs."""

    def download(*_args: Any, **_kwargs: Any) -> tuple[bytes, bool]:
        """Fail like GitHub does for a missing ref.

        Raises:
            DomainError: Always.
        """
        raise repo_browser.DomainError("connectors.not_found", status=404)

    monkeypatch.setattr(repo_browser.transport, "download", download)
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    _set_repo(runner, "gone")
    result = runner.exec_command("ls", variables=True)
    assert "GitHub did not send acme/shop at gone." in result
    assert "ran: ls" in result
    assert not any(k.startswith("repo/") for k in boxes[0].written)
    runner.close()


def test_a_reopened_box_gets_the_checkout_again(github: dict[str, Any]) -> None:
    """Check that a new box copies the checkout in again, and a box that holds it does not."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, clock)
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert len(github["calls"]) == 1
    clock.now = runner._reopen_after + 1
    runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    assert boxes[1].written == {"repo/README.md": b"hello"}
    assert len(github["calls"]) == 2
    runner.close()


def test_a_new_ref_replaces_the_checkout(github: dict[str, Any]) -> None:
    """Check that a new ref leaves no file of the old ref in ``repo/``."""
    github["refs"]["dev"] = {"src/app.py": b"print(1)"}
    boxes: list[FakeBox] = []
    runner = make_runner([ChatFile("m1", "a.txt", b"a")], boxes, Clock())
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    _set_repo(runner, "dev")
    runner.exec_command("true", variables=True)
    assert boxes[0].written == {"attachments/m1/a.txt": b"a", "repo/src/app.py": b"print(1)"}
    assert github["calls"][-1][0].endswith("/tarball/dev")
    runner.close()


def test_the_mac_workspace_gets_the_checkout_at_repo(tmp_path: Path, github: dict[str, Any]) -> None:
    """Check that the Mac runner unpacks the ref at ``<workspace>/repo`` and never follows a link there."""
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert (workspace / "repo" / "README.md").read_bytes() == b"hello"
    shutil.rmtree(workspace / "repo")
    # A command can put a link at repo/; the next checkout replaces the link, not the folder it names.
    (workspace / "repo").symlink_to(outside)
    github["refs"]["dev"] = {"src/app.py": b"print(1)"}
    _set_repo(runner, "dev")
    runner.exec_command("true", variables=True)
    assert not (workspace / "repo").is_symlink()
    assert sorted(p.name for p in (workspace / "repo").rglob("*")) == ["app.py", "src"]
    assert (outside / "keep.txt").read_text() == "keep"
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith(".skynet-repo")]
    runner.close()


def test_the_mac_checkout_unpacks_outside_the_workspace_and_never_follows_a_raced_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github: dict[str, Any]
) -> None:
    """Check that the unpack folder is private and outside the workspace, and a link raced in at repo/ is never followed."""
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    unpacked: list[tuple[Path, int]] = []
    extract = tarfile.TarFile.extractall

    def spy_extract(tar: tarfile.TarFile, path: str | Path, *args: Any, **kwargs: Any) -> None:
        """Record where the checkout unpacks, then unpack it."""
        unpacked.append((Path(path), Path(path).stat().st_mode & 0o777))
        extract(tar, path, *args, **kwargs)

    remove = module._remove_repo_at

    def race_a_link(fd: int) -> None:
        """Remove repo/, then plant a link there, as a command could between the removal and the move."""
        remove(fd)
        (workspace / "repo").symlink_to(outside)

    monkeypatch.setattr(tarfile.TarFile, "extractall", spy_extract)
    monkeypatch.setattr(module, "_remove_repo_at", race_a_link)
    _set_repo(runner, "main")
    result = runner.exec_command("true", variables=True)
    [(folder, mode)] = unpacked
    assert folder.parent == tmp_path
    assert mode == 0o700
    # The move refuses to put a folder over the link, so the copy fails safe and the next turn tries again.
    assert "the repository checkout is not in the workspace" in result
    # The cleanup removal races a link in again; the link stays a link, and nothing goes into its target.
    assert (workspace / "repo").is_symlink()
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith(".skynet-repo")]
    monkeypatch.setattr(module, "_remove_repo_at", remove)
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert (workspace / "repo" / "README.md").read_bytes() == b"hello"
    runner.close()


def test_an_oversize_repository_leaves_no_mac_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github: dict[str, Any]
) -> None:
    """Check that an oversize ref on the Mac leaves no ``repo/`` and no temp folder, and says why."""
    workspace = tmp_path / "ws"
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    github["refs"]["big"] = {"a.bin": b"a" * 2000}
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", 1000)
    _set_repo(runner, "big")
    result = runner.exec_command("true", variables=True)
    assert "too large for the chat workspace" in result
    assert not [p.name for p in workspace.iterdir() if p.name == "repo"]
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith(".skynet-repo")]
    runner.close()


@on_mac
def test_a_sandboxed_mac_command_reads_the_checkout(tmp_path: Path, github: dict[str, Any]) -> None:
    """Check that the first Seatbelt command reads the checkout, and its writes still stay in the workspace."""
    runner = module._LocalFilesRunner(tmp_path / "ws", lambda skip: (set(), []))
    _set_repo(runner, "main")
    assert "hello" in runner.exec_command("cat repo/README.md", yield_time_ms=5000, variables=True)
    outside = tmp_path / "outside.txt"
    runner.exec_command(f"echo x > {outside}", yield_time_ms=5000, variables=True)
    assert not outside.exists()
    runner.close()


def test_a_cleared_repository_leaves_the_box_and_a_new_box_does_not_download_it(github: dict[str, Any]) -> None:
    """Check that ``set_repo(None, None)`` removes ``repo/``, and a reopened box gets no checkout."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([ChatFile("m1", "a.txt", b"a")], boxes, clock)
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert "repo/README.md" in boxes[0].written
    runner.set_repo(None, None)
    result = runner.exec_command("ls", variables=True)
    assert "Note:" not in result
    assert boxes[0].written == {"attachments/m1/a.txt": b"a"}
    clock.now = runner._reopen_after + 1
    runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    assert boxes[1].written == {"attachments/m1/a.txt": b"a"}
    assert len(github["calls"]) == 1
    runner.close()


def test_a_cleared_repository_leaves_the_mac_workspace(tmp_path: Path, github: dict[str, Any]) -> None:
    """Check that ``set_repo(None, None)`` removes the Mac ``repo/``, and nothing downloads it again."""
    workspace = tmp_path / "ws"
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert (workspace / "repo" / "README.md").exists()
    runner.set_repo(None, None)
    assert "Note:" not in runner.exec_command("true", variables=True)
    assert not (workspace / "repo").exists()
    assert not (workspace / ".skynet-checkout").exists()
    runner.exec_command("true", variables=True)
    assert len(github["calls"]) == 1
    runner.close()


def test_a_mac_workspace_from_before_a_restart_loses_its_old_checkout(tmp_path: Path, github: dict[str, Any]) -> None:
    """Check that a new Mac runner removes a ``repo/`` that an earlier app process left, when no repository is chosen."""
    workspace = tmp_path / "ws"
    old = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    _set_repo(old, "main")
    old.exec_command("true", variables=True)
    assert (workspace / "repo").is_dir()
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    runner.set_repo(None, None)
    runner.exec_command("true", variables=True)
    assert not (workspace / "repo").exists()
    runner.close()


def test_a_mac_restart_keeps_a_repo_folder_the_agent_made(tmp_path: Path) -> None:
    """Check that a new Mac runner with no checkout keeps a ``repo/`` that no checkout put there."""
    workspace = tmp_path / "ws"
    (workspace / "repo").mkdir(parents=True)
    (workspace / "repo" / "mine.txt").write_text("mine")
    runner = module._LocalFilesRunner(workspace, lambda skip: (set(), []))
    runner.set_repo(None, None)
    runner.exec_command("true", variables=True)
    assert (workspace / "repo" / "mine.txt").read_text() == "mine"
    runner.close()


def test_a_ref_too_large_is_not_downloaded_again(monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]) -> None:
    """Check that an oversize ref downloads once, its note shows each turn, and a new box does not fetch it."""
    clock = Clock()
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, clock)
    github["refs"]["big"] = {"a.bin": b"a" * 20_000}
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", 10_000)
    _set_repo(runner, "big")
    assert "too large for the chat workspace" in runner.exec_command("true", variables=True)
    _set_repo(runner, "big")
    assert "too large for the chat workspace" in runner.exec_command("true", variables=True)
    clock.now = runner._reopen_after + 1
    _set_repo(runner, "big")
    runner.exec_command("true", variables=True)
    assert len(boxes) == 2
    assert len(github["calls"]) == 1
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert boxes[1].written == {"repo/README.md": b"hello"}
    runner.close()


def test_a_new_repository_drops_the_old_refusal_note(monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]) -> None:
    """Check that a refused ref's note, which no command took, does not show after the chat picks another ref."""
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    github["refs"]["big"] = {"a.bin": b"a" * 20_000}
    monkeypatch.setattr(repo_browser, "REPO_CHECKOUT_BYTES", 10_000)
    _set_repo(runner, "big")
    assert "too large for the chat workspace" in runner.exec_command("true", variables=True)
    _set_repo(runner, "big")
    _set_repo(runner, "main")
    assert "Note:" not in runner.exec_command("true", variables=True)
    assert boxes[0].written == {"repo/README.md": b"hello"}
    runner.close()


def test_a_short_outage_is_tried_again_next_turn(monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]) -> None:
    """Check that a GitHub server error is tried once each turn, not once each command and not never."""
    download = repo_browser.transport.download
    failures = [repo_browser.DomainError("connectors.provider_error", status=502)]

    def flaky(*args: Any, **kwargs: Any) -> tuple[bytes, bool]:
        """Fail once like a GitHub outage, then serve the tarball.

        Returns:
            The archive, not cut.

        Raises:
            DomainError: On the first call.
        """
        if failures:
            github["calls"].append(("failed", {}))
            raise failures.pop()
        return download(*args, **kwargs)

    monkeypatch.setattr(repo_browser.transport, "download", flaky)
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    _set_repo(runner, "main")
    assert "GitHub did not answer, so Skynet could not download acme/shop at main." in runner.exec_command(
        "true", variables=True
    )
    runner.exec_command("true", variables=True)
    assert len(github["calls"]) == 1
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert boxes[0].written == {"repo/README.md": b"hello"}
    assert len(github["calls"]) == 2
    runner.close()


@pytest.mark.parametrize("token", ["tok", None])
def test_a_missing_ref_is_tried_again_each_turn(monkeypatch: pytest.MonkeyPatch, token: str | None) -> None:
    """Check that a 404 is tried again on the next turn, so a ref pushed or shared later still checks out."""
    calls: list[str] = []

    def download(url: str, **_kwargs: Any) -> tuple[bytes, bool]:
        """Fail like GitHub does for a missing ref.

        Args:
            url: The tarball URL.

        Raises:
            DomainError: Always.
        """
        calls.append(url)
        raise repo_browser.DomainError("connectors.not_found", status=404)

    monkeypatch.setattr(repo_browser.transport, "download", download)
    runner = make_runner([], [], Clock())
    for _ in range(2):
        runner.set_repo("acme/shop@gone", repo_browser.checkout_fetcher(lambda: token, "acme/shop", "gone"))
        assert "GitHub did not send acme/shop at gone." in runner.exec_command("true", variables=True)
        runner.exec_command("true", variables=True)
    assert len(calls) == 2
    runner.close()


def test_the_checkout_downloads_before_the_box_starts(monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]) -> None:
    """Check that a new box starts only after the backend has the archive, so no box time pays for the download."""
    seen: list[int] = []
    boxes: list[FakeBox] = []

    def factory(_conversation_id: str) -> FakeBox:
        """Record how many downloads ran before this box, and open it.

        Args:
            _conversation_id: Not used.

        Returns:
            The box.
        """
        seen.append(len(github["calls"]))
        boxes.append(FakeBox())
        return boxes[-1]

    runner = SandboxCommandRunner("chat-1", lambda skip: (set(), []), environment_factory=factory, clock=Clock())
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert seen == [1]
    assert boxes[0].written == {"repo/README.md": b"hello"}
    runner.close()


def test_a_large_checkout_uploads_in_parts_that_decode_as_one(
    monkeypatch: pytest.MonkeyPatch, github: dict[str, Any]
) -> None:
    """Check that a checkout above one part goes up in several small uploads, and the box gets the same files."""
    monkeypatch.setattr(module, "_UPLOAD_PART_CHARS", 64)
    payload = bytes(range(256)) * 20
    github["refs"]["main"] = {"blob.bin": payload}
    uploads: list[int] = []
    boxes: list[FakeBox] = []
    runner = make_runner([], boxes, Clock())
    upload = FakeBox.upload_files

    async def counted(box: FakeBox, files: dict[str, str]) -> None:
        """Record each upload's size, then keep its files.

        Args:
            box: The box.
            files: Maps paths to their text.
        """
        uploads.append(sum(len(text) for text in files.values()))
        await upload(box, files)

    monkeypatch.setattr(FakeBox, "upload_files", counted)
    _set_repo(runner, "main")
    runner.exec_command("true", variables=True)
    assert len(uploads) > 1
    assert max(uploads) <= 64
    assert boxes[0].written == {"repo/blob.bin": payload}
    runner.close()


def test_an_older_python_checks_each_mac_entry_by_hand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github: dict[str, Any]
) -> None:
    """Check that, with no tar ``data`` filter, the Mac checkout still unpacks, and a link entry is refused."""
    monkeypatch.delattr(tarfile, "data_filter")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    module._put_local_repo(workspace, repo_browser.checkout_tarball(github_tarball({"a/b.txt": b"x"})))
    assert (workspace / "repo" / "a" / "b.txt").read_bytes() == b"x"
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        link = tarfile.TarInfo("evil")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc"
        tar.addfile(link)
    with pytest.raises(repo_browser.RepoCheckoutError):
        module._put_local_repo(workspace, out.getvalue())
    assert (workspace / "repo" / "a" / "b.txt").read_bytes() == b"x"
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith(".skynet-repo")]


async def test_a_box_command_that_fails_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    """The bridge waits for the command's task but does not read its error."""

    async def work() -> None:
        """Fail outside the command's own error handling."""
        raise RuntimeError("the sink failed")

    env: Any = None
    async with quiet_background(caplog) as errors:
        session = module.CommandSession(1)
        await module._BoxCall(env, session, module._CommandOutput(session, tuple)).run(work)
        errors.append("A task that nobody waits for any more failed")


_SHELL_EXEC = ShellBox.exec


async def _stay(box: ShellBox, command: str, *, confirms: bool, **options: Any) -> ExecResult:
    """Run a command that writes a file and then stays until its stop.

    Args:
        box: The box.
        command: The command.
        confirms: Whether the workspace proves the kill.
        **options: The other options of the call.

    Returns:
        The result of a shorter command.
    """
    result = await _SHELL_EXEC(box, command.replace("sleep 300", "true"), **options)
    if "sleep 300" in command:
        try:
            await asyncio.sleep(300)
        except asyncio.CancelledError as cancelled:
            raise cancelled from (None if confirms else KillUnconfirmedError("no answer"))
    return result


@pytest.fixture
def staying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], tuple[RepoChat, Any]]:
    """Give a way to start a command that stays in a chat with a saved repository copy.

    Args:
        tmp_path: Holds the chat.
        monkeypatch: Replaces the box's command call.

    Returns:
        Takes whether the kill is confirmed, and gives the chat and the running command's session.
    """

    def start(confirms: bool) -> tuple[RepoChat, Any]:
        """Start the command and wait until its file is there."""
        monkeypatch.setattr(ShellBox, "exec", partialmethod(_stay, confirms=confirms))
        chat = RepoChat(tmp_path, monkeypatch)
        chat.runner.exec_command("echo new > repo/new.txt; sleep 300", None, 250, variables=True)
        _until((chat.boxes[0].root / "repo/new.txt").exists)
        return chat, chat.runner.held()[0]

    return start


def _until(done: Callable[[], bool]) -> None:
    """Wait at most ten seconds.

    Args:
        done: Whether the wait is over.
    """
    end = time.monotonic() + 10
    while not done():
        assert time.monotonic() < end, "the wait ran out"
        time.sleep(0.02)


def test_an_unconfirmed_kill_with_a_saved_copy_runs_on_until_its_box_stops(
    staying: Callable[[bool], tuple[RepoChat, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the stop is not reported, the last files are saved, and the box is paid once."""
    monkeypatch.setattr(local_command_runner, "_STOP_WAIT_SECONDS", 0.3)
    chat, session = staying(False)

    assert not chat.runner.stop_and_wait(session, STOPPED_BY_USER)
    _until(lambda: not chat.runner._busy())
    assert not session.done
    assert len(chat.open_boxes) == 1

    # The second stop closes the box, which is what ends the command.
    chat.now += 60
    chat.runner.stop(session, STOPPED_BY_USER)
    _until(lambda: session.done and not chat.open_boxes)
    assert session.end()["backgroundEnd"] == "cancelled"
    assert chat.runner._calls == {}
    _until(lambda: open_holds(chat.engine) == 0)
    paid = wallet_charges(chat.engine)
    after = chat.run("cat repo/new.txt")
    assert "new" in after
    assert "result is unknown" not in after
    assert wallet_charges(chat.engine)[: len(paid)] == paid


def test_an_unconfirmed_kill_does_not_keep_an_idle_box_open(
    staying: Callable[[bool], tuple[RepoChat, Any]],
) -> None:
    """Check that a box is not paid for its whole lifetime because one kill had no proof."""
    chat, session = staying(False)
    chat.runner.stop(session, STOPPED_BY_USER)
    _until(lambda: not chat.runner._busy())
    chat.advance(IDLE_CLOSE_SECONDS + 120)
    assert chat.open_boxes == []
    assert session.done
    assert chat.runner._calls == {}


def test_a_confirmed_stop_saves_the_files_of_the_command(staying: Callable[[bool], tuple[RepoChat, Any]]) -> None:
    """Check that a stopped command's files are saved, and that the next box does not call it lost."""
    chat, session = staying(True)
    assert chat.runner.stop_and_wait(session, STOPPED_BY_USER)
    assert session.end()["backgroundEnd"] == "cancelled"
    _until(lambda: chat.runner._calls == {})
    chat.boxes[0].lost = True
    after = chat.run("true") + chat.run("cat repo/new.txt")
    assert len(chat.boxes) == 2
    assert "new" in after
    assert "result is unknown" not in after


def test_a_shutdown_ends_a_running_command_and_tells_the_next_process(
    staying: Callable[[bool], tuple[RepoChat, Any]],
) -> None:
    """Check the reason of the end, the one settle of the box, and the note in the next backend process."""
    chat, session = staying(True)
    chat.now += 60
    chat.runner.shutdown()
    assert chat.open_boxes == []
    _until(lambda: session.done)
    assert (session.end()["backgroundEnd"], session.reason) == ("lost", LOST_APP_CLOSED)
    assert chat.runner._calls == {}
    assert open_holds(chat.engine) == 0
    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "their result is unknown" in chat.run("true")


@pytest.mark.parametrize("saving", [False, True])
def test_the_exit_waits_until_the_end_of_a_command_is_stored(
    staying: Callable[[bool], tuple[RepoChat, Any]], monkeypatch: pytest.MonkeyPatch, saving: bool
) -> None:
    """Check that no thread that the process exit cuts holds the end, also while the command's files are saved.

    Args:
        staying: Starts a command that runs until its stop.
        monkeypatch: Pytest's patcher.
        saving: Whether the command ended by itself and its files are being saved at the exit.
    """
    chat, session = staying(True)
    if saving:
        chat.runner.stop_and_wait(session, STOPPED_BY_USER)
        _until(lambda: chat.runner._calls == {})
        save = DurableCopy.save

        def slow_save(copy: DurableCopy, **options: Any) -> None:
            """Save the files late."""
            time.sleep(0.5)
            save(copy, **options)

        monkeypatch.setattr(DurableCopy, "save", slow_save)
        chat.runner.exec_command("sleep 0.6", None, 250, variables=True)
        session = chat.runner.held()[-1]
        _until(lambda: any(call.saving for call in chat.runner._calls.values()))
    assert session.left_running
    session.call_id = "call-1"
    ends: dict[str, dict[str, Any]] = {}

    def slow_store(call_id: str, end: dict[str, Any]) -> bool:
        """Store an end after a slow database answer."""
        time.sleep(0.5)
        ends[call_id] = end
        return True

    chat.runner.save_end = slow_store
    monkeypatch.setattr(module, "_RUNNERS", {"chat-1": chat.runner})
    module.close_all_chat_boxes()
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == ("lost", LOST_APP_CLOSED)


@on_windows
def test_windows_writes_no_attachment_through_a_junction(tmp_path: Path) -> None:
    """Refuse a junction and a trick name, and write a normal attachment.

    Args:
        tmp_path: The scratch folder.
    """
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    make_junction(workspace / "attachments", outside)
    for name in ("attachments/m1/a.txt", "a.txt:stream", "NUL", "..\\outside\\a.txt"):
        with pytest.raises(OSError):
            module._write_inside(workspace, name, b"x")
    assert not any(outside.iterdir())
    module._write_inside(workspace, "files/m1/a.txt", b"x")
    assert (workspace / "files" / "m1" / "a.txt").read_bytes() == b"x"


@pytest.mark.windows
@pytest.mark.parametrize("link", ["attachments", "attachments/m1"])
def test_an_attachment_folder_that_leads_to_a_server_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    """Count no file behind a link to a server as copied, and do not look there.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
        link: The path of the link in the chat's folder.
    """
    (tmp_path / link).parent.mkdir(exist_ok=True)
    make_server_link(monkeypatch, tmp_path / link)
    assert module._LocalFilesRunner(tmp_path, lambda _known: (set(), []))._copied == set()


@pytest.mark.parametrize("kind", ["file", "folder", "link"])
def test_only_a_file_can_be_the_marker_of_the_repository_copy(
    tmp_path: Path, github: dict[str, Any], kind: str
) -> None:
    """Accept the marker of an earlier turn, and refuse a link or a folder that a command puts there.

    Args:
        tmp_path: The scratch folder.
        github: The fake GitHub.
        kind: What is at the place of the marker.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    marker = workspace / module._REPO_MARKER
    if kind == "file":
        marker.write_text("")
    elif kind == "folder":
        marker.mkdir()
    else:
        marker.symlink_to(tmp_path / "missing")
    archive = repo_browser.checkout_tarball(github_tarball({"a/b.txt": b"x"}))
    if kind == "file":
        module._put_local_repo(workspace, archive)
        assert (workspace / "repo" / "a" / "b.txt").read_bytes() == b"x"
    else:
        with pytest.raises(OSError):
            module._put_local_repo(workspace, archive)
    assert not (tmp_path / "missing").exists()
