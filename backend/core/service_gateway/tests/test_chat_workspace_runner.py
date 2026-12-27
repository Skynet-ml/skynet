"""Tests for a web chat's sandbox that ends at any time while its files stay (SKY-1403)."""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy.orm import Session
from vercel.sandbox import SandboxApiError

from core.service_gateway.agents import attachment_sandbox, chat_workspace
from core.service_gateway.agents.attachment_sandbox import SandboxCommandRunner
from core.service_gateway.agents.chat_box_hold import BoxHold
from core.service_gateway.agents.chat_workspace import (
    IDLE_CLOSE_SECONDS,
    DurableCopy,
    SupersededError,
    WorkspaceStore,
)
from core.service_gateway.agents.local_command_runner import CommandSession
from core.service_gateway.agents.tool_output import ToolOutputStream, tool_stream
from core.service_gateway.tests.chat_repo_rig import FakeTimer, RepoChat
from core.service_gateway.tests.chat_shell_box import ShellBox, box_cents, no_thread, open_holds
from core.storage.models import AgentConversationModel

EDIT = (
    "cd repo && echo \"print('new')\" > app.py && chmod +x run.sh && rm docs/a.md && mkdir -p src/a && echo x > src/a/b.py"
    " && printf '\\0\\1' > logo.bin && mv win.txt moved.txt && echo skip > debug.log && ln -s app.py link"
)

PLAIN_EDIT = (
    "mkdir -p out/deep empty .hidden && printf '\\0\\1' > out/deep/a.bin && echo 'echo ran' > run.sh && chmod +x run.sh"
    " && ln -s run.sh link && echo 'שלום' > 'a b.txt'"
)
PLAIN_LOOK = "./link; cat 'a b.txt'; wc -c < out/deep/a.bin | tr -d ' '; ls -d empty .hidden; ls -d repo 2>/dev/null"
PLAIN_FOUND = "ran\nשלום\n2\n.hidden\nempty\n"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give one chat.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    return RepoChat(tmp_path, monkeypatch)


def _files(chat: RepoChat, box: int = -1) -> dict[str, tuple[str, bytes]]:
    """Read a box's repository copy.

    Args:
        chat: The chat.
        box: Which box.

    Returns:
        Each path's kind and content.
    """
    root = chat.boxes[box].root / "repo"
    found: dict[str, tuple[str, bytes]] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            found[str(path.relative_to(root))] = ("link", str(path.readlink()).encode())
        elif path.is_file():
            kind = "exec" if path.stat().st_mode & 0o100 else "file"
            found[str(path.relative_to(root))] = (kind, path.read_bytes())
    return found


def _wait(check: Callable[[], bool]) -> None:
    """Wait for another thread.

    Args:
        check: Tells whether it is done.
    """
    end = time.monotonic() + 15
    while not check():
        assert time.monotonic() < end
        time.sleep(0.02)


def _second_runner(chat: RepoChat) -> SandboxCommandRunner:
    """Make the runner of another backend process for the same chat.

    Args:
        chat: The chat.

    Returns:
        The runner, with the same repository selected.
    """
    first = chat.runner
    runner = SandboxCommandRunner(
        "chat-1",
        lambda _skip: (set(), []),
        environment_factory=first._factory,
        clock=lambda: chat.now,
        open_store=lambda: chat.store,
        snapshots=chat.snapshots,
        timer=first._timer_factory,
    )
    runner.set_workspace(first.selected_repo())
    return runner


def _refuse(_timer: Any) -> None:
    """Fail as a process at its thread limit does.

    Args:
        _timer: The timer.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("can't start new thread")


def test_the_first_command_finds_the_checkout(chat: RepoChat) -> None:
    """Check that the first command runs in the files of the selected branch's commit."""
    assert "print('old')" in chat.run("cat repo/app.py")
    assert chat.downloads == 1


def test_a_sandbox_that_ends_between_two_turns_takes_nothing_away(chat: RepoChat) -> None:
    """Check edits, new, deleted, renamed, binary and ignored files, modes and links, and that no message names it."""
    chat.run(EDIT)
    before = _files(chat)
    chat.boxes[0].lost = True
    chat.select("dev")

    result = chat.run("cat repo/app.py")

    assert len(chat.boxes) == 2
    assert _files(chat) == before
    assert before["run.sh"][0] == "exec"
    assert before["link"] == ("link", b"app.py")
    assert "docs/a.md" not in before
    assert "print('new')" in result
    assert not re.search(r"note|error|sandbox|gone|lost", result, re.IGNORECASE)


def test_another_backend_process_gets_the_files_too(chat: RepoChat) -> None:
    """Check that nothing that only this process holds is needed."""
    chat.run(EDIT)
    before = _files(chat)

    assert "print('new')" in _second_runner(chat).exec_command("cat repo/app.py", variables=True)

    assert _files(chat) == before


