"""Test OpenCode servers that stay up for background work after the reply."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from core.local.chat_providers import kept_clis, opencode
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    BackgroundEnded,
    ChatMode,
    SessionConfig,
    TextDelta,
    ToolFinished,
    TurnCompleted,
)
from core.local.tests import test_chat_provider_opencode as v1_fakes
from core.local.tests import test_chat_provider_opencode_v2 as v2_fakes
from core.local.tests.test_chat_provider_codex import _next, _until

fast_start = v2_fakes.fast_start
# The call that each version of the fake OpenCode leaves open.
_CALLS = {1: "msg_a:call_k", 2: "call_p"}


class _Kept:
    """A chat on one version of the fake OpenCode, with a record of what comes after its reply."""

    def __init__(self, tmp_path: Path, version: int) -> None:
        """Write the fake CLI.

        Args:
            tmp_path: The test's folder.
            version: OpenCode's major version.
        """
        self.tmp_path = tmp_path
        self.call = _CALLS[version]
        self.ends: list[Any] = []
        self.wakes: list[int] = []
        self.binary = v2_fakes._fake(tmp_path)
        if version == 1:
            Path(self.binary).write_text(Path(self.binary).read_text().split("\n")[0] + "\n" + v1_fakes._FAKE)
        self.env = {
            "FAKE_OC_LOG": str(tmp_path / "log.jsonl"),
            "FAKE_OC_SCENARIO": "child" if version == 1 else "shells",
        }

    def config(self, **extra: Any) -> SessionConfig:
        """Build a config that may keep the server.

        Args:
            **extra: Other ``SessionConfig`` fields.

        Returns:
            The config.
        """
        make = v1_fakes._config if self.call == _CALLS[1] else v2_fakes._config
        config = make(self.tmp_path, self.env["FAKE_OC_SCENARIO"], keep_alive=True, on_background_end=self.ends.extend)
        return replace(config, **{"env": {**config.env, **self.env}, "on_wake": lambda: self.wakes.append(1), **extra})

    async def turn(self, config: SessionConfig, prompt: str = "hi") -> list[Any]:
        """Run one turn on a new session, as each chat turn does.

        Args:
            config: The turn's config.
            prompt: The user's message.

        Returns:
            The events.
        """
        session = opencode.OpenCodeSession(self.binary)
        try:
            return [event async for event in session.run_turn(config, prompt)]
        finally:
            await session.close()


@pytest.fixture(params=[1, 2])
async def chat(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[_Kept]:
    """Give a chat on each version, and leave no kept server.

    Args:
        request: Names the version.
        tmp_path: The test's folder.

    Yields:
        The chat.
    """
    yield _Kept(tmp_path, request.param)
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


async def test_opencode_replies_by_itself_and_the_work_goes_on(chat: _Kept) -> None:
    """The kept server wakes one turn for its own reply, and stays for the work after it.

    Args:
        chat: The chat.
    """
    events = await chat.turn(chat.config())
    assert any(isinstance(e, ToolFinished) and e.call_id == chat.call and e.background for e in events)
    [entry] = kept_clis.kept.values()
    _next(chat.tmp_path, "turn")
    await _until(lambda: bool(chat.wakes))
    woken = await chat.turn(chat.config(resume_id="ses_new", wake=True), "")
    assert _text(woken) == "by itself"
    assert woken[-1] == TurnCompleted("ses_new", "end_turn")
    [again] = kept_clis.kept.values()
    assert again.proc is entry.proc
    assert not chat.ends
    _next(chat.tmp_path, "0")
    await _until(lambda: bool(chat.ends))
    assert [(end.call_id, end.outcome) for end in chat.ends] == [(chat.call, "completed")]


async def test_the_next_message_uses_the_kept_server(chat: _Kept) -> None:
    """A message with the same settings goes to the running server, and its work goes on.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    [entry] = kept_clis.kept.values()
    events = await chat.turn(chat.config(resume_id="ses_new"), "more")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert not [event for event in events if isinstance(event, BackgroundEnded) and event.outcome == "lost"]
    [again] = kept_clis.kept.values()
    assert again.proc is entry.proc


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mode": ChatMode.FULL_ACCESS}, kept_clis.LOST_SETTINGS_CHANGED),
        ({"rollback_turns": 1}, kept_clis.LOST_CHAT_REWOUND),
    ],
)
async def test_a_change_ends_the_kept_server(chat: _Kept, change: dict[str, Any], reason: str) -> None:
    """Work never runs on with the old permissions, or in a chat that went back.

    Args:
        chat: The chat.
        change: What the next turn changes.
        reason: Why the work is lost.
    """
    await chat.turn(chat.config())
    [entry] = kept_clis.kept.values()
    events = await chat.turn(chat.config(resume_id="ses_new", **change), "more")
    assert [(e.call_id, e.reason) for e in events if isinstance(e, BackgroundEnded) and e.outcome == "lost"] == [
        (chat.call, reason)
    ]
    assert entry.proc.returncode is not None


