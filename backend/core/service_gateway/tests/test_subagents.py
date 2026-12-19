"""Tests for the ``subagent`` tool, its catalogue check and its parity across chats."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import dspy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine

from core.api.model_catalog import CatalogModel
from core.api.routers import generalist_agent as router_module
from core.api.tests.conftest import TEST_USER, bypass_auth
from core.api.tests.test_generalist_persistence import _assistant_rows, _drain
from core.api.tests.test_generalist_persistence import wrapper_engine as wrapper_engine
from core.config import settings
from core.models import ModelConfig
from core.service_gateway.agents import pi_react, subagents
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.subagents import (
    MAX_SUBAGENTS_PER_TURN,
    STOPPED_REPORT,
    SUBAGENT_TOOL,
    SubagentPickError,
    SubagentRouting,
    build_catalog,
    get_subagent_stops,
    model_efforts,
    resolve_pick,
    subagent_tool,
    tag_parent,
    tool_parameters,
)
from core.service_gateway.tests.test_pi_react import _ScriptedLM, _simulated_pi


def _entry(value: str, efforts: list[str] | None, *, thinking: bool = True) -> CatalogModel:
    """Build a catalogue row.

    Args:
        value: The model id.
        efforts: The model's effort ladder, or ``None`` when it is unknown.
        thinking: Whether the model supports thinking.

    Returns:
        The row.
    """
    return CatalogModel(
        value=value, label=value, provider="openrouter", supports_thinking=thinking, reasoning_efforts=efforts
    )


_ENTRIES = [
    _entry("openrouter/a/parent", ["low", "medium", "high"]),
    _entry("openrouter/b/wide", None),
    _entry("openrouter/c/flat", None, thinking=False),
    _entry("openrouter/d/odd", ["none", "high", "minimal", "ultra"]),
]


def test_model_efforts_follow_the_catalogue_ladder() -> None:
    """A listed ladder keeps its known levels in order; unknown gives all; no thinking gives none."""
    assert model_efforts(_ENTRIES[0]) == ("low", "medium", "high")
    assert model_efforts(_ENTRIES[1]) == ("minimal", "low", "medium", "high", "xhigh", "max")
    assert model_efforts(_ENTRIES[2]) == ()
    assert model_efforts(_ENTRIES[3]) == ("minimal", "high")


def test_build_catalog_keeps_a_parent_the_catalogue_does_not_list() -> None:
    """The parent's own model is always allowed, at the parent's effort only."""
    catalog = build_catalog(_ENTRIES, "custom/own-model", "high")
    assert catalog.efforts["custom/own-model"] == ("high",)
    assert build_catalog(_ENTRIES, "custom/own-model", None).efforts["custom/own-model"] == ()


def test_resolve_pick_defaults_to_the_parent() -> None:
    """No pick runs the parent's model and effort; another model with no effort gets its default."""
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    assert resolve_pick(catalog, None, None) == ("openrouter/a/parent", "medium")
    assert resolve_pick(catalog, None, "high") == ("openrouter/a/parent", "high")
    assert resolve_pick(catalog, "openrouter/b/wide", None) == ("openrouter/b/wide", None)
    assert resolve_pick(catalog, "openrouter/b/wide", "max") == ("openrouter/b/wide", "max")


@pytest.mark.parametrize(
    ("model", "effort", "message"),
    [
        ("openrouter/x/unknown", None, "is not in this chat's model catalogue"),
        ("openrouter/a/parent", "max", "It accepts: low, medium, high."),
        ("openrouter/c/flat", "low", "has no effort control"),
        (None, "xhigh", "It accepts: low, medium, high."),
    ],
)
def test_resolve_pick_refuses_and_never_replaces(model: str | None, effort: str | None, message: str) -> None:
    """A model or effort outside the catalogue is refused with a clear error, not swapped."""
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    with pytest.raises(SubagentPickError, match=message):
        resolve_pick(catalog, model, effort)