def test_a_sandbox_that_ends_during_a_command(chat: RepoChat) -> None:
    """Check that earlier edits stay, that the agent reads the truth, and that the command does not run twice."""
    chat.run(EDIT)
    before = _files(chat)
    chat.boxes[0].dies_after = "effect"

    result = chat.run("echo once >> ../effect-log; echo effect > repo/late.txt")

    assert "The sandbox stopped while this command ran, so its result is unknown." in result
    assert "did not run it again" in result
    chat.run("true")
    assert len(chat.boxes) == 2
    assert _files(chat) == before
    assert (chat.boxes[0].root.parent / "effect-log").read_text() == "once\n"
    assert not [text for text in chat.boxes[1].seen if "effect-log" in text]


def test_a_failed_restore_runs_no_command(chat: RepoChat) -> None:
    """Check that the user gets an error in place of a clean checkout, and that the next try has every edit."""
    chat.run(EDIT)
    before = _files(chat)
    chat.boxes[0].lost = True
    chat.objects.down = True

    result = chat.run("touch ran")

    assert "Error:" in result
    assert "saved files" in result
    assert not chat.open_boxes[1:]
    assert not [box for box in chat.boxes if (box.root / "ran").exists()]
    chat.objects.down = False
    chat.run("true")
    assert _files(chat) == before


def test_a_failed_save_is_an_error_and_is_tried_again(chat: RepoChat) -> None:
    """Check that a command whose changes are not saved never counts as done, and that the next save repairs it."""
    chat.run("true")
    chat.objects.down = True

    result = chat.run("echo x > repo/new.txt")

    assert "its file changes are not saved" in result
    chat.objects.down = False
    assert "not saved" not in chat.run("true")
    chat.boxes[0].lost = True
    assert "x" in chat.run("cat repo/new.txt")
    assert len(chat.boxes) == 2


def test_changes_that_no_save_took_are_named_when_the_sandbox_ends(chat: RepoChat) -> None:
    """Check that a real loss, after a failed save, is not silent."""
    chat.run("true")
    chat.objects.down = True
    chat.run("echo x > repo/new.txt")
    chat.objects.down = False
    chat.boxes[0].lost = True

    result = chat.run("ls repo")

    assert "could not be saved before the sandbox ended" in result
    assert "could not be saved" not in chat.run("true")


def test_two_backend_processes_never_mix_their_files(chat: RepoChat) -> None:
    """Check that the older sandbox takes no more commands, and that each command sees the newest saved files."""
    second = _second_runner(chat)
    chat.run("echo one > repo/a.txt")
    assert "one" in second.exec_command("cat repo/a.txt; echo two > repo/a.txt", variables=True)

    assert "two" in chat.run("cat repo/a.txt; echo three > repo/a.txt")

    assert "three" in second.exec_command("cat repo/a.txt", variables=True)
    assert len(chat.boxes) == 4


def test_a_background_command_is_named_after_its_sandbox(chat: RepoChat) -> None:
    """Check that the agent gets the list of the commands that a new sandbox did not start again."""
    chat.run("true")
    chat.boxes[0].serves_after = "npm run dev"
    chat.run("npm run dev &")
    chat.run("true")
    chat.boxes[0].lost = True

    result = chat.run("true")

    assert "- npm run dev &" in result
    assert "did not start them again" in result
    assert "npm run dev" not in chat.run("true")


def test_an_idle_close_names_the_paths_that_were_not_saved(chat: RepoChat) -> None:
    """Check that a new sandbox says which older file it holds, and that no image keeps the unread one."""
    chat.run("echo old > repo/a.txt; echo x > repo/b.txt")
    chat.run("echo new > repo/a.txt; chmod 000 repo/a.txt; echo y > repo/b.txt")

    chat.advance(IDLE_CLOSE_SECONDS)
    result = chat.run("cat repo/a.txt repo/b.txt")

    assert "old\ny" in result
    assert "repo/a.txt" in result.split("old\ny")[0]
    assert chat.snapshots.events == []


def test_a_lost_access_closes_the_sandbox_and_keeps_the_edits(chat: RepoChat) -> None:
    """Check that a user without access runs nothing, and that the edits are there when the access is back."""
    chat.run("echo x > repo/new.txt")
    chat.select("dev", state="refused", problem="Your GitHub connection cannot read acme/shop now.")

    result = chat.run("cat repo/new.txt")

    assert "cannot read acme/shop now" in result
    assert chat.open_boxes == []
    chat.select("dev")
    assert "x" in chat.run("cat repo/new.txt")


