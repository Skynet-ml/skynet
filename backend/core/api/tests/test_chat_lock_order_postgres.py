"""Run two transactions on one chat and its schedules at the same moment on a real PostgreSQL (SCH-m-1).

Runs only against a disposable database, named by ``SKYNET_SCHEDULE_TEST_DB_URL``;
each test works in its own schema.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import Engine, MetaData, Text, create_engine, delete, event, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ...storage.models import (
    AgentConversationModel,
    Base,
    ChatScheduleModel,
    ChatShareGrantModel,
    ChatShareLinkModel,
    UserModel,
)
from ...worker.chat_schedules import (
    NewSchedule,
    RunResult,
    ScheduleRefusedError,
    claim_run,
    create_schedule,
    owned_schedule,
    pause_schedule,
    release_run,
    settle_run,
    start_run,
)
from .. import account_data_service
from ..account_data_service import delete_account
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.agent_history import create_agent_history_router, purge_stale_conversations, turn_may_run
from ..routers.chat_schedules import create_chat_schedules_router
from ..routers.chat_share import create_chat_share_router
from ..routers.generalist_agent import _turn_owner

_DB_URL = os.environ.get("SKYNET_SCHEDULE_TEST_DB_URL", "")
pytestmark = pytest.mark.skipif(
    not _DB_URL.startswith("postgresql"),
    reason="Set SKYNET_SCHEDULE_TEST_DB_URL to a disposable PostgreSQL database.",
)

_OWNER = "alice@example.com"
_MEMBER = "bob@example.com"
_GUEST = "carol@example.com"
_CHAT = "chat-a"
_LOCKS = re.compile(
    r"SELECT .*\sFROM (agent_conversations|chat_schedules)\b.*\sFOR ((NO KEY )?UPDATE|KEY SHARE)"
    r"|(DELETE FROM|UPDATE) (agent_conversations|chat_schedules)\b"
    r"|UPDATE chat_share_grants\b",
    re.DOTALL,
)

# The rows of a chat that its old owner still has after a transfer: a schedule and a grant.
_GIVEN_LOCKS = re.compile(
    r"SELECT .*\sFROM chat_schedules\b.*\sFOR UPDATE|(DELETE FROM|UPDATE) (chat_schedules|chat_share_grants)\b",
    re.DOTALL,
)

# The read of the row that a transaction then writes, with or without a lock, and the delete of a sharing row.
_CARD_READ = re.compile(r"SELECT .*\btrust_mode\b.*\sFROM chat_schedules\b", re.DOTALL)
_GRANT = re.compile(r"(SELECT .*\sFROM|DELETE FROM) chat_share_grants\b", re.DOTALL)
_LINK = re.compile(r"(SELECT .*\sFROM|DELETE FROM) chat_share_links\b", re.DOTALL)

_Act = Callable[[Engine], int]


@pytest.fixture
def database() -> Iterator[Engine]:
    """Give each test its own schema with two chats of one owner, each with a schedule and a viewer.

    The second chat has the lower id, so the stored order is not the id order.

    Yields:
        An engine whose search path is the new schema.
    """
    schema = f"chat_locks_{uuid4().hex[:12]}"
    admin = create_engine(_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        # A disposable PostgreSQL can lack the vector extension. The delete of an account needs the
        # embedding tables, but not the type of their columns.
        tables = Base.metadata.sorted_tables
        vectors = [table for table in tables if any(isinstance(column.type, Vector) for column in table.columns)]
        Base.metadata.create_all(engine, tables=[table for table in tables if table not in vectors])
        plain = MetaData()
        copies = {table.name: table.to_metadata(plain) for table in tables}
        for table in vectors:
            for column in copies[table.name].columns:
                if isinstance(column.type, Vector):
                    column.type = Text()
        plain.create_all(engine, tables=[copies[table.name] for table in vectors])
        now = datetime.now(UTC)
        with Session(engine) as session:
            session.add_all([UserModel(email=name, name=name, password_hash="x") for name in (_OWNER, _MEMBER, _GUEST)])
            for chat_id in ("chat-b", _CHAT):
                session.add(AgentConversationModel(id=chat_id, username=_OWNER, title="Chat"))
                session.flush()
                row = create_schedule(
                    session,
                    _OWNER,
                    chat_id,
                    NewSchedule(
                        title="Build",
                        prompt="Check.",
                        kind="interval",
                        trust_mode="auto",
                        interval=timedelta(minutes=10),
                    ),
                    now,
                )
                # The user's next turn clears this, so the turn writes the schedule row.
                row.needs_user = True
                session.add(
                    ChatShareGrantModel(
                        conversation_id=chat_id,
                        grantee_username=_MEMBER,
                        role="viewer",
                        created_by=_OWNER,
                        created_at=now,
                    )
                )
            session.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def _call(engine: Engine, method: str, path: str, caller: str = _OWNER, **body: Any) -> int:
    """Send one request to the real chat and sharing routes.

    Args:
        engine: The database.
        method: The HTTP method.
        path: The path below ``/agent/conversations``.
        caller: Who sends it.
        **body: The JSON body.

    Returns:
        The status code; a server error raises instead.
    """
    app = FastAPI()
    store = SimpleNamespace(engine=engine)
    app.include_router(create_agent_history_router(job_store=store))
    app.include_router(create_chat_share_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=caller, role="user", groups=()
    )
    try:
        return TestClient(app).request(method, f"/agent/conversations{path}", json=body or None).status_code
    except DomainError as error:
        return error.status_code


def _delete(engine: Engine) -> int:
    """Delete the chat.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "DELETE", f"/{_CHAT}")


