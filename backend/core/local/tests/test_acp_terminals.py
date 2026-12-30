"""Tests for the commands that an ACP agent runs through its client."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from core.local.chat_providers import acp_terminals
from core.local.chat_providers.acp_terminals import AcpTerminals, TerminalError
from core.platform_compat import IS_WINDOWS

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="Windows has no shell for Devin's commands")


async def _create(terminals: AcpTerminals, command: str, **params: Any) -> dict[str, Any]:
    """Start a command in session ``s1``.

    Args:
        terminals: The terminals.
        command: The command.
        **params: More ``terminal/create`` params.

    Returns:
        The params that name the terminal.
    """
    created = await terminals.handle("terminal/create", {"sessionId": "s1", "command": command, **params})
    return {"sessionId": "s1", **created}


def _terminals(tmp_path: Path) -> AcpTerminals:
    """Return terminals with a small environment.

    Args:
        tmp_path: The chat folder.

    Returns:
        The terminals.
    """
    return AcpTerminals(tmp_path, {"PATH": os.environ["PATH"], "AGENT": "1"})


async def test_a_command_runs_in_the_chat_folder_with_its_own_variables(tmp_path: Path) -> None:
    """The output has both streams, and the exit status comes with it.

    Args:
        tmp_path: The chat folder.
    """
    terminals = _terminals(tmp_path)
    source = 'pwd; echo "$AGENT$MORE" >&2; exit 3'
    terminal = await _create(terminals, source, env=[{"name": "MORE", "value": "2"}])
    status = {"exitCode": 3, "signal": None}
    assert await terminals.handle("terminal/wait_for_exit", terminal) == status
    output = await terminals.handle("terminal/output", terminal)
    folder = os.path.realpath(tmp_path)  # noqa: ASYNC240
    assert output == {"output": f"{folder}\n12\n", "truncated": False, "exitStatus": status}
    plain = await _create(terminals, "echo", args=["$AGENT", "b"])
    await terminals.handle("terminal/wait_for_exit", plain)
    assert (await terminals.handle("terminal/output", plain))["output"] == "$AGENT b\n"
    await terminals.close()


async def test_a_long_output_keeps_its_end_at_a_whole_character(tmp_path: Path) -> None:
    """The first bytes go, and no half of a character stays.

    Args:
        tmp_path: The chat folder.
    """
    terminals = _terminals(tmp_path)
    terminal = await _create(terminals, "printf 'a\u05d0\u05d1'", outputByteLimit=3)
    await terminals.handle("terminal/wait_for_exit", terminal)
    output = await terminals.handle("terminal/output", terminal)
    assert (output["output"], output["truncated"]) == ("\u05d1", True)
    await terminals.close()


async def test_a_kill_ends_the_command_and_a_release_forgets_its_id(tmp_path: Path) -> None:
    """The output of a released terminal stays for its tool card.

    Args:
        tmp_path: The chat folder.
    """
    terminals = _terminals(tmp_path)
    terminal = await _create(terminals, "echo hi; exec sleep 60")
    while not (await terminals.handle("terminal/output", terminal))["output"]:  # noqa: ASYNC110
        await asyncio.sleep(0.02)
    assert await terminals.handle("terminal/kill", terminal) == {}
    status = {"exitCode": None, "signal": "SIGTERM"}
    assert await terminals.handle("terminal/wait_for_exit", terminal) == status
    with pytest.raises(TerminalError, match="unknown terminal ID"):
        await terminals.handle("terminal/output", {**terminal, "sessionId": "other"})
    assert await terminals.handle("terminal/release", terminal) == {}
    with pytest.raises(TerminalError, match="terminal/output received an unknown terminal ID"):
        await terminals.handle("terminal/output", terminal)
    assert terminals.snapshot(terminal["terminalId"]) == "hi\n"
    await terminals.close()


async def test_a_background_child_does_not_hold_the_exit_and_ends_with_the_chat(tmp_path: Path) -> None:
    """The shell's exit counts while its child still holds the pipe.

    Args:
        tmp_path: The chat folder.
    """
    terminals = _terminals(tmp_path)
    terminal = await _create(terminals, "sleep 60 & echo $!")
    async with asyncio.timeout(10):
        assert (await terminals.handle("terminal/wait_for_exit", terminal))["exitCode"] == 0
        pid = int((await terminals.handle("terminal/output", terminal))["output"])
        os.kill(pid, 0)
        await terminals.close()
        with pytest.raises(ProcessLookupError):
            while True:
                os.kill(pid, 0)
                await asyncio.sleep(0.02)
    with pytest.raises(TerminalError, match="ended"):
        await _create(terminals, "true")


async def test_the_limits_and_a_command_that_cannot_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each refusal says why.

    Args:
        tmp_path: The chat folder.
        monkeypatch: Lowers the limits.
    """
    monkeypatch.setattr(acp_terminals, "_MAX_LIVE", 1)
    monkeypatch.setattr(acp_terminals, "_MAX_UNRELEASED", 2)
    terminals = _terminals(tmp_path)
    with pytest.raises(TerminalError, match="Could not start terminal command 'no-such-program'"):
        await _create(terminals, "no-such-program", args=["x"])
    first = await _create(terminals, "sleep 60")
    with pytest.raises(TerminalError, match="1 concurrent"):
        await _create(terminals, "true")
    await terminals.handle("terminal/kill", first)
    await terminals.handle("terminal/wait_for_exit", first)
    second = await _create(terminals, "true")
    await terminals.handle("terminal/wait_for_exit", second)
    with pytest.raises(TerminalError, match="2 unreleased"):
        await _create(terminals, "true")
    await terminals.close()
