"""Tests for the check that each tagged model starts, on Skynet's own loop and on host CLIs."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import dspy
import pytest

from core.api.routers.generalist_agent import _card_end
from core.exceptions import ServiceError
from core.local.chat_providers.base import (
    Notice,
    ProviderEvent,
    SessionConfig,
    TextDelta,
    TurnCompleted,
    UsageLimitReached,
    UsageUpdated,
)
from core.service_gateway.agents import cli_turn, pi_react, tagged_models
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.subagents import SubagentPickError, stored_helpers
from core.service_gateway.agents.tagged_models import MAX_TAG_REFUSALS, TaggedModels
from core.service_gateway.tests.test_cli_turn import _FakeProvider, _install, _turn
from core.service_gateway.tests.test_cli_turn import _program as _cli_program
from core.service_gateway.tests.test_model_tags import _Helpers, _tagged_turn
from core.service_gateway.tests.test_pi_react import _REPLY, _lookup, _ScriptedLM, _simulated_pi

_WIDE = "openrouter/b/wide"
_CLI = "codex-cli/gpt"


class _Runs:
    """The started subagents of a turn."""

    def __init__(self) -> None:
        """Start with none."""
        self.started: list[SimpleNamespace] = []

    def start(self, model: str, effort: str | None = None) -> None:
        """Record a start.

        Args:
            model: The model.
            effort: Its effort.
        """
        self.started.append(SimpleNamespace(model=model, effort=effort))

    def all(self) -> list[SimpleNamespace]:
        """List the starts.

        Returns:
            The starts.
        """
        return self.started


def _check(*tags: tuple[str, str | None]) -> tuple[TaggedModels, _Runs, list[dict[str, Any]]]:
    """Build the check of a message.

    Args:
        *tags: Each tagged model and its level.

    Returns:
        The check, the started subagents and the turn's events.
    """
    runs = _Runs()
    events: list[dict[str, Any]] = []
    records = [{"value": model, "label": model, **({"effort": effort} if effort else {})} for model, effort in tags]
    efforts = {model: ("low", "high") for model, _ in tags if model != "gone"}
    return TaggedModels(records, efforts, cast(Any, runs), events.append), runs, events


def _failed(events: list[dict[str, Any]]) -> list[tuple[str, str | None, str]]:
    """List the failed rows of tagged models.

    Args:
        events: The turn's events.

    Returns:
        Each row's model, level and kind of failure.
    """
    starts = {e["data"]["id"]: e["data"]["arguments"] for e in events if e["event"] == "tool_start"}
    return [
        (starts[e["data"]["id"]]["model"], starts[e["data"]["id"]].get("effort"), e["data"]["startFailure"])
        for e in events
        if e["event"] == "tool_end" and "startFailure" in e["data"]
    ]


def test_the_refusal_names_each_missing_model_and_level() -> None:
    """Ten tags, one of them twice at two levels: each start counts for its own tag only."""
    tags = [(f"m{index}", None) for index in range(9)] + [("two", "low"), ("two", "high")]
    check, runs, events = _check(*tags)
    for index in range(9):
        runs.start(f"m{index}")
    runs.start("two", "low")
    refusal = check.refuse()
    assert refusal is not None
    assert '"two", effort "high"' in refusal
    assert '"low"' not in refusal
    assert '"m0"' not in refusal
    runs.start("two", "high")
    assert check.refuse() is None
    assert events == []


def test_the_refusals_end_with_one_failed_row_for_each_missing_model() -> None:
    """A model that never starts cannot hold the turn open, and the user sees that it did not run."""
    check, _, events = _check(("a", None), ("b", "high"))
    assert all(check.refuse() for _ in range(MAX_TAG_REFUSALS))
    assert check.refuse() is None
    assert check.refuse() is None
    assert _failed(events) == [("a", None, "not_started"), ("b", "high", "not_started")]


def test_a_start_gives_the_other_tags_new_refusals() -> None:
    """The bound counts the refusals that changed nothing."""
    check, runs, events = _check(("a", None), ("b", None))
    assert all(check.refuse() for _ in range(MAX_TAG_REFUSALS))
    runs.start("a")
    assert all(check.refuse() for _ in range(MAX_TAG_REFUSALS))
    assert events == []


def test_a_tag_that_cannot_run_is_not_forced_and_gets_no_row() -> None:
    """The main model says in its text that such a model did not run."""
    check, _, events = _check(("gone", None))
    assert check.refuse() is None
    later, _, rows = _check(("a", None), ("b", None))
    later.keep_available({"b": ()})
    assert '"a"' not in (later.refuse() or "")
    assert events == rows == []


def test_the_users_stop_ends_the_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop during a refusal ends the turn, with no failed row."""
    check, _, events = _check(("a", None))
    assert check.refuse()
    monkeypatch.setattr(tagged_models, "turn_stopped", lambda: True)
    assert check.refuse() is None
    assert events == []


