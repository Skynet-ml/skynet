"""Tests for the Mac app's per-chat terminal, with ``/bin/sh`` as the shell."""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import ntpath
import os
import queue
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from core.api.auth import get_authenticated_user
from core.api.routers import local_terminal
from core.api.routers.local_runtime import require_local_mode
from core.config import settings
from core.local import app_terminal, cli_accounts, shell_integration, terminal
from core.local.cli_login_folders import _ANSI
from core.platform_compat import IS_WINDOWS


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
    work = cli_accounts.add("codex-cli").id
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
    work = cli_accounts.add("codex-cli").id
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
    work = cli_accounts.add("codex-cli").id
    if fault == "folder":
        cli_accounts.reorder("codex-cli", [work, cli_accounts.FIRST])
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


class _Phones(app_terminal.PhoneTerminals):
    """Phone terminals with a clock that the test moves, and a record of what the owner hears."""

    def __init__(self) -> None:
        """Start at a time that is not zero."""
        self.now = 1000.0
        super().__init__(lambda: self.now)
        self.signals: list[tuple[str, str]] = []
        self.ends: list[app_terminal.PhoneTerminalInfo] = []
        self.on_output = lambda phone, terminal: self.signals.append((phone, terminal))
        self.on_end = self.ends.append
        self.allowed = {"phone-1", "phone-2", "phone-3"}
        self.is_allowed = lambda phone: phone in self.allowed

    def shell(self, terminal_id: str) -> app_terminal.PhoneTerminal:
        """Return the shell itself.

        Args:
            terminal_id: The terminal.

        Returns:
            The shell.
        """
        return self._table[terminal_id]

    def type(self, phone: str, terminal_id: str, data: str) -> None:
        """Type into the shell that runs now, as a phone with a new view does.

        Args:
            phone: The phone.
            terminal_id: The terminal.
            data: The keys.
        """
        found = self._table.get(terminal_id)
        self.input(phone, terminal_id, found.shell_id if found else "none", data)

    def text(self, phone: str, terminal_id: str) -> str:
        """Return the output that is kept, without a count against the rate limit.

        Args:
            phone: The phone.
            terminal_id: The terminal.

        Returns:
            The output.
        """
        assert self.shell(terminal_id).phone_id == phone
        return self.shell(terminal_id).output


@pytest.fixture
def phones(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Phones]:
    """Give phone terminals with ``/bin/sh`` in place of the app's own, and end them after the test.

    Args:
        monkeypatch: The patcher.

    Yields:
        The terminals.
    """
    monkeypatch.setenv("SHELL", "/bin/sh")
    # This shell never reads single keys, so each test would wait for its first input.
    monkeypatch.setattr(app_terminal, "_HOLD_SECONDS", 0.0, raising=False)
    found = _Phones()
    monkeypatch.setattr(app_terminal, "phone_terminals", found)
    yield found
    found.switch_off()


def _phone_error(code: str, action: Callable[[], object]) -> None:
    """Check that a phone request is refused with one code.

    Args:
        code: The code.
        action: The request.
    """
    with pytest.raises(app_terminal.PhoneTerminalError) as caught:
        action()
    assert caught.value.code == code


def test_a_phone_types_reads_and_resizes_in_its_folder(phones: _Phones, tmp_path: Path) -> None:
    """The shell starts in the given folder, and a read goes on from its position with no gap."""
    info = phones.open("phone-1", tmp_path, 91, 31)
    assert (info.folder, info.ended, info.locked) == (tmp_path, None, False)
    phones.type("phone-1", info.id, "pwd -P; stty size\r")
    assert _wait_until(lambda: "31 91" in phones.text("phone-1", info.id))
    assert str(tmp_path.resolve()) in phones.text("phone-1", info.id).replace("\r\n", "")
    assert ("phone-1", info.id) in phones.signals

    first = phones.read("phone-1", info.id)
    assert (first.skipped, first.retry_after, first.position) == (0, 0.0, len(first.data))
    phones.resize("phone-1", info.id, 70, 20)
    phones.type("phone-1", info.id, "stty size\r")
    assert _wait_until(lambda: "20 70" in phones.text("phone-1", info.id))
    more = phones.read("phone-1", info.id, first.position)
    assert more.skipped == 0
    assert "20 70" in more.data
    assert first.data not in more.data
    assert first.data not in repr(first)


_READ_RAW = """
import sys, termios, time, tty
time.sleep(1)
tty.setraw(0, termios.TCSANOW)
print("raw", flush=True)
got = b""
while not got.endswith(b"!"):
    got += sys.stdin.buffer.raw.read(65536)
print(len(got), got[:2], got[-9:], flush=True)
time.sleep(60)
"""


_OTHER_KEYS = """
flags = termios.tcgetattr(0)
tty.setraw(0, termios.TCSANOW)
flags[3] = (flags[3] | termios.ISIG) & ~(termios.ICANON | termios.ECHO)
flags[0] &= ~(termios.ICRNL | termios.IXON)
flags[6][termios.VINTR] = flags[6][termios.VQUIT] = b"\\x07"
flags[6][termios.VSUSP] = b"\\x00"
flags[6][termios.VMIN], flags[6][termios.VTIME] = 1, 0
termios.tcsetattr(0, termios.TCSANOW, flags)
"""


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows has no such limit")
def test_a_long_first_line_arrives_whole(phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the shell reads single keys, the kernel cuts a long line. So the first input waits for that.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(app_terminal, "launch", lambda *_a, **_k: ([sys.executable, "-c", _READ_RAW], {}, None))
    monkeypatch.setattr(app_terminal, "_HOLD_SECONDS", 30.0)
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "ab")
    for _ in range(6):
        phones.type("phone-1", info.id, "x" * 1000)
    phones.type("phone-1", info.id, "\r")
    phones.type("phone-1", info.id, "second")
    assert shell.waiting_input() == 6009
    assert _wait_until(lambda: "raw" in shell.output)
    assert _wait_until(lambda: shell.waiting_input() == 0)
    phones.type("phone-1", info.id, "z\x03!")
    assert _wait_until(lambda: "6012" in shell.output.partition("raw")[2])
    assert "6012 b'ab' b'secondz\\x03!'" in shell.output


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows has no such limit")
def test_only_the_first_input_waits(phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a short time, or after the shell read single keys one time, a program that reads lines gets each line.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(app_terminal, "_HOLD_SECONDS", 1.0)
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "stty -echo; cat\r")
    assert shell.waiting_input() > 0
    assert _wait_until(lambda: shell.waiting_input() == 0)
    time.sleep(0.5)
    # On a Mac, the kernel gives a program that reads lines nothing more after a line of 1,024 bytes.
    phones.type("phone-1", info.id, "y" * (1000 if sys.platform == "darwin" else 5000) + "\r")
    phones.type("phone-1", info.id, "sho''rt\r")
    assert _wait_until(lambda: "sho''rt" in shell.output)
    assert shell.waiting_input() == 0


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows has no such limit")
@pytest.mark.parametrize(("key", "shown"), [("\x03", "after"), ("\x04", "early")])
def test_a_control_key_does_not_wait_with_the_first_input(
    phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, shown: str
) -> None:
    """An interrupt drops what waits. The end of the input keeps its place after it.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        monkeypatch: The patcher.
        key: The key.
        shown: What the shell then prints.
    """
    monkeypatch.setattr(app_terminal, "_HOLD_SECONDS", 2.0)
    # The shell can read single keys as soon as it prints its prompt, and then no input waits.
    monkeypatch.setattr(app_terminal.PhoneTerminal, "reads_lines", lambda _: True)
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    phones.type("phone-1", info.id, "echo ear''ly\r")
    waits = shell.waiting_input()
    assert waits > 0
    phones.type("phone-1", info.id, key)
    assert shell.waiting_input() == 0
    if key == "\x03":
        phones.type("phone-1", info.id, "echo af''ter\r")
    assert _wait_until(lambda: f"{shown}\r\n" in shell.output)
    assert ("early\r\n" in shell.output) == (key == "\x04")


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows cannot drop its input")
@pytest.mark.parametrize("key", ["\x03", "\x1c"])
def test_an_interrupt_works_when_much_input_waits(phones: _Phones, tmp_path: Path, key: str) -> None:
    """The program reads nothing, so also the kernel is full. A wrong paste must not close the terminal for good.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        key: The key.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "echo re''ady; sleep 60\r")
    assert _wait_until(lambda: "ready" in shell.output)
    time.sleep(0.3)
    with pytest.raises(app_terminal.PhoneTerminalError):
        for _ in range(100):
            phones.type("phone-1", info.id, ("y" * 50 + "\r") * 300)
    # Only an interrupt alone passes the limit. The end of the input waits as each other key does.
    for text in ("\x04", key + "x" * 100):
        while shell.waiting_input() + len(text) <= app_terminal.PHONE_WAITING_BYTES:
            phones.type("phone-1", info.id, "y")
        _phone_error("busy", lambda text=text: phones.type("phone-1", info.id, text))
    phones.type("phone-1", info.id, key)
    assert shell.waiting_input() == 0
    time.sleep(0.5)
    phones.type("phone-1", info.id, "echo al''ive\r")
    assert _wait_until(lambda: "alive" in shell.output)


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows cannot drop its input")
@pytest.mark.parametrize("key", ["\x03", "\x1a", "\x1c"])
@pytest.mark.parametrize("signals", [False, True])
def test_a_program_without_signals_gets_each_key_in_order(
    phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, signals: bool
) -> None:
    """In an editor these are normal keys. They drop nothing, and they obey the limit.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        monkeypatch: The patcher.
        key: The key.
        signals: Whether the program keeps the signals on, but with other keys.
    """
    program = _READ_RAW.replace("time.sleep(1)", "").replace('got = b""', 'got = b""; time.sleep(2)')
    if signals:
        program = program.replace("tty.setraw(0, termios.TCSANOW)", _OTHER_KEYS)
    monkeypatch.setattr(app_terminal, "launch", lambda *_a, **_k: ([sys.executable, "-c", program], {}, None))
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: "raw" in shell.output)
    for _ in range(12):
        phones.type("phone-1", info.id, "x" * 16_000)
    assert shell.waiting_input() > 0
    phones.type("phone-1", info.id, key)
    monkeypatch.setattr(app_terminal, "PHONE_WAITING_BYTES", shell.waiting_input())
    _phone_error("busy", lambda: phones.type("phone-1", info.id, key))
    monkeypatch.undo()
    phones.type("phone-1", info.id, "!")
    assert _wait_until(lambda: "192002 b'xx'" in shell.output, 10)
    assert repr((key + "!").encode())[2:] in shell.output


@pytest.mark.skipif(IS_WINDOWS, reason="The console of Windows cannot drop its input")
def test_the_interrupt_key_of_the_terminal_drops_the_input(phones: _Phones, tmp_path: Path) -> None:
    """The person can choose another key for it."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "stty intr ^G; echo re''ady; sleep 60\r")
    assert _wait_until(lambda: "ready" in shell.output)
    time.sleep(0.3)
    with pytest.raises(app_terminal.PhoneTerminalError):
        for _ in range(100):
            phones.type("phone-1", info.id, ("y" * 50 + "\r") * 300)
    phones.type("phone-1", info.id, "\x07")
    assert shell.waiting_input() == 0
    time.sleep(0.5)
    phones.type("phone-1", info.id, "echo al''ive\r")
    assert _wait_until(lambda: "alive" in shell.output)


