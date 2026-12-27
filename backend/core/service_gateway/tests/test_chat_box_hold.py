"""Tests for the wallet holds of chat sandboxes and the one settle of every way a box ends (SKY-1403)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.budgets import BudgetService
from core.config import app_env
from core.service_gateway.agents import attachment_sandbox
from core.service_gateway.agents.attachment_sandbox import CUT_TRIES
from core.service_gateway.agents.chat_box_hold import (
    HOLD_MARGIN_SECONDS,
    HOLD_NETWORK_BYTES,
    HOLD_SECONDS,
    BoxHold,
    BoxHoldError,
    BoxUnpaidError,
    settle_lost_holds,
)
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, DurableCopy
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import (
    box_cents,
    chat_database,
    fund,
    open_holds,
    wait_for_deletes,
    wallet_charges,
)
from core.storage.models import Base, BillingCustomerModel, WalletLedgerModel

LIFETIME = 43_200
POSTGRES_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give one chat whose owner has credit.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    return RepoChat(tmp_path, monkeypatch)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Give a database where ``alice`` has 100 cents.

    Args:
        tmp_path: The test's folder.

    Returns:
        The engine.
    """
    database = chat_database(tmp_path)
    fund(database, 100)
    return database


def _hold(engine: Engine, username: str = "alice") -> BoxHold:
    """Open a hold for a two-CPU box.

    Args:
        engine: The database.
        username: Who pays.

    Returns:
        The hold.
    """
    hold = BoxHold(engine, username, 2, LIFETIME)
    hold.open()
    return hold


def _hold_other(engine: Engine, cents: int) -> None:
    """Hold funds of ``alice`` for other work.

    Args:
        engine: The database.
        cents: The funds.
    """
    service = BudgetService(engine=engine)
    budget = service.create("alice", cents, idempotency_key="other", uncapped=True)
    service.reserve(
        budget.id,
        "alice",
        operation_key="other",
        generation=budget.generation,
        phase="setup",
        cost_kind="model",
        request_fingerprint="other",
        price_snapshot={"version": "test"},
        max_cents=cents,
    )


def _balance(engine: Engine) -> int:
    """Read the balance of ``alice``.

    Args:
        engine: The database.

    Returns:
        The cents.
    """
    with Session(engine) as session:
        customer = session.get(BillingCustomerModel, "alice")
        assert customer is not None
        return customer.balance_cents


def _serve(chat: RepoChat) -> None:
    """Start a background process in the chat's box, so no idle close ends it.

    Args:
        chat: The chat.
    """
    chat.run("true")
    chat.boxes[0].serves_after = "serve"
    chat.run("serve &")


def test_the_used_time_is_paid_and_the_rest_is_released(engine: Engine) -> None:
    """Check the exact cents, and that all other credit is free again."""
    hold = _hold(engine)
    hold.settle(100)
    hold.end(200)

    assert sum(wallet_charges(engine)) == box_cents(200)
    assert hold.take_cents() == box_cents(200)
    assert open_holds(engine) == 0
    assert BudgetService(engine=engine).create("alice", 100 - box_cents(200), idempotency_key="rest")


def test_a_second_end_charges_nothing_more(engine: Engine) -> None:
    """Check that a repeated end with a later time keeps the first amount."""
    hold = _hold(engine)
    hold.end(100)
    hold.end(290)

    assert wallet_charges(engine) == [box_cents(100)]


@pytest.mark.parametrize(
    ("credit", "paid"), [(100, box_cents(1200)), (box_cents(HOLD_SECONDS), box_cents(HOLD_SECONDS))]
)
def test_time_above_the_hold_is_paid_as_far_as_the_balance_goes(tmp_path: Path, credit: int, paid: int) -> None:
    """The user pays the real time of the box, never more than the credit, and Skynet pays the rest."""
    engine = chat_database(tmp_path)
    fund(engine, credit)
    hold = _hold(engine)
    hold.end(1200)

    assert sum(wallet_charges(engine)) == paid
    assert open_holds(engine) == 0


def test_no_time_after_the_lifetime_is_paid(engine: Engine) -> None:
    """The provider ends the box at its lifetime, so a late end costs nothing more."""
    hold = BoxHold(engine, "alice", 2, 400)
    hold.open()
    hold.end(5000)

    assert sum(wallet_charges(engine)) == box_cents(400)


