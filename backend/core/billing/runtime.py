"""Admit each physical paid operation before dispatch and retain uncertain usage."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Generic, TypeVar

from .budget_amounts import CENT_SCALE, ceil_cents
from .budgets import (
    AccountFundsError,
    BudgetConflictError,
    BudgetFencedError,
    BudgetInFlightError,
    BudgetInsufficientError,
    BudgetService,
    BudgetUnreconciledError,
    OperationSnapshot,
    usd_text,
)
from .operation_pricing import ChargePolicy, OperationQuote, json_fingerprint
from .signals import BudgetStopLatch

T = TypeVar("T")

logger = logging.getLogger(__name__)

_OPERATION_KEY_LIMIT = 128


def generation_operation_key(operation_key: str, generation: int) -> str:
    """Scope a logical operation key to one execution generation.

    A recovered run repeats work such as opening its scorer box under the same
    logical key; the ledger's uniqueness spans every generation, so an unscoped
    key collides with the interrupted attempt's record. Generation 0 keeps the
    bare key so existing records and prefix lookups stay valid.

    Args:
        operation_key: Logical identity retained across delivery retries.
        generation: Execution epoch the operation is admitted under.

    Returns:
        The key recorded for this generation, within the ledger's length bound.
    """
    if generation <= 0:
        return operation_key
    suffix = f"#g{generation}"
    if len(operation_key) + len(suffix) <= _OPERATION_KEY_LIMIT:
        return operation_key + suffix
    return json_fingerprint([operation_key])[: _OPERATION_KEY_LIMIT - len(suffix)] + suffix


class UsagePendingError(RuntimeError):
    """Prevent replay while a dispatched operation's bill remains unconfirmed."""


class AdmissionPendingError(UsagePendingError):
    """Report covered work that kept an attempt out; nothing was dispatched."""


class CallerGoneError(AdmissionPendingError):
    """Report a call whose caller left while it waited for coverage; nothing was dispatched."""


# Set by the sandbox model mailbox while it answers one box request. The event
# is set when the box's command ends; then nobody reads the answer, so a call
# that still waits for coverage must not be admitted and paid for (SKY-658).
CALLER_GONE: ContextVar[threading.Event | None] = ContextVar("caller_gone", default=None)


class ProviderFailedError(UsagePendingError):
    """Report a response the provider failed after dispatch, while its coverage stays held.

    The attempt itself is over, so the caller may retry with a fresh attempt; only
    this attempt's bill is still unconfirmed.
    """


class OperationCompletedError(RuntimeError):
    """Require the caller to retrieve its durable result instead of dispatching again."""


@dataclass(frozen=True)
class PaidResult(Generic[T]):
    """Carry trusted provider usage separately from an optimizer's output."""

    value: T
    provider_usd: Decimal | None
    evidence: Mapping[str, Any]
    provider_request_id: str | None = None
    final: bool = True
    # A complete provider error that names no generation and reports no usage; its
    # coverage returns immediately because no receipt will ever confirm a charge.
    refused: bool = False
    # The provider's own message for a response it failed after dispatch.
    failure: str | None = None


