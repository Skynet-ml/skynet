"""Tests for the iPhone registration routes and the life of a registered phone (SKY-1737).

The first part runs over in-memory SQLite. The last part needs PostgreSQL,
because SQLite has no row locks. Point ``APP_DESKTOP_LINK_TEST_DB_URL`` at an
explicitly disposable database to run it.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import app_env, settings
from ...notifications.apns import register_device
from ...storage.models import (
    ApiTokenModel,
    Base,
    DesktopLinkModel,
    DesktopTokenModel,
    MobileDeviceModel,
    UserModel,
)
from ..account_data_service import delete_account
from ..auth import generate_api_token, hash_api_token, refuse_phone_off_list
from ..errors import DomainError
from ..remote_mcp_routes import session_token
from ..routers import desktop_link
from ..routers.account_data import create_account_data_router
from ..routers.desktop_link import _revoke_link, create_desktop_link_router
from ..routers.notifications import create_notifications_router
from .export_rig import download_export
from .test_desktop_link import _bearer, _code, _domain_error_json, _Store
from .test_phone_auth import ALICE, FORMS, _delete, _exchange, _headers, _mac, _phone, _refresh, _set_code, _verify

BOB = "bob@example.test"
TOKEN = "ab" * 32
OTHER_TOKEN = "cd" * 32
PATH = "/notifications/push/devices"
PHONE_ONLY = (403, "auth.phone_session_required")
TEST_DB_URL = app_env("APP_DESKTOP_LINK_TEST_DB_URL")
needs_postgres = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_DESKTOP_LINK_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Engine]:
    """Serve the link, notification and account routes with the real token checks."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    monkeypatch.setattr(desktop_link, "_send_notice", lambda *args: None)
    monkeypatch.setattr(desktop_link, "_limit", lambda *args, **kwargs: None)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add_all([UserModel(email=user, name=user, password_hash="x") for user in (ALICE, BOB)])
    store = _Store(engine)
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    for create in (create_desktop_link_router, create_notifications_router, create_account_data_router):
        app.include_router(create(job_store=store))
    return TestClient(app), engine


def _body(**over: Any) -> dict[str, Any]:
    """Return a registration as the app sends it."""
    return {"token": TOKEN, "environment": "sandbox", "locale": "he-IL", "app_version": "1.0.0"} | over


def _put(client: TestClient, headers: dict[str, str], **over: Any) -> Any:
    """Register a phone."""
    return client.put(PATH, headers=headers, json=_body(**over))


def _bob_phone(client: TestClient, engine: Engine) -> dict[str, Any]:
    """Sign Bob's phone in and return its token pair."""
    _set_code(engine, email=BOB)
    return _phone(client, engine, email=BOB)


def _devices(engine: Engine) -> list[tuple[str, str]]:
    """Return ``(username, token)`` of each stored phone."""
    with Session(engine) as session:
        rows = session.scalars(select(MobileDeviceModel)).all()
        return sorted((row.username, row.token) for row in rows)


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_registers_and_forgets_itself(harness: Any, form: str) -> None:
    """The row holds what the phone sent and its own link; a repeated delete is harmless."""
    client, engine = harness
    pair = _phone(client, engine)
    headers = _headers(form, pair)
    response = _put(client, headers, token=TOKEN.upper())
    assert (response.status_code, response.json()) == (200, {"registered": True})
    with Session(engine) as session:
        row = session.scalars(select(MobileDeviceModel)).one()
        assert (row.username, row.token, row.environment, row.locale, row.app_version, row.link_id) == (
            ALICE,
            TOKEN,
            "sandbox",
            "he-IL",
            "1.0.0",
            pair["link_id"],
        )
    for _ in range(2):
        response = client.delete(PATH, headers=headers)
        assert (response.status_code, response.json()) == (200, {"registered": False})
        assert _devices(engine) == []


