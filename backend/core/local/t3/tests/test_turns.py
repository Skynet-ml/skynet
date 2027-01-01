"""Tests for the turns that Skynet starts, with a fake engine client."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ...chat_providers.base import ChatMode
from .. import turns
from ..accounts import EngineAccount
from ..client import T3InvalidError
from ..tools import _started_chats, _unattributed, lent

CLAUDE = EngineAccount("claude-code", "first", "claude_first")
AUTO = turns.PERMISSION_MODES[ChatMode.AUTO.value]
SUPERVISED = turns.PERMISSION_MODES[ChatMode.SUPERVISED.value]


def _chat(chat_id: str = "c1", **values: Any) -> dict[str, Any]:
    """Return a chat of the engine.

    Args:
        chat_id: The chat.
        **values: Other fields.

    Returns:
        The summary.
    """
    return {
        "id": chat_id,
        "title": "A chat",
        "folder": "/project",
        "worktreePath": None,
        "branch": None,
        "status": "idle",
        "parentId": None,
        "model": {"account": CLAUDE.engine_id, "model": "opus"},
        "permissionMode": SUPERVISED,
        "interactionMode": "default",
        **values,
    }


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Give the turns a fake engine that takes each message.

    Args:
        monkeypatch: Pytest's patcher.

    Returns:
        ``chats`` (the engine's list), ``clis`` and ``sent`` (each message).
    """
    world = SimpleNamespace(chats=[_chat()], clis=[], sent=[])

    async def call(group: str, method: str, *args: Any) -> Any:
        """Answer the reads of the engine."""
        return {"threads.list": world.chats, "models.listClis": world.clis}.get(f"{group}.{method}")

    async def start(run: turns.EngineRun, client: Any, message: dict[str, Any]) -> None:
        """Take the message."""
        world.sent.append(message)

    client = SimpleNamespace(call=call)
    ready = SimpleNamespace(client=lambda: client, status=lambda: {"state": "ready", "message": None})
    monkeypatch.setattr(turns, "get_engine", lambda: ready)
    monkeypatch.setattr(turns, "sync", AsyncMock(return_value=[CLAUDE]))
    monkeypatch.setattr(turns, "switches_accounts", lambda provider: True)
    monkeypatch.setattr(turns, "_update", AsyncMock())
    monkeypatch.setattr(turns.EngineRun, "start", start)
    monkeypatch.setattr(turns, "open_worktree", AsyncMock())
    world.client = client
    return world


async def test_a_started_turn_opens_the_worktree(engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet's folder checks get the worktree after the engine took the message."""
    sent_first: list[int] = []

    async def open_worktree(chat_id: str) -> None:
        """Note how many messages the engine has."""
        assert chat_id == "c1"
        sent_first.append(len(engine.sent))

    monkeypatch.setattr(turns, "open_worktree", open_worktree)
    await turns.open_turn("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello"))
    assert sent_first == [1]


async def test_a_failed_worktree_does_not_fail_the_turn(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The turn goes on, and the log holds no path and no text of the chat."""
    monkeypatch.setattr(turns, "open_worktree", AsyncMock(side_effect=OSError("/private/place is gone")))
    with caplog.at_level(logging.DEBUG):
        run = await turns.open_turn("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hidden words"))
    assert run.conversation_id == "c1"
    assert len(engine.sent) == 1
    assert "OSError" in caplog.text
    assert "/private/place" not in caplog.text
    assert "hidden words" not in caplog.text


async def test_the_message_has_the_account_rule(engine: SimpleNamespace) -> None:
    """The engine learns whether the turn may change to another account."""
    await turns.open_turn("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello"))
    assert engine.sent[0]["switchAccountAtLimit"] is True
    assert "delivery" not in engine.sent[0]


async def test_a_chat_without_a_cli_account_is_refused(engine: SimpleNamespace) -> None:
    """A new chat needs a model of a CLI."""
    with pytest.raises(T3InvalidError):
        await turns.open_turn("user", turns.EngineTurn(chat_id="new", message_id="m1", text="hello"))
    assert engine.sent == []


@pytest.mark.parametrize(("capabilities", "expected"), [({"auto_review"}, AUTO), (set(), SUPERVISED)])
def test_the_organization_can_turn_auto_off(
    monkeypatch: pytest.MonkeyPatch, capabilities: set[str], expected: str
) -> None:
    """Auto becomes approval for each action when the organization does not allow it."""
    monkeypatch.setattr(turns.cli_accounts, "listing_env", lambda provider, account: {})
    monkeypatch.setattr(turns.registry, "account_capabilities", lambda provider, env: capabilities)
    assert turns._allowed_mode(AUTO, CLAUDE) == expected
    assert turns._allowed_mode("full-access", CLAUDE) == "full-access"


async def test_a_chat_of_the_engines_own_cursor_account_starts(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cursor has no CLI and no account list in Skynet, but its pick and its chat work."""
    monkeypatch.setattr(
        turns, "sync", AsyncMock(return_value=[CLAUDE, turns.EngineAccount("cursor", "default", "cursor")])
    )
    model = await turns.engine_model(engine.client, "cursor/composer")
    assert model == {"account": "cursor", "model": "composer"}
    assert turns.uses_engine("cursor/composer")
    assert not turns.uses_engine("cursor/")
    assert await turns.composer_choice(engine.client, model) == ("cursor/composer", None)
    await turns.open_turn("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello", model=model))
    assert [sent["text"] for sent in engine.sent] == ["hello"]