def test_a_phone_reaches_only_its_own_terminals(phones: _Phones, chat: str, tmp_path: Path) -> None:
    """Another phone's terminal, a desk shell and a missing one all give the same answer."""
    desk = app_terminal.ensure(chat)
    mine = phones.open("phone-1", tmp_path, 80, 24)
    for terminal_id in (mine.id, desk.id, chat, "gone"):
        _phone_error("not_found", lambda id=terminal_id: phones.read("phone-2", id))
        _phone_error("not_found", lambda id=terminal_id: phones.type("phone-2", id, "x"))
        _phone_error("not_found", lambda id=terminal_id: phones.resize("phone-2", id, 80, 24))
        _phone_error("not_found", lambda id=terminal_id: phones.unlock("phone-2", id))
        _phone_error("not_found", lambda id=terminal_id: phones.end("phone-2", id))
    assert phones.terminals("phone-2") == []
    assert [found.id for found in phones.terminals("phone-1")] == [mine.id]
    assert [found.id for found in phones.terminals()] == [mine.id]
    assert phones.shell(mine.id).status == desk.status == "running"


def test_no_function_for_chats_reaches_a_phone_terminal(phones: _Phones, tmp_path: Path) -> None:
    """The desk's and the agent's functions take a chat id, and no value of it names a phone's shell."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert not isinstance(shell, app_terminal.AppTerminal)
    try:
        for name in ("phone-1", info.id, f"phone-1#{info.id}"):
            assert app_terminal.get(name) is None
            app_terminal.end(name)
            app_terminal.close_tab(name, 0)
            app_terminal.close(name)
            app_terminal.close_drafts(name)
        assert app_terminal.adopt(info.id, "chat-1") == {}
        assert app_terminal.get("chat-1") is None
        assert shell.status == "running"
        assert info.id not in app_terminal._TERMINALS
    finally:
        app_terminal.close("chat-1")


def test_no_route_of_the_agent_or_the_desk_reaches_a_phone_terminal(
    phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each terminal route, called with the phone's ids as the chat, leaves the phone's shell alone.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        monkeypatch: The patcher.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    phones.type("phone-1", info.id, "echo pho''ne-secret\r")
    assert _wait_until(lambda: "phone-secret" in phones.text("phone-1", info.id))
    before = phones.text("phone-1", info.id)
    # The worst case: a user who owns a chat with this id.
    monkeypatch.setattr(local_terminal, "owns_chat", lambda *_: True)
    app = FastAPI()
    app.include_router(local_terminal.create_local_terminal_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: SimpleNamespace(username="phone-1")
    app.dependency_overrides[require_local_mode] = lambda: None
    values = {"chat_id": info.id, "draft": f"draft-{info.id}"}
    agent = {"conversation_id": info.id, "data": "echo from-agent\r", "command": "echo from-agent", "close": True}
    bodies = {
        "/agent/terminal/write": {**agent, "wait_seconds": 1},
        "/agent/terminal/read": {"conversation_id": info.id},
        "/agent/terminal/run": {**agent, "wait_seconds": 1},
        "/agent/terminal/stop": agent,
        "/local/terminal/{chat_id}/input": {"data": "echo from-desk\r"},
        "/local/terminal/{chat_id}/run": {"command": "echo from-desk"},
        "/local/terminal/{chat_id}/resize": {"cols": 33, "rows": 11},
    }
    called = set()
    try:
        with TestClient(app) as client:
            for route in [found for found in app.routes if "/terminal/" in getattr(found, "path", "")]:
                assert isinstance(route, APIRoute)
                (method,) = route.methods
                url = route.path.format(**values)
                body = {key: bodies[route.path][key] for key in bodies.get(route.path, {})}
                allowed = route.body_field.field_info.annotation if route.body_field else None
                if isinstance(allowed, type) and hasattr(allowed, "model_fields"):
                    body = {key: value for key, value in body.items() if key in allowed.model_fields}
                query = {"chat": "chat-1"} if url.endswith("/adopt") else {}
                reply = client.request(method, url, json=body or None, params=query)
                assert reply.status_code in (200, 404), (route.path, reply.text)
                assert "phone-secret" not in reply.text
                called.add(route.path)
        assert set(bodies) < called
    finally:
        app_terminal.close(info.id)
        app_terminal.close("chat-1")
    assert phones.text("phone-1", info.id) == before
    assert (phones.shell(info.id).columns, phones.shell(info.id).status) == (80, "running")


def test_two_phone_terminals_for_the_whole_computer(phones: _Phones, chat: str, tmp_path: Path) -> None:
    """The third is refused for each phone, and desk shells do not count."""
    app_terminal.ensure(chat)
    first = phones.open("phone-1", tmp_path, 80, 24)
    phones.open("phone-2", tmp_path, 80, 24)
    _phone_error("too_many", lambda: phones.open("phone-1", tmp_path, 80, 24))
    phones.end("phone-1", first.id)
    third = phones.open("phone-3", tmp_path, 80, 24)
    assert {found.id for found in phones.terminals()} >= {third.id}
    assert len(phones.terminals()) == 2


def test_input_has_a_limit_in_bytes(phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """16 KB pass, one byte more does not, also with Hebrew text."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    typed: list[str] = []
    monkeypatch.setattr(phones.shell(info.id), "write", typed.append)
    full = "ש" * (8 * 1024)
    phones.type("phone-1", info.id, full)
    _phone_error("input_too_large", lambda: phones.type("phone-1", info.id, full + "x"))
    _phone_error("bad_input", lambda: phones.type("phone-1", info.id, "\ud800"))
    assert typed == [full]


