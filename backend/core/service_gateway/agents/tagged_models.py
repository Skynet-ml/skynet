"""The check that every tagged model of a message got its subagent.

The user tags models in a message, and each ready tag must start one
subagent. The main model decides the task, but it does not decide whether
the tagged model runs: code compares the tags with the started subagents
when the turn wants to end, and keeps the turn open while one is missing.

The check asks only for a start. It never waits for a result. A bound ends
the refusals, and then each model that did not start gets a failed row that
code writes, so the user sees it also when the main model says nothing.
"""

from __future__ import annotations

import contextlib
import threading
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import Future
from typing import Any, Literal

from .pi_bridge import turn_stopped
from .subagent_runs import SubagentRuns, quoted
from .subagents import SUBAGENT_TOOL

# Refusals in a row that start no new tagged model. More would only spend the user's money.
MAX_TAG_REFUSALS = 2

StartFailure = Literal["start", "credit", "plan", "not_started"]


_Pick = tuple[str, str | None]


class TaggedModels:
    """The tagged models of one message that still need a subagent, safe from any thread."""

    def __init__(
        self,
        tags: Sequence[Mapping[str, str]],
        efforts: Mapping[str, Sequence[str]],
        runs: SubagentRuns,
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        """Keep the tags that can run in this chat.

        Args:
            tags: The tagged models of the message, each with its ``value`` and maybe an ``effort``.
            efforts: The efforts of each model that the chat's subagents may use.
            runs: The turn's subagents.
            emit: The turn's emitter.
        """
        picks = dict.fromkeys((tag["value"], tag.get("effort") or None) for tag in tags)
        self._open: list[_Pick] = [pick for pick in picks if _can_run(pick, efforts)]
        self._runs = runs
        self._emit = emit
        self._lock = threading.Lock()
        self._refusals = 0
        self._last_owed = len(self._open)

    def owed(self) -> list[_Pick]:
        """Return the tagged models that have no subagent yet.

        Returns:
            Each model with its tagged effort, in the order of the tags.
        """
        started = {(run.model, run.effort) for run in self._runs.all()}
        with self._lock:
            return [pick for pick in self._open if pick not in started]

    def refuse(self, can_go_on: bool = True) -> str | None:
        """Decide whether the turn must stay open for a tagged model.

        Args:
            can_go_on: Whether the main model can still work in this turn.

        Returns:
            The text that keeps the turn open, or ``None`` when the turn can end.
        """
        # The user's Stop always wins.
        if turn_stopped():
            return None
        owed = self.owed()
        if not owed:
            return None
        with self._lock:
            if len(owed) < self._last_owed:
                self._refusals = 0
            self._last_owed = len(owed)
            self._refusals += 1
            given_up = not can_go_on or self._refusals > MAX_TAG_REFUSALS
        if given_up:
            for model, effort in owed:
                self.fail(model, effort, "not_started")
            return None
        names = "\n".join(
            f"- model {quoted(model)}" + (f", effort {quoted(effort)}" if effort else ", with no `effort`")
            for model, effort in owed
        )
        return (
            "Your reply is not finished. The user tagged these models in the message, and you did not start them:\n"
            f"{names}\n"
            f"Start each one now with the `{SUBAGENT_TOOL}` tool and exactly these values. You do not need to wait "
            "for their results. The user did not get your reply, so then write the whole reply again."
        )

    def keep_available(self, efforts: Mapping[str, Sequence[str]]) -> None:
        """Forget the tags that cannot run any more. The main model tells the user about them.

        Args:
            efforts: The efforts of each model that the chat's subagents may use now.
        """
        with self._lock:
            self._open = [pick for pick in self._open if _can_run(pick, efforts)]

    def fail(self, model: str, effort: str | None, failure: StartFailure, reason: str = "", task: str = "") -> None:
        """Show once that a tagged model did not start, and stop asking for it.

        Args:
            model: The model.
            effort: The tagged effort, or ``None``.
            failure: The kind of failure, which the panel translates.
            reason: The error, as the main model gets it, if there was one.
            task: The task it was to do, when the main model gave one.
        """
        with self._lock:
            if (model, effort) not in self._open:
                return
            self._open.remove((model, effort))
        row = {"id": uuid.uuid4().hex[:12], "tool": SUBAGENT_TOOL}
        arguments = {"model": model, **({"effort": effort} if effort else {}), **({"task": task} if task else {})}
        self._emit(
            {
                "event": "tool_start",
                "data": {**row, "reason": "", "arguments": arguments, "kind": "subagent", "stoppable": False},
            }
        )
        self._emit({"event": "tool_end", "data": {**row, "status": "error", "result": reason, "startFailure": failure}})

    @contextlib.contextmanager
    def starting(
        self, model: str, effort: str | None, failure: StartFailure, task: str, started: Future[Any]
    ) -> Generator[None]:
        """Show a failed row when a tagged model fails before its own row shows.

        Args:
            model: The model that starts.
            effort: Its effort, or ``None``.
            failure: The kind of a failure in this block.
            task: Its task.
            started: Done once the subagent's own row shows.

        Yields:
            Nothing.
        """
        try:
            yield
        except Exception as error:
            if not started.done() and not turn_stopped():
                self.fail(model, effort, failure, str(error), task)
            raise


def _can_run(pick: _Pick, efforts: Mapping[str, Sequence[str]]) -> bool:
    """Tell whether a tagged model can run in the chat.

    Args:
        pick: The model and its tagged effort.
        efforts: The efforts of each model that the chat's subagents may use.

    Returns:
        Whether the chat has the model and its effort.
    """
    model, effort = pick
    return model in efforts and (effort is None or effort in efforts[model])


__all__ = ["MAX_TAG_REFUSALS", "StartFailure", "TaggedModels"]
