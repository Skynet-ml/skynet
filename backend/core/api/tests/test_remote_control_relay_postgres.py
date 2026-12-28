"""Tests for the relay with two API processes, real PostgreSQL and one Redis (SKY-1700).

Each copy is a process of its own, so a test can kill it, and its log is a
file. Point ``APP_DESKTOP_LINK_TEST_DB_URL`` at an explicitly disposable database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ...config import app_env
from ...remote_control.relay import Phone, RedisStore, WireMessage, _save_audit
from ...storage.models import Base, RemoteAuditModel, RemoteComputerModel, RemotePhoneModel
from ..account_data_service import delete_account
from ..app import _graceful_shutdown_handler
from ..routers.desktop_link import create_desktop_link_router
from .test_desktop_link import _Store
from .test_remote_control_registry import ALICE, _add_users, _phone_link, _web
from .test_remote_control_relay import (
    MARKER,
    REDIS_SERVER,
    Channel,
    Home,
    RedisServer,
    Sse,
    SseError,
    _keys,
    free_port,
    http,
    redis_dump,
    redis_process,
    redis_server,
    relay_app,
)

__all__ = ["_keys", "redis_process", "redis_server"]

_PG_URL = app_env("APP_DESKTOP_LINK_TEST_DB_URL")
pytestmark = [
    pytest.mark.skipif(
        not _PG_URL or not _PG_URL.startswith("postgresql"),
        reason="Set APP_DESKTOP_LINK_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
    ),
    pytest.mark.skipif(REDIS_SERVER is None, reason="redis-server is not installed"),
]
_BACKEND = Path(__file__).parents[3]
# Fewer connections than streams: a stream that held one would stop the others.
_POOL = 2
# Both copies read what the other one stored.
_VAULT_KEY = Fernet.generate_key().decode()


def serve() -> None:
    """Run one API copy. The parent process gives the addresses."""
    # Everything that any library logs must be free of messages.
    logging.basicConfig(level=logging.DEBUG)
    engine = create_engine(os.environ["RELAY_TEST_DB"], pool_size=_POOL, max_overflow=0, pool_timeout=30)
    app = relay_app(engine, RedisStore(os.environ["RELAY_TEST_REDIS"]))
    app.include_router(create_desktop_link_router(job_store=_Store(engine)))
    router_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(served: FastAPI) -> AsyncGenerator[None]:
        """Install the real stop handler, as the app does."""
        original = signal.getsignal(signal.SIGTERM)
        end = partial(_graceful_shutdown_handler, None, asyncio.get_running_loop(), lambda then, since: then())
        signal.signal(signal.SIGTERM, partial(end, original))
        async with router_lifespan(served):
            yield

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["RELAY_TEST_PORT"]), log_level="debug")


class CopyProcess:
    """One API copy as a process."""

    def __init__(self, database: str, redis_url: str, log: Path) -> None:
        """Start the copy; :meth:`wait` returns when it answers."""
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.log = log
        self._env = {
            **os.environ,
            "RELAY_TEST_DB": database,
            "RELAY_TEST_REDIS": redis_url,
            "RELAY_TEST_PORT": str(self.port),
            "BYOK_VAULT_KEY": _VAULT_KEY,
            "BACKEND_AUTH_SECRET": "test-backend-auth-secret-0123456789",
        }
        self.start()

    def start(self) -> None:
        """Start the process on its port."""
        code = f"from {__name__} import serve; serve()"
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-c", code], cwd=_BACKEND, env=self._env, stdout=log, stderr=log
            )

    def wait(self) -> None:
        """Wait until the copy answers."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            assert self.process.poll() is None, self.log.read_text()[-2000:]
            try:
                httpx.get(self.url, trust_env=False)
                return
            except httpx.HTTPError:
                time.sleep(0.1)
        pytest.fail("the API copy did not start")

    def kill(self) -> None:
        """End the process with no chance to clean up."""
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """Return a schema of its own in the test database."""
    assert _PG_URL is not None
    schema = f"relay_test_{uuid4().hex}"
    admin = create_engine(_PG_URL)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = make_url(_PG_URL).update_query_dict({"options": f"-csearch_path={schema},public"})
    engine = create_engine(url)
    try:
        Base.metadata.create_all(engine)
        _add_users(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture(scope="module")
def copies(
    engine: Engine, redis_process: RedisServer, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[list[CopyProcess]]:
    """Return two API processes for the module."""
    folder = tmp_path_factory.mktemp("copies")
    database = engine.url.update_query_dict({"application_name": "relay_copy"}).render_as_string(hide_password=False)
    started = [CopyProcess(database, redis_process.url, folder / f"copy{n}.log") for n in range(2)]
    try:
        for copy in started:
            copy.wait()
        yield started
    finally:
        for copy in started:
            copy.kill()


@pytest.fixture
async def home(engine: Engine, copies: list[CopyProcess], redis_server: RedisServer) -> AsyncIterator[Home]:
    """Return a paired home on the two processes."""
    for copy in copies:
        if copy.process.poll() is not None:
            copy.start()
            copy.wait()
    with Session(engine) as session, session.begin():
        session.execute(text("DELETE FROM remote_phones"))
        session.execute(text("DELETE FROM desktop_links"))
    async with http() as client:
        yield Home(engine, client, copies[0].url, copies[1].url)


async def _streams_on(home: Home, copy: str) -> tuple[Sse, Sse]:
    """Open both streams on one copy."""
    computer, phone = await home.computer(copy), await home.reader(copy)
    await computer.next("ready")
    await computer.next("phone_connected")
    await phone.next("ready")
    return computer, phone


@pytest.mark.parametrize("with_redis", [True, False], ids=["redis", "no redis"])
async def test_a_revoke_on_another_copy_closes_both_streams(
    home: Home, redis_server: RedisServer, with_redis: bool
) -> None:
    """The person unlinks the computer on copy B, and both streams on copy A end within 5 seconds."""
    computer, phone = await _streams_on(home, home.first)
    if not with_redis:
        redis_server.stop()
        assert await home.command(home.stop_command()) == (503, "remote.unavailable")
    started = time.monotonic()
    response = await home.client.delete(f"{home.second}/settings/desktop-links/{home.mac.id}", headers=_web())
    assert response.status_code in {200, 204}, response.text
    codes = await asyncio.gather(computer.next("closed"), phone.next("closed"))
    assert [code["code"] for code in codes] == ["desktop.link_revoked", "remote.computer_signed_out"]
    assert time.monotonic() - started < 5
    await asyncio.wait_for(asyncio.gather(computer.ended.wait(), phone.ended.wait()), 2)


@pytest.mark.parametrize("with_redis", [True, False], ids=["redis", "no redis"])
async def test_a_phone_removed_on_the_web_is_closed_and_named(
    home: Home, redis_server: RedisServer, with_redis: bool
) -> None:
    """The stream of the phone ends. The computer stays, and it gets the removal."""
    computer, phone = await _streams_on(home, home.first)
    if not with_redis:
        redis_server.stop()
    started = time.monotonic()
    url = f"{home.second}/remote-control/phones/{home.pairing}"
    assert (await home.client.delete(url, headers=_web())).status_code == 204
    closed, removed = await asyncio.gather(phone.next("closed"), computer.next("removed_phones"))
    assert closed == {"code": "remote.not_paired"}
    assert removed["removed_phones"] == [home.names]
    assert time.monotonic() - started < 5
    assert not computer.ended.is_set()
    with Session(home.engine) as session:
        assert session.get_one(RemotePhoneModel, home.pairing).removal_confirmed_at is None


@pytest.mark.parametrize("by", ["web", "phone"])
async def test_the_removal_of_a_computer_on_another_copy_closes_both_streams(home: Home, by: str) -> None:
    """A person removes the computer on copy B. Both streams on copy A end within 5 seconds, and no call works."""
    computer, phone = await _streams_on(home, home.first)
    with Session(home.engine) as session:
        removal_id = session.get_one(RemoteComputerModel, (ALICE, home.key.id)).removal_id
    headers = _web() if by == "web" else home.phone.headers
    started = time.monotonic()
    response = await home.client.delete(f"{home.second}/remote-control/computers/{removal_id}", headers=headers)
    assert response.status_code == 204, response.text
    codes = await asyncio.gather(computer.next("closed"), phone.next("closed"))
    assert [code["code"] for code in codes] == ["remote.computer_not_found", "remote.phone_control_off"]
    assert time.monotonic() - started < 5
    assert await home.command(home.stop_command()) == (409, "remote.phone_control_off")
    # The link lost the scope, so the program on the computer cannot come back by itself.
    assert await home.answer() == "desktop.scope_missing"
    with pytest.raises(SseError) as refused:
        await home.computer()
    assert refused.value.answer == (403, "desktop.scope_missing")


async def test_a_silent_database_closes_the_streams(home: Home) -> None:
    """A check with no answer for 5 seconds ends each stream, and the devices can connect again after it."""
    computer, phone = await _streams_on(home, home.first)
    with home.engine.connect() as blocker:
        blocker.execute(text("LOCK TABLE remote_computers IN ACCESS EXCLUSIVE MODE"))
        started = time.monotonic()
        codes = await asyncio.gather(computer.next("closed", 9), phone.next("closed", 9))
        assert codes == [{"code": "remote.unavailable"}] * 2
        # At most 3 seconds until the next check, and then its 5 seconds.
        assert 4.9 < time.monotonic() - started < 8.5
        blocker.rollback()
    computer = await home.computer(home.first, computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True


async def test_open_streams_hold_no_database_connection(home: Home) -> None:
    """More streams than connections stay open, and each request still gets one."""
    phones = [home.phone, *(_phone_link(home.engine) for _ in range(4))]
    for phone in phones[1:]:
        home.pair(phone)
    computer = await home.computer()
    streams = [await home.reader(home.first, phone=phone) for phone in phones]
    assert len(streams) + 1 > _POOL
    held = 0
    for _ in range(40):
        with home.engine.connect() as connection:
            held += connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'relay_copy' "
                    "AND state <> 'idle' AND state_change < now() - interval '200 ms'"
                )
            ).scalar_one()
        await asyncio.sleep(0.1)
    assert held == 0
    assert await home.command(home.stop_command("hello"), copy=home.first) == (200, 1)
    assert not computer.ended.is_set()
    assert not any(stream.ended.is_set() for stream in streams)


async def test_a_marker_text_is_nowhere_on_the_server(
    home: Home, copies: list[CopyProcess], redis_server: RedisServer
) -> None:
    """No row, log line, answer or Redis value has the text, also after faulty calls."""
    computer, phone = await _streams_on(home, home.first)
    assert await home.command(*(home.stop_command(f"{MARKER} {n}") for n in range(5))) == (200, 5)
    assert await home.answer(home.answers.seal("remote.events", MARKER)) == 1
    assert await home.got(phone, 1, home.answers) == [MARKER]
    assert len(await home.got(computer, 5)) == 5
    # Text that a faulty device forgot to encrypt.
    plain = json.dumps({"kind": "session.message", "text": MARKER})
    unknown = Channel().seal(f"chats.{MARKER.lower()}", MARKER)
    for body in (MARKER, plain, unknown):
        for path in ("commands", "events"):
            headers = (home.phone if path == "commands" else home.mac).headers
            names = {} if path == "commands" else {"phone_id": home.names["phone_id"]}
            for content in (json.dumps({"messages": [body], **names}), json.dumps({"messages": body}), body):
                response = await home.client.post(f"{home.first}{home.path}/{path}", headers=headers, content=content)
                assert MARKER.lower() not in response.text.lower()
    with pytest.raises(SseError):
        await home.computer(after=MARKER)

    values = [redis_dump(redis_server)]
    assert any("ciphertext" in value for value in values)
    with home.engine.connect() as connection:
        for table in Base.metadata.sorted_tables:
            rows = connection.execute(text(f'SELECT t::text FROM "{table.name}" t')).scalars()
            values += rows
    logs = [copy.log.read_text() for copy in copies]
    assert any("/commands" in log for log in logs)
    assert [value[:200] for value in [*values, *logs] if MARKER.lower() in value.lower()] == []
    # The log and the database do not even have the encrypted text.
    assert not [log for log in logs if "ciphertext" in log]


async def test_a_killed_copy_loses_and_repeats_nothing(home: Home, copies: list[CopyProcess]) -> None:
    """The computer continues on the other copy in the middle of a turn, and each command runs one time."""
    computer, phone = await home.computer(home.first), await home.reader(home.second)
    await computer.next("ready")
    await computer.next("phone_connected")
    await phone.next("ready")
    texts = [f"command {n}" for n in range(12)]
    sealed = [home.stop_command(name) for name in texts]
    assert await home.command(*sealed[:4]) == (200, 4)
    ran = await home.got(computer, 4)
    copies[0].kill()
    await asyncio.wait_for(computer.ended.wait(), 5)
    # The server cannot know yet that the copy is gone, so it takes these.
    assert await home.command(*sealed[4:8]) == (200, 4)
    computer = await home.computer(home.second, computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True
    # The phone lost the answer of its POST and sends the batch again.
    assert await home.command(*sealed[4:8]) == (200, 0)
    assert await home.command(*sealed[8:]) == (200, 4)
    ran += await home.got(computer, 8)
    await computer.quiet()
    assert ran == texts
    assert Counter(home.audit()) == {("chats.stop", "ok"): 12}
    answers = [home.answers.seal("remote.result", name) for name in texts]
    assert await home.answer(*answers, copy=home.second) == 12
    assert await home.got(phone, 12, home.answers) == texts


async def test_a_stop_signal_ends_a_copy_with_open_streams(home: Home, copies: list[CopyProcess]) -> None:
    """The stop handler of the app ends the streams, so uvicorn can stop, and the devices continue elsewhere."""
    computer, phone = await _streams_on(home, home.first)
    copies[0].process.send_signal(signal.SIGTERM)
    closed = await asyncio.gather(computer.next("closed", 3), phone.next("closed", 3))
    assert closed == [{"code": "remote.server_restart"}] * 2
    await asyncio.to_thread(copies[0].process.wait, 10)
    computer = await home.computer(home.second, computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True
    assert await home.command(home.stop_command("after")) == (200, 1)
    assert await home.got(computer, 1) == ["after"]


def test_a_command_during_the_deletion_of_the_account_leaves_no_audit_row(engine: Engine) -> None:
    """The audit row of a late command waits for the open deletion, finds no phone and is not written."""
    owner = "deleted@example.com"
    phone = Phone(link_id="link-deleted", pairing_id="pairing-deleted", phone_id="phone-deleted")
    with Session(engine) as session, session.begin():
        session.add(
            RemotePhoneModel(
                id=phone.pairing_id,
                username=owner,
                computer_id="computer-deleted",
                phone_id=phone.phone_id,
                link_id=phone.link_id,
                name="iPhone",
                device_public_key="device",
                command_public_key="command",
                created_at=datetime.now(UTC),
            )
        )
    command = WireMessage(text="", kind="session.message", command="chats.stop", dedup_id="late")

    def write() -> None:
        """Store the audit row of the command."""
        with Session(engine) as session:
            _save_audit(session, owner, phone, "computer-deleted", [command], "ok")

    late = threading.Thread(target=write)
    with Session(engine) as session, session.begin():
        delete_account(session, owner, registry_for=lambda: None)
        late.start()
        late.join(1)
    late.join(10)
    assert not late.is_alive()
    with Session(engine) as session:
        assert (
            session.scalars(select(RemoteAuditModel.command_type).where(RemoteAuditModel.username == owner)).all() == []
        )
