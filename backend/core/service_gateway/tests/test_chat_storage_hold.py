"""Tests for the charge of the images that closed chat sandboxes leave (SKY-1403)."""

from __future__ import annotations

import math
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.billing.budgets import BudgetService
from core.billing.vercel_usage import snapshot_storage_cents
from core.config import app_env, settings
from core.sandbox.providers.vercel import VercelEnvironment
from core.sandbox.snapshots import BuiltSnapshot
from core.service_gateway.agents import attachment_sandbox, chat_storage_hold
from core.service_gateway.agents.chat_box_hold import BoxHoldError
from core.service_gateway.agents.chat_storage_hold import (
    PaidSnapshots,
    settle_ended_storage,
    settle_storage,
)
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, VercelSnapshots, drop_snapshots
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import box_cents, chat_database, fund, open_holds, wallet_charges
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingCustomerModel,
    ChatWorkspaceModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    WalletLedgerModel,
)

POSTGRES_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
GB = 1_000_000_000
WEEK_MS = 7 * 24 * 3600 * 1000
# Large enough that a week costs many whole cents.
SIZE = 100 * GB
WEEK_CENTS = snapshot_storage_cents(SIZE, WEEK_MS)


class Images:
    """A provider that keeps images of a given size."""

    def __init__(self, size: int | None = SIZE) -> None:
        """Start with no image.

        Args:
            size: The stored bytes of each image.
        """
        self.size = size
        self.kept: set[str] = set()

    def take(self, env: Any) -> dict[str, Any]:
        """Keep an image.

        Returns:
            The image.
        """
        name = f"snap-{uuid4().hex}"
        self.kept.add(name)
        return {"id": name, "builder": "box", "size": self.size}

    def drop(self, snapshot: Any) -> None:
        """Delete an image.

        Args:
            snapshot: The image.
        """
        self.kept.discard(snapshot["id"])

    def take_cents(self) -> int:
        """Return 0, because this keeper charges nobody."""
        return 0


class ProcessEnd(BaseException):
    """The end of the backend process, which no error handler sees."""


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Give a database where ``alice`` has 10,000 cents.

    Args:
        tmp_path: The test's folder.

    Returns:
        The engine.
    """
    database = chat_database(tmp_path)
    fund(database, 10_000)
    return database


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Give an own schema in the disposable PostgreSQL database, where row locks are real.

    Yields:
        An engine whose search path is the new schema.
    """
    if not POSTGRES_URL.startswith("postgresql"):
        pytest.skip("Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.")
    schema = f"chat_storage_hold_test_{uuid4().hex}"
    admin = create_engine(POSTGRES_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = create_engine(POSTGRES_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        # The database can have the same tables in public, which the search path also shows.
        Base.metadata.create_all(database, checkfirst=False)
        with Session(database) as session:
            session.add(AgentConversationModel(id="chat-1", username="alice", title="one"))
            session.commit()
        fund(database, 10_000)
        yield database
    finally:
        database.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give one chat whose provider tells the size of each image.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    made = RepoChat(tmp_path, monkeypatch)
    made.snapshots.size = SIZE
    return made


def _age(engine: Engine, days: float) -> None:
    """Move the start of every image's storage back.

    Args:
        engine: The database.
        days: How long ago each image was made.
    """
    at = datetime.now(UTC) - timedelta(days=days)
    with Session(engine) as session:
        session.execute(update(ExecutionOperationModel).values(created_at=at))
        started = ExecutionOperationModel.dispatched_at.is_not(None)
        session.execute(update(ExecutionOperationModel).where(started).values(dispatched_at=at))
        session.commit()


def _cents(days: float, size: int = SIZE) -> int:
    """Price an image for some days, in whole cents.

    Args:
        days: How long it existed.
        size: Its bytes.

    Returns:
        The cents, rounded up as the wallet does.
    """
    return math.ceil(snapshot_storage_cents(size, int(days * WEEK_MS / 7)))


def _storage_holds(engine: Engine) -> int:
    """Count the images that the user pays for now.

    Args:
        engine: The database.

    Returns:
        The number of live storage operations.
    """
    with Session(engine) as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(ExecutionOperationModel)
                .where(
                    ExecutionOperationModel.cost_kind == "storage",
                    ExecutionOperationModel.state.in_(("reserved", "dispatched", "pending")),
                )
            )
            or 0
        )


def _storage_charges(engine: Engine) -> int:
    """Sum the wallet charges for stored images.

    Args:
        engine: The database.

    Returns:
        The cents.
    """
    with Session(engine) as session:
        rows = session.scalars(select(WalletLedgerModel).filter_by(description="Agent chat saved sandbox storage"))
        return -sum(row.delta_cents for row in rows)


