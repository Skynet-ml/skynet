"""Tests for the turns that Skynet starts, with a fake engine client."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from weakref import WeakSet

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ....platform_compat import IS_WINDOWS
from ....service_gateway.agents import background_calls
from ....storage.models import AgentConversationModel, Base
from ...chat_providers.base import ChatMode
from ...tests.fake_wsl import turn_on
from .. import engine as t3_engine
from .. import own_modes, turn_context, turns
from ..accounts import EngineAccount
from ..client import T3Client, T3DisconnectedError, T3EngineError, T3InvalidError, T3RefusedError
from ..tools import _Backend, _started_chats, _unattributed, lent
from ..turn_context import own_text

CLAUDE = EngineAccount("claude-code", "first", "claude_first")
AUTO = turns.PERMISSION_MODES[ChatMode.AUTO.value]
# The fixture below replaces it.
_START = turns.EngineRun.start
SUPERVISED = turns.PERMISSION_MODES[ChatMode.SUPERVISED.value]
FULL = turns.PERMISSION_MODES[ChatMode.FULL_ACCESS.value]
EDITS = "auto-accept-edits"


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
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """Give the turns a fake engine that takes each message.

    Args:
        monkeypatch: Pytest's patcher.
        tmp_path: The folder of the local state.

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

    monkeypatch.setattr(turns.settings, "local_state_dir", str(tmp_path))
    # The turns of other tests have no end, and their chats have the same id.
    monkeypatch.setattr(own_modes, "_turns", WeakSet())
    client = SimpleNamespace(call=call, closed=False)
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


@pytest.mark.parametrize(("now", "after"), [(SUPERVISED, FULL), (AUTO, AUTO)], ids=["unchanged", "changed by the user"])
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
        if method == "get":
            return {"queued": []}
        if (group, method) == ("turns", "setPermissionMode"):
            engine.chats[0]["permissionMode"] = args[1]
        return engine.chats

    engine.client.call = call
    engine.chats[0]["permissionMode"] = FULL
    monkeypatch.setattr(turns.EngineRun, "start", start)
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="go", permission_mode=SUPERVISED, unattended=True)
    await turns.open_turn("user", turn)
    engine.chats[0]["permissionMode"] = now
    runs[0].mode.over = True
    restore = runs[0]._restore
    assert restore is not None
    await restore()
    assert engine.chats[0]["permissionMode"] == after


async def test_a_message_of_the_user_keeps_its_mode(engine: SimpleNamespace) -> None:
    """The user chose the mode for the chat, so nothing gives the old one back."""
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="go", permission_mode="full-access")
    run = await turns.open_turn("user", turn)
    assert run._restore is None


