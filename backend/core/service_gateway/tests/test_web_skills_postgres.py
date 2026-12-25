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
from threading import Barrier, BrokenBarrierError
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine

from core.api.errors import DomainError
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
    db = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        # A check would find the tables that another test file left in ``public`` and create none here.
        Base.metadata.create_all(db, checkfirst=False)
        yield db
    finally:
        db.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _upload(engine: Engine, name: str) -> str:
    """Upload one skill for ``alice``.

    Args:
        engine: The database.
        name: The skill.

    Returns:
        ``stored``, or the code of the refusal.
    """
    try:
        upload = web_skills.read_upload([(f"{name}/SKILL.md", b"Body.")])
        web_skills.store_skill(engine, "alice", upload, written_by=_LINK)
    except DomainError as error:
        return error.code
    return "stored"


def test_uploads_at_one_time_do_not_pass_the_limit(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check four uploads that compete for the last place."""
    monkeypatch.setattr(web_skills, "SKILLS_MAX", 2)
    assert _upload(engine, "first") == "stored"
    with engine.connect() as connection:
        assert connection.execute(text("SELECT written_by FROM account_skills")).all() == [(_LINK,)]

    @event.listens_for(engine, "after_cursor_execute")
    def wait(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold each upload between its count and its insert, so that they meet.

        Args:
            statement: The SQL that ran.
        """
        if "count(" in statement:
            time.sleep(0.3)

    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda name: _upload(engine, name), ["a", "b", "c", "d"]))
    assert sorted(answers) == ["agent.skill.limit"] * 3 + ["stored"]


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
