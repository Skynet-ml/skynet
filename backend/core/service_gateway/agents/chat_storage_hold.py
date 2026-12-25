"""Charge a user for the image of a closed sandbox while the provider stores it (SKY-1403).

An image costs a fraction of a cent, so every image of one account and month
is one operation of one shared budget (:class:`BudgetService`). The wallet
rounds the month's sum up to a whole cent. The first image takes one cent at
once, and a later one takes a cent only when the sum passes the next whole
cent. The hold covers the image's whole life. The charge covers the time that
a return could use the image. An operation settles once, so no order of ends,
retries and workers charges an image twice.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from ...billing.budgets import (
    CHAT_STORAGE_KEY_PREFIX,
    BudgetConflictError,
    BudgetError,
    BudgetFundingLostError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetService,
)
from ...billing.operation_pricing import ChargePolicy
from ...billing.vercel_usage import snapshot_storage_cents
from ...sandbox.environment import SandboxEnvironment
from ...storage.models import (
    ChatEnvironmentModel,
    ChatWorkspaceModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    ExecutionUsageEvidenceModel,
)
from .chat_box_hold import CHAT_BOX_PROVIDER, LIVE_STATES, BoxHoldError, BoxUnpaidError, write_off
from .chat_workspace import SNAPSHOT_DAYS, SnapshotKeeper, VercelSnapshots, end_image, forget_image, read_receipt

logger = logging.getLogger(__name__)

STORAGE_LIFE = timedelta(days=SNAPSHOT_DAYS)
# A new image gets its hold just before a workspace names it, so a younger image can still get its name.
_UNNAMED_AFTER = timedelta(minutes=5)
# The provider counts the expiry from the last use, and no box uses an image that is older than its paid life. So it is
# gone at this age, also when no delete worked.
_GONE_AFTER = 2 * STORAGE_LIFE
# One recovery job runs the deletes one after the other, and a provider that does not answer holds each one for minutes.
# No delete starts after this time, so the job's other steps go on.
CLEANUP_SECONDS = 60.0
# A budget that lost its funding admits no work again, so the next image of the month uses another one.
_BUDGETS_PER_MONTH = 9
# The evidence of a hold that has the time when its image became useless.
_ENDED_KEY = "ended"
# The wallet refuses an amount with more digits.
_WALLET_UNIT = Decimal("1e-9")


class PaidSnapshots:
    """Keep images with another keeper, and charge their owner for the storage."""

    def __init__(self, engine: Any, username: str, keeper: SnapshotKeeper | None = None) -> None:
        """Wrap a keeper.

        Args:
            engine: The SQLAlchemy engine of the wallet.
            username: The chat's owner, who pays.
            keeper: Makes and deletes the images; Vercel by default.
        """
        self._engine = engine
        self._username = username
        self._keeper = keeper or VercelSnapshots()
        self._lock = threading.Lock()
        self._billed = 0

    def take(self, env: SandboxEnvironment, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Stop a sandbox and keep a paid image of it.

        Args:
            env: The running sandbox.
            stopped: Hears that the provider stopped the sandbox, directly after it did.

        Returns:
            What the keeper returned.

        Raises:
            BoxUnpaidError: When the balance cannot pay for it; the image is deleted.
            BoxHoldError: When the wallet did not answer; the image is deleted.
        """
        image = self._keeper.take(env, stopped)
        # The provider tells the size only after it made the image, so the hold cannot come first.
        size = int(image.get("size") or 0)
        if size <= 0:
            logger.warning("A chat sandbox image has no known size, so its storage is not charged")
            return image
        try:
            self._hold(image, size)
        except Exception as error:
            read_receipt(env)
            self._keeper.drop(image)
            if isinstance(error, (BudgetInsufficientError, BudgetInFlightError)):
                raise BoxUnpaidError("The wallet cannot pay for the storage of the sandbox's image.") from error
            logger.warning("No wallet hold for a chat sandbox image: %s", type(error).__name__)
            raise BoxHoldError("The wallet did not answer, so the sandbox's image was not kept.") from error
        return image

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete an image and charge the time that a return could use it.

        Args:
            snapshot: What :meth:`take` returned; ``ended`` is the time when it became useless, if it did before now.

        Returns:
            Whether the charge ended. After a failed delete it goes on, and settle_ended_storage deletes the image.
        """
        snapshot_id, ended = str(snapshot["id"]), _ended_at(snapshot) or datetime.now(UTC)
        _record_end(self._engine, snapshot_id, ended)
        if not self._keeper.drop(snapshot):
            return False
        try:
            billed = settle_storage(self._engine, snapshot_id, ended)
        except Exception as error:
            # settle_ended_storage ends the hold later.
            logger.warning("The storage of a chat sandbox image was not settled: %s", type(error).__name__)
            return False
        with self._lock:
            self._billed += billed
        return True

    def take_cents(self) -> int:
        """Take the whole cents that left the wallet for deleted images since the last call.

        Returns:
            The cents, to show as a cost.
        """
        with self._lock:
            billed, self._billed = self._billed, 0
        return billed

    def _hold(self, image: Mapping[str, Any], size: int) -> None:
        """Hold the price of an image's whole life.

        Args:
            image: The image.
            size: Its bytes.

        Raises:
            BudgetError: When the balance cannot pay, or the account is deleted.
        """
        snapshot_id = str(image["id"])
        service = BudgetService(engine=self._engine)
        month = f"{CHAT_STORAGE_KEY_PREFIX}{datetime.now(UTC):%Y-%m}"
        for number in range(1, _BUDGETS_PER_MONTH + 1):
            budget = service.create(self._username, 1, idempotency_key=f"{month}:{number}", uncapped=True)
            if budget.state == "open":
                break
        operation = service.reserve(
            budget.id,
            self._username,
            operation_key=snapshot_id,
            generation=budget.generation,
            phase="setup",
            cost_kind="storage",
            request_fingerprint=snapshot_id,
            price_snapshot={
                "version": "chat-storage-v1",
                "provider": CHAT_BOX_PROVIDER,
                # settle_ended_storage needs it to delete the image.
                "builder": image["builder"],
                "size_bytes": size,
                "days": SNAPSHOT_DAYS,
                "policy": ChargePolicy("sandbox").snapshot(),
            },
            max_cents=snapshot_storage_cents(size, int(STORAGE_LIFE.total_seconds() * 1000)),
        )
        try:
            service.mark_dispatched(operation.id, self._username)
        except Exception:
            with contextlib.suppress(Exception):
                service.release(operation.id, self._username)
            raise


def _ended_at(image: Mapping[str, Any] | None) -> datetime | None:
    """Read when an image became useless.

    Args:
        image: What a workspace names.

    Returns:
        The time, or None when a return can use the image or no workspace names it.
    """
    return datetime.fromisoformat(image["ended"]) if image and "ended" in image else None


def _record_end(engine: Any, snapshot_id: str, ended: datetime) -> None:
    """Keep the end of an image with its hold before the delete, so a later retry does not charge the time after it.

    The first recorded end stays. It also marks the hold as tried.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        snapshot_id: The image.
        ended: When it became useless.
    """
    # An image with no hold has no end to keep, and a wallet that does not answer must not stop the delete.
    with contextlib.suppress(Exception):
        if (hold := _find_hold(engine, snapshot_id)) and hold.ended is None:
            BudgetService(engine=engine).mark_pending(
                hold.id, hold.username, evidence_key=_ENDED_KEY, evidence={"ended": ended.isoformat()}
            )


def _find_hold(engine: Any, snapshot_id: str) -> Any:
    """Read the hold of an image.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        snapshot_id: The image.

    Returns:
        The hold's id, state, start, owner and recorded end, or None when the image has no hold.
    """
    with Session(engine) as session:
        return session.execute(
            select(
                ExecutionOperationModel.id,
                ExecutionOperationModel.state,
                ExecutionOperationModel.dispatched_at,
                ExecutionBudgetModel.username,
                ExecutionUsageEvidenceModel.evidence["ended"].as_string().label("ended"),
            )
            .join(ExecutionBudgetModel, ExecutionBudgetModel.id == ExecutionOperationModel.budget_id)
            .outerjoin(
                ExecutionUsageEvidenceModel,
                and_(
                    ExecutionUsageEvidenceModel.operation_id == ExecutionOperationModel.id,
                    ExecutionUsageEvidenceModel.evidence_key == _ENDED_KEY,
                ),
            )
            .where(
                ExecutionOperationModel.operation_key == snapshot_id,
                ExecutionBudgetModel.creation_key.startswith(CHAT_STORAGE_KEY_PREFIX),
            )
        ).first()


def settle_storage(engine: Any, snapshot_id: str, now: datetime | None = None) -> int:
    """Charge an image for its time until now, and release the rest of its hold.

    A second call changes nothing. An account delete released the hold before, and then nothing is charged.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        snapshot_id: The image, which is deleted, expired or useless.
        now: The end of the charge, unless the hold has an earlier one; the time now by default.

    Returns:
        The whole cents that this call took from the wallet; 0 when another call ended the charge, so a cost shows once.
    """
    found = _find_hold(engine, snapshot_id)
    if found is None:
        return 0
    billed = 0
    operation_id, state, started, username, recorded = found
    service = BudgetService(engine=engine)
    if state == "reserved":
        service.release(operation_id, username)
    elif state in LIVE_STATES:
        # SQLite returns naive datetimes; every stored time is UTC.
        started = started if started.tzinfo else started.replace(tzinfo=UTC)
        end = now or datetime.now(UTC)
        if recorded is not None:
            end = min(end, datetime.fromisoformat(recorded))
        stored = min(max(end - started, timedelta(0)), STORAGE_LIFE)
        part = Decimal(int(stored.total_seconds())) / Decimal(int(STORAGE_LIFE.total_seconds()))
        held = service.get_operation(operation_id, username).max_cents
        settle = partial(
            service.settle,
            operation_id,
            username,
            evidence_key="end",
            actual_cents=(held * part).quantize(_WALLET_UNIT),
            # The id makes the settle of any other call a conflict, so only the call that paid returns the cents.
            evidence={"seconds": int(stored.total_seconds()), "call": uuid4().hex},
        )
        try:
            try:
                billed = settle().billed_cents
            except BudgetError:
                raise
            except Exception:
                # The charge can be saved although its answer was lost. The same evidence never charges twice.
                billed = settle().billed_cents
        except (BudgetFundingLostError, BudgetConflictError):
            # Another worker settled it first, or the balance fell under the hold from outside and Skynet pays.
            if service.get_operation(operation_id, username).state in LIVE_STATES:
                write_off(service, operation_id, username)
    return billed


def settle_ended_storage(engine: Any, now: datetime | None = None, keeper: SnapshotKeeper | None = None) -> int:
    """Delete and settle the images whose paid life ended, and the ones that a stopped process or a failed delete left.

    The provider starts the expiry again at each new box, so it keeps an image that a late box used for longer than the
    user pays. The delete takes no file from a chat: the saved workspace restores them, and a box that runs keeps its
    own disk.

    A pass has a time limit and a page, so the images that no pass tried come first. The others come in a random order,
    so no group of failing images keeps the rest from its turn.

    Args:
        engine: The SQLAlchemy engine of the wallet.
        now: The time now.
        keeper: Deletes the images; Vercel by default.

    Returns:
        How many images were settled.
    """
    at = now or datetime.now(UTC)
    created = ExecutionOperationModel.created_at
    copied = select(ChatEnvironmentModel.id).where(
        ChatEnvironmentModel.saved_copy["id"].as_string() == ExecutionOperationModel.operation_key
    )
    with Session(engine) as session:
        found = session.execute(
            select(
                ExecutionOperationModel.operation_key,
                ExecutionOperationModel.price_snapshot,
                created,
                ChatWorkspaceModel.id,
                ChatWorkspaceModel.snapshot,
            )
            .join(ExecutionBudgetModel, ExecutionBudgetModel.id == ExecutionOperationModel.budget_id)
            .outerjoin(
                ChatWorkspaceModel,
                ChatWorkspaceModel.snapshot["id"].as_string() == ExecutionOperationModel.operation_key,
            )
            .where(
                ExecutionBudgetModel.creation_key.startswith(CHAT_STORAGE_KEY_PREFIX),
                ExecutionOperationModel.state.in_(("reserved", *LIVE_STATES)),
                or_(
                    created < at - STORAGE_LIFE,
                    and_(created < at - _UNNAMED_AFTER, ChatWorkspaceModel.id.is_(None), ~copied.exists()),
                    ChatWorkspaceModel.snapshot["ended"].as_string().is_not(None),
                ),
            )
            .order_by(case((ExecutionOperationModel.state == "pending", 1), else_=0), func.random())
            .limit(100)
        ).all()
    keeper = keeper or VercelSnapshots()
    settled = 0
    stop = time.monotonic() + CLEANUP_SECONDS
    for snapshot_id, price, made, workspace_id, image in found:
        if time.monotonic() >= stop:
            break
        ended = _ended_at(image)
        # SQLite returns naive datetimes; every stored time is UTC.
        made = made if made.tzinfo else made.replace(tzinfo=UTC)
        try:
            if workspace_id is not None and ended is None and not end_image(engine, workspace_id, snapshot_id, at):
                # The chat took a newer image just now, and it deletes this one.
                continue
            _record_end(engine, snapshot_id, ended or at)
            if not keeper.drop({"id": snapshot_id, "builder": price["builder"]}) and made > at - _GONE_AFTER:
                # The live operation makes the next run try again.
                continue
            settle_storage(engine, snapshot_id, ended or at)
            if workspace_id is not None:
                forget_image(engine, workspace_id, snapshot_id)
            settled += 1
        except Exception as error:
            logger.warning("The storage of a chat sandbox image was not settled: %s", type(error).__name__)
    return settled
