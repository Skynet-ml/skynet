"""Tests for the Mac app's per-chat terminal, with ``/bin/sh`` as the shell."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from core.config import settings
from core.local import app_terminal, cli_accounts, terminal


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Give a chat id whose shell is ``/bin/sh``, and stop the shell after the test.

    Args:
        monkeypatch: The patcher.

    Yields:
        The chat id.
    """
    monkeypatch.setenv("SHELL", "/bin/sh")
    yield "chat-1"
    app_terminal.close("chat-1")


async def test_agent_and_user_share_one_shell(chat: str) -> None:
    """A write reaches the same shell the view streams, and the screen text has no colors."""
    terminal = app_terminal.ensure(chat)
    assert app_terminal.ensure(chat) is terminal
    terminal.write("printf '\\033[31mred\\033[0m %s\\n' $((6*7))\r")
    await app_terminal.settle(terminal, 5.0)
    assert "red 42" in app_terminal.screen_text(terminal)
    data, offset = await terminal.wait_output(0, 0.0)
    assert "\x1b[31m" in data
    assert offset == len(data)
    later, same = await terminal.wait_output(offset, 0.0)
    assert (later, same) == ("", offset)


async def test_an_offset_from_an_older_shell_does_not_wait(chat: str) -> None:
    """A view that still has the ended shell's offset learns about the new shell at once."""
    terminal = app_terminal.ensure(chat)
    started = time.monotonic()
    await terminal.wait_output(1_000_000, 10.0)
    assert time.monotonic() - started < 2


async def test_ended_shell_starts_again_with_a_new_id(chat: str) -> None:
    """After ``exit``, the next ensure starts a new shell, so a view resets its offset."""
    terminal = app_terminal.ensure(chat)
    terminal.write("exit 4\r")
    for _ in range(100):
        if terminal.status != "running":
            break
        await asyncio.sleep(0.05)
    assert (terminal.status, terminal.exit_code) == ("failed", 4)
    again = app_terminal.ensure(chat)
    assert again.id != terminal.id
    assert again.status == "running"