def test_tool_parameters_list_the_catalogue() -> None:
    """The schema offers exactly the catalogue's models and the union of their efforts."""
    params = tool_parameters(build_catalog(_ENTRIES, "openrouter/a/parent", "medium"))
    assert params["model"]["anyOf"][0]["enum"] == sorted(entry.value for entry in _ENTRIES)
    assert params["effort"]["anyOf"][0]["enum"] == ["minimal", "low", "medium", "high", "xhigh", "max"]
    assert "default" not in params["task"]


@pytest.mark.parametrize("parent", ["openrouter/a/parent", "custom/own-model"])
def test_hosted_and_mac_chats_get_the_same_catalogue(monkeypatch: pytest.MonkeyPatch, parent: str) -> None:
    """Parity: the same catalogue gives the same allowed models, efforts and schema in both chats."""
    monkeypatch.setattr(router_module, "get_catalog_cached", lambda: SimpleNamespace(models=_ENTRIES))
    monkeypatch.setattr(router_module, "get_byok_catalog_cached", lambda: SimpleNamespace(models=list(_ENTRIES)))
    config = ModelConfig(name=parent, extra={"reasoning_effort": "medium"})
    monkeypatch.setattr(settings, "local_mode", False)
    hosted = router_module._subagent_catalog(config)
    monkeypatch.setattr(settings, "local_mode", True)
    mac = router_module._subagent_catalog(config)
    assert hosted == mac
    assert tool_parameters(hosted) == tool_parameters(mac)
    for model, efforts in hosted.efforts.items():
        for effort in ("minimal", "low", "medium", "high", "xhigh", "max"):
            outcome = []
            for catalog in (hosted, mac):
                try:
                    outcome.append(resolve_pick(catalog, model, effort))
                except SubagentPickError as error:
                    outcome.append(str(error))
            assert outcome[0] == outcome[1]
            assert (effort in efforts) == isinstance(outcome[0], tuple)


