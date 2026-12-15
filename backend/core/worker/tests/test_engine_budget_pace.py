"""Verify that the worker's budget pace retries a budget stop that failed to land (SKY-1254)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from core.billing.budgets import BudgetService
from core.storage.tests.test_remote_jobstore import SQLiteJobStore, _fund_checkpoint
from core.worker.budget_probe import STOP_REASON_BUDGET_REACHED
from core.worker.engine import BackgroundWorker

from .test_budget_probe import _settle_run_spend


class _FlakyStopBudgets:
    """Delegate to the real budget service, but fail the first admission stop."""

    def __init__(self, budgets: BudgetService) -> None:
        """Wrap the fixture budget service.

        Args:
            budgets: Budget service bound to the fixture store.
        """
        self._budgets = budgets
        self.stop_calls = 0

    def get(self, budget_id: str, username: str) -> object:
        """Read the budget from the real service.

        Args:
            budget_id: The fixture budget.
            username: The budget owner.

        Returns:
            The real budget snapshot.
        """
        return self._budgets.get(budget_id, username)

    def stop_admission(self, budget_id: str, username: str, *, reason: str) -> None:
        """Raise on the first call, then close admission on the real service.

        Args:
            budget_id: The fixture budget.
            username: The budget owner.
            reason: The stop reason.

        Raises:
            RuntimeError: On the first call, to model a ledger write failure.
        """
        self.stop_calls += 1
        if self.stop_calls == 1:
            raise RuntimeError("ledger write failed")
        self._budgets.stop_admission(budget_id, username, reason=reason)


def test_a_failed_admission_stop_is_retried_on_the_next_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry the budget stop after a failed attempt, so a short run does not keep paying (SKY-1254).

    Args:
        monkeypatch: Fixture binding the checkpoint's immutable runtime profile.
    """
    store = SQLiteJobStore()
    store.create_job("flaky")
    store.update_job("flaky", status="running")
    budgets = _fund_checkpoint(store, "flaky", monkeypatch)
    budget_id = cast("dict[str, Any]", store.get_job("flaky"))["execution_budget_id"]
    _settle_run_spend(budgets, budget_id, 15)
    tracker: dict = {"planned_calls": 230, -1: {"mtime": 1.0, "n": 3, "metric_calls": 15}}
    flaky = _FlakyStopBudgets(budgets)
    gateway: Any = SimpleNamespace(runtime=SimpleNamespace(service=flaky, budget_id=budget_id, username="resume-owner"))
    worker = BackgroundWorker(job_store=store)

    with pytest.raises(RuntimeError):
        worker._pace_run_budget("flaky", gateway, tracker, 15)
    assert budgets.get(budget_id, "resume-owner").state == "attached"

    worker._pace_run_budget("flaky", gateway, tracker, 16)

    assert flaky.stop_calls == 2
    budget = budgets.get(budget_id, "resume-owner")
    assert budget.state == "closed"
    assert budget.blocked_reason == STOP_REASON_BUDGET_REACHED