def test_a_box_that_did_not_start_costs_nothing(engine: Engine) -> None:
    """Check the release after a failed start."""
    hold = _hold(engine)
    hold.end(0)

    assert wallet_charges(engine) == []
    assert open_holds(engine) == 0


def test_no_credit_opens_no_hold(engine: Engine) -> None:
    """Check the clear error at a balance below one interval, and at zero."""
    for cents in (2, 0):
        fund(engine, cents)
        with pytest.raises(BoxUnpaidError, match="add credit"):
            _hold(engine)
    assert open_holds(engine) == 0


def test_a_wallet_that_does_not_answer_opens_no_hold(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that an outage is not told as missing credit."""

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail like a database that is gone.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    monkeypatch.setattr(BudgetService, "reserve", fail)
    with pytest.raises(BoxHoldError, match="did not answer") as caught:
        _hold(engine)
    assert not isinstance(caught.value, BoxUnpaidError)


GB = 1_000_000_000
# How long a box runs before it needs funds for its next minutes.
DUE_SECONDS = HOLD_SECONDS - HOLD_MARGIN_SECONDS


@pytest.mark.parametrize("network", [True, False])
def test_the_hold_covers_and_pays_the_transfer(engine: Engine, network: bool) -> None:
    """Check that a box with a network pays its real transfer, and one without pays none."""
    fund(engine, 1000)
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=network)
    hold.count(GB)
    hold.count(GB // 2)
    hold.end(100)

    assert sum(wallet_charges(engine)) == box_cents(100, transferred=GB if network else 0)
    assert open_holds(engine) == 0


def test_two_dollars_pay_for_many_open_boxes(engine: Engine) -> None:
    """Check that the first hold of a box with a network leaves most of a small balance free."""
    fund(engine, 200)
    for _ in range(8):
        hold = BoxHold(engine, "alice", 2, LIFETIME)
        hold.open(network=True)
        assert not hold.due(DUE_SECONDS - 1)
    assert open_holds(engine) == 8


def test_the_held_transfer_grows_with_the_measured_use(engine: Engine) -> None:
    """Check each step up to the limit, and that no later look asks for more."""
    fund(engine, 1000)
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=True)
    hold.watch(HOLD_NETWORK_BYTES // 2 - 1)
    assert not hold.due(1)

    covered = [hold.network_covered]
    for used in range(HOLD_NETWORK_BYTES // 2, 2 * GB, HOLD_NETWORK_BYTES // 10):
        hold.watch(used)
        if hold.due(1):
            hold.cover(1)
            covered.append(hold.network_covered)
        assert not hold.transfer_unpaid()
        assert not hold.transfer_spent()
    steps = [after - before for before, after in pairwise(covered)]
    assert covered[-1] == 2 * GB
    assert min(steps) >= HOLD_NETWORK_BYTES // 2
    assert not hold.due(1)

    hold.watch(2 * GB)
    assert hold.transfer_spent()


@pytest.mark.parametrize("left", [0, 1, HOLD_NETWORK_BYTES // 2])
def test_a_small_rest_of_the_transfer_is_held_at_once(engine: Engine, left: int) -> None:
    """Check that no later step is too small for the wallet, also at the end of the box's lifetime."""
    fund(engine, 1000)
    hold = BoxHold(engine, "alice", 2, HOLD_SECONDS)
    hold.open(network=True)
    hold.watch(2 * GB - HOLD_NETWORK_BYTES - left)
    hold.cover(1)
    assert hold.network_covered == 2 * GB
    assert not hold.due(HOLD_SECONDS)


def test_the_wallet_refuses_transfer_that_the_balance_cannot_pay(engine: Engine) -> None:
    """Check that the refused step changes nothing, and that the box knows when its bytes are unpaid."""
    fund(engine, box_cents(HOLD_SECONDS, transferred=HOLD_NETWORK_BYTES))
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=True)
    hold.watch(HOLD_NETWORK_BYTES - 1)
    assert hold.due(1)
    with pytest.raises(BoxUnpaidError):
        hold.cover(1)
    assert (hold.network_covered, hold.transfer_unpaid()) == (HOLD_NETWORK_BYTES, False)
    hold.watch(HOLD_NETWORK_BYTES)
    assert (hold.transfer_unpaid(), hold.transfer_spent()) == (True, False)