def test_an_outage_keeps_the_open_sandbox_and_opens_no_new_one(chat: RepoChat) -> None:
    """Check that work goes on when only GitHub is down, and that a new sandbox waits for it."""
    chat.run("echo x > repo/new.txt")
    chat.select("dev", state="outage", problem="GitHub did not answer.")
    assert "x" in chat.run("cat repo/new.txt")
    chat.boxes[0].lost = True

    result = chat.run("cat repo/new.txt")

    assert "GitHub did not answer." in result
    assert "did not run" in result
    assert len(chat.boxes) == 1


def test_a_deleted_branch_keeps_its_edits(chat: RepoChat) -> None:
    """Check that the saved commit opens again after its branch is gone."""
    chat.run("echo x > repo/new.txt")
    chat.boxes[0].lost = True
    chat.select("dev", state="gone", problem="acme/shop has no branch dev now.")

    assert "x" in chat.run("cat repo/new.txt")

    chat.select("other", state="gone", problem="acme/shop has no branch other now.")
    assert "has no branch other now" in chat.run("true")


def test_each_repository_has_its_own_edits(chat: RepoChat) -> None:
    """Check that a change of the selection shows no other repository's files, and that the edits come back."""
    chat.run("echo x > repo/new.txt")
    chat.select("dev", repository="acme/other")

    result = chat.run("ls repo")

    assert "new.txt" not in result
    assert "The edits in acme/shop are saved" in result
    assert len(chat.open_boxes) == 1
    chat.select("dev")
    assert "new.txt" in chat.run("ls repo")


def test_a_chat_without_its_repository_gets_a_sandbox_without_it(chat: RepoChat) -> None:
    """Check that no repository file stays when the user removes the selection."""
    chat.run("echo x > repo/new.txt")
    chat.runner.set_workspace(None)

    assert "new.txt" not in chat.run("ls -R .")
    assert len(chat.open_boxes) == 1


def test_a_chat_without_a_repository_keeps_its_files_after_the_idle_close(chat: RepoChat) -> None:
    """Check the five minutes, the charge, and a return from the image with every file and no note."""
    chat.runner.set_workspace(None)
    chat.run(PLAIN_EDIT)

    chat.advance(IDLE_CLOSE_SECONDS - 1)
    assert len(chat.open_boxes) == 1
    chat.advance(1)

    assert chat.open_boxes == []
    assert sum(chat.charges) == box_cents(IDLE_CLOSE_SECONDS)
    result = chat.run(PLAIN_LOOK)
    assert "ote:" not in result
    assert PLAIN_FOUND in result
    assert chat.boxes[1].image is not None
    assert chat.downloads == 0


@pytest.mark.parametrize("end", ["no image", "gone image", "lost box", "other process"])
def test_the_saved_files_of_a_chat_without_a_repository_come_back_without_an_image(chat: RepoChat, end: str) -> None:
    """Check that the durable files are enough: modes, links, empty folders and deletes, and no download."""
    chat.runner.set_workspace(None)
    chat.run("echo old > gone.txt")
    chat.run(f"rm gone.txt && {PLAIN_EDIT}")
    if end == "no image":
        chat.snapshots.fails = True
    if end in ("no image", "gone image"):
        chat.advance(IDLE_CLOSE_SECONDS)
        assert chat.open_boxes == []
    if end == "gone image":
        shutil.rmtree(chat.snapshots.root / "snap-1")
    if end == "lost box":
        chat.boxes[0].lost = True
    if end == "other process":
        chat.runner.shutdown()
        chat.runner = chat.open_runner()
        chat.runner.set_workspace(None)

    result = chat.run(PLAIN_LOOK)

    assert PLAIN_FOUND in result
    assert chat.boxes[-1].image is None
    assert "gone.txt" not in chat.run("ls")
    assert chat.downloads == 0


def test_a_chat_keeps_the_files_of_both_workspaces(chat: RepoChat) -> None:
    """Check a selected and then a removed repository: no file crosses over, and none is lost."""
    chat.runner.set_workspace(None)
    chat.run("echo x > notes.txt")
    chat.select("dev")

    result = chat.run("ls . repo && echo y > repo/new.txt")

    assert "notes.txt" not in result
    assert "come back when the user removes the selected repository" in result
    chat.runner.set_workspace(None)
    result = chat.run("ls")
    assert "notes.txt" in result
    assert "repo\n" not in result
    assert "The edits in acme/shop are saved" in result
    chat.select("dev")
    assert "new.txt" in chat.run("ls repo")