def _refused(client: TestClient, engine: Engine, headers: dict[str, str], answer: tuple[int, str]) -> None:
    """Check that a caller can neither register nor delete, and changes nothing."""
    phone = _bearer(_phone(client, engine)["access_token"])
    assert _put(client, phone).status_code == 200
    put, remove = _put(client, headers, token=OTHER_TOKEN), client.delete(PATH, headers=headers)
    assert (put.status_code, _code(put)) == answer
    assert (remove.status_code, _code(remove)) == answer
    assert _devices(engine) == [(ALICE, TOKEN)]


def test_an_api_token_is_refused(harness: Any) -> None:
    """A personal access token has no phone."""
    client, engine = harness
    token = generate_api_token()
    with Session(engine) as session, session.begin():
        session.add(ApiTokenModel(username=ALICE, token_hash=hash_api_token(token), last4=token[-4:]))
    _refused(client, engine, _bearer(token), PHONE_ONLY)


def test_a_web_session_is_refused(harness: Any) -> None:
    """The web app of the same account has no phone."""
    client, engine = harness
    assert settings.backend_auth_secret is not None
    token = session_token(ALICE, settings.backend_auth_secret.get_secret_value())
    _refused(client, engine, _bearer(token), PHONE_ONLY)


@pytest.mark.parametrize("form", FORMS)
def test_a_desktop_token_is_refused(harness: Any, form: str) -> None:
    """The inbox is open to a computer, but these two routes are not."""
    client, engine = harness
    headers = _headers(form, _mac(client, engine))
    assert client.get("/notifications", headers=headers).status_code == 200
    _refused(client, engine, headers, PHONE_ONLY)


def test_no_credential_is_refused(harness: Any) -> None:
    """A caller without a token gets 401."""
    client, engine = harness
    _refused(client, engine, {}, (401, "auth.missing_token"))


def test_a_new_token_of_a_phone_replaces_the_old_one(harness: Any) -> None:
    """One link has one device, and each registration is a new row."""
    client, engine = harness
    headers = _bearer(_phone(client, engine)["access_token"])
    ids = []
    for body in ({}, {"locale": "de"}, {"token": OTHER_TOKEN}):
        assert _put(client, headers, **body).status_code == 200
        with Session(engine) as session:
            ids.append(session.scalars(select(MobileDeviceModel.id)).one())
    assert len(set(ids)) == 3
    assert _devices(engine) == [(ALICE, OTHER_TOKEN)]


def test_a_token_moves_to_the_account_that_registers_it_last(harness: Any) -> None:
    """The first account loses the phone, and its old session cannot delete the new row."""
    client, engine = harness
    alice = _bearer(_phone(client, engine)["access_token"])
    bob = _bearer(_bob_phone(client, engine)["access_token"])
    assert _put(client, alice).status_code == 200
    assert _put(client, bob).status_code == 200
    assert _devices(engine) == [(BOB, TOKEN)]
    assert client.delete(PATH, headers=alice).status_code == 200
    assert _devices(engine) == [(BOB, TOKEN)]


def test_another_user_cannot_read_or_delete_a_device(harness: Any) -> None:
    """No answer names another account's phone, and a delete touches only the caller's."""
    client, engine = harness
    alice = _bearer(_phone(client, engine)["access_token"])
    bob = _bearer(_bob_phone(client, engine)["access_token"])
    assert _put(client, alice).status_code == 200
    assert download_export(client, headers=bob).json()["mobile_devices"] == []
    assert client.get(PATH, headers=bob).status_code in (403, 404, 405)
    assert client.delete(PATH, headers=bob).status_code == 200
    assert _devices(engine) == [(ALICE, TOKEN)]


def test_the_export_names_the_phone_without_its_token(harness: Any) -> None:
    """The token addresses the phone at Apple, so it stays out."""
    client, engine = harness
    pair = _phone(client, engine)
    headers = _bearer(pair["access_token"])
    _put(client, headers)
    export = download_export(client, headers=headers)
    [device] = export.json()["mobile_devices"]
    assert device.pop("created_at")
    assert device == {
        "environment": "sandbox",
        "locale": "he-IL",
        "app_version": "1.0.0",
        "link_id": pair["link_id"],
        "last_used_at": None,
    }
    assert TOKEN not in export.text