async def _own_loop(
    monkeypatch: pytest.MonkeyPatch, script: list[Any], owed: Callable[[bool], str | None], **options: Any
) -> tuple[Any, _ScriptedLM, list[dict[str, Any]]]:
    """Run a turn of Skynet's own loop.

    Args:
        monkeypatch: Replaces the Pi process.
        script: The model's messages.
        owed: The check of the turn.
        **options: Other options of the program.

    Returns:
        The outputs, the model and the events.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    signature = cast(Any, dspy.Signature)(f"user_message: str -> {_REPLY}: str", "Be helpful.")
    program = AgentProgram(signature, tools=[_lookup], owed=owed, **options)
    lm = _ScriptedLM(script)
    events: list[dict[str, Any]] = []
    outputs = await pi_react.run_react_program_on_pi(
        program, {"user_message": "hi"}, cast(dspy.LM, lm), input_field="user_message", binary="pi", emit=events.append
    )
    return outputs, lm, events


async def test_the_forced_submit_at_the_step_limit_waits_for_a_tagged_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The last call still has the tools, so the model can start what it left out."""
    check, runs, _ = _check(("a", None))

    def owed(can_go_on: bool) -> str | None:
        """Ask the check, and count the next call as the start.

        Args:
            can_go_on: Whether the model can still work.

        Returns:
            The refusal.
        """
        text = check.refuse(can_go_on)
        runs.start("a")
        return text

    script = [("_lookup", {"name": "a"}), ("_lookup", {"name": "start"}), ("submit", {_REPLY: "all"})]
    outputs, lm, _ = await _own_loop(monkeypatch, script, owed, max_iters=1)
    assert outputs == {_REPLY: "all"}
    asked = str(lm.requests[1]["messages"][-1]["content"])
    assert '"a"' in asked
    assert "tool_choice" not in lm.requests[1]
    assert lm.requests[2]["tool_choice"] == "auto"


async def test_a_model_that_never_starts_ends_at_the_step_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The step limit moves by the number of refusals and no further."""
    check, _, events = _check(("a", None))
    looks = [("_lookup", {"name": "x"})] * (1 + MAX_TAG_REFUSALS)
    outputs, lm, _ = await _own_loop(monkeypatch, [*looks, ("submit", {_REPLY: "end"})], check.refuse, max_iters=1)
    assert outputs == {_REPLY: "end"}
    assert len(lm.requests) == 2 + MAX_TAG_REFUSALS
    assert _failed(events) == [("a", None, "not_started")]


async def test_a_reply_in_plain_text_waits_for_a_tagged_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that ends with no submit goes on with what it did, and its new reply replaces the first one."""
    check, runs, _ = _check(("a", None))

    def owed(can_go_on: bool) -> str | None:
        """Ask the check, and count the next call as the start.

        Args:
            can_go_on: Whether the model can still work.

        Returns:
            The refusal.
        """
        text = check.refuse(can_go_on)
        runs.start("a")
        return text

    script = [("_lookup", {"name": "a"}), "First.", ("_lookup", {"name": "start"}), "Second."]
    outputs, lm, events = await _own_loop(monkeypatch, script, owed, max_iters=5)
    assert "Second." in str(outputs)
    sent = str(lm.requests[2]["messages"])
    assert "value of a" in sent
    assert "First." in sent
    names = [event["event"] for event in events]
    assert names.index("message_reset") < len(names) - 1 - names[::-1].index("message_patch")


