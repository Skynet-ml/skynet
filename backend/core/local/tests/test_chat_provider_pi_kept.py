"""Test Pi processes that stay up for background work after the reply."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from core.local.chat_providers import kept_clis, pi
from core.local.chat_providers.base import (
    ApprovalRequested,
    BackgroundEnded,
    ChatMode,
    McpEndpoint,
    SessionConfig,
    TextDelta,
    ToolFinished,
    TurnCompleted,
    TurnOptions,
)
from core.local.tests import test_chat_provider_pi as fakes
from core.local.tests.test_chat_provider_codex import _next, _until

fake_pi = fakes.fake_pi
_SESSION = "/sessions/new.jsonl"


class _Kept:
    """A chat on the fake Pi, with a record of what comes after its reply."""

    def __init__(self, tmp_path: Path, binary: Path) -> None:
        """Remember the fake CLI.

        Args:
            tmp_path: The test's folder.
            binary: The fake ``pi``.
        """
        self.tmp_path = tmp_path
        self.binary = str(binary)
        self.scenario = "opentool"
        self.ends: list[Any] = []
        self.wakes: list[int] = []

    def config(self, **extra: Any) -> SessionConfig:
        """Build a config that may keep Pi.

        Args:
            **extra: Other ``SessionConfig`` fields.

        Returns:
            The config.
        """
        config = fakes._config(self.tmp_path, self.scenario, keep_alive=True, on_background_end=self.ends.extend)
        return replace(config, **{"on_wake": lambda: self.wakes.append(1), **extra})

    async def turn(self, config: SessionConfig, prompt: str = "hi") -> list[Any]:
        """Run one turn on a new session, as each chat turn does.

        Args:
            config: The turn's config.
            prompt: The user's message.

        Returns:
            The events.
        """
        session = pi.PiChatSession(self.binary)
        try:
            return [event async for event in session.run_turn(config, prompt)]
        finally:
            await session.close()

    def sent(self) -> list[str]:
        """Read the prompts and commands that Pi got.

        Returns:
            The messages.
        """
        return [line["message"] for line in fakes._raw_log(self.tmp_path) if line.get("type") == "prompt"]


@pytest.fixture
async def chat(tmp_path: Path, fake_pi: Path) -> AsyncIterator[_Kept]:
    """Give a chat, and leave no kept Pi.

    Args:
        tmp_path: The test's folder.
        fake_pi: The fake ``pi``.

    Yields:
        The chat.
    """
    yield _Kept(tmp_path, fake_pi)
    kept_clis.kill_all()
    await asyncio.gather(*kept_clis.closing, return_exceptions=True)


def _text(events: list[Any]) -> str:
    """Join the reply's text.

    Args:
        events: The turn's events.

    Returns:
        The text.
    """
    return "".join(event.text for event in events if isinstance(event, TextDelta))


@pytest.mark.parametrize("scenario", ["opentool", "asyncrun"])
@pytest.mark.parametrize(("word", "outcome"), [("0", "completed"), ("3", "failed")])
async def test_the_work_ends_after_the_reply(chat: _Kept, scenario: str, word: str, outcome: str) -> None:
    """An open tool and a background subagent run keep Pi, and their end reaches the chat.

    Args:
        chat: The chat.
        scenario: The work that stays open.
        word: The fake's exit code.
        outcome: The outcome that the chat shows.
    """
    chat.scenario = scenario
    events = await chat.turn(chat.config())
    [row] = [event for event in events if isinstance(event, ToolFinished)]
    assert (row.call_id, row.background, row.stoppable) == ("o1", True, False)
    assert events[-1] == TurnCompleted(_SESSION)
    assert len(kept_clis.kept) == 1
    _next(chat.tmp_path, word)
    await _until(lambda: bool(chat.ends))
    assert [(end.call_id, end.outcome) for end in chat.ends] == [("o1", outcome)]


async def test_a_run_that_ended_before_its_call_does_not_keep_pi(chat: _Kept) -> None:
    """The end of a very short run comes before the tool result and still closes the row.

    Args:
        chat: The chat.
    """
    chat.scenario = "asyncearly"
    events = await chat.turn(chat.config())
    assert [(e.call_id, e.outcome) for e in events if isinstance(e, BackgroundEnded)] == [("o1", "completed")]
    assert not kept_clis.kept


async def test_pi_replies_by_itself_and_the_work_goes_on(chat: _Kept) -> None:
    """The kept Pi wakes one turn for its own reply, and stays for the work after it.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    [entry] = kept_clis.kept.values()
    _next(chat.tmp_path, "turn")
    await _until(lambda: bool(chat.wakes))
    woken = await chat.turn(chat.config(resume_id=_SESSION, wake=True), "")
    assert _text(woken) == "by itself"
    assert woken[-1] == TurnCompleted(_SESSION)
    [again] = kept_clis.kept.values()
    assert again.proc is entry.proc
    _next(chat.tmp_path, "0")
    await _until(lambda: bool(chat.ends))
    assert [(end.call_id, end.outcome) for end in chat.ends] == [("o1", "completed")]


