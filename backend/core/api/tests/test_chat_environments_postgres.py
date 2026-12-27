"""Race two creates of a user's chat environments, on real PostgreSQL row locks (SKY-1406).

Runs only against an explicitly disposable database named by ``APP_BUDGET_TEST_DB_URL``; the test works in its
own schema.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, text

from ...config import app_env
from ...storage.models import Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_environments as routes

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Make the tables in a schema of their own.

    Yields:
        The engine.
    """
    schema = f"chat_environments_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    eng = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(eng, checkfirst=False)
        yield eng
    finally:
        eng.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def test_two_creates_at_the_same_time_keep_the_limit(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """With room for one, only one of two requests gets it, also for a user with no row yet."""
    monkeypatch.setattr(routes, "ENVIRONMENTS_MAX", 1)
    server = FastAPI()

    @server.exception_handler(DomainError)
    async def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error as the app does.

        Args:
            _request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    server.include_router(routes.create_chat_environments_router(job_store=SimpleNamespace(engine=engine)))
    server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    both_counted = threading.Barrier(2)

    @event.listens_for(engine, "after_cursor_execute")
    def _after(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold a request after its count until the other one counted too, when nothing stops that one.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The statement that ran.
            _rest: The other event arguments.
        """
        if "count(" in statement:
            with contextlib.suppress(threading.BrokenBarrierError):
                both_counted.wait(2)

    client = TestClient(server)
    with ThreadPoolExecutor(2) as pool:
        asked = [pool.submit(client.post, "/agent/environments", json={"name": "Web"}) for _ in range(2)]
        answers = [future.result(30) for future in asked]

    assert sorted(answer.status_code for answer in answers) == [201, 409]
    assert len(client.get("/agent/environments").json()["environments"]) == 2