def _cli_script(replies: list[str], resume_id: str | None = "s1") -> Callable[..., AsyncIterator[ProviderEvent]]:
    """Script one reply for each prompt.

    Args:
        replies: The replies, in order.
        resume_id: The CLI's session.

    Returns:
        The script.
    """

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Write the next reply.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The events.
        """
        if text := replies.pop(0):
            yield TextDelta(text)
        yield TurnCompleted(resume_id=resume_id, stop_reason="end_turn")

    return script


async def test_a_cli_gets_another_prompt_in_its_session_until_each_model_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The second reply replaces the first one."""
    check, runs, _ = _check(("a", None))

    def owed(can_go_on: bool) -> str | None:
        """Ask the check, and count the next prompt as the start.

        Args:
            can_go_on: Whether the model can still work.

        Returns:
            The refusal.
        """
        text = check.refuse(can_go_on)
        runs.start("a")
        return text

    factory = _install(monkeypatch, _cli_script(["First.", "Second."]))
    events: list[dict[str, Any]] = []
    assert await _turn(_cli_program(owed=owed), tmp_path, events) == "Second."
    first, second = factory.sessions
    assert '"a"' in second.prompts[0]
    assert (first.configs[0].resume_id, second.configs[0].resume_id) == (None, "s1")
    assert first.closed
    assert second.closed
    shown = [e["data"].get("chunk") for e in events if e["event"] in ("message_patch", "message_reset")]
    assert shown == ["First.", None, "Second."]


@pytest.mark.parametrize("told", [False, True])
async def test_a_limit_in_a_follow_up_prompt_shows_beside_the_first_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, told: bool
) -> None:
    """The first reply stays, and the CLI's own limit error shows once.

    Args:
        monkeypatch: The patcher.
        tmp_path: A temp folder.
        told: Whether the CLI also sends a notice about its limit.
    """
    monkeypatch.setattr(cli_turn, "_mark_limited", lambda _factory, _account, hit, _reached: hit.windows.append(None))
    prompts: list[str] = []

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Answer the first prompt and refuse the next one.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The events.
        """
        prompts.append("")
        if len(prompts) == 1:
            yield TextDelta("First.")
            yield TurnCompleted(resume_id="s1", stop_reason="end_turn")
            return
        if told:
            yield Notice("error", "Limit.", "rate_limit")
        yield UsageLimitReached()
        yield TurnCompleted(resume_id="s1", stop_reason="error", error="limit reached")

    check, _, _ = _check(("a", None))
    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    assert await _turn(_cli_program(owed=check.refuse), tmp_path, events) == "First."
    notices = [e["data"] for e in events if e["event"] == "provider_notice"]
    assert [(n["level"], n["message"].endswith("could not answer: limit reached")) for n in notices] == [
        ("error", True)
    ]


@pytest.mark.parametrize("resume_id", ["s1", None])
async def test_a_cli_turn_ends_when_the_model_never_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, resume_id: str | None
) -> None:
    """An empty second reply keeps the first one. A CLI with no session to continue gets no second prompt."""
    check, _, rows = _check(("a", None))
    prompts = 1 + MAX_TAG_REFUSALS if resume_id else 1
    factory = _install(monkeypatch, _cli_script(["First.", *[""] * MAX_TAG_REFUSALS], resume_id))
    events: list[dict[str, Any]] = []
    assert await _turn(_cli_program(owed=check.refuse), tmp_path, events) == "First."
    assert len(factory.sessions) == prompts
    assert [e["data"].get("chunk") for e in events if e["event"] in ("message_patch", "message_reset")] == ["First."]
    assert _failed(rows) == [("a", None, "not_started")]


def _cli_prompts(prompts: list[list[Any]]) -> Callable[..., AsyncIterator[ProviderEvent]]:
    """Script the events of each prompt.

    Args:
        prompts: The events of each prompt, in order; an exception breaks the CLI off.

    Returns:
        The script.
    """

    async def script(_config: Any, _provider: Any) -> AsyncIterator[ProviderEvent]:
        """Send the next prompt's events.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The events.
        """
        for event in prompts.pop(0):
            if isinstance(event, Exception):
                raise event
            yield event

    return script


_ERROR = TurnCompleted("s1", "error", "usage limit")


@pytest.mark.parametrize(
    "ends",
    [
        [TurnCompleted("s1", joined=True)],
        [TurnCompleted("s1", joined=True), TurnCompleted("s1")],
        [TurnCompleted("s1"), TurnCompleted("s1", joined=True)],
        [TurnCompleted("s1"), _ERROR],
        [TurnCompleted("s1"), TurnCompleted("s1")],
    ],
)
async def test_a_session_count_covers_each_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ends: list[TurnCompleted]
) -> None:
    """One prompt with an unknown count makes the turn's count unknown, so a rewind replays the history."""
    owes = ["start it"] * (len(ends) - 1)
    _install(monkeypatch, _cli_prompts([[TextDelta("x"), end] for end in ends]))
    events: list[dict[str, Any]] = []
    await _turn(_cli_program(owed=lambda _on: owes.pop() if owes else None), tmp_path, events)
    counts = [event["data"]["turns"] for event in events if event["event"] == "cli_session"]
    known = not any(end.joined or end.stop_reason == "error" for end in ends)
    assert counts == ([len(ends)] if known else [])


