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
import re
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Protocol
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ...billing.budgets import (
    CHAT_BOX_KEY_PREFIX,
    CHAT_IMAGE_KEY_PREFIX,
    CHAT_IMAGE_LOST_AFTER,
    CHAT_STORAGE_KEY_PREFIX,
    AccountFundsError,
    BudgetConflictError,
    BudgetError,
    BudgetFundingLostError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetService,
)
from ...billing.operation_pricing import ChargePolicy
from ...billing.vercel_usage import SANDBOX_NETWORK_BYTES_CAP, sandbox_hold_cents
from ...sandbox import sync_bridge
from ...sandbox.environment import NetworkPolicy, SandboxEnvironment
from ...storage.models import (
    ChatEnvironmentModel,
    ChatWorkspaceModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
)
from .background_thread import start_thread
from .chat_workspace import WorkspaceError

logger = logging.getLogger(__name__)

HOLD_SECONDS = 300
# The next interval is held this long before the last one ends, so a save still fits when the wallet cannot pay.
HOLD_MARGIN_SECONDS = 60
# Most boxes move far less than their limit, so the wallet holds this much transfer above the measured use. Skynet
# pays what a box moves between two looks when the balance cannot pay for it.
HOLD_NETWORK_BYTES = 250_000_000
# Not "vercel": that provider's reconciler reads each session back, and a chat box is settled by its own clock.
CHAT_BOX_PROVIDER = "vercel_chat"
# A live box moves its hold each interval, so an older one belongs to a backend process that is gone.
_LOST_AFTER = timedelta(seconds=3 * HOLD_SECONDS)
# A lost hold waits this long for the provider to tell which image its box left.
_IMAGE_SEARCH = timedelta(days=1)
LIVE_STATES = ("dispatched", "pending")

UNPAID_TEXT = "The wallet balance cannot pay for more sandbox time. Tell the user to add credit."

# The App Store does not let an app point to a payment outside it (SKY-1740).
PHONE_BALANCE_RULE = (
    "The user reads this chat in the phone app. When the balance is too low for something, say only that the balance "
    "is too low. Never tell the user to add funds, buy credit or open a payment page, and give no link or price for it."
)
# Each text of Skynet that sends the user to a payment, with its text for the phone app. Whole sentences where the
# words are common, so the user's own files and pages stay as they are.
_PHONE_TEXTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(tell the user\s+)to add credit\b", re.IGNORECASE), r"\1that the balance is too low"),
    (re.compile(r"ask the user to lower the limit or add funds"), "ask the user to lower the limit"),
    (re.compile(r"(Your balance is empty\.) Add funds to start an optimization\."), r"\1"),
    (re.compile(r"(The wallet balance is too low for a run\.) Add credit to continue\."), r"\1"),
    (re.compile(r"Increase the total budget or add funds to continue\."), "Increase the total budget to continue."),
)