async def test_a_new_shell_opens_on_the_chats_account(
    chat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``codex`` typed in the chat's terminal uses the account of the chat, not the default."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("codex-cli", "Work").id
    cli_accounts.remember("codex-cli", work, tmp_path / "chat")
    shell = app_terminal.ensure(chat, chat_folder=tmp_path / "chat")
    shell.write("stty cols 500; echo home=$CODEX_HOME.\r")
    await app_terminal.settle(shell, 5.0)
    assert f"home={cli_accounts.folder('codex-cli', work)}." in app_terminal.screen_text(shell).replace("\n", "")


async def test_a_drafts_shell_opens_on_the_picked_account(
    chat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A draft has no folder yet, so the pick comes with the request."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("codex-cli", "Work").id
    shell = app_terminal.ensure(chat, accounts={"codex-cli": work})
    shell.write("stty cols 500; echo home=$CODEX_HOME.\r")
    await app_terminal.settle(shell, 5.0)
    assert f"home={cli_accounts.folder('codex-cli', work)}." in app_terminal.screen_text(shell).replace("\n", "")


@pytest.mark.parametrize(("fault", "reason"), [("folder", "removed"), ("choice", "chat_unreadable")])
def test_no_shell_starts_on_an_account_that_cannot_be_used(
    chat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, reason: str
) -> None:
    """A shell with no folder variable would silently use the first account."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("codex-cli", "Work").id
    if fault == "folder":
        cli_accounts.update("codex-cli", work, default=True)
        cli_accounts.folder("codex-cli", work).rmdir()
    else:
        (tmp_path / cli_accounts.CHOICE_FILE).write_text("{")
    with pytest.raises(cli_accounts.AccountError, match=reason):
        app_terminal.ensure(chat, chat_folder=tmp_path)
    assert app_terminal.get(chat) is None


def test_close_stops_the_shell(chat: str) -> None:
    """Close kills the process group and forgets the chat."""
    terminal = app_terminal.ensure(chat)
    proc = terminal.proc
    app_terminal.close(chat)
    assert app_terminal.get(chat) is None
    assert proc is not None
    assert proc.wait(5) is not None


def test_a_deleted_chat_gets_no_new_shell(chat: str) -> None:
    """A request that checked the chat before its delete starts no shell, and a late adopt leaves none."""
    app_terminal.close(chat)
    for tab in (0, 1):
        with pytest.raises(OSError, match="deleted"):
            app_terminal.ensure(app_terminal.key(chat, tab))
    shell = app_terminal.ensure("draft-late", draft_owner="u")
    app_terminal.adopt("draft-late", chat)
    assert shell.status != "running"
    assert app_terminal.get(chat) is None


def test_close_stops_the_shells_of_every_tab(chat: str) -> None:
    """A deleted chat leaves no extra tab's shell behind, and a chat with a longer id keeps its own."""
    other = f"{chat}0"
    procs = [app_terminal.ensure(app_terminal.key(chat, tab)).proc for tab in (0, 1, 12)]
    kept = app_terminal.ensure(other)
    try:
        app_terminal.close(chat)
        assert all(app_terminal.get(app_terminal.key(chat, tab)) is None for tab in (0, 1, 12))
        assert all(proc is not None and proc.wait(5) is not None for proc in procs)
        assert kept.status == "running"
    finally:
        app_terminal.close(other)


def _wait_until(check: Callable[[], bool], wait: float = 5.0) -> bool:
    """Poll a check until it passes or the time runs out.

    Args:
        check: The check.
        wait: The longest wait, in seconds.

    Returns:
        Whether the check passed.
    """
    deadline = time.monotonic() + wait
    while not check():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def test_a_draft_no_client_uses_ends_and_is_forgotten(chat: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A draft whose chat is never saved ends with all its tabs; a call from its tab keeps it."""
    monkeypatch.setattr(app_terminal, "_DRAFT_IDLE_SECONDS", 0.6)
    saved = app_terminal.ensure(chat)
    draft = "draft-idle"
    shells = [app_terminal.ensure(app_terminal.key(draft, tab), draft_owner="u") for tab in (0, 1)]
    for _ in range(5):
        time.sleep(0.2)
        assert app_terminal.use_draft(draft, "u")
    assert [shell.status for shell in shells] == ["running", "running"]
    assert _wait_until(lambda: all(shell.status != "running" for shell in shells))
    assert app_terminal.get(draft) is None
    assert app_terminal._DRAFTS == {}
    assert saved.status == "running"


def test_every_end_of_a_draft_forgets_its_owner(chat: str) -> None:
    """Adopt, the last tab's close and a full close each drop the owner entry; one closed tab of two does not."""
    app_terminal.ensure("draft-a", draft_owner="u")
    app_terminal.adopt("draft-a", chat)
    assert app_terminal._DRAFTS == {}
    for tab in (0, 1):
        app_terminal.ensure(app_terminal.key("draft-b", tab), draft_owner="u")
    app_terminal.close_tab("draft-b", 1)
    assert list(app_terminal._DRAFTS) == ["draft-b"]
    app_terminal.close_tab("draft-b", 0)
    assert app_terminal._DRAFTS == {}
    app_terminal.ensure("draft-c", draft_owner="u")
    app_terminal.close("draft-c")
    assert app_terminal._DRAFTS == {}


def test_close_drafts_ends_only_the_owners_drafts(chat: str) -> None:
    """A deleted account's draft shells end; another account's draft and a saved chat run on."""
    saved = app_terminal.ensure(chat)
    mine = [app_terminal.ensure(key, draft_owner="u") for key in ("draft-1", "draft-1#1", "draft-2")]
    other = app_terminal.ensure("draft-3", draft_owner="other")
    try:
        app_terminal.close_drafts("u")
        assert all(shell.proc is not None and shell.proc.wait(5) is not None for shell in mine)
        assert list(app_terminal._DRAFTS) == ["draft-3"]
        assert (saved.status, other.status) == ("running", "running")
    finally:
        app_terminal.close("draft-3")


def test_only_the_owner_starts_a_shell_in_a_draft(chat: str) -> None:
    """The owner check and the start share one lock, so a second user never gets the first one's shell."""
    app_terminal.ensure("draft-own", draft_owner="u")
    try:
        with pytest.raises(PermissionError):
            app_terminal.ensure("draft-own", draft_owner="other")
        assert not app_terminal.use_draft("draft-own", "other")
        assert not app_terminal.use_draft("draft-own#1", "other")
    finally:
        app_terminal.close("draft-own")


async def test_close_kills_a_job_that_ignores_the_hangup(chat: str, tmp_path: Path) -> None:
    """A job in its own process group that ignores SIGHUP still ends when the tab closes."""
    pid_file = tmp_path / "pid"
    terminal = app_terminal.ensure(chat)
    terminal.write(f"sh -c 'trap \"\" HUP; echo $$ > {pid_file}; exec sleep 300'\r")
    deadline = time.monotonic() + 5.0
    while not pid_file.exists() or not pid_file.read_text().strip():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    await asyncio.to_thread(app_terminal.close, chat)
    deadline = time.monotonic() + 5.0
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        if time.monotonic() > deadline:
            os.kill(pid, 9)
            pytest.fail("the job outlived the closed tab")
        await asyncio.sleep(0.05)


async def test_write_to_a_shell_that_does_not_read_returns_at_once(tmp_path: Path) -> None:
    """A full pty keeps the rest of a long write, and the command reads it all later."""
    out = tmp_path / "lines"
    session = terminal.TerminalSession()
    session.start(terminal.shell_env(), argv=["/bin/sh", "-c", f"stty -echo; sleep 2; head -n 400 > {out}"])
    try:
        await asyncio.sleep(0.3)
        began = time.monotonic()
        session.write(("x" * 19 + "\r") * 400)
        assert time.monotonic() - began < 0.5
        deadline = time.monotonic() + 10.0
        while session.status == "running":
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
        assert out.read_text().count("x" * 19 + "\n") == 400
    finally:
        await asyncio.to_thread(session.kill)


def test_adopt_moves_draft_shells_to_the_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new chat's draft shells keep running under the chat's id after its first message."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    draft = "draft-1234"
    try:
        first = app_terminal.ensure(draft)
        second = app_terminal.ensure(app_terminal.key(draft, 2))
        app_terminal.adopt(draft, "chat-9")
        assert app_terminal.get(draft) is None
        assert app_terminal.get("chat-9") is first
        assert app_terminal.get(app_terminal.key("chat-9", 2)) is second
    finally:
        for chat in ("chat-9", draft):
            app_terminal.close(chat)


def test_adopt_keeps_both_shells_when_the_agent_opened_the_chats_shell_first(chat: str) -> None:
    """The draft's shell gets a number that neither the chat nor another draft tab uses."""
    agents = app_terminal.ensure(chat, "agent")
    first, second = (app_terminal.ensure(app_terminal.key("draft-both", tab)) for tab in (0, 1))
    assert app_terminal.adopt("draft-both", chat) == {0: 2}
    assert app_terminal.get(chat) is agents
    assert app_terminal.get(app_terminal.key(chat, 1)) is second
    assert app_terminal.get(app_terminal.key(chat, 2)) is first
    assert {shell.status for shell in (agents, first, second)} == {"running"}


def test_close_all_ends_every_tab_and_refuses_new_shells(chat: str) -> None:
    """The backend's exit ends extra and draft tabs too, and a late call starts no shell until a new start."""
    keys = [chat, app_terminal.key(chat, 3), "draft-exit", "draft-exit#1"]
    shells = [app_terminal.ensure(k, draft_owner="u" if k.startswith("draft") else None) for k in keys]
    app_terminal.close_all()
    assert all(shell.proc is not None and shell.proc.poll() is not None for shell in shells)
    assert app_terminal._DRAFTS == {}
    with pytest.raises(OSError, match="stops"):
        app_terminal.ensure(chat, "agent")
    assert app_terminal.get(chat) is None
    app_terminal.reopen()
    assert app_terminal.ensure(chat).status == "running"


def test_kill_returns_only_after_a_shell_that_ignores_the_hangup_ended() -> None:
    """The backend exits right after ``kill``, so the forced stop also waits for the shell's end."""
    shell = terminal.TerminalSession()
    shell.start(terminal.shell_env(), argv=["/bin/sh", "-c", "trap '' HUP; echo ready; while :; do sleep 0.1; done"])
    deadline = time.monotonic() + 10
    while "ready" not in shell.output and time.monotonic() < deadline:
        time.sleep(0.02)
    shell.kill()
    assert shell.proc is not None
    assert shell.proc.returncode is not None


def test_a_second_close_all_waits_for_the_first(chat: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lifespan's close waits for the shells that the stop signal's close still ends."""
    app_terminal.ensure(chat)
    ended = threading.Event()
    kill = app_terminal.AppTerminal.kill

    def slow(terminal: app_terminal.AppTerminal) -> None:
        """End the shell late.

        Args:
            terminal: The shell.
        """
        time.sleep(0.5)
        kill(terminal)
        ended.set()

    monkeypatch.setattr(app_terminal.AppTerminal, "kill", slow)
    first = threading.Thread(target=app_terminal.close_all)
    first.start()
    while app_terminal.get(chat) is not None:
        time.sleep(0.01)
    app_terminal.close_all()
    assert ended.is_set()
    first.join()
