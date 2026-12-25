"""Tests for the chat agent's ``TodoWrite`` tool: its schema, replace semantics and stream events."""

from __future__ import annotations

import re
from typing import Any

import dspy
import pytest

from core.local.chat_providers import claude
from core.local.chat_providers.base import PlanStep, PlanUpdated
from core.service_gateway.agents.cli_turn import _event_payload
from core.service_gateway.agents.generalist import chat_instructions
from core.service_gateway.agents.todo_tools import (
    TODO_WRITE_DESCRIPTION,
    TODO_WRITE_TOOL,
    TodoState,
    todo_tool,
)


def _item(content: str, status: str, active: str | None = None) -> dict[str, str]:
    """Build one to-do item as the model sends it.

    Args:
        content: The imperative text.
        status: The item's state.
        active: The present continuous text; ``content + "ing"`` when not given.

    Returns:
        The item dict.
    """
    return {"content": content, "status": status, "activeForm": active or f"{content}ing"}


def _tool(state: TodoState | None = None) -> tuple[dspy.Tool, list[dict]]:
    """Build the tool with a recording emitter.

    Args:
        state: The turn's list; an empty one when not given.

    Returns:
        The tool and the list of emitted events.
    """
    events: list[dict] = []
    return todo_tool(events.append, state or TodoState()), events


def _todo_events(events: list[dict]) -> list[dict]:
    """Keep only the ``todo_update`` events.

    Args:
        events: Every emitted event.

    Returns:
        The ``todo_update`` events, in order.
    """
    return [event for event in events if event["event"] == "todo_update"]


def test_schema_has_the_list_and_its_updates() -> None:
    """The tool takes a whole list or an update, and a step needs its text and state."""
    tool, _ = _tool()
    assert tool.name == TODO_WRITE_TOOL == "TodoWrite"
    assert tool.args is not None
    assert list(tool.args) == ["todos", "intro", "advance", "done", "start"]


def test_each_list_replaces_the_last() -> None:
    """A second list replaces the first one; it does not merge with it."""
    tool, events = _tool()
    first = tool(todos=[_item("Read", "in_progress"), _item("Fix", "pending")], intro="I fix it.")
    assert first == "List shown: 2 steps."
    tool(todos=[_item("Ship", "in_progress")])
    assert _todo_events(events)[-1] == {
        "event": "todo_update",
        "data": {"explanation": "", "steps": [{"step": "Ship", "status": "in_progress"}], "status": "active"},
    }


def test_advance_completes_the_step_and_starts_the_next() -> None:
    """``advance`` moves one step, keeps the intro and streams the whole list."""
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress"), _item("Fix", "pending")], intro="I fix it.")
    assert tool(advance=True) == "Step 2 of 2 is in progress."
    assert _todo_events(events)[-1]["data"] == {
        "explanation": "I fix it.",
        "steps": [{"step": "Read", "status": "completed"}, {"step": "Fix", "status": "in_progress"}],
        "status": "active",
    }


def test_done_and_start_move_steps_out_of_order() -> None:
    """``done`` and ``start`` take step numbers from 1."""
    tool, events = _tool()
    tool(todos=[_item("A", "in_progress"), _item("B", "pending"), _item("C", "pending")])
    tool(done=[1], start=3)
    steps = _todo_events(events)[-1]["data"]["steps"]
    assert [step["status"] for step in steps] == ["completed", "pending", "in_progress"]


@pytest.mark.parametrize("call", [{}, {"todos": []}, {"advance": True}, {"done": [1]}])
def test_a_call_that_changes_nothing_is_an_error(call: dict[str, Any]) -> None:
    """An empty call, an empty list or an update with no list streams an error and no list.

    Args:
        call: The arguments.
    """
    tool, events = _tool()
    assert tool(**call).startswith("Nothing changed.")
    assert _todo_events(events) == []
    assert events[-1]["data"]["status"] == "error"


def test_a_step_number_outside_the_list_changes_nothing() -> None:
    """A wrong number leaves the list as it was."""
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress")])
    assert tool(done=[2]) == "Nothing changed. Step numbers are whole numbers from 1 to 1."
    assert len(_todo_events(events)) == 1