def phone_balance_text(value: Any) -> Any:
    """Take the advice to add credit out of what the agent of a phone chat reads.

    The change is made where a turn reads a text, not where the text is made: a
    chat's sandbox outlives the turn, so a web turn can leave a note that a
    phone turn reads, and the other way round.

    Args:
        value: A text, or a JSON value that holds texts.

    Returns:
        The value with the phone texts; any other value as it is.
    """
    if isinstance(value, str):
        for advice, phone in _PHONE_TEXTS:
            value = advice.sub(phone, value)
        return value
    if isinstance(value, dict):
        return {key: phone_balance_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [phone_balance_text(item) for item in value]
    return value


class BoxHoldError(WorkspaceError):
    """The wallet did not confirm the hold, so no sandbox time may start."""


class BoxUnpaidError(BoxHoldError):
    """The wallet cannot pay for the next interval."""


def change_network(env: SandboxEnvironment, hold: BoxHold | None, seconds: float, policy: NetworkPolicy) -> None:
    """Give a running box new network rules, and hold its transfer before they open the network.

    Args:
        env: The running box.
        hold: Its hold, or None when nobody pays.
        seconds: The box's live time.
        policy: The rules.

    Raises:
        BoxUnpaidError: When the balance cannot pay for a network, so the box keeps its old rules.
        Exception: When the provider did not confirm the rules.
    """
    if hold is not None and not policy.disabled:
        hold.open_network(seconds)
    sync_bridge.run(partial(env.set_network_policy, policy))


def in_thread(work: Callable[[], Any]) -> Future[Any]:
    """Start blocking work in its own thread, so the caller can pay for its box meanwhile.

    Without a thread the work runs here: a lost image costs the user more than the minutes that nobody holds, and
    the last settle takes those.

    Args:
        work: The work.

    Returns:
        Its result.
    """
    future: Future[Any] = Future()
    # A caller that leaves cannot cancel work that runs.
    future.set_running_or_notify_cancel()

    def run() -> None:
        """Do the work and give its result."""
        try:
            future.set_result(work())
        except BaseException as error:
            future.set_exception(error)

    start_thread(threading.Thread(target=run, name="chat-box-work", daemon=True), or_run=True)
    return future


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
        # The transfer that the wallet covers now, in bytes; 0 for a box with no network.
        self.network_covered = 0
        # The most transfer that the user pays. It never grows, and the box closes when it is used up.
        self._network_limit = 0
        # The provider's count, which the user pays. A provider can give it only after the box stopped.
        self._transferred = 0
        # The count from inside the running box, or None when nobody knows it. It only stops the box; nobody pays by it.
        self._measured: int | None = 0
        # What the boxes before this one used, when Skynet restarted the sandbox in the middle of the work.
        self.earlier = 0
        # The most that the hold can pay, in cents.
        self._bound = Decimal(0)
        # The whole cents that left the wallet for this box, and the part that take_cents() gave out.
        self._billed = 0
        self._taken = 0

    def _cents(self, seconds: float) -> Decimal:
        """Price the use so far.

        Args:
            seconds: The box's live time.

        Returns:
            The exact cents, never above what the hold covers.
        """
        live = min(seconds, self.covered)
        if live <= 0:
            return Decimal(0)
        return min(self._price(live, min(self._transferred, self._network_limit)), self._bound)

    def _price(self, seconds: float, transferred: int) -> Decimal:
        """Price live time and transfer at the rates of a run's box.

        Args:
            seconds: The live time.
            transferred: The bytes in both directions.

        Returns:
            The exact cents.
        """
        return sandbox_hold_cents(lifetime_ms=int(seconds * 1000), vcpus=self._vcpus, network_cap=transferred)

    def count(self, transferred: int) -> None:
        """Take the provider's count of the box's transfer; the next settle pays for it.

        Args:
            transferred: The bytes since the box started, in both directions.
        """
        self._transferred = max(self._transferred, transferred)

    def watch(self, measured: int | None) -> None:
        """Take the count from inside the running box, which only :meth:`transfer_spent` uses.

        Args:
            measured: The bytes since the box started, or None when the count could not be read.
        """
        self._measured = measured

    def unmeasured(self) -> bool:
        """Tell whether the box has a network whose traffic nobody can count now."""
        return self.network_covered > 0 and self._measured is None

    def used_bytes(self) -> int:
        """Return the traffic of this box and of the boxes that it replaced, as far as it is known."""
        return self.earlier + self._own_bytes()

    def _own_bytes(self) -> int:
        """Return the traffic of this box alone, as far as it is known."""
        return max(self._transferred, self._measured or 0)

    def _next_network(self, limit: int) -> int:
        """Return the transfer to cover from now on, which never shrinks.

        Args:
            limit: The most transfer that the user pays, in bytes.
        """
        network = self._own_bytes() + HOLD_NETWORK_BYTES
        # The wallet refuses a growth that is too small to price, so a small rest is held at once.
        return max(self.network_covered, network if network + HOLD_NETWORK_BYTES // 2 < limit else limit)

    def due(self, seconds: float) -> bool:
        """Tell whether the box needs more funds soon.

        Args:
            seconds: The box's live time.

        Returns:
            True when the funded time or the funded transfer is near its end.
        """
        # Half a step is left then, so the next funds come before the box needs them.
        near = self._own_bytes() >= self.network_covered - HOLD_NETWORK_BYTES // 2
        if near and self.network_covered < self._network_limit:
            return True
        return self.covered < self._lifetime and seconds >= self.covered - HOLD_MARGIN_SECONDS

    def transfer_spent(self) -> bool:
        """Tell whether the box used all the transfer that it may use, or nobody can tell that it did not."""
        return self.network_covered > 0 and (self._measured is None or self.used_bytes() >= self._network_limit)

    def transfer_unpaid(self) -> bool:
        """Tell whether the box used all the transfer that the wallet covers now."""
        return self.network_covered > 0 and self._own_bytes() >= self.network_covered

    def open(self, *, network: bool = False, builder: str = "") -> None:
        """Hold the first interval, before the box starts.

        Args:
            network: Whether the box can reach any host, so its transfer costs too.
            builder: The provider's name of the box, which finds an image that a stopped process left.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it.
            BoxHoldError: When the wallet did not answer.
        """
        first = min(float(HOLD_SECONDS), self._lifetime)
        self._network_limit = SANDBOX_NETWORK_BYTES_CAP if network else 0
        self.network_covered = self._next_network(self._network_limit)
        whole = self._price(self._lifetime, self._network_limit)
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
                    "builder": builder,
                    "policy": ChargePolicy("sandbox").snapshot(),
                },
                max_cents=self._price(first, self.network_covered),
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
        self._bound = operation.max_cents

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

    def confirm(self) -> None:
        """Check, after the box started, that the hold still covers its first interval.

        A start can wait long for the provider, and the sweep ends a hold that nobody moved.

        Raises:
            BoxHoldError: When the hold ended or is too old, so the box must close.
        """
        with Session(self._engine) as session:
            found = session.execute(
                select(ExecutionOperationModel.state, ExecutionOperationModel.updated_at).where(
                    ExecutionOperationModel.id == self._operation_id
                )
            ).one_or_none()
        if found is not None and found.state in LIVE_STATES:
            # SQLite gives a time with no zone.
            moved = found.updated_at if found.updated_at.tzinfo else found.updated_at.replace(tzinfo=UTC)
            if datetime.now(UTC) - moved < timedelta(seconds=HOLD_SECONDS):
                return
        raise BoxHoldError("The sandbox took too long to start, so it closed. Try again.")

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
        return state in LIVE_STATES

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
            evidence={"seconds": int(seconds), "transferred": self._transferred},
            final=False,
        )
        self._billed = snapshot.budget.billed_cents

    def cover(self, seconds: float) -> None:
        """Pay the use so far, and hold the next interval.

        Args:
            seconds: The box's live time.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it.
        """
        until = max(min(seconds + HOLD_SECONDS, self._lifetime), self.covered)
        network = self._next_network(self._network_limit)
        if (until, network) == (self.covered, self.network_covered):
            return
        if not self._live():
            raise BoxUnpaidError(UNPAID_TEXT)
        try:
            self.settle(seconds)
        except (BudgetInsufficientError, BudgetInFlightError, BudgetFundingLostError, BudgetConflictError) as error:
            raise BoxUnpaidError(UNPAID_TEXT) from error
        self._extend(until, network)

    def open_network(self, seconds: float) -> None:
        """Hold the first transfer, before the network of a running box opens.

        Args:
            seconds: The box's live time.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it.
        """
        if self.network_covered:
            return
        if not self._live():
            raise BoxUnpaidError(UNPAID_TEXT)
        until = max(min(seconds + HOLD_SECONDS, self._lifetime), self.covered)
        limit = self._transferred + SANDBOX_NETWORK_BYTES_CAP
        self._extend(until, self._next_network(limit))
        self._network_limit = limit

    def _extend(self, until: float, network: int, *, up_to_funds: bool = False) -> None:
        """Grow the hold.

        Args:
            until: The live seconds to cover.
            network: The transfer to cover, in bytes.
            up_to_funds: Hold only what the balance can pay, for use that already happened.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it.
        """
        bound = self._price(until, network)
        try:
            operation = self._service.extend_coverage(
                self._operation_id,
                self._username,
                evidence_key=f"cover:{int(until * 1000)}:{network}",
                max_cents=bound,
                max_wallet_cents=bound,
                evidence={"seconds": int(until), "transfer": network},
                up_to_funds=up_to_funds,
            )
        except (BudgetInsufficientError, BudgetInFlightError, BudgetFundingLostError, BudgetConflictError) as error:
            raise BoxUnpaidError(UNPAID_TEXT) from error
        self.covered, self.network_covered, self._bound = until, network, operation.max_cents

    def end(self, seconds: float) -> None:
        """Pay the use and release the rest; a second call repeats the first one.

        Args:
            seconds: The box's live time at its end; 0 for a box that did not start.
        """
        if not self._operation_id:
            # The image copy or the wallet failed first, so there is nothing to pay or release.
            return
        if self._end is None:
            seconds = min(seconds, self._lifetime)
            until = max(seconds, self.covered)
            network = max(min(self._transferred, self._network_limit), self.network_covered)
            if (until, network) != (self.covered, self.network_covered) and self._live():
                # The box lived longer or moved more than its funds cover, for example while the wallet did not
                # answer. The user pays as far as the balance goes, and Skynet pays the rest. Skynet also pays all
                # transfer above the limit, which the provider can report late.
                with contextlib.suppress(BoxUnpaidError):
                    self._extend(until, network, up_to_funds=True)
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
                write_off(self._service, self._operation_id, self._username)
        # An account delete removes the wallet, and then there is nothing left to end.
        with contextlib.suppress(AccountFundsError):
            self._service.stop_admission(self._budget_id, self._username, reason="box_ended")