def _bulk_delete(engine: Engine) -> int:
    """Delete both chats in one request.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "POST", "/bulk-delete", ids=["chat-b", _CHAT])


def _delete_account(engine: Engine) -> int:
    """Delete the owner's account.

    Args:
        engine: The database.

    Returns:
        204, as the route does.
    """
    with Session(engine) as session:
        delete_account(session, _OWNER, registry_for=lambda: None)
        session.commit()
    return 204


def _transfer(engine: Engine) -> int:
    """Give the chat to the member.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "POST", f"/{_CHAT}/sharing/transfer", username=_MEMBER)


def _turn(engine: Engine) -> int:
    """Claim the chat for a turn of the owner that also writes its schedule.

    Args:
        engine: The database.

    Returns:
        200, or the code of the refusal.
    """
    try:
        _turn_owner(SimpleNamespace(engine=engine), _CHAT, _OWNER, attaches_media=False, trust_mode="supervised")
    except DomainError as error:
        return error.status_code
    return 200


def _invite(engine: Engine) -> int:
    """Invite an editor.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "POST", f"/{_CHAT}/sharing/members", username=_GUEST, role="editor")


def _promote(engine: Engine) -> int:
    """Make the viewer an editor.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "PATCH", f"/{_CHAT}/sharing/members/{_MEMBER}", role="editor")


