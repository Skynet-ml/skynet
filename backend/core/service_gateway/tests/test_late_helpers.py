"""Subagents that work on after the reply of the turn that started them."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Literal

import dspy
import pytest

from core.config import settings
from core.models import ModelConfig
from core.service_gateway.agents import generalist, late_helpers, subagents
from core.service_gateway.agents.late_helpers import LateTurn, TurnEvents, late_calls, open_late_calls, turns_of
from core.service_gateway.agents.subagent_runs import SubagentRuns
from core.service_gateway.agents.subagents import SUBAGENT_TOOL, SubagentCatalog, SubagentRouting

CHAT = "chat-late"
# Each kind of chat: the chat's model, its subagents' model and the token source.
PATHS: dict[str, tuple[str, str, Literal["managed", "byok"] | None]] = {
    "managed": ("openrouter/a/parent", "openrouter/a/child", "managed"),
    "own key": ("openrouter/a/parent", "openrouter/a/child", "byok"),
    "cli": ("claude-code/sonnet", "codex-cli/gpt-5", "managed"),
}


@pytest.fixture(autouse=True)
def _no_late_turns() -> Iterator[None]:
    """Leave no late turn for the next test."""
    yield
    late_helpers._LATE_TURNS.clear()


class _Turn:
    """One turn of a chat, with a scripted main agent and subagents that wait for the test."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, path: str) -> None:
        """Replace the MCP session, the model loops and the CLI turns.

        Args:
            monkeypatch: Replaces them.
            tmp_path: The CLI turns' folder.
            path: The kind of chat, a key of :data:`PATHS`.
        """
        self.model, self.child, self.source = PATHS[path]
        self.go = asyncio.Event()
        self.working = 0
        self.most = 0
        self.session_open = False
        self.other_tool = threading.Event()
        self.sink: list[Any] = []
        self.cli = path == "cli"

        @asynccontextmanager
        async def session(_url: str, **_: Any) -> AsyncGenerator[Any]:
            """Yield a session with no tools, and record how long it stays open."""
            self.session_open = True
            try:
                yield SimpleNamespace(list_tools=self._no_tools)
            finally:
                self.session_open = False

        monkeypatch.setattr(settings, "local_mode", self.cli)
        monkeypatch.setattr(generalist, "_mcp_session", session)
        monkeypatch.setattr(
            generalist,
            "build_turn_lm",
            lambda config: SimpleNamespace(model=config.name, history=[], forward=lambda *a, **k: None),
        )
        monkeypatch.setattr(generalist, "run_react_turn_on_pi", self._main_on_pi)
        monkeypatch.setattr(subagents, "run_react_program_on_pi", self._helper_on_pi)
        monkeypatch.setattr(generalist, "_cli_folder", lambda state, target: (tmp_path, None))
        monkeypatch.setattr(generalist, "run_host_cli_turn", self._cli_turn)

    @staticmethod
    async def _no_tools() -> Any:
        """List no tools."""
        return SimpleNamespace(tools=[])

    async def _main(self, tools: dict[str, dspy.Tool]) -> str:
        """Start three subagents, do other work while they run, and reply.

        Args:
            tools: The main agent's tools.

        Returns:
            The reply.
        """
        for task in ("one", "two", "three"):
            answer = await asyncio.to_thread(tools[SUBAGENT_TOOL], task=task, model=self.child)
            assert "works on this task" in answer
        async with asyncio.timeout(5):
            while self.working < 3:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        states = await asyncio.to_thread(tools["subagent_tasks"], action="list")
        assert str(states).count("working") >= 3
        self.other_tool.set()
        return "I started them."

    async def _main_on_pi(self, react: Any, *_: Any, **__: Any) -> str:
        """Run the main agent of a managed or own-key chat."""
        return await self._main(react.tools)

    async def _help(self) -> str:
        """Work as a subagent until the test lets it end."""
        self.working += 1
        self.most = max(self.most, self.working)
        try:
            await self.go.wait()
            assert self.session_open, "the subagent's tools need the turn's session"
        finally:
            self.working -= 1
        return "child report"

    async def _helper_on_pi(self, *_: Any, **__: Any) -> dict[str, Any]:
        """Run a subagent on a managed or own-key model."""
        return {"report": await self._help()}

    async def _cli_turn(self, react: Any, **kwargs: Any) -> str:
        """Run the main agent or a subagent of a CLI chat."""
        return await (self._help() if "task" in kwargs["fields"] else self._main(react.tools))

    def stream(self, late: LateTurn | None, turn_context: Any = None) -> AsyncGenerator[dict, None]:
        """Start the turn.

        Args:
            late: The turn's late part, or ``None``.
            turn_context: The turn's stop, or ``None``.

        Returns:
            Its events.
        """

        async def route(picked: str | None, effort: str | None) -> ModelConfig:
            """Route a subagent's model on the chat's token source."""
            return ModelConfig(name=picked or self.model, token_source=self.source)

        cli_models = frozenset({self.model, self.child}) if self.cli else frozenset()
        catalog = SubagentCatalog({self.model: (), self.child: ()}, self.model, cli_models=cli_models)
        return generalist.run_generalist_agent(
            wizard_state={},
            chat_history=[],
            user_message="Use subagents.",
            mcp_url="http://unused/mcp/",
            model_config=ModelConfig(name=self.model, token_source=self.source),
            usage_sink=self.sink,
            approval_owner="alice",
            trust_mode="full_access",
            subagents=SubagentRouting(catalog, route=route),
            turn_context=turn_context,
            late=late,
            command_variables=True,
        )


