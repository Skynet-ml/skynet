"""Tests for the charge of the images that closed chat sandboxes leave (SKY-1403)."""

from __future__ import annotations

import math
import shutil
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from vercel.sandbox import SandboxApiError

from core.billing.budgets import BudgetService
from core.billing.vercel_usage import snapshot_storage_cents
from core.config import app_env, settings
from core.sandbox.providers.vercel import VercelEnvironment
from core.sandbox.snapshots import BuiltSnapshot
from core.service_gateway.agents import attachment_sandbox, chat_storage_hold, chat_workspace
from core.service_gateway.agents.chat_box_hold import HOLD_SECONDS, BoxHoldError, BoxUnpaidError
from core.service_gateway.agents.chat_storage_hold import (
    PaidSnapshots,
    settle_ended_storage,
    settle_storage,
)
from core.service_gateway.agents.chat_workspace import (
    IDLE_CLOSE_SECONDS,
    VercelSnapshots,
    WorkspaceStore,
    drop_snapshots,
)
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import (
    box_cents,
    chat_database,
    fund,
    no_thread,
    open_holds,
    wait_for_deletes,
    wallet_charges,
)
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
        self.down = False

    def take(self, env: Any, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Keep an image.

        Args:
            env: The box.
            stopped: Hears that the box is stopped.

        Returns:
            The image.
        """
        name = f"snap-{uuid4().hex}"
        self.kept.add(name)
        stopped()
        return {"id": name, "builder": "box", "size": self.size}

    def drop(self, snapshot: Any) -> bool:
        """Delete an image.

        Args:
            snapshot: The image.

        Returns:
            Whether the image is gone; nobody pays here.
        """
        if self.down:
            return False
        self.kept.discard(snapshot["id"])
        return True

    def take_cents(self) -> int:
        """Return 0, because this keeper charges nobody."""
        return 0


class ProcessEnd(BaseException):
    """The end of the backend process, which no error handler sees."""


@pytest.fixture(autouse=True)
def provider(monkeypatch: pytest.MonkeyPatch) -> Images:
    """Replace the default provider, so no test calls the real one.

    Args:
        monkeypatch: Replaces it.

    Returns:
        The provider that a job without a keeper uses.
    """
    images = Images()
    monkeypatch.setattr(chat_storage_hold, "VercelSnapshots", lambda: images)
    return images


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


def _end_images(engine: Engine, days: float) -> None:
    """Move the time when each useless image became useless back.

    Args:
        engine: The database.
        days: How long ago that was.
    """
    ended = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    with Session(engine) as session:
        for row in session.scalars(select(ChatWorkspaceModel)):
            if row.snapshot and "ended" in row.snapshot:
                row.snapshot = {**row.snapshot, "ended": ended}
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
    keepers = [PaidSnapshots(engine, "alice", Images()) for _ in range(4)]

    def end(keeper: PaidSnapshots) -> None:
        """End the image at the same time as the other workers.

        Args:
            keeper: The worker's keeper.
        """
        ready.wait()
        keeper.drop(image)

    threads = [threading.Thread(target=end, args=(keeper,)) for keeper in keepers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(keeper.take_cents() for keeper in keepers) == [0, 0, 0, _cents(2)]
    assert settle_storage(engine, image["id"], datetime.now(UTC) + timedelta(days=9)) == 0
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
    paid.drop(images[0])
    # The wallet rounds the month's sum up, so the first image takes a cent at once.
    assert _storage_charges(engine) == 1
    paid.drop(images[1])
    assert _storage_charges(engine) == math.ceil(each * 2) == 1
    for image in images[2:]:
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
    outage = answer in ("no database", "no start")
    if outage:
        monkeypatch.setattr(BudgetService, "reserve" if answer == "no database" else "mark_dispatched", _fail)
    images = Images()

    with pytest.raises(BoxHoldError, match="did not answer" if outage else "cannot pay") as refused:
        PaidSnapshots(engine, "alice", images).take(cast(Any, None))
    assert isinstance(refused.value, BoxUnpaidError) != outage

    assert images.kept == set()
    assert open_holds(engine) == 0
    assert wallet_charges(engine) == []
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(BillingCustomerModel)) == (answer != "no wallet")
        if answer == "no wallet":
            assert session.scalars(select(ExecutionBudgetModel)).all() == []


@pytest.mark.parametrize("answer", ["no credit", "no database"])
def test_the_agent_hears_why_there_is_no_image(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """Check that a database failure is not told as an empty wallet, and that the files are here in both cases."""
    chat.run("echo x > repo/new.txt")
    if answer == "no credit":
        fund(chat.engine, int(WEEK_CENTS) - 1)
    with monkeypatch.context() as patch:
        if answer == "no database":
            patch.setattr(PaidSnapshots, "_hold", _fail)
        chat.advance(IDLE_CLOSE_SECONDS)

    result = chat.run("cat repo/new.txt")

    assert "x\n" in result
    assert ("wallet" in result) == (answer == "no credit")
    assert "installed outside the workspace folder are not" in result


@pytest.mark.parametrize("end", ["image kept", "hold refused", "answer lost"])
def test_the_wait_for_the_last_count_costs_no_box_time(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """The provider stopped the box before that wait, so the user pays the box only until the stop."""
    chat.run("true")
    keeper, take = chat.snapshots, chat.snapshots.take

    def lose(env: Any, stopped: Callable[[], None] = lambda: None) -> None:
        """Lose the answer of an image that the provider made, as the Vercel keeper reports it.

        Args:
            env: The box.
            stopped: Hears that the box is stopped.

        Raises:
            TimeoutError: Always.
        """
        image = take(env, stopped)
        chat_workspace.read_receipt(env)
        keeper.drop(image)
        raise TimeoutError

    if end == "answer lost":
        monkeypatch.setattr(keeper, "take", lose)
    if end == "hold refused":
        monkeypatch.setattr(PaidSnapshots, "_hold", _fail)

    def wait() -> None:
        """Let the provider take its time for the count."""
        chat.now += 60

    chat.boxes[-1].on_stop = wait
    began = chat.runner._box_started
    ended = chat.now + IDLE_CLOSE_SECONDS
    chat.advance(IDLE_CLOSE_SECONDS)
    chat.runner.take_charge_cents()

    assert chat.boxes[-1].receipt
    assert sum(chat.charges) == box_cents(ended - began)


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

    with monkeypatch.context() as patch:
        patch.setattr(BudgetService, "settle", _fail)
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
    told: list[bool] = []
    image = VercelSnapshots().take(env, lambda: told.append(True))
    assert image == {"id": "snap-1", "builder": "builder", "size": SIZE}
    assert told == [True]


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


def _kept(chat: RepoChat) -> int:
    """Count the images that the provider stores.

    Args:
        chat: The chat.

    Returns:
        The number.
    """
    return len(list(chat.snapshots.root.glob("snap-*")))


def _fail(*_args: Any, **_kwargs: Any) -> None:
    """Fail like a database that is gone.

    Raises:
        ConnectionError: Always.
    """
    raise ConnectionError("no database")


def _dead_drop(*_args: Any, **_kwargs: Any) -> bool:
    """Do nothing, as a process that ended just before the delete.

    Returns:
        False, because the charge goes on.
    """
    return False


STALE_ENDS = (
    "the box is lost before the idle close",
    "a command finds the lost box",
    "the backend stops",
    "the backend dies before the delete",
    "the wallet is gone at the delete",
    "another process returns first",
    "the wallet runs out during a command",
    "no new image",
    "the workspace changes",
    "the older files come back",
    "the older files come back in another process",
)


@pytest.mark.parametrize("end", STALE_ENDS)
def test_an_image_costs_nothing_after_newer_files_are_saved(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """Check every way on from newer saved files: the old image goes, and its charge ends at their save.

    No row runs a command before the checks except where the row says so, because a return deletes the image too.
    """
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    assert (_storage_holds(chat.engine), _kept(chat)) == (1, 1)
    _age(chat.engine, 1)

    if end == "the wallet runs out during a command":
        # The image's week stays held, and the rest pays one interval of the box.
        fund(chat.engine, math.ceil(WEEK_CENTS) + 7)
        chat.runner.exec_command(
            "echo y > repo/new.txt; while [ -d repo ] && [ ! -e go ]; do sleep 0.02; done", None, 250, variables=True
        )
        chat.advance(HOLD_SECONDS)
        assert chat.open_boxes == []
        (chat.boxes[-1].root / "go").touch()
    else:
        with monkeypatch.context() as patch:
            if end == "the backend dies before the delete" or "another process" in end:
                patch.setattr(PaidSnapshots, "drop", _dead_drop)
            if end == "the wallet is gone at the delete":
                patch.setattr(BudgetService, "settle", _fail)
            chat.run("echo y > repo/new.txt")
            if "older files" in end:
                chat.run("echo x > repo/new.txt")
    if end == "the box is lost before the idle close":
        chat.boxes[-1].lost = True
        chat.advance(IDLE_CLOSE_SECONDS)
    elif end == "a command finds the lost box":
        chat.boxes[-1].lost = True
        chat.run("true")
    elif end == "the backend stops":
        chat.runner.shutdown()
    elif "another process" in end:
        _age(chat.engine, 3)
        _end_images(chat.engine, 2)
        chat.runner = chat.open_runner()
        chat.select("dev")
        chat.run("true")
        # The charge of the old image ended, so nobody may use it for free.
        assert chat.boxes[-1].image is None
    elif end == "no new image":
        chat.snapshots.fails = True
        chat.advance(IDLE_CLOSE_SECONDS)
    elif end == "the workspace changes":
        chat.runner.set_workspace(None)
        chat.run("true")
    elif end in ("the backend dies before the delete", "the wallet is gone at the delete"):
        # Days later the charge still ends at the save.
        assert settle_ended_storage(chat.engine, datetime.now(UTC) + timedelta(days=3), chat.snapshots) == 1

    assert _storage_holds(chat.engine) == 0
    assert _kept(chat) == 0
    assert _storage_charges(chat.engine) == _cents(1)
    assert settle_ended_storage(chat.engine, datetime.now(UTC) + timedelta(days=3), chat.snapshots) == 0
    assert _storage_charges(chat.engine) == _cents(1)

    chat.snapshots.fails = False
    fund(chat.engine, 10_000)
    chat.runner.shutdown()
    chat.runner = chat.open_runner()
    chat.select("dev")
    assert ("x\n" if "older files" in end else "y\n") in chat.run("cat repo/new.txt")
    assert chat.boxes[-1].image is None


@pytest.mark.parametrize(
    "step", ["a command ends", "the box is idle", "the wallet is empty", "the workspace changes", "no image opens"]
)
def test_no_step_waits_for_the_delete_of_an_image(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    """Check that each step ends while the provider still deletes, and that the cost shows once after that."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    if step != "no image opens":
        chat.run("true")
    _age(chat.engine, 1)
    go, late, ids = threading.Event(), [], []
    delete = chat.snapshots.drop

    def drop(snapshot: Mapping[str, Any]) -> bool:
        """Delete an image only after the step ended.

        Args:
            snapshot: The image.

        Returns:
            What the provider returns.
        """
        ids.append(snapshot["id"])
        if not go.wait(10):
            late.append(snapshot["id"])
        return delete(snapshot)

    monkeypatch.setattr(chat.snapshots, "drop", drop)
    run, now = partial(chat.runner.exec_command, variables=True), chat.boxes[-1].root
    steps: dict[str, Callable[[], object]] = {
        "a command ends": lambda: run("echo y > repo/new.txt"),
        "the box is idle": lambda: chat.advance(IDLE_CLOSE_SECONDS, wait=False),
        "the wallet is empty": lambda: chat.advance(HOLD_SECONDS, wait=False),
        "the workspace changes": lambda: run("true"),
        "no image opens": lambda: run("true"),
    }
    if step == "no image opens":
        shutil.rmtree(chat.snapshots.root / "snap-1")
    elif step == "the wallet is empty":
        # The old image's week stays held, and the box gets no second interval.
        fund(chat.engine, math.ceil(WEEK_CENTS) + 7)
        run("echo y > repo/new.txt; while [ -d repo ] && [ ! -e go ]; do sleep 0.02; done", None, 250)
    elif step != "a command ends":
        (now / "repo/new.txt").write_text("y\n")
        # The close keeps no new image, so only its save can delete the old one.
        chat.snapshots.fails = True
    if step == "the workspace changes":
        chat.runner.set_workspace(None)

    steps[step]()

    assert late == []
    assert not go.is_set()
    paid: Any = chat.runner._snapshots
    assert paid.take_cents() == 0
    if step == "a command ends":
        assert "y\n" in run("cat repo/new.txt; echo z > repo/new.txt")
    (now / "go").touch()
    go.set()
    wait_for_deletes()
    assert (late, ids) == ([], ["snap-1"])
    assert (_storage_holds(chat.engine), _kept(chat)) == (0, 0)
    assert _storage_charges(chat.engine) == _cents(1)
    assert (paid.take_cents(), paid.take_cents()) == (_cents(1), 0)


@pytest.mark.parametrize("restart", [False, True])
def test_an_image_that_the_chat_could_not_forget_shows_its_cost_once(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    """Check that the next save deletes the image again without a second cost, also in another backend process."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    _age(chat.engine, 1)
    with monkeypatch.context() as patch:
        patch.setattr(WorkspaceStore, "forget_image", _fail)
        chat.run("echo y > repo/new.txt")
    keepers: list[Any] = [chat.runner._snapshots]
    if restart:
        chat.runner.shutdown()
        chat.runner = chat.open_runner()
        chat.select("dev")
        keepers.append(chat.runner._snapshots)
    chat.run("echo z > repo/new.txt")

    assert chat.snapshots.events == ["take", "drop snap-1", "drop snap-1"]
    assert sum(keeper.take_cents() for keeper in keepers) == _storage_charges(chat.engine) == _cents(1)
    chat.run("echo last > repo/new.txt")
    assert len(chat.snapshots.events) == 3


@pytest.mark.parametrize("size", [SIZE, 0])
@pytest.mark.parametrize("step", ["a command ends", "the box is idle", "the image does not open"])
def test_a_delete_that_cannot_start_changes_no_step(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, step: str, size: int
) -> None:
    """Check that the step works as usual and calls the delete itself; the fake provider needs no thread.

    Args:
        chat: The chat.
        monkeypatch: Pytest monkeypatch fixture.
        step: What makes the image useless.
        size: The image's bytes; one with no known size has no hold, so the usage job never sees it.
    """
    chat.snapshots.size = size
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    if step == "the box is idle":
        chat.run("true")
        (chat.boxes[-1].root / "repo/new.txt").write_text("y\n")
        # The close keeps no new image, so only its save can end the old one.
        chat.snapshots.fails = True
    elif step == "the image does not open":
        shutil.rmtree(chat.snapshots.root / "snap-1")
    failed = no_thread(monkeypatch, "chat-snapshot-delete")

    if step == "the box is idle":
        chat.advance(IDLE_CLOSE_SECONDS)
        assert chat.open_boxes == []
    elif step == "a command ends":
        assert "Error" not in chat.run("echo y > repo/new.txt")
    else:
        assert "x\n" in chat.run("cat repo/new.txt")

    assert failed
    assert "drop snap-1" in chat.snapshots.events
    assert (_storage_holds(chat.engine), _kept(chat)) == (0, 0)


@pytest.mark.parametrize("size", [SIZE, None])
@pytest.mark.parametrize("owner", ["a deleted account", "a deleted or moved chat"])
def test_a_delete_that_nothing_repeats_runs_without_a_thread(
    engine: Engine, provider: Images, monkeypatch: pytest.MonkeyPatch, owner: str, size: int | None
) -> None:
    """Check that the caller deletes the images when the delete thread cannot start; the fake provider needs none.

    Args:
        engine: The database.
        provider: The provider that a delete without a keeper uses.
        monkeypatch: Pytest monkeypatch fixture.
        owner: Who had the images; an account delete released their holds before.
        size: The bytes of each image.
    """
    provider.size = size
    monkeypatch.setattr(chat_workspace, "VercelSnapshots", lambda: provider)
    paid = PaidSnapshots(engine, "alice", provider)
    made = [paid.take(cast(Any, None)) for _ in range(2)]
    failed = no_thread(monkeypatch, "chat-snapshot-delete")

    assert drop_snapshots(made, None if owner == "a deleted account" else paid) is None

    assert failed
    assert provider.kept == set()


@pytest.mark.parametrize("lost", ["every read after the charge", "the answer of the charge"])
def test_the_shown_cost_is_the_charge_when_the_database_goes_away(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """Check that a charge which reached the wallet shows once, and that a retry adds nothing."""
    paid = PaidSnapshots(engine, "alice", Images())
    image = paid.take(cast(Any, None))
    _age(engine, 1)
    settle, calls = BudgetService.settle, []

    def charge(service: BudgetService, *args: Any, **kwargs: Any) -> Any:
        """Charge the wallet, then lose the database.

        Args:
            service: The wallet's budgets.
            *args: The operation and its owner.
            **kwargs: The charge.

        Returns:
            What the wallet answers.

        Raises:
            ConnectionError: When the answer of the first charge is lost.
        """
        answer = settle(service, *args, **kwargs)
        calls.append(kwargs)
        if lost == "every read after the charge":
            patch.setattr(chat_storage_hold, "Session", _fail)
        elif len(calls) == 1:
            raise ConnectionError("no answer")
        return answer

    with monkeypatch.context() as patch:
        patch.setattr(BudgetService, "settle", charge)
        paid.drop(image)
    assert calls
    paid.drop(image)

    assert _storage_charges(engine) == _cents(1)
    assert (paid.take_cents(), paid.take_cents()) == (_cents(1), 0)


def test_the_job_leaves_a_newer_image_that_the_chat_took_during_the_delete(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a chat that closes while the job deletes its old image returns from the new one."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    with monkeypatch.context() as patch:
        patch.setattr(PaidSnapshots, "drop", _dead_drop)
        chat.run("echo y > repo/new.txt")

    class Late(Images):
        """A provider that is so slow that the chat closes first."""

        def drop(self, snapshot: Any) -> bool:
            """Close the chat, then delete the old image.

            Args:
                snapshot: The old image.

            Returns:
                What the provider returns.
            """
            chat.advance(IDLE_CLOSE_SECONDS)
            return chat.snapshots.drop(snapshot)

    assert settle_ended_storage(chat.engine, keeper=Late()) == 1

    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "y\n" in chat.run("cat repo/new.txt")
    assert chat.boxes[-1].image is not None


@pytest.mark.parametrize("opens", [True, False])
def test_an_image_of_an_older_commit_costs_nothing(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, opens: bool
) -> None:
    """Check a chat with no edit, whose return takes the branch's newest commit and not the image.

    Args:
        chat: The chat.
        monkeypatch: Pytest monkeypatch fixture.
        opens: Whether the new sandbox opens; the usage job ends the charge when it does not.
    """
    chat.run("true")
    chat.advance(IDLE_CLOSE_SECONDS)
    assert (_storage_holds(chat.engine), _kept(chat)) == (1, 1)
    _age(chat.engine, 1)
    chat.commit = chat.move_branch("forward")
    chat.select("dev")

    if opens:
        chat.run("true")
        assert chat.boxes[-1].image is None
    else:
        monkeypatch.setattr(attachment_sandbox.SandboxCommandRunner, "_fill_box", _fail)
        with suppress(ConnectionError):
            chat.run("true")
        assert settle_ended_storage(chat.engine, datetime.now(UTC) + timedelta(days=3), chat.snapshots) == 1

    assert (_storage_holds(chat.engine), _kept(chat)) == (0, 0)
    assert _storage_charges(chat.engine) == _cents(1)


@pytest.mark.parametrize("end", ["lost box", "backend stops", "no new image"])
def test_an_image_that_a_return_can_use_stays_paid(chat: RepoChat, end: str) -> None:
    """Check that a sandbox that changed no file ends without the end of its image."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    chat.run("cat repo/new.txt")
    if end == "backend stops":
        chat.runner.shutdown()
    else:
        chat.boxes[-1].lost = end == "lost box"
        chat.snapshots.fails = end == "no new image"
        chat.advance(IDLE_CLOSE_SECONDS)
    _age(chat.engine, 1)

    assert settle_ended_storage(chat.engine, keeper=chat.snapshots) == 0
    assert (_storage_holds(chat.engine), _kept(chat)) == (1, 1)
    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "x\n" in chat.run("cat repo/new.txt")
    assert chat.boxes[-1].image is not None


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_the_job_deletes_a_useless_image_and_charges_to_its_last_use(
    database: str, request: pytest.FixtureRequest
) -> None:
    """Check two workers at once, on an image whose process ended between the save and the delete."""
    engine: Engine = request.getfixturevalue(database)
    images = Images()
    useless = PaidSnapshots(engine, "alice", images).take(cast(Any, None))
    good = PaidSnapshots(engine, "alice", images).take(cast(Any, None))
    _name_all(engine)
    _age(engine, 3)
    ended = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with Session(engine) as session:
        for row in session.scalars(select(ChatWorkspaceModel)):
            if row.snapshot and row.snapshot["id"] == useless["id"]:
                row.snapshot = {**row.snapshot, "ended": ended}
        session.commit()
    ready = threading.Barrier(2)

    def work() -> None:
        """Run the job at the same time as the other worker."""
        ready.wait()
        settle_ended_storage(engine, keeper=images)

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert images.kept == {good["id"]}
    assert _storage_charges(engine) == _cents(1)
    assert open_holds(engine) == 1
    with Session(engine) as session:
        named = [row.snapshot["id"] for row in session.scalars(select(ChatWorkspaceModel)) if row.snapshot]
    assert named == [good["id"]]


@pytest.mark.parametrize("end", ["lost box", "backend stops", "no new image"])
def test_an_expired_image_is_deleted_although_a_late_box_used_it(chat: RepoChat, end: str) -> None:
    """Check that the provider, whose expiry starts again at each new box, keeps no image that nobody pays for."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    _age(chat.engine, 6)
    chat.run("cat repo/new.txt")
    assert chat.boxes[-1].image is not None
    if end == "backend stops":
        chat.runner.shutdown()
    else:
        chat.boxes[-1].lost = end == "lost box"
        chat.snapshots.fails = end == "no new image"
        chat.advance(IDLE_CLOSE_SECONDS)
    _age(chat.engine, 8)

    assert settle_ended_storage(chat.engine, keeper=chat.snapshots) == 1

    assert (_storage_holds(chat.engine), _kept(chat)) == (0, 0)
    assert _storage_charges(chat.engine) == _cents(7)
    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "x\n" in chat.run("cat repo/new.txt")


@pytest.mark.parametrize("moment", ["before the box starts", "while the box runs"])
def test_a_chat_that_uses_an_image_during_its_cleanup_keeps_its_files(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """Check a return that read the image's name just before the delete, and a box that started from it."""
    chat.run("echo x > repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)
    _age(chat.engine, 8)
    claim = WorkspaceStore.claim

    def claim_then_clean(store: WorkspaceStore, *args: Any) -> Any:
        """Run the job between the claim and the start of the box.

        Args:
            store: The chat's store.
            *args: The choice and the box.

        Returns:
            The saved state, which names the deleted image.
        """
        saved = claim(store, *args)
        assert settle_ended_storage(chat.engine, keeper=chat.snapshots) == 1
        return saved

    with monkeypatch.context() as patch:
        if moment == "before the box starts":
            patch.setattr(WorkspaceStore, "claim", claim_then_clean)
        assert "x\n" in chat.run("cat repo/new.txt")
    if moment == "while the box runs":
        assert settle_ended_storage(chat.engine, keeper=chat.snapshots) == 1
    wait_for_deletes()
    assert _kept(chat) == 0
    chat.run("echo y >> repo/new.txt")
    chat.advance(IDLE_CLOSE_SECONDS)

    assert (_storage_holds(chat.engine), _kept(chat)) == (1, 1)
    assert _storage_charges(chat.engine) == _cents(7)
    assert "x\ny\n" in chat.run("cat repo/new.txt")
    assert chat.boxes[-1].image is not None


@pytest.mark.parametrize("database", ["engine", "postgres"])
@pytest.mark.parametrize(
    ("named", "days", "charged"), [(True, 8, 7), (False, 8, 7), (False, 1, 1)], ids=["expired", "unnamed", "replaced"]
)
def test_a_failed_delete_keeps_the_charge_open_until_a_later_one_works(
    database: str, named: bool, days: int, charged: int, request: pytest.FixtureRequest
) -> None:
    """Check that no failed delete ends the billing record, and that the retry charges once."""
    engine: Engine = request.getfixturevalue(database)
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    image = paid.take(cast(Any, None))
    if named:
        _name_all(engine)
    _age(engine, days)
    images.down = True

    if not named:
        assert not paid.drop(image)
    assert settle_ended_storage(engine, keeper=images) == 0
    assert (images.kept, open_holds(engine), _storage_charges(engine)) == ({image["id"]}, 1, 0)
    with Session(engine) as session:
        assert all("ended" in (row.snapshot or {}) for row in session.scalars(select(ChatWorkspaceModel)))

    images.down = False
    assert settle_ended_storage(engine, keeper=images) == 1
    assert settle_ended_storage(engine, keeper=images) == 0
    assert (images.kept, open_holds(engine), _storage_charges(engine)) == (set(), 0, _cents(charged))


def test_a_delete_that_never_works_ends_with_the_providers_own_expiry(engine: Engine) -> None:
    """Check that such an image does not hold the user's funds, or the job's page, forever."""
    images = Images()
    PaidSnapshots(engine, "alice", images).take(cast(Any, None))
    _name_all(engine)
    images.down = True
    _age(engine, 13)
    assert settle_ended_storage(engine, keeper=images) == 0
    _age(engine, 15)

    assert settle_ended_storage(engine, keeper=images) == 1

    assert (open_holds(engine), _storage_charges(engine)) == (0, _cents(7))


@pytest.mark.parametrize("database", ["engine", "postgres"])
@pytest.mark.parametrize("retry", ["the job", "the same call"])
def test_the_time_after_a_failed_delete_costs_nothing(
    database: str, retry: str, request: pytest.FixtureRequest
) -> None:
    """Check that the first end of an image stays its end, also when the retry knows only its own time."""
    engine: Engine = request.getfixturevalue(database)
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    image = paid.take(cast(Any, None))
    _age(engine, 3)
    images.down = True
    assert not paid.drop({**image, "ended": (datetime.now(UTC) - timedelta(days=2)).isoformat()})

    images.down = False
    if retry == "the job":
        assert settle_ended_storage(engine, keeper=images) == 1
    else:
        assert paid.drop(image)

    assert (images.kept, open_holds(engine), _storage_charges(engine)) == (set(), 0, _cents(1))


def test_the_time_after_a_lost_settle_costs_nothing(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a wallet that fails after a good delete does not move the end of the image."""
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    image = paid.take(cast(Any, None))
    _age(engine, 3)
    with monkeypatch.context() as broken:
        broken.setattr(BudgetService, "settle", _fail)
        assert not paid.drop({**image, "ended": (datetime.now(UTC) - timedelta(days=2)).isoformat()})

    assert settle_ended_storage(engine, keeper=images) == 1

    assert (open_holds(engine), _storage_charges(engine)) == (0, _cents(1))


@pytest.mark.parametrize("database", ["engine", "postgres"])
def test_a_page_of_images_that_never_delete_does_not_block_a_newer_one(
    database: str, request: pytest.FixtureRequest
) -> None:
    """Check that the job deletes an image that it did not try before it repeats the failed deletes."""
    engine: Engine = request.getfixturevalue(database)
    images = Images(GB)
    paid = PaidSnapshots(engine, "alice", images)
    for _ in range(100):
        paid.take(cast(Any, None))
    _age(engine, 1)
    images.down = True
    assert settle_ended_storage(engine, keeper=images) == 0
    stuck = set(images.kept)

    newer = paid.take(cast(Any, None))["id"]
    drop = images.drop
    images.drop = lambda snapshot: snapshot["id"] not in stuck and drop(snapshot)  # type: ignore[method-assign]
    images.down = False
    later = datetime.now(UTC) + timedelta(hours=1)

    assert settle_ended_storage(engine, later, images) == 1
    assert newer not in images.kept
    assert open_holds(engine) == 100


def test_a_provider_that_does_not_answer_holds_the_job_for_one_delete(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that a pass starts no delete after its time limit, and that the next pass goes on with another image."""
    images = Images()
    paid = PaidSnapshots(engine, "alice", images)
    for _ in range(3):
        paid.take(cast(Any, None))
    _age(engine, 1)
    tried: list[str] = []
    monotonic = time.monotonic

    def hang(snapshot: Mapping[str, Any]) -> bool:
        """Fail after two minutes.

        Args:
            snapshot: The image.

        Returns:
            False.
        """
        tried.append(snapshot["id"])
        return False

    images.drop = hang  # type: ignore[method-assign]
    monkeypatch.setattr(time, "monotonic", lambda: monotonic() + 120 * len(tried))

    for done in range(1, 4):
        assert settle_ended_storage(engine, keeper=images) == 0
        assert len(set(tried)) == len(tried) == done


@pytest.mark.parametrize(
    ("error", "gone"),
    [
        (None, True),
        (SandboxApiError(cast(Any, httpx.Response(404)), "not found"), True),
        (SandboxApiError(cast(Any, httpx.Response(410)), "expired"), True),
        (SandboxApiError(cast(Any, httpx.Response(500)), "down"), False),
        (ConnectionError("no answer"), False),
    ],
)
def test_the_provider_tells_whether_an_image_is_gone(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, gone: bool
) -> None:
    """Check that only a delete that worked, or an image that does not exist, ends the storage."""

    async def delete(built: BuiltSnapshot) -> None:
        """Answer a delete.

        Args:
            built: The snapshot.

        Raises:
            Exception: The test's error.
        """
        if error is not None:
            raise error

    monkeypatch.setattr(VercelEnvironment, "delete_snapshot", delete)
    assert VercelSnapshots().drop({"id": "snap-1", "builder": "box"}) is gone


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