def _together(engine: Engine, first: _Act, second: _Act, locks: re.Pattern[str] = _LOCKS) -> tuple[int, int]:
    """Run two transactions that both hold their first lock, when the lock order lets them.

    The second starts when the first has a lock. Each then waits until the other
    has a lock too, or for one second when the other cannot get one.

    Args:
        engine: The database.
        first: The transaction that gets its lock first.
        second: The other one.
        locks: The statements that count as the first lock.

    Returns:
        The result of each.
    """
    held = {"first": threading.Event(), "second": threading.Event()}
    paused: set[str] = set()

    def after(connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold a transaction after its first lock.

        Args:
            connection: Names the side.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        # A route runs in another thread than its caller, so the connection's own mark names the transaction.
        name = connection.info.get("side")
        if name is None or name in paused or not locks.search(statement):
            return
        paused.add(name)
        held[name].set()
        held["second" if name == "first" else "first"].wait(1)

    def run(name: str, act: _Act) -> int:
        """Run one side on its own connections.

        Args:
            name: The side.
            act: The transaction.

        Returns:
            Its result.
        """
        own = create_engine(engine.url, connect_args={"options": f"-csearch_path={_schema(engine)}"})
        event.listen(own, "connect", lambda _raw, record: record.info.update(side=name))
        event.listen(own, "after_cursor_execute", after)
        try:
            return act(own)
        finally:
            own.dispose()

    with ThreadPoolExecutor(2) as pool:
        one: Future[int] = pool.submit(run, "first", first)
        assert held["first"].wait(30)
        two: Future[int] = pool.submit(run, "second", second)
        return one.result(60), two.result(60)


def _schema(engine: Engine) -> str:
    """Read the test's schema.

    Args:
        engine: The test engine.

    Returns:
        Its name.
    """
    with engine.connect() as connection:
        return str(connection.scalar(text("SELECT current_schema()")))


def _owner(engine: Engine) -> str | None:
    """Read who owns the chat.

    Args:
        engine: The database.

    Returns:
        The owner, or ``None`` when the chat is gone.
    """
    with Session(engine) as session:
        return session.scalar(select(AgentConversationModel.username).where(AgentConversationModel.id == _CHAT))


def _schedules(engine: Engine) -> int:
    """Count the chat's schedules.

    Args:
        engine: The database.

    Returns:
        The number.
    """
    with Session(engine) as session:
        return session.query(ChatScheduleModel).filter(ChatScheduleModel.conversation_id == _CHAT).count()


@pytest.mark.parametrize("delete_first", [True, False])
@pytest.mark.parametrize(("other", "refused"), [(_turn, 200), (_invite, 404), (_promote, 404)])
@pytest.mark.parametrize(("delete", "done"), [(_delete, 204), (_bulk_delete, 200), (_delete_account, 204)])
def test_a_delete_and_a_change_of_the_chat_do_not_deadlock(
    database: Engine, delete: _Act, done: int, other: _Act, refused: int, delete_first: bool
) -> None:
    """The chat and its schedule go; a change that waited for the delete finds no chat."""
    if delete_first:
        assert _together(database, delete, other) == (done, refused)
    else:
        assert _together(database, other, delete) == (200, done)
    assert (_owner(database), _schedules(database)) == (None, 0)


@pytest.mark.parametrize(("delete", "gone", "kept"), [(_delete, 204, 403), (_bulk_delete, 200, 200)])
def test_a_chat_delete_and_a_transfer_do_not_deadlock(database: Engine, delete: _Act, gone: int, kept: int) -> None:
    """The old owner cannot delete a chat that changed hands while the delete waited."""
    assert _together(database, _transfer, delete) == (200, kept)
    assert (_owner(database), _schedules(database)) == (_MEMBER, 1)
    with Session(database) as session:
        session.execute(update(AgentConversationModel).values(username=_OWNER))
        session.add(
            ChatShareGrantModel(
                conversation_id=_CHAT,
                grantee_username=_GUEST,
                role="viewer",
                created_by=_OWNER,
                created_at=datetime.now(UTC),
            )
        )
        session.commit()
    assert _together(database, delete, _transfer) == (gone, 404)
    assert (_owner(database), _schedules(database)) == (None, 0)


@pytest.mark.parametrize("delete_first", [True, False])
def test_an_account_delete_and_a_transfer_do_not_deadlock(database: Engine, delete_first: bool) -> None:
    """A chat that changed hands first stays with its new owner, without the old owner's schedule."""
    if delete_first:
        assert _together(database, _delete_account, _transfer) == (204, 404)
    else:
        assert _together(database, _transfer, _delete_account) == (200, 204)
    assert (_owner(database), _schedules(database)) == (None if delete_first else _MEMBER, 0)


@pytest.mark.parametrize("transfer_first", [True, False])
@pytest.mark.parametrize(("other", "after_transfer", "transfer"), [(_turn, 200, 409), (_invite, 403, 200)])
def test_a_transfer_and_a_change_of_the_chat_do_not_deadlock(
    database: Engine, other: _Act, after_transfer: int, transfer: int, transfer_first: bool
) -> None:
    """The later one sees the result of the first: a new owner, or a running turn."""
    if transfer_first:
        assert _together(database, _transfer, other) == (200, after_transfer)
    else:
        assert _together(database, other, _transfer) == (200, transfer)
    assert _owner(database) == (_OWNER if not transfer_first and transfer == 409 else _MEMBER)


def _claim(engine: Engine) -> int:
    """Claim the chat's due schedule, as the sweep does.

    Args:
        engine: The database.

    Returns:
        1 with a run to start, else 0.
    """
    with Session(engine) as session:
        run = claim_run(session, "due", datetime.now(UTC), turn_may_run)
        session.commit()
    return int(run is not None)


def _start(engine: Engine) -> int:
    """Start the claimed run of the chat's schedule, as the sweep does.

    Args:
        engine: The database.

    Returns:
        1 when its turn may start, else 0.
    """
    with Session(engine) as session:
        started = start_run(session, "due", "claimed", datetime.now(UTC))
        session.commit()
    return int(started)


def _settle(engine: Engine) -> int:
    """Store the result of the chat's run that goes on, as the sweep does.

    Args:
        engine: The database.

    Returns:
        1 when the schedule still has the run, else 0.
    """
    with Session(engine) as session:
        result = RunResult(outcome="balance", cents=5)
        settled = settle_run(session, "due", "claimed", result, datetime.now(UTC))
        session.commit()
    return int(settled)


def _release(engine: Engine) -> int:
    """Give the claimed run back, as a server does that stops.

    Args:
        engine: The database.

    Returns:
        1 when the schedule is free after it, else 0.
    """
    with Session(engine) as session:
        release_run(session, "due", "claimed", datetime.now(UTC))
        session.commit()
        free = select(ChatScheduleModel.id).where(
            ChatScheduleModel.id == "due", ChatScheduleModel.lease_token.is_(None)
        )
        return len(session.scalars(free).all())


def _pause(engine: Engine) -> int:
    """Pause the chat's schedule while a Run now waits, as its owner does.

    Args:
        engine: The database.

    Returns:
        1 when it is paused, else 0.
    """
    with Session(engine) as session:
        try:
            pause_schedule(session, owned_schedule(session, _OWNER, "due"), datetime.now(UTC))
        except ScheduleRefusedError:
            return 0
        session.commit()
    return 1


def _make_due(engine: Engine, step: _Act) -> None:
    """Make the chat's schedule ready for one step of the sweep or of its owner.

    Args:
        engine: The database.
        step: Tells what the schedule needs: a claim, a start or a waiting Run now.
    """
    now = datetime.now(UTC)
    claim: dict[str, Any] = {}
    if step in (_start, _settle, _release):
        claim = {"lease_token": "claimed", "lease_until": now + timedelta(minutes=1)}
    if step in (_settle, _release):
        claim["started_at"] = now
    if step is _pause:
        claim["run_now_at"] = now
    with Session(engine) as session:
        session.execute(
            update(ChatScheduleModel)
            .where(ChatScheduleModel.conversation_id == _CHAT)
            .values(id="due", next_at=now, **claim)
        )
        session.commit()


@pytest.mark.parametrize("delete_first", [True, False])
@pytest.mark.parametrize("step", [_claim, _start, _settle, _release, _pause])
@pytest.mark.parametrize(("delete", "done"), [(_delete, 204), (_bulk_delete, 200), (_delete_account, 204)])
def test_a_delete_and_the_sweep_do_not_deadlock(
    database: Engine, delete: _Act, done: int, step: _Act, delete_first: bool
) -> None:
    """The chat and its schedule go; a sweep that waited for the delete runs nothing (SCH-o-1)."""
    _make_due(database, step)
    if delete_first:
        assert _together(database, delete, step) == (done, 0)
    else:
        assert _together(database, step, delete) == (1, done)
    assert (_owner(database), _schedules(database)) == (None, 0)


@pytest.mark.parametrize("step", [_claim, _start, _settle, _release, _pause])
def test_the_sweep_does_not_wait_for_a_change_of_the_chat(database: Engine, step: _Act) -> None:
    """A turn or a sharing change locks the chat for less than a delete, so it does not hold the sweep up."""
    _make_due(database, step)
    with ThreadPoolExecutor(1) as pool, Session(database) as holder:
        holder.execute(
            select(AgentConversationModel.id).where(AgentConversationModel.id == _CHAT).with_for_update(key_share=True)
        )
        sweeping = pool.submit(step, database)
        try:
            assert sweeping.result(timeout=5) == 1
        finally:
            holder.rollback()


@pytest.mark.parametrize("turn_first", [True, False])
@pytest.mark.parametrize("step", [_claim, _start])
def test_a_turn_starts_while_the_sweep_works(database: Engine, step: _Act, turn_first: bool) -> None:
    """Both write the schedule row at the same moment, and the user's turn starts in each order (SCH-p-1)."""
    _make_due(database, step)
    with Session(database) as session:
        # A chat that no turn used yet belongs to its scheduled run, which refuses the user's turn by design.
        session.execute(update(AgentConversationModel).values(activity_at=datetime.now(UTC) - timedelta(hours=1)))
        session.commit()
    if turn_first:
        assert _together(database, _turn, step)[0] == 200
    else:
        assert _together(database, step, _turn)[1] == 200


def _purge(engine: Engine) -> int:
    """Delete the old chats.

    Args:
        engine: The database.

    Returns:
        How many.
    """
    return purge_stale_conversations(engine, threshold_days=30)


@pytest.mark.parametrize(("delete", "done"), [(_bulk_delete, 200), (_delete_account, 204), (_purge, 2)])
def test_a_delete_of_many_chats_locks_them_in_id_order(database: Engine, delete: _Act, done: int) -> None:
    """While the lowest chat is locked elsewhere, the delete holds neither a later chat nor a schedule."""
    old = datetime.now(UTC) - timedelta(days=60)
    with Session(database) as session:
        session.execute(update(AgentConversationModel).values(updated_at=old))
        session.execute(update(ChatScheduleModel).values(status="ended", updated_at=old))
        session.commit()
    with ThreadPoolExecutor(1) as pool, Session(database) as holder, Session(database) as probe:
        holder.execute(
            select(AgentConversationModel.id).where(AgentConversationModel.id == _CHAT).with_for_update(key_share=True)
        )
        deleting = pool.submit(delete, database)
        with pytest.raises(TimeoutError):
            deleting.result(timeout=1)
        try:
            probe.execute(
                select(AgentConversationModel.id)
                .where(AgentConversationModel.id == "chat-b")
                .with_for_update(nowait=True)
            )
            probe.execute(select(ChatScheduleModel.id).with_for_update(nowait=True))
        except OperationalError as error:
            pytest.fail(f"The delete holds a later row: {error.orig}")
        finally:
            probe.rollback()
            holder.rollback()
        assert deleting.result(timeout=30) == done
    assert _owner(database) is None


def _as_member(act: str, **body: Any) -> _Act:
    """Name a request of the member, who owns the chat after the transfer.

    Args:
        act: The method and the path below the chat.
        **body: The JSON body.

    Returns:
        The transaction.
    """
    method, _, path = act.partition(" ")
    return lambda engine: _call(engine, method, f"/{_CHAT}{path}", caller=_MEMBER, **body)


def _member_turn(engine: Engine) -> int:
    """Claim the chat for a turn of its new owner.

    Args:
        engine: The database.

    Returns:
        200; a refusal raises instead.
    """
    _turn_owner(SimpleNamespace(engine=engine), _CHAT, _MEMBER, attaches_media=False, trust_mode="supervised")
    return 200


def _member_bulk_delete(engine: Engine) -> int:
    """Delete the chat as its new owner, in a request for many.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "POST", "/bulk-delete", caller=_MEMBER, ids=[_CHAT])


def _delete_member_account(engine: Engine) -> int:
    """Delete the new owner's account.

    Args:
        engine: The database.

    Returns:
        204, as the route does.
    """
    with Session(engine) as session:
        delete_account(session, _MEMBER, registry_for=lambda: None)
        session.commit()
    return 204


@pytest.mark.parametrize(
    "other",
    [
        _member_turn,
        _as_member("POST /sharing/members", username=_GUEST, role="editor"),
        _as_member("PUT /sharing", general_access="restricted"),
    ],
)
def test_a_given_chat_is_free_while_its_old_owners_account_goes(
    database: Engine, monkeypatch: pytest.MonkeyPatch, other: _Act
) -> None:
    """The new owner works in the chat while the account delete waits for the image registry (SCH-n-1, SCH-q-1)."""
    assert _transfer(database) == 200
    with Session(database) as session:
        # The old owner made the chat's link, so it goes with the account.
        session.add(ChatShareLinkModel(token="old", conversation_id=_CHAT, created_by=_OWNER))
        session.commit()
    asked, answer = threading.Event(), threading.Event()

    def delete_repository(_owner_name: str) -> None:
        """Wait, as a slow registry does.

        Args:
            _owner_name: Not used.
        """
        asked.set()
        answer.wait(30)

    monkeypatch.setattr(account_data_service, "delete_copies", lambda _owner_name: None)
    registry: Any = SimpleNamespace(region=None, delete_repository=delete_repository)

    def delete() -> None:
        """Delete the old owner's account."""
        with Session(database) as session:
            delete_account(session, _OWNER, registry_for=lambda: registry)
            session.commit()

    with ThreadPoolExecutor(2) as pool:
        deleting = pool.submit(delete)
        try:
            assert asked.wait(30)
            assert pool.submit(other, database).result(timeout=5) == 200
            assert pool.submit(_member_turn, database).result(timeout=5) == 200
            assert not deleting.done()
        finally:
            answer.set()
        deleting.result(30)
    assert (_owner(database), _schedules(database)) == (_MEMBER, 0)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/sharing", {"general_access": "restricted"}),
        ("POST", "/sharing/members", {"username": _MEMBER, "role": "viewer"}),
        ("PATCH", f"/sharing/members/{_MEMBER}", {"role": "viewer"}),
        ("POST", "/sharing/transfer", {"username": _MEMBER}),
    ],
)
def test_a_stranger_does_not_wait_for_the_chat(database: Engine, method: str, path: str, body: dict[str, str]) -> None:
    """A stranger's 404 comes at once while the chat is locked, as for a chat that does not exist (SCH-n-2)."""
    with ThreadPoolExecutor(1) as pool, Session(database) as holder:
        holder.execute(select(AgentConversationModel.id).with_for_update())
        asking = pool.submit(lambda: _call(database, method, f"/{_CHAT}{path}", caller=_GUEST, **body))
        try:
            assert asking.result(timeout=5) == 404
        finally:
            holder.rollback()


