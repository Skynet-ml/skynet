"""Carry normal platform budget stops past optimizer error-handling loops."""

from __future__ import annotations

import threading
from typing import Any

# The evidence key of a stop that more budget cannot prevent, and its values.
STOP_CAUSE = "stop_cause"
TRAFFIC_USED = "sandbox_traffic"
TRAFFIC_UNMEASURED = "sandbox_traffic_unmeasured"


def known_stop_cause(value: Any) -> str | None:
    """Return a stop cause that Skynet knows, or ``None`` for each other value.

    Args:
        value: The value from an exception, a frame or stored evidence.

    Returns:
        The cause, or ``None``.
    """
    return value if isinstance(value, str) and value in (TRAFFIC_USED, TRAFFIC_UNMEASURED) else None


class BudgetReached(BaseException):
    """Stop protected work without teaching an optimizer a fabricated failure score."""

    def __init__(
        self, message: str = "The remaining budget cannot cover the next operation.", stop_cause: Any = None
    ) -> None:
        """Retain a normal stop and optional independently completed result.

        Args:
            message: Explanation supplied by the authoritative admission boundary.
            stop_cause: Why the run stopped when its budget is not the reason; an unknown cause is dropped.
        """
        super().__init__(message)
        self.result: Any = None
        cause = known_stop_cause(stop_cause)
        self.evidence: dict[str, Any] = {STOP_CAUSE: cause} if cause else {}

    @property
    def stop_cause(self) -> str | None:
        """Return why the run stopped when its budget is not the reason."""
        return known_stop_cause(self.evidence.get(STOP_CAUSE))


class BudgetStopLatch:
    """Share one durable-in-process stop decision across concurrent optimizer lanes."""

    def __init__(self) -> None:
        """Start with no confirmed budget stop."""
        self._lock = threading.Lock()
        self._stop: BudgetReached | None = None

    def trip(self, message: str = "The remaining budget cannot cover the next operation.") -> BudgetReached:
        """Latch the first confirmed exhaustion decision.

        Args:
            message: Admission failure after outstanding work has been reconciled.

        Returns:
            A fresh control signal retaining the first exhaustion explanation.
        """
        with self._lock:
            if self._stop is None:
                self._stop = BudgetReached(message)
            return BudgetReached(str(self._stop))

    def check(self) -> None:
        """Prevent further protected work once exhaustion has been confirmed.

        Raises:
            BudgetReached: When the shared run has stopped for budget.
        """
        with self._lock:
            stop = self._stop
        if stop is not None:
            raise BudgetReached(str(stop))

    @property
    def stopped(self) -> bool:
        """Return whether admission has confirmed exhaustion."""
        with self._lock:
            return self._stop is not None