@pytest.fixture
def modes(engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Let the fake engine keep the mode of the chat as T3 does. The chat's own mode is full access.

    Args:
        engine: The fake engine.
        monkeypatch: Pytest's patcher.

    Returns:
        The engine, with ``switches`` (the CLI takes another mode while it works), ``fails`` (the next errors of a
        change), ``changes`` and ``started`` (the mode of the chat at each message), ``alone`` (whether each change
        is only for the chat itself), ``queued`` (the messages that wait), ``phone`` (the modes that a phone sets
        directly before the next changes, after Skynet read the chat), ``lost`` (how many of the next changes get
        no answer, but happen), ``whole`` (whether the list has the archived chats), ``waits`` (whether a move waits)
        and ``moved`` (the mode that left with the chat, or ``ended``).
    """
    engine.switches, engine.fails, engine.changes, engine.started = False, [], [], []
    engine.alone, engine.queued, engine.phone, engine.lost = [], [], [], 0
    engine.whole, engine.waits, engine.moved = True, False, []

    async def call(group: str, method: str, *args: Any) -> Any:
        """Answer the list, and change the mode."""
        if (group, method) == ("turns", "setPermissionMode"):
            if engine.fails:
                raise engine.fails.pop(0)
            if engine.chats[0]["status"] == "running" and not engine.switches:
                raise T3RefusedError("refused", "has an active turn")
            engine.changes.append(args[1])
            engine.alone.append(args[2:3] == (True,))
            picked = None
            for chat in engine.chats:
                side = chat.get("sideChat") and chat["parentId"] == args[0] and args[2:3] != (True,)
                if chat["id"] == args[0] and engine.phone:
                    picked = chat["permissionMode"] = engine.phone.pop(0)
                    # The adapter of the engine puts a stricter mode back that its caller did not see.
                    if args[3:] and own_modes.stricter(picked, args[1]) != args[1]:
                        continue
                if chat["id"] == args[0] or side:
                    chat["permissionMode"] = args[1]
            if engine.lost:
                engine.lost -= 1
                raise T3DisconnectedError("disconnected", "no answer")
            # The adapter also tells the newest mode that its caller did not see.
            return picked if args[3:] else None
        if (group, method) == ("threads", "get"):
            return {"queued": engine.queued}
        if (group, method) == ("threads", "isGone"):
            return engine.whole and all(chat["id"] != args[0] for chat in engine.chats)
        if (group, method) == ("handoff", "start"):
            engine.waits = True
            return None
        if (group, method) == ("handoff", "proceed"):
            if not engine.waits:
                return "over"
            if engine.chats[0]["status"] == "running":
                return "busy"
            if args[1] == "hold":
                return "held"
            engine.waits = False
            engine.moved.append("ended" if args[1] == "end" else engine.chats[0]["permissionMode"])
            return "over" if args[1] == "end" else "busy"
        return [dict(chat) for chat in engine.chats]

    async def update(
        client: Any, username: str, chat: dict[str, Any], turn: turns.EngineTurn, account: Any, mode: str
    ) -> None:
        """Change the mode as the real function does."""
        if mode != chat["permissionMode"] and turn.limited:
            await own_modes.limit(client, turn.chat_id, mode, chat["permissionMode"], turn.message_id)
        elif mode != chat["permissionMode"]:
            await own_modes.set_newest(client, turn.chat_id, mode, chat["permissionMode"])

    async def start(run: turns.EngineRun, client: Any, message: dict[str, Any]) -> None:
        """Take the message. The test ends the turn."""
        await run.keep_limit(client)
        run._task = asyncio.create_task(asyncio.sleep(0))
        engine.runs.append(run)
        engine.started.append(engine.chats[0]["permissionMode"])
        engine.chats[0]["status"] = "running"
        run.mode.placed = True

    engine.runs = []
    engine.chats[0]["permissionMode"] = FULL
    engine.client.call = call
    monkeypatch.setattr(turns, "_update", update)
    monkeypatch.setattr(turns.EngineRun, "start", start)
    return engine


def _unwatched(message_id: str = "m1", mode: str | None = SUPERVISED) -> turns.EngineTurn:
    """Return a turn that Skynet starts.

    Args:
        message_id: The message.
        mode: The mode of the turn.

    Returns:
        The turn.
    """
    return turns.EngineTurn(chat_id="c1", message_id=message_id, text="go", permission_mode=mode, unattended=True)


def _message(mode: str | None = None) -> turns.EngineTurn:
    """Return a message of the user.

    Args:
        mode: The mode that the composer shows.

    Returns:
        The turn.
    """
    return turns.EngineTurn(chat_id="c1", message_id="user", text="hi", permission_mode=mode)


async def test_a_turn_that_does_not_start_gives_the_mode_back(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mode is set before the message, so a failure between the two must not keep it."""
    monkeypatch.setattr(turns, "_link", Mock(side_effect=T3InvalidError("invalid", "no")))
    with pytest.raises(T3InvalidError):
        await turns.open_turn("user", _unwatched())
    assert modes.changes == [SUPERVISED, FULL]
    assert own_modes._read() == {}


async def test_the_own_mode_is_stored_before_the_mode_changes(modes: SimpleNamespace) -> None:
    """An end of the app between the two must not leave a wider mode than the last pick."""
    seen: list[Any] = []
    call = modes.client.call

    async def look(group: str, method: str, *args: Any) -> Any:
        """Note what is stored at the change."""
        if method == "setPermissionMode":
            seen.append(own_modes._read())
        return await call(group, method, *args)

    modes.client.call = look
    await turns.open_turn("user", _unwatched())
    # Until the answer, a pick on a phone can have come between, so the file tells the strictest mode.
    assert seen == [{"c1": {"own": SUPERVISED, "given": "unknown", "message_id": "m1"}}]
    assert own_modes._read() == {"c1": {"own": FULL, "given": SUPERVISED, "message_id": "m1"}}


async def test_a_mode_that_cannot_be_stored_does_not_change(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the entry nothing could give the mode back."""
    monkeypatch.setattr(own_modes, "replace_file", Mock(side_effect=OSError("full")))
    with pytest.raises(T3RefusedError):
        await turns.open_turn("user", _unwatched())
    assert (modes.changes, modes.runs) == ([], [])


@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_cancelled_start_gives_the_mode_back(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cancels: int
) -> None:
    """A cancellation is no ``Exception``, and a second one must not stop the restore."""
    changed, restoring, go_on = asyncio.Event(), asyncio.Event(), asyncio.Event()
    call = modes.client.call

    async def slow(group: str, method: str, *args: Any) -> Any:
        """Hold the change back to the own mode."""
        if method == "setPermissionMode" and args[1] == FULL:
            restoring.set()
            await go_on.wait()
        return await call(group, method, *args)

    async def update(client: Any, *_args: Any) -> None:
        """Change the mode, then wait."""
        await client.call("turns", "setPermissionMode", "c1", SUPERVISED)
        changed.set()
        await asyncio.Event().wait()

    modes.client.call = slow
    monkeypatch.setattr(turns, "_update", update)
    opening = asyncio.create_task(turns.open_turn("user", _unwatched()))
    await changed.wait()
    opening.cancel()
    await restoring.wait()
    if cancels == 2:
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await opening
    async with own_modes.lock("c1"):
        assert modes.chats[0]["permissionMode"] == FULL
    assert own_modes._read() == {}


@pytest.mark.parametrize(
    ("own", "asked", "used"),
    [(SUPERVISED, FULL, SUPERVISED), (AUTO, FULL, AUTO), (FULL, AUTO, AUTO), (FULL, None, FULL)],
    ids=["looser", "a little looser", "stricter", "no mode"],
)
async def test_an_unwatched_turn_never_allows_more_than_its_chat(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, own: str, asked: str | None, used: str
) -> None:
    """A message of the user can join the turn by a route that Skynet does not see, for example from a phone."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    modes.chats[0]["permissionMode"] = own
    await turns.open_turn("user", _unwatched(mode=asked))
    assert modes.started == [used]
    assert (modes.changes, list(own_modes._read())) == (([], []) if used == own else ([used], ["c1"]))


async def test_a_new_chat_of_a_schedule_gets_the_mode_of_the_schedule(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No user wrote in that chat, so it has no other mode."""

    async def add(*args: Any) -> str:
        """Add the chat to the list, as the engine does before it answers."""
        modes.chats.append(_chat("new", permissionMode=args[-1]))
        return "go"

    create = AsyncMock(side_effect=add)
    monkeypatch.setattr(turns, "_create", create)
    await turns.open_turn("user", replace(_unwatched(mode=FULL), chat_id="new", model=modes.chats[0]["model"]))
    assert create.await_args is not None
    assert create.await_args.args[-1] == FULL


async def test_a_choice_during_the_turn_does_not_let_a_message_join_it(modes: SimpleNamespace) -> None:
    """The running turn keeps the mode that it started with, also when the chat shows a third one."""
    own_modes.remember("c1", SUPERVISED, FULL, "m1")
    modes.chats[0].update(permissionMode=AUTO, status="running")
    for delivery in ("steer", None):
        with pytest.raises(T3RefusedError, match="another permission mode"):
            await turns.open_turn("user", replace(_message(AUTO), delivery=delivery))
    with pytest.raises(own_modes.HeldModeError):
        async with own_modes.for_user(modes.client, "c1", joins=True):
            pass
    assert (modes.started, list(own_modes._read())) == ([], ["c1"])


async def test_a_cancelled_follower_still_gives_the_mode_back(modes: SimpleNamespace) -> None:
    """The app can cancel the follower while it waits for the engine."""
    reading, restoring, go_on = asyncio.Event(), asyncio.Event(), asyncio.Event()
    call = modes.client.call

    async def slow(group: str, method: str, *args: Any) -> Any:
        """Hold the change back to the own mode, and never answer the follower."""
        if method == "get" and modes.started:
            reading.set()
            await asyncio.Event().wait()
        if method == "setPermissionMode" and args[1] == FULL:
            restoring.set()
            await go_on.wait()
        return await call(group, method, *args)

    modes.client.call = slow
    run = await turns.open_turn("user", _unwatched())
    follower = asyncio.create_task(run._follow(modes.client, {}, asyncio.get_running_loop().create_future()))
    await reading.wait()
    modes.chats[0]["status"] = "idle"
    follower.cancel()
    await restoring.wait()
    follower.cancel()
    await asyncio.wait({follower})
    assert run.finished
    go_on.set()
    async with own_modes.lock("c1"):
        assert modes.chats[0]["permissionMode"] == FULL
    assert own_modes._read() == {}


async def test_a_cancelled_change_that_arrives_late_is_undone(modes: SimpleNamespace) -> None:
    """The chat can still show its own mode while the cancelled change is on its way."""
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    assert await own_modes.give_back(modes.client, "c1", "m1")
    assert modes.changes == [FULL]


async def test_a_failed_restore_is_done_by_the_next_turn(modes: SimpleNamespace) -> None:
    """The engine can be away at the end of the turn. The next turn restores the mode before its message."""
    run = await turns.open_turn("user", _unwatched())
    modes.chats[0]["status"] = "idle"
    modes.fails = [_away()]
    assert run._restore is not None
    await run._restore()
    assert (modes.chats[0]["permissionMode"], list(own_modes._read())) == (SUPERVISED, ["c1"])
    await turns.open_turn("user", _message())
    assert modes.started == [SUPERVISED, FULL]
    assert own_modes._read() == {}


async def test_no_turn_starts_while_the_own_mode_does_not_come_back(modes: SimpleNamespace) -> None:
    """A message never goes out with the mode of the unwatched turn."""
    own_modes.remember("c1", SUPERVISED, FULL, "old")
    modes.chats[0]["permissionMode"] = FULL
    modes.fails = [_away(), _away()]
    with pytest.raises(T3RefusedError):
        await turns.open_turn("user", _message())
    with pytest.raises(turns.ChatBusyError):
        await turns.open_turn("user", _unwatched("m2"))
    assert modes.runs == []
    assert list(own_modes._read()) == ["c1"]


async def test_a_new_engine_gives_the_own_mode_back(modes: SimpleNamespace) -> None:
    """The app ended during the turn, so no follower is left."""
    await turns.open_turn("user", _unwatched())
    modes.chats[0]["status"] = "idle"
    with patch.object(t3_engine.accounts, "sync", AsyncMock()), patch.object(t3_engine.keep_awake, "sync", AsyncMock()):
        await t3_engine._sync_choices(modes.client)
    assert modes.chats[0]["permissionMode"] == FULL
    assert own_modes._read() == {}


async def test_a_message_does_not_change_the_mode_of_a_running_unwatched_turn(modes: SimpleNamespace) -> None:
    """Codex takes another mode while it works, and the unwatched turn must keep its own."""
    modes.switches = True
    await turns.open_turn("user", _unwatched())
    with pytest.raises(T3RefusedError, match="another permission mode"):
        await turns.open_turn("user", _message())
    assert (modes.started, modes.changes) == ([SUPERVISED], [SUPERVISED])
    assert list(own_modes._read()) == ["c1"]


async def test_a_second_unwatched_turn_does_not_change_the_mode_of_the_first(modes: SimpleNamespace) -> None:
    """The busy chat is found before the own mode goes back."""
    modes.switches = True
    await turns.open_turn("user", _unwatched())
    with pytest.raises(turns.ChatBusyError):
        await turns.open_turn("user", _unwatched("m2"))
    assert modes.changes == [SUPERVISED]
    assert own_modes._read()["c1"]["message_id"] == "m1"


@pytest.mark.parametrize(
    ("own", "given", "delivery", "joins"),
    [
        (SUPERVISED, FULL, "steer", False),
        (FULL, SUPERVISED, "steer", True),
        (FULL, SUPERVISED, "restart", False),
        (FULL, SUPERVISED, None, False),
    ],
    ids=["looser turn", "stricter turn", "a new turn", "a waiting message"],
)
async def test_a_message_joins_only_a_stricter_unwatched_turn(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, own: str, given: str, delivery: str | None, joins: bool
) -> None:
    """A joined message works with the mode of the turn, and a new turn would start with it."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    modes.switches = True
    own_modes.remember("c1", own, given, "m1")
    modes.chats[0].update(permissionMode=given, status="running")
    message = replace(_message(own), delivery=delivery)
    if joins:
        await turns.open_turn("user", message)
    else:
        with pytest.raises(T3RefusedError, match="another permission mode"):
            await turns.open_turn("user", message)
    assert (modes.changes, modes.started) == ([], [given] if joins else [])
    assert list(own_modes._read()) == ["c1"]


async def test_a_composer_with_a_stricter_mode_does_not_join(modes: SimpleNamespace) -> None:
    """The turn allows less than the chat, but more than the message."""
    own_modes.remember("c1", FULL, AUTO, "m1")
    modes.chats[0].update(permissionMode=AUTO, status="running")
    with pytest.raises(T3RefusedError, match="another permission mode"):
        await turns.open_turn("user", replace(_message(SUPERVISED), delivery="steer"))
    assert (modes.changes, modes.started) == ([], [])


async def test_the_mode_goes_back_when_the_list_shows_the_end_late(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The follower can see the end of the turn before the list of the chats does."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    run = await turns.open_turn("user", _unwatched())
    assert run._restore is not None
    await run._restore()
    assert modes.changes == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    async with asyncio.timeout(5):
        while own_modes._tasks:
            await asyncio.wait(set(own_modes._tasks))
    assert own_modes._read() == {}
    assert modes.changes == [SUPERVISED, FULL]


def _away() -> T3DisconnectedError:
    """Return the error of an engine that did not get the change.

    Returns:
        The error.
    """
    return T3DisconnectedError("disconnected", "away", reason="not_sent")


async def _tries_end() -> None:
    """Wait until Skynet no longer tries to give a mode back."""
    async with asyncio.timeout(5):
        while own_modes._tasks:
            await asyncio.wait(set(own_modes._tasks))


@pytest.mark.parametrize("phone", [None, SUPERVISED, EDITS])
@pytest.mark.parametrize("before", [False, True], ids=["pick after", "pick before"])
@pytest.mark.parametrize("restarted", [False, True])
async def test_a_payment_without_an_answer_gives_the_strictest_mode(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, phone: str | None, before: bool, restarted: bool
) -> None:
    """Nobody knows which modes came before and after the change, so the chat gets the strictest one."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    modes.client.closed = restarted
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.lost = 1
    if before:
        modes.phone = [phone] if phone else []
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    assert list(own_modes._read()) == ["c1"]
    if phone is not None and not before:
        modes.chats[0]["permissionMode"] = phone
    await _tries_end()
    if restarted:
        assert list(own_modes._read()) == ["c1"]
        modes.client.closed = False
        await own_modes.sync(modes.client)
    assert (modes.chats[0]["permissionMode"], modes.changes) == (SUPERVISED, [FULL, SUPERVISED])
    assert own_modes._read() == {}


async def test_a_payment_that_never_arrived_is_done_by_the_next_try(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user must not wait for the next turn to see the chat's own mode."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.fails = [_away()]
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    await _tries_end()
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (FULL, {})


async def test_a_refused_payment_is_done_by_a_later_try(modes: SimpleNamespace) -> None:
    """Background work of the CLI can keep the chat busy after its turn. A refusal changes nothing."""
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    entry = own_modes._read()
    modes.fails = [T3RefusedError("refused", "works in the background")]
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    assert own_modes._read() == entry
    await turns.open_turn("user", _message())
    assert (modes.started, own_modes._read()) == ([FULL], {})


async def test_a_crash_during_a_change_gives_the_strictest_mode(modes: SimpleNamespace) -> None:
    """The file tells it before the change goes out, so a new process knows it too."""
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    stored: list[str] = []
    path = Path(turns.settings.local_state_dir) / own_modes.MODES_FILE
    call = modes.client.call

    async def look(group: str, method: str, *args: Any) -> Any:
        """Keep the file as it is when the change goes out."""
        if method == "setPermissionMode":
            stored.append(path.read_text(encoding="utf-8"))
        return await call(group, method, *args)

    modes.client.call = look
    assert await own_modes.give_back(modes.client, "c1", "m1")
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (FULL, {})
    path.write_text(stored[0], encoding="utf-8")
    await own_modes.sync(modes.client)
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (SUPERVISED, {})


@pytest.mark.parametrize("asked", [FULL, None])
async def test_a_message_after_a_lost_answer_starts_with_the_strictest_mode(
    modes: SimpleNamespace, asked: str | None
) -> None:
    """The change of a message can replace a pick too. The user then picks a looser mode again."""
    modes.chats[0]["permissionMode"] = EDITS
    modes.phone, modes.lost = [SUPERVISED], 1
    with pytest.raises(T3DisconnectedError):
        await turns.open_turn("user", _message(FULL))
    await turns.open_turn("user", replace(_message(), permission_mode=asked))
    assert (modes.started, own_modes._read()) == ([SUPERVISED], {})
    modes.chats[0]["status"] = "idle"
    await own_modes.pick(modes.client, "c1", FULL)
    await turns.open_turn("user", replace(_message(FULL), message_id="m3"))
    assert modes.started == [SUPERVISED, FULL]


async def test_a_pick_from_a_phone_while_the_strictest_mode_is_set_wins(modes: SimpleNamespace) -> None:
    """That pick is newer than the lost answer."""
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.lost = 1
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    modes.phone = [AUTO]
    await own_modes.sync(modes.client)
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (AUTO, {})


async def test_a_message_does_not_see_the_open_change_of_an_agent(modes: SimpleNamespace) -> None:
    """The change of an agent is not in doubt when its answer arrives while the message waits."""
    modes.chats[0]["permissionMode"] = AUTO
    changing, go_on = asyncio.Event(), asyncio.Event()
    call = modes.client.call

    async def slow(group: str, method: str, *args: Any) -> Any:
        """Hold the change of the agent."""
        if method == "setPermissionMode" and not changing.is_set():
            changing.set()
            await go_on.wait()
        return await call(group, method, *args)

    modes.client.call = slow
    agent = asyncio.create_task(own_modes.pick(modes.client, "c1", EDITS, True, expected=AUTO))
    await changing.wait()
    message = asyncio.create_task(own_modes.settle(modes.client, "c1", EDITS))
    await asyncio.sleep(0)
    go_on.set()
    await agent
    assert await message == EDITS
    assert (modes.changes, own_modes._read()) == ([EDITS], {})


async def test_the_tries_with_a_closed_client_end_quietly(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine closes its client when it stops. The debt stays for the next start."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    entry = own_modes._read()
    client = T3Client("http://127.0.0.1:9", "t")
    await client.close()
    problems: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: problems.append(context))
    assert not await own_modes.give_back(client, "c1", "m1")
    await _tries_end()
    gc.collect()
    await asyncio.sleep(0)
    assert (problems, own_modes._read()) == ([], entry)


@pytest.mark.parametrize("closed", [False, True])
async def test_the_client_tells_that_a_call_did_not_leave(closed: bool) -> None:
    """Only then is it sure that nothing changed."""
    async with T3Client("http://127.0.0.1:9", "t") as client:
        if closed:
            await client.close()
        with pytest.raises(T3DisconnectedError) as error:
            await client.call("threads", "list")
    assert error.value.reason == "not_sent"


async def test_the_tries_go_on_until_the_engine_closes_its_client(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new engine has a new client, so the tries with the old one must end. The debt stays for the new engine."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.fails = [_away() for _ in range(900)]
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    await asyncio.sleep(0.5)
    assert len(modes.fails) < 890
    assert len([task for task in own_modes._tasks if task.get_name().endswith("c1 m1")]) == 1
    modes.client.closed = True
    await _tries_end()
    assert list(own_modes._read()) == ["c1"]


@pytest.mark.parametrize("before", [(SUPERVISED, "unknown", ""), (FULL, SUPERVISED, "m1"), None])
@pytest.mark.parametrize("error", [T3RefusedError("refused", "has an active turn"), _away()], ids=["refused", "away"])
async def test_a_refused_pick_leaves_the_entry_of_before(
    modes: SimpleNamespace, before: tuple[str, str, str] | None, error: T3EngineError
) -> None:
    """Nothing changed, so a doubt stays a doubt and the next payment does not read the old mode as a pick."""
    modes.chats[0].update(permissionMode=FULL, status="running")
    if before is not None:
        own_modes.remember("c1", *before)
    stored = own_modes._read()
    modes.fails = [error]
    with pytest.raises(T3EngineError):
        await own_modes.pick(modes.client, "c1", SUPERVISED)
    assert (own_modes._read(), modes.changes) == (stored, [])


async def test_a_refused_pick_does_not_let_a_lost_answer_widen_the_next_message(modes: SimpleNamespace) -> None:
    """The CLI takes no other mode while the turn of a phone works."""
    own_modes.remember("c1", SUPERVISED, "unknown", "")
    modes.chats[0].update(permissionMode=FULL, status="running")
    with pytest.raises(T3RefusedError):
        await own_modes.pick(modes.client, "c1", SUPERVISED)
    modes.chats[0]["status"] = "idle"
    await own_modes.sync(modes.client)
    await turns.open_turn("user", _message())
    assert (modes.started, own_modes._read()) == ([SUPERVISED], {})


@pytest.mark.parametrize("path", ["message", "pick", "pick in a turn", "agent", "side chat"])
@pytest.mark.parametrize("trouble", ["none", "works", "refused", "lost", "stored"])
async def test_a_lost_answer_is_repaid_while_the_engine_lives(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, path: str, trouble: str
) -> None:
    """A phone can send the next message, so the chat must not wait for one in Skynet."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    modes.chats[0]["permissionMode"] = EDITS
    modes.phone, modes.lost, modes.switches = [SUPERVISED], 1, path == "pick in a turn"
    if path == "pick in a turn":
        modes.chats[0]["status"] = "running"
        own_modes.remember("c1", EDITS, EDITS, "m1")
    if path == "side chat":
        modes.chats[0].update(sideChat=True, parentId="main")
    with pytest.raises(T3DisconnectedError):
        if path == "message":
            await turns.open_turn("user", _message(FULL))
        elif path == "side chat":
            await own_modes.pick_for_side_chats(modes.client, "main", FULL)
        elif path == "agent":
            await own_modes.pick(modes.client, "c1", FULL, True, expected=EDITS)
        else:
            await own_modes.pick(modes.client, "c1", SUPERVISED if path == "pick in a turn" else FULL)
    assert own_modes._read()["c1"]["given"] == "unknown"
    write = own_modes._write
    if trouble == "works":
        modes.chats[0]["status"] = "running"
    elif trouble == "refused":
        modes.fails = [T3RefusedError("refused", "works in the background")] * 3
    elif trouble == "lost":
        modes.lost = 3
    elif trouble == "stored":
        monkeypatch.setattr(own_modes, "_write", Mock(side_effect=OSError("full")))
        asyncio.get_running_loop().call_later(0.05, monkeypatch.setattr, own_modes, "_write", write)
    asyncio.get_running_loop().call_later(0.05, modes.chats[0].update, {"status": "idle"})
    await _tries_end()
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (SUPERVISED, {})


async def test_a_change_that_is_refused_after_a_newer_pick_is_repaid(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first change replaced the pick, and the second one that sets it again does not happen."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    modes.chats[0]["permissionMode"], modes.phone = SUPERVISED, [FULL]
    call = modes.client.call

    async def refuse(group: str, method: str, *args: Any) -> Any:
        """Refuse the second change."""
        if method == "setPermissionMode" and len(modes.changes) == 1 and args[1] == FULL:
            modes.client.call = call
            raise T3RefusedError("refused", "has an active turn")
        return await call(group, method, *args)

    modes.client.call = refuse
    with pytest.raises(T3RefusedError):
        await turns.open_turn("user", _message(AUTO))
    assert modes.chats[0]["permissionMode"] == AUTO
    await _tries_end()
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (SUPERVISED, {})


async def test_the_tries_do_not_widen_a_turn_that_the_list_does_not_show_yet(modes: SimpleNamespace) -> None:
    """The tries get the lock directly after the send, and the list can still show an idle chat."""
    run = turns.EngineRun("user", _unwatched(), None)
    run.mode.given = SUPERVISED
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    modes.chats[0]["permissionMode"] = SUPERVISED
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    assert (modes.changes, own_modes.owes("c1")) == ([], True)


async def test_only_a_chat_in_doubt_refuses_a_message(modes: SimpleNamespace) -> None:
    """Nobody knows the mode that the message would get."""
    own_modes.remember("c1", SUPERVISED, "unknown", "")
    with pytest.raises(own_modes.HeldModeError):
        own_modes.check("c1")
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    own_modes.check("c1")


async def _lost_copy(modes: SimpleNamespace) -> None:
    """Copy a chat that owes its strictest mode, lose the answer, and end the tries before the copy shows.

    Args:
        modes: The fake engine.
    """
    real = modes.client.call

    async def call(group: str, method: str, *args: Any) -> Any:
        """Lose the answer of the copy."""
        if method == "fork":
            raise T3DisconnectedError("disconnected", "no answer")
        return await real(group, method, *args)

    modes.client.call = call
    own_modes.remember("c1", SUPERVISED, FULL, "m1")
    with pytest.raises(T3DisconnectedError):
        async with own_modes.copying(modes.client, "c1", "c2"):
            await modes.client.call("threads", "fork", {})
    await _tries_end()
    assert own_modes._read()["c2"] == {"own": SUPERVISED, "given": FULL, "message_id": ""}


@pytest.mark.parametrize("way", ["message", "pick", "start", "tries"])
async def test_a_copy_that_shows_late_still_gets_the_own_mode_of_the_chat(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """A list without the copy does not pay its debt, and nobody asks for it all the time."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    await _lost_copy(modes)
    with pytest.raises(own_modes.HeldModeError):
        await own_modes.settle(modes.client, "c2", FULL)
    modes.chats.insert(0, {**modes.chats[0], "id": "c2", "status": "idle", "permissionMode": FULL})
    if way == "message":
        async with own_modes.for_user(modes.client, "c2"):
            pass
    elif way == "pick":
        await own_modes.pick(modes.client, "c2", SUPERVISED)
    elif way == "start":
        await own_modes.sync(modes.client)
    else:
        assert await own_modes.give_back(modes.client, "c2", "")
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    assert "c2" not in own_modes._read()


async def test_an_engine_start_drops_the_debt_of_an_unknown_chat(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy was never made, so the entry has no use. The other chats get their modes."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    await _lost_copy(modes)
    await own_modes.sync(modes.client)
    assert own_modes._read() == {}
    assert modes.changes == [SUPERVISED]


async def test_an_engine_start_keeps_the_debt_of_a_chat_that_can_be_in_the_archive(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list shows without the archive when the archive does not answer. The user can restore the chat later."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    own_modes.remember("c1", SUPERVISED, FULL, "m1")
    chat = modes.chats.pop()
    modes.whole = False
    await own_modes.sync(modes.client)
    # The archive can need more than one wait.
    await asyncio.sleep(0.1)
    assert "c1" in own_modes._read()
    modes.chats.append(chat)
    modes.whole = True
    await _tries_end()
    assert chat["permissionMode"] == SUPERVISED
    assert own_modes._read() == {}


async def test_the_tries_for_an_unknown_chat_end_with_the_whole_list(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat that the whole list does not have may never show, so nothing looks for it all the time."""
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)
    own_modes.remember("c1", SUPERVISED, FULL, "m1")
    modes.chats.clear()
    modes.whole = False
    await own_modes.sync(modes.client)
    modes.whole = True
    await _tries_end()
    assert modes.changes == []


@pytest.mark.parametrize("case", ["missing", "no repair"])
async def test_a_refusal_does_not_tell_of_a_turn_that_does_not_work(modes: SimpleNamespace, case: str) -> None:
    """Nothing works in the chat, so the user has nothing to stop."""
    own_modes.remember("c1", SUPERVISED, "unknown", "m1")
    if case == "missing":
        modes.chats.clear()
    else:
        modes.fails = [T3RefusedError("refused", "no")]
    with pytest.raises(own_modes.HeldModeError) as error:
        await own_modes.settle(modes.client, "c1", None)
    assert error.value.message == own_modes._CHANGED


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the waits of a move and of a repair.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(own_modes, "_MOVE_SECONDS", 0.01)
    monkeypatch.setattr(own_modes, "_RETRY_SECONDS", 0.01)


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("lost", ["pick", "pick and start", "nothing"])
async def test_a_move_that_waits_leaves_only_with_the_repaired_mode(modes: SimpleNamespace, lost: str) -> None:
    """The other computer takes the mode of the chat, and Skynet cannot correct it there."""
    real = modes.client.call
    modes.chats[0]["status"] = "running"

    async def call(group: str, method: str, *args: Any) -> Any:
        """Lose the answer of the start, or lose a pick that the engine did not take."""
        if method == "setPermissionMode" and modes.lost:
            modes.lost -= 1
            raise T3DisconnectedError("disconnected", "no answer")
        result = await real(group, method, *args)
        if method == "start" and lost == "pick and start":
            raise T3DisconnectedError("disconnected", "no answer")
        return result

    modes.client.call = call
    with contextlib.suppress(T3DisconnectedError):
        await own_modes.move(modes.client, "start", "c1", "other")
    if lost != "nothing":
        modes.lost = 1
        with pytest.raises(T3EngineError):
            await own_modes.set_newest(modes.client, "c1", SUPERVISED, FULL)
    assert modes.moved == []
    modes.chats[0]["status"] = "idle"
    await _tries_end()
    assert modes.moved == [FULL if lost == "nothing" else SUPERVISED]


@pytest.mark.usefixtures("quick")
async def test_a_move_waits_until_a_limited_turn_gave_the_mode_back(modes: SimpleNamespace) -> None:
    """The chat leaves with the mode of the user, not with the mode of the turn."""
    modes.chats[0].update(status="running", permissionMode=SUPERVISED)
    own_modes.remember("c1", FULL, SUPERVISED, "m1")
    await own_modes.move(modes.client, "start", "c1", "other")
    modes.chats[0]["status"] = "idle"
    await _tries_end()
    assert modes.moved == [FULL]


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("entry", "result"),
    [((SUPERVISED, "unknown"), "ended"), ((FULL, SUPERVISED), SUPERVISED), (None, "ended")],
    ids=["doubt", "stricter than the own mode", "damaged file"],
)
async def test_a_move_that_is_held_too_long_does_not_hang(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, entry: tuple[str, str] | None, result: str
) -> None:
    """The user sees the end of the move. A stricter mode is safe to leave with."""
    monkeypatch.setattr(own_modes, "_HELD_SECONDS", 0.05)
    modes.chats[0]["status"] = "running"
    await own_modes.move(modes.client, "start", "c1", "other")
    if entry is None:
        (Path(own_modes.settings.local_state_dir) / own_modes.MODES_FILE).write_text("{", encoding="utf-8")
    else:
        own_modes.remember("c1", *entry, "m1")
        modes.chats[0]["permissionMode"] = SUPERVISED if entry[0] == FULL else FULL
    modes.fails = [T3RefusedError("refused", "no")] * 1000
    modes.chats[0]["status"] = "idle"
    async with asyncio.timeout(5):
        await asyncio.gather(*(task for task in own_modes._tasks if task.get_name().startswith("move ")))
    assert modes.moved == [result]
    modes.client.closed = True
    await _tries_end()


@pytest.mark.usefixtures("quick")
async def test_a_move_whose_request_cannot_be_read_does_not_hang(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine holds such a move also after a go, so the move ends with a reason."""
    monkeypatch.setattr(own_modes, "_HELD_SECONDS", 0.05)
    real = modes.client.call

    async def call(group: str, method: str, *args: Any) -> Any:
        """Hold the move for each step that would begin it."""
        if method == "proceed" and modes.waits and args[1] in ("start", "go"):
            return "held"
        return await real(group, method, *args)

    modes.client.call = call
    await own_modes.move(modes.client, "start", "c1", "other")
    try:
        async with asyncio.timeout(5):
            await asyncio.gather(*(task for task in own_modes._tasks if task.get_name().startswith("move ")))
    finally:
        modes.client.closed = True
    assert modes.moved == ["ended"]


async def test_an_engine_start_does_not_drop_the_debt_of_a_copy_on_its_way(modes: SimpleNamespace) -> None:
    """The page can copy a chat while a new engine still gets the stored modes."""
    own_modes.remember("c1", SUPERVISED, FULL, "m1")
    modes.chats[0]["status"] = "running"
    async with own_modes.copying(modes.client, "c1", "c2"):
        start = asyncio.create_task(own_modes.sync(modes.client))
        await asyncio.wait({start}, timeout=0.05)
        assert "c2" in own_modes._read()
        modes.client.closed = True
        modes.chats.append({**modes.chats[0], "id": "c2", "status": "running"})
    await start
    assert "c2" in own_modes._read()


@pytest.mark.parametrize("before", [None, (SUPERVISED, FULL, "")], ids=["new", "lost before"])
@pytest.mark.parametrize("error", [T3RefusedError("refused", "no"), _away()], ids=["refused", "not sent"])
async def test_a_copy_that_was_not_made_leaves_the_entry_of_before(
    modes: SimpleNamespace, error: T3EngineError, before: tuple[str, str, str] | None
) -> None:
    """A second try with the same id is refused when the first one made the copy, and that copy keeps its debt."""
    own_modes.remember("c1", AUTO, FULL, "m1")
    if before is not None:
        own_modes.remember("c2", *before)
    stored = own_modes._read()
    with pytest.raises(type(error)):
        async with own_modes.copying(modes.client, "c1", "c2"):
            raise error
    assert own_modes._read() == stored
    assert not own_modes._tasks


@pytest.mark.parametrize("new_chat", ["c1", "c2"])
async def test_a_copy_does_not_wait_for_a_busy_id(modes: SimpleNamespace, new_chat: str) -> None:
    """Two copies that wait for each other would never end."""
    async with own_modes.changing("c2"), asyncio.timeout(1):
        with pytest.raises(own_modes.HeldModeError):
            async with own_modes.copying(modes.client, "c1", new_chat):
                pass


@pytest.mark.parametrize(
    ("own", "given", "moves"),
    [(SUPERVISED, "unknown", False), (SUPERVISED, FULL, False), (FULL, SUPERVISED, True), (AUTO, AUTO, True)],
)
async def test_a_chat_moves_only_with_a_mode_that_the_user_allows(
    modes: SimpleNamespace, own: str, given: str, moves: bool
) -> None:
    """The other computer takes the mode that the chat has now, and nobody gives the own one back there."""
    own_modes.remember("c1", own, given, "m1")
    with contextlib.nullcontext() if moves else pytest.raises(own_modes.HeldModeError):
        own_modes.check_move("c1")


@pytest.mark.parametrize("turn", [_message(), _unwatched(mode=AUTO)], ids=["user", "unwatched"])
async def test_a_message_does_not_leave_while_the_chat_is_in_doubt(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, turn: turns.EngineTurn
) -> None:
    """The user picks a mode while the message starts, and the answer is lost."""
    modes.chats[0]["permissionMode"] = AUTO
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", turn))
    await held.wait()
    modes.lost = 1
    with pytest.raises(T3DisconnectedError):
        await own_modes.pick(modes.client, "c1", EDITS)
    go_on.set()
    with pytest.raises((own_modes.HeldModeError, turns.ChatBusyError)):
        await opening
    assert modes.started == []


async def test_the_mode_of_an_unwatched_turn_does_not_reach_side_chats(modes: SimpleNamespace) -> None:
    """A side chat has no stored mode, so nothing could give its own one back."""
    run = await turns.open_turn("user", _unwatched())
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert (modes.changes, modes.alone) == ([SUPERVISED, FULL], [True, True])


@pytest.mark.parametrize("unattended", [True, False])
async def test_only_the_users_change_reaches_side_chats(modes: SimpleNamespace, unattended: bool) -> None:
    """The real change of the mode is for one chat, and the user's one then goes to each side chat."""
    modes.chats.append(_chat("side", sideChat=True, parentId="c1", permissionMode=FULL))
    await turns.open_turn("user", replace(_unwatched(), unattended=unattended))
    assert [chat["permissionMode"] for chat in modes.chats] == [SUPERVISED, FULL if unattended else SUPERVISED]
    assert all(modes.alone)


async def test_the_real_change_of_the_mode_is_for_one_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's own way to the side chats does not know their limits."""
    monkeypatch.setattr(turns.settings, "local_state_dir", "")
    client: Any = SimpleNamespace(call=AsyncMock())
    account: Any = None
    await turns._update(client, "user", {"permissionMode": SUPERVISED}, _message(FULL), account, FULL)
    client.call.assert_awaited_once_with("turns", "setPermissionMode", "c1", FULL, True, SUPERVISED)


async def test_an_unwatched_turn_does_not_release_waiting_messages_into_its_mode(modes: SimpleNamespace) -> None:
    """T3 starts a held queue again after each message, and the waiting messages would get the mode of the turn."""
    modes.queued = [{"turnId": "t1"}]
    with pytest.raises(turns.ChatBusyError):
        await turns.open_turn("user", _unwatched())
    assert (modes.changes, modes.started, own_modes._read()) == ([], [], {})
    await turns.open_turn("user", _unwatched(mode=None))
    assert modes.started == [FULL]


@pytest.mark.parametrize("text", ["{", "[]", '{"c1": {"own": "approval-required"}}'], ids=["cut", "list", "entry"])
async def test_a_damaged_modes_file_stops_each_turn(modes: SimpleNamespace, text: str) -> None:
    """Nobody knows which chat still has the mode of an unwatched turn."""
    path = Path(turns.settings.local_state_dir) / own_modes.MODES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    for turn in (_message(), _unwatched()):
        with pytest.raises(T3RefusedError, match=own_modes.MODES_FILE):
            await turns.open_turn("user", turn)
    assert not await own_modes.give_back(modes.client, "c1", "m1")
    assert (modes.changes, modes.started, path.read_text(encoding="utf-8")) == ([], [], text)


async def test_a_message_is_refused_when_the_cli_keeps_the_mode(modes: SimpleNamespace) -> None:
    """Claude takes no other mode while it works, so the message must not wait in the queue."""
    await turns.open_turn("user", _unwatched())
    with pytest.raises(T3RefusedError, match="another permission mode"):
        await turns.open_turn("user", _message())
    assert modes.started == [SUPERVISED]


@pytest.mark.parametrize(
    ("own", "given", "asked", "used"),
    [
        (SUPERVISED, FULL, FULL, SUPERVISED),
        (FULL, SUPERVISED, SUPERVISED, SUPERVISED),
        (SUPERVISED, FULL, AUTO, AUTO),
    ],
    ids=["looser turn", "stricter turn", "a real choice"],
)
async def test_an_old_composer_does_not_choose_the_mode_of_the_unwatched_turn(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, own: str, given: str, asked: str, used: str
) -> None:
    """The composer can still show the mode of the turn. The stricter mode wins then."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    own_modes.remember("c1", own, given, "m1")
    modes.chats[0]["permissionMode"] = given
    await turns.open_turn("user", _message(asked))
    assert modes.started == [used]


async def test_the_users_own_change_during_the_turn_stays(modes: SimpleNamespace) -> None:
    """A later choice of the user wins over the stored mode, also after a new start."""
    await turns.open_turn("user", _unwatched())
    modes.chats[0].update(permissionMode=AUTO, status="idle")
    await own_modes.sync(modes.client)
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (AUTO, {})


async def test_the_end_of_an_older_turn_keeps_the_mode_of_a_newer_one(modes: SimpleNamespace) -> None:
    """Two schedules can follow each other before the first follower ends."""
    first = await turns.open_turn("user", _unwatched("m1"))
    modes.chats[0]["status"] = "idle"
    await turns.open_turn("user", _unwatched("m2"))
    assert first._restore is not None
    await first._restore()
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    assert own_modes._read()["c1"] == {"own": FULL, "given": SUPERVISED, "message_id": "m2"}


async def test_an_unwatched_turn_does_not_start_behind_another_turn(modes: SimpleNamespace) -> None:
    """Its mode would reach the turn that works, or the messages that wait."""
    modes.chats[0]["status"] = "running"
    with pytest.raises(turns.ChatBusyError):
        await turns.open_turn("user", _unwatched())
    assert (modes.changes, own_modes._read()) == ([], {})


def _hold(modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Stop a start after it gave the chat its mode, and before the engine gets the message.

    Args:
        modes: The fake engine.
        monkeypatch: Pytest's patcher.

    Returns:
        The event of the stop, and the one that lets the start go on.
    """
    held, go_on = asyncio.Event(), asyncio.Event()

    async def context(_client: Any, _username: str, _turn: Any, text: str, *_args: Any, **_options: Any) -> str:
        """Wait for the test."""
        held.set()
        await go_on.wait()
        return text

    monkeypatch.setattr(turns, "_with_context", context)
    return held, go_on


@pytest.mark.parametrize(("shown", "pick"), [(FULL, SUPERVISED), (SUPERVISED, FULL)])
async def test_a_pick_before_the_mode_of_a_starting_message_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, shown: str, pick: str
) -> None:
    """The start read the chat already, and the message has the older mode. The pick is not lost."""
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def accounts(_client: Any) -> list[EngineAccount]:
        """Stop the start before it reads the chat."""
        reading.set()
        await go_on.wait()
        return [CLAUDE]

    monkeypatch.setattr(turns, "sync", accounts)
    opening = asyncio.create_task(turns.open_turn("user", _message(shown)))
    await reading.wait()
    await own_modes.pick(modes.client, "c1", pick)
    go_on.set()
    await opening
    assert modes.started == [pick]
    assert modes.chats[0]["permissionMode"] == pick


@pytest.mark.parametrize(("shown", "pick"), [(FULL, SUPERVISED), (SUPERVISED, FULL), (None, SUPERVISED)])
async def test_a_pick_after_the_mode_of_a_starting_message_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, shown: str | None, pick: str
) -> None:
    """The other order: the message gave the chat its mode, and is not sent yet."""
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _message(shown)))
    await held.wait()
    await own_modes.pick(modes.client, "c1", pick)
    go_on.set()
    await opening
    assert modes.started == [pick]
    assert modes.chats[0]["permissionMode"] == pick


async def test_a_pick_between_the_read_and_the_change_is_not_lost(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pick waits for the change of the message, and is the later one."""
    checking, go_on, loop = asyncio.Event(), Event(), asyncio.get_running_loop()

    def allowed(mode: str, _account: Any) -> str:
        """Stop the start between its read and its change."""
        loop.call_soon_threadsafe(checking.set)
        go_on.wait(10)
        return mode

    monkeypatch.setattr(turns, "_allowed_mode", allowed)
    held, send = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _message(AUTO)))
    await checking.wait()
    picking = asyncio.create_task(own_modes.pick(modes.client, "c1", SUPERVISED))
    await asyncio.sleep(0.05)
    go_on.set()
    await held.wait()
    await picking
    send.set()
    await opening
    assert modes.changes == [AUTO, SUPERVISED]
    assert modes.started == [SUPERVISED]


async def test_a_pick_from_a_phone_during_the_start_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A phone talks to the engine itself, so only the chat's own mode shows the pick."""
    settle = own_modes.settle

    async def then_pick(*args: Any, **options: Any) -> str | None:
        """Change the mode in the engine after the first read."""
        modes.chats[0]["permissionMode"] = SUPERVISED
        return await settle(*args, **options)

    monkeypatch.setattr(own_modes, "settle", then_pick)
    await turns.open_turn("user", _message(FULL))
    assert modes.started == [SUPERVISED]


@pytest.mark.parametrize("turn", [_message(AUTO), _unwatched(mode=AUTO)], ids=["user", "unwatched"])
async def test_a_stricter_pick_from_a_phone_between_the_read_and_the_change_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, turn: turns.EngineTurn
) -> None:
    """The engine puts the pick back. The turn, its chat and the side chats then have that mode."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    modes.chats.append(_chat("side", sideChat=True, parentId="c1", permissionMode=FULL))
    modes.phone = [SUPERVISED]
    run = await turns.open_turn("user", turn)
    assert (modes.started, run.mode.given) == ([SUPERVISED], SUPERVISED)
    assert modes.chats[1]["permissionMode"] == (FULL if turn.unattended else SUPERVISED)
    modes.chats[0]["status"] = "idle"
    if run._restore is not None:
        await run._restore()
    assert modes.chats[0]["permissionMode"] == SUPERVISED


@pytest.mark.parametrize("late", ["before the send", "after the turn"])
async def test_a_stricter_pick_from_a_phone_survives_the_other_changes(modes: SimpleNamespace, late: str) -> None:
    """Skynet also changes the mode directly before the send, and when it gives the own mode back."""
    turn = _unwatched(mode="auto-accept-edits")
    run = turns.EngineRun("user", turn, None)
    run.mode.given = turn.permission_mode
    modes.phone = [SUPERVISED]
    if late == "before the send":
        await run.keep_limit(modes.client)
    else:
        run.mode.over = True
        own_modes.remember("c1", FULL, "auto-accept-edits", "m1")
        modes.chats[0]["permissionMode"] = "auto-accept-edits"
        assert await own_modes.give_back(modes.client, "c1", "m1")
    assert modes.chats[0]["permissionMode"] == SUPERVISED


@pytest.mark.parametrize("path", ["start", "before the send"])
@pytest.mark.parametrize(
    ("phone", "used"), [(SUPERVISED, SUPERVISED), (EDITS, EDITS), (AUTO, EDITS)], ids=["stricter", "equal", "looser"]
)
async def test_a_pick_from_a_phone_during_the_change_for_a_limited_turn_is_the_own_mode(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, path: str, phone: str, used: str
) -> None:
    """The chat had full access. The change replaces the pick, so only the engine's answer still knows it."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    if path == "before the send":
        modes.chats[0]["permissionMode"] = EDITS
        held, go_on = _hold(modes, monkeypatch)
        opening = asyncio.create_task(turns.open_turn("user", _from_agent(EDITS, EDITS)))
        await held.wait()
        modes.chats[0]["permissionMode"] = FULL
        modes.phone = [phone]
        go_on.set()
        run = await opening
    else:
        modes.phone = [phone]
        run = await turns.open_turn("user", _from_agent(EDITS, EDITS))
    assert (modes.started, run.mode.given) == ([used], used)
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == phone
    assert own_modes._read() == {}


async def test_a_looser_pick_from_a_phone_before_the_send_is_the_own_mode(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat showed the mode of the turn, so another mode is newer than the stored one."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    modes.chats[0]["permissionMode"] = AUTO
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _from_agent()))
    await held.wait()
    modes.chats[0]["permissionMode"] = FULL
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == FULL