@pytest.mark.parametrize(
    ("change", "done"),
    [(_delete, 204), (_bulk_delete, 200), (_delete_account, 204), (_promote, 200), (_transfer, 200), (_turn, 200)],
)
def test_many_schedules_are_locked_in_id_order(database: Engine, change: _Act, done: int) -> None:
    """While the lowest schedule is locked elsewhere, the change holds no later one."""
    with Session(database) as session:
        # The higher id is stored first, so the stored order is not the id order.
        for chat_id, schedule_id in ((_CHAT, "schedule-2"), ("chat-b", "schedule-1")):
            session.execute(
                update(ChatScheduleModel)
                .where(ChatScheduleModel.conversation_id == chat_id)
                .values(id=schedule_id, conversation_id=_CHAT)
                .execution_options(synchronize_session=False)
            )
        session.commit()
    with ThreadPoolExecutor(1) as pool, Session(database) as holder, Session(database) as probe:
        holder.execute(select(ChatScheduleModel.id).where(ChatScheduleModel.id == "schedule-1").with_for_update())
        changing = pool.submit(change, database)
        with pytest.raises(TimeoutError):
            changing.result(timeout=1)
        try:
            probe.execute(
                select(ChatScheduleModel.id).where(ChatScheduleModel.id == "schedule-2").with_for_update(nowait=True)
            )
        except OperationalError as error:
            pytest.fail(f"The change holds a later schedule: {error.orig}")
        finally:
            probe.rollback()
            holder.rollback()
        assert changing.result(timeout=30) == done


