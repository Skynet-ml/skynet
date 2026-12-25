"""Check in a real PostgreSQL database that uploads at one time keep the skill limit (SKY-1404).

It needs a disposable database in ``APP_BUDGET_TEST_DB_URL`` and skips without
one. It works in its own schema and drops it afterwards. Never point the URL at
staging or production.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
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
        Base.metadata.create_all(db)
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
