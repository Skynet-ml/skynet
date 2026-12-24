"""Hold wallet funds for one chat sandbox, and settle the time it used (SKY-1403).

A chat sandbox uses the reserve and settle path of protected execution
(:class:`BudgetService`), with one budget and one operation for each started
box. The hold covers a short interval at a time: before it ends, the used time
is settled and the next interval is held. Every settle is cumulative, so no
order of ends, retries and lost answers can charge a second twice.
"""

from __future__ import annotations

import contextlib
import logging
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...billing.budgets import (
    CHAT_BOX_KEY_PREFIX,
    AccountFundsError,
    BudgetConflictError,
    BudgetError,
    BudgetFundingLostError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetService,
)
from ...billing.operation_pricing import ChargePolicy
from ...billing.vercel_usage import sandbox_hold_cents
from ...storage.models import ExecutionBudgetModel, ExecutionOperationModel
from .chat_workspace import WorkspaceError

logger = logging.getLogger(__name__)

HOLD_SECONDS = 300
# The next interval is held this long before the last one ends, so a save still fits when the wallet cannot pay.
HOLD_MARGIN_SECONDS = 60
# Not "vercel": that provider's reconciler reads each session back, and a chat box is settled by its own clock.
CHAT_BOX_PROVIDER = "vercel_chat"
# A live box moves its hold each interval, so an older one belongs to a backend process that is gone.
_LOST_AFTER = timedelta(seconds=3 * HOLD_SECONDS)
_LIVE_STATES = ("dispatched", "pending")

UNPAID_TEXT = "The wallet balance cannot pay for more sandbox time. Tell the user to add credit."


class BoxHoldError(WorkspaceError):
    """The wallet did not confirm the hold, so no sandbox time may start."""


class BoxUnpaidError(BoxHoldError):
    """The wallet cannot pay for the next interval."""


class BoxHold:
    """Hold and settle the wallet funds of one started box."""

    def __init__(self, engine: Any, username: str, vcpus: int, lifetime: float) -> None:
        """Prepare the hold; :meth:`open` takes the funds.

        Args:
            engine: The SQLAlchemy engine of the wallet.
            username: The chat's owner, who pays.
            vcpus: The size of the box.
            lifetime: The longest time the box can live, in seconds.
        """
        self._engine = engine
        self._service = BudgetService(engine=engine)
        self._username = username
        self._lifetime = lifetime
        self._vcpus = vcpus
        self._budget_id = ""
        self._operation_id = ""
        self._settles = 0
        self._end: Decimal | None = None
        # The live seconds that the wallet covers now.
        self.covered = 0.0
        # The whole cents that left the wallet for this box, and the part that take_cents() gave out.
        self._billed = 0
        self._taken = 0

    def _cents(self, seconds: float) -> Decimal:
        """Price live time.

        Args:
            seconds: The box's live time.

        Returns:
            The exact cents, never above what the hold covers.
        """
        live = min(seconds, self.covered)
        return Decimal(0) if live <= 0 else sandbox_hold_cents(lifetime_ms=int(live * 1000), vcpus=self._vcpus)

    def open(self) -> None:
        """Hold the first interval, before the box starts.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it.
            BoxHoldError: When the wallet did not answer.
        """
        first = min(float(HOLD_SECONDS), self._lifetime)
        whole = sandbox_hold_cents(lifetime_ms=int(self._lifetime * 1000), vcpus=self._vcpus)
        key = uuid4().hex
        try:
            budget = self._service.create(
                self._username, math.ceil(whole), idempotency_key=f"{CHAT_BOX_KEY_PREFIX}{key}", uncapped=True
            )
            self._budget_id = budget.id
            operation = self._service.reserve(
                budget.id,
                self._username,
                operation_key=key,
                generation=budget.generation,
                phase="setup",
                cost_kind="sandbox",
                request_fingerprint=key,
                price_snapshot={
                    "version": "chat-box-v1",
                    "provider": CHAT_BOX_PROVIDER,
                    "vcpus": self._vcpus,
                    "policy": ChargePolicy("sandbox").snapshot(),
                },
                max_cents=sandbox_hold_cents(lifetime_ms=int(first * 1000), vcpus=self._vcpus),
            )
            self._operation_id = operation.id
            # Before the start, so a process that dies here leaves the one state that settle_lost_holds knows.
            self._service.mark_dispatched(operation.id, self._username)
        except Exception as error:
            self._give_back()
            if isinstance(error, (BudgetInsufficientError, BudgetInFlightError)):
                raise BoxUnpaidError(UNPAID_TEXT) from error
            logger.warning("No wallet hold for a chat sandbox: %s", type(error).__name__)
            raise BoxHoldError("The wallet did not answer, so no sandbox opened. Try again later.") from error
        self.covered = first

    def take_cents(self) -> int:
        """Take the whole cents that left the wallet since the last call.

        Returns:
            The cents, to show as a cost.
        """
        cents, self._taken = self._billed - self._taken, self._billed
        return cents

    def _give_back(self) -> None:
        """Release a hold that no box used."""
        if self._operation_id:
            with contextlib.suppress(Exception):
                self._service.release(self._operation_id, self._username)
        if self._budget_id:
            with contextlib.suppress(Exception):
                self._service.stop_admission(self._budget_id, self._username, reason="box_not_started")

    def _live(self) -> bool:
        """Tell whether the hold can still take a settle.

        An account delete releases the hold and closes the wallet. A settle
        after it would make a new wallet row, so this reads the state first.

        Returns:
            True while nothing ended the hold.
        """
        with Session(self._engine) as session:
            state = session.scalar(
                select(ExecutionOperationModel.state).where(ExecutionOperationModel.id == self._operation_id)
            )
        return state in _LIVE_STATES

    def settle(self, seconds: float) -> None:
        """Pay the live time so far, and keep the rest of the hold.

        Args:
            seconds: The box's live time.
        """
        if not self._live():
            return
        self._settles += 1
        snapshot = self._service.settle(
            self._operation_id,
            self._username,
            evidence_key=f"used:{self._settles}",
            actual_cents=self._cents(seconds),
            evidence={"seconds": int(seconds)},
            final=False,
        )
        self._billed = snapshot.budget.billed_cents

    def cover(self, seconds: float) -> None:
        """Pay the live time so far, and hold the next interval.

        Args:
            seconds: The box's live time.

        Raises:
            BoxUnpaidError: When the balance cannot pay for the next interval.
        """
        until = min(seconds + HOLD_SECONDS, self._lifetime)
        if until <= self.covered:
            return
        if not self._live():
            raise BoxUnpaidError(UNPAID_TEXT)
        bound = sandbox_hold_cents(lifetime_ms=int(until * 1000), vcpus=self._vcpus)
        try:
            self.settle(seconds)
            self._service.extend_coverage(
                self._operation_id,
                self._username,
                evidence_key=f"cover:{int(until * 1000)}",
                max_cents=bound,
                max_wallet_cents=bound,
                evidence={"seconds": int(until)},
            )
        except (BudgetInsufficientError, BudgetInFlightError, BudgetFundingLostError, BudgetConflictError) as error:
            raise BoxUnpaidError(UNPAID_TEXT) from error
        self.covered = until

    def end(self, seconds: float) -> None:
        """Pay the live time and release the rest; a second call repeats the first one.

        Args:
            seconds: The box's live time at its end; 0 for a box that did not start.
        """
        if self._end is None:
            # A retry sends the same amount, so an answer that was lost cannot make a second charge.
            self._end = self._cents(seconds)
        if self._live():
            try:
                snapshot = self._service.settle(
                    self._operation_id,
                    self._username,
                    evidence_key="end",
                    actual_cents=self._end,
                    evidence={"ended": True},
                )
                self._billed = snapshot.budget.billed_cents
            except BudgetFundingLostError:
                # The balance fell under the hold from outside. The user pays only what earlier settles took.
                _write_off(self._service, self._operation_id, self._username)
        # An account delete removes the wallet, and then there is nothing left to end.
        with contextlib.suppress(AccountFundsError):
            self._service.stop_admission(self._budget_id, self._username, reason="box_ended")


