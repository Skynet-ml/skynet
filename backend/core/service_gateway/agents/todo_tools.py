"""Build ``TodoWrite``: the chat agent's to-do list, with the behavior of Claude's own task list.

A call sends the whole list, or moves the steps of the list that is there
(``advance``, ``done``, ``start``). :class:`TodoState` keeps the list for the
turn. The router gives it the chat's saved list at the start of the turn,
because the replayed history holds no call arguments. The panel shows the list
from the ``todo_update`` event, the same event a local CLI's to-do list
streams, so both render in one card. The event always holds the full list.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any

import dspy
from pydantic import BaseModel, ConfigDict, Field

TODO_WRITE_TOOL = "TodoWrite"

_MAX_STEPS = 12
_MAX_STEP_CHARS = 160
# Claude Code's own values, counted in model replies: how long the list stays
# untouched before a reminder, and the space between two reminders.
_REPLIES_SINCE_WRITE = 10
_REPLIES_BETWEEN_REMINDERS = 10
_STATUSES = frozenset({"pending", "in_progress", "completed"})

_REMINDER = (
    "Reminder from the app, not from the user: the to-do list did not change for a while. If this work has "
    "several steps, start or update the list with your next tool call. Ignore this if a list does not fit, "
    "and do not mention it."
)
_RESTORED = "Note from the app: your to-do list from before the user's last message still has open steps."
_RESTORED_END = (
    "If you continue that work, send the whole list again, updated, with your first tool call. If the request "
    "is new, write a new list or none. Do not mention this note."
)

# An original description with the same behavior as Claude's tool. The
# vendor's own text is not copied into this public repository.
TODO_WRITE_DESCRIPTION = """Keep the to-do list that the app shows the user under their latest message while you work. Every request that changes something, or that needs more than one tool call besides `submit`, gets a list. Only a plain answer or a single lookup does not.

Never spend a reply on this tool alone. Send it in the same reply as another tool call, placed first, so it costs no extra step.

## Calls
- First call, with the first tool call of the turn, even one that only reads: {"intro": "...", "todos": [...]}. Send the whole plan in order. Make the step you start "in_progress" and the rest "pending". If you must look around first, make that step one and refine the list when you know more.
- Next step: {"advance": true}, with the call that begins it. It completes the running step and starts the next pending one.
- Out of order: {"done": [2], "start": 4}. The numbers start at 1.
- The plan changed, or the user sent a new message: send {"todos": [...]} again, the whole new list, so the user never sees an old plan.

## Rules
- Write short imperative phrases, about 7 words at most, with no numbers in front. A list has at most 12 steps.
- Keep exactly one step in_progress while you work.
- Complete a step only when it is fully done. When something blocks it, keep it in progress and add a step for the blocker.
- Leave the last step in progress. The app checks it off when your turn ends normally.
- Do not also write the plan as a list in your message.

## Requests that get a list
- "Rename this setting and update the docs": two changes.
- "Why did my last run fail?": you read the run, its log and the code.
- "Set up a run on my repository": several steps with choices.

