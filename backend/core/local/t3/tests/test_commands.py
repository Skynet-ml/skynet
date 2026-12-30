"""Tests for the slash commands of the chat engine."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local.t3 import commands
from core.local.t3.client import T3EngineError


async def test_the_engines_commands_become_safe_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The account and folder go to the engine, and an engine without the account gives no answer.

    Args:
        monkeypatch: Replaces the engine.
    """
    asked: list[tuple[Any, ...]] = []

    async def call(*args: Any) -> dict[str, Any]:
        """Record the call and answer it.

        Args:
            *args: The group, the method and its arguments.

        Returns:
            One good command and one with a name that is not safe.

        Raises:
            T3EngineError: For the account ``gone``.
        """
        asked.append(args)
        if args[2].endswith("gone"):
            raise T3EngineError("not_found", "No account.")
        rows = [{"name": "review", "description": "Review", "hint": "<file>"}, {"name": "a\u202eb", "description": ""}]
        return {"commands": rows, "more": True}

    monkeypatch.setattr(commands, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call)))
    row = {"name": "review", "description": "Review", "hint": "<file>", "aliases": []}
    assert await commands.engine_commands("codex-cli", "first", Path("/repo")) == ([row], True)
    assert await commands.engine_commands("claude-code", "x1", None) == ([row], True)
    assert asked == [
        ("slashCommands", "list", "codex", "/repo"),
        ("slashCommands", "list", "claudeAgent-x1"),
    ]
    assert await commands.engine_commands("claude-code", "gone", None) is None
    assert await commands.engine_commands("no-such-cli", "first", None) is None