@pytest.mark.parametrize("account_first", [True, False])
@pytest.mark.parametrize(
    ("other", "after", "before"),
    [
        (_as_member("DELETE "), 204, 204),
        (_member_bulk_delete, 200, 200),
        (_delete_member_account, 204, 204),
        (_purge, 1, 1),
        (_as_member(f"PATCH /sharing/members/{_OWNER}", role="editor"), 404, 200),
    ],
)
def test_an_account_delete_and_the_new_owners_change_do_not_deadlock(
    database: Engine, other: _Act, after: int, before: int, account_first: bool
) -> None:
    """The old owner's schedule and grant in the chat go in one order, without a lock on the chat."""
    assert _transfer(database) == 200
    old = datetime.now(UTC) - timedelta(days=60)
    with Session(database) as session:
        session.execute(delete(AgentConversationModel).where(AgentConversationModel.id != _CHAT))
        session.execute(update(AgentConversationModel).values(updated_at=old))
        # The purge takes a chat with an ended schedule; an old owner who may only read can resume theirs.
        session.execute(
            update(ChatScheduleModel).values(status="ended" if other is _purge else "active", updated_at=old)
        )
        session.execute(update(ChatShareGrantModel).values(role="viewer"))
        session.commit()
    if account_first:
        assert _together(database, _delete_account, other, _GIVEN_LOCKS) == (204, after)
    else:
        assert _together(database, other, _delete_account, _GIVEN_LOCKS) == (before, 204)
    assert _schedules(database) == 0