@pytest.mark.parametrize("number", [float("inf"), float("-inf"), float("nan"), 1.5, 0])
def test_a_number_that_names_no_step_changes_nothing(number: float) -> None:
    """A number that is not a whole step number is an error for the model, not a crash.

    Args:
        number: The step number.
    """
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress")])
    for call in ({"done": [number]}, {"start": number}):
        assert tool(**call) == "Nothing changed. Step numbers are whole numbers from 1 to 1."
    assert len(_todo_events(events)) == 1


def test_a_long_saved_list_is_short_in_the_note() -> None:
    """A CLI's saved list can be long. The note has 12 short lines from the first open step, with their own numbers."""
    steps = [{"step": "x" * 500, "status": "completed" if n < 20 else "pending"} for n in range(1, 41)]
    note = TodoState({"explanation": "", "steps": steps}).note()
    assert note is not None
    lines = re.findall(r"^(\d+)\. \[\w+\] (x+)$", note, re.MULTILINE)
    assert lines == [(str(n), "x" * 160) for n in range(20, 32)]


def test_a_saved_list_comes_back_once_and_can_advance() -> None:
    """The first model call of a turn gets the saved open list, and an update works on it."""
    saved = {"explanation": "I fix it.", "steps": [{"step": "Read", "status": "in_progress"}, {"step": "Fix"}]}
    state = TodoState(saved)
    note = state.note()
    assert note is not None
    assert "1. [in_progress] Read" in note
    assert state.note() is None
    tool, _ = _tool(state)
    assert tool(advance=True) == "Step 2 of 2 is in progress."


def test_a_long_untouched_list_gets_one_reminder() -> None:
    """Ten replies with no list call bring one reminder, and the counts pass to the next turn."""
    state = TodoState()
    notes = [state.note() for _ in range(11)]
    assert notes[:10] == [None] * 10
    assert notes[10] is not None
    assert state.note() is None
    assert TodoState(None, state.counts()).note() is None


def test_more_than_one_in_progress_is_kept() -> None:
    """Two running steps are kept, and the result asks for one."""
    tool, events = _tool()
    result = tool(todos=[_item("Read", "in_progress"), _item("Fix", "in_progress")])
    assert "keep one" in result
    assert [step["status"] for step in _todo_events(events)[0]["data"]["steps"]] == ["in_progress", "in_progress"]


def test_cli_todo_keeps_active_form() -> None:
    """A Claude CLI ``TodoWrite`` keeps ``activeForm``, and the stream event carries it."""
    plan = claude.todo_plan({"todos": [_item("Read", "in_progress", "Reading files"), {"content": "Fix"}]})
    assert plan == PlanUpdated(steps=(PlanStep("Read", "in_progress", "Reading files"), PlanStep("Fix", "pending", "")))
    payload = _event_payload(plan)
    assert payload is not None
    assert payload["data"]["steps"] == [
        {"step": "Read", "status": "in_progress", "active_form": "Reading files"},
        {"step": "Fix", "status": "pending"},
    ]


def test_each_call_streams_a_tool_row() -> None:
    """A call streams ``tool_start``, the list, then an ok ``tool_end`` with one id, so the transcript gets a row."""
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress")])
    assert [event["event"] for event in events] == ["tool_start", "todo_update", "tool_end"]
    start, end = events[0]["data"], events[2]["data"]
    assert start["tool"] == end["tool"] == TODO_WRITE_TOOL
    assert start["id"] == end["id"]
    assert start["arguments"] == {"todos": [{"content": "Read", "status": "in_progress"}]}
    assert end["status"] == "ok"


def test_list_is_proactive_not_on_request() -> None:
    """The description and the chat prompt start the list on the agent's own, with no "user asks" trigger."""
    assert "Every request that changes something" in TODO_WRITE_DESCRIPTION
    prompt = chat_instructions({TODO_WRITE_TOOL})
    rule = next(line for line in prompt.split("\n") if line.startswith("* The to-do list:"))
    assert "TodoWrite" in rule
    assert "before any other tool" in rule
    assert not re.search(r"\bask", rule, re.IGNORECASE)
    assert "* The to-do list:" not in chat_instructions(set())
