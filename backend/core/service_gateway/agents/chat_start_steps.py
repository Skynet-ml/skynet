"""Show the user what the first sandbox of a chat's workspace does before its first command (SKY-1406)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

START_STEPS_EVENT = "start_steps"
# The order in which they run: the backend downloads the repository and runs the setup before the sandbox
# starts, so the user pays no sandbox time for the wait.
STEPS = ("repository", "setup", "sandbox", "agent")
MAX_PROBLEM_CHARS = 4000

StepListener = Callable[[dict[str, Any]], None]


class StartSteps:
    """Track one start, and send the whole list after each change."""

    def __init__(self, listener: StepListener | None, *, skipped: tuple[str, ...] = ()) -> None:
        """Make the list with every step waiting.

        Args:
            listener: Takes each event of the turn; None shows nothing.
            skipped: The steps that this start does not have.
        """
        self._listener = listener
        self._steps: dict[str, dict[str, Any]] = {
            name: {"id": name, "state": "skipped" if name in skipped else "waiting"} for name in STEPS
        }

    def set(self, name: str, state: str, **details: Any) -> None:
        """Change one step.

        Args:
            name: The step.
            state: ``waiting``, ``active``, ``done``, ``skipped`` or ``failed``.
            **details: What the text of the step depends on, such as ``saved_copy``.
        """
        self._steps[name] |= {"state": state, **details}
        self._send()

    def ready(self) -> None:
        """Finish the start: the agent's first command can run."""
        for step in self._steps.values():
            if step["state"] != "skipped":
                step["state"] = "done"
        self._send()

    def fail(self, problem: str) -> None:
        """End the start at the step that was active.

        Args:
            problem: What the user can read about the failure.
        """
        broken = next((step for step in self._steps.values() if step["state"] == "active"), None)
        if broken is None:
            broken = next(step for step in self._steps.values() if step["state"] == "waiting")
        # The end of a setup's output names the reason.
        broken |= {"state": "failed", "problem": problem[-MAX_PROBLEM_CHARS:]}
        self._send()

    def _send(self) -> None:
        """Send a copy of the list; a turn that ended must not stop the start."""
        if self._listener is None:
            return
        try:
            self._listener({"event": START_STEPS_EVENT, "data": {"steps": [dict(s) for s in self._steps.values()]}})
        except Exception as error:
            logger.info("The start steps of a chat were not shown: %s", type(error).__name__)


def tell_traffic_stop(listener: StepListener | None, *, measured: bool) -> None:
    """Show the user that the sandbox stopped because of its reserved network traffic.

    Args:
        listener: Takes each event of the turn; None shows nothing.
        measured: Whether the sandbox used the reserve; False when nobody could count its traffic.
    """
    if listener is None:
        return
    step = {"id": "traffic" if measured else "traffic_unknown", "state": "failed"}
    try:
        listener({"event": START_STEPS_EVENT, "data": {"steps": [step]}})
    except Exception as error:
        logger.info("The traffic stop of a chat was not shown: %s", type(error).__name__)
