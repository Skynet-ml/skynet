"""Tests for the ``subagent`` tool, its catalogue check and its parity across chats."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import dspy
import pytest

from core.api import model_router
from core.api.model_catalog import REASONING_EFFORTS, CatalogModel
from core.api.routers import generalist_agent as router_module
from core.config import settings
from core.local.chat_providers import pi
from core.models import ModelConfig
from core.service_gateway.agents import generalist, pi_react, subagents
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.subagents import (
    MAX_SUBAGENTS_PER_TURN,
    SUBAGENT_TOOL,
    SubagentPickError,
    SubagentRouting,
    build_catalog,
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


async def test_subagent_gets_no_ask_user_or_set_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent gets no ``ask_user`` or ``set_environment``, so the parent's question still works after it."""
    turn = _Turn()
    flag = generalist._TurnAuthoringFlag()
    programs: list[AgentProgram] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Record the nested program and report."""
        programs.append(program)
        return {"report": "ok"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    ask = generalist.ask_user_tool(flag)
    tools = [
        *_parent_tools(emit),
        ask,
        generalist.environment_tool(flag, lambda raw: {"error": "not in this test"}),
    ]
    tools.append(
        subagent_tool(
            routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
            tools=tools,
            build_lm=turn.build_lm,
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            binary="pi",
            exclude=generalist.SUBAGENT_EXCLUDED_TOOLS,
        )
    )

    assert await asyncio.to_thread(tools[-1], task="x") == "ok"

    assert set(programs[0].tools) == {"lookup", "submit"}
    question = {
        "question": "Which one?",
        "header": "Pick",
        "multiSelect": False,
        "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}],
    }
    shown = await ask.acall(questions_json=json.dumps({"questions": [question]}))
    assert isinstance(shown, dict)
    assert flag.asked


def test_subagent_effort_uses_its_own_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A BYOK effort the hosted ladder lacks stays as picked; an effort the BYOK ladder lacks is refused."""
    hosted = [_entry("byok/m", ["low", "high"])]
    monkeypatch.setattr(model_router, "get_catalog_cached", lambda: SimpleNamespace(models=hosted))
    # The parent's route would snap the BYOK pick onto the hosted ladder.
    assert model_router.effective_reasoning_effort("byok/m", "xhigh") == "high"
    catalog = build_catalog([_entry("byok/m", ["low", "xhigh"])], "byok/parent", None)
    routed = ModelConfig(name="byok/m", extra={"reasoning_effort": "high"})

    kept = router_module._with_subagent_effort(routed, catalog, "byok/m", "xhigh")

    assert kept.extra["reasoning_effort"] == "xhigh"
    assert router_module._with_subagent_effort(routed, catalog, "byok/m", None) is routed
    with pytest.raises(SubagentPickError, match=r"It accepts: low, xhigh\."):
        router_module._with_subagent_effort(routed, catalog, "byok/m", "medium")


# The same models as Pi lists them and as the remote catalogue lists them.
_PI_ROWS = [
    {"provider": "anthropic", "id": "claude-x", "reasoning": True, "thinkingLevelMap": {"minimal": None, "xhigh": "x"}},
    {"provider": "google", "id": "g", "reasoning": True},
    {"provider": "openai", "id": "gpt-y"},
    {"provider": "openai", "id": "o-max", "reasoning": True, "thinkingLevelMap": {"xhigh": "x", "max": "m"}},
]
_REMOTE_ROWS = [
    _entry("anthropic/claude-x", ["low", "medium", "high", "xhigh"]),
    _entry("google/g", ["minimal", "low", "medium", "high"]),
    _entry("openai/gpt-y", [], thinking=False),
    _entry("openai/o-max", ["minimal", "low", "medium", "high", "xhigh", "max"]),
]


@pytest.mark.parametrize(("parent", "parent_effort"), [("anthropic/claude-x", "high"), ("default", None)])
def test_local_pi_and_remote_allow_and_refuse_the_same_picks(
    monkeypatch: pytest.MonkeyPatch, parent: str, parent_effort: str | None
) -> None:
    """Parity: the local Pi path and the remote path allow and refuse the same model and effort picks."""
    local = pi.build_catalog(pi.catalog_models(_PI_ROWS), parent, parent_effort)
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(router_module, "get_catalog_cached", lambda: SimpleNamespace(models=_REMOTE_ROWS))
    extra = {"reasoning_effort": parent_effort} if parent_effort else {}
    remote = router_module._subagent_catalog(ModelConfig(name=parent, extra=extra))

    assert tool_parameters(local) == tool_parameters(remote)
    models = [None, "nope/unknown", *(entry.value for entry in _REMOTE_ROWS)]
    for model in models:
        for effort in (None, *REASONING_EFFORTS):
            outcomes = []
            for catalog in (local, remote):
                try:
                    outcomes.append(resolve_pick(catalog, model, effort))
                except SubagentPickError as error:
                    outcomes.append(str(error))
            assert outcomes[0] == outcomes[1], (model, effort)
