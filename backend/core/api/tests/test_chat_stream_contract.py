"""The server side of the chat stream contract in ``contracts/chat-stream`` (SKY-1726).

The web app reads the same schema and recorded streams, see ``contracts/README.md``.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
from collections.abc import AsyncIterator, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy.engine import Engine

from ...exceptions import ServiceError
from ...local.chat_providers.base import (
    BackgroundEnded,
    ContextCompacted,
    ContextCompacting,
    ContextItem,
    GoalUpdated,
    InputOption,
    InputQuestion,
    Notice,
    PlanStep,
    PlanUpdated,
    PromptSuggestions,
    ProposedPlan,
    ProviderEvent,
    ReasoningDelta,
    ToolsListed,
    UsageUpdated,
    UserInputRequested,
)
from ...models import ModelConfig
from ...service_gateway.agents import cli_turn, generalist
from ...service_gateway.agents.chat_start_steps import StartSteps, tell_traffic_stop
from ...service_gateway.agents.pi_bridge import PiEventTranslator
from ...service_gateway.agents.steering import steer_applied
from ...service_gateway.agents.subagent_runs import (
    SUBAGENT_BEGAN_EVENT,
    SUBAGENT_COLLECTED_EVENT,
    SUBAGENT_NOTICES_EVENT,
    SUBAGENT_WAITING_EVENT,
)
from ...service_gateway.agents.todo_tools import TodoItem, TodoState, todo_tool
from ...service_gateway.agents.tool_output import ToolOutputStream
from ...service_gateway.language_models import OwnKeyLM
from ..routers import _helpers as helpers_mod
from ..routers import generalist_agent as agent_mod
from ..routers import turn_events
from .test_generalist_persistence import (  # noqa: F401
    _fund,
    _post_turn,
    _session_token,
    persistence_client,
    running_chat,
)
from .test_turn_events import _ended, _follow, _start, chat  # noqa: F401

_CORE = Path(__file__).resolve().parents[2]
_CONTRACT = _CORE.parents[1] / "contracts" / "chat-stream"
_SCHEMA = json.loads((_CONTRACT / "schema.json").read_text("utf-8"))
_EVENTS = frozenset(_SCHEMA["properties"]["event"]["anyOf"][0]["enum"])
_FIXTURES = sorted((_CONTRACT / "fixtures").glob("*.sse"))

# The turn's wrapper takes these out, so no client gets them.
_INTERNAL = frozenset(
    {
        "context_state",
        "turn_metadata",
        "cli_session",
        SUBAGENT_COLLECTED_EVENT,
        SUBAGENT_BEGAN_EVENT,
        SUBAGENT_NOTICES_EVENT,
    }
)

# These routes stream runs, checks and previews. Their events are not chat events.
_OTHER_STREAMS = frozenset(
    {
        "api/routers/optimizations/_local.py",
        "api/routers/optimizations/log_stream.py",
        "api/routers/wizard_preflight.py",
        "api/routers/workflows.py",
    }
)

# Only the turn's log writes these, as text.
_TEXT_EVENTS = frozenset({"turn_replay", "turn_end"})

# Only the adapter of the local chat engine sends these. Its own type check compares them with the schema.
_ENGINE_EVENTS = frozenset({"agent_request"})

# The turn's wrapper renames ``outcome`` to ``backgroundEnd`` before the event leaves the server.
_INTERNAL_FIELDS = {"background_end": frozenset({"outcome"})}


def _frames(stream: str) -> list[dict[str, Any]]:
    """Read the frames of an SSE stream.

    Args:
        stream: The stream's text.

    Returns:
        One dict with ``event``, ``data`` and maybe ``id`` for each frame that is not a comment.
    """
    frames = []
    for block in stream.split("\n\n"):
        lines = [line.split(": ", 1) for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            frame: dict[str, Any] = dict(lines)
            frames.append({**frame, "data": json.loads(frame["data"])})
    return frames


def _problems(frames: list[dict[str, Any]]) -> list[str]:
    """Check frames against the schema.

    Args:
        frames: The frames.

    Returns:
        One line for each problem.
    """
    validator = Draft202012Validator(_SCHEMA)
    return [
        f"{frame['event']} {error.json_path}: {error.message}"
        for frame in frames
        for error in validator.iter_errors(frame)
    ]


def test_the_schema_is_valid_and_has_one_entry_for_each_event() -> None:
    """Each event name points at its own entry, so no event passes without a check."""
    Draft202012Validator.check_schema(_SCHEMA)
    checked = {rule["if"]["properties"]["event"]["const"]: rule["then"] for rule in _SCHEMA["allOf"]}
    assert set(checked) == _EVENTS
    for name, rule in checked.items():
        assert rule == {"properties": {"data": {"$ref": f"#/$defs/{name}"}}}
        assert _SCHEMA["$defs"][name]["additionalProperties"] is False


@pytest.mark.parametrize("path", _FIXTURES, ids=lambda path: path.stem)
def test_a_recorded_stream_matches_the_schema(path: Path) -> None:
    """The streams that the web tests read are streams that the server can send.

    Args:
        path: The recorded stream.
    """
    assert path.with_suffix(".expected.json").exists()
    assert _problems(_frames(path.read_text("utf-8"))) == []


def test_the_recorded_streams_cover_every_event() -> None:
    """An event with no recorded stream has no web test.

    The web sends undelivered answers again as a new turn, so no single stream can show that event.
    """
    recorded = {frame["event"] for path in _FIXTURES for frame in _frames(path.read_text("utf-8"))}
    assert _EVENTS - recorded == {"user_input_undelivered"}


async def _built_events() -> list[dict[str, Any]]:
    """Build a turn's events with the server's own builders.

    Returns:
        The events, in the order of a possible turn. They hold every internal event too.
    """
    events: list[dict[str, Any]] = []
    emit = events.append

    start = StartSteps(emit, skipped=("setup",))
    start.set("repository", "active", new=True)
    start.fail("no network")
    start.ready()
    tell_traffic_stop(emit, measured=True)

    pi = PiEventTranslator(emit, reply_tool="submit", reply_arg="reply", pending_skip=frozenset())
    pi.feed({"type": "turn_start"})
    for update in (
        {"type": "thinking_delta", "delta": "hm"},
        {"type": "text_delta", "delta": "I look."},
        {"type": "toolcall_start", "contentIndex": 0, "toolName": "create_artifact"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "# Hi"}'},
        {"type": "toolcall_end", "contentIndex": 0},
        {"type": "toolcall_start", "contentIndex": 1, "toolName": "submit"},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '{"reply": "Done'},
    ):
        pi.feed({"type": "message_update", "assistantMessageEvent": update})

    todo_tool(emit, TodoState()).func(todos=[TodoItem(content="Fix", status="in_progress")], intro="One step")

    emit({"event": "tool_start", "data": {"id": "b1", "tool": "sh", "reason": "", "arguments": {}, "kind": "command"}})
    output = ToolOutputStream("b1", emit)
    output.write("x" * 100_000)
    output.close()
    emit({"event": "tool_end", "data": {"id": "b1", "tool": "sh", "status": "ok", "result": "", "background": True}})

    question = InputQuestion(id="q", question="Which?", options=(InputOption("A"),))
    provider_events: list[ProviderEvent] = [
        ReasoningDelta("more", replaces="m", parent_call_id="b1"),
        PlanUpdated((PlanStep("Read", "completed", "Reading"),), explanation="Two"),
        ProposedPlan("1. Fix"),
        ContextCompacting(),
        ContextCompacting(active=False),
        ContextCompacted(),
        Notice("warning", "slow", retry_in_s=2.5),
        PromptSuggestions(("Go on",)),
        BackgroundEnded(call_id="b1", outcome="failed", reason="time_limit", exit_code=1, output="killed", report="r"),
        GoalUpdated("Green", "active"),
        ToolsListed(("Read",)),
    ]
    for provider_event in provider_events:
        payload = cli_turn._event_payload(provider_event)
        assert payload is not None
        emit(payload)
    usage = UsageUpdated(
        used_tokens=10,
        context_window=100,
        rows=(("system_prompt", 10),),
        row_items=(("system_prompt", (ContextItem("a", 5, "b"),)),),
        count_method="cli",
    )
    live = cli_turn.context_usage_payload(usage)
    emit({**live, "data": {**live["data"], "live": True}})
    emit(cli_turn._final_usage(usage, 0.1, [usage]))
    emit(steer_applied([("st-1", "also this")]))

    approvals = generalist.ApprovalRegistry()
    inputs = generalist.UserInputRegistry()
    loop = asyncio.get_running_loop()

    def answer(event: dict[str, Any]) -> None:
        """Keep one event, and answer it as the user does.

        Args:
            event: The event.
        """
        emit(event)
        if event["event"] == "pending_approval":
            loop.call_soon(approvals.resolve, event["data"]["id"], True)
        elif event["event"] == "user_input_request":
            loop.call_soon(partial(inputs.resolve, event["data"]["request_id"], "alice", {"q": ["A"]}))

    card = {"id": "a1", "tool": "command", "kind": "command", "title": "t", "detail": "d", "arguments": {"n": 1.0}}
    assert await generalist._ask_native_approval(approvals, answer, None, card) == (True, "once")
    questions = cli_turn._questions(UserInputRequested("r", (question,)))
    assert await generalist._ask_user_input(inputs, answer, "alice", questions) == {"q": ["A"]}

    emit({"event": SUBAGENT_WAITING_EVENT, "data": {"id": "b1", "waiting": True}})
    emit({"event": "turn_metadata", "data": {"allowed_tools": ["sh"], "tool_schema_hashes": {}}})
    emit({"event": "cli_session", "data": {"session": "s", "turns": 1}})
    emit({"event": SUBAGENT_NOTICES_EVENT, "data": {"ids": ["b1"]}})
    for name in (SUBAGENT_BEGAN_EVENT, SUBAGENT_COLLECTED_EVENT):
        emit({"event": name, "data": {"id": "b1"}})
    emit({"event": "context_state", "data": {"system_and_tools": 5}})
    return events


def _turn(
    client: tuple[TestClient, Engine], monkeypatch: pytest.MonkeyPatch, last: dict[str, Any]
) -> list[dict[str, Any]]:
    """Run a fake turn through the real route, with the events of the server's own builders.

    Args:
        client: The chat route's client and its database.
        monkeypatch: Replaces the agent.
        last: The turn's last event.

    Returns:
        The frames that the client got.
    """
    events = asyncio.run(_built_events())

    async def turn(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Send the built events, then the end."""
        for event in [*events, last]:
            yield event

    assert {event["event"] for event in events} >= _INTERNAL
    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    _fund(client[1])
    response = _post_turn(client[0], "hi", _session_token())
    assert response.status_code == 200
    return _frames(response.text)