def test_the_title_is_one_short_line() -> None:
    """A long message gives a cut title, and an empty one gives a name."""
    assert turns._title("fix\n  the   bug") == "fix the bug"
    assert len(turns._title("x" * 500)) == turns._MAX_TITLE
    assert turns._title(" ") == "New chat"


async def test_a_backend_turn_waits_for_a_free_chat(engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that works, also after a restart, gets no second turn."""
    monkeypatch.setattr(turns, "uses_engine", lambda pick: False)
    engine.chats[0]["status"] = "running"
    with pytest.raises(turns.ChatBusyError):
        await turns.open_backend_turn("user", "go on", chat_id="c1", pick=None)
    engine.chats[0]["status"] = "idle"
    assert await turns.open_backend_turn("user", "go on", chat_id="c1", pick=None) is not None
    assert await turns.open_backend_turn("user", "go on", chat_id="other", pick=None) is None
    assert [message["text"] for message in engine.sent] == ["go on"]


async def test_the_composer_choice_reads_the_engine_model(engine: SimpleNamespace) -> None:
    """The pick and the effort come back from the engine's form of a model."""
    options = [{"id": "level", "role": "reasoning"}, {"id": "fast", "role": "speed"}]
    engine.clis = [{"account": CLAUDE.engine_id, "models": [{"id": "opus", "options": options}]}]
    choice = {"account": CLAUDE.engine_id, "model": "opus", "options": {"fast": True, "level": "high"}}
    assert await turns.composer_choice(engine.client, choice) == ("claude-code/opus", "high")
    assert await turns.composer_choice(engine.client, {"account": "gone", "model": "opus"}) == (None, None)


async def test_a_new_chat_works_in_the_same_place(engine: SimpleNamespace) -> None:
    """A schedule with a chat of its own uses the worktree of its home chat."""
    engine.chats = [_chat(worktreePath="/worktree", branch="topic")]
    place = {"type": "existing-worktree", "path": "/worktree", "branch": "topic"}
    assert await turns._place("user", "c1") == ("/project", place)


def test_a_working_child_without_a_token_locks_the_tools() -> None:
    """A child of an agent holds the parent's token in its first turn, and a fork has its own."""
    child = _chat("child", parentId="c1", status="running")
    below = _chat("below", parentId="child", status="running")
    assert lent("c1", [_chat(), child], ["c1"])
    assert lent("c1", [_chat(), {**child, "status": "idle"}, below], ["c1"])
    assert not lent("c1", [_chat(), {**child, "status": "idle"}], ["c1"])
    assert not lent("c1", [_chat(), child], ["c1", "child"])
    assert not lent("other", [_chat(), child], ["c1"])


def test_a_child_without_a_named_parent_is_found() -> None:
    """The engine names no parent for a chat from its own tool."""
    child = _chat("thread:mcp:1", status="running")
    assert _unattributed([_chat(), child], ["c1"])
    assert not _unattributed([_chat(), {**child, "status": "idle"}], ["c1"])
    frames = [{"event": "tool_start", "data": {"tool": "mcp__t3-code__create_threads"}}]
    assert _started_chats({"messages": [{"frames": frames}]})
    assert not _started_chats({"messages": [{"frames": []}]})


@pytest.mark.parametrize(
    ("active", "taken", "over"),
    [("old", True, False), (None, True, False), ("old", False, True), ("later", True, True)],
)
async def test_a_turn_that_leaves_the_queue_is_not_over(active: str | None, taken: bool, over: bool) -> None:
    """A turn that starts is followed further, and a turn that was dropped from the queue ends."""
    message = {"id": "m1", "turnId": "new", "role": "user"}
    snapshots = [
        {"activeTurnId": "old", "chat": {"status": "running"}, "queued": [{"turnId": "new"}], "messages": []},
        {"activeTurnId": active, "chat": {"status": "idle"}, "queued": [], "messages": [message] if taken else []},
    ]
    client: Any = SimpleNamespace(call=AsyncMock(side_effect=snapshots))
    run = turns.EngineRun("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello"), None)
    run.turn_id = "new"
    run._earlier.add("old")
    assert await run._read(client, {"type": "chat"}) is False
    assert await run._read(client, {"type": "chat"}) is over