def write_off(service: BudgetService, operation_id: str, username: str) -> None:
    """End a hold at the amount that is already paid, and release the rest.

    Args:
        service: The wallet's budgets.
        operation_id: The hold.
        username: Its owner.
    """
    paid = service.get_operation(operation_id, username).actual_cents
    service.settle(operation_id, username, evidence_key="lost", actual_cents=paid, evidence={"lost": True})


class LostImages(Protocol):
    """Find and delete the image of a box whose backend process is gone."""

    def find(self, builder: str) -> dict[str, Any] | None:
        """Return the image that a box left, or None.

        Args:
            builder: The provider's name of the box.
        """
        ...

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete an image.

        Args:
            snapshot: What :meth:`find` returned.
        """
        ...


def _has_owner(engine: Any, snapshot_id: str) -> bool:
    """Tell whether a workspace, an environment or a storage hold knows an image.

    Args:
        engine: The database.
        snapshot_id: The image.

    Returns:
        True when another path uses, charges or deletes it.
    """
    with Session(engine) as session:
        return any(
            session.scalar(query.limit(1)) is not None
            for query in (
                select(ChatWorkspaceModel.id).where(ChatWorkspaceModel.snapshot["id"].as_string() == snapshot_id),
                select(ChatEnvironmentModel.id).where(ChatEnvironmentModel.saved_copy["id"].as_string() == snapshot_id),
                select(ExecutionOperationModel.id)
                .join(ExecutionBudgetModel, ExecutionBudgetModel.id == ExecutionOperationModel.budget_id)
                .where(
                    ExecutionOperationModel.operation_key == snapshot_id,
                    ExecutionBudgetModel.creation_key.startswith(CHAT_STORAGE_KEY_PREFIX),
                ),
            )
        )


def _left_no_image(engine: Any, images: LostImages, builder: str) -> bool:
    """Delete the image that a process made and did not record before it stopped.

    Args:
        engine: The database.
        images: The provider's images.
        builder: The provider's name of the lost box.

    Returns:
        Whether no image without an owner is left.
    """
    try:
        image = images.find(builder)
        if image is None or _has_owner(engine, str(image["id"])):
            return True
        images.drop(image)
        # A failed delete is only logged there, so the provider is asked again.
        return images.find(builder) is None
    except Exception as error:
        logger.warning("The image of a lost chat sandbox was not checked: %s", type(error).__name__)
        return False


def settle_lost_holds(engine: Any, now: datetime | None = None, images: LostImages | None = None) -> int:
    """End the holds of boxes and image builds whose backend process is gone, so none keeps the user's funds.

    Nobody knows how long such work ran after its last settle, so Skynet pays that part. The hold is the only
    record of an image that the process made and did not store, so it ends after that image is gone.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        now: The time now.
        images: Finds and deletes the images of lost boxes; None on a server without the provider.

    Returns:
        How many holds ended.
    """
    at = now or datetime.now(UTC)
    with Session(engine) as session:
        lost = session.execute(
            select(
                ExecutionOperationModel.id,
                ExecutionOperationModel.state,
                ExecutionOperationModel.price_snapshot,
                ExecutionOperationModel.updated_at,
                ExecutionBudgetModel.id,
                ExecutionBudgetModel.username,
            )
            .join(ExecutionBudgetModel, ExecutionBudgetModel.id == ExecutionOperationModel.budget_id)
            .where(
                ExecutionOperationModel.state.in_(("reserved", *LIVE_STATES)),
                or_(
                    *(
                        and_(
                            ExecutionBudgetModel.creation_key.startswith(prefix),
                            ExecutionOperationModel.updated_at < at - lost_after,
                        )
                        for prefix, lost_after in (
                            (CHAT_BOX_KEY_PREFIX, _LOST_AFTER),
                            (CHAT_IMAGE_KEY_PREFIX, CHAT_IMAGE_LOST_AFTER),
                        )
                    )
                ),
            )
            # A hold that waits for the provider must not keep a newer one out of the page.
            .order_by(ExecutionOperationModel.updated_at.desc())
            .limit(100)
        ).all()
    service = BudgetService(engine=engine)
    ended = 0
    for operation_id, state, price, moved, budget_id, username in lost:
        builder = str((price or {}).get("builder") or "")
        # SQLite gives a time with no zone.
        searched = at - (moved if moved.tzinfo else moved.replace(tzinfo=UTC)) >= _IMAGE_SEARCH
        if builder and images is not None and not _left_no_image(engine, images, builder) and not searched:
            continue
        try:
            if state == "reserved":
                service.release(operation_id, username)
            else:
                write_off(service, operation_id, username)
            service.stop_admission(budget_id, username, reason="box_lost")
            ended += 1
        except BudgetError as error:
            logger.warning("A lost chat sandbox hold did not end: %s", type(error).__name__)
    return ended