## Requests that get no list
- "What does Best-of-N do?": a plain answer.
- "What is my balance?": one lookup.
- "Thanks.": conversation."""


class TodoItem(BaseModel):
    """One to-do step, as the model sends it."""

    # The fields have defaults so one bad step does not refuse the whole list; the schema still asks for both.
    model_config = ConfigDict(json_schema_extra={"required": ["content", "status"]})

    content: str = Field(default="", description="What to do, in the imperative form.")
    status: str = Field(default="pending", description='"pending", "in_progress" or "completed".')


def _numbers(steps: list[int]) -> str:
    """Join step numbers for a result text.

    Args:
        steps: The 1-based step numbers.

    Returns:
        The numbers with commas.
    """
    return ", ".join(str(step) for step in steps)


class TodoState:
    """The to-do list of one turn, and how long the model left it untouched.

    Hold ``lock`` for a change and its events: a script can call the tool from
    several threads, and the panel shows the last event.
    """

    def __init__(self, saved: dict[str, Any] | None = None, untouched: dict[str, Any] | None = None) -> None:
        """Start from what the chat saved.

        Args:
            saved: The chat's latest saved list, ``{explanation, steps}``, or ``None``.
            untouched: The :meth:`counts` that the chat's last turn saved, or ``None``.
        """
        self.lock = threading.Lock()
        saved = saved or {}
        self.intro = str(saved.get("explanation") or "")
        self.steps: list[dict[str, str]] = [
            {"content": str(step.get("step") or ""), "status": str(step.get("status") or "pending")}
            for step in saved.get("steps") or []
        ]
        self._restored = any(step["status"] != "completed" for step in self.steps)
        untouched = untouched or {}
        self._since_write = int(untouched.get("write") or 0)
        self._since_reminder = int(untouched.get("reminder") or 0)
        self._replied = False

    def counts(self) -> dict[str, int]:
        """Return the replies since the last list call and the last reminder, for the chat's next turn.

        Returns:
            ``{write, reminder}``.
        """
        last = int(self._replied)
        return {"write": self._since_write + last, "reminder": self._since_reminder + last}

    def note(self, silent: bool = False) -> str | None:
        """Count one model call, and return what the app tells the model before it.

        Args:
            silent: Only count; the call is a forced ``submit``.

        Returns:
            The saved list on the turn's first call, a reminder after a long time without a list call, or ``None``.
        """
        with self.lock:
            first = not self._replied
            if not first:
                self._since_write += 1
                self._since_reminder += 1
            self._replied = True
            if silent:
                return None
            if first and self._restored:
                self._since_reminder = 0
                return f"{_RESTORED}\n{self._listed()}\n{_RESTORED_END}"
            if self._since_write < _REPLIES_SINCE_WRITE or self._since_reminder < _REPLIES_BETWEEN_REMINDERS:
                return None
            self._since_reminder = 0
            return f"{_REMINDER}\n{self._listed()}" if self.steps else _REMINDER

    def _listed(self) -> str:
        """Write the steps as numbered lines.

        Returns:
            One ``1. [status] content`` line for each step, at most ``_MAX_STEPS`` of them.
        """
        # A list that a CLI saved has no limits of its own, so a long one starts at its first open step.
        opened = next((i for i, step in enumerate(self.steps) if step["status"] != "completed"), 0)
        first = max(0, min(opened, len(self.steps) - _MAX_STEPS))
        return "\n".join(
            f"{n}. [{step['status']}] {step['content'][:_MAX_STEP_CHARS]}"
            for n, step in enumerate(self.steps[first : first + _MAX_STEPS], first + 1)
        )

    def apply(
        self,
        todos: list[TodoItem] | None,
        intro: str | None,
        advance: bool | None,
        done: list[float] | None,
        start: float | None,
    ) -> tuple[str, bool]:
        """Change the list. An error changes nothing.

        Args:
            todos: The whole new list; it wins over an update.
            intro: The sentence above the list; an update without one keeps the last.
            advance: Whether to complete the running step and start the next one.
            done: The 1-based numbers of finished steps.
            start: The 1-based number of the step to start.

        Returns:
            The result text, and whether it is an error.
        """
        moves = bool(advance or done or start is not None)
        if todos or (todos is not None and not moves):
            new = [
                {"content": text[:_MAX_STEP_CHARS], "status": item.status if item.status in _STATUSES else "pending"}
                for item in todos
                if (text := " ".join(item.content.split()))
            ][:_MAX_STEPS]
            if not new:
                return "Nothing changed. Give at least one step with content and a status.", True
            self._store(new, " ".join((intro or "").split()))
            text = f"List shown: {len(new)} steps."
            if sum(step["status"] == "in_progress" for step in new) > 1:
                text += " More than one step is in progress; keep one."
            if moves:
                text += " advance, done and start were ignored, because todos replaces the list."
            return text, False
        if not moves:
            return "Nothing changed. Send todos, advance, or done and start.", True
        if not self.steps:
            return "Nothing changed. There is no list yet; send todos.", True
        numbers = [*(done or []), *([start] if start is not None else [])]
        if any(not 1 <= number <= len(self.steps) or number != int(number) for number in numbers):
            return f"Nothing changed. Step numbers are whole numbers from 1 to {len(self.steps)}.", True
        new = [dict(step) for step in self.steps]
        for number in done or []:
            new[int(number) - 1]["status"] = "completed"
        if start is not None:
            new[int(start) - 1]["status"] = "in_progress"
        if advance:
            _advance(new)
        self._store(new, " ".join((intro or "").split()) or self.intro)
        return self._progress(), False

    def _store(self, steps: list[dict[str, str]], intro: str) -> None:
        """Keep the new list and restart the count to the next reminder.

        Args:
            steps: The whole new list.
            intro: The sentence above it.
        """
        self.steps, self.intro = steps, intro
        # The reply that holds this call ends after it, and it does not count.
        self._since_write = -1

    def _progress(self) -> str:
        """Say where the list is after an update.

        Returns:
            The result text.
        """
        total = len(self.steps)
        running = [n for n, step in enumerate(self.steps, 1) if step["status"] == "in_progress"]
        if len(running) == 1:
            return f"Step {running[0]} of {total} is in progress."
        if running:
            return (
                f"Steps {_numbers(running)} of {total} are in progress. "
                f'Keep one: send {{"done": [{running[0]}]}} for a finished step.'
            )
        waiting = [n for n, step in enumerate(self.steps, 1) if step["status"] != "completed"]
        if not waiting:
            return f"All {total} steps are done."
        return (
            f"No step is in progress ({total - len(waiting)} of {total} done). "
            f'Send {{"start": {waiting[0]}}} to start one.'
        )


def _advance(steps: list[dict[str, str]]) -> None:
    """Complete the first running step and start the pending step after it.

    Args:
        steps: The list, changed in place. With no pending step after the
            running one, the first pending step anywhere starts.
    """
    running = next((i for i, step in enumerate(steps) if step["status"] == "in_progress"), None)
    if running is not None:
        steps[running]["status"] = "completed"
    waiting = [i for i, step in enumerate(steps) if step["status"] == "pending"]
    if waiting:
        steps[next((i for i in waiting if running is not None and i > running), waiting[0])]["status"] = "in_progress"


def todo_tool(emit: Callable[[dict], None], state: TodoState) -> dspy.Tool:
    """Build ``TodoWrite`` for one turn.

    A good call streams a ``todo_update`` event with the full list, which
    shows in the panel's to-do card. Each call also streams a ``tool_start``
    and ``tool_end``, as a local CLI's list call does.

    Args:
        emit: The turn's stream event emitter; safe to call from any thread.
        state: The turn's list.

    Returns:
        The tool, unwrapped.
    """

    def todo_write(
        todos: list[TodoItem] | None = None,
        intro: str | None = None,
        advance: bool | None = None,
        done: list[float] | None = None,
        start: float | None = None,
    ) -> str:
        """Replace the to-do list, or move its steps.

        Args:
            todos: The whole new list.
            intro: The sentence above the list.
            advance: Whether to go to the next step.
            done: The numbers of finished steps.
            start: The number of the step to start.

        Returns:
            What the list is now, or why nothing changed.
        """
        call_id = uuid.uuid4().hex[:12]
        with state.lock:
            result, failed = state.apply(todos, intro, advance, done, start)
            steps = [dict(step) for step in state.steps]
            emit(
                {
                    "event": "tool_start",
                    "data": {"id": call_id, "tool": TODO_WRITE_TOOL, "reason": "", "arguments": {"todos": steps}},
                }
            )
            if not failed:
                shown = [{"step": step["content"], "status": step["status"]} for step in steps]
                emit(
                    {
                        "event": "todo_update",
                        "data": {"explanation": state.intro, "steps": shown, "status": "active"},
                    }
                )
            emit(
                {
                    "event": "tool_end",
                    "data": {
                        "id": call_id,
                        "tool": TODO_WRITE_TOOL,
                        "status": "error" if failed else "ok",
                        "result": result,
                    },
                }
            )
        return result

    return dspy.Tool(
        todo_write,
        name=TODO_WRITE_TOOL,
        desc=TODO_WRITE_DESCRIPTION,
        arg_desc={
            "todos": "The whole plan, in order (1 to 12 steps). It replaces the previous list.",
            "intro": (
                "Send it with todos: one short sentence in reply_language that tells the user what you are about "
                "to do. The app shows it above the list."
            ),
            "advance": "true completes the running step and starts the next pending one.",
            "done": "The numbers of the steps that are finished, from 1.",
            "start": "The number of the step that you start, from 1.",
        },
    )