def test_input_that_no_program_reads_has_a_limit(phones: _Phones, tmp_path: Path) -> None:
    """The waiting keys do not fill the memory, and refused input does not keep the terminal open."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "stty raw -echo; echo re''ady; exec sleep 60\r")
    assert _wait_until(lambda: "ready" in shell.output)
    full = "x" * app_terminal.PHONE_INPUT_BYTES
    sent = 0
    with pytest.raises(app_terminal.PhoneTerminalError) as refused:
        for _ in range(100):
            phones.type("phone-1", info.id, full)
            sent += 1
    assert refused.value.code == "busy"
    assert 15 <= sent < 40
    assert len(shell.pending) <= app_terminal.PHONE_WAITING_BYTES
    phones.now += 299
    _phone_error("busy", lambda: phones.type("phone-1", info.id, full))
    phones.now += 1
    _phone_error("locked", lambda: phones.type("phone-1", info.id, "x"))


@pytest.mark.parametrize("size", [(1, 24), (80, 1), (501, 24), (80, 301), (-1, 24)])
def test_a_size_that_no_screen_has_is_refused(phones: _Phones, tmp_path: Path, size: tuple[int, int]) -> None:
    """The size also has the limits of the desk's route.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        size: The size.
    """
    _phone_error("bad_size", lambda: phones.open("phone-1", tmp_path, *size))
    info = phones.open("phone-1", tmp_path, 80, 24)
    _phone_error("bad_size", lambda: phones.resize("phone-1", info.id, *size))


def test_a_flood_is_skipped_with_a_count_and_the_last_output_arrives(phones: _Phones, tmp_path: Path) -> None:
    """The last 40,000 characters stay, and the count tells how much is gone."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    position = phones.read("phone-1", info.id).position
    shell.feed(b"x" * 100_000 + b"the end")

    out = phones.read("phone-1", info.id, position)

    assert len(out.data) == 40_000
    assert out.data.endswith("the end")
    assert out.skipped == 100_007 - 40_000
    assert out.position == position + 100_007
    assert phones.read("phone-1", info.id, out.position).skipped == 0
    # A new load after a reconnect, and a position of another terminal, give the same end.
    for since in (0, -5, 10**9):
        again = phones.read("phone-1", info.id, since)
        assert (again.data, again.position) == (out.data, out.position)
        assert again.skipped == out.position - 40_000


def test_input_for_an_older_shell_is_refused(phones: _Phones, tmp_path: Path) -> None:
    """The state and the output name the shell process, and the input must name the same one."""
    # The prompt can show the folder, and the folder of the test has "old" in its name.
    folder = tmp_path / "work"
    folder.mkdir()
    info = phones.open("phone-1", folder, 80, 24)
    assert phones.read("phone-1", info.id).terminal.shell_id == info.shell_id
    other = phones.open("phone-1", tmp_path, 80, 24)
    assert len({info.id, info.shell_id, other.id, other.shell_id}) == 4
    for shell_id in (other.shell_id, info.id, ""):
        _phone_error("other_shell", lambda old=shell_id: phones.input("phone-1", info.id, old, "echo ol''d\r"))
    phones.input("phone-1", info.id, info.shell_id, "echo ne''w\r")
    assert _wait_until(lambda: "new" in phones.text("phone-1", info.id))
    assert "old" not in phones.text("phone-1", info.id)


_QUERIES = [
    "\x1b[6n",
    "\x1b[?6n",
    "\x9b5n",
    "\x1b[?996n",
    "\x1b[c",
    "\x1b[0c",
    "\x1b[>c",
    "\x1b[=0c",
    "\x1bZ",
    "\x1b[?2026$p",
    "\x1b[4$p",
    "\x1b[>q",
    "\x1b[>0q",
    "\x1b[?u",
    "\x1b[14t",
    "\x1b[14;2t",
    "\x1b[18t",
    "\x1b[21t",
    "\x1b[x",
    "\x1b[1;1;1;1;1;1*y",
    "\x1b[1$w",
    "\x1b[?1;1;0S",
    "\x1bP$qm\x1b\\",
    "\x1bP+q544e\x1b\\",
    "\x90$qr\x9c",
    "\x1b]10;?\x07",
    "\x1b]11;?\x1b\\",
    "\x9d12;?\x9c",
    "\x1b]4;1;?;2;?\x07",
    "\x1b]52;c;?\x07",
    "\x1b]21;foreground=?\x07",
    "\x1b]1337;ReportCellSize\x07",
    "\x1b_Gi=1,a=q;AAAA\x1b\\",
    "\x1b_Ga=q;AAAA\x1b\\",
    "\x1b_Gi=1,a=T,f=100;AAAA\x1b\\",
    "\x1b_Ga=t,i=5,q=1;AAAA\x1b\\",
    "\x1b_GI=7;AAAA\x1b\\",
    "\x9fGa=p,i=5\x9c",
    "\x05",
    # Ended by the start of another sequence, and with a control character in it.
    "\x1b]10;?\x1b[0m",
    "\x1b[6\x00n",
]


@pytest.mark.parametrize("query", _QUERIES)
def test_a_replay_has_no_question_to_the_view(phones: _Phones, tmp_path: Path, query: str) -> None:
    """The view would type its answer into the shell. The program that asked got its answer long ago, or it ended.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        query: A sequence that a terminal answers.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(f"a{query}\x1b[31mb".encode())
    phones.now += 1

    live = phones.read("phone-1", info.id, since)
    again = phones.read("phone-1", info.id, since, replay=True)

    assert live.data == f"a{query}\x1b[31mb"
    text = again.data.replace("\x00", "")
    assert text in ("a\x1b[31mb", "a\x1b[0m\x1b[31mb")
    # The phone can still count the position from the length.
    assert (again.position, len(again.data)) == (live.position, len(live.data))


@pytest.mark.parametrize(
    "text",
    [
        "\x1b[1;31mred\x1b[0m",
        "\x1b[2 q\x1b[?25l\x1b[?1049h\x1b[22;0;0t\x1b[!p",
        "\x1b[>1u\x1b[<u\x1b[>4;1m\x1b[>4n",
        "\x1b]0;what is this?\x07",
        "\x1b]8;;https://x.test/?a=1\x1b\\link\x1b]8;;\x1b\\",
        "\x1b]11;#ffffff\x07\x1b]52;c;aGk=\x07",
        "\x1bPq#0;2;0;0;0\x1b\\",
        "\x1b_Ga=T,f=100;AAAA\x1b\\\x1b_Gi=1,q=2,a=T;AAAA\x1b\\\x1b_Gm=0;i=1\x1b\\",
        "[6n 5c ?u",
    ],
)
def test_a_replay_keeps_what_is_no_question(phones: _Phones, tmp_path: Path, text: str) -> None:
    """Colors, titles, links, images and modes stay.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        text: The output.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(text.encode())
    assert phones.read("phone-1", info.id, since, replay=True).data == text