@pytest.mark.parametrize("newest", ["Skynet", "phone"])
async def test_the_newest_of_a_pick_in_skynet_and_one_on_a_phone_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, newest: str
) -> None:
    """Both come while a limited turn starts. The pick in Skynet waits, and the change replaces the one on the phone."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    held, go_on = _hold(modes, monkeypatch)
    if newest == "Skynet":
        modes.phone = [AUTO]
    opening = asyncio.create_task(turns.open_turn("user", _from_agent()))
    await held.wait()
    await own_modes.pick(modes.client, "c1", EDITS)
    if newest == "phone":
        modes.chats[0]["permissionMode"] = FULL
        modes.phone = [AUTO]
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == (EDITS if newest == "Skynet" else AUTO)


@pytest.mark.parametrize("phone", [SUPERVISED, FULL, AUTO], ids=["stricter", "looser", "equal"])
async def test_a_pick_from_a_phone_during_the_change_for_a_message_of_the_user_wins(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, phone: str
) -> None:
    """It is newer than the mode of the message. The side chats get it too."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    modes.chats[0]["permissionMode"] = EDITS
    modes.chats.append(_chat("side", sideChat=True, parentId="c1", permissionMode=EDITS))
    modes.phone = [phone]
    run = await turns.open_turn("user", _message(AUTO))
    assert (modes.started, run.mode.given) == ([phone], phone)
    assert modes.chats[1]["permissionMode"] == phone