class BudgetRuntime:
    """Bind trusted dispatch to one owner, phase, and fenced budget generation."""

    def __init__(
        self,
        service: BudgetService,
        *,
        username: str,
        budget_id: str,
        generation: int,
        phase: str,
        stop: BudgetStopLatch | None = None,
        wait_timeout: float = 600,
        keep_cents: int = 0,
        keep_funds: bool = True,
    ) -> None:
        """Bind the spending context without passing database credentials to guest code.

        Args:
            service: Authoritative ledger in the trusted API or worker parent.
            username: Authenticated owner, never a guest-supplied account name.
            budget_id: The same budget used by setup and the submitted root job.
            generation: Epoch authorizing new work; replaced workers are fenced.
            phase: Setup or run attribution.
            stop: Optional shared stop latch for all concurrent optimizer lanes.
            wait_timeout: Maximum wait for covered work before reporting uncertainty.
            keep_cents: Cents of a capped limit, and of the account's funds,
                that the coverage must leave free. Only the check of a ``setup_in_total`` budget
                (continuous-plan cycles, or accounts that turn off wallet setup billing) keeps them,
                for the run's first lease (SKY-923).
            keep_funds: Whether ``keep_cents`` also applies to the account's funds.
        """
        self.service = service
        self.username = username
        self.budget_id = budget_id
        self.generation = generation
        self.phase = phase
        self.stop = stop or BudgetStopLatch()
        self.wait_timeout = wait_timeout
        self.keep_cents = keep_cents
        self.keep_funds = keep_funds
        self._changed = threading.Condition()
        self._pinned: dict[str, int] = {}
        # The box tag of each pinned box that runs work; a snapshot hold runs none.
        self._boxes: dict[str, str | None] = {}
        self._waiting: Counter[str] = Counter()
        self._parked: Counter[str] = Counter()

    def pin(self, operation_id: str, units: int, *, box: str | None = None, work: bool = True) -> None:
        """Record sandbox coverage that stays held until the work that opened it ends.

        Args:
            operation_id: The sandbox's admitted operation.
            units: Its current coverage in cent units.
            box: The box tag that the box's own model calls carry; see
                :func:`core.billing.usage_tags.box_tag`.
            work: False for a hold that runs no work, such as a run-scoped
                snapshot. Its coverage still counts as held.
        """
        with self._changed:
            self._pinned[operation_id] = units
            if work:
                self._boxes[operation_id] = box

    def unpin(self, operation_id: str) -> None:
        """Forget a sandbox's coverage once it settled or was released.

        Args:
            operation_id: The sandbox's admitted operation.
        """
        with self._changed:
            self._pinned.pop(operation_id, None)
            self._boxes.pop(operation_id, None)
            self._changed.notify_all()

    def park(self, box: str) -> None:
        """Mark a box as idle between uses, so it cannot end its own work.

        A pinned work box counts as working from its start until its unpin,
        through its commands, file transfers, the gaps between them and its
        stop. Only trusted parent code that drives the box calls this, never a
        guest, and only for the time the box really waits for its next use,
        such as a repository scorer box between evaluations.

        Args:
            box: The box tag; see :func:`core.billing.usage_tags.box_tag`.
        """
        with self._changed:
            self._parked[box] += 1

    def unpark(self, box: str) -> None:
        """End the idle time that :meth:`park` started.

        Args:
            box: The box tag that :meth:`park` got.
        """
        with self._changed:
            self._parked[box] -= 1
            if self._parked[box] <= 0:
                del self._parked[box]

    def _begin_wait(self, box: str | None, for_box: str | None = None) -> tuple[str, ...]:
        """Count one waiting call as waiting work of the pinned boxes it holds up.

        The call counts for its own box. It also counts for ``for_box``, the
        box that waits for the call's box to finish, but only when both are
        pinned work boxes of this runtime. A box that waits on work outside
        a pinned box can still go on when that work ends, so it never counts.
        A call with no box tag, or with a tag that names no pinned work box
        of this runtime, counts for no box. A guest can forge the tags, but
        only for its own run's boxes, and a count can only make the run stop
        earlier; it never admits more work.

        Args:
            box: The box tag of the call, or None.
            for_box: The box tag of the box that waits for the call's box, or None.

        Returns:
            The box tags to pass to :meth:`_end_wait`; empty when the call counts for no box.
        """
        with self._changed:
            pinned = set(self._boxes.values())
            if box is None or box not in pinned:
                return ()
            counted = (box, for_box) if for_box is not None and for_box != box and for_box in pinned else (box,)
            self._waiting.update(counted)
            return counted

    def _end_wait(self, boxes: tuple[str, ...]) -> None:
        """Stop counting a call that :meth:`_begin_wait` counted.

        Args:
            boxes: The value that :meth:`_begin_wait` returned.
        """
        if not boxes:
            return
        with self._changed:
            for box in boxes:
                self._waiting[box] -= 1
                if self._waiting[box] <= 0:
                    del self._waiting[box]

    def _fits_after_unpinned_work(self, error: BudgetInFlightError) -> bool:
        """Tell whether an operation fits once the unpinned in-flight work settles.

        Args:
            error: The admission refusal, with its limit arithmetic when it has one.

        Returns:
            True when the refusal has no arithmetic, when a run's refusal is
            about the account's funds, or when the scope fits in the room that
            the pinned coverage leaves.
        """
        if error.scope_units is None or error.room_units is None:
            return True
        # A run waits on funds as before; only a setup check tests its own boxes against the funds (SKY-925).
        if error.funds and self.phase != "setup":
            return True
        with self._changed:
            pinned = sum(self._pinned.values())
        return error.scope_units <= error.room_units - pinned

    def _wait_cannot_help(self, error: BudgetInFlightError, *, latch: bool = True) -> BaseException | None:
        """Refuse an operation that only this runtime's own blocked sandboxes keep out.

        Setup work is bounded by the account's funds alone (SKY-925), except
        for a ``setup_in_total`` budget (continuous-plan cycles, or accounts
        that turn off wallet setup billing), whose limit also bounds setup. A
        setup check runs its samples one at a time inside boxes it opened itself, so
        its pinned coverage never frees funds or limit while it waits. A run's lanes share
        this runtime, and a box frees its coverage when its work ends. A
        snapshot hold stays for the whole run. A run therefore refuses early
        only when no pinned work box can end: each one has a model call that
        waits, waits for another pinned box whose call waits (such as a
        native engine box on its scorer box), or is parked between uses (such
        as an idle repository scorer box between evaluations, see :meth:`park`). Then waiting
        only stalls until the timeout (SKY-647).
        Unpinned in-flight work still settles, so the operation waits
        whenever it would fit once that work is done.

        Args:
            error: The admission refusal, with its limit arithmetic when it has one.
            latch: Stop the run on a run-phase refusal; see :meth:`reserve`.

        Returns:
            The refusal to raise instead of waiting, or None when waiting may help.
            In the setup phase it is an ``AccountFundsError`` for the funds, or
            a ``BudgetInsufficientError`` for a ``setup_in_total`` limit. In the run phase
            it is the stop latch's ``BudgetReached``, after the budget stopped
            admitting work, like any other run refusal; without ``latch`` it is a
            ``BudgetInsufficientError`` and the run keeps admitting work.

        Raises:
            Exception: The error of a failed ``stop_admission``; the stop latch
                is already tripped (see :meth:`_stop_run`).
        """
        if self._fits_after_unpinned_work(error):
            return None
        if self.phase == "setup" and error.funds:
            return AccountFundsError("The account cannot fund the next operation.")
        with self._changed:
            pinned = sum(self._pinned.values())
            # With no pinned work box, only run-long holds such as snapshots
            # remain, and they never end during the run, so stopping is correct.
            every_box_waits = all(
                box is not None and (self._waiting[box] > 0 or self._parked[box] > 0) for box in self._boxes.values()
            )
        if self.phase != "setup" and not every_box_waits:
            return None
        # Only the limit of a setup_in_total budget refuses setup work (SKY-925).
        owner = "check's" if self.phase == "setup" else "run's"
        message = (
            f"The next operation needs up to {usd_text(ceil_cents(error.scope_units))}, but this {owner} "
            f"sandboxes hold {usd_text(ceil_cents(pinned))} of the "
            f"{usd_text(max(error.room_units, 0) // CENT_SCALE)} that remain."
        )
        if self.phase == "setup" or not latch:
            return BudgetInsufficientError(message)
        return self._stop_run(message)

    def check_admission(self) -> None:
        """Fence unpaid control calls against the same cancellation and recovery authority.

        Raises:
            BudgetReached: When the run stopped at its approved limit.
            BudgetError: When this owner or execution generation no longer admits work.
        """
        self.stop.check()
        budget = self.service.get(self.budget_id, self.username)
        if budget.generation != self.generation:
            raise BudgetFencedError("The execution generation is obsolete.")
        if budget.blocked_reason == "budget_reached":
            raise self.stop.trip("The approved budget has been reached.")
        if budget.state not in {"open", "attached"}:
            raise BudgetConflictError("This budget is not admitting new work.")
        if (self.phase == "setup") != (budget.job_id is None):
            raise BudgetConflictError("The operation phase does not match the budget's submission state.")

    def reserve(
        self,
        quote: OperationQuote,
        *,
        operation_key: str,
        cost_kind: str,
        role: str | None = None,
        attempt: int = 0,
        box: str | None = None,
        for_box: str | None = None,
        latch: bool = True,
        deadline: float | None = None,
    ) -> OperationSnapshot:
        """Wait for in-flight coverage before declaring genuine budget exhaustion.

        Args:
            quote: Verified final request, resource bounds, and recorded prices.
            operation_key: Stable logical operation identity.
            cost_kind: Model or sandbox cost attribution.
            role: Task, judge, optimization, or runtime role.
            attempt: Physical retry number with independent usage coverage.
            box: The box tag of the box whose work makes this call, from the
                call's usage tags; None for work outside a box.
            for_box: The box tag of the box that waits for ``box`` to finish,
                from the call's usage tags; None when no box waits for it.
            latch: Stop the run on a refusal. False for one candidate of a
                route that has other candidates: it still waits for covered
                work, but a refusal does not stop the run, and the route
                decides with :meth:`latch_refusal`.
            deadline: ``time.monotonic()`` instant after which waiting stops;
                None waits ``wait_timeout`` from now. A route's candidates
                share one deadline, so the call waits once in total (SKY-959).

        Returns:
            The admitted physical attempt or its existing idempotent record.

        Raises:
            AdmissionPendingError: When old or unconfirmed work prevents safe admission.
            CallerGoneError: When the box command behind :data:`CALLER_GONE` ended first.
            BudgetReached: When no covered work can release sufficient allowance.
            BudgetInsufficientError: Without ``latch``, when the budget or funds refuse.
        """
        if deadline is None:
            deadline = time.monotonic() + self.wait_timeout
        gone = CALLER_GONE.get()
        while True:
            self.stop.check()
            if gone is not None and gone.is_set():
                raise CallerGoneError("The box's command ended before the call was admitted.")
            try:
                return self.service.reserve(
                    self.budget_id,
                    self.username,
                    operation_key=generation_operation_key(operation_key, self.generation),
                    generation=self.generation,
                    phase=self.phase,
                    cost_kind=cost_kind,
                    request_fingerprint=quote.request_fingerprint,
                    price_snapshot=quote.price_snapshot,
                    max_cents=quote.maximum.total,
                    max_wallet_cents=quote.maximum.wallet,
                    attempt=attempt,
                    role=role,
                    keep_cents=self.keep_cents,
                    keep_funds=self.keep_funds,
                )
            except BudgetUnreconciledError as error:
                raise AdmissionPendingError(
                    "Previous work is awaiting confirmed usage; its coverage is retained."
                ) from error
            except BudgetInFlightError as error:
                # A call counts as waiting work only while the run's pinned coverage
                # keeps it out, and never while it retries: a call that may fit after
                # unpinned work settles, or that may be admitted now, can still let
                # its box end (SKY-647).
                fits = self._fits_after_unpinned_work(error)
                waiting = () if fits else self._begin_wait(box, for_box)
                try:
                    refusal = self._wait_cannot_help(error, latch=latch)
                    if refusal is not None:
                        raise refusal from error
                    if time.monotonic() >= deadline:
                        raise AdmissionPendingError(
                            "Covered work has not settled; no overlapping work was admitted."
                        ) from error
                    with self._changed:
                        self._changed.wait(timeout=min(1.0, max(0.0, deadline - time.monotonic())))
                finally:
                    self._end_wait(waiting)
            except BudgetInsufficientError as error:
                if self.phase == "setup" or not latch:
                    raise
                raise self.latch_refusal(error) from error

    def latch_refusal(self, error: BudgetInsufficientError) -> BaseException:
        """Stop a run's admission for a budget refusal, as one refused call does.

        Args:
            error: The budget or funds refusal.

        Returns:
            ``error`` in the setup phase; else the stop latch's ``BudgetReached``.

        Raises:
            Exception: The error of a failed ``stop_admission``; the stop latch
                is already tripped (see :meth:`_stop_run`).
        """
        if self.phase == "setup":
            return error
        return self._stop_run(str(error))

    def _stop_run(self, message: str) -> BaseException:
        """Stop the budget's admission and trip the run's stop latch.

        A later call can find room again, for example after other work
        settles, so it does not reliably repeat a failed stop. The latch
        therefore trips even when ``stop_admission`` raises (SKY-1110).

        Args:
            message: Why the run stops.

        Returns:
            The stop latch's ``BudgetReached``.

        Raises:
            Exception: The error of a failed ``stop_admission``, such as a
                database error. The stop latch trips before it propagates.
        """
        try:
            self.service.stop_admission(self.budget_id, self.username, reason="budget_reached")
        finally:
            stop = self.stop.trip(message)
        return stop

    def extend(
        self,
        operation_id: str,
        quote: OperationQuote,
        *,
        evidence_key: str,
        evidence: Mapping[str, Any],
        deadline: float,
    ) -> OperationSnapshot:
        """Grow a running sandbox's coverage, waiting for in-flight work until ``deadline``.

        Args:
            operation_id: Dispatched sandbox attempt.
            quote: The sandbox's bound over its extended lifetime.
            evidence_key: Immutable identity of this extension.
            evidence: Audit record of the extended bound.
            deadline: ``time.monotonic()`` instant after which waiting stops.

        Returns:
            The operation with its grown coverage.

        Raises:
            UsagePendingError: When covered work did not settle before ``deadline``.
            BudgetReached: When the budget cannot pay for the extension.
        """
        while True:
            self.stop.check()
            try:
                return self.service.extend_coverage(
                    operation_id,
                    self.username,
                    evidence_key=evidence_key,
                    max_cents=quote.maximum.total,
                    max_wallet_cents=quote.maximum.wallet,
                    evidence=evidence,
                    keep_cents=self.keep_cents,
                    keep_funds=self.keep_funds,
                )
            except BudgetInFlightError as error:
                refusal = self._wait_cannot_help(error)
                if refusal is not None:
                    raise refusal from error
                if time.monotonic() >= deadline:
                    raise UsagePendingError("Covered work has not settled; the sandbox was not extended.") from error
                with self._changed:
                    self._changed.wait(timeout=min(1.0, max(0.0, deadline - time.monotonic())))
            except BudgetInsufficientError as error:
                if self.phase == "setup":
                    raise
                raise self.latch_refusal(error) from error

    def execute(
        self,
        quote: OperationQuote,
        policy: ChargePolicy,
        dispatch: Callable[[], PaidResult[T]],
        *,
        operation_key: str,
        cost_kind: str,
        role: str | None = None,
        attempt: int = 0,
        box: str | None = None,
        for_box: str | None = None,
        latch: bool = True,
        deadline: float | None = None,
    ) -> T:
        """Dispatch once under coverage and settle actual usage on every outcome.

        Args:
            quote: Bound tied to the exact request the adapter will dispatch.
            policy: The same conversion policy recorded in the quote.
            dispatch: Trusted single-attempt transport; it must not perform hidden retries.
            operation_key: Logical identity retained across delivery retries.
            cost_kind: Model or sandbox category.
            role: Optional model role attribution.
            attempt: Independent physical retry number.
            box: The box tag of the box whose work makes this call; see :meth:`reserve`.
            for_box: The box tag of the box that waits for ``box``; see :meth:`reserve`.
            latch: Stop the run on a budget refusal; see :meth:`reserve`.
            deadline: When waiting for covered work stops; see :meth:`reserve`.

        Returns:
            Provider result after evidence has been durably recorded.

        Raises:
            UsagePendingError: When dispatch may have incurred cost without final evidence.
            ProviderFailedError: When the provider failed the response; a fresh attempt may follow.
            OperationCompletedError: When a completed attempt is replayed without its saved result.
        """
        if quote.price_snapshot.get("policy") != policy.snapshot():
            raise ValueError("Settlement policy must match the admitted quote.")
        operation = self.reserve(
            quote,
            operation_key=operation_key,
            cost_kind=cost_kind,
            role=role,
            attempt=attempt,
            box=box,
            for_box=for_box,
            latch=latch,
            deadline=deadline,
        )
        if operation.state == "settled":
            raise OperationCompletedError("The operation already completed; retrieve its saved result.")
        claimed = self.service.mark_dispatched(operation.id, self.username)
        if not claimed.dispatch_claimed:
            raise UsagePendingError("The attempt was already dispatched; do not repeat it.")
        zero_fee_byok = policy.kind == "byok_model" and policy.byok_fee_fraction == 0
        result = None
        try:
            result = dispatch()
            if result.provider_request_id:
                self.service.mark_dispatched(operation.id, self.username, result.provider_request_id)
            if result.provider_usd is None:
                if result.refused:
                    self.service.reject(
                        operation.id,
                        self.username,
                        evidence_key=json_fingerprint(dict(result.evidence)),
                        evidence=dict(result.evidence),
                    )
                    return result.value
                if not zero_fee_byok:
                    self.service.mark_pending(
                        operation.id,
                        self.username,
                        evidence_key=json_fingerprint(dict(result.evidence)),
                        evidence=dict(result.evidence),
                    )
                    if result.failure is not None:
                        raise ProviderFailedError(result.failure)
                    raise UsagePendingError("Provider usage is not yet confirmed; the reservation remains active.")
            charge = policy.convert(Decimal(0) if zero_fee_byok else result.provider_usd)
            self.service.settle(
                operation.id,
                self.username,
                evidence_key=json_fingerprint(dict(result.evidence)),
                actual_cents=charge.total,
                actual_wallet_cents=charge.wallet,
                evidence=dict(result.evidence),
                final=zero_fee_byok or result.final,
            )
            if zero_fee_byok and result.failure is not None:
                raise ProviderFailedError(result.failure)
            if not result.final and not zero_fee_byok:
                raise UsagePendingError("Provider usage is incomplete; remaining coverage is retained.")
            return result.value
        except BaseException as exc:
            current = self.service.get_operation(operation.id, self.username)
            if current.state in {"dispatched", "pending"}:
                if zero_fee_byok:
                    evidence = {
                        **(result.evidence if result is not None else {}),
                        "failure": "provider" if isinstance(exc, Exception) else "interrupted",
                    }
                    self.service.settle(
                        operation.id,
                        self.username,
                        evidence_key=json_fingerprint(evidence),
                        actual_cents=Decimal(0),
                        actual_wallet_cents=Decimal(0),
                        evidence=evidence,
                        final=True,
                    )
                else:
                    self.service.mark_pending(operation.id, self.username)
                    if cost_kind == "model" and (result is None or not result.provider_request_id):
                        # Without a request id no lookup can confirm the bill. For an OpenRouter hold, the sweep
                        # releases it at no charge after one minute (SKY-914). The reason shows which path loses
                        # the bill.
                        # Only OpenRouter names each generation; another route never does, so its missing id
                        # is normal and stays at debug (SKY-923).
                        logger.log(
                            logging.WARNING if quote.price_snapshot.get("provider") == "openrouter" else logging.DEBUG,
                            "Model operation %s is held with no provider request id: %s "
                            "(role=%s, state=%s, interrupted=%s, status=%s).",
                            operation.id,
                            _missing_request_id_reason(result, exc),
                            role,
                            current.state,
                            result.evidence.get("interrupted") if result is not None else None,
                            result.evidence.get("status") if result is not None else None,
                        )
            raise
        finally:
            with self._changed:
                self._changed.notify_all()


def _missing_request_id_reason(result: PaidResult[Any] | None, error: BaseException) -> str:
    """Say why a held model call has no provider request id, with no secret and no prompt text.

    Args:
        result: The dispatch's result, or ``None`` when the dispatch raised.
        error: The error that ends the execution.

    Returns:
        A short reason built only from the error type and the answer's status fields.
    """
    if result is None:
        return f"dispatch raised {type(error).__name__} before any answer"
    if result.evidence.get("interrupted") is True:
        return "the answer ended before it was complete"
    status = result.evidence.get("status")
    if isinstance(status, int) and status >= 400:
        return f"the provider sent an error answer (HTTP {status})"
    return "the provider answer carried no request id"