@pytest.mark.parametrize("end", ["sign-out", "settings", "refresh reuse", "replayed code", "new sign-in", "deletion"])
def test_the_end_of_a_link_removes_its_phone(harness: Any, end: str) -> None:
    """Each way that ends a phone link takes the device away and leaves other phones."""
    client, engine = harness
    bob = _bearer(_bob_phone(client, engine)["access_token"])
    assert _put(client, bob, token=OTHER_TOKEN).status_code == 200
    approved, verifier = _verify(client, engine, device_hash="a" * 64)
    code = approved.json()["code"]
    pair = _exchange(client, code, verifier).json()
    headers = _bearer(pair["access_token"])
    assert _put(client, headers).status_code == 200
    if end == "sign-out":
        assert client.post("/desktop/link/revoke", json={"token": pair["access_token"]}).status_code == 200
    elif end == "settings":
        assert settings.backend_auth_secret is not None
        web = _bearer(session_token(ALICE, settings.backend_auth_secret.get_secret_value()))
        assert client.delete(f"/settings/desktop-links/{pair['link_id']}", headers=web).status_code == 204
    elif end == "refresh reuse":
        assert _refresh(client, pair["refresh_token"], "r" * 32).status_code == 200
        assert _code(_refresh(client, pair["refresh_token"], "s" * 32)) == "desktop.link_revoked"
    elif end == "replayed code":
        assert _code(_exchange(client, code, verifier)) == "desktop.invalid_grant"
    elif end == "new sign-in":
        _phone(client, engine, device_hash="a" * 64)
    else:
        assert _delete(client, headers, code=_set_code(engine, "222222")).status_code == 200
    assert _devices(engine) == [(BOB, OTHER_TOKEN)]
    assert _put(client, headers).status_code == 401
    assert _devices(engine) == [(BOB, OTHER_TOKEN)]


def test_a_link_that_ended_after_the_token_check_registers_nothing(harness: Any) -> None:
    """The registration checks the link again under its lock."""
    client, engine = harness
    pair = _phone(client, engine)
    values = {"token": TOKEN, "environment": "production", "locale": "en", "app_version": None}
    with Session(engine) as session:
        assert not register_device(session, "dl_unknown", ALICE, **values)
        assert not register_device(session, pair["link_id"], BOB, **values)
        _revoke_link(session, pair["link_id"], datetime.now(UTC))
        assert not register_device(session, pair["link_id"], ALICE, **values)
    assert _devices(engine) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"token": "../../3/device/" + "ab" * 10},
        {"token": "abc" * 11},
        {"token": "ab" * 200},
        {"token": ""},
        {"environment": "staging"},
        {"locale": "../he"},
        {"locale": ""},
        {"app_version": "1\n2"},
    ],
)
def test_a_bad_registration_is_refused(harness: Any, bad: dict[str, str]) -> None:
    """Only hex goes into Apple's URL, and only known values into the row."""
    client, engine = harness
    headers = _bearer(_phone(client, engine)["access_token"])
    assert _put(client, headers, **bad).status_code == 422
    assert _devices(engine) == []


def test_a_database_failure_names_no_token(harness: Any) -> None:
    """The error that reaches the log has neither the token nor a cause that holds it."""
    client, engine = harness
    headers = _bearer(_phone(client, engine)["access_token"])
    Base.metadata.tables["mobile_devices"].drop(engine)
    with pytest.raises(RuntimeError) as caught:
        _put(client, headers)
    assert TOKEN not in str(caught.value)
    assert caught.value.__suppress_context__


# --- PostgreSQL row locks ---