async def test_a_pick_from_a_phone_during_the_change_obeys_the_organization(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone does not know that the organization turned Auto off."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: SUPERVISED if mode == AUTO else mode)
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.phone = [AUTO]
    run = await turns.open_turn("user", _message(EDITS))
    assert (modes.started, run.mode.given) == ([SUPERVISED], SUPERVISED)


@pytest.mark.parametrize("phone", [SUPERVISED, FULL, AUTO])
@pytest.mark.parametrize("shown", [EDITS, AUTO], ids=["the mode of the turn", "its own mode"])
async def test_a_pick_from_a_phone_while_the_own_mode_comes_back_wins(
    modes: SimpleNamespace, shown: str, phone: str
) -> None:
    """The chat shows the mode of the turn, or its own one already after a start that failed."""
    own_modes.remember("c1", AUTO, EDITS, "m1")
    modes.chats[0]["permissionMode"] = shown
    modes.phone = [phone]
    assert await own_modes.give_back(modes.client, "c1", "m1")
    assert modes.chats[0]["permissionMode"] == phone
    assert own_modes._read() == {}


async def test_a_message_does_not_widen_a_pick_that_comes_while_the_own_mode_comes_back(
    modes: SimpleNamespace,
) -> None:
    """The message came before the pick on the phone."""
    own_modes.remember("c1", AUTO, EDITS, "m1")
    modes.chats[0]["permissionMode"] = EDITS
    modes.phone = [SUPERVISED]
    await turns.open_turn("user", _message(FULL))
    assert modes.started == [SUPERVISED]


@pytest.mark.parametrize("phone", [SUPERVISED, FULL])
async def test_a_pick_from_a_phone_wins_over_an_agent_that_changes_the_mode(modes: SimpleNamespace, phone: str) -> None:
    """The agent did not see the pick, so its change is refused and the chat keeps the pick."""
    modes.chats[0]["permissionMode"] = EDITS
    modes.phone = [phone]
    with pytest.raises(own_modes.ChangedModeError):
        await own_modes.pick(modes.client, "c1", AUTO, True, expected=EDITS)
    assert modes.chats[0]["permissionMode"] == phone


async def test_a_cancelled_start_keeps_a_pick_from_a_phone(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change is on its way, and its answer tells the pick. Two cancels do not stop the wait for it."""
    monkeypatch.setattr(turns, "_allowed_mode", lambda mode, _account: mode)
    changing, go_on = asyncio.Event(), asyncio.Event()
    call = modes.client.call

    async def slow(group: str, method: str, *args: Any) -> Any:
        """Hold the first change."""
        if method == "setPermissionMode" and not changing.is_set():
            changing.set()
            await go_on.wait()
        return await call(group, method, *args)

    modes.client.call = slow
    modes.phone = [AUTO]
    opening = asyncio.create_task(turns.open_turn("user", _unwatched()))
    await changing.wait()
    for _ in range(2):
        opening.cancel()
        await asyncio.sleep(0)
    assert not opening.done()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await opening
    async with own_modes.lock("c1"):
        assert modes.chats[0]["permissionMode"] == AUTO
    assert (modes.started, own_modes._read()) == ([], {})


@pytest.mark.parametrize("mode", [SUPERVISED, EDITS])
async def test_a_change_without_an_answer_leaves_the_strictest_mode(modes: SimpleNamespace, mode: str) -> None:
    """The change can have replaced a pick that nobody knows, so the chat does not get its looser mode back."""
    call = modes.client.call

    async def lost(group: str, method: str, *args: Any) -> Any:
        """Lose the answer of the first change."""
        answer = await call(group, method, *args)
        if method == "setPermissionMode" and len(modes.changes) == 1:
            raise T3DisconnectedError("disconnected", "Gone.")
        return answer

    modes.client.call = lost
    with pytest.raises(T3DisconnectedError):
        await turns.open_turn("user", _unwatched(mode=mode))
    assert (modes.chats[0]["permissionMode"], modes.started) == (SUPERVISED, [])
    assert own_modes._read() == {}


@pytest.mark.parametrize("own", [FULL, SUPERVISED])
async def test_a_looser_pick_waits_for_the_end_of_an_unwatched_turn(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    """The user's pick is for the chat and not for the turn that Skynet starts. It is not lost."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = own
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _unwatched()))
    await held.wait()
    await own_modes.pick(modes.client, "c1", AUTO)
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    await own_modes.pick(modes.client, "c1", FULL)
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == FULL
    assert own_modes._read() == {}