def test_a_hostile_output_costs_little_time() -> None:
    """No output makes the search for questions, or for the end of a sequence, slow."""
    for text in ("\x1b[\x00", "\x1b[1;", "\x9d", "\x9d;?", "\x9fG", "\x9fa=", "\x90$q", "\x1b\x00", "\x1b[?6"):
        for full in (text * (40_000 // len(text)), text[:2] + text[-1] * 40_000):
            started = time.monotonic()
            app_terminal._Modes().advance(f"\x1bP{text[-1] * 40_000}\u00e9", to_end=True)
            app_terminal._Modes().advance(f"\x1bP{'1?' * 20_000}\u00e9", to_end=True)
            app_terminal._QUERY.sub("", full)
            app_terminal._Modes().advance(full, to_end=True)
            assert time.monotonic() - started < 1, repr(text)


def test_the_rest_of_a_replay_has_no_question(phones: _Phones, tmp_path: Path) -> None:
    """The rate limit cuts a replay, and a slow phone reads late. Only new output is live."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    phones.now += 1
    shell.sent = 256 * 1024 - 3
    shell.window = phones.now
    shell.feed(b"abcdef\x1b[6nold")
    first = phones.read("phone-1", info.id, since, replay=True)
    assert (first.data, first.retry_after > 0) == ("abc", True)
    shell.feed(b"\x1b[6nnew")
    phones.now += 1
    rest = phones.read("phone-1", info.id, first.position)
    assert rest.data.replace("\x00", "") == "defold\x1b[6nnew"
    # After a gap, nobody knows which program still waits.
    shell.feed(b"x" * 40_000 + b"\x1b[6nend")
    gap = phones.read("phone-1", info.id, rest.position)
    assert gap.skipped > 0
    assert gap.data.replace("\x00", "").endswith("xend")


@pytest.mark.parametrize(
    "sequence",
    [
        "\x1b[38;5;200m",
        "\x1b]0;a title\x07",
        "\x1b]8;;http://x\x1b\\",
        "\x1bPq#0\x1b\\",
        "\x1b(B",
        "\x9b31m",
        "\x1b]0;a\x1b[31m",
    ],
)
def test_old_output_never_ends_in_an_escape_sequence(phones: _Phones, tmp_path: Path, sequence: str) -> None:
    """The rate limit and a late write of the program can cut a replay anywhere. The next part has the whole sequence.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        sequence: The sequence at the cut.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    for cut in range(1, len(sequence)):
        since = phones.read("phone-1", info.id, 0).position
        phones.now += 1
        shell.feed(f"a{sequence[:cut]}".encode())
        part = phones.read("phone-1", info.id, since, replay=True)
        assert (part.data, part.position, part.retry_after) == ("a", since + 1, 0)
        assert phones.read("phone-1", info.id, part.position).data == ""
        shell.feed(f"{sequence[cut:]}b".encode())
        assert phones.read("phone-1", info.id, part.position).data == f"{sequence}b"

        since = phones.read("phone-1", info.id, 0).position
        phones.now += 1
        shell.window, shell.sent = phones.now, 256 * 1024 - 1 - len(sequence[:cut].encode())
        shell.feed(f"a{sequence}b".encode())
        part = phones.read("phone-1", info.id, since, replay=True)
        assert (part.data, part.position, part.retry_after > 0) == ("a", since + 1, True)
        phones.now += 1
        assert phones.read("phone-1", info.id, part.position).data == f"{sequence}b"


def test_a_long_sequence_reaches_a_live_phone(phones: _Phones, tmp_path: Path) -> None:
    """An image is longer than the output that is kept. The parts go on with each other."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    position = phones.read("phone-1", info.id).position
    image = "\x1bPq" + "#" * 100_000 + "\x1b\\"
    got = ""
    text = f"start {image}done"
    for at in range(0, len(text), 4096):
        shell.feed(text[at : at + 4096].encode())
        out = phones.read("phone-1", info.id, position)
        assert (out.skipped, out.modes) == (0, "")
        position = out.position
        got += out.data
    assert got == text


def test_a_gap_in_a_sequence_ends_the_sequence_of_the_view(phones: _Phones, tmp_path: Path) -> None:
    """The view has the first part. It must leave the sequence, and it never gets the rest as text."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(b"\x1b[?25l\x1bPq##")
    part = phones.read("phone-1", info.id, since)
    assert part.data.endswith("q##")
    shell.feed(b"#" * 50_000)
    shell.feed(b"##\x1b\\after")
    out = phones.read("phone-1", info.id, part.position)
    assert (out.data, out.modes, out.skipped) == ("after", "\x18\x1b[?25l", 50_004)


def test_a_replay_in_an_open_sequence_goes_on_with_it(phones: _Phones, tmp_path: Path) -> None:
    """The program did not end the image yet, and the view has its first part."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(b"start \x1bPq##")
    position = phones.read("phone-1", info.id, since).position
    for _ in range(2):
        shell.feed(b"#" * 100)
        out = phones.read("phone-1", info.id, position, replay=True)
        assert (out.data, out.position, out.skipped, out.modes) == ("#" * 100, position + 100, 0, "")
        position = out.position
    shell.feed(b"#\x1b\\after")
    assert phones.read("phone-1", info.id, position).data == "#\x1b\\after"


def test_a_replay_in_an_open_title_brings_all_of_it(phones: _Phones, tmp_path: Path) -> None:
    """The view goes on with the title, also at the rate limit."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(b"\x1b]0;")
    since = phones.read("phone-1", info.id, since).position
    phones.now += 1
    shell.feed(b"ab;cd;ef")
    shell.window, shell.sent = phones.now, 256 * 1024 - 5
    out = phones.read("phone-1", info.id, since, replay=True)
    assert (out.data, out.position) == ("ab;cd", since + 5)
    phones.now += 1
    assert phones.read("phone-1", info.id, out.position).data == ";ef"


@pytest.mark.parametrize(
    "start", ["\x1b_", "\x1b^", "\x1bX", "\x9f", "\x1bP", "\x1bP1;", "\x1bP1:2", "\x1bP<1 ", "\x90"]
)
def test_a_string_that_never_ends_does_not_stop_the_output(phones: _Phones, tmp_path: Path, start: str) -> None:
    """A view leaves it at the first letter that is not ASCII. So must the app, or a phone after a gap gets nothing.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        start: The start of the string.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(f"{start}\u00e9 seen\r\n".encode() + b"plain text\r\n" * 5_000)
    out = phones.read("phone-1", info.id, since)
    assert out.skipped > 0
    assert out.data.endswith("plain text\r\n")


@pytest.mark.parametrize("start", ["\x1bP1?", "\x1bP $1", "\x1bP<?", "\x1bP" + "1" * 300 + "?", "\x1bP1$r"])
def test_a_view_that_ignores_a_string_does_not_get_it_as_text(phones: _Phones, tmp_path: Path, start: str) -> None:
    """After a wrong start, a letter that is not ASCII does not end the string.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        start: The start of the string.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(f"{start}\u00e9".encode() + b"hidden\r\n" * 10_000)
    assert phones.read("phone-1", info.id, since).data == ""
    shell.feed(b"\x1b\\after")
    assert phones.read("phone-1", info.id, since).data == "after"


@pytest.mark.parametrize("opened", ["\x1b]0;", "\x1bP1$r", "\x1b[1"])
@pytest.mark.parametrize(("half", "rest"), [("\x1b[6", "n"), ("\x9b6", "n"), ("\x90$q", "m\x9c"), ("\x1b\x9b6", "n")])
def test_a_question_that_starts_in_an_open_sequence_stays_out(
    phones: _Phones, tmp_path: Path, opened: str, half: str, rest: str
) -> None:
    """It ends the open sequence of the view. Its old half must not wait there for the last character.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        opened: The sequence that the view has in part.
        half: The old half of the question.
        rest: The new half.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(opened.encode())
    since = phones.read("phone-1", info.id, since).position
    shell.feed(f"00{half}".encode())
    out = phones.read("phone-1", info.id, since, replay=True)
    assert (out.data, out.position) == ("00", since + 2)
    shell.feed(f"{rest} after".encode())
    late = phones.read("phone-1", info.id, out.position).data
    assert late.endswith(" after")
    assert half[-1] not in late


def test_a_terminal_that_keeps_its_input_has_no_interrupt_key(phones: _Phones, tmp_path: Path) -> None:
    """With ``stty noflsh`` the kernel keeps the input after a signal, and so does the app."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.type("phone-1", info.id, "stty noflsh; echo re''ady; sleep 60\r")
    assert _wait_until(lambda: "ready" in shell.output)
    assert shell.interrupt_keys() == b""


@pytest.mark.parametrize("since", [0, 1])
def test_a_gap_in_an_open_sequence_waits_for_its_end(phones: _Phones, tmp_path: Path, since: int) -> None:
    """Its start is gone. The follower goes on from the answer, and the view never gets the rest as text.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        since: The position of the phone.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    shell.feed(b"\x1b[?25l\x1bPq" + b"#" * 50_000)
    out = phones.read("phone-1", info.id, since, replay=True)
    assert out.data == ""
    shell.feed(b"##\x1b\\after")
    end = shell.dropped + len(shell.output)
    late = phones.read("phone-1", info.id, out.position)
    assert (late.data, late.modes, late.position) == ("after", "\x18\x1b[?25l", end)
    assert late.skipped == end - 5 - out.position


def test_a_replay_from_inside_a_question_does_not_end_it(phones: _Phones, tmp_path: Path) -> None:
    """The view has the start of the question, and the old rest would complete it."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(b"\x1b[6")
    part = phones.read("phone-1", info.id, since)
    assert part.data == "\x1b[6"
    shell.feed(b"nold")
    out = phones.read("phone-1", info.id, part.position, replay=True)
    assert (out.data, out.skipped, out.modes) == ("old", 1, "\x18")


def _gap(phones: _Phones, tmp_path: Path, *parts: str, tail: str = "end") -> app_terminal.PhoneOutput:
    """Write output, then so much more that the first part is gone, and read from before it.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        *parts: The output, one read of the shell for each part.
        tail: The last output.

    Returns:
        What the phone gets.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    for part in parts:
        shell.feed(part.encode())
    assert phones.read("phone-1", info.id, since).modes == ""
    shell.feed(b"x" * 40_000 + tail.encode())
    out = phones.read("phone-1", info.id, since)
    assert out.skipped > 0
    return out


@pytest.mark.parametrize(
    ("parts", "modes"),
    [
        (["plain"], ""),
        (["\x1b[?1049h\x1b[?25l"], "\x1b[?1049h\x1b[?25l"),
        (["\x1b[?1049h\x1b[?25l", "\x1b[?25h\x1b[?1049l"], "\x1b[?1047l\x1b[?25h"),
        (["\x1b[?47h"], "\x1b[?47h"),
        (["\x1b[?1;2004;1004h\x1b="], "\x1b[?1h\x1b[?1004h\x1b[?2004h\x1b="),
        (["\x1b=\x1b>"], "\x1b>"),
        (["\x1b[?1000h\x1b[?1003h\x1b[?1006h"], "\x1b[?1003h\x1b[?1006h"),
        (["\x1b[?1002h\x1b[?1002l"], "\x1b[?1000l\x1b[?1002l\x1b[?1003l"),
        (["\x1b[?7l\x1b[?6h"], "\x1b[?6h\x1b[?7l"),
        # Cut between two reads, at each place.
        (["\x1b", "[?25l"], "\x1b[?25l"),
        (["\x1b[", "?2", "5", "l"], "\x1b[?25l"),
        # The full reset and the soft reset.
        (["\x1b[?1049h\x1b[?2004h\x1b[?7l\x1b=\x1bc"], "\x1b[?1047l\x1b[?7h\x1b[?2004l\x1b>"),
        (["\x1b[?1049h\x1b[?25l\x1b[?1h\x1b[!p"], "\x1b[?1049h\x1b[?1l\x1b[?25h"),
        # Not modes: another meaning, a mode that is not in the list, and text in a title.
        (["\x1b[25l\x1b[?12h\x1b[?25$p\x1b]0;[?25l\x07\x1b]0;x[?25l\x1b\\"], ""),
        # A sequence that starts in another one ends it.
        (["\x1b[?2\x1b[?25l\x1b]0;t\x1b[?1h"], "\x1b[?1h\x1b[?25l"),
        (["\x1b[?25\x18l"], ""),
    ],
)
def test_a_gap_comes_with_the_modes_of_the_screen(
    phones: _Phones, tmp_path: Path, parts: list[str], modes: str
) -> None:
    """The phone missed the output that set them. Without a gap it gets none.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        parts: What a program wrote.
        modes: The control string.
    """
    # The end of an unfinished sequence of the phone's view comes first.
    out = _gap(phones, tmp_path, *parts)
    assert out.modes == "\x18" + modes
    assert out.data.endswith("xend")


def test_the_modes_are_those_at_the_start_of_the_data(phones: _Phones, tmp_path: Path) -> None:
    """What the data itself sets is not in the modes, and each new gap gives the state of that time."""
    out = _gap(phones, tmp_path, "\x1b[?1049h", tail="\x1b[?1049l\x1b[?25l")
    assert out.modes == "\x18\x1b[?1049h"
    assert out.data.endswith("\x1b[?1049l\x1b[?25l")
    assert phones.read("phone-1", out.terminal.id, out.position).modes == ""

    phones.shell(out.terminal.id).feed(b"y" * 90_000)
    later = phones.read("phone-1", out.terminal.id, out.position)
    assert later.modes == "\x18\x1b[?1047l\x1b[?25l"
    # A new load after a reconnect also starts after a gap.
    assert phones.read("phone-1", out.terminal.id).modes == later.modes


def test_the_modes_fit_in_one_kilobyte(phones: _Phones, tmp_path: Path) -> None:
    """All modes together, set and reset many times."""
    every = ["47", "1047", "1049", "25", "1", "2004", "1000", "1002", "1003", "1006", "1004", "7", "6"]
    text = "".join(f"\x1b[?{mode}{end}" for end in "hlhl" for mode in every) + "\x1b="
    assert len(_gap(phones, tmp_path, text).modes.encode()) < 1024


@pytest.mark.parametrize(
    "sequence",
    [
        "\x1b[38;5;200m",
        "\x1b[?25l",
        "\x1b]0;a long title\x07",
        "\x1b]8;;http://x\x1b\\",
        "\x1bPq#0\x1b\\",
        "\x1b(B",
        "\x9b31m",
    ],
)
def test_the_data_never_starts_in_an_escape_sequence(phones: _Phones, tmp_path: Path, sequence: str) -> None:
    """At each place of the cut, the data starts after the sequence, and the count is still right.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        sequence: The sequence at the cut.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    for cut in range(1, len(sequence)):
        since = shell.dropped + len(shell.output)
        shell.feed((sequence + "z" * (40_000 - len(sequence) + cut)).encode())
        out = phones.read("phone-1", info.id, since)
        phones.now += 1
        assert out.data == "z" * (40_000 - len(sequence) + cut)
        assert out.skipped == len(sequence)
        assert out.position == since + out.skipped + len(out.data)


def test_a_very_long_sequence_is_skipped_as_a_whole(phones: _Phones, tmp_path: Path) -> None:
    """The content of an image or of a clipboard text never shows as text, also when its end comes later."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    since = phones.read("phone-1", info.id).position
    shell.feed(b"\x1bP" + b"q" * 50_000)
    shell.feed(b"q" * 50_000)
    assert phones.read("phone-1", info.id, since).data == ""
    shell.feed(b"q\x1b")
    shell.feed(b"\\after")
    out = phones.read("phone-1", info.id, since)
    assert (out.data, out.skipped) == ("after", 2 + 100_000 + 3)


def test_output_has_a_limit_for_each_second(phones: _Phones, tmp_path: Path) -> None:
    """One second gives at most 256 KB of UTF-8, and the reader learns when to ask again."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(shell.output))
    position = phones.read("phone-1", info.id).position
    phones.now += 1
    sent = 0
    for _ in range(10):
        shell.feed(("\u20ac" * 40_000).encode())
        out = phones.read("phone-1", info.id, position)
        position = out.position
        sent += len(out.data.encode())
    assert 256 * 1024 - 3 < sent <= 256 * 1024
    assert out.data == ""
    assert 0 < out.retry_after <= 1

    phones.now += out.retry_after
    rest = phones.read("phone-1", info.id, position)
    assert rest.data == "\u20ac" * 40_000
    assert rest.skipped > 0
    assert rest.retry_after == 0


def test_new_output_gives_one_signal_until_the_next_read(phones: _Phones, tmp_path: Path) -> None:
    """Many small writes do not flood the owner, and an error of the owner does not stop the shell."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    assert _wait_until(lambda: bool(phones.signals))
    phones.signals.clear()
    shell.feed(b"a")
    shell.feed(b"b")
    assert phones.signals == []
    phones.read("phone-1", info.id)
    shell.feed(b"c")
    shell.feed(b"d")
    assert phones.signals == [("phone-1", info.id)]

    def broken(_phone: str, _terminal: str) -> None:
        """Fail as a closed connection does.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError

    phones.on_output = broken
    phones.read("phone-1", info.id)
    phones.type("phone-1", info.id, "echo go''es-on\r")
    assert _wait_until(lambda: "goes-on" in shell.output)


def test_input_after_five_quiet_minutes_needs_an_unlock(phones: _Phones, tmp_path: Path) -> None:
    """A read, a new size and an automatic reply of the view do not keep the terminal open."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    phones.now += 299
    phones.type("phone-1", info.id, "true\r")
    phones.now += 299
    phones.type("phone-1", info.id, "\x1b[12;40R")
    phones.read("phone-1", info.id)
    phones.resize("phone-1", info.id, 90, 24)
    phones.now += 1
    assert phones.terminals("phone-1")[0].locked
    for data in ("x", "\x1b[12;40R"):
        _phone_error("locked", lambda data=data: phones.type("phone-1", info.id, data))
    # ``terminal.follow`` is this read, and it needs only the device key.
    followed = phones.read("phone-1", info.id, 1)
    assert (followed.terminal.ended, followed.terminal.locked) == (None, True)
    _phone_error("locked", lambda: phones.type("phone-1", info.id, "x"))

    assert not phones.unlock("phone-1", info.id).locked
    # Ctrl+U takes the reply out of the line.
    phones.type("phone-1", info.id, "\x15echo ba''ck\r")
    assert _wait_until(lambda: "back" in phones.text("phone-1", info.id))


def test_a_terminal_ends_after_thirty_minutes_with_no_input(phones: _Phones, tmp_path: Path) -> None:
    """The sweep ends it, the phone still reads the reason, and later the terminal is gone."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    phones.now += 1799
    phones.sweep()
    assert shell.status == "running"
    phones.now += 1

    _phone_error("ended", lambda: phones.unlock("phone-1", info.id))

    assert shell.proc is not None
    assert shell.proc.wait(5) is not None
    assert phones.read("phone-1", info.id).terminal.ended == "idle"
    _phone_error("ended", lambda: phones.type("phone-1", info.id, "x"))
    phones.now += 300
    phones.sweep()
    _phone_error("not_found", lambda: phones.read("phone-1", info.id))


def test_an_unlock_is_not_input(phones: _Phones, tmp_path: Path) -> None:
    """The terminal ends 30 minutes after the last input, also when the phone unlocks it again and again."""
    info = phones.open("phone-1", tmp_path, 80, 24)
    for _ in range(5):
        phones.now += 350
        phones.unlock("phone-1", info.id)
    phones.now += 50
    phones.sweep()
    assert phones.read("phone-1", info.id).terminal.ended == "idle"


@pytest.mark.parametrize("way", ["switch_off", "remove_phone"])
def test_no_terminal_starts_after_the_permission_ends(
    phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """An ``open`` that is on its way when the person says no starts no shell."""

    def change_during_the_sweep() -> None:
        """Take the permission away after the caller of ``open`` checked it."""
        phones.allowed.clear()
        phones.switch_off() if way == "switch_off" else phones.remove_phone("phone-1")

    monkeypatch.setattr(phones, "sweep", change_during_the_sweep)
    _phone_error("not_allowed", lambda: phones.open("phone-1", tmp_path, 80, 24))
    assert phones.terminals() == []


def test_the_shared_table_starts_with_no_permission(tmp_path: Path) -> None:
    """Until the owner sets the check, no phone can open a terminal."""
    _phone_error("not_allowed", lambda: app_terminal.PhoneTerminals().open("phone-1", tmp_path, 80, 24))


def test_the_sweep_runs_by_itself(phones: _Phones, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody has to ask, and the thread stops when no terminal is left."""
    monkeypatch.setattr(app_terminal, "_PHONE_SWEEP_SECONDS", 0.05)
    info = phones.open("phone-1", tmp_path, 80, 24)
    phones.now += 1800
    assert _wait_until(lambda: [end.ended for end in phones.ends] == ["idle"])
    phones.now += 300
    assert _wait_until(lambda: not phones._sweeping)
    _phone_error("not_found", lambda: phones.read("phone-1", info.id))


@pytest.mark.parametrize(
    ("reason", "readable", "action"),
    [
        ("shell_ended", True, lambda phones, id: phones.type("phone-1", id, "echo by''e; exit 3\r")),
        ("ended_by_phone", True, lambda phones, id: phones.end("phone-1", id)),
        ("ended_by_desk", True, lambda phones, id: phones.end_from_desk(id)),
        ("phone_removed", False, lambda phones, id: phones.remove_phone("phone-1")),
        ("switched_off", False, lambda phones, id: phones.switch_off()),
        ("app_quit", False, lambda phones, id: app_terminal.close_all()),
    ],
)
def test_each_end_has_its_reason(
    phones: _Phones, tmp_path: Path, reason: str, readable: bool, action: Callable[[_Phones, str], None]
) -> None:
    """The owner hears of each end one time, and the shell is gone.

    Args:
        phones: The phone terminals.
        tmp_path: The start folder.
        reason: The reason.
        readable: Whether the phone can still read the last output.
        action: Ends the terminal.
    """
    info = phones.open("phone-1", tmp_path, 80, 24)
    shell = phones.shell(info.id)
    action(phones, info.id)
    assert _wait_until(lambda: bool(phones.ends))
    assert shell.proc is not None
    assert shell.proc.wait(5) is not None
    assert _wait_until(lambda: shell.status != "running")

    assert [(end.id, end.ended) for end in phones.ends] == [(info.id, reason)]
    assert phones.signals[-1] == ("phone-1", info.id)
    if readable:
        out = phones.read("phone-1", info.id)
        assert out.terminal.ended == reason
        phones.end("phone-1", info.id)
    else:
        _phone_error("not_found", lambda: phones.read("phone-1", info.id))
    if reason == "shell_ended":
        assert "bye" in out.data
        assert out.terminal.exit_code == 3
    if reason == "app_quit":
        _phone_error("app_quits", lambda: phones.open("phone-1", tmp_path, 80, 24))
        app_terminal.reopen()
        assert phones.open("phone-1", tmp_path, 80, 24).ended is None
    assert len(phones.ends) == 1


def test_a_removed_phone_does_not_end_the_terminal_of_another(phones: _Phones, tmp_path: Path) -> None:
    """Only the terminals of the removed phone end."""
    phones.open("phone-1", tmp_path, 80, 24)
    kept = phones.open("phone-2", tmp_path, 80, 24)
    phones.remove_phone("phone-1")
    assert [found.id for found in phones.terminals()] == [kept.id]


def test_a_shell_that_does_not_start_leaves_nothing(phones: _Phones, tmp_path: Path) -> None:
    """A folder that is gone gives a code, and the place stays free."""
    for _ in range(3):
        _phone_error("not_started", lambda: phones.open("phone-1", tmp_path / "gone", 80, 24))
    assert phones.terminals() == []


def test_no_log_has_the_input_or_the_output(phones: _Phones, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A password that the person types is in no log line and in no error, also when a call fails."""
    caplog.set_level(0)
    # In two parts, so that a line of this file in a traceback does not count.
    secret = "test-" + "password"
    info = phones.open("phone-1", tmp_path, 80, 24)

    def broken(_phone: str, _terminal: str) -> None:
        """Fail with the text of the output.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(secret)

    phones.on_output = broken
    phones.type("phone-1", info.id, f"echo {secret}\r")
    assert _wait_until(lambda: secret in phones.text("phone-1", info.id))
    phones.now += 300
    with pytest.raises(app_terminal.PhoneTerminalError) as locked:
        phones.type("phone-1", info.id, secret)
    with pytest.raises(app_terminal.PhoneTerminalError) as bad:
        phones.type("phone-1", info.id, secret + "\ud800")
    phones.end("phone-1", info.id)

    assert "was not reported" in caplog.text
    assert secret not in caplog.text
    for error in (locked.value, bad.value):
        assert secret not in "".join(traceback.format_exception(error, chain=True))
        assert error.__cause__ is None
    assert secret not in repr(phones.ends)


def test_the_clock_of_phone_terminals_also_runs_during_sleep() -> None:
    """The default clock is not ``time.monotonic``, which stops while a Mac or a Linux computer sleeps."""
    if sys.platform == "linux":
        assert abs(app_terminal._awake_or_asleep() - time.clock_gettime(time.CLOCK_BOOTTIME)) < 1
    assert app_terminal.phone_terminals.clock is app_terminal._awake_or_asleep


_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
_PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"


class _FakeWinptyError(Exception):
    """The error class of pywinpty, which is not an ``OSError``."""


class _FakePty:
    """The part of pywinpty's ``PTY`` that the terminal uses, with no real program."""

    pid = 4321
    can_start = True
    last: Any = None

    def __init__(self, columns: int, rows: int, backend: int) -> None:
        """Keep the size.

        Args:
            columns: The width.
            rows: The height.
            backend: The pywinpty backend.
        """
        self.size = (columns, rows)
        self.backend = backend
        self.written: list[str] = []
        self.output: queue.Queue[str | None] = queue.Queue()
        self.code: int | None = None
        type(self).last = self

    def spawn(self, program: str, cmdline: str | None, cwd: str, env: str) -> bool:
        """Record the start.

        Args:
            program: The program's path.
            cmdline: The arguments.
            cwd: The start folder.
            env: The environment block.

        Returns:
            ``True``.

        Raises:
            _FakeWinptyError: When the test wants a failed start.
        """
        if not self.can_start:
            raise _FakeWinptyError("not found")
        self.started = (program, cmdline, cwd, env)
        return True

    def read(self, blocking: bool) -> str:
        """Wait for output.

        Args:
            blocking: Always ``True`` here.

        Returns:
            The output.

        Raises:
            _FakeWinptyError: At the end of the output.
        """
        assert blocking
        text = self.output.get(timeout=10)
        if text is None:
            raise _FakeWinptyError("Standard out reached EOF")
        return text

    def write(self, keys: str) -> int:
        """Record keys.

        Args:
            keys: The keys.

        Returns:
            Their number.
        """
        self.written.append(keys)
        return len(keys)

    def set_size(self, columns: int, rows: int) -> None:
        """Record a new size.

        Args:
            columns: The width.
            rows: The height.
        """
        self.size = (columns, rows)

    def iseof(self) -> bool:
        """Return whether the output ended.

        Returns:
            ``False``; the end is an error in :meth:`read`.
        """
        return False

    def isalive(self) -> bool:
        """Return whether the program runs.

        Returns:
            ``True`` until :meth:`end`.
        """
        return self.code is None

    def get_exitstatus(self) -> int | None:
        """Return the exit code.

        Returns:
            The code, or ``None`` while the program runs.
        """
        return self.code

    def end(self, code: int) -> None:
        """End the program.

        Args:
            code: The exit code.
        """
        self.code = code
        self.output.put(None)


@pytest.fixture
def fake_windows(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Make the terminal modules run their Windows branch with a fake pywinpty.

    Args:
        monkeypatch: The patcher.

    Returns:
        The programs that exist; a test adds to it.
    """
    programs: set[str] = set()
    for module in (terminal, shell_integration, app_terminal):
        monkeypatch.setattr(module, "IS_WINDOWS", True)
    monkeypatch.setattr(terminal, "search_path", lambda: rf".;C:\Tools;{ntpath.dirname(_PWSH)}")
    monkeypatch.setattr(terminal.os.path, "isfile", lambda path: str(path) in programs)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setattr(_FakePty, "can_start", True)
    fake = SimpleNamespace(PTY=_FakePty, WinptyError=_FakeWinptyError, Backend=SimpleNamespace(ConPTY=0))
    monkeypatch.setattr(terminal, "winpty", fake)
    return programs


def _until(check: Callable[[], bool], seconds: float = 10.0) -> None:
    """Wait until a check holds.

    Args:
        check: The check.
        seconds: How long to wait.
    """
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_windows_shell_order(fake_windows: set[str]) -> None:
    """PowerShell 7 comes first, then Windows PowerShell by its full path, then ``cmd.exe``."""
    assert terminal.default_shell() == r"C:\Windows\System32\cmd.exe"
    fake_windows.add(_POWERSHELL)
    assert terminal.default_shell() == _POWERSHELL
    # A program in the current folder never counts.
    fake_windows.add(r".\pwsh.exe")
    assert terminal.default_shell() == _POWERSHELL
    fake_windows.add(_PWSH)
    assert terminal.default_shell() == _PWSH


@pytest.mark.usefixtures("fake_windows")
def test_windows_launch_sets_utf8_and_the_marks() -> None:
    """PowerShell gets one ``-Command`` with the hooks, and ``cmd.exe`` gets UTF-8 only."""
    argv, env, nonce = shell_integration.launch(_POWERSHELL, {"A": "b"})
    assert argv[:4] == [_POWERSHELL, "-NoLogo", "-NoExit", "-Command"]
    assert nonce is not None
    assert env == {"A": "b", "SKYNET_TERM_NONCE": nonce}
    assert "UTF8Encoding" in argv[4]
    assert not set('"\n') & set(argv[4])
    assert nonce not in argv[4]
    shell = r"C:\Windows\System32\cmd.exe"
    assert shell_integration.launch(shell, {"A": "b"}) == ([shell, "/k", "chcp 65001 >nul"], {"A": "b"}, None)


@pytest.mark.usefixtures("fake_windows")
def test_windows_env_has_the_system_variables_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shell gets the folders of Windows, one ``PATH``, and no other variable of the backend."""
    monkeypatch.setenv("APPDATA", r"C:\Users\u\AppData\Roaming")
    monkeypatch.setenv("COMPUTERNAME", "PC")
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", r"D:\Git\bin\bash.exe")
    monkeypatch.setenv("SKYNET_TEST_PRIVATE", "x")
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    env = terminal.shell_env({"Path": r"C:\Mine"})
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert env["APPDATA"] == r"C:\Users\u\AppData\Roaming"
    assert env["PATH"] == r"C:\Mine"
    assert "Path" not in env
    assert env["COMPUTERNAME"] == "PC"
    # A ``claude`` that the user types here needs Git Bash as much as the chat does.
    assert env["CLAUDE_CODE_GIT_BASH_PATH"] == r"D:\Git\bin\bash.exe"
    assert "PYTHONUTF8" not in env
    assert "SKYNET_TEST_PRIVATE" not in env


@pytest.mark.usefixtures("fake_windows")
def test_windows_session_sends_keys_size_and_output(tmp_path: Path) -> None:
    """A Windows session gives the pseudoconsole the command, the keys and the size, and records the end."""
    session = terminal.TerminalSession()
    ended = threading.Event()
    session.on_exit = ended.set
    session.start({"A": "b", "C": "d"}, cwd=tmp_path, argv=[r"C:\a b\x.exe", "one two", "three"])
    console = _FakePty.last
    assert console.started == (r"C:\a b\x.exe", '"one two" three', str(tmp_path), "A=b\0C=d\0")
    assert console.size == (terminal.COLUMNS, terminal.ROWS)
    session.write("ls\r")
    session.write("\x03")
    _until(lambda: console.written == ["ls\r", "\x03"])
    session.resize(120, 40)
    assert console.size == (120, 40)
    console.output.put("")
    console.output.put("שלום\r\n")
    _until(lambda: session.output == "שלום\r\n")
    assert session.status == "running"
    console.end(3)
    assert ended.wait(10)
    assert (session.status, session.exit_code) == ("failed", 3)
    # A late key or size change of a view does nothing.
    session.write("x")
    session.resize(80, 24)
    session.kill()
    assert console.written == ["ls\r", "\x03"]


@pytest.mark.usefixtures("fake_windows")
def test_windows_phone_terminal_uses_the_console(tmp_path: Path) -> None:
    """A phone's shell on Windows starts in the folder, takes keys and sizes, and reports its end.

    Args:
        tmp_path: The start folder.
    """
    phones = _Phones()
    info = phones.open("phone-1", tmp_path, 91, 31)
    console = _FakePty.last
    assert console.started[2] == str(tmp_path)
    assert console.size == (91, 31)
    phones.type("phone-1", info.id, "dir\r")
    _until(lambda: console.written == ["dir\r"])
    phones.resize("phone-1", info.id, 70, 20)
    assert console.size == (70, 20)
    # The program does not read: the console takes the first keys and holds the thread.
    reads = threading.Event()
    write = console.write
    console.write = lambda keys: (reads.wait(10), write(keys))
    full = "ש" * (app_terminal.PHONE_INPUT_BYTES // 2)
    for _ in range(app_terminal.PHONE_WAITING_BYTES // app_terminal.PHONE_INPUT_BYTES):
        phones.type("phone-1", info.id, full)
    # Nothing drops what waits here, so also an interrupt obeys the limit.
    for key in ("x", "\x03", "\x1a", "\x1c"):
        _phone_error("busy", lambda key=key: phones.type("phone-1", info.id, key))
    reads.set()
    _until(lambda: phones.shell(info.id).waiting_input() == 0)
    phones.type("phone-1", info.id, "x")
    console.output.put("שלום\r\n")
    _until(lambda: phones.text("phone-1", info.id) == "שלום\r\n")
    console.end(0)
    _until(lambda: [end.ended for end in phones.ends] == ["shell_ended"])
    assert phones.read("phone-1", info.id).data == "שלום\r\n"


@pytest.mark.usefixtures("fake_windows")
def test_windows_kill_ends_the_tree_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """``kill`` ends the shell with its children, and returns after the shell ended."""
    killed: list[int] = []

    def kill_tree(process: Any) -> None:
        """Record the kill and end the fake program.

        Args:
            process: The shell.
        """
        assert process.returncode is None
        killed.append(process.pid)
        _FakePty.last.end(1)

    monkeypatch.setattr(terminal, "kill_tree", kill_tree)
    session = terminal.TerminalSession()
    session.start({}, argv=["x.exe"])
    session.kill()
    session.kill()
    assert killed == [_FakePty.pid]
    assert session.proc is not None
    assert session.proc.returncode == 1


@pytest.mark.usefixtures("fake_windows")
def test_windows_start_fails_as_an_os_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A program that does not start, and a missing pywinpty, give the error that the callers handle."""
    monkeypatch.setattr(_FakePty, "can_start", False)
    with pytest.raises(OSError, match="not found"):
        terminal.TerminalSession().start({}, argv=["x.exe"])
    monkeypatch.setattr(terminal, "winpty", None)
    with pytest.raises(OSError, match="pywinpty"):
        terminal.TerminalSession().start({}, argv=["x.exe"])


@pytest.mark.usefixtures("fake_windows")
def test_windows_shell_without_marks_counts_as_busy() -> None:
    """The agent types only into a Windows shell whose marks show that it waits."""
    shell = app_terminal.AppTerminal()
    shell.start({}, argv=["cmd.exe"])
    assert shell.phase() == "running"
    shell.marks = shell_integration.MarkReader("0" * 32)
    assert shell.phase() == "starting"
    shell.feed(f"\x1b]6973;{'0' * 32};P;0\x07".encode())
    assert shell.phase() == "idle"
    _FakePty.last.end(0)
    _until(lambda: shell.phase() == "exited")


@contextlib.contextmanager
def _other_threads_run() -> Generator[None]:
    """Fail when the block stops the other threads for two seconds, as a call that keeps the GIL does."""
    stop = threading.Event()
    gaps = [0.0]

    def beat() -> None:
        """Measure the longest time in which this thread could not run."""
        last = time.monotonic()
        while not stop.wait(0.01):
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    heart = threading.Thread(target=beat, daemon=True)
    # A thread that keeps the GIL stops every Python check here, so a C thread ends a test that hangs.
    faulthandler.dump_traceback_later(120, exit=True)
    try:
        heart.start()
        yield
        # The console's last reference can go a moment after the end.
        time.sleep(2)
    finally:
        stop.set()
        heart.join(10)
        faulthandler.cancel_dump_traceback_later()
    assert max(gaps) < 2


def _deleted(file: Path) -> bool:
    """Try to delete a file. Windows refuses while a process holds it open.

    Args:
        file: The file.

    Returns:
        Whether no process holds it.
    """
    try:
        file.unlink()
    except PermissionError:
        return False
    return True


_windows = [pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]


class TestRealWindows:
    """The terminal with a real pseudoconsole and real shells."""

    pytestmark = _windows

    def test_powershell_runs_commands_and_shows_marks(self, chat: str, tmp_path: Path) -> None:
        """PowerShell takes input, shows Hebrew, sees a new size and reports exit codes.

        Args:
            chat: The chat id.
            tmp_path: Holds the script.
        """
        shell = app_terminal.ensure(chat)
        _until(lambda: shell.phase() == "idle", 60)
        script = tmp_path / "hebrew.py"
        script.write_text("import os\nprint('\\u05e9\\u05dc\\u05d5\\u05dd', os.get_terminal_size().columns)\n")
        shell.resize(133, 40)
        shell.write(f"& '{sys.executable}' '{script}'\r")
        _until(lambda: "שלום 133" in shell.output, 30)
        _until(lambda: shell.phase() == "idle", 30)
        assert shell.last_exit == 0
        commands = shell.commands
        shell.write("cmd /c exit 7\r")
        _until(lambda: shell.commands == commands + 1 and shell.phase() == "idle", 30)
        assert shell.last_exit == 7

    @pytest.mark.parametrize("name", ["powershell.exe", "cmd.exe"])
    def test_each_shell_of_windows_shows_hebrew(self, name: str) -> None:
        """Windows PowerShell and ``cmd.exe`` start and show Hebrew that the user types.

        Args:
            name: The shell.
        """
        system = ntpath.join(os.environ["SYSTEMROOT"], "System32")
        folder = system if name == "cmd.exe" else ntpath.join(system, "WindowsPowerShell", "v1.0")
        argv, env, _ = shell_integration.launch(ntpath.join(folder, name), terminal.shell_env())
        session = terminal.TerminalSession()
        session.start(env, argv=argv)
        try:
            _until(lambda: ">" in session.output, 60)
            session.write("echo שלום\r")
            _until(lambda: session.output.count("שלום") >= 2, 30)
            session.write("exit\r")
            _until(lambda: session.status != "running", 30)
            assert session.exit_code == 0
        finally:
            session.kill()

    def test_close_ends_the_shell_and_its_children(self, chat: str, tmp_path: Path) -> None:
        """Closing the tab ends a child, and the child of that child.

        Args:
            chat: The chat id.
            tmp_path: Holds the file that the inner child keeps open.
        """
        held, script = tmp_path / "held", tmp_path / "child.py"
        script.write_text(
            "import subprocess, sys, time\n"
            "if len(sys.argv) == 2: subprocess.run([sys.executable, __file__, sys.argv[1], 'inner'])\n"
            "file = open(sys.argv[1], 'w')\n"
            "print('held', 40 + 2, flush=True)\n"
            "time.sleep(300)\n"
        )
        shell = app_terminal.ensure(chat)
        _until(lambda: shell.phase() == "idle", 60)
        shell.write(f"& '{sys.executable}' '{script}' '{held}'\r")
        _until(lambda: "held 42" in shell.output, 30)
        assert not _deleted(held)
        app_terminal.close(chat)
        assert shell.proc is not None
        assert shell.proc.returncode is not None
        _until(lambda: _deleted(held), 30)

    def test_exit_with_a_background_child_does_not_hang(self, chat: str, tmp_path: Path) -> None:
        """A shell that ends by itself ends its console too, also when a child still runs in that console.

        Args:
            chat: The chat id.
            tmp_path: Holds the file that the child keeps open.
        """
        held, script = tmp_path / "held", tmp_path / "child.py"
        script.write_text(
            "import sys, time\nfile = open(sys.argv[1], 'w')\nprint('held', 40 + 2, flush=True)\ntime.sleep(300)\n"
        )
        shell = app_terminal.ensure(chat)
        _until(lambda: shell.phase() == "idle", 60)
        shell.write(f"Start-Process -NoNewWindow '{sys.executable}' -ArgumentList '\"{script}\" \"{held}\"'\r")
        _until(lambda: "held 42" in shell.output, 30)
        with _other_threads_run():
            assert not _deleted(held)
            begun = time.monotonic()
            shell.write("exit\r")
            _until(lambda: shell.status != "running", 30)
            app_terminal.close(chat)
            assert time.monotonic() - begun < 20
        assert shell.exit_code == 0
        _until(lambda: _deleted(held), 30)

    def test_a_program_that_is_not_there_is_an_os_error(self, tmp_path: Path) -> None:
        """A missing program gives the error that the callers handle.

        Args:
            tmp_path: An empty folder.
        """
        with pytest.raises(OSError):
            terminal.TerminalSession().start(terminal.shell_env(), argv=[str(tmp_path / "none.exe")])

    def test_close_during_endless_output_does_not_stop_the_backend(self, chat: str, tmp_path: Path) -> None:
        """Closing a tab whose program prints without stop ends soon, and the other threads keep running.

        Args:
            chat: The chat id.
            tmp_path: Holds the script.
        """
        script = tmp_path / "endless.py"
        script.write_text("print('go', 40 + 2, flush=True)\nwhile True: print('x' * 200)\n")
        shell = app_terminal.ensure(chat)
        _until(lambda: shell.phase() == "idle", 60)
        with _other_threads_run():
            shell.write(f"& '{sys.executable}' '{script}'\r")
            _until(lambda: "go 42" in shell.output, 30)
            time.sleep(1)
            begun = time.monotonic()
            app_terminal.close(chat)
            _until(lambda: shell.status != "running", 30)
            assert time.monotonic() - begun < 20

    def test_a_long_line_is_whole_after_a_resize(self, chat: str, tmp_path: Path) -> None:
        """A line longer than the terminal loses no text after the terminal gets narrow, then wide.

        Args:
            chat: The chat id.
            tmp_path: Holds the script.
        """
        script = tmp_path / "long.py"
        script.write_text("import sys\nprint(sys.argv[1] + ''.join(f'{n:03},' for n in range(60)))\n")
        shell = app_terminal.ensure(chat)
        _until(lambda: shell.phase() == "idle", 60)
        for columns in (60, 133):
            shell.resize(columns, 30)
            line = f"w{columns}:" + "".join(f"{n:03}," for n in range(60))
            shell.write(f"& '{sys.executable}' '{script}' 'w{columns}:'\r")
            _until(lambda line=line: line in re.sub(r"[\r\n]", "", _ANSI.sub("", shell.output)), 30)
            _until(lambda: shell.phase() == "idle", 30)
