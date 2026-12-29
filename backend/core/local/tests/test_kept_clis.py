"""Test the stop of a CLI process that a chat keeps between turns."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest

from core.local.chat_providers import kept_clis


@pytest.mark.parametrize("steps", range(4))
async def test_a_cancel_that_comes_with_the_exit_of_the_cli_ends_the_turn(
    steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel ends the turn that stops an old CLI, also when the CLI exits at the same moment.

    Args:
        steps: The loop steps between the exit and the cancel.
        monkeypatch: Sends no signal to a real process.
    """
    monkeypatch.setattr(kept_clis, "IS_WINDOWS", False)
    monkeypatch.setattr(os, "killpg", lambda *_: None, raising=False)
    asked = asyncio.Event()
    exited = asyncio.Event()

    async def wait() -> int:
        """Hold the exit until the test ends the CLI.

        Returns:
            The exit code.
        """
        asked.set()
        await exited.wait()
        return 0

    cli: Any = SimpleNamespace(pid=0, returncode=None, wait=wait)

    async def turn() -> None:
        """Stop the old CLI, and then go on with the turn."""
        await kept_clis.stop_cli(cli, 5)
        await asyncio.Event().wait()

    waiting = asyncio.create_task(turn())
    async with asyncio.timeout(5):
        await asked.wait()
    exited.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting}, timeout=0.2)
    ended = waiting.cancelled()
    waiting.cancel()
    assert ended