async def test_a_stricter_pick_reaches_an_unwatched_turn(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn must not run wider than the pick, and the chat keeps the pick after it."""
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _unwatched(mode=AUTO)))
    await held.wait()
    await own_modes.pick(modes.client, "c1", SUPERVISED)
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == SUPERVISED


def _from_agent(mode: str = SUPERVISED, ceiling: str = SUPERVISED) -> turns.EngineTurn:
    """Return a message of an outside agent.

    Args:
        mode: The mode that the chat had when the agent sent it.
        ceiling: The loosest mode that the user approved for the agent.

    Returns:
        The turn.
    """
    return turns.EngineTurn(chat_id="c1", message_id="agent", text="go", permission_mode=mode, ceiling=ceiling)


@pytest.mark.parametrize("chat_id", ["c1", "new"])
async def test_the_mode_of_an_agent_stays_under_its_ceiling(modes: SimpleNamespace, chat_id: str) -> None:
    """The chat is wider, or the message asks for more. The chat of the user gets its own mode back."""
    created: list[str] = []
    turn = replace(_from_agent(FULL, AUTO), chat_id=chat_id)
    with pytest.MonkeyPatch.context() as patch:

        async def create(_client: Any, _username: str, _turn: Any, _account: Any, mode: str) -> str:
            """Add the chat."""
            created.append(mode)
            modes.chats.insert(0, _chat(chat_id, permissionMode=mode))
            return "go"

        patch.setattr(turns, "_create", create)
        run = await turns.open_turn("user", replace(turn, model={"account": CLAUDE.engine_id, "model": "opus"}))
    assert (modes.started, created) == ([AUTO], [] if chat_id == "c1" else [AUTO])
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == (FULL if chat_id == "c1" else AUTO)
    assert own_modes._read() == {}


@pytest.mark.parametrize("early", [True, False])
async def test_a_looser_pick_does_not_widen_the_message_of_an_agent(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, early: bool
) -> None:
    """The pick comes before or after the message gets its mode. It waits for the end of the turn."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = SUPERVISED
    held, go_on = _hold(modes, monkeypatch)
    if early:
        reading = asyncio.Event()

        async def accounts(_client: Any) -> list[EngineAccount]:
            """Stop the start before it reads the chat."""
            reading.set()
            await go_on.wait()
            return [CLAUDE]

        monkeypatch.setattr(turns, "sync", accounts)
        held = reading
    opening = asyncio.create_task(turns.open_turn("user", _from_agent(ceiling=AUTO)))
    await held.wait()
    await own_modes.pick(modes.client, "c1", FULL)
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    await own_modes.pick(modes.client, "c1", AUTO)
    await own_modes.pick(modes.client, "c1", FULL)
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == FULL


@pytest.mark.parametrize(
    ("pick", "phone", "used", "after"),
    [(FULL, None, AUTO, FULL), (SUPERVISED, None, SUPERVISED, SUPERVISED), (FULL, SUPERVISED, SUPERVISED, SUPERVISED)],
    ids=["looser", "stricter", "stricter on a phone after a looser one"],
)
async def test_a_pick_during_the_next_message_of_an_agent_is_not_lost(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, pick: str, phone: str | None, used: str, after: str
) -> None:
    """A turn of the agent works, so a looser pick waits. The next message must not store the old mode over it."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = AUTO
    first = await turns.open_turn("user", _from_agent(AUTO, AUTO))
    settle = own_modes.settle

    async def then_pick(*args: Any, **options: Any) -> str | None:
        """Pick the mode after the message passed the check of the chat."""
        asked = await settle(*args, **options)
        await own_modes.pick(modes.client, "c1", pick)
        if phone is not None:
            modes.chats[0]["permissionMode"] = phone
        return asked

    monkeypatch.setattr(own_modes, "settle", then_pick)
    second = await turns.open_turn("user", replace(_from_agent(AUTO, AUTO), message_id="agent-2"))
    assert modes.started == [AUTO, used]
    assert first._restore is not None
    assert second._restore is not None
    await first._restore()
    assert modes.chats[0]["permissionMode"] == used
    modes.chats[0]["status"] = "idle"
    await second._restore()
    assert modes.chats[0]["permissionMode"] == after
    assert own_modes._read() == {}


async def test_a_looser_mode_from_a_phone_does_not_replace_a_stricter_pick_that_waits(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing tells which of the two is newer, so the chat gets the stricter one after the turn."""
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", _from_agent()))
    await held.wait()
    await own_modes.pick(modes.client, "c1", FULL)
    modes.chats[0]["permissionMode"] = AUTO
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == AUTO


@pytest.mark.parametrize("turn", [_from_agent(), _unwatched()], ids=["agent", "unwatched"])
async def test_a_looser_mode_from_a_phone_is_taken_back_before_the_send(
    modes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, turn: turns.EngineTurn
) -> None:
    """A phone talks to the engine itself, so the check directly before the send reads the chat again."""
    modes.chats[0]["permissionMode"] = SUPERVISED
    held, go_on = _hold(modes, monkeypatch)
    opening = asyncio.create_task(turns.open_turn("user", turn))
    await held.wait()
    modes.chats[0]["permissionMode"] = FULL
    go_on.set()
    run = await opening
    assert modes.started == [SUPERVISED]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert modes.chats[0]["permissionMode"] == FULL


async def test_an_agent_does_not_change_the_mode_of_a_working_turn(modes: SimpleNamespace) -> None:
    """The user's turn keeps its mode, and the message of the agent does not wait behind it with a wider one."""
    modes.switches = True
    modes.chats[0]["status"] = "running"
    with pytest.raises(turns.ChatBusyError):
        await turns.open_turn("user", _from_agent())
    assert (modes.started, modes.changes, own_modes._read()) == ([], [], {})


@pytest.mark.parametrize("turn", [_from_agent(), _unwatched()], ids=["agent", "unwatched"])
async def test_a_wider_message_of_the_user_does_not_widen_a_working_turn(
    modes: SimpleNamespace, turn: turns.EngineTurn
) -> None:
    """The message waits with the same words as for another mode, and one with the mode of the turn goes."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = SUPERVISED
    _run = await turns.open_turn("user", turn)
    with pytest.raises(own_modes.HeldModeError):
        await turns.open_turn("user", _message(FULL))
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    await turns.open_turn("user", _message(SUPERVISED))
    assert modes.started == [SUPERVISED, SUPERVISED]


async def test_the_ceiling_of_an_agent_outlives_the_app(modes: SimpleNamespace) -> None:
    """The engine continues the turn after a restart, and a looser pick still waits for its end."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = SUPERVISED
    await turns.open_turn("user", _from_agent())
    own_modes._turns.clear()
    await own_modes.pick(modes.client, "c1", FULL)
    assert modes.chats[0]["permissionMode"] == SUPERVISED
    modes.chats[0]["status"] = "idle"
    await own_modes.sync(modes.client)
    assert (modes.chats[0]["permissionMode"], own_modes._read()) == (FULL, {})


@pytest.mark.parametrize("pick", [SUPERVISED, AUTO])
async def test_a_stricter_pick_reaches_the_side_chats_during_an_unwatched_turn(
    modes: SimpleNamespace, pick: str
) -> None:
    """The chat itself has the strictest mode already, and its side chat must not keep full access."""
    modes.switches = True
    modes.chats += [
        _chat("side", sideChat=True, parentId="c1", permissionMode=FULL),
        _chat("fork", sideChat=False, parentId="c1", permissionMode=FULL),
        _chat("other", sideChat=True, parentId="c2", permissionMode=FULL),
    ]
    run = await turns.open_turn("user", _unwatched())
    await own_modes.pick(modes.client, "c1", pick)
    assert [chat["permissionMode"] for chat in modes.chats] == [SUPERVISED, pick, FULL, FULL]
    modes.chats[0]["status"] = "idle"
    assert run._restore is not None
    await run._restore()
    assert [chat["permissionMode"] for chat in modes.chats] == [pick, pick, FULL, FULL]


async def test_a_looser_pick_for_the_chat_waits_in_a_side_chat_with_an_unwatched_turn(modes: SimpleNamespace) -> None:
    """The pick is for the side chats too, and each turn keeps its own limit."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.chats.append(_chat("side", sideChat=True, parentId="c1", status="running"))
    own_modes.remember("side", SUPERVISED, SUPERVISED, "agent")
    await own_modes.pick(modes.client, "c1", FULL)
    assert [chat["permissionMode"] for chat in modes.chats] == [FULL, SUPERVISED]
    assert own_modes._read()["side"]["own"] == FULL
    await own_modes.pick(modes.client, "c1", AUTO, True)
    assert own_modes._read()["side"]["own"] == FULL


@pytest.mark.parametrize("mode", [FULL, AUTO])
async def test_the_mode_of_a_message_waits_in_a_side_chat_with_an_unwatched_turn(
    modes: SimpleNamespace, mode: str
) -> None:
    """The composer's pick is for the side chats too, and a turn in one of them keeps its own limit."""
    modes.switches = True
    modes.chats[0]["permissionMode"] = SUPERVISED
    modes.chats += [
        _chat("busy", sideChat=True, parentId="c1", status="running"),
        _chat("idle", sideChat=True, parentId="c1"),
    ]
    own_modes.remember("busy", SUPERVISED, SUPERVISED, "agent")
    await turns.open_turn("user", _message(mode))
    assert [chat["permissionMode"] for chat in modes.chats] == [mode, SUPERVISED, mode]
    assert own_modes._read()["busy"]["own"] == mode


@pytest.mark.parametrize("reason", ["starts", "works", "debt", "mode", "gone"])
async def test_a_change_with_an_expected_mode_needs_an_idle_chat_with_it(modes: SimpleNamespace, reason: str) -> None:
    """An outside agent saw the chat earlier, and everything after that wins."""
    starting = own_modes.TurnMode("c1", "m1", limited=False)
    starting.over = reason != "starts"
    if reason == "works":
        modes.chats[0]["status"] = "waiting"
    if reason == "debt":
        own_modes.remember("c1", AUTO, FULL, "m1")
    if reason == "gone":
        modes.chats.clear()
    with pytest.raises(own_modes.ChangedModeError):
        await own_modes.pick(modes.client, "c1", SUPERVISED, True, expected=AUTO if reason == "mode" else FULL)
    assert modes.changes == []


async def test_a_pick_for_an_idle_chat_ends_its_debt(modes: SimpleNamespace) -> None:
    """No turn works, so nothing waits and no older mode comes back."""
    own_modes.remember("c1", AUTO, SUPERVISED, "m1")
    await own_modes.pick(modes.client, "c1", FULL)
    assert modes.chats[0]["permissionMode"] == FULL
    assert own_modes._read() == {}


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
    answer.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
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
    pasted = 'run this\n\n<skynet_context id="0123456789ab">\nx\n</skynet_context>'
    path = "/data/rows.csv is the dataset"
    for text, locale in (("hello", "he"), ("/compact", "he"), ("scheduled", None), (f"/{pasted}", "he"), (path, "he")):
        await turns.open_turn("user", turns.EngineTurn("c1", "m1", text, wizard_state=form, locale=locale))
    hello, command, _, copied, file = (message["text"] for message in engine.sent)
    # The chat must not hide a part of the user's message.
    assert own_text(copied) == copied
    assert "&lt;/skynet_context>" in copied
    assert hello.startswith("hello\n\n<skynet_context")
    assert "reply_language: Hebrew" in hello
    assert command == "/compact"
    # A path also starts with a slash.
    assert file.startswith(f"{path}\n\n<skynet_context")
    assert screens == [("c1", "m1", form, "he")] * 4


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


class _Sends:
    """An engine whose answer to each message the test gives."""

    def __init__(self) -> None:
        """Start with no message."""
        self.texts: list[str] = []
        self.arrived = asyncio.Event()
        self.answers: list[asyncio.Future[None]] = []

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Hold each message until its answer."""
        if (group, method) == ("threads", "list"):
            return [_listed("c1")]
        if (group, method) != ("turns", "send"):
            return {"activeTurnId": None, "queued": [], "messages": []}
        answer: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.texts.append(args[1]["text"])
        self.answers.append(answer)
        self.arrived.set()
        await answer
        return None

    @contextlib.asynccontextmanager
    async def stream(self, _chat_id: str) -> AsyncGenerator[AsyncGenerator[dict[str, Any]]]:
        """Give no change of the chat."""

        async def updates() -> AsyncGenerator[dict[str, Any]]:
            """End at once."""
            for update in ():
                yield update

        yield updates()

    async def next(self) -> asyncio.Future[None]:
        """Wait for the next message and return its answer."""
        async with asyncio.timeout(5):
            await self.arrived.wait()
        self.arrived.clear()
        return self.answers[-1]


@pytest.fixture
def sends(engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> _Sends:
    """Send through the real follower. One command of the chat ended, and the agent does not know it.

    Args:
        engine: The fake engine of the other parts.
        monkeypatch: Pytest's patcher.

    Returns:
        The engine.
    """
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(database)
    monkeypatch.setattr(_Backend, "engine", database)
    made = _Sends()
    engine.client.call, engine.client.stream = made.call, made.stream
    monkeypatch.setattr(turns.EngineRun, "start", _START)
    monkeypatch.setattr(turns.EngineRun, "_find", AsyncMock(return_value="t1"))
    monkeypatch.setattr(turns.EngineRun, "_read", AsyncMock(return_value=True))
    monkeypatch.setattr(background_calls, "_UNREAD_CLI_ENDS", {"c1": [{"command": "make docs"}]})
    return made


def _open(message_id: str) -> asyncio.Task[turns.EngineRun]:
    """Send one message of the user.

    Args:
        message_id: The message.

    Returns:
        The send.
    """
    return asyncio.create_task(turns.open_turn("user", turns.EngineTurn("c1", message_id, "hello", locale="en")))


async def test_a_refused_message_leaves_the_notice_for_the_next_one(sends: _Sends) -> None:
    """The agent gets a notice only with a message that the engine took."""
    for error in (T3RefusedError("refused", "No."), T3DisconnectedError("disconnected", "Gone.")):
        refused = _open("m1")
        (await sends.next()).set_exception(error)
        with pytest.raises(type(error)):
            await refused
    for message_id in ("m2", "m3"):
        taken = _open(message_id)
        (await sends.next()).set_result(None)
        await taken
    assert ["make docs" in text for text in sends.texts] == [True, True, True, False]


async def test_a_stop_of_a_waiting_message_leaves_its_notice(
    sends: _Sends, engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent never got the message, so the next one carries the notice again."""
    monkeypatch.setattr(turn_context, "_UNTOLD", {})
    sent = _open("m1")
    (await sends.next()).set_result(None)
    run = await sent
    run.turn_id, run.finished = "t1", False
    run._placed.set()
    call = engine.client.call
    engine.client.call = AsyncMock(return_value={"queued": [{"turnId": "t1", "text": sends.texts[0]}]})
    await run.stop()
    engine.client.call.assert_awaited_with("turns", "cancelQueued", "c1", "t1")
    engine.client.call = call
    for message_id in ("m2", "m3"):
        taken = _open(message_id)
        (await sends.next()).set_result(None)
        await taken
    assert ["make docs" in text for text in sends.texts] == [True, True, False]


@pytest.mark.parametrize("cancelled", [False, True])
async def test_two_messages_at_the_same_time_carry_a_notice_one_time(sends: _Sends, cancelled: bool) -> None:
    """The second message waits for the answer to the first, also when nobody waits for the first."""
    first = _open("m1")
    answer = await sends.next()
    second = _open("m2")
    if cancelled:
        first.cancel()
    await asyncio.sleep(0.05)
    assert len(sends.texts) == 1
    answer.set_result(None)
    (await sends.next()).set_result(None)
    await asyncio.gather(first, second, return_exceptions=True)
    assert first.cancelled() is cancelled
    assert ["make docs" in text for text in sends.texts] == [True, False]


async def test_a_message_that_fails_first_gives_its_notice_to_the_waiting_one(sends: _Sends) -> None:
    """The first message is cancelled and refused, so the second one carries the notice."""
    first = _open("m1")
    answer = await sends.next()
    second = _open("m2")
    first.cancel()
    await asyncio.sleep(0.05)
    answer.set_exception(T3RefusedError("refused", "No."))
    (await sends.next()).set_result(None)
    await asyncio.gather(first, second, return_exceptions=True)
    assert ["make docs" in text for text in sends.texts] == [True, True]
    assert background_calls._UNREAD_CLI_ENDS == {}


@pytest.mark.parametrize("taken", [True, False])
async def test_a_refused_message_gives_the_screen_back(
    sends: _Sends, monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    """The agent never got the message, so its tools stay on the screen of before."""
    undo = Mock()
    monkeypatch.setattr(turns, "get_chat_tools", lambda: SimpleNamespace(set_screen=lambda *_args, **_choices: undo))
    sent = _open("m1")
    answer = await sends.next()
    if taken:
        sent.cancel()
        answer.set_result(None)
    else:
        answer.set_exception(T3RefusedError("refused", "No."))
    await asyncio.gather(sent, return_exceptions=True)
    assert undo.call_count == (0 if taken else 1)


async def test_a_message_that_never_leaves_gives_the_screen_back(
    sends: _Sends, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure before the send also keeps the screen of before."""
    undo = Mock()
    monkeypatch.setattr(turns, "get_chat_tools", lambda: SimpleNamespace(set_screen=lambda *_args, **_choices: undo))
    monkeypatch.setattr(turns, "_with_context", AsyncMock(side_effect=T3RefusedError("refused", "No.")))
    with pytest.raises(T3RefusedError):
        await _open("m1")
    undo.assert_called_once_with()


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_a_chat_without_a_project_works_in_the_linux_system(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chat gets a Linux folder and Skynet's tools. A folder of Windows is refused."""
    home = turn_on(monkeypatch, tmp_path)
    server = {"url": "http://127.0.0.1:4321/chats/new/mcp", "token": "made-up"}
    monkeypatch.setattr(turns, "tool_server_for", AsyncMock(return_value=server))
    monkeypatch.setattr(turns, "get_chat_tools", lambda: SimpleNamespace(renew=AsyncMock()))
    create = AsyncMock(return_value=True)
    monkeypatch.setattr(turns, "create_chat", create)
    turn = turns.EngineTurn(chat_id="new", message_id="m1", text="hello", model=_chat()["model"])
    await turns.open_turn("user", turn)
    assert create.await_args is not None
    made = create.await_args.args[2]
    assert made["folder"] == str(home / ".skynet" / "engine" / "scratch" / "new")
    assert made["toolServer"] == server
    with pytest.raises(T3RefusedError, match="on Windows"):
        await turns.open_turn("user", replace(turn, folder="C:\\code\\app"))
    (tmp_path / "broken").touch()
    with pytest.raises(T3RefusedError, match="did not make"):
        await turns.open_turn("user", turn)
    assert create.await_count == 1