class _Turn:
    """A fake turn: records events, routed configs and built LMs."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.events: list[dict[str, Any]] = []
        self.routed: list[tuple[str, str | None]] = []
        self.usage_sink: list[Any] = []

    async def route(self, model: str, effort: str | None) -> ModelConfig:
        """Route a pick to a fake config.

        Args:
            model: The checked model.
            effort: The checked effort.

        Returns:
            The config.

        Raises:
            SubagentPickError: For the model the fake route cannot serve.
        """
        if model == "openrouter/b/wide" and effort == "max":
            raise SubagentPickError("This chat cannot run model 'openrouter/b/wide'")
        self.routed.append((model, effort))
        return ModelConfig(name=model, extra={"reasoning_effort": effort} if effort else {})

    def build_lm(self, config: ModelConfig) -> Any:
        """Build a stand-in LM and meter it with the turn.

        Args:
            config: The routed config.

        Returns:
            The stand-in.
        """
        lm = ("lm", config.name)
        self.usage_sink.append(lm)
        return lm


def _parent_tools(emit: Any) -> list[dspy.Tool]:
    """Build a parent tool list whose tool emits its own row, as the approval wrapper does.

    Args:
        emit: The turn's emitter.

    Returns:
        The tools, including ones the subagent must not get.
    """

    def lookup(q: str) -> str:
        """Look a thing up."""
        emit({"event": "tool_start", "data": {"id": "inner", "tool": "lookup", "arguments": {"q": q}}})
        return f"found {q}"

    def share_plan(plan: str) -> str:
        """Share the plan."""
        return plan

    return [dspy.Tool(lookup), dspy.Tool(share_plan)]


async def _build(monkeypatch: pytest.MonkeyPatch, turn: _Turn) -> tuple[dspy.Tool, list[AgentProgram], list[Any]]:
    """Build the tool on a fake nested Pi turn that calls ``lookup`` once.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        turn: The fake turn.

    Returns:
        The tool, the nested programs and the nested LMs.
    """
    programs: list[AgentProgram] = []
    lms: list[Any] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Run the nested program's ``lookup`` in a worker thread, as Pi's bridge does."""
        programs.append(program)
        lms.append(lm)
        found = await asyncio.to_thread(program.tools["lookup"], q=inputs["task"])
        return {"report": f"report: {found}"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    tool = subagent_tool(
        routing=SubagentRouting(catalog=catalog, route=turn.route),
        tools=tools,
        build_lm=turn.build_lm,
        emit=emit,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=frozenset({"share_plan"}),
    )
    tools.append(tool)
    return tool, programs, lms


async def test_subagent_runs_nested_with_metering_and_nested_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent routes its pick, meters its LM with the turn, and its tool rows nest under it."""
    turn = _Turn()
    tool, programs, lms = await _build(monkeypatch, turn)

    report = await asyncio.to_thread(tool, task="x", model="openrouter/b/wide", effort="high")

    assert report == "report: found x"
    assert turn.routed == [("openrouter/b/wide", "high")]
    assert turn.usage_sink == lms == [("lm", "openrouter/b/wide")]
    assert set(programs[0].tools) == {"lookup", "submit"}
    start, inner, end = turn.events
    assert start["data"] == {
        "id": start["data"]["id"],
        "tool": SUBAGENT_TOOL,
        "reason": "",
        "arguments": {"task": "x", "model": "openrouter/b/wide", "effort": "high"},
        "kind": "subagent",
    }
    assert inner["data"]["parent_id"] == start["data"]["id"]
    assert end["data"] == {"id": start["data"]["id"], "tool": SUBAGENT_TOOL, "status": "ok", "result": report}


async def test_subagent_defaults_to_the_parent_model_and_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no pick, the subagent runs on the parent's model and effort."""
    turn = _Turn()
    tool, _, _ = await _build(monkeypatch, turn)
    await asyncio.to_thread(tool, task="x")
    assert turn.routed == [("openrouter/a/parent", "medium")]


async def test_refused_pick_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pick outside the catalogue fails before any row, route or model call."""
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    with pytest.raises(SubagentPickError):
        await asyncio.to_thread(tool, task="x", model="openrouter/a/parent", effort="max")
    with pytest.raises(SubagentPickError, match="It accepts"):
        await asyncio.to_thread(tool, task="x", model=None, effort="max")
    assert (turn.events, turn.routed, turn.usage_sink, programs) == ([], [], [], [])


async def test_route_refusal_ends_the_row_with_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pick the parent's route cannot serve ends the subagent's row as a failure."""
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    with pytest.raises(SubagentPickError):
        await asyncio.to_thread(tool, task="x", model="openrouter/b/wide", effort="max")
    assert [event["event"] for event in turn.events] == ["tool_start", "tool_end"]
    assert turn.events[1]["data"]["status"] == "error"
    assert "cannot run model" in turn.events[1]["data"]["result"]
    assert (turn.usage_sink, programs) == ([], [])


async def test_a_turn_runs_at_most_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A looping model cannot start more subagents than the cap in one turn."""
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    for _ in range(MAX_SUBAGENTS_PER_TURN):
        await asyncio.to_thread(tool, task="x")
    with pytest.raises(SubagentPickError, match="limit"):
        await asyncio.to_thread(tool, task="x")
    assert len(programs) == MAX_SUBAGENTS_PER_TURN


async def test_subagent_runs_as_a_nested_pi_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end on the in-process Pi: the parent calls ``subagent``, which runs its own turn on its own LM."""
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    turn = _Turn()
    child_lm = _ScriptedLM([("lookup", {"q": "a"}), ("submit", {"report": "a is 1"})])
    built: list[ModelConfig] = []

    def build_lm(config: ModelConfig) -> Any:
        """Meter and return the child's scripted LM.

        Args:
            config: The routed config.

        Returns:
            The scripted LM.
        """
        built.append(config)
        turn.usage_sink.append(child_lm)
        return child_lm

    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    tools.append(
        subagent_tool(
            routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
            tools=tools,
            build_lm=build_lm,
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            binary="pi",
        )
    )
    task = {"task": "find a", "model": "openrouter/d/odd", "effort": "minimal"}
    parent_lm = _ScriptedLM([("subagent", task), ("submit", {"answer": "done"})])
    program = AgentProgram("question: str -> answer: str", tools=tools, max_iters=5)

    outputs = await pi_react.run_react_program_on_pi(
        program, {"question": "q"}, cast(dspy.LM, parent_lm), input_field="question", binary="pi"
    )

    assert outputs == {"answer": "done"}
    assert [config.name for config in built] == ["openrouter/d/odd"]
    assert built[0].extra == {"reasoning_effort": "minimal"}
    assert turn.usage_sink == [child_lm]
    assert len(child_lm.requests) == 2
    child_tools = {tool["function"]["name"] for tool in child_lm.requests[0]["tools"]}
    assert child_tools == {"lookup", "share_plan", "submit"}
    parent_spec = next(tool for tool in parent_lm.requests[0]["tools"] if tool["function"]["name"] == SUBAGENT_TOOL)
    assert parent_spec["function"]["parameters"]["required"] == ["task"]
    assert "a is 1" in str(parent_lm.requests[1]["messages"])
    start, inner, end = turn.events
    assert inner["data"]["parent_id"] == start["data"]["id"] == end["data"]["id"]


async def _build_streaming(
    monkeypatch: pytest.MonkeyPatch, turn: _Turn, *, owner: str | None = None
) -> tuple[dspy.Tool, asyncio.Event]:
    """Build the tool on a fake nested Pi turn that streams text and thinking, then waits.

    A task ``"wait"`` waits until the test cancels it; any other task reports at once.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        turn: The fake turn.
        owner: The user who can stop the subagents.

    Returns:
        The tool, and an event that the nested turn sets once it streamed.
    """
    streamed = asyncio.Event()

    async def fake_program(
        program: AgentProgram, inputs: dict[str, Any], lm: Any, *, emit: Any, **_: Any
    ) -> dict[str, Any]:
        """Stream like a nested Pi turn: thinking, text, a reset, a pending call, a tool, more text."""
        emit({"event": "reasoning_patch", "data": {"chunk": "hmm"}})
        emit({"event": "message_patch", "data": {"chunk": "Looking"}})
        emit({"event": "message_reset", "data": {}})
        emit({"event": "tool_pending", "data": {"id": "p1", "tool": "lookup"}})
        await asyncio.to_thread(program.tools["lookup"], q=inputs["task"])
        emit({"event": "message_patch", "data": {"chunk": "Found it"}})
        streamed.set()
        if inputs["task"] == "wait":
            await asyncio.sleep(3600)
        return {"report": "done " + inputs["task"]}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    lookup = tools[0].func

    def lookup_with_end(q: str) -> str:
        """Look a thing up and end its own row, as the approval wrapper does."""
        found = lookup(q)
        emit({"event": "tool_end", "data": {"id": "inner", "tool": "lookup", "status": "ok", "result": found}})
        return found

    tools[0] = dspy.Tool(lookup_with_end, name="lookup")
    tool = subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=tools,
        build_lm=turn.build_lm,
        emit=emit,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=frozenset({"share_plan"}),
        owner=owner,
    )
    return tool, streamed


