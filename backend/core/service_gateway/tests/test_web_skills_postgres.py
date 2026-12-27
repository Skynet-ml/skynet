"""Check in a real PostgreSQL database what happens to skill changes at one time (SKY-1404, SKY-1407).

It needs a disposable database in ``APP_BUDGET_TEST_DB_URL`` and skips without
one. It works in its own schema and drops it afterwards. Never point the URL at
staging or production.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from threading import Barrier, BrokenBarrierError
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from core.api.errors import DomainError
from core.api.routers._helpers import enforce_storage_quota
from core.config import app_env
from core.service_gateway.agents import web_skills
from core.storage.models import Base

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

# The form of the id of a Mac's link, which is the longest writer.
_LINK = f"dl_{uuid4()}"


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Yield an engine on a fresh schema with the ORM tables, dropped after."""
    schema = f"sky1404_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    # As many connections as the test has uploads, so an upload that takes a second one stops all of them.
    db = create_engine(
        TEST_DB_URL,
        connect_args={"options": f"-csearch_path={schema},public"},
        pool_size=4,
        max_overflow=0,
        pool_timeout=5,
    )
    try:
        # A check would find the tables that another test file left in ``public`` and create none here.
        Base.metadata.create_all(db, checkfirst=False)
        yield db
    finally:
        db.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.mark.parametrize("replacing", [False, True])
def test_uploads_at_one_time_do_not_pass_the_quota(engine: Engine, replacing: bool) -> None:
    """Four uploads compete for the storage that has room for one of them."""
    names = ["a", "b", "c", "d"]
    old, new = ([web_skills.read_upload([(f"{name}/SKILL.md", body)]) for name in names] for body in (b"", b"Body."))
    ids = [web_skills.store_skill(engine, "alice", skill, written_by=_LINK) for skill in old] if replacing else []
    growth = new[0].byte_size - (old[0].byte_size if replacing else 0)

    def used(_username: str, connection: Connection) -> SimpleNamespace:
        """Read the stored bytes, and hold the upload before its write so that all of them meet.

        Args:
            _username: The account.
            connection: The connection of the upload.

        Returns:
            The total.
        """
        total = connection.execute(text("SELECT coalesce(sum(byte_size), 0) FROM account_skills")).scalar_one()
        time.sleep(0.3)
        return SimpleNamespace(total=total)

    with engine.connect() as connection:
        quota = used("alice", connection).total + growth
    store = SimpleNamespace(
        get_effective_user_storage_quota=lambda _username, connection: quota, compute_user_storage=used
    )

    def upload(number: int) -> str:
        """Send one skill, again while the account is busy with another one.

        Args:
            number: Its place in the list.

        Returns:
            ``stored``, or the code of the refusal.
        """

        room = partial(enforce_storage_quota, store, "alice")
        try:
            if replacing:
                web_skills.replace_skill(
                    engine,
                    "alice",
                    ids[number],
                    old[number].digest,
                    new[number],
                    written_by=_LINK,
                    check_room=room,
                )
            else:
                web_skills.store_skill(engine, "alice", new[number], written_by=_LINK, check_room=room)
        except DomainError as error:
            if error.code != "agent.skill.busy":
                return error.code
            time.sleep(0.05)
            return upload(number)
        return "stored"

    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(upload, range(4)))
    assert sorted(answers) == ["stored"] + ["user.storage.quota_exceeded"] * 3


def test_an_upload_during_another_one_gets_an_answer_and_keeps_no_connection(engine: Engine) -> None:
    """The second upload of the account ends at once. Another account is free, and so is the next try."""
    skill = web_skills.read_upload([("greet/SKILL.md", b"")])
    with Session(engine) as session, session.begin():
        web_skills._lock_uploads(session, "alice")
        with pytest.raises(DomainError) as refused:
            web_skills.store_skill(engine, "alice", skill, written_by=_LINK)
        assert (refused.value.status_code, refused.value.code) == (409, "agent.skill.busy")
        assert cast(QueuePool, engine.pool).checkedout() == 1
        web_skills.store_skill(engine, "bob", skill, written_by=_LINK)
    web_skills.store_skill(engine, "alice", skill, written_by=_LINK)


def test_a_change_and_a_deletion_at_one_time_do_not_lose_the_change(engine: Engine) -> None:
    """Both name the same version, so only the first one counts and the other one learns it."""
    old, new = (web_skills.read_upload([("greet/SKILL.md", body)]) for body in (b"Old.", b"New."))
    skill_id = web_skills.store_skill(engine, "alice", old, written_by=_LINK)
    checked = Barrier(2)

    @event.listens_for(engine, "after_cursor_execute")
    def wait(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold each request after its check. With the row lock only one gets there, and its wait ends.

        Args:
            statement: The SQL that ran.
        """
        if statement.startswith("SELECT account_skills.digest"):
            with suppress(BrokenBarrierError):
                checked.wait(timeout=1)

    def answer(act: Callable[[], None]) -> str:
        """Run one request.

        Args:
            act: The request.

        Returns:
            ``done``, or the code of the refusal.
        """
        try:
            act()
        except DomainError as error:
            return error.code
        return "done"

    with ThreadPoolExecutor(2) as pool:
        change = pool.submit(
            answer, lambda: web_skills.replace_skill(engine, "alice", skill_id, old.digest, new, written_by=_LINK)
        )
        deletion = pool.submit(answer, lambda: web_skills.delete_skill(engine, "alice", skill_id, old.digest))
    with engine.connect() as connection:
        left = connection.execute(text("SELECT digest FROM account_skills")).scalars().all()
    assert (change.result(), deletion.result(), left) in [
        ("done", "agent.skill.changed", [new.digest]),
        ("agent.skill.not_found", "done", []),
    ]