def _delete_card(engine: Engine) -> int:
    """Delete the chat's schedule on its card.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    app = FastAPI()
    app.include_router(create_chat_schedules_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_OWNER, role="user", groups=()
    )
    return TestClient(app).delete("/chat-schedules/card").status_code


@pytest.mark.parametrize("delete_first", [True, False])
@pytest.mark.parametrize("change", [{"needs_user": False}, {"trust_mode": "supervised"}])
def test_a_turn_starts_while_its_schedule_is_deleted(
    database: Engine, change: dict[str, Any], delete_first: bool
) -> None:
    """The user's turn never fails because of a schedule, whichever of its two writes the turn has (SCH-p-1)."""
    with Session(database) as session:
        session.execute(
            update(ChatScheduleModel).where(ChatScheduleModel.conversation_id == _CHAT).values(id="card", **change)
        )
        session.commit()
    if delete_first:
        assert _together(database, _delete_card, _turn, _CARD_READ) == (204, 200)
    else:
        assert _together(database, _turn, _delete_card, _CARD_READ) == (200, 204)
    with Session(database) as session:
        assert session.scalar(select(AgentConversationModel.activity).where(AgentConversationModel.id == _CHAT))
    assert _schedules(database) == 0


def _invite_member(engine: Engine) -> int:
    """Invite the viewer again, as an editor.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "POST", f"/{_CHAT}/sharing/members", username=_MEMBER, role="editor")


def _remove(engine: Engine) -> int:
    """Remove the viewer.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "DELETE", f"/{_CHAT}/sharing/members/{_MEMBER}")