def test_an_image_costs_the_time_that_it_exists(engine: Engine) -> None:
    """Check the hold of a week, the charge of the used part, and the release of the rest."""
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    image = paid.take(cast(Any, None))
    assert open_holds(engine) == 1
    assert wallet_charges(engine) == []
    _age(engine, 2)

    paid.drop(image)

    assert images.kept == set()
    assert _storage_charges(engine) == _cents(2)
    assert paid.take_cents() == _cents(2)
    assert paid.take_cents() == 0
    assert open_holds(engine) == 0


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_many_ends_of_one_image_charge_it_once(database: str, request: pytest.FixtureRequest) -> None:
    """Check two workers at once, a late retry, and the usage job after the drop."""
    engine: Engine = request.getfixturevalue(database)
    image = PaidSnapshots(engine, "alice", Images()).take(cast(Any, None))
    _age(engine, 2)
    ready = threading.Barrier(4)

    def end() -> None:
        """End the image at the same time as the other workers."""
        ready.wait()
        PaidSnapshots(engine, "alice", Images()).drop(image)

    threads = [threading.Thread(target=end) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    settle_storage(engine, image["id"], datetime.now(UTC) + timedelta(days=9))
    settle_ended_storage(engine, datetime.now(UTC) + timedelta(days=9))

    assert _storage_charges(engine) == _cents(2)
    assert open_holds(engine) == 0


def test_small_images_add_up_to_whole_cents(engine: Engine) -> None:
    """Check that ten images below one cent do not cost one cent each."""
    size = GB // 10
    each = snapshot_storage_cents(size, WEEK_MS)
    assert each < 1
    paid = PaidSnapshots(engine, "alice", Images(size))
    images = [paid.take(cast(Any, None)) for _ in range(10)]
    _age(engine, 7)
    for image in images:
        paid.drop(image)

    total = math.ceil(each * 10)
    assert total < 10
    assert _storage_charges(engine) == total
    assert paid.take_cents() == total


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_an_expired_image_is_charged_to_its_end_and_not_longer(database: str, request: pytest.FixtureRequest) -> None:
    """Check that the usage job ends the charge at seven days for a chat that never opens again."""
    engine: Engine = request.getfixturevalue(database)
    PaidSnapshots(engine, "alice", Images()).take(cast(Any, None))
    _name_all(engine)
    _age(engine, 6.9)
    assert settle_ended_storage(engine) == 0
    _age(engine, 30)

    assert settle_ended_storage(engine) == 1
    assert settle_ended_storage(engine) == 0

    assert _storage_charges(engine) == _cents(7)
    assert open_holds(engine) == 0


def _name_all(engine: Engine) -> None:
    """Give every image to a saved workspace, as the runner does.

    Args:
        engine: The database.
    """
    with Session(engine) as session:
        for number, key in enumerate(session.scalars(select(ExecutionOperationModel.operation_key)).all()):
            session.add(
                ChatWorkspaceModel(
                    id=f"ws-{number}",
                    conversation_id="chat-1",
                    repository=f"acme/{number}",
                    ref="dev",
                    commit="c" * 40,
                    snapshot={"id": key, "builder": "box"},
                )
            )
        session.commit()


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_an_image_that_no_chat_names_is_not_paid_until_its_end(database: str, request: pytest.FixtureRequest) -> None:
    """Check a process that stopped before the chat kept the image: the charge ends at the next job."""
    engine: Engine = request.getfixturevalue(database)
    PaidSnapshots(engine, "alice", Images()).take(cast(Any, None))
    assert settle_ended_storage(engine) == 0

    _age(engine, 0.01)
    assert settle_ended_storage(engine) == 1

    assert _storage_charges(engine) == _cents(0.01)
    assert open_holds(engine) == 0


def test_a_process_lost_before_the_storage_starts_gives_the_hold_back(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a hold that never started costs nothing and does not stay."""

    def die(*_args: Any, **_kwargs: Any) -> None:
        """End like the process.

        Raises:
            ProcessEnd: Always.
        """
        raise ProcessEnd

    with monkeypatch.context() as patch:
        patch.setattr(BudgetService, "mark_dispatched", die)
        with pytest.raises(ProcessEnd):
            PaidSnapshots(engine, "alice", Images()).take(cast(Any, None))
    _age(engine, 1)

    assert settle_ended_storage(engine) == 1
    assert open_holds(engine) == 0
    assert wallet_charges(engine) == []


@pytest.mark.parametrize("answer", ["no credit", "too little credit", "no wallet", "no database", "no start"])
def test_an_image_that_nobody_pays_is_deleted(engine: Engine, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """Check that the balance never moves, that no hold stays, and that a deleted account gets no new wallet."""
    if answer in ("no credit", "too little credit"):
        fund(engine, 0 if answer == "no credit" else int(WEEK_CENTS) - 1)
    if answer == "no wallet":
        with Session(engine) as session:
            session.delete(session.get(BillingCustomerModel, "alice"))
            session.commit()
    if answer in ("no database", "no start"):

        def fail(*_args: Any, **_kwargs: Any) -> None:
            """Fail like a database that is gone.

            Raises:
                ConnectionError: Always.
            """
            raise ConnectionError("no database")

        monkeypatch.setattr(BudgetService, "reserve" if answer == "no database" else "mark_dispatched", fail)
    images = Images()

    with pytest.raises(BoxHoldError, match="did not pay"):
        PaidSnapshots(engine, "alice", images).take(cast(Any, None))

    assert images.kept == set()
    assert open_holds(engine) == 0
    assert wallet_charges(engine) == []
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(BillingCustomerModel)) == (answer != "no wallet")
        if answer == "no wallet":
            assert session.scalars(select(ExecutionBudgetModel)).all() == []


@pytest.mark.parametrize("size", [0, None])
def test_an_image_with_no_known_size_costs_nothing(engine: Engine, size: int | None) -> None:
    """Check that no price is invented."""
    paid = PaidSnapshots(engine, "alice", Images(size))
    paid.drop(paid.take(cast(Any, None)))

    assert open_holds(engine) == 0
    assert paid.take_cents() == 0


def test_a_balance_that_fell_below_the_hold_goes_no_lower_and_the_next_image_works(engine: Engine) -> None:
    """Check the end of the hold without a charge, and a new budget in the same month."""
    paid = PaidSnapshots(engine, "alice", Images())
    image = paid.take(cast(Any, None))
    _age(engine, 7)
    fund(engine, 0)

    paid.drop(image)

    assert wallet_charges(engine) == []
    assert open_holds(engine) == 0
    fund(engine, 10_000)
    second = paid.take(cast(Any, None))
    _age(engine, 1)
    paid.drop(second)
    assert _storage_charges(engine) == _cents(1)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ExecutionBudgetModel)) == 2


def test_a_wallet_outage_at_the_end_is_settled_by_the_job(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the delete works without the wallet, and that the charge comes once and later."""
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    image = paid.take(cast(Any, None))
    _age(engine, 1)

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail like a database that is gone.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    with monkeypatch.context() as patch:
        patch.setattr(BudgetService, "settle", fail)
        paid.drop(image)
        assert settle_ended_storage(engine) == 0
    assert images.kept == set()

    assert settle_ended_storage(engine) == 1
    assert _storage_charges(engine) == _cents(1)


def test_a_deleted_chats_images_stop_costing(engine: Engine) -> None:
    """Check the path that a chat delete and a transfer use."""
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    made = [paid.take(cast(Any, None)) for _ in range(2)]
    _age(engine, 1)

    thread = drop_snapshots(made, PaidSnapshots(engine, "alice", images))
    assert thread is not None
    thread.join()

    assert images.kept == set()
    assert open_holds(engine) == 0
    assert _storage_charges(engine) == _cents(2)


def test_the_provider_tells_the_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the stored size of a real snapshot reaches the charge."""
    env = VercelEnvironment.__new__(VercelEnvironment)

    async def snapshot(*, run_deadline: datetime) -> BuiltSnapshot:
        """Make a snapshot.

        Args:
            run_deadline: When it may go.

        Returns:
            The snapshot.
        """
        return BuiltSnapshot("snap-1", "builder", size_bytes=SIZE)

    monkeypatch.setattr(env, "snapshot", snapshot, raising=False)
    assert VercelSnapshots().take(env) == {"id": "snap-1", "builder": "builder", "size": SIZE}


def test_the_images_of_a_real_chat_are_paid_by_its_owner(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the runner table gives each web runner the wallet of the chat's owner."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(chat_storage_hold, "VercelSnapshots", Images)
    runner: Any = attachment_sandbox.chat_runner(chat.engine, "alice", "chat-paid")
    try:
        runner._snapshots.take(None)
    finally:
        attachment_sandbox.stop_chat_runner("chat-paid", "alice")
    with Session(chat.engine) as session:
        assert session.scalars(select(ExecutionBudgetModel.username)).all() == ["alice"]


def test_a_chat_pays_one_image_at_a_time_and_shows_its_cost(chat: RepoChat) -> None:
    """Check that a new image ends the charge of the old one, and that the chat's cost has it."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    assert _storage_holds(chat.engine) == 1
    chat.runner.take_charge_cents()
    _age(chat.engine, 1)

    chat.run("true")
    chat.advance(IDLE_CLOSE_SECONDS)

    assert _storage_holds(chat.engine) == 1
    assert _storage_charges(chat.engine) == _cents(1)
    assert chat.runner.take_charge_cents() == _cents(1) + box_cents(IDLE_CLOSE_SECONDS)


@pytest.mark.parametrize("end", ["no image", "lost box"])
def test_an_image_with_older_files_is_deleted(chat: RepoChat, end: str) -> None:
    """Check that the user does not pay for an image that no return can use."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    chat.run("echo y > repo/new.txt")
    if end == "no image":
        chat.snapshots.fails = True
        chat.advance(IDLE_CLOSE_SECONDS)
    else:
        chat.boxes[-1].lost = True
    assert "y\n" in chat.run("cat repo/new.txt")

    assert _storage_holds(chat.engine) == 0
    assert chat.boxes[-1].image is None


KINDS = ("repository", "no repository", "no storage", "setup")


@pytest.mark.parametrize("wallet", ["pays", "cannot pay the image"])
@pytest.mark.parametrize("back", ["image", "image gone", "other process"])
@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_of_chat_closes_saves_returns_and_pays(chat: RepoChat, kind: str, back: str, wallet: str) -> None:
    """Check idle time, saved files, the image, the note and the exact charge for each kind of web chat.

    The runner does not know whose model key a turn uses, so a managed and an own-key chat are the same rows.
    """
    saves = kind in ("repository", "no repository")
    pays = wallet == "pays"
    if not pays:
        # Enough for the box, but not for a week of a large image.
        fund(chat.engine, int(WEEK_CENTS) - 1)

    def select_kind() -> None:
        """Start the turn as the chat's kind does."""
        if kind == "setup":
            chat.runner.set_repo(None, None)
        elif kind == "repository":
            chat.select("dev")
        else:
            chat.runner.set_workspace(None)

    chat.runner = chat.open_runner(storage=kind != "no storage")
    select_kind()
    path = "repo/made.txt" if kind == "repository" else "made.txt"
    chat.run(f"echo kept > {path}")
    idle = IDLE_CLOSE_SECONDS if saves else attachment_sandbox.PLAIN_IDLE_CLOSE_SECONDS
    chat.advance(idle - 1)
    assert len(chat.open_boxes) == 1
    chat.advance(1)

    assert chat.open_boxes == []
    assert sum(chat.charges) == box_cents(idle)
    assert _storage_holds(chat.engine) == (saves and pays)
    images = list(chat.snapshots.root.glob("snap-*"))
    assert len(images) == (saves and pays)

    _age(chat.engine, 1)
    if back == "image gone":
        for image in images:
            chat.snapshots.drop({"id": image.name})
    if back == "other process":
        chat.runner.shutdown()
        chat.runner = chat.open_runner(storage=kind != "no storage")
        select_kind()
    result = chat.run(f"cat {path}")

    assert ("kept" in result) == saves
    assert (chat.boxes[-1].image is not None) == (saves and pays and back != "image gone")
    told = "could not pay for the storage" in result
    assert told == (saves and not pays and back != "other process")
    # A gone image ends its charge at the return; a good one is paid until the next image replaces it.
    ended = saves and pays and back == "image gone"
    assert _storage_charges(chat.engine) == (_cents(1) if ended else 0)
    assert _storage_holds(chat.engine) == (saves and pays and not ended)
    chat.runner.shutdown()
    with Session(chat.engine) as session:
        customer = session.get(BillingCustomerModel, "alice")
        assert customer is not None
        assert customer.balance_cents >= 0


def test_the_mac_app_keeps_no_image(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Check that a local chat has no sandbox, no hold and no charge."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "mac"))
    runner = attachment_sandbox.chat_runner(chat.engine, "alice", "chat-mac")
    try:
        assert not isinstance(runner, attachment_sandbox.SandboxCommandRunner)
        assert attachment_sandbox.charge_chat_sandbox(runner) == 0
    finally:
        attachment_sandbox.stop_chat_runner("chat-mac", "alice")
    assert open_holds(chat.engine) == 0


def test_the_price_is_the_providers_price_with_the_sandbox_rule() -> None:
    """Check one gigabyte-month at the published price against the rule for sandbox time."""
    month_ms = 730 * 3600 * 1000
    policy = chat_storage_hold.ChargePolicy("sandbox")
    assert snapshot_storage_cents(GB, month_ms) == policy.convert(Decimal("0.08")).total