@pytest.mark.parametrize("free", [1000, 5, 0])
def test_transfer_above_the_held_part_is_paid_as_far_as_the_balance_goes(engine: Engine, free: int) -> None:
    """Check that bytes which moved between two looks are paid from the balance, and never above it."""
    balance = box_cents(HOLD_SECONDS, transferred=HOLD_NETWORK_BYTES) + free
    fund(engine, balance)
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=True)
    hold.count(2 * GB)
    hold.end(10)
    assert sum(wallet_charges(engine)) == min(balance, box_cents(10, transferred=2 * GB))
    assert open_holds(engine) == 0


def test_a_box_that_uses_unpaid_transfer_loses_its_network_and_keeps_its_time(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All tries to cut come at once, and then a failed save is done again in the paid time."""
    box = _refused_box(chat, monkeypatch, cut_failures=1)
    chat.now -= DUE_SECONDS - 10
    box.transferred = HOLD_NETWORK_BYTES
    chat.objects.down = True
    chat.runner._on_timer()
    assert (box.cut, box.cut_calls, box.stopped) == (True, 2, False)

    chat.objects.down = False
    chat.runner._on_timer()
    assert box.stopped
    assert "add credit" in chat.run("cat repo/late.txt")


def test_the_transfer_limit_never_grows(engine: Engine) -> None:
    """Check that more time adds no more transfer, and that the limit is the most that the user pays."""
    fund(engine, 1000)
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=True)
    hold.watch(0)
    hold.count(2 * GB - 1)
    hold.cover(HOLD_SECONDS)
    assert (hold.network_covered, hold.transfer_spent()) == (2 * GB, False)

    hold.count(2 * GB)
    assert hold.transfer_spent()
    hold.count(9 * GB)
    hold.end(HOLD_SECONDS)
    assert sum(wallet_charges(engine)) == box_cents(HOLD_SECONDS, transferred=2 * GB)


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Give an own schema in the disposable PostgreSQL database, where row locks are real.

    Yields:
        An engine whose search path is the new schema.
    """
    if not POSTGRES_URL.startswith("postgresql"):
        pytest.skip("Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.")
    schema = f"chat_box_hold_test_{uuid4().hex}"
    admin = create_engine(POSTGRES_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = create_engine(POSTGRES_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        # The database can have the same tables in public, which the search path also shows.
        Base.metadata.create_all(database, checkfirst=False)
        yield database
    finally:
        database.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_two_chats_at_once_cannot_spend_more_than_the_balance(database: str, request: pytest.FixtureRequest) -> None:
    """Check that parallel starts and extensions on one balance hold no more than it has."""
    engine: Engine = request.getfixturevalue(database)
    fund(engine, 12)
    holds: list[BoxHold] = []
    refused: list[Exception] = []
    ready = threading.Barrier(4)

    def start() -> None:
        """Open a hold and extend it, at the same time as the other chats."""
        ready.wait()
        try:
            hold = _hold(engine)
            holds.append(hold)
            hold.cover(HOLD_SECONDS - 10)
        except BoxHoldError as error:
            refused.append(error)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for hold in holds:
        hold.end(LIFETIME)

    assert holds
    assert refused
    assert sum(wallet_charges(engine)) <= 12
    assert _balance(engine) == 12 - sum(wallet_charges(engine))
    assert open_holds(engine) == 0


def test_a_lost_process_gives_the_hold_back(engine: Engine) -> None:
    """Check that only an old hold ends, at the time that was paid already."""
    hold = _hold(engine)
    hold.settle(100)

    assert settle_lost_holds(engine) == 0
    assert open_holds(engine) == 1
    later = datetime.now(UTC) + timedelta(hours=1)
    assert settle_lost_holds(engine, now=later) == 1
    assert settle_lost_holds(engine, now=later) == 0

    assert wallet_charges(engine) == [box_cents(100)]
    assert open_holds(engine) == 0
    hold.end(200)
    assert wallet_charges(engine) == [box_cents(100)]


class ProcessEnd(BaseException):
    """The end of the backend process, which no error handler sees."""


def test_a_process_lost_between_the_reserve_and_the_start_gives_the_hold_back(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a hold that no box used yet does not keep the funds (WC-c-2)."""

    def die(*_args: Any, **_kwargs: Any) -> None:
        """End like the process.

        Raises:
            ProcessEnd: Always.
        """
        raise ProcessEnd

    with monkeypatch.context() as patch:
        patch.setattr(BudgetService, "mark_dispatched", die)
        with pytest.raises(ProcessEnd):
            _hold(engine)
    assert open_holds(engine) == 1

    assert settle_lost_holds(engine) == 0
    assert settle_lost_holds(engine, now=datetime.now(UTC) + timedelta(hours=1)) == 1

    assert open_holds(engine) == 0
    assert wallet_charges(engine) == []
    assert BudgetService(engine=engine).create("alice", 100, idempotency_key="all")


def test_a_hold_whose_box_cannot_be_marked_is_released(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a wallet outage after the reserve leaves no hold."""

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail like a database that is gone.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    monkeypatch.setattr(BudgetService, "mark_dispatched", fail)
    with pytest.raises(BoxHoldError, match="did not answer"):
        _hold(engine)

    assert open_holds(engine) == 0
    assert wallet_charges(engine) == []


@pytest.mark.parametrize("database", ["engine", "postgres"])
@pytest.mark.parametrize(("cents", "other"), [(1000, 0), (100, 30)])
def test_transfer_above_the_reserve_is_never_paid(
    database: str, cents: int, other: int, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user pays the reserve once, also when a settle lost its answer, and Skynet pays the late rest."""
    engine = request.getfixturevalue(database)
    fund(engine, cents)
    if other:
        _hold_other(engine, other)
    hold = BoxHold(engine, "alice", 2, LIFETIME)
    hold.open(network=True)
    hold.count(9 * GB)
    settle, lost = BudgetService.settle, []

    def settle_once_lost(self: BudgetService, *args: Any, **kwargs: Any) -> Any:
        """Lose the answer of the first settle.

        Raises:
            ConnectionError: At the first call, after its commit.
        """
        result = settle(self, *args, **kwargs)
        if not lost:
            lost.append(True)
            raise ConnectionError("no answer")
        return result

    monkeypatch.setattr(BudgetService, "settle", settle_once_lost)
    with pytest.raises(ConnectionError):
        hold.end(10)
    hold.end(10)

    paid = box_cents(10, transferred=2 * GB)
    assert sum(wallet_charges(engine)) == paid
    assert _balance(engine) == cents - paid
    assert open_holds(engine) == bool(other)


@pytest.mark.parametrize("fails", [False, True])
def test_an_unpaid_box_loses_its_network_before_the_save(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """A slow or a failed save moves no more unpaid bytes, also when credit comes back meanwhile."""
    take = BoxHold.open
    monkeypatch.setattr(BoxHold, "open", lambda self, **_: take(self, network=True))
    fund(chat.engine, box_cents(HOLD_SECONDS, transferred=HOLD_NETWORK_BYTES))
    _serve(chat)
    save, seen = DurableCopy.save, []
    box = chat.boxes[0]
    (box.root / "repo/late.txt").write_text("late\n")

    def watched(copy: DurableCopy, **options: Any) -> Any:
        """Note whether the box has a network during the save."""
        seen.append(box.cut)
        return save(copy, **options)

    monkeypatch.setattr(DurableCopy, "save", watched)
    chat.now += DUE_SECONDS
    chat.objects.down = fails
    chat.runner._on_timer()

    assert seen == [True]
    assert box.stopped is not fails
    if fails:
        fund(chat.engine, 1000)
        chat.objects.down = False
        chat.runner._on_timer()
        assert box.stopped


def _refused_box(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, *, cut_failures: int) -> Any:
    """Open a box with a network whose next minutes the wallet cannot pay, and change a file in it.

    Args:
        chat: The chat.
        monkeypatch: Turns the network of each box on.
        cut_failures: How many tries to turn the network off fail.

    Returns:
        The open box.
    """
    take = BoxHold.open
    monkeypatch.setattr(BoxHold, "open", lambda self, **_: take(self, network=True))
    fund(chat.engine, box_cents(HOLD_SECONDS, transferred=HOLD_NETWORK_BYTES))
    _serve(chat)
    box = chat.boxes[0]
    (box.root / "repo/late.txt").write_text("late\n")
    chat.now += DUE_SECONDS
    box.cut_failures = cut_failures
    return box


def test_a_cut_that_failed_once_is_tried_again(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a confirmed cut lets an unpaid box wait for its save, and then no look asks again."""
    box = _refused_box(chat, monkeypatch, cut_failures=1)
    chat.objects.down = True

    chat.runner._on_timer()
    assert (box.cut, box.stopped) == (False, False)
    for _ in range(CUT_TRIES + 1):
        chat.runner._on_timer()
        assert (box.cut, box.cut_calls, box.stopped) == (True, 2, False)

    chat.objects.down = False
    chat.runner._on_timer()
    assert box.stopped


def test_a_cut_that_always_fails_closes_the_box_with_no_save(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long save would move unpaid bytes, so the box ends at its last save, and the agent hears what is lost."""
    box = _refused_box(chat, monkeypatch, cut_failures=99)

    for _ in range(CUT_TRIES):
        assert not box.stopped
        chat.runner._on_timer()

    wait_for_deletes()
    assert (box.cut, box.cut_calls, box.stopped) == (False, CUT_TRIES, True)
    fund(chat.engine, 1000)
    text = chat.run("ls repo")
    assert "could not turn off the network" in text
    assert "are lost" in text
    assert "late.txt" not in text


def test_a_cut_and_a_save_that_both_fail_close_the_box(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unpaid box with a network never stays open because its save failed, also when credit comes back."""
    box = _refused_box(chat, monkeypatch, cut_failures=99)
    chat.objects.down = True

    for look in range(1, CUT_TRIES + 1):
        assert not box.stopped
        chat.runner._on_timer()
        assert box.cut_calls == look
        fund(chat.engine, 1000)

    wait_for_deletes()
    assert box.stopped
    assert open_holds(chat.engine) == 0


def test_a_new_box_starts_without_the_refusal_of_the_old_one(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next box pays its own network, and its own refusal starts a new count of tries."""
    old = _refused_box(chat, monkeypatch, cut_failures=99)
    chat.objects.down = True
    for _ in range(CUT_TRIES - 1):
        chat.runner._on_timer()
    old.lost = True
    chat.objects.down = False
    fund(chat.engine, box_cents(HOLD_SECONDS, transferred=HOLD_NETWORK_BYTES))
    chat.run("true")
    new = chat.boxes[-1]
    assert new is not old
    calls = old.cut_calls

    chat.runner._on_timer()
    assert (new.cut_calls, new.stopped) == (0, False)

    (new.root / "repo/late.txt").write_text("late\n")
    chat.now += DUE_SECONDS
    new.cut_failures = 1
    chat.objects.down = True
    chat.runner._on_timer()
    assert (new.cut, new.cut_calls, new.stopped) == (False, 1, False)
    chat.runner._on_timer()
    assert (new.cut, new.cut_calls, new.stopped) == (True, 2, False)
    assert old.cut_calls == calls


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_a_balance_that_fell_under_the_hold_still_ends_it(database: str, request: pytest.FixtureRequest) -> None:
    """Check that the user pays only what earlier settles took, and that a repeated end changes nothing (WC-c-2)."""
    engine: Engine = request.getfixturevalue(database)
    fund(engine, 100)
    hold = _hold(engine)
    hold.settle(120)
    paid = wallet_charges(engine)
    with Session(engine) as session:
        session.execute(update(BillingCustomerModel).values(balance_cents=0))
        session.commit()

    hold.end(290)
    hold.end(290)

    assert open_holds(engine) == 0
    assert wallet_charges(engine) == paid
    assert _balance(engine) == 0


def test_a_deleted_account_gets_no_new_wallet_row(engine: Engine) -> None:
    """Check that the end of a box after the account delete leaves no billing data."""
    hold = _hold(engine)
    service = BudgetService(engine=engine)
    service.settle(hold._operation_id, "alice", evidence_key="gone", actual_cents=0, evidence={})
    with Session(engine) as session:
        session.delete(session.get(BillingCustomerModel, "alice"))
        session.commit()

    hold.end(100)

    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(BillingCustomerModel)) == 0
        assert session.scalar(select(func.count()).select_from(WalletLedgerModel)) == 0


def test_a_chat_deleted_between_two_turns_pays_its_time_once(chat: RepoChat) -> None:
    """Check the live time since the last turn."""
    chat.run("true")
    chat.advance(100)
    chat.runner.take_charge_cents()
    chat.advance(100)

    chat.runner.close()
    chat.runner.close()

    assert chat.open_boxes == []
    assert sum(chat.charges) == box_cents(200)
    assert open_holds(chat.engine) == 0


def test_a_lost_sandbox_pays_until_it_is_found(chat: RepoChat) -> None:
    """Check one settle for the lost box and one hold for the new one."""
    chat.run("true")
    chat.advance(100)
    chat.boxes[0].lost = True
    chat.run("true")

    assert sum(chat.charges) == box_cents(100)
    assert open_holds(chat.engine) == 1


def test_a_replaced_sandbox_pays_once(chat: RepoChat) -> None:
    """Check that each of two boxes pays its own time."""
    chat.run("true")
    chat.advance(100)
    chat.runner.set_workspace(None)
    chat.run("true")
    chat.advance(50)
    chat.runner.close()

    assert sum(chat.charges) == box_cents(100) + box_cents(50)
    assert open_holds(chat.engine) == 0


def test_a_failed_start_gives_the_hold_back(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a provider error costs nothing."""

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail like a provider that is down.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no provider")

    monkeypatch.setattr(chat.runner, "_start", fail)

    assert "rror" in chat.run("true")
    assert chat.charges == []
    assert open_holds(chat.engine) == 0


def test_a_failed_restore_stops_the_sandbox_and_ends_its_hold(chat: RepoChat) -> None:
    """Check that a new box without the saved files does not stay open, and that the files come back later (WC-c-2)."""
    chat.run("echo x > repo/n.txt")
    chat.boxes[0].lost = True
    chat.objects.down = True

    assert "Error:" in chat.run("touch ran")

    assert len(chat.boxes) > 1
    assert chat.open_boxes in ([], [chat.boxes[0]])
    assert open_holds(chat.engine) == 0
    chat.objects.down = False
    assert "x" in chat.run("cat repo/n.txt").splitlines()


def test_an_image_that_opens_without_its_files_ends_its_hold(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the box of a bad image stops, and that only the next box holds funds."""
    chat.run("echo x > repo/n.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    assert open_holds(chat.engine) == 0

    def fail(_copy: DurableCopy) -> None:
        """Fail like an image that lacks the files.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no files")

    monkeypatch.setattr(DurableCopy, "resume", fail)

    assert "x" in chat.run("cat repo/n.txt").splitlines()
    assert len(chat.boxes) == 3
    assert chat.open_boxes == [chat.boxes[2]]
    assert open_holds(chat.engine) == 1


def test_a_background_process_is_paid_between_turns(chat: RepoChat) -> None:
    """Check that a server which runs for half an hour is charged while it runs, and stays covered."""
    _serve(chat)
    chat.advance(1800)

    assert len(chat.open_boxes) == 1
    assert box_cents(1800 - HOLD_SECONDS) <= sum(chat.charges) <= box_cents(1800)
    assert chat.runner._hold is not None
    assert chat.runner._hold.covered > 1800
    assert chat.runner.take_charge_cents() == box_cents(1800)
    assert sum(chat.charges) == box_cents(1800)


@pytest.mark.parametrize("outage", [False, True])
def test_a_refused_hold_is_not_asked_again_while_an_image_is_made(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, outage: bool
) -> None:
    """Check that a wallet with no funds is asked once, that an outage is tried again, and that the image is made."""
    monkeypatch.setattr(attachment_sandbox, "_SAVE_LOOK_SECONDS", 0.01)
    chat.run("true")
    hold = chat.runner._hold
    assert hold is not None
    # The hold took its part of the balance before, so nothing is free now.
    fund(chat.engine, 0)
    work: Future[None] = Future()
    errors: list[Exception] = []
    cover = hold.cover

    def watched(live: float) -> None:
        """Keep what the wallet answers.

        Args:
            live: The box's live time.

        Raises:
            ConnectionError: During an outage.
            BoxUnpaidError: When the wallet has no funds.
        """
        try:
            if outage:
                raise ConnectionError("no database")
            cover(live)
        except Exception as error:
            errors.append(error)
            raise

    monkeypatch.setattr(hold, "cover", watched)
    threading.Timer(0.5, work.set_result, [None]).start()
    chat.runner._pay_while(work, hold, lambda: hold.covered)

    assert work.done()
    if outage:
        assert len(errors) > 1
    else:
        assert [type(error) for error in errors] == [BoxUnpaidError]


def test_a_settle_that_fails_is_done_again(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that an end during a wallet outage is charged by the next call, once."""
    chat.run("true")
    chat.advance(100)
    settle = BudgetService.settle

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail like a database that is gone.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    monkeypatch.setattr(BudgetService, "settle", fail)
    chat.runner.close()
    assert chat.charges == []
    monkeypatch.setattr(BudgetService, "settle", settle)

    assert chat.runner.take_charge_cents() == box_cents(100)
    assert chat.runner.take_charge_cents() == 0
    assert sum(chat.charges) == box_cents(100)


def test_a_balance_that_ends_saves_the_files_and_closes_the_sandbox(chat: RepoChat) -> None:
    """Check the saved work, the charge, and that the agent reads the reason at the next command."""
    fund(chat.engine, 7)
    _serve(chat)
    (chat.boxes[0].root / "repo/late.txt").write_text("late\n")

    chat.advance(HOLD_SECONDS)

    assert chat.open_boxes == []
    assert 0 < sum(chat.charges) <= 7
    assert open_holds(chat.engine) == 0
    refused = chat.run("true")
    assert "cannot pay" in refused
    assert "did not run" in refused
    fund(chat.engine, 500)
    result = chat.run("cat repo/late.txt")
    assert "late" in result
    assert "wallet balance could not pay" in result
    assert "wallet balance" not in chat.run("true")


def test_a_balance_that_ends_stops_a_running_command_with_the_reason(chat: RepoChat) -> None:
    """Check that the agent does not read the stop as a lost sandbox."""
    fund(chat.engine, 7)
    started = chat.runner.exec_command(
        "echo x > repo/new.txt; while [ -d repo ] && [ ! -e go ]; do sleep 0.02; done", None, 250, variables=True
    )
    session_id = next(session.id for session in chat.runner._sessions.values())
    assert "x" not in started.splitlines()

    chat.advance(HOLD_SECONDS)
    assert chat.open_boxes == []
    (chat.boxes[0].root / "go").touch()

    result = chat.runner.write_stdin(session_id, yield_time_ms=10_000)
    assert "wallet balance could not pay" in result
    assert "result is unknown" in result
    fund(chat.engine, 500)
    assert "x" in chat.run("cat repo/new.txt")


def test_a_failed_save_uses_the_rest_of_the_paid_time(chat: RepoChat) -> None:
    """Check that the box stays until its hold ends, and that the agent then reads what was lost."""
    fund(chat.engine, 7)
    _serve(chat)
    (chat.boxes[0].root / "repo/late.txt").write_text("late\n")
    chat.objects.down = True

    chat.advance(HOLD_SECONDS - 30)
    assert len(chat.open_boxes) == 1
    chat.advance(30)
    assert chat.open_boxes == []

    chat.objects.down = False
    fund(chat.engine, 500)
    result = chat.run("ls repo")
    assert "wallet balance could not pay" in result
    assert "could not be saved before the sandbox ended" in result


def test_a_wallet_outage_does_not_close_the_sandbox(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that only a missing balance closes the box, and that the next look covers it."""
    _serve(chat)
    cover = BoxHold.cover
    failures = [ConnectionError("no database"), ConnectionError("no database")]

    def flaky(hold: BoxHold, seconds: float) -> None:
        """Fail twice, and then work.

        Args:
            hold: The hold.
            seconds: The live time.

        Raises:
            ConnectionError: The first two times.
        """
        if failures:
            raise failures.pop()
        cover(hold, seconds)

    monkeypatch.setattr(BoxHold, "cover", flaky)
    chat.advance(HOLD_SECONDS)

    assert len(chat.open_boxes) == 1
    assert chat.runner._hold is not None
    assert chat.runner._hold.covered > HOLD_SECONDS


def test_the_end_of_the_backend_settles_and_stops_every_box(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the charge, and that the next process finds the files."""
    chat.run("echo x > repo/new.txt")
    chat.advance(100)
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {"chat-1": chat.runner})

    attachment_sandbox.close_all_chat_boxes()

    assert chat.open_boxes == []
    assert sum(chat.charges) == box_cents(100)
    assert open_holds(chat.engine) == 0
    assert chat.store.load("acme/shop", "dev") is not None


def test_the_idle_close_releases_the_hold(chat: RepoChat) -> None:
    """Check that no credit stays reserved for a box that is closed."""
    fund(chat.engine, 20)
    chat.run("true")
    chat.advance(IDLE_CLOSE_SECONDS)

    assert open_holds(chat.engine) == 0
    assert _balance(chat.engine) == 20 - box_cents(IDLE_CLOSE_SECONDS)