@pytest.mark.parametrize(
    ("costs", "shown"), [([0.5], 0.5), ([0.5, 0.25], 0.75), ([0.5, 0.25, 1.0], 1.75), ([None, 0.25], None)]
)
async def test_the_last_reply_cost_covers_each_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, costs: list[float | None], shown: float | None
) -> None:
    """The app shows the newest cost. A cost that no one knows is not a smaller sum."""
    owes = ["start it"] * (len(costs) - 1)
    usage = [UsageUpdated(used_tokens=10, context_window=100, cost_usd=cost) for cost in costs]
    _install(monkeypatch, _cli_prompts([[TextDelta("x"), one, TurnCompleted("s1")] for one in usage]))
    events: list[dict[str, Any]] = []
    await _turn(_cli_program(owed=lambda _on: owes.pop() if owes else None), tmp_path, events)
    assert [event["data"]["cost_usd"] for event in events if event["event"] == "context_usage"][-1] == shown


@pytest.mark.parametrize("partial", ["", "Second, but"])
@pytest.mark.parametrize("failure", [_ERROR, RuntimeError("the CLI broke off")])
async def test_a_failed_follow_up_keeps_the_finished_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Any, partial: str
) -> None:
    """The first reply and its session stay, and the model that never started gets its failed row."""
    check, _, rows = _check(("a", None))
    second = [TextDelta(partial), failure] if partial else [failure]
    factory = _install(monkeypatch, _cli_prompts([[TextDelta("First."), TurnCompleted("s1")], second]))
    events: list[dict[str, Any]] = []
    assert await _turn(_cli_program(owed=check.refuse), tmp_path, events) == "First."
    assert _failed(rows) == [("a", None, "not_started")]
    shown = ""
    for event in events:
        if event["event"] == "message_reset":
            shown = ""
        elif event["event"] == "message_patch":
            shown += event["data"]["chunk"]
    assert shown == "First."
    assert len(factory.sessions) == 2
    assert cli_turn.read_session_start(tmp_path / "cli-session.json", "fake", tmp_path).resume_id == "s1"


