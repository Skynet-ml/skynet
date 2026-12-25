"""Race the images of chat sandboxes with the deletion of their account, on real PostgreSQL row locks (SKY-1406).

Runs only against an explicitly disposable database named by ``APP_BUDGET_TEST_DB_URL``; each test works in its
own schema.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, event, select, text
from sqlalchemy.orm import Session

from ...config import app_env
from ...sandbox.image_build import BuildResult
from ...service_gateway.agents.chat_box_image import ChatBoxImages
from ...service_gateway.agents.chat_workspace import WorkspaceError
from ...service_gateway.tests.chat_shell_box import fund
from ...service_gateway.tests.test_chat_box_image import DOCKERFILE, Builder, Registry, copy_image, environment
from ...storage.models import Base, ExecutionBudgetModel, ImageBuildModel, UserModel
from ..account_data_service import AccountImageActiveError, delete_account

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
_WAIT_SECONDS = 20.0


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Make the tables and one account in a schema of their own.

    Yields:
        The engine.
    """
    schema = f"chat_image_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    eng = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(eng, checkfirst=False)
        with Session(eng) as session:
            session.add(UserModel(email="alice", name="alice", password_hash="x"))
            session.commit()
        yield eng
    finally:
        eng.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def _images(engine: Engine, builder: Builder) -> ChatBoxImages:
    """Open alice's images.

    Args:
        engine: The database.
        builder: The builder.

    Returns:
        The images.
    """
    services: dict[str, Any] = {
        "builder": lambda: builder,
        "registry": Registry,
        "copier": lambda: copy_image,
        "clock": lambda: 1000.0,
    }
    return ChatBoxImages(engine, "alice", "default", **services)


def _delete(engine: Engine) -> None:
    """Delete alice's account.

    Args:
        engine: The database.
    """
    with Session(engine) as session:
        delete_account(session, "alice", registry_for=lambda: None)
        session.commit()


@pytest.mark.parametrize("funded", [True, False])
def test_a_build_that_meets_a_running_deletion_waits_and_then_does_not_start(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, funded: bool
) -> None:
    """The deletion looked before the budget existed, so the build must find no account.

    Args:
        engine: The database.
        monkeypatch: Gives a new wallet its grant.
        funded: Whether the account has a wallet row, which the deletion could lock.
    """
    if funded:
        fund(engine, 10_000)
    else:
        monkeypatch.setattr("core.billing.budgets.grant_cents", lambda: 10_000)
    looked, asked = threading.Event(), threading.Event()
    deleter = threading.Thread(target=_delete, args=(engine,))

    def after(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold the deletion after its look, until the build asks for the account.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The statement that ran.
            _rest: The other event arguments.
        """
        if (
            threading.current_thread() is deleter
            and "creation_key" in statement
            and "FROM execution_budgets" in statement
            and not looked.is_set()
        ):
            looked.set()
            asked.wait(_WAIT_SECONDS)

    def before(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Note the moment when the build asks for the locked account.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The statement that runs next.
            _rest: The other event arguments.
        """
        if threading.current_thread() is not deleter and "FROM users" in statement and looked.is_set():
            asked.set()

    event.listen(engine, "after_cursor_execute", after)
    event.listen(engine, "before_cursor_execute", before)
    builder = Builder()
    images = _images(engine, builder)
    deleter.start()
    assert looked.wait(_WAIT_SECONDS)

    with pytest.raises(WorkspaceError, match="account"):
        images.resolve(environment(dockerfile=DOCKERFILE), None, threading.Event())

    deleter.join(_WAIT_SECONDS)
    assert not deleter.is_alive()
    assert builder.texts == []
    with Session(engine) as session:
        assert session.scalar(select(UserModel.email)) is None
        assert session.scalars(select(ImageBuildModel)).all() == []


@pytest.mark.parametrize("place", ["build", "save"])
def test_a_deletion_during_the_work_is_refused_until_the_record_is_stored(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """The deletion runs in its own connection while the build or the save waits.

    Args:
        engine: The database.
        monkeypatch: Holds the work.
        place: Where the work waits.
    """
    fund(engine, 10_000)
    builder = Builder()
    images = _images(engine, builder)
    inside, go_on = threading.Event(), threading.Event()
    owner, name = (builder, "build") if place == "build" else (images._store, "save_image_build")
    real = getattr(owner, name)

    def held(*args: Any, **options: Any) -> BuildResult | str:
        """Wait in the middle of the work.

        Args:
            *args: The call.
            **options: Its options.

        Returns:
            What the real call returns.
        """
        inside.set()
        go_on.wait(_WAIT_SECONDS)
        return real(*args, **options)

    monkeypatch.setattr(owner, name, held)
    worker = threading.Thread(target=images.resolve, args=(environment(dockerfile=DOCKERFILE), None, threading.Event()))
    worker.start()
    try:
        assert inside.wait(_WAIT_SECONDS)
        with pytest.raises(AccountImageActiveError):
            _delete(engine)
    finally:
        go_on.set()
        worker.join(_WAIT_SECONDS)

    with Session(engine) as session:
        assert len(session.scalars(select(ImageBuildModel)).all()) == 1
        assert set(session.scalars(select(ExecutionBudgetModel.state))) == {"closed"}
    _delete(engine)
    with Session(engine) as session:
        assert session.scalars(select(ImageBuildModel)).all() == []