def test_a_failed_save_without_a_repository_names_a_repair_that_works(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the box stays open, that the agent reads the limit, and that a removed file repairs it."""
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_FILE_BYTES", 10)
    chat.runner.set_workspace(None)

    result = chat.run("echo 'more than ten bytes' > big.txt; echo node_modules > .gitignore")

    assert "Remove large files." in result
    assert ".gitignore" not in result
    chat.advance(IDLE_CLOSE_SECONDS)
    assert len(chat.open_boxes) == 1
    chat.select("dev")
    assert "after the user removes the selected repository" in chat.run("true")
    chat.runner.set_workspace(None)
    assert "file changes are not saved" not in chat.run("rm big.txt .gitignore; echo ok > small.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    assert chat.open_boxes == []
    assert "ok" in chat.run("cat small.txt")


@pytest.mark.parametrize("kind", ["no storage", "setup"])
def test_a_sandbox_without_saved_files_waits_longer(chat: RepoChat, kind: str) -> None:
    """Check that the setup chat, and a server without storage, still work as before."""
    chat.runner = chat.open_runner(storage=kind == "setup")
    if kind == "setup":
        chat.runner.set_repo(None, None)
    else:
        chat.runner.set_workspace(None)
    chat.run("echo x > made.txt")

    chat.advance(attachment_sandbox.PLAIN_IDLE_CLOSE_SECONDS - 1)
    assert len(chat.open_boxes) == 1
    chat.advance(1)

    assert chat.open_boxes == []
    assert chat.snapshots.events == []
    assert sum(chat.charges) == box_cents(attachment_sandbox.PLAIN_IDLE_CLOSE_SECONDS)
    assert "files that earlier commands made are not" in chat.run("true")


def test_a_repository_above_the_size_cap_opens_no_sandbox(chat: RepoChat) -> None:
    """Check the clear error, that there is no partial copy, and that the user pays for nothing."""
    chat.too_large = True

    results = [chat.run("ls repo") for _ in range(2)]

    assert all("too large for the chat workspace" in result and "did not run" in result for result in results)
    assert chat.boxes == []
    assert chat.downloads == 1
    assert chat.runner.take_charge_cents() == 0


def test_an_idle_sandbox_closes_after_five_minutes_and_comes_back_from_its_image(chat: RepoChat) -> None:
    """Check the limit, that only the time until then is charged, and a return with every file and no download."""
    assert IDLE_CLOSE_SECONDS == 300
    chat.run(EDIT)
    before = _files(chat)

    chat.advance(IDLE_CLOSE_SECONDS - 1)
    assert len(chat.open_boxes) == 1
    chat.advance(1)

    assert chat.open_boxes == []
    assert sum(chat.charges) == box_cents(IDLE_CLOSE_SECONDS)
    assert open_holds(chat.engine) == 0
    chat.advance(3600)
    assert sum(chat.charges) == box_cents(IDLE_CLOSE_SECONDS)
    assert chat.runner.take_charge_cents() == box_cents(IDLE_CLOSE_SECONDS)
    assert chat.runner.take_charge_cents() == 0
    result = chat.run("cat repo/app.py")
    assert "print('new')" in result
    assert "ote:" not in result
    assert chat.boxes[1].image is not None
    assert _files(chat) == before
    assert chat.downloads == 1


def test_an_idle_close_that_cannot_start_a_thread_still_keeps_the_image(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the closing thread takes the image itself, and that the chat pays only until then."""
    chat.run(EDIT)
    before = _files(chat)
    failed = no_thread(monkeypatch, "chat-box-work")

    chat.advance(IDLE_CLOSE_SECONDS)

    assert failed
    assert chat.snapshots.events == ["take"]
    assert chat.open_boxes == []
    assert open_holds(chat.engine) == 0
    assert sum(chat.charges) == box_cents(IDLE_CLOSE_SECONDS)
    chat.run("true")
    assert chat.boxes[1].image is not None
    assert _files(chat) == before


def test_a_command_starts_the_idle_time_again(chat: RepoChat) -> None:
    """Check that five minutes count from the last command, not from the start."""
    chat.run("true")
    chat.advance(200)
    chat.run("true")
    chat.advance(200)
    assert len(chat.open_boxes) == 1
    chat.advance(100)
    assert chat.open_boxes == []


def test_a_gone_image_restores_the_saved_files(chat: RepoChat) -> None:
    """Check that an expired image only costs time."""
    chat.run(EDIT)
    before = _files(chat)
    chat.advance(IDLE_CLOSE_SECONDS)
    [image] = chat.snapshots.root.glob("snap-*")
    chat.snapshots.drop({"id": image.name})

    result = chat.run("cat repo/app.py")

    assert "print('new')" in result
    assert "rror" not in result
    assert _files(chat) == before
    assert len(chat.open_boxes) == 1
    assert chat.downloads == 2


def test_an_outage_of_the_provider_keeps_the_image(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that one failed start does not lose what the user installed, which only the image holds."""
    chat.run("echo x > ../tool.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    [image] = chat.snapshots.root.glob("snap-*")
    with monkeypatch.context() as outage:
        busy = SandboxApiError(httpx.Response(503), "busy")  # ty: ignore[invalid-argument-type]
        outage.setattr(ShellBox, "start", Mock(side_effect=busy))
        failed = chat.run("cat ../tool.txt")

    assert "rror" in failed
    assert image.is_dir()
    assert "x" in chat.run("cat ../tool.txt").splitlines()
    assert chat.boxes[-1].image == image


def test_no_image_still_closes_the_sandbox(chat: RepoChat) -> None:
    """Check that a provider that makes no image does not keep the user paying."""
    chat.snapshots.fails = True
    chat.run("echo x > repo/new.txt")

    chat.advance(IDLE_CLOSE_SECONDS)

    assert chat.open_boxes == []
    assert "x" in chat.run("cat repo/new.txt")


def test_the_files_are_saved_before_the_sandbox_closes(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the order, and that a file from a finished background process is in the saved state too."""
    chat.run("true")
    save = WorkspaceStore.save

    def recorded(store: WorkspaceStore, *args: Any) -> Any:
        """Record the save.

        Args:
            store: The store.
            *args: The save's arguments.

        Returns:
            The saved state.
        """
        saved = save(store, *args)
        chat.snapshots.events.append("save")
        return saved

    monkeypatch.setattr(WorkspaceStore, "save", recorded)
    (chat.boxes[0].root / "repo/late.txt").write_text("late\n")
    chat.snapshots.fails = True

    chat.advance(IDLE_CLOSE_SECONDS)

    assert chat.snapshots.events == ["save", "take"]
    assert "late" in chat.run("cat repo/late.txt")


def test_a_failed_save_keeps_the_idle_sandbox_and_tells_the_agent(chat: RepoChat) -> None:
    """Check that no unsaved file is closed away, and that the close follows when the storage is back."""
    chat.run("true")
    (chat.boxes[0].root / "repo/late.txt").write_text("late\n")
    chat.objects.down = True

    chat.advance(IDLE_CLOSE_SECONDS + 120)

    assert len(chat.open_boxes) == 1
    assert "idle sandbox stays open and costs wallet credit" in chat.run("true")
    chat.objects.down = False
    chat.advance(IDLE_CLOSE_SECONDS + 120)
    assert chat.open_boxes == []
    assert "late" in chat.run("cat repo/late.txt")


def test_a_running_command_keeps_the_sandbox_open(chat: RepoChat) -> None:
    """Check that the close waits for the command and then for five idle minutes."""
    chat.runner.exec_command(
        "until [ ! -d repo ] || [ -e go ]; do sleep 0.02; done; echo x > repo/new.txt", None, 250, variables=True
    )

    chat.advance(IDLE_CLOSE_SECONDS * 2)
    assert len(chat.open_boxes) == 1

    (chat.boxes[0].root / "go").touch()
    _wait(lambda: not chat.runner._calls)
    chat.advance(IDLE_CLOSE_SECONDS - 1)
    assert len(chat.open_boxes) == 1
    chat.advance(61)
    assert chat.open_boxes == []
    assert "x" in chat.run("cat repo/new.txt")


def test_a_background_process_keeps_the_sandbox_open(chat: RepoChat) -> None:
    """Check that a server which the agent started does not end after five minutes."""
    chat.run("true")
    chat.boxes[0].serves_after = "serve"
    chat.run("serve &")

    chat.advance(IDLE_CLOSE_SECONDS * 3)
    assert len(chat.open_boxes) == 1

    for process in chat.boxes[0].proc.iterdir():
        (process / "environ").unlink()
        process.rmdir()
    chat.advance(IDLE_CLOSE_SECONDS + 60)
    assert chat.open_boxes == []


def test_a_sandbox_near_its_end_is_replaced_with_its_files(chat: RepoChat) -> None:
    """Check that the provider's time limit is not visible to the agent."""
    chat.run("echo x > repo/new.txt")
    chat.now += chat.runner._reopen_after

    result = chat.run("cat repo/new.txt")

    assert "x" in result
    assert "ote:" not in result
    assert len(chat.boxes) == 2
    assert len(chat.open_boxes) == 1


def test_a_command_whose_save_thread_cannot_start_is_saved_at_the_next_read(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the result is only late: the next read saves the files and shows the same end."""
    chat.run("true")
    with monkeypatch.context() as patch:
        failed = no_thread(patch, "chat-sandbox-save")
        started = str(chat.runner.exec_command("echo x > repo/new.txt; echo done; exit 3", None, 250, variables=True))
        assert "Error" not in started
        session = re.search(r"session ID (\d+)", started)
        assert session is not None
        deadline = time.monotonic() + 10
        while not failed and time.monotonic() < deadline:
            time.sleep(0.01)
        ended = str(chat.runner.write_stdin(int(session[1])))
    assert "code 3" in ended
    assert "Error" not in ended

    chat.boxes[-1].lost = True
    assert "x\n" in chat.run("cat repo/new.txt")


def test_the_timer_saves_a_command_whose_save_thread_cannot_start(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a user who never comes back: the sandbox still saves the files and closes."""
    chat.run("true")
    with monkeypatch.context() as patch:
        failed = no_thread(patch, "chat-sandbox-save")
        chat.runner.exec_command("echo x > repo/new.txt", None, 250, variables=True)
        deadline = time.monotonic() + 10
        while not failed and time.monotonic() < deadline:
            time.sleep(0.01)
    assert failed
    assert chat.runner._late

    chat.advance(2 * IDLE_CLOSE_SECONDS)

    assert chat.open_boxes == []
    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "x\n" in chat.run("cat repo/new.txt")


def test_a_read_without_a_timer_does_not_wait_for_a_busy_sandbox(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that the output of a running command comes while another step uses the sandbox."""
    with monkeypatch.context() as patch:
        patch.setattr(FakeTimer, "start", _refuse)
        started = str(
            chat.runner.exec_command(
                "echo hi; while [ -d repo ] && [ ! -e go ]; do sleep 0.02; done", None, 250, variables=True
            )
        )
    session = re.search(r"session ID (\d+)", started)
    assert session is not None
    assert chat.runner._timer is None
    reads: list[str] = []
    read = threading.Thread(target=lambda: reads.append(str(chat.runner.write_stdin(int(session[1]), None, 250))))

    with chat.runner._box_lock:
        read.start()
        read.join(10)
        waited = read.is_alive()
    read.join(10)
    (chat.boxes[-1].root / "go").touch()

    assert not waited
    assert "session ID" in reads[0]
    # The command's own threads can stop the box, and that stop must not land in the next test.
    _wait(lambda: not chat.runner._calls)
    _wait(lambda: all(thread.name != "chat-sandbox-save" for thread in threading.enumerate()))


@pytest.mark.parametrize("workspace", ["a repository", "no saved files"])
def test_a_timer_that_cannot_start_starts_with_the_next_command(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, workspace: str
) -> None:
    """Check that the command works without the timer, and that the sandbox still closes when it is idle."""
    if workspace == "no saved files":
        chat.runner = chat.open_runner(storage=False)
        chat.runner.set_workspace(None)
    with monkeypatch.context() as patch:
        patch.setattr(FakeTimer, "start", _refuse)
        assert "hi" in chat.run("echo hi")
    assert chat.runner._timer is None

    chat.run("true")
    chat.advance(attachment_sandbox.PLAIN_IDLE_CLOSE_SECONDS)

    assert chat.open_boxes == []


def test_a_look_that_cannot_start_the_next_timer_looks_again_itself(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a sandbox closes when it is idle, also when no command comes and no timer starts."""
    chat.run("echo x > repo/new.txt")
    waits: list[float] = []

    def wait(seconds: float) -> None:
        """Move the clock in place of a sleep.

        Args:
            seconds: The time.
        """
        waits.append(seconds)
        chat.now += seconds

    monkeypatch.setattr(attachment_sandbox, "time", SimpleNamespace(sleep=wait, monotonic=time.monotonic))
    monkeypatch.setattr(FakeTimer, "start", _refuse)
    # The first look comes before the hold ends, so the sandbox is not idle yet.
    chat.now += 1
    chat.runner._on_timer()

    assert waits
    assert chat.open_boxes == []
    assert open_holds(chat.engine) == 0


@pytest.mark.parametrize("stop", ["a delete", "the end of the backend", "a newer sandbox"])
def test_a_stop_that_cannot_start_a_thread_still_stops_the_sandbox(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    """Check that the caller stops the sandbox itself."""
    chat.run("true")
    old = chat.boxes[-1]
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {"chat-1": chat.runner})
    if stop == "a delete":
        no_thread(monkeypatch, "chat-sandbox-stop")
        assert attachment_sandbox.stop_chat_runner("chat-1") is None
    elif stop == "the end of the backend":
        no_thread(monkeypatch, "chat-sandbox-exit")
        attachment_sandbox.close_all_chat_boxes()
    else:
        no_thread(monkeypatch, "chat-sandbox-drop")
        begin = DurableCopy.begin

        def superseded(copy: DurableCopy, command: str) -> str:
            """Let the first command find a newer sandbox.

            Args:
                copy: The saved copy.
                command: The command.

            Returns:
                The command's id.

            Raises:
                SupersededError: For the old sandbox.
            """
            if chat.boxes[-1] is old:
                raise SupersededError("A newer sandbox of this chat is open.")
            return begin(copy, command)

        monkeypatch.setattr(DurableCopy, "begin", superseded)
        assert "hi" in chat.run("echo hi")

    assert old.stopped


def test_a_failed_box_that_no_thread_drops_is_dropped_before_the_next_command(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a sandbox without saved files: the next command gets a new one."""
    chat.runner = chat.open_runner(storage=False)
    chat.runner.set_workspace(None)
    chat.run("true")
    old = chat.boxes[-1]
    failed = no_thread(monkeypatch, "chat-sandbox-drop")
    old.lost = True
    assert "failed in the workspace" in chat.run("true")
    assert failed

    assert "hi" in chat.run("echo hi")
    assert old.stopped


@pytest.mark.parametrize("drop_thread", ["cannot start", "runs late", "runs late, and no other starts"])
def test_a_command_right_after_a_failure_never_uses_the_failed_box(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, drop_thread: str
) -> None:
    """Hold the failed command just after its end shows, until the next command chose its sandbox."""
    chat.runner = chat.open_runner(storage=False)
    chat.runner.set_workspace(None)
    chat.run("true")
    old = chat.boxes[-1]
    late: list[threading.Thread] = []
    if drop_thread == "cannot start":
        no_thread(monkeypatch, "chat-sandbox-drop")
    else:
        start = threading.Thread.start

        def start_late(thread: threading.Thread) -> None:
            """Keep the first drop thread back, as a busy process can, and maybe start no second one.

            Args:
                thread: The thread.

            Raises:
                RuntimeError: For a second drop thread, when the process is at its thread limit.
            """
            if thread.name == "chat-sandbox-drop" and not late:
                late.append(thread)
            elif thread.name == "chat-sandbox-drop" and drop_thread != "runs late":
                raise RuntimeError("can't start new thread")
            else:
                start(thread)

        monkeypatch.setattr(threading.Thread, "start", start_late)
    old.lost = True
    chat.now += 60
    ended, chose = threading.Event(), threading.Event()
    held: list[bool] = []
    finish = CommandSession.finish

    def finish_and_hold(session: CommandSession, exit_code: int) -> None:
        """Show the end of the failed command, and do nothing more until the next command chose its sandbox.

        Args:
            session: The command.
            exit_code: Its exit code.
        """
        finish(session, exit_code)
        if not ended.is_set():
            ended.set()
            held.append(chose.wait(10))

    def note(name: str) -> None:
        """Release the failed command at a step of the next command.

        Args:
            name: The runner's method for the step.
        """
        step = getattr(SandboxCommandRunner, name)

        def noted(*args: Any, **options: Any) -> Any:
            """Do the step.

            Args:
                *args: The step's arguments.
                **options: The step's options.

            Returns:
                What the step returns.
            """
            if ended.is_set():
                chose.set()
            return step(*args, **options)

        monkeypatch.setattr(SandboxCommandRunner, name, noted)

    monkeypatch.setattr(CommandSession, "finish", finish_and_hold)
    # The next command sends its text to a box, stops the old box, or opens a new one.
    for name in ("_launch", "_stop", "_open_env"):
        note(name)

    assert "failed in the workspace" in chat.run("true")
    result = chat.run("echo hi")
    for thread in late:
        thread.run()

    assert held == [True]
    assert "hi" in result
    _wait(lambda: old.stopped)
    assert chat.open_boxes == [chat.boxes[-1]]
    assert len(chat.boxes) == 2
    # Only the new sandbox still holds money, and the user paid the old one once.
    _wait(lambda: open_holds(chat.engine) == 1)
    assert chat.charges == [box_cents(60)]


def test_a_late_failure_of_an_old_box_does_not_hide_the_failure_of_the_new_one(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End a command of a replaced sandbox after the new sandbox failed, while no drop thread runs yet."""
    chat.runner = chat.open_runner(storage=False)
    chat.runner.set_workspace(None)
    chat.run("true")
    first = chat.boxes[-1]
    fail_now, failed_late = threading.Event(), threading.Event()
    drops: list[threading.Thread] = []
    stops: list[ShellBox] = []
    settled: list[BoxHold] = []
    start, stop, end = threading.Thread.start, ShellBox.stop, BoxHold.end

    def start_late(thread: threading.Thread) -> None:
        """Keep each drop thread back, as a busy process can.

        Args:
            thread: The thread.
        """
        if thread.name != "chat-sandbox-drop":
            start(thread)
            return
        drops.append(thread)
        if fail_now.is_set():
            failed_late.set()

    async def count_stop(box: ShellBox) -> None:
        """Note the stop of a sandbox.

        Args:
            box: The sandbox.
        """
        stops.append(box)
        await stop(box)

    def count_end(hold: BoxHold, live_seconds: float) -> None:
        """Note the last settle of a sandbox.

        Args:
            hold: The sandbox's wallet hold.
            live_seconds: How long the sandbox lived.
        """
        settled.append(hold)
        end(hold, live_seconds)

    async def fail_late(*_: Any, **__: Any) -> Any:
        """Fail when the test says so.

        Raises:
            ConnectionError: Always.
        """
        await asyncio.to_thread(fail_now.wait, 10)
        raise ConnectionError("no such sandbox")

    monkeypatch.setattr(threading.Thread, "start", start_late)
    monkeypatch.setattr(ShellBox, "stop", count_stop)
    monkeypatch.setattr(BoxHold, "end", count_end)
    with monkeypatch.context() as slow:
        slow.setattr(first, "exec", fail_late)
        assert "session ID" in chat.runner.exec_command("true", None, 250, variables=True)
    first.lost = True
    assert "failed in the workspace" in chat.run("true")
    chat.run("true")
    second = chat.boxes[-1]
    second.lost = True
    assert "failed in the workspace" in chat.run("true")
    fail_now.set()
    assert failed_late.wait(10)

    assert "hi" in chat.run("echo hi")
    for thread in drops:
        thread.run()

    assert stops == [first, second]
    assert len(settled) == len(set(map(id, settled))) == 2
    assert chat.open_boxes == [chat.boxes[-1]]
    assert len(chat.boxes) == 3
    assert open_holds(chat.engine) == 1


def test_a_command_that_ended_with_its_box_is_not_called_unknown(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the next command as soon as the end shows: its new sandbox must not report the ended command again."""
    chat.runner.exec_command("until [ ! -d repo ] || [ -e go ]; do sleep 0.02; done", None, 250, variables=True)
    old = chat.boxes[-1]
    finish = CommandSession.finish
    results: list[str] = []

    def finish_and_run(session: CommandSession, exit_code: int) -> None:
        """Show the end of the first command, and run the next one before anything else.

        Args:
            session: The command.
            exit_code: Its exit code.
        """
        finish(session, exit_code)
        if not results:
            results.append("")
            results.append(chat.run("echo hi"))

    monkeypatch.setattr(CommandSession, "finish", finish_and_run)
    assert chat.runner._env is not None
    chat.runner._drop_box(chat.runner._env)
    (old.root / "go").touch()

    assert "hi" in results[1]
    assert "result is unknown" not in results[1]


def test_a_command_streams_its_output_when_no_timer_starts(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the live output of a command is only late, and that the result stays the same."""
    chat.run("true")
    monkeypatch.setattr(threading.Timer, "start", _refuse)
    events: list[dict[str, Any]] = []
    token = tool_stream.set(ToolOutputStream("call-1", events.append))
    try:
        result = chat.run("echo hi")
    finally:
        tool_stream.reset(token)

    assert "code 0" in result
    assert "hi" in result
    assert "".join(event["data"]["chunk"] for event in events) == "hi\n"


def test_live_output_goes_on_after_one_timer_cannot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the next output starts a new timer, with no flush in between."""
    events: list[dict[str, Any]] = []
    stream = ToolOutputStream("call-1", events.append)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Timer, "start", _refuse)
        stream.write("one ")
    assert events == []

    stream.write("two")
    deadline = time.monotonic() + 10
    while not events and time.monotonic() < deadline:
        time.sleep(0.01)

    assert [event["data"]["chunk"] for event in events] == ["one two"]


def test_a_deleted_chat_opens_no_sandbox_again(chat: RepoChat) -> None:
    """Check that a turn which still runs cannot save or start anything for a chat that is gone."""
    chat.run("echo x > repo/new.txt")
    with Session(chat.engine) as session:
        session.delete(session.get(AgentConversationModel, "chat-1"))
        session.commit()
    chat.runner.close()

    assert "this chat was deleted" in chat.run("true")
    assert chat.open_boxes == []
    chat.advance(IDLE_CLOSE_SECONDS)
    assert chat.snapshots.events == []


def test_the_box_of_a_real_chat_is_held_in_its_owners_wallet(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the runner table gives each runner the wallet of the chat's owner."""
    monkeypatch.setattr(attachment_sandbox.settings, "local_mode", False)
    runner: Any = attachment_sandbox.chat_runner(chat.engine, "alice", "chat-idle")
    try:
        hold = runner._make_hold(600)
        hold.open()
        hold.end(100)
    finally:
        attachment_sandbox.stop_chat_runner("chat-idle", "alice")
    assert chat.charges == [box_cents(100, vcpus=8)]
