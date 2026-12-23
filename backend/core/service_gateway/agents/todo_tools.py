"""Build ``TodoWrite``: the chat agent's to-do list, as Claude Code's tool of the same name.

The tool has Claude Code's name, input schema and replace semantics: each call
sends the whole list, which replaces the chat's previous list. The panel shows
the list from the ``todo_update`` event, the same event a local CLI's to-do
list streams, so both render in one card. The backend keeps no list: the agent
reads its last call in the chat, and the router saves the turn's last event for
the card.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal

import dspy
from pydantic import BaseModel, Field

TODO_WRITE_TOOL = "TodoWrite"

TODO_WRITE_RESULT = (
    "The to-do list is updated. Keep using it to track your progress. Continue with the current tasks if there are any."
)

# An original description with the same rules as Claude Code's tool. The
# vendor's own text is not copied into this public repository.
TODO_WRITE_DESCRIPTION = """Use this tool to make and keep a structured to-do list for the current task in this chat. It helps you track progress, keep complex work in order and show the user how far the work is.

## When to use this tool
Start the list on your own, without being asked: at the beginning of any task with 3 or more steps, write it before your first other tool call, and keep it current until the task is done.
Use it in these cases:
1. The task has 3 or more different steps or actions.
2. The task is not trivial and needs careful planning or many operations.
3. The user gives you more than one task (a numbered or comma-separated list).
4. You get new instructions: record the requirements as to-do items.
5. You start a task: mark it in_progress BEFORE you begin. Ideally, only one item is in_progress at a time.
6. You finish a task: mark it completed, and add any follow-up tasks that you found.

## When not to use this tool
Do not use it when:
1. There is only one simple task.
2. The task is trivial, and a list gives no benefit.
3. You can do the task in fewer than 3 trivial steps.
4. The request is only a conversation or a question.
If there is only one trivial task, do it directly.

## Task states and management
1. States:
   - pending: not started.
   - in_progress: you work on it now. Keep only ONE item in this state.
   - completed: finished.
   Each item has two forms of its text:
   - content: the imperative form, what to do ("Run the tests").
   - activeForm: the present continuous form, shown while you do it ("Running the tests").
2. Management:
   - Update the status while you work.
   - Mark an item completed IMMEDIATELY when you finish it. Do not collect several completions.
   - Exactly ONE item is in_progress at any time, not fewer and not more.
   - Finish the current item before you start a new one.
   - Remove items that are no longer necessary.
3. Completion:
   - Mark an item completed only when it is fully done.
   - If an error or a blocker stops you, keep the item in_progress, and add a new item for what must be solved.
   - Never mark an item completed when tests fail, the work is partial, errors are not solved, or a necessary file or dependency is missing.
4. Breakdown:
   - Make specific items that you can act on.
   - Split complex work into smaller steps.
   - Always give both forms: content and activeForm.

Each call sends the whole list. It replaces the previous list. When in doubt, use this tool: it shows the user that you are careful and that the work is complete."""


class TodoItem(BaseModel):
    """One to-do item, as Claude Code's ``TodoWrite`` takes it."""

    content: str = Field(min_length=1, description="What to do, in the imperative form.")
    status: Literal["pending", "in_progress", "completed"]
    activeForm: str = Field(min_length=1, description="The present continuous form, shown while the item runs.")  # noqa: N815


def todo_event(todos: list[dict[str, str]]) -> dict:
    """Build the ``todo_update`` stream event for a whole list.

    Args:
        todos: The list, as ``{content, status, activeForm}`` dicts.

    Returns:
        The event, in the shape a CLI's ``PlanUpdated`` streams.
    """
    steps = [{"step": todo["content"], "status": todo["status"], "active_form": todo["activeForm"]} for todo in todos]
    return {"event": "todo_update", "data": {"explanation": "", "steps": steps, "status": "active"}}


def todo_tool(emit: Callable[[dict], None]) -> dspy.Tool:
    """Build ``TodoWrite`` for one turn.

    The list streams as a ``todo_update`` event and shows in the panel's
    to-do card. Each call also streams a ``tool_start`` and ``tool_end``, so
    the transcript gets an "Updated to-do list" row, as a local CLI's
    ``TodoWrite`` gets.

    Args:
        emit: The turn's stream event emitter; safe to call from any thread.

    Returns:
        The tool, unwrapped.
    """

    def todo_write(todos: list[TodoItem]) -> str:
        """Replace the chat's to-do list with ``todos``.

        Args:
            todos: The whole new list; the schema checks each item.

        Returns:
            The fixed result text.
        """
        new = [item.model_dump() for item in todos]
        call_id = uuid.uuid4().hex[:12]
        emit(
            {
                "event": "tool_start",
                "data": {"id": call_id, "tool": TODO_WRITE_TOOL, "reason": "", "arguments": {"todos": new}},
            }
        )
        emit(todo_event(new))
        emit(
            {
                "event": "tool_end",
                "data": {"id": call_id, "tool": TODO_WRITE_TOOL, "status": "ok", "result": TODO_WRITE_RESULT},
            }
        )
        return TODO_WRITE_RESULT

    return dspy.Tool(
        todo_write,
        name=TODO_WRITE_TOOL,
        desc=TODO_WRITE_DESCRIPTION,
        arg_desc={"todos": "The updated todo list"},
    )
