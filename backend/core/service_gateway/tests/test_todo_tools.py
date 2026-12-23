"""Tests for the chat agent's ``TodoWrite`` tool: its schema, replace semantics and stream events."""

from __future__ import annotations

import re

import dspy
import pytest

from core.local.chat_providers import claude
from core.local.chat_providers.base import PlanStep, PlanUpdated
from core.service_gateway.agents.cli_turn import _event_payload
from core.service_gateway.agents.generalist import chat_instructions
from core.service_gateway.agents.todo_tools import (
    TODO_WRITE_DESCRIPTION,
    TODO_WRITE_RESULT,
    TODO_WRITE_TOOL,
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


def _tool() -> tuple[dspy.Tool, list[dict]]:
    """Build the tool with a recording emitter.

    Returns:
        The tool and the list of emitted events.
    """
    events: list[dict] = []
    return todo_tool(events.append), events


def _todo_events(events: list[dict]) -> list[dict]:
    """Keep only the ``todo_update`` events.

    Args:
        events: Every emitted event.

    Returns:
        The ``todo_update`` events, in order.
    """
    return [event for event in events if event["event"] == "todo_update"]


def test_schema_matches_claude_code() -> None:
    """The tool has Claude Code's name, one ``todos`` array arg and the three required item fields."""
    tool, _ = _tool()
    assert tool.name == TODO_WRITE_TOOL == "TodoWrite"
    assert tool.args is not None
    assert list(tool.args) == ["todos"]
    todos = tool.args["todos"]
    assert todos["type"] == "array"
    assert todos["description"] == "The updated todo list"
    item = todos["items"]
    assert item["required"] == ["content", "status", "activeForm"]
    assert item["properties"]["status"]["enum"] == ["pending", "in_progress", "completed"]
    assert item["properties"]["content"]["minLength"] == 1
    assert item["properties"]["activeForm"]["minLength"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"content": "", "status": "pending", "activeForm": "Doing"},
        {"content": "Do", "status": "pending", "activeForm": ""},
        {"content": "Do", "status": "done", "activeForm": "Doing"},
        {"content": "Do", "status": "pending"},
    ],
)
def test_invalid_item_is_refused(bad: dict[str, str]) -> None:
    """An empty text, an unknown state or a missing field fails, and the card gets no event.

    Args:
        bad: One invalid item.
    """
    tool, events = _tool()
    with pytest.raises(ValueError):
        tool(todos=[bad])
    assert events == []


def test_each_call_replaces_the_whole_list() -> None:
    """A second call replaces the first list; it does not merge with it."""
    tool, events = _tool()
    assert tool(todos=[_item("Read", "in_progress"), _item("Fix", "pending")]) == TODO_WRITE_RESULT
    tool(todos=[_item("Ship", "in_progress")])
    assert _todo_events(events)[-1] == {
        "event": "todo_update",
        "data": {
            "explanation": "",
            "steps": [{"step": "Ship", "status": "in_progress", "active_form": "Shiping"}],
            "status": "active",
        },
    }


def test_empty_list_clears() -> None:
    """An empty list streams a list with no steps, which clears the card."""
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress")])
    tool(todos=[])
    assert _todo_events(events)[-1]["data"]["steps"] == []


def test_more_than_one_in_progress_is_kept() -> None:
    """As in Claude Code, "one item in_progress" is a rule of the description, not of the schema."""
    tool, events = _tool()
    tool(todos=[_item("Read", "in_progress"), _item("Fix", "in_progress")])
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
    assert start["arguments"] == {"todos": [_item("Read", "in_progress")]}
    assert end["status"] == "ok"


def test_list_is_proactive_not_on_request() -> None:
    """The description and the chat prompt start the list on the agent's own, with no "user asks" trigger."""
    description = TODO_WRITE_DESCRIPTION.lower()
    assert "the user asks for a to-do list" not in description
    assert "without being asked" in description
    assert "before your first other tool call" in description
    prompt = chat_instructions({TODO_WRITE_TOOL})
    rule = next(line for line in prompt.split("\n") if line.startswith("* The to-do list:"))
    assert "TodoWrite" in rule
    assert "on your own" in rule
    assert "before any other tool call" in rule
    assert not re.search(r"\bask", rule, re.IGNORECASE)
    assert "* The to-do list:" not in chat_instructions(set())