async def _late_events(late: LateTurn) -> list[dict[str, Any]]:
    """Read the late events up to their end.

    Args:
        late: The turn's late part.

    Returns:
        The events.
    """
    events = []
    async with asyncio.timeout(10):
        while (event := await late.events.get()) is not None:
            events.append(event)
    return events


@pytest.mark.parametrize("path", list(PATHS))
async def test_the_reply_goes_out_while_several_subagents_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, path: str
) -> None:
    """The main agent works on, the turn ends, and the three subagents end later with their reports."""
    turn, late = _Turn(monkeypatch, tmp_path, path), LateTurn(CHAT, "alice", "alice")
    async with asyncio.timeout(20):
        events = [event async for event in turn.stream(late)]
    assert events[-1]["event"] == "done", events[-1]
    assert events[-1]["data"]["assistant_message"] == "I started them."
    assert turn.other_tool.is_set()
    assert (turn.working, turn.most) == (3, 3)
    ends = [event["data"] for event in events if event["event"] == "tool_end"]
    assert [end.get("background") for end in ends if end["tool"] == SUBAGENT_TOOL] == [True] * 3
    assert late_calls(CHAT) == open_late_calls(CHAT) == set(late.open)
    assert len(late.open) == 3
    # The turn's bill has only the main agent's client; each late subagent keeps its own.
    assert not [lm for lm in turn.sink if getattr(lm, "helper_call", None)]
    assert sum(len(late.lms) for late in turns_of("alice")) == (0 if turn.cli else 3)

    turn.go.set()
    after = await _late_events(late)
    reports = {e["data"]["id"]: e["data"]["result"] for e in after if e["event"] == "tool_end"}
    assert reports == dict.fromkeys(late.open, "child report")
    assert late_calls(CHAT) == set()
    assert not turn.session_open


async def test_a_turn_that_nobody_stores_waits_for_its_subagents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """With no stored chat the results have no later turn, so the stream stays open until they are there."""
    turn = _Turn(monkeypatch, tmp_path, "managed")
    seen: list[dict[str, Any]] = []

    async def read() -> None:
        """Read the stream."""
        seen.extend([event async for event in turn.stream(None)])

    reading = asyncio.create_task(read())
    await asyncio.to_thread(turn.other_tool.wait, 10)
    await asyncio.sleep(0.5)
    assert not reading.done()
    turn.go.set()
    await asyncio.wait_for(reading, 10)
    assert seen[-1]["event"] == "done"