async def test_subagent_text_thinking_and_tool_end_carry_the_parent_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nested turn's text, thinking and tool rows carry the subagent's id; its reset and pending rows stay out."""
    turn = _Turn()
    tool, _ = await _build_streaming(monkeypatch, turn)

    report = await asyncio.to_thread(tool, task="x")

    assert report == "done x"
    call_id = turn.events[0]["data"]["id"]
    shown = [
        (e["event"], e["data"].get("chunk") or e["data"].get("id"), e["data"].get("parent_id")) for e in turn.events
    ]
    assert shown == [
        ("tool_start", call_id, None),
        ("reasoning_patch", "hmm", call_id),
        ("message_patch", "Looking", call_id),
        ("tool_start", "inner", call_id),
        ("tool_end", "inner", call_id),
        ("message_patch", "Found it", call_id),
        ("tool_end", call_id, None),
    ]


async def test_stopping_one_subagent_reports_stopped_and_the_parent_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Stop from the owner ends one subagent with the stopped report; the next subagent still runs."""
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner="u")

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    await asyncio.wait_for(streamed.wait(), 5)
    call_id = turn.events[0]["data"]["id"]
    assert get_subagent_stops().stop(call_id, "someone-else") == "forbidden"
    assert get_subagent_stops().stop(call_id, "u") == "stopped"

    assert await asyncio.wait_for(running, 5) == STOPPED_REPORT
    assert turn.events[-1]["data"] == {
        "id": call_id,
        "tool": SUBAGENT_TOOL,
        "status": "stopped",
        "result": STOPPED_REPORT,
    }
    assert get_subagent_stops().stop(call_id, "u") == "unknown"
    assert await asyncio.to_thread(tool, task="next") == "done next"


