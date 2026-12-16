"""Tests for the sandbox model mailbox when a box's command ends while its model call waits (SKY-658)."""

from __future__ import annotations

import base64
import json
import threading
from typing import Any
from unittest.mock import MagicMock

from core.billing.budgets import BudgetInFlightError
from core.billing.model_mailbox import ModelMailbox
from core.billing.runtime import BudgetRuntime
from core.service_gateway.optimization.blackbox.sandbox_contract import CommandResult


class _TimedOutSession:
    """A box whose command sends one model frame and times out while the call waits for coverage."""

    def __init__(self, waiting: threading.Event) -> None:
        """Start with an empty box.

        Args:
            waiting: Set when the model call waits for covered work.
        """
        self.files: dict[str, str] = {}
        self.writes: list[str] = []
        self.waiting = waiting
        self.ended = threading.Event()

    def write_files(self, files: dict[str, str]) -> None:
        """Record each written file.

        Args:
            files: Path to content.
        """
        self.files.update(files)
        self.writes.extend(files)

    def run(self, command: str, **kwargs: Any) -> CommandResult:
        """Send one model frame, wait until its call waits for coverage, then time out.

        Args:
            command: The shell command line.
            **kwargs: The run options.

        Returns:
            A timed-out result.
        """
        config = next(text for path, text in self.files.items() if path.endswith("/config.json"))
        document = {"id": "a" * 32, "path": "/v1/messages", "body": base64.b64encode(b"{}").decode(), "headers": {}}
        kwargs["on_output"]("stdout", json.loads(config)["prefix"] + json.dumps(document) + "\n")
        assert self.waiting.wait(5)
        self.ended.set()
        return CommandResult(exit_code=124, timed_out=True)


def test_a_call_that_waits_for_coverage_is_not_admitted_after_its_command_timed_out() -> None:
    """A model call still waiting for coverage when its box's command ends is never admitted or paid for."""
    waiting = threading.Event()
    session = _TimedOutSession(waiting)
    admitted: list[str] = []

    def reserve(*_args: Any, **kwargs: Any) -> MagicMock:
        """Keep the call out while the command runs, then admit it.

        Args:
            *_args: The budget id and username.
            **kwargs: The admission fields.

        Returns:
            The admitted operation.

        Raises:
            BudgetInFlightError: While the box's command still runs.
        """
        if not session.ended.is_set():
            waiting.set()
            raise BudgetInFlightError("Covered work is in flight.")
        admitted.append(kwargs["operation_key"])
        return MagicMock()

    service = MagicMock()
    service.reserve.side_effect = reserve
    runtime = BudgetRuntime(service, username="alice", budget_id="budget", generation=0, phase="run", wait_timeout=30)

    def dispatch(*_args: Any) -> Any:
        """Reserve coverage for the model call, as the gateway does before it pays.

        Args:
            *_args: The token, path, body and headers.

        Returns:
            Nothing; the test fails if the call is admitted.
        """
        runtime.reserve(MagicMock(), operation_key="call", cost_kind="model")
        raise AssertionError("The call was admitted after its command ended.")

    result = ModelMailbox(dispatch).run(session, "agent", timeout_seconds=1)

    assert result.timed_out
    assert admitted == []
    assert not any(path.endswith(f"{'a' * 32}.json") for path in session.writes)
