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
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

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


def test_a_clear_drops_the_old_output_and_keeps_the_place_of_a_view() -> None:
    """A new view starts empty, and an open view gets only what came after the clear."""
    session = app_terminal.AppTerminal()
    session.feed(b"old")
    _, place = session.read(0)
    session.clear()
    assert session.read(0) == ("", place)
    session.feed(b"new")
    assert session.read(place)[0] == "new"
    assert session.read(0)[0] == "new"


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