async def test_the_reply_after_the_last_end_wakes_a_turn(chat: _Kept) -> None:
    """Pi's own reply is not stopped when no work is left.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, "0")
    await _until(lambda: bool(chat.ends))
    _next(chat.tmp_path, "turn")
    await _until(lambda: bool(chat.wakes))
    woken = await chat.turn(chat.config(resume_id=_SESSION, wake=True), "")
    assert _text(woken) == "by itself"
    assert not kept_clis.kept


async def test_the_next_message_uses_the_kept_pi_and_its_new_token(chat: _Kept) -> None:
    """A message goes to the running Pi, which first gets the MCP address and token of the new turn.

    Args:
        chat: The chat.
    """
    fast = chat.config(options=TurnOptions(fast_mode=True))
    await chat.turn(fast)
    [entry] = kept_clis.kept.values()
    before = len(chat.sent())
    mcp = McpEndpoint(name="skynet", url="http://127.0.0.1:10/mcp", token="tok-456")
    events = await chat.turn(chat.config(resume_id=_SESSION, mcp=mcp), "more")
    assert _text(events) == "again"
    assert events[-1] == TurnCompleted(_SESSION)
    first, tier, *_, last = chat.sent()[before:]
    assert json.loads(first.removeprefix(f"/{pi.MCP_COMMAND} ")) == {"url": mcp.url, "token": mcp.token}
    assert (tier, last) == (f"/{pi.SERVICE_TIER_COMMAND}", "more")
    [again] = kept_clis.kept.values()
    assert again.proc is entry.proc
    assert not chat.ends


async def test_a_pi_without_the_extension_never_gets_the_token(chat: _Kept) -> None:
    """Pi sends an unknown command to the model, so the token stays here.

    Args:
        chat: The chat.
    """
    env = {**chat.config().env, "FAKE_PI_COMMANDS": "[]"}
    await chat.turn(chat.config(env=env))
    events = await chat.turn(chat.config(env=env, resume_id=_SESSION), "more")
    assert events[-1].stop_reason == "error"
    assert not [message for message in chat.sent() if "tok-123" in message]
    assert [(end.call_id, end.outcome) for end in chat.ends] == [("o1", "lost")]


async def test_a_message_joins_the_reply_that_pi_began(chat: _Kept) -> None:
    """A message during Pi's own reply shows that reply and ends with it.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, "start")
    await _until(lambda: bool(chat.wakes))
    turn = asyncio.create_task(chat.turn(chat.config(resume_id=_SESSION), "more"))
    await _until(lambda: "more" in chat.sent())
    _next(chat.tmp_path, "finish")
    events = await turn
    assert _text(events) == "by itself and more"
    assert events[-1] == TurnCompleted(_SESSION)


async def test_a_message_after_an_unread_reply_gets_its_own_answer(chat: _Kept) -> None:
    """The end of Pi's own reply is not the end of the next message's turn.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, "turn")
    await _until(lambda: bool(chat.wakes))
    events = await chat.turn(chat.config(resume_id=_SESSION), "more")
    assert _text(events) == "by itselfagain"
    assert events[-1] == TurnCompleted(_SESSION)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mode": ChatMode.FULL_ACCESS}, kept_clis.LOST_SETTINGS_CHANGED),
        ({"rollback_turns": 1}, kept_clis.LOST_CHAT_REWOUND),
    ],
)
async def test_a_change_ends_the_kept_pi(chat: _Kept, change: dict[str, Any], reason: str) -> None:
    """Work never runs on with the old permissions, or in a chat that went back.

    Args:
        chat: The chat.
        change: What the next turn changes.
        reason: Why the work is lost.
    """
    await chat.turn(chat.config())
    [entry] = kept_clis.kept.values()
    events = await chat.turn(chat.config(resume_id=_SESSION, **change), "more")
    lost = [(e.call_id, e.reason) for e in events if isinstance(e, BackgroundEnded) and e.outcome == "lost"]
    assert lost == [("o1", reason)]
    assert entry.proc.returncode is not None


async def test_a_dialog_with_no_turn_is_cancelled(chat: _Kept) -> None:
    """Work that asks for a permission after the reply never gets it.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, "ask")
    await _until(lambda: any(line.get("id") == "k1" for line in fakes._raw_log(chat.tmp_path)))
    [answer] = [line for line in fakes._raw_log(chat.tmp_path) if line.get("id") == "k1"]
    assert answer == {"type": "extension_ui_response", "id": "k1", "cancelled": True}
    assert len(kept_clis.kept) == 1


async def test_a_reply_that_nobody_can_see_stops_pi(chat: _Kept) -> None:
    """Without a way to wake a turn, no tool of Pi's own reply runs unseen.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config(on_wake=None))
    _next(chat.tmp_path, "turn")
    await _until(lambda: bool(chat.ends))
    assert [(end.call_id, end.outcome, end.reason) for end in chat.ends] == [("o1", "lost", kept_clis.LOST_CLI_CLOSED)]
    assert not kept_clis.kept


async def test_a_chat_that_cannot_follow_the_work_shows_no_background_row(chat: _Kept) -> None:
    """Without a reader for later ends, Pi stops with the turn, as before.

    Args:
        chat: The chat.
    """
    events = await chat.turn(chat.config(keep_alive=False, on_background_end=None))
    assert not [event for event in events if isinstance(event, (ToolFinished, ApprovalRequested))]
    assert not kept_clis.kept
