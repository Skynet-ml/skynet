"""Tests for the turns that Skynet starts, with a fake engine client."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ....storage.models import AgentConversationModel, Base
from ...chat_providers.base import ChatMode
from .. import turns
from ..accounts import EngineAccount
from ..client import T3InvalidError
from ..tools import _Backend, _started_chats, _unattributed, lent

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


@pytest.mark.parametrize(
    ("now", "after"), [("full-access", SUPERVISED), (AUTO, AUTO)], ids=["unchanged", "changed by the user"]
)
async def test_an_unattended_turn_gives_the_chat_its_own_mode_back(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, now: str, after: str
) -> None:
    """The mode of a schedule is only for its turn, and a later choice of the user stays."""
    runs: list[turns.EngineRun] = []

    async def start(run: turns.EngineRun, _client: Any, _message: dict[str, Any]) -> None:
        """Take the message, and keep the run."""
        runs.append(run)

    async def call(group: str, method: str, *args: Any) -> Any:
        """Answer the list, and set the mode of the chat."""
        if (group, method) == ("turns", "setPermissionMode"):
            engine.chats[0]["permissionMode"] = args[1]
        return engine.chats

    engine.client.call = call
    monkeypatch.setattr(turns.EngineRun, "start", start)
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="go", permission_mode="full-access", unattended=True)
    await turns.open_turn("user", turn)
    engine.chats[0]["permissionMode"] = now
    restore = runs[0]._restore
    assert restore is not None
    await restore()
    assert engine.chats[0]["permissionMode"] == after


async def test_a_message_of_the_user_keeps_its_mode(engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user chose the mode for the chat, so nothing gives the old one back."""
    restore = AsyncMock()
    monkeypatch.setattr(turns, "_restore_mode", restore)
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="go", permission_mode="full-access")
    run = await turns.open_turn("user", turn)
    assert run._restore is None


async def test_a_turn_that_does_not_start_gives_the_mode_back(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mode is set before the message, so a failure between the two must not keep it."""
    restore = AsyncMock()
    monkeypatch.setattr(turns, "_restore_mode", restore)
    monkeypatch.setattr(turns, "_update", AsyncMock(side_effect=T3InvalidError("invalid", "no")))
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="go", permission_mode="full-access", unattended=True)
    with pytest.raises(T3InvalidError):
        await turns.open_turn("user", turn)
    restore.assert_awaited_once_with(engine.client, "c1", SUPERVISED, "full-access")


async def test_a_caller_that_goes_away_does_not_end_the_follower() -> None:
    """The engine has the message, so its turn is followed to the end, and then the mode goes back."""
    sending, answer = asyncio.Event(), asyncio.Event()

    async def call(_group: str, method: str, *_args: Any) -> dict[str, Any]:
        """Hold the answer to the message."""
        if method == "send":
            sending.set()
            await answer.wait()
        return {"activeTurnId": None, "queued": []}

    @contextlib.asynccontextmanager
    async def stream(_chat_id: str) -> AsyncGenerator[AsyncGenerator[dict[str, Any]]]:
        """Give one change of the chat."""

        async def updates() -> AsyncGenerator[dict[str, Any]]:
            """Give the change."""
            yield {"type": "chat"}

        yield updates()

    restore = AsyncMock()
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="hello")
    run = turns.EngineRun("user", turn, None, restore)
    run._find = AsyncMock(return_value="t1")
    run._read = AsyncMock(return_value=True)
    client: Any = SimpleNamespace(call=call, stream=stream)
    caller = asyncio.create_task(run.start(client, {"text": "hello"}))
    await sending.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    answer.set()
    assert run._task is not None
    await run._task
    assert (run.turn_id, run.finished) == ("t1", True)
    restore.assert_awaited_once_with()


def _listed(chat_id: str) -> dict[str, Any]:
    """Return a chat with the fields that Skynet's own row needs.

    Args:
        chat_id: The chat.

    Returns:
        The summary.
    """
    time = "2026-12-01T10:00:00.000Z"
    return _chat(chat_id, pinned=False, createdAt=time, updatedAt=time)


async def test_a_message_tells_the_agent_about_the_screen(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's text comes first, a command stays as it is, and Skynet's own message keeps the screen."""
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(database)
    monkeypatch.setattr(_Backend, "engine", database)
    engine.chats = [_listed("c1")]
    screens: list[Any] = []
    monkeypatch.setattr(
        turns, "get_chat_tools", lambda: SimpleNamespace(set_screen=lambda *args, **_: screens.append(args))
    )
    form = {"wizard_screen": "artifact"}
    for text, locale in (("hello", "he"), ("/compact", "he"), ("scheduled", None)):
        await turns.open_turn("user", turns.EngineTurn("c1", "m1", text, wizard_state=form, locale=locale))
    hello, command, _ = (message["text"] for message in engine.sent)
    assert hello.startswith("hello\n\n<skynet_context")
    assert "reply_language: Hebrew" in hello
    assert command == "/compact"
    assert screens == [("c1", "m1", form, "he")] * 2


def test_a_new_chat_keeps_its_remote_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine knows only folders, so Skynet's own row names the repository."""
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(database)
    monkeypatch.setattr(_Backend, "engine", database)
    repository = {"repo_provider": "github", "repository": "acme/app", "repo_branch": "dev"}
    turns._link("user", [_listed("c1"), _listed("c2")], "c1", repository)
    with Session(database) as session:
        row = session.get(AgentConversationModel, "c1")
        assert row is not None
        assert (row.repo_provider, row.repository, row.repo_branch, row.repo_path) == ("github", "acme/app", "dev", None)
        assert session.get(AgentConversationModel, "c2") is None