def _write_off(service: BudgetService, operation_id: str, username: str) -> None:
    """End a hold at the amount that is already paid, and release the rest.

    Args:
        service: The wallet's budgets.
        operation_id: The hold.
        username: Its owner.
    """
    paid = service.get_operation(operation_id, username).actual_cents
    service.settle(operation_id, username, evidence_key="lost", actual_cents=paid, evidence={"lost": True})


def settle_lost_holds(engine: Any, now: datetime | None = None) -> int:
    """End the holds of boxes whose backend process is gone, so none keeps the user's funds.

    Nobody knows how long such a box ran after its last settle, so Skynet pays that part.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        now: The time now.

    Returns:
        How many holds ended.
    """
    cutoff = (now or datetime.now(UTC)) - _LOST_AFTER
    with Session(engine) as session:
        lost = session.execute(
            select(
                ExecutionOperationModel.id,
                ExecutionOperationModel.state,
                ExecutionBudgetModel.id,
                ExecutionBudgetModel.username,
            )
            .join(ExecutionBudgetModel, ExecutionBudgetModel.id == ExecutionOperationModel.budget_id)
            .where(
                ExecutionBudgetModel.creation_key.startswith(CHAT_BOX_KEY_PREFIX),
                ExecutionOperationModel.state.in_(("reserved", *_LIVE_STATES)),
                ExecutionOperationModel.updated_at < cutoff,
            )
            .limit(100)
        ).all()
    service = BudgetService(engine=engine)
    ended = 0
    for operation_id, state, budget_id, username in lost:
        try:
            if state == "reserved":
                service.release(operation_id, username)
            else:
                _write_off(service, operation_id, username)
            service.stop_admission(budget_id, username, reason="box_lost")
            ended += 1
        except BudgetError as error:
            logger.warning("A lost chat sandbox hold did not end: %s", type(error).__name__)
    return ended
