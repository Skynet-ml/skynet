"""Tests for look mods: save, on/off through the theme slot, delete and limits.

The routes run over an in-memory database with the mods and theme routers
mounted, so a mod's on state and the custom theme slot are checked together.
The linked Mac app tests use a second app as the hosted site, so no network
call runs. The race tests need a disposable PostgreSQL database.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, func, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool, StaticPool

from ...config import app_env, settings
from ...local import hosted_link
from ...service_gateway.agents.generalist import _ALWAYS_TOOLS, _SAFE_MUTATIONS, _needs_approval
from ...storage.models import AppThemePreferenceModel, Base, UserModModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import mods as mods_router
from ..routers.app_theme import create_app_theme_router
from ..routers.mods import create_mods_router

_USER = "mods-user@example.com"
_OTHER = "mods-other@example.com"
_PG_URL = app_env("APP_BUDGET_TEST_DB_URL")
_LOOK = {
    "label": "Ocean night",
    "light": {"surface_0": "#f7f3ea", "text_primary": "#1b1a17"},
    "dark": {"surface_0": "#0f1720", "text_primary": "#f2efe8"},
    "roles": {"accent": "#3fa7d6"},
}


def _app_client(engine: Engine, user: Callable[[], str] = lambda: _USER) -> TestClient:
    """Mount the mods and theme routers over one database.

    Args:
        engine: The database with the app tables.
        user: Returns the signed-in user of the next request.

    Returns:
        A test client that shows a server error as a 500 reply.
    """
    store = SimpleNamespace(engine=engine)
    app = FastAPI()
    app.include_router(create_mods_router(job_store=store))
    app.include_router(create_app_theme_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=user(), role="user", groups=()
    )

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: Any, exc: DomainError) -> JSONResponse:
        """Mirror the app envelope."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def engine() -> Engine:
    """Provide an in-memory database with the app tables.

    Returns:
        The engine.
    """
    db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(db)
    return db


@pytest.fixture
def client(engine: Engine) -> TestClient:
    """Mount the routers over the in-memory database.

    Args:
        engine: The test database.

    Returns:
        A test client signed in as one user.
    """
    return _app_client(engine)


class _LinkedMac:
    """A linked Mac app, and a second app that stands in for the hosted site."""

    def __init__(self, engine: Engine, hosted_engine: Engine) -> None:
        """Mount both apps.

        Args:
            engine: The Mac app's own database.
            hosted_engine: The hosted site's database.
        """
        self.engine = engine
        self.client = _app_client(engine)
        self.hosted = _app_client(hosted_engine)
        self.calls: list[tuple[str, str]] = []
        self.failure: DomainError | None = None

    def request(
        self,
        engine: Engine,
        _username: str,
        method: str,
        path: str,
        body: Any = None,
        *,
        absent_code: str | None = None,
        keep_client_status: bool = False,
    ) -> Any:
        """Answer as ``hosted_link.hosted_request`` does, from the hosted app.

        Args:
            engine: The caller's database.
            method: The HTTP verb.
            path: The hosted path.
            body: The JSON body.
            absent_code: The 404 code that gives ``None``.
            keep_client_status: Keep a hosted 4xx status.

        Returns:
            The JSON body, or ``None`` for an ``absent_code`` 404.

        Raises:
            DomainError: The set failure, or ``hosted_link.failed`` for a hosted error.
        """
        self.calls.append((method, path))
        assert isinstance(engine.pool, QueuePool)
        assert engine.pool.checkedout() == 0, "a database session is open during the hosted call"
        if self.failure is not None:
            raise self.failure
        reply = self.hosted.request(method, path, json=body)
        if reply.is_success:
            return reply.json()
        if absent_code is not None and reply.status_code == 404 and reply.json().get("code") == absent_code:
            return None
        keep = keep_client_status and reply.status_code < 500
        raise DomainError("hosted_link.failed", status=reply.status_code if keep else 502)

    def local_rows(self) -> int:
        """Count the mods and themes in the Mac app's own database.

        Returns:
            The number of rows.
        """
        with Session(self.engine) as session:
            return sum(
                session.scalar(select(func.count()).select_from(model)) or 0
                for model in (UserModModel, AppThemePreferenceModel)
            )


