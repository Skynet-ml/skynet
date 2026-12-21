"""Tests for the Mac app's per-chat terminal, with ``/bin/sh`` as the shell."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from core.local import app_terminal, terminal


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


def test_close_stops_the_shell(chat: str) -> None:
    """Close kills the process group and forgets the chat."""
    terminal = app_terminal.ensure(chat)
    proc = terminal.proc
    app_terminal.close(chat)
    assert app_terminal.get(chat) is None
    assert proc is not None
    assert proc.wait(5) is not None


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
