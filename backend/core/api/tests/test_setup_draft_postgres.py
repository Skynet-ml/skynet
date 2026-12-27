"""Race the setup draft revision check and edit lease on a real PostgreSQL row lock.

Runs only against an explicitly disposable database named by
``APP_BUDGET_TEST_DB_URL``, the same one the budget race tests use; each test
works in its own schema.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, Table, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ...config import app_env
from ...storage.models import AgentConversationModel, SetupDraftModel
from ...storage.usage import StorageUsage
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import setup_draft

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_PATH = "/wizard/setup-draft"
_LOCK = "/wizard/setup-draft/lock"
_CHAT = "chat-a"
_BODY = {"left_at": 1, "values": {"k": "seed"}, "chat": None, "staged_dataset_id": None}


@pytest.fixture
def database() -> Iterator[Engine]:
    """Give each race its own schema with the chat and setup draft tables and one chat of ``alice``.

    Yields:
        An engine whose search path is the new schema.
    """
    schema = f"setup_draft_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        SetupDraftModel.metadata.create_all(
            engine, tables=[cast(Table, AgentConversationModel.__table__), cast(Table, SetupDraftModel.__table__)]
        )
        now = datetime.now(UTC)
        with Session(engine) as session:
            session.add(AgentConversationModel(id=_CHAT, username="alice", title="", created_at=now, updated_at=now))
            session.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _app(engine: Engine) -> FastAPI:
    """Mount the setup draft router for ``alice`` with an unlimited budget.

    Args:
        engine: The test engine.

    Returns:
        The app.
    """
    job_store = SimpleNamespace(
        engine=engine,
        get_effective_user_storage_quota=lambda _username: 10**12,
        compute_user_storage=lambda _username: StorageUsage(total=0, breakdown={}),
    )
    app = FastAPI()
    app.include_router(setup_draft.create_setup_draft_router(job_store=job_store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return app


def _gate_locked_reads(monkeypatch: pytest.MonkeyPatch) -> type[Session]:
    """Make each locked read of the router wait until two calls made one, or for one second.

    A call whose insert waits on the other call's new row cannot reach its
    read in time; the other call then holds its row lock open for that second.

    Args:
        monkeypatch: Swaps the router's ``Session``.

    Returns:
        The gated session class, for direct calls that open their own session.
    """
    barrier = threading.Barrier(2, timeout=1)

    class GatedSession(Session):
        """Session that holds each locked read until both calls made one."""

        def get(self, *args, **kwargs):
            """Read the row, then wait for the other call's read.

            Args:
                *args: Passed to ``Session.get``.
                **kwargs: Passed to ``Session.get``.

            Returns:
                The row, or ``None``.
            """
            row = super().get(*args, **kwargs)
            if "with_for_update" in kwargs:
                with contextlib.suppress(threading.BrokenBarrierError):
                    barrier.wait()
            return row

    monkeypatch.setattr(setup_draft, "Session", GatedSession)
    return GatedSession


@pytest.mark.parametrize("second", ["put", "delete"])
def test_two_calls_from_one_revision_cannot_both_change_the_slot(
    database: Engine, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """Two calls that read the same revision at the same moment: one changes the slot, the other is stale."""
    app = _app(database)
    assert (
        TestClient(app).put(_PATH, json=_BODY, params={"base_revision": 0, "conversation_id": _CHAT}).json()["revision"]
        == 1
    )
    # Both calls wait here after their locked read; without the lock both pass the check.
    _gate_locked_reads(monkeypatch)
    results: dict[str, dict] = {}

    def put() -> None:
        """Save from revision 1."""
        body = {**_BODY, "values": {"k": "first"}}
        results["put"] = (
            TestClient(app).put(_PATH, json=body, params={"base_revision": 1, "conversation_id": _CHAT}).json()
        )

    def other() -> None:
        """Save or delete from revision 1."""
        client = TestClient(app)
        if second == "put":
            body = {**_BODY, "values": {"k": "second"}}
            results["other"] = client.put(
                _PATH, json=body, params={"base_revision": 1, "conversation_id": _CHAT}
            ).json()
        else:
            results["other"] = client.delete(_PATH, params={"revision": 1, "conversation_id": _CHAT}).json()

    threads = [threading.Thread(target=put), threading.Thread(target=other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted([results["put"]["changed"], results["other"]["changed"]]) == [False, True]
    with Session(database) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert row is not None
        assert row.revision == 2


def test_two_pages_that_lock_a_new_chat_at_once_get_one_lease(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first lock calls race the row insert; the later insert waits, and one page only gets the lease."""
    app = _app(database)
    _gate_locked_reads(monkeypatch)
    results: dict[str, dict] = {}

    def lock(client_id: str) -> None:
        """Ask for the lease.

        Args:
            client_id: The page.
        """
        results[client_id] = TestClient(app).post(_LOCK, json={"conversation_id": _CHAT, "writer": client_id}).json()

    threads = [threading.Thread(target=lock, args=(page,)) for page in ("page-a", "page-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(result["held"] for result in results.values()) == [False, True]
    holders = {result["holder"] for result in results.values()}
    assert len(holders) == 1
    with Session(database) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert row is not None
        assert row.lock_client_id in holders


def test_two_pages_that_lock_an_existing_free_row_at_once_get_one_lease(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both lock calls wait after their locked read; the row lock lets only one page take the free lease."""
    app = _app(database)
    assert (
        TestClient(app).put(_PATH, json=_BODY, params={"base_revision": 0, "conversation_id": _CHAT}).status_code == 200
    )
    # Without the row lock both calls read a free lease here and both take it.
    _gate_locked_reads(monkeypatch)
    results: dict[str, dict] = {}

    def lock(client_id: str) -> None:
        """Ask for the lease.

        Args:
            client_id: The page.
        """
        results[client_id] = TestClient(app).post(_LOCK, json={"conversation_id": _CHAT, "writer": client_id}).json()

    threads = [threading.Thread(target=lock, args=(page,)) for page in ("page-a", "page-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(result["held"] for result in results.values()) == [False, True]
    assert len({result["holder"] for result in results.values()}) == 1


def test_two_first_saves_at_once_keep_one_and_show_it_to_the_other(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both saves find no row; the one whose insert fails runs again and answers with the draft that landed."""
    app = _app(database)
    _gate_locked_reads(monkeypatch)
    results: dict[str, dict] = {}

    def save(page: str) -> None:
        """Save from revision 0.

        Args:
            page: The page, and its setup text.
        """
        results[page] = (
            TestClient(app)
            .put(
                _PATH,
                json={**_BODY, "values": {"k": page}},
                params={"base_revision": 0, "conversation_id": _CHAT, "writer": page, "seq": 1},
            )
            .json()
        )

    threads = [threading.Thread(target=save, args=(page,)) for page in ("page-a", "page-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    winner, loser = sorted(results, key=lambda page: not results[page]["changed"])
    assert results[winner]["changed"] is True
    assert results[loser] == {**results[winner], "changed": False}
    assert (results[loser]["revision"], results[loser]["writer"]) == (1, winner)
    assert results[loser]["draft"]["values"] == {"k": winner}


def test_a_renewal_that_waits_for_an_open_save_keeps_the_saved_draft(database: Engine) -> None:
    """The renewal waits for the save's row lock, then changes the lease and nothing else."""
    app = _app(database)
    client = TestClient(app)
    client.put(_PATH, json=_BODY, params={"base_revision": 0, "conversation_id": _CHAT})
    body = {"conversation_id": _CHAT, "writer": "page-a"}
    client.post(_LOCK, json=body)
    results: list[dict] = []
    renewal = threading.Thread(target=lambda: results.append(TestClient(app).post(_LOCK, json=body).json()))
    with Session(database) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT), with_for_update=True)
        assert row is not None
        row.draft_values = {"k": "saved"}
        row.revision = 2
        session.flush()
        renewal.start()
        renewal.join(timeout=0.5)
        assert renewal.is_alive()
        session.commit()
    renewal.join(timeout=10)

    assert results[0]["held"] is True
    with Session(database) as session:
        stored = session.get(SetupDraftModel, ("alice", _CHAT))
        assert stored is not None
        assert (stored.revision, stored.draft_values, stored.lock_client_id) == (2, {"k": "saved"}, "page-a")


def test_a_save_answers_with_its_own_revision_when_a_later_write_lands_first(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that lands between a save's commit and its answer does not enter that answer."""
    app = _app(database)

    class OvertakenSession(Session):
        """Session whose commit is followed at once by another client's write."""

        def commit(self) -> None:
            """Commit, then let the other write land."""
            super().commit()
            with database.begin() as other:
                other.execute(text("UPDATE setup_drafts SET revision = 2, draft_values = '{}'"))

    monkeypatch.setattr(setup_draft, "Session", OvertakenSession)
    answer = TestClient(app).put(_PATH, json=_BODY, params={"base_revision": 0, "conversation_id": _CHAT}).json()

    assert (answer["revision"], answer["changed"], answer["draft"]["values"]) == (1, True, {"k": "seed"})


def test_a_page_take_over_on_a_cached_row_cannot_move_the_agent_lease(database: Engine) -> None:
    """The locked read refreshes a row the session already holds, so it sees the agent's new lease."""
    app = _app(database)
    assert (
        TestClient(app).put(_PATH, json=_BODY, params={"base_revision": 0, "conversation_id": _CHAT}).status_code == 200
    )
    with Session(database) as session:
        cached = session.get(SetupDraftModel, ("alice", _CHAT))
        assert cached is not None
        assert cached.lock_client_id is None
        setup_draft.hold_agent_setup_lock(database, _CHAT, 60)

        row, held = setup_draft._take_lease(session, "alice", _CHAT, "page-a", 30, take_over=True)

        assert held is False
        assert row is not None
        assert row.lock_client_id == setup_draft.AGENT_CLIENT_ID
        session.commit()
    with Session(database) as session:
        stored = session.get(SetupDraftModel, ("alice", _CHAT))
        assert stored is not None
        assert stored.lock_client_id == setup_draft.AGENT_CLIENT_ID


def test_an_agent_save_and_a_lease_hold_on_a_new_chat_at_once_both_land(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save and the turn's first hold both try to insert the missing row; neither fails on the duplicate."""
    job_store = SimpleNamespace(
        engine=database,
        get_effective_user_storage_quota=lambda _username: 10**12,
        compute_user_storage=lambda _username: StorageUsage(total=0, breakdown={}),
    )
    # The first write inserts the row; the other's ON CONFLICT insert waits for
    # its commit, then does nothing and locks the row, so both writes land.
    gated_session = _gate_locked_reads(monkeypatch)
    errors: list[BaseException] = []
    revisions: list[int] = []

    def save() -> None:
        """Save the agent's setup."""
        try:
            with gated_session(database) as session:
                revisions.append(setup_draft.save_chat_setup_draft(session, "alice", _CHAT, _BODY, job_store=job_store))
                session.commit()
        except BaseException as error:
            errors.append(error)

    def hold() -> None:
        """Take the agent's lease."""
        try:
            setup_draft.hold_agent_setup_lock(database, _CHAT, 60)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=save), threading.Thread(target=hold)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert revisions == [1]
    with Session(database) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert row is not None
        assert (row.revision, row.deleted, row.draft_values) == (1, False, {"k": "seed"})
        assert row.lock_client_id == setup_draft.AGENT_CLIENT_ID


def test_the_ownership_check_keeps_the_chat_from_a_delete_until_the_write_ends(database: Engine) -> None:
    """A chat that a draft write checked cannot be deleted before that write commits, so its insert never fails the FK.

    The lock is a key share, so a plain update of the chat, as the turn's
    heartbeat or a title change writes, does not wait for the draft write.
    """
    with Session(database) as session:
        setup_draft._own_chat(session, "alice", _CHAT)
        with database.connect() as other:
            other.execute(text("SET lock_timeout = '200ms'"))
            other.execute(text("UPDATE agent_conversations SET title = 'renamed' WHERE id = :id"), {"id": _CHAT})
            other.commit()
            with pytest.raises(OperationalError, match="lock timeout"):
                other.execute(text("DELETE FROM agent_conversations WHERE id = :id"), {"id": _CHAT})
            other.rollback()
        setup_draft._insert_empty_row(session, "alice", _CHAT)
        session.commit()
    with Session(database) as session:
        assert session.get(SetupDraftModel, ("alice", _CHAT)) is not None
