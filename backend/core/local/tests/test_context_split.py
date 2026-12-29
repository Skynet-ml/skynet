"""Tests for the context split: the shown file paths, and a cancel during the count."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local.chat_providers import context_split
from core.local.chat_providers.context_split import Counter, Parts, shown_path


@pytest.mark.parametrize(
    ("cwd", "path", "shown"),
    [
        ("", "someone/.claude/CLAUDE.md", "~/.claude/CLAUDE.md"),
        ("", "other/notes/CLAUDE.md", "CLAUDE.md"),
        ("someone", "someone/CLAUDE.md", "CLAUDE.md"),
        ("someone/app", "someone/app/docs/CLAUDE.md", "docs/CLAUDE.md"),
    ],
)
def test_a_shown_path_never_holds_a_home_folder_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str, path: str, shown: str
) -> None:
    """Keep home folder names out, also when the chat folder is above the home folder."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "someone")
    assert shown_path(str(tmp_path / path), tmp_path / cwd) == shown


@pytest.mark.parametrize("steps", range(4))
async def test_a_cancel_that_comes_with_the_count_ends_the_turn(steps: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel ends the turn, also when the count ends at the same moment.

    Args:
        steps: The loop steps between the count and the cancel.
        monkeypatch: Gives the count to the test in the loop's own thread.
    """
    counts: list[Callable[[], None]] = []
    monkeypatch.setattr(context_split, "token_counter", lambda model, seconds: len)

    def thread(*, target: Callable[[], None], **_: Any) -> SimpleNamespace:
        """Keep the thread's work for the test.

        Args:
            target: The work.

        Returns:
            The fake thread.
        """
        return SimpleNamespace(start=lambda: counts.append(target))

    monkeypatch.setattr(context_split, "threading", SimpleNamespace(Thread=thread))

    def build(count: Counter) -> Parts:
        """Return no parts.

        Args:
            count: The counter.

        Returns:
            The parts.
        """
        return {}

    async def run() -> None:
        """Count, and then go on with the turn."""
        await context_split.count_parts(build, "m")
        await asyncio.Event().wait()

    turn = asyncio.create_task(run())
    await asyncio.sleep(0)
    counts[0]()
    # The future of the thread gives its result to the loop in one step of its own.
    for _ in range(steps + 1):
        await asyncio.sleep(0)
    turn.cancel()
    await asyncio.wait({turn}, timeout=0.2)
    ended = turn.cancelled()
    turn.cancel()
    assert ended