async def test_a_request_of_the_kept_server_wakes_a_turn(chat: _Kept) -> None:
    """The user answers a request that comes after the reply.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, "ask")
    await _until(lambda: bool(chat.wakes))
    session = opencode.OpenCodeSession(chat.binary)
    asked: list[ApprovalRequested] = []
    try:
        async with asyncio.timeout(20):
            async for event in session.run_turn(chat.config(resume_id="ses_new", wake=True), ""):
                if isinstance(event, ApprovalRequested):
                    asked.append(event)
                    await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert [request.request_id for request in asked] == ["per_w"]


async def test_a_request_that_nobody_can_answer_is_declined(chat: _Kept) -> None:
    """Without a way to wake a turn, a request never waits and is never allowed.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config(on_wake=None))
    _next(chat.tmp_path, "ask")

    def answers() -> list[Any]:
        """Read the answers that OpenCode got.

        Returns:
            Their bodies.
        """
        return [e["body"] for e in v1_fakes._log(chat.tmp_path) if "per_w" in str(e.get("path"))]

    await _until(lambda: bool(answers()))
    assert "reject" in str(answers())


async def test_a_turn_that_may_not_keep_ends_its_work(chat: _Kept) -> None:
    """Without ``keep_alive`` the work is lost with the reply.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config(keep_alive=False))
    assert not kept_clis.kept
    assert [(end.call_id, end.outcome) for end in chat.ends] == [(chat.call, "lost")]


@pytest.mark.parametrize(
    ("word", "outcome", "output"),
    [("idle", "completed", ""), ("failed", "failed", ""), ("limit", "failed", "Usage limit reached.")],
)
@pytest.mark.parametrize("chat", [1], indirect=True)
async def test_the_end_of_an_opencode_1_subagent(chat: _Kept, word: str, outcome: Any, output: str) -> None:
    """The subagent's session tells how it ended, and a used-up plan ends it with OpenCode's text.

    Args:
        chat: The chat.
        word: What the subagent does.
        outcome: How its row ends.
        output: The text in the row.
    """
    await chat.turn(chat.config())
    _next(chat.tmp_path, word)
    await _until(lambda: bool(chat.ends))
    assert chat.ends == [BackgroundEnded(chat.call, outcome, output=output)]
    aborts = [e for e in v1_fakes._log(chat.tmp_path) if e.get("path") == "/session/ses_child/abort"]
    assert len(aborts) == (word == "limit")


@pytest.mark.parametrize("chat", [1], indirect=True)
async def test_a_stop_ends_an_opencode_1_subagent(chat: _Kept) -> None:
    """The Stop of a row aborts the subagent's session only.

    Args:
        chat: The chat.
    """
    await chat.turn(chat.config())
    assert await kept_clis.stop_background_call("ses_new", chat.call) == "cancelled"
    assert chat.ends == [BackgroundEnded(chat.call, "cancelled")]