def _open_link(engine: Engine) -> int:
    """Let anyone with the link read the chat.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "PUT", f"/{_CHAT}/sharing", general_access="anyone")


def _restrict_link(engine: Engine) -> int:
    """Set the link access that the chat has already.

    Args:
        engine: The database.

    Returns:
        The status code.
    """
    return _call(engine, "PUT", f"/{_CHAT}/sharing", general_access="restricted")


@pytest.mark.parametrize("account_first", [True, False])
@pytest.mark.parametrize(
    ("change", "after"), [(_invite_member, 200), (_promote, 404), (_remove, 404), (_transfer, 404), (_open_link, 200)]
)
def test_a_sharing_change_and_the_members_account_delete_do_not_fail(
    database: Engine, change: _Act, after: int, account_first: bool
) -> None:
    """The sharing row that goes with the account counts as gone, and the change does not answer 500 (SCH-p-1)."""
    row = _LINK if change is _open_link else _GRANT
    if change is _open_link:
        with Session(database) as session:
            # The member owned the chat before and made its link.
            session.add(ChatShareLinkModel(token="old", conversation_id=_CHAT, created_by=_MEMBER))
            session.commit()
    if account_first:
        assert _together(database, _delete_member_account, change, row) == (204, after)
    else:
        assert _together(database, change, _delete_member_account, row) == (200, 204)


def test_a_member_is_removed_once(database: Engine) -> None:
    """The second of two equal requests finds no member (SCH-p-1)."""
    assert _together(database, _remove, _remove, _GRANT) == (200, 404)


@pytest.mark.parametrize(
    ("change", "waits"),
    [
        (_invite, False),
        (_invite_member, False),
        (_promote, False),
        (_remove, False),
        (_transfer, False),
        (_turn, False),
        (_restrict_link, False),
        (_open_link, True),
    ],
)
def test_only_a_change_of_the_link_locks_it(database: Engine, change: _Act, waits: bool) -> None:
    """An invite needs a link but does not write it, so it must not wait for one that goes (SCH-q-1)."""
    with Session(database) as session:
        session.add(ChatShareLinkModel(token="old", conversation_id=_CHAT, created_by=_MEMBER))
        session.commit()
    with ThreadPoolExecutor(1) as pool, Session(database) as holder:
        holder.execute(select(ChatShareLinkModel.token).with_for_update())
        changing = pool.submit(change, database)
        try:
            if waits:
                with pytest.raises(TimeoutError):
                    changing.result(timeout=1)
            else:
                assert changing.result(timeout=5) == 200
        finally:
            holder.rollback()
        assert changing.result(timeout=30) == 200