async def test_stop_all_stops_each_running_subagent_through_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop all sends one stop for each running subagent; the hosted route stops a remote Pi subagent."""
    monkeypatch.setattr(settings, "local_mode", False)
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner=TEST_USER.username)
    app = FastAPI()
    app.include_router(router_module.create_generalist_agent_router())
    bypass_auth(app)
    client = TestClient(app)

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    await asyncio.wait_for(streamed.wait(), 5)
    running_ids = [
        e["data"]["id"] for e in turn.events if e["event"] == "tool_start" and not e["data"].get("parent_id")
    ]
    responses = [
        await asyncio.to_thread(client.post, "/optimizations/generalist-agent/subagent-stop", json={"call_id": call_id})
        for call_id in running_ids
    ]

    assert [(r.status_code, r.json()) for r in responses] == [(200, {"outcome": "cancelled"})]
    assert await asyncio.wait_for(running, 5) == STOPPED_REPORT
    unknown = await asyncio.to_thread(
        client.post, "/optimizations/generalist-agent/subagent-stop", json={"call_id": running_ids[0]}
    )
    assert unknown.status_code == 404


async def test_the_saved_turn_keeps_the_subagent_transcript(wrapper_engine: Engine) -> None:
    """The saved row keeps the subagent's text, thinking and tool order, and a stopped subagent's state."""

    async def source() -> Any:
        """Stream one stopped subagent with a nested tool, then the parent's reply."""
        yield {"event": "tool_start", "data": {"id": "s1", "tool": SUBAGENT_TOOL, "kind": "subagent", "arguments": {}}}
        yield {"event": "reasoning_patch", "data": {"chunk": "Let me ", "parent_id": "s1"}}
        yield {"event": "reasoning_patch", "data": {"chunk": "look", "parent_id": "s1"}}
        yield {"event": "message_patch", "data": {"chunk": "Checking", "parent_id": "s1"}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "lookup", "parent_id": "s1", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "tool": "lookup", "status": "ok", "parent_id": "s1"}}
        yield {"event": "message_patch", "data": {"chunk": "Half", "parent_id": "s1"}}
        yield {"event": "tool_end", "data": {"id": "s1", "status": "stopped", "result": STOPPED_REPORT}}
        yield {"event": "message_patch", "data": {"chunk": "The reply"}}
        yield {"event": "done", "data": {}}

    await _drain(source(), wrapper_engine)

    (row,) = _assistant_rows(wrapper_engine)
    assert row.content == "The reply"
    calls = {call["id"]: call for call in row.tool_calls or []}
    subagent = calls["s1"]
    assert (subagent["status"], subagent["payload"]["stopped"]) == ("done", True)
    transcript = [(e["kind"], e["text"], e["tools"]) for e in subagent["payload"]["transcript"]]
    assert transcript == [("thinking", "Let me look", 0), ("text", "Checking", 0), ("text", "Half", 1)]
    assert calls["t1"]["payload"]["parentId"] == "s1"
    thinking = (row.router_metadata or {}).get("thinking") or []
    assert all("look" not in str(item) for item in thinking)