async def test_a_stop_before_the_reply_ends_the_subagents_and_one_after_it_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The user's Stop belongs to the running turn, so it never reaches a subagent of a finished one."""
    late, context = LateTurn(CHAT, "alice", "alice"), generalist.TurnContext()
    turn = _Turn(monkeypatch, tmp_path, "managed")
    async with asyncio.timeout(20):
        async for _ in turn.stream(late, context):
            pass
    context.stop()
    await asyncio.sleep(0.4)
    assert turn.working == 3
    late.stop()
    await _late_events(late)
    assert turn.working == 0

    stopped, context = LateTurn("chat-stopped", "alice", "alice"), generalist.TurnContext()
    turn = _Turn(monkeypatch, tmp_path, "managed")
    monkeypatch.setattr(generalist, "run_react_turn_on_pi", _never_replies(turn))
    reading = asyncio.create_task(_drain(turn.stream(stopped, context)))
    await asyncio.to_thread(turn.other_tool.wait, 10)
    context.stop()
    await asyncio.wait({reading}, timeout=15)
    assert reading.done()
    assert turn.working == 0
    assert not stopped.handed_over


def _never_replies(turn: _Turn) -> Any:
    """Build a main agent that starts its subagents and then never replies.

    Args:
        turn: The turn.

    Returns:
        The main agent's loop.
    """

    async def main(react: Any, *_: Any, **__: Any) -> str:
        """Start the subagents and wait."""
        await turn._main(react.tools)
        await asyncio.Event().wait()
        return ""

    return main


async def _drain(stream: AsyncGenerator[dict, None]) -> list[dict]:
    """Read a stream.

    Args:
        stream: The stream.

    Returns:
        Its events.
    """
    return [event async for event in stream]


async def test_open_calls_leave_out_ended_rows_and_a_clis_own_subagents() -> None:
    """Only Skynet's own open subagent calls go on after the reply."""
    events = TurnEvents(asyncio.Queue(), None)
    for call_id in ("ours", "ended", "native"):
        events.put_nowait({"event": "tool_start", "data": {"id": call_id, "tool": "subagent"}})
    events.put_nowait({"event": "tool_start", "data": {"id": "child", "tool": "shell", "parent_id": "ours"}})
    events.put_nowait({"event": "tool_end", "data": {"id": "ended", "tool": "subagent"}})
    # A script of the main agent started this subagent, so its row has a parent.
    events.put_nowait({"event": "tool_start", "data": {"id": "scripted", "tool": "subagent", "parent_id": "script"}})
    assert events.open_calls(["ours", "ended", "scripted"]) == ("ours", "scripted")


@pytest.mark.parametrize(
    ("ask", "answer"),
    [
        ({"event": "pending_approval", "data": {"id": "a", "parent_id": "p"}}, "approval_resolved"),
        ({"event": "pending_approval", "data": {"id": "a", "parent_id": "p"}}, "approval_expired"),
        ({"event": "user_input_request", "data": {"request_id": "a", "parent_id": "p"}}, "user_input_resolved"),
    ],
)
async def test_an_open_card_of_a_subagent_is_known_until_its_answer(ask: dict[str, Any], answer: str) -> None:
    """The reply waits for a card that is already on the screen."""
    events = TurnEvents(asyncio.Queue(), None)
    events.put_nowait(ask)
    assert events.asks_user()
    key = "request_id" if "request_id" in ask["data"] else "id"
    events.put_nowait({"event": answer, "data": {key: "a"}})
    assert not events.asks_user()


async def test_a_next_turn_reaches_the_subagents_that_still_work() -> None:
    """A later turn gets the earlier turn's subagents, and none once their ends are stored."""
    first = LateTurn(CHAT, "alice", "alice")
    first.runs = SubagentRuns(lambda _event: None, outlive=True)
    first.hand_over("reply", asyncio.Queue(), (), None)
    assert LateTurn(CHAT, "alice", "alice").earlier == (first.runs,)
    first.leave()
    assert LateTurn(CHAT, "alice", "alice").earlier == ()