async def test_a_follow_up_that_fails_with_no_finished_reply_fails_the_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without a reply the user needs the error, and the missing model still gets its row."""
    check, _, rows = _check(("a", None))
    _install(monkeypatch, _cli_prompts([[TurnCompleted("s1")], [_ERROR]]))
    with pytest.raises(ServiceError, match="usage limit"):
        await _turn(_cli_program(owed=check.refuse), tmp_path, [])
    assert _failed(rows) == [("a", None, "not_started")]


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_failed_second_run_of_the_own_loop_keeps_the_finished_reply(
    monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    """The managed and own-key path has the same rule. After the user's Stop nothing is kept that way."""
    check, _, rows = _check(("a", None))
    runs: list[str] = []

    async def run(*, translator: Any, prompt: str, **_: Any) -> None:
        """Answer in the first run and fail in the second.

        Args:
            translator: Gets Pi's events.
            prompt: The run's first message.
            **_: Unused.
        """
        runs.append(prompt)
        text = "First." if len(runs) == 1 else "Second, but"
        translator.feed({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": text}})
        if len(runs) == 2:
            monkeypatch.setattr(pi_react, "turn_stopped", lambda: stopped)
            raise ServiceError("usage limit")
        content = [{"type": "text", "text": text}]
        translator.feed({"type": "message_end", "message": {"role": "assistant", "content": content}})

    monkeypatch.setattr(pi_react, "run_pi_turn", run)
    program = AgentProgram(
        cast(Any, dspy.Signature)(f"user_message: str -> {_REPLY}: str"), owed=check.refuse, tools=[]
    )
    events: list[dict[str, Any]] = []
    turn = pi_react.run_react_program_on_pi(
        program,
        {"user_message": "hi"},
        cast(dspy.LM, _ScriptedLM([])),
        input_field="user_message",
        binary="pi",
        emit=events.append,
    )
    if stopped:
        with pytest.raises(ServiceError):
            await turn
        assert _failed(rows) == []
        return
    assert await turn == "First."
    shown = [event["data"].get("chunk") for event in events if event["event"] in ("message_patch", "message_reset")]
    assert shown == ["First.", None, "Second, but", None, "First."]
    assert _failed(rows) == [("a", None, "not_started")]


async def test_the_turn_checks_the_tags_of_its_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The main program has the check, and only a message with tags has something to check."""
    seen: list[str | None] = []

    async def parent(react: Any) -> str:
        """Ask the check as the end of the turn does.

        Args:
            react: The main program.

        Returns:
            The reply.
        """
        seen.append(react.owed(True))
        return "ok"

    await _tagged_turn(monkeypatch, tmp_path, "ask GPT", parent)
    await _tagged_turn(monkeypatch, tmp_path, "ask GPT", parent, tagged=False)
    assert _CLI in (seen[0] or "")
    assert seen[1] is None


async def test_an_empty_wallet_shows_a_failed_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model gets the error, the user a row, and the check asks no more for this model."""

    def hold(config: Any) -> Any:
        """Refuse the reserve.

        Args:
            config: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("Your balance is too low.")

    helpers = _Helpers(monkeypatch, tags=({"value": _WIDE, "label": "Wide"},), hold=hold)
    with pytest.raises(RuntimeError, match="too low"):
        await helpers.run("look", model=_WIDE)
    assert _failed(list(helpers.turn.events)) == [(_WIDE, None, "credit")]
    assert helpers.tagged.refuse() is None


async def test_a_failed_route_shows_a_failed_row_only_for_a_tagged_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that the user did not name gives the main model an error and no row, as before."""

    async def route(model: str, effort: str | None) -> Any:
        """Fail.

        Args:
            model: Unused.
            effort: Unused.

        Raises:
            SubagentPickError: Always.
        """
        raise SubagentPickError("No route.")

    for tags in (({"value": _WIDE, "label": "Wide"},), ()):
        helpers = _Helpers(monkeypatch, tags=tags, route=route)
        with pytest.raises(SubagentPickError):
            await helpers.run("look", model=_WIDE)
        assert _failed(list(helpers.turn.events)) == [(_WIDE, None, "start")] * len(tags)


async def test_a_tagged_cli_with_no_plan_mode_shows_a_failed_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """In plan mode such a CLI could change files, so it does not start, and the user sees why."""
    tags = ({"value": _CLI, "label": "GPT"},)
    helpers = _Helpers(monkeypatch, plan=True, tags=tags, can_plan=False)
    with pytest.raises(SubagentPickError, match="plan mode"):
        await helpers.run("look", model=_CLI)
    assert [(model, failure) for model, _, failure in _failed(list(helpers.turn.events))] == [(_CLI, "plan")]
    assert helpers.tagged.refuse() is None


def test_a_failed_row_is_stored_and_is_no_subagent_to_continue() -> None:
    """The saved row keeps its reason, and no later message can send that model a follow-up."""
    assert _card_end({"startFailure": "credit"}) == {"startFailure": "credit"}
    call = {
        "id": "c1",
        "tool": "subagent",
        "status": "error",
        "payload": {"kind": "subagent", "arguments": {"model": _WIDE, "task": "look"}, "startFailure": "credit"},
    }
    assert stored_helpers([call]) == ()