@pytest.fixture
def database() -> Iterator[Engine]:
    """Create every table in a fresh PostgreSQL schema and drop it after."""
    schema = f"mobile_devices_test_{uuid4().hex}"
    assert TEST_DB_URL is not None
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"}, pool_size=10)
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _link(engine: Engine, link_id: str, username: str) -> None:
    """Store an account, when it is new, with a live phone link."""
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        if session.get(UserModel, username) is None:
            session.add(UserModel(email=username, name=username, password_hash="x"))
        session.add(
            DesktopLinkModel(
                id=link_id,
                username=username,
                device_name="iPhone",
                scopes="phone",
                client_kind="phone",
                absolute_expires_at=now + timedelta(days=365),
            )
        )
        session.add(
            DesktopTokenModel(
                token_hash=f"hash-{link_id}", link_id=link_id, kind="refresh", expires_at=now + timedelta(days=30)
            )
        )


def _register(engine: Engine, link_id: str, username: str, token: str) -> bool:
    """Register a token in its own transaction."""
    with Session(engine) as session:
        done = register_device(
            session, link_id, username, token=token, environment="production", locale="en", app_version=None
        )
        session.commit()
        return done


def _race(*calls: Callable[[], Any]) -> list[Any]:
    """Run each call in its own thread at the same moment and return the results or the errors."""
    results: list[Any] = [None] * len(calls)
    start = threading.Barrier(len(calls))

    def run(index: int) -> None:
        """Make one call."""
        start.wait(timeout=10)
        try:
            results[index] = calls[index]()
        except OperationalError as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=(index,)) for index in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


@needs_postgres
def test_one_new_token_from_many_accounts_has_one_owner(database: Engine) -> None:
    """Accounts that register the same token at once all succeed, and the last one keeps it."""
    users = [f"user{number}@example.test" for number in range(6)]
    for user in users:
        _link(database, f"dl_{user}", user)
    for number in range(8):
        token = f"{number:02x}" * 32
        results = _race(
            *[lambda user=user, token=token: _register(database, f"dl_{user}", user, token) for user in users]
        )
        assert results == [True] * 6
        devices = _devices(database)
        assert [stored for _, stored in devices].count(token) == 1


@needs_postgres
def test_two_phones_that_swap_tokens_do_not_deadlock(database: Engine) -> None:
    """Each phone takes the row that the other one has."""
    _link(database, "dl_a", ALICE)
    _link(database, "dl_b", BOB)
    for _ in range(25):
        assert _register(database, "dl_a", ALICE, TOKEN)
        assert _register(database, "dl_b", BOB, OTHER_TOKEN)
        assert _race(
            lambda: _register(database, "dl_a", ALICE, OTHER_TOKEN),
            lambda: _register(database, "dl_b", BOB, TOKEN),
        ) == [True, True]
        assert len({token for _, token in _devices(database)}) == len(_devices(database))


@needs_postgres
def test_a_registration_and_a_revoke_leave_no_phone(database: Engine) -> None:
    """The revoke wins in each order."""

    def revoke(link_id: str) -> None:
        """End the link."""
        with Session(database) as session, session.begin():
            _revoke_link(session, link_id, datetime.now(UTC))

    for number in range(20):
        link_id = f"dl_{number}"
        _link(database, link_id, ALICE)
        results = _race(
            lambda link_id=link_id: _register(database, link_id, ALICE, TOKEN), lambda link_id=link_id: revoke(link_id)
        )
        assert isinstance(results[0], bool)
        assert _devices(database) == []


@needs_postgres
def test_a_registration_and_an_account_deletion_leave_no_phone(database: Engine) -> None:
    """The deletion takes the link first, so no phone outlives the account."""

    def erase() -> None:
        """Delete Alice's account."""
        with Session(database) as session, session.begin():
            delete_account(session, ALICE)

    for number in range(8):
        link_id = f"dl_{number}"
        _link(database, link_id, ALICE)
        results = _race(lambda link_id=link_id: _register(database, link_id, ALICE, TOKEN), erase)
        assert isinstance(results[0], bool), results
        assert results[1] is None, results
        assert _devices(database) == []