@pytest.fixture
def mac(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _LinkedMac:
    """Link a Mac app to a hosted app that has its own database.

    Args:
        engine: The hosted database.
        tmp_path: Holds the Mac app's database file, which gives it a real connection pool.
        monkeypatch: Pytest fixture that stubs the hosted link.

    Returns:
        The linked pair.
    """
    mac_engine = create_engine(f"sqlite:///{tmp_path / 'mac.db'}")
    Base.metadata.create_all(mac_engine)
    linked = _LinkedMac(mac_engine, engine)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(hosted_link, "link_status", lambda db, _user: object() if db is mac_engine else None)
    monkeypatch.setattr(hosted_link, "hosted_request", linked.request)
    return linked


@pytest.fixture
def pg_client() -> Iterator[TestClient]:
    """Mount the routers over a new PostgreSQL schema, dropped at the end.

    Yields:
        A test client signed in as one user.
    """
    schema = f"mods_test_{uuid4().hex}"
    admin = create_engine(str(_PG_URL))
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(str(_PG_URL), pool_size=10, connect_args={"options": f"-csearch_path={schema}"})
    try:
        tables = [Base.metadata.tables[model.__tablename__] for model in (UserModModel, AppThemePreferenceModel)]
        Base.metadata.create_all(engine, tables=tables)
        yield _app_client(engine)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _write(client: TestClient, name: str = "ocean-night", **extra: Any) -> Any:
    """Save a mod through the ``write_mod`` route.

    Args:
        client: The test client.
        name: The mod's name.
        **extra: More request fields.

    Returns:
        The response.
    """
    return client.post("/agent/mods", json={"name": name, "look": _LOOK, **extra})


def _mods(client: TestClient) -> list[dict[str, Any]]:
    """List the mods.

    Args:
        client: The test client.

    Returns:
        The mod summaries.
    """
    return client.get("/agent/mods").json()["mods"]


def test_write_saves_and_turns_the_mod_on(client: TestClient) -> None:
    """A new mod applies its look by default and shows as on."""
    reply = _write(client, description="Deep blue at night.")
    assert reply.status_code == 200
    body = reply.json()
    theme = body["client_patch"]["custom_theme"]
    assert theme["label"] == "Ocean night"
    assert client.get("/account/app-theme").json()["custom_theme"] == theme
    [mod] = _mods(client)
    assert mod["name"] == "ocean-night"
    assert mod["on"] is True
    assert mod["description"] == "Deep blue at night."


def test_write_without_enable_leaves_the_colors(client: TestClient) -> None:
    """``enable: false`` only saves the mod."""
    body = _write(client, enable=False).json()
    assert "client_patch" not in body
    assert client.get("/account/app-theme").json()["custom_theme"] is None
    assert _mods(client)[0]["on"] is False


def test_a_new_theme_or_remove_colors_turns_the_mod_off(client: TestClient) -> None:
    """The slot decides the on state: another theme or a clear turns the mod off."""
    _write(client)
    client.post("/agent/app-theme", json={**_LOOK, "label": "Other", "roles": {"accent": "#ff7a59"}})
    assert _mods(client)[0]["on"] is False
    client.post("/agent/mods/enabled", json={"name": "ocean-night", "enabled": True})
    assert _mods(client)[0]["on"] is True
    client.delete("/account/app-theme")
    assert _mods(client)[0]["on"] is False


def test_saving_an_enabled_mod_rewrites_the_colors(client: TestClient) -> None:
    """A change to an enabled mod's look keeps it on with the new colors."""
    _write(client)
    body = client.post(
        "/agent/mods", json={"name": "ocean-night", "look": {**_LOOK, "label": "Ocean dawn"}, "enable": False}
    ).json()
    assert body["client_patch"]["custom_theme"]["label"] == "Ocean dawn"
    assert _mods(client)[0]["on"] is True


def test_disable_clears_only_this_mods_look(client: TestClient) -> None:
    """Turning off a mod that is not on leaves the colors alone."""
    _write(client)
    _write(client, "sunset", look={**_LOOK, "label": "Sunset"}, enable=False)
    body = client.post("/agent/mods/enabled", json={"name": "sunset", "enabled": False}).json()
    assert "client_patch" not in body
    assert client.get("/account/app-theme").json()["custom_theme"]["label"] == "Ocean night"
    body = client.post("/agent/mods/enabled", json={"name": "ocean-night", "enabled": False}).json()
    assert body["client_patch"] == {"custom_theme": None}
    assert client.get("/account/app-theme").json()["custom_theme"] is None


def test_delete_of_the_mod_that_is_on_clears_the_colors(client: TestClient) -> None:
    """Deleting the mod that is on brings back the app's own colors."""
    _write(client)
    body = client.post("/agent/mods/delete", json={"name": "ocean-night"}).json()
    assert body == {"ok": True, "client_patch": {"custom_theme": None}}
    assert _mods(client) == []
    assert client.get("/account/app-theme").json()["custom_theme"] is None


def test_unknown_mod_is_a_404(client: TestClient) -> None:
    """A name with no mod gets a 404 that names the field."""
    reply = client.post("/agent/mods/enabled", json={"name": "missing", "enabled": True})
    assert reply.status_code == 404
    assert reply.json()["params"] == {"field": "name"}


@pytest.mark.parametrize("name", ["Ocean", "-ocean", "ocean night", "x" * 41])
def test_bad_names_are_refused(client: TestClient, name: str) -> None:
    """Names must be lowercase letters, digits and dashes, 40 characters at most."""
    assert _write(client, name).status_code == 422


def test_the_limit_is_twenty_mods(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new mod past the limit is refused; an update of an existing one is not."""
    monkeypatch.setattr(mods_router, "MOD_LIMIT", 2)
    assert _write(client, "a", enable=False).status_code == 200
    assert _write(client, "b", enable=False).status_code == 200
    reply = _write(client, "c", enable=False)
    assert reply.status_code == 422
    assert reply.json()["params"] == {"field": "mod_limit"}
    assert _write(client, "a", enable=False).status_code == 200


def test_refused_look_names_the_pair(client: TestClient) -> None:
    """Text too close to the page color is refused like ``set_app_theme``."""
    look = {**_LOOK, "dark": {"surface_0": "#101010", "text_primary": "#151515"}}
    reply = _write(client, look=look)
    assert reply.status_code == 422
    assert reply.json()["code"] == "agent_settings.invalid_value"


def test_only_the_mod_turned_on_shows_as_on(client: TestClient) -> None:
    """Two mods with the same look and label do not share the on state."""
    _write(client, "one")
    _write(client, "two", enable=False)
    assert {mod["name"]: mod["on"] for mod in _mods(client)} == {"one": True, "two": False}
    body = client.post("/agent/mods/enabled", json={"name": "two", "enabled": False}).json()
    assert "client_patch" not in body
    client.post("/agent/mods/enabled", json={"name": "two", "enabled": True})
    assert {mod["name"]: mod["on"] for mod in _mods(client)} == {"one": False, "two": True}


def test_a_replaced_mod_comes_back_in_the_result(client: TestClient) -> None:
    """The result of an update holds the old mod, and that is enough to restore it."""
    assert "replaced" not in _write(client, description="First.", version="1.0.0").json()
    before = client.get("/account/app-theme").json()
    changed = _write(client, version="2.0.0", look={**_LOOK, "label": "Dawn", "roles": {"accent": "#ff7a59"}})
    replaced = changed.json()["replaced"]
    assert replaced == {"version": "1.0.0", "description": "First.", "look": {**_LOOK, "contrast": "normal"}}
    _write(client, **replaced)
    assert client.get("/account/app-theme").json() == before


def test_a_user_cannot_reach_the_mods_of_another_user(engine: Engine) -> None:
    """A second user does not see, enable or delete the first user's mod."""
    owner, other = _app_client(engine), _app_client(engine, lambda: _OTHER)
    _write(owner)
    assert _mods(other) == []
    for path, body in (("enabled", {"enabled": True}), ("enabled", {"enabled": False}), ("delete", {})):
        assert other.post(f"/agent/mods/{path}", json={"name": "ocean-night", **body}).status_code == 404
    assert other.get("/account/app-theme").json()["custom_theme"] is None
    assert _mods(owner)[0]["on"] is True
    # The same name is free for the second user and leaves the first user's mod alone.
    assert "replaced" not in _write(other, look={**_LOOK, "label": "Mine"}).json()
    assert _mods(owner)[0]["label"] == "Ocean night"


@pytest.mark.parametrize("action", ["write", "delete"])
def test_a_failed_color_change_keeps_the_mod_as_it_was(engine: Engine, client: TestClient, action: str) -> None:
    """The mod and the colors change together or not at all."""
    _write(client)
    before = (_mods(client), client.get("/account/app-theme").json())

    def fail(*_args: Any) -> None:
        """Fail the color change."""
        raise RuntimeError("the theme row cannot change")

    events = ("before_update", "before_delete")
    for name in events:
        event.listen(AppThemePreferenceModel, name, fail)
    try:
        if action == "write":
            reply = _write(client, look={**_LOOK, "label": "Dawn"})
        else:
            reply = client.post("/agent/mods/delete", json={"name": "ocean-night"})
    finally:
        for name in events:
            event.remove(AppThemePreferenceModel, name, fail)
    assert reply.status_code == 500
    assert (_mods(client), client.get("/account/app-theme").json()) == before


def test_linked_mac_app_keeps_mods_and_colors_in_the_hosted_account(mac: _LinkedMac) -> None:
    """Each tool makes one hosted call, and nothing stays in the Mac app's database."""
    theme = _write(mac.client).json()["client_patch"]["custom_theme"]
    assert mac.calls == [("POST", "/agent/mods")]
    assert _mods(mac.client) == _mods(mac.hosted)
    assert mac.hosted.get("/account/app-theme").json()["custom_theme"] == theme

    mac.calls.clear()
    off = mac.client.post("/agent/mods/enabled", json={"name": "ocean-night", "enabled": False}).json()
    assert off["client_patch"] == {"custom_theme": None}
    assert mac.client.post("/agent/mods/delete", json={"name": "ocean-night"}).json() == {"ok": True}
    assert mac.calls == [("POST", "/agent/mods/enabled"), ("POST", "/agent/mods/delete")]
    assert _mods(mac.hosted) == []
    assert mac.local_rows() == 0


def test_linked_mac_app_reports_hosted_refusals(mac: _LinkedMac, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing mod and a full account give the same errors as on hosted."""
    for path, body in (("enabled", {"enabled": True}), ("delete", {})):
        reply = mac.client.post(f"/agent/mods/{path}", json={"name": "missing", **body})
        assert reply.status_code == 404
        assert reply.json() == {"code": "agent_settings.invalid_value", "params": {"field": "name"}}
    monkeypatch.setattr(mods_router, "MOD_LIMIT", 0)
    reply = _write(mac.client)
    assert reply.status_code == 422
    assert reply.json()["params"] == {"field": "mod_limit"}
    assert mac.local_rows() == 0


def test_linked_mac_app_changes_nothing_when_hosted_is_unreachable(mac: _LinkedMac) -> None:
    """With no connection each tool gives the clear link error, not a local copy."""
    _write(mac.client)
    mac.failure = DomainError("hosted_link.unreachable", status=503)
    replies = [
        mac.client.get("/agent/mods"),
        _write(mac.client, "second"),
        mac.client.post("/agent/mods/enabled", json={"name": "ocean-night", "enabled": False}),
        mac.client.post("/agent/mods/delete", json={"name": "ocean-night"}),
    ]
    assert [(reply.status_code, reply.json()["code"]) for reply in replies] == [(503, "hosted_link.unreachable")] * 4
    assert mac.local_rows() == 0
    mac.failure = None
    assert [(mod["name"], mod["on"]) for mod in _mods(mac.client)] == [("ocean-night", True)]


def test_linked_mac_app_keeps_mods_locally_when_hosted_has_no_route(mac: _LinkedMac) -> None:
    """A hosted site without the mod routes leaves the mods in the Mac app, as for the theme."""
    mac.failure = DomainError("hosted_link.failed", status=404)
    _write(mac.client)
    assert _mods(mac.client)[0]["on"] is True
    assert mac.local_rows() == 2


@pytest.mark.skipif(
    not _PG_URL or not _PG_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
def test_parallel_saves_do_not_fail_or_pass_the_limit(pg_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Eight saves at once: one new name, the last free place, and the empty theme slot."""

    def at_once(send: Callable[[int], Any]) -> list[int]:
        """Send eight requests at the same time.

        Args:
            send: Sends the request with this index.

        Returns:
            The sorted status codes.
        """
        barrier = Barrier(8)

        def one(index: int) -> int:
            """Wait for the others, then send one request."""
            barrier.wait()
            return send(index).status_code

        with ThreadPoolExecutor(8) as pool:
            return sorted(pool.map(one, range(8)))

    theme = _write(pg_client, "seed").json()["client_patch"]["custom_theme"]
    pg_client.delete("/account/app-theme")
    assert at_once(lambda _i: pg_client.put("/account/app-theme", json=theme)) == [200] * 8
    assert at_once(lambda _i: _write(pg_client, "same")) == [200] * 8
    monkeypatch.setattr(mods_router, "MOD_LIMIT", 3)
    assert at_once(lambda i: _write(pg_client, f"new-{i}")) == [200] + [422] * 7
    assert len(_mods(pg_client)) == 3
    assert sum(mod["on"] for mod in _mods(pg_client)) == 1


def test_tools_are_agent_routes_with_the_right_approvals() -> None:
    """The four tools are agent tools; on/off and delete ask outside Full access."""
    app = FastAPI()
    app.include_router(create_mods_router(job_store=SimpleNamespace(engine=None)))
    agent_ops = {
        op["operationId"]
        for path in app.openapi()["paths"].values()
        for op in path.values()
        if "agent" in op.get("tags", [])
    }
    assert agent_ops == {"list_mods", "write_mod", "set_mod_enabled", "delete_mod"}
    assert agent_ops <= _ALWAYS_TOOLS
    assert "write_mod" in _SAFE_MUTATIONS
    assert _needs_approval("write_mod", "auto") is False
    for tool in ("set_mod_enabled", "delete_mod"):
        assert _needs_approval(tool, "auto") is True
        assert _needs_approval(tool, "full_access") is False