def test_the_events_of_a_turn_match_the_schema(
    persistence_client: tuple[TestClient, Engine],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the server's builders make still matches after the turn's wrappers, and no internal event gets out.

    Args:
        persistence_client: The chat route's client and its database.
        monkeypatch: Replaces the agent.
    """
    done = {"event": "done", "data": {"assistant_message": "Done", "model": "m", "served_model": None}}
    frames = _turn(persistence_client, monkeypatch, done)
    assert _problems(frames) == []
    names = {frame["event"] for frame in frames}
    assert not names & _INTERNAL
    assert names >= {"conversation_meta", "background_end", "todo_update", "tool_args_patch", "context_usage", "done"}


def test_a_failed_turn_matches_the_schema(
    persistence_client: tuple[TestClient, Engine],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``error`` event of a refused turn has the fields of the schema.

    Args:
        persistence_client: The chat route's client and its database.
        monkeypatch: Replaces the agent.
    """
    data = generalist._service_error_payload(ServiceError("no"))
    frames = _turn(persistence_client, monkeypatch, {"event": "error", "data": data})
    assert _problems(frames) == []
    assert frames[-1]["event"] == "error"


async def test_the_recorded_rejoin_is_what_the_servers_log_writes(
    chat: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``detached`` has both connections of a client that left a turn and came back, ``joined`` a client that came late.

    The turn, its log and both routes are real. Only the values that differ in
    each run have fixed ones in the file.

    Args:
        chat: The served chat routes.
        monkeypatch: Replaces the agent, the log's store and the measured numbers.
    """

    async def turn(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Write a part of the turn, wait until the client left, and write the rest."""
        yield {"event": "message_patch", "data": {"chunk": "one, "}}
        yield {"event": "tool_start", "data": {"id": "i1", "tool": "read_file", "reason": "", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "i1", "tool": "read_file", "status": "ok", "result": "3"}}
        yield {"event": "message_patch", "data": {"chunk": "two, "}}
        await chat.gate.wait()
        yield {"event": "message_patch", "data": {"chunk": "three."}}
        yield {"event": "done", "data": {"assistant_message": "one, two, three.", "model": "acme/large"}}

    stats = {**dict.fromkeys(helpers_mod._USAGE_KEYS), "input_tokens": 1200, "output_tokens": 80, "cents": 0.4}
    monkeypatch.setattr(
        helpers_mod, "_turn_stats", lambda *_args: {**stats, "cost_partial": False, "duration_ms": 4200}
    )
    monkeypatch.setattr(turn_events, "_store", turn_events.MemoryTurnLogs())
    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)

    first = _start(chat, text="Count to three")
    await first.until("two, ")
    await first.leave()
    log_id, number, _ = first.events[-3]
    # The turn never waits for its log, so this read waits until the last event is there.
    assert await turn_events.turn_log_store().read(first.turn_id, number + 1)
    late = _follow(chat, first.turn_id)
    await late.until("two, ")
    chat.gate.set()
    second = _follow(chat, first.turn_id, f"{log_id}:{number}")
    streams = {"detached": first.text + await second.end(), "joined": await late.end()}
    await _ended()

    fixed = (
        (log_id, "5f0c5f0c5f0c5f0c"),
        (r'(?<="conversation_id": ")[^"]+', "c-detached"),
        (r'(?<="title": ")[^"]+', "Count to three"),
        (r'(?<="turn_id": ")\d+', "101"),
        (r'(?<="user_message_id": )\d+', "101"),
        (r'(?<="updated_from": ")[^"]+|(?<="updated_at": ")[^"]+', "2026-12-27T10:00:00+00:00"),
        (r'(?<="final_answer_at": )\d+', "1798365600000"),
    )
    for name, written in streams.items():
        for pattern, value in fixed:
            written = re.sub(pattern, value, written)
        assert _problems(_frames(written)) == []
        assert written == (_CONTRACT / "fixtures" / f"{name}.sse").read_text("utf-8")


async def test_the_answer_to_a_repeated_send_of_an_ended_turn_matches_the_schema(chat: Any) -> None:  # noqa: F811
    """The same send again gives the first turn as JSON, once that turn ended.

    Args:
        chat: The served chat routes.
    """
    chat.gate.set()
    first = _start(chat, client_turn_id="0123456789abcdef")
    await first.end()
    again = _start(chat, client_turn_id="0123456789abcdef")
    answer = json.loads(await again.end())
    validator = Draft202012Validator({"$ref": "#/$defs/RepeatedSend", "$defs": _SCHEMA["$defs"]})
    assert [error.message for error in validator.iter_errors(answer)] == []
    assert answer == {"conversation_id": chat.conversation_id, "turn_id": first.turn_id, "state": "finished"}


def test_the_events_of_a_turn_on_the_users_own_key_match_the_schema() -> None:
    """A turn on a saved key changes events after the agent wrote them, where the code scan cannot see it."""

    async def adapted() -> list[dict[str, Any]]:
        """Send each event that such a turn changes through its adapter."""
        config = ModelConfig(name="openai/m", token_source="byok", byok_provider="openai", extra={"api_key": "sk-test"})
        lm = OwnKeyLM("openai/m", api_key="sk-test")
        lm.usage_totals.own_key_failed = True

        async def turn() -> AsyncIterator[dict[str, Any]]:
            """Send the events as the agent writes them."""
            yield {"event": "compaction_error", "data": {"reason": "threshold", "cents": None}}
            yield {"event": "error", "data": {"error": "invalid key"}}

        events = agent_mod._own_key_events(turn(), "openai::openai/m", config, [lm], {"sk-test"})
        return [event async for event in events]

    failed, error = asyncio.run(adapted())
    assert _problems([failed, error]) == []
    assert failed["data"]["provider"] == "openai"
    assert error["data"]["code"] == "agent.own_key.failed"
    assert set(error["data"]["params"]) == {"provider", "reason"}


@pytest.mark.parametrize(
    "frame",
    [
        {"event": "brand_new", "data": {}},
        {"event": "message_patch", "data": {"text": "renamed"}},
        {"event": "message_patch", "data": {"chunk": "a", "brand_new": 1}},
    ],
)
def test_a_change_without_a_schema_entry_is_a_problem(frame: dict[str, Any]) -> None:
    """A new event, a renamed field and a new field each fail the check.

    Args:
        frame: The changed frame.
    """
    assert _problems([frame])


def _strings(node: ast.expr, scope: ast.AST, constants: dict[str, str]) -> set[str]:
    """Find the strings that an event name can be.

    Args:
        node: The expression of the name.
        scope: The module's tree, to follow a local variable.
        constants: The value of each module constant.

    Returns:
        The strings; none when the name cannot be read from the code.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _strings(node.body, scope, constants) | _strings(node.orelse, scope, constants)
    if not isinstance(node, ast.Name):
        return set()
    if node.id in constants:
        return {constants[node.id]}
    return {
        name
        for assign in ast.walk(scope)
        if isinstance(assign, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.id for t in assign.targets)
        for name in _strings(assign.value, scope, {})
    }


def _emitted() -> Iterator[tuple[str, set[str], ast.expr]]:
    """Find every ``{"event": ..., "data": ...}`` that the chat's code writes.

    Yields:
        The place in the code, the names that the event can have, and the expression of its data.
    """
    trees = {
        path.relative_to(_CORE).as_posix(): ast.parse(path.read_text("utf-8"))
        for path in _CORE.rglob("*.py")
        if "tests" not in path.parts
    }
    constants = {
        target.id: node.value.value
        for tree in trees.values()
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id.endswith("_EVENT")
    }
    for file, tree in trees.items():
        if file in _OTHER_STREAMS:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = _fields(node)
            if {"event", "data"} <= set(keys):
                yield f"{file}:{node.lineno}", _strings(keys["event"], tree, constants), keys["data"]


def _fields(node: ast.Dict) -> dict[str, ast.expr]:
    """Read the fields of a dict that are written as plain strings.

    Args:
        node: The dict in the code. A ``**`` entry names no field.

    Returns:
        The expression of each field.
    """
    return {
        key.value: value
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }


def test_every_event_in_the_code_has_a_schema_entry() -> None:
    """A new event type or field fails here, also when no test turn sends it."""
    problems = []
    found: set[str] = set()
    for place, names, data in _emitted():
        found |= names
        if not names:
            problems.append(f"{place}: write the event's name as a constant, so that this test can read it")
        for name in sorted(names - _INTERNAL):
            if name not in _EVENTS:
                problems.append(f"{place}: {name} has no entry in contracts/chat-stream/schema.json")
                continue
            if not isinstance(data, ast.Dict):
                continue
            entry = _SCHEMA["$defs"][name]
            if unknown := set(_fields(data)) - set(entry["properties"]) - _INTERNAL_FIELDS.get(name, frozenset()):
                problems.append(f"{place}: {name} has fields that are not in the schema: {sorted(unknown)}")
    assert problems == []
    assert found == (_EVENTS - _TEXT_EVENTS - _ENGINE_EVENTS) | _INTERNAL
    # These frames are plain text: they go out after the stream broke, or after the turn.
    raw = "".join((_CORE / f"api/routers/{name}.py").read_text("utf-8") for name in ("generalist_agent", "turn_events"))
    texts = re.findall(r"event: (\w+)\\ndata: (\{.*?\})\\n\\n", raw)
    # The data of ``turn_replay`` is made as it goes out. The recorded stream ``joined`` checks it.
    fixed = [{"event": name, "data": json.loads(data)} for name, data in texts if name != "turn_replay"]
    assert _problems(fixed) == []
    assert {name for name, _ in texts} == {"error", *_TEXT_EVENTS}
