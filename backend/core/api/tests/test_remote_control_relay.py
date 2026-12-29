"""Tests for the relay between a phone and its computer (SKY-1700).

Two uvicorn servers in this process are the two API copies. They share one
SQLite file and one ``redis-server`` that the tests start on a free port. The
fake devices encrypt for real, so a readable marker can only come from a fault.
``test_remote_control_relay_postgres.py`` has the tests with real processes.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import re
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import sentry_sdk
import uvicorn
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from fastapi import Depends, FastAPI
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import Engine, create_engine, event, select, update
from sqlalchemy.orm import Session

from ... import error_reporting
from ...config import settings
from ...local.remote import relay_client
from ...local.remote.relay import PairingText, PhonePresence, PhoneText, RemovedPhones, SessionWanted
from ...notifications import dispatch
from ...notifications.preferences import configure_notification_preferences
from ...remote_control import pairing, protocol, registry, relay, session
from ...remote_control.relay import Cursor, Item, Limit, MemoryStore, RedisStore, RelayStore, StreamEndedError
from ...remote_control.tests.test_pairing import vectors
from ...storage.models import (
    AiConsentModel,
    Base,
    DesktopLinkModel,
    NotificationPreferenceModel,
    RemoteAuditModel,
    RemoteComputerModel,
    RemotePhoneModel,
)
from .. import phone_auth
from ..auth import refuse_phone_off_list
from ..errors import DomainError
from ..routers import remote_control
from ..routers.desktop_link import create_desktop_link_router
from ..routers.remote_control import create_remote_control_router
from .test_desktop_link import _domain_error_json, _Store
from .test_remote_control_registry import ALICE, BOB, Key, Link, _add_users, _phone_link, _web

MARKER = "MARKER-never-readable"
REDIS_SERVER = shutil.which("redis-server")
needs_redis = pytest.mark.skipif(REDIS_SERVER is None, reason="redis-server is not installed")


# --- Servers ---


def free_port() -> int:
    """Return a port that is free now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RedisServer:
    """A Redis of its own that a test can stop, freeze and empty."""

    def __init__(self) -> None:
        """Start the server and wait for it."""
        self.port = free_port()
        self.url = f"redis://127.0.0.1:{self.port}/0"
        self.client: Any = Redis.from_url(self.url, decode_responses=True)
        self.process: subprocess.Popen[bytes] | None = None
        self.start()

    def start(self) -> None:
        """Start an empty server on the same port."""
        assert REDIS_SERVER is not None
        self.process = subprocess.Popen(
            [REDIS_SERVER, "--port", str(self.port), "--bind", "127.0.0.1", "--save", "", "--appendonly", "no"],
            stdout=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                self.client.ping()
                return
            except Exception:
                time.sleep(0.05)
        pytest.fail("redis-server did not start")

    def stop(self) -> None:
        """Kill the server. Its data is lost."""
        assert self.process is not None
        self.process.send_signal(signal.SIGCONT)
        self.process.kill()
        self.process.wait()

    def freeze(self) -> None:
        """Keep the connections, but answer nothing."""
        assert self.process is not None
        self.process.send_signal(signal.SIGSTOP)


@pytest.fixture(scope="module")
def redis_process() -> Iterator[RedisServer]:
    """Start one Redis for the module."""
    server = RedisServer()
    yield server
    server.stop()


@pytest.fixture
def redis_server(redis_process: RedisServer) -> RedisServer:
    """Return the Redis of the module, empty and running."""
    assert redis_process.process is not None
    if redis_process.process.poll() is not None:
        redis_process.start()
    redis_process.client.flushall()
    return redis_process


def relay_app(engine: Engine, store: RelayStore | None) -> FastAPI:
    """Build one API copy with the real token checks."""
    job_store = _Store(engine)
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = job_store
    app.add_exception_handler(DomainError, _domain_error_json)
    app.include_router(create_remote_control_router(job_store=job_store, relay_store=store))
    # The computer reads the id of its sign-in here before it proves its key.
    app.include_router(create_desktop_link_router(job_store=job_store))
    return app


class Copy:
    """One API copy on a real port, in a thread."""

    def __init__(self, app: FastAPI) -> None:
        """Serve the app and wait until it answers."""
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert self.server.started

    def stop(self) -> None:
        """Stop the server and cut its open connections."""
        self.server.should_exit = self.server.force_exit = True
        self.thread.join(10)


# --- Devices ---


class SseError(Exception):
    """A stream that did not open."""

    def __init__(self, status: int, code: str) -> None:
        """Keep the answer."""
        super().__init__(status, code)
        self.answer = (status, code)


class Sse:
    """One open SSE stream. Each frame is ``(event, data, id)``."""

    def __init__(self, response: httpx.Response) -> None:
        """Read the frames in a task."""
        self.frames: asyncio.Queue[tuple[str, dict[str, Any], str | None]] = asyncio.Queue()
        # They come from a timer, so they have no fixed place between the other frames.
        self.presence: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self.last_id: str | None = None
        self.pings = 0
        self.ended = asyncio.Event()
        self._response = response
        self.task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        """Parse the stream until it ends."""
        name, data, id_ = "", {}, None
        try:
            async for line in self._response.aiter_lines():
                if line.startswith(":"):
                    self.pings += 1
                elif line.startswith("id: "):
                    id_ = line[4:]
                elif line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                elif name:
                    self.last_id = id_ or self.last_id
                    if name in {"presence", "computer_online", "computer_offline"}:
                        self.presence.put_nowait((name, data))
                    else:
                        self.frames.put_nowait((name, data, id_))
                    name, data, id_ = "", {}, None
        except httpx.HTTPError:
            pass
        finally:
            self.ended.set()

    async def next(self, event: str, seconds: float = 5) -> dict[str, Any]:
        """Return the next frame, which must be ``event``."""
        name, data, _ = await asyncio.wait_for(self.frames.get(), seconds)
        assert name == event, (name, data)
        return data

    async def quiet(self, seconds: float = 0.4) -> None:
        """Check that nothing comes."""
        await asyncio.sleep(seconds)
        assert self.frames.empty(), self.frames.get_nowait()

    async def close(self) -> None:
        """Cut the connection."""
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self._response.aclose()


@contextlib.asynccontextmanager
async def http() -> AsyncGenerator[httpx.AsyncClient]:
    """Return a client with no proxy and no limit on the length of a stream."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, read=None), trust_env=False) as client:
        yield client


async def open_sse(client: httpx.AsyncClient, url: str, headers: dict[str, str], after: str | None = None) -> Sse:
    """Open a stream, or raise its refusal."""
    if after:
        headers = {**headers, "Last-Event-ID": after}
    response = await client.send(client.build_request("GET", url, headers=headers), stream=True)
    if response.status_code != 200:
        body = json.loads(await response.aread())
        await response.aclose()
        raise SseError(response.status_code, body["code"])
    assert response.headers["content-type"].startswith("text/event-stream")
    return Sse(response)


class Channel:
    """One direction of a session, in the wire form of ``contracts/remote-control``."""

    def __init__(self, computer_id: str = "c" * 32, phone_id: str = "p" * 32) -> None:
        """Make a key and a session id."""
        self._ids = {"computer_id": computer_id, "phone_id": phone_id}
        self._cipher = ChaCha20Poly1305(secrets.token_bytes(32))
        self.session_id = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
        self._sent = 0

    def seal(self, name: str, text: str) -> str:
        """Encrypt one message."""
        self._sent += 1
        nonce = self._sent.to_bytes(12, "big")
        box = self._cipher.encrypt(nonce, text.encode(), None)
        header = {
            "versions": [1],
            **self._ids,
            "session_id": self.session_id,
            "counter": self._sent,
            "type": name,
            "size": len(text.encode()),
        }
        ciphertext = base64.urlsafe_b64encode(box).rstrip(b"=").decode()
        return json.dumps({"kind": "session.message", "header": header, "ciphertext": ciphertext})

    def open(self, wire: str) -> tuple[str, str]:
        """Return the type and the text of a message."""
        value = json.loads(wire)
        box = base64.urlsafe_b64decode(value["ciphertext"] + "=" * (-len(value["ciphertext"]) % 4))
        nonce = value["header"]["counter"].to_bytes(12, "big")
        return value["header"]["type"], self._cipher.decrypt(nonce, box, None).decode()


class Home:
    """A computer and its paired phone on two API copies, with an open HTTP client."""

    def __init__(self, engine: Engine, client: httpx.AsyncClient, first: str, second: str) -> None:
        """Store the devices. The computer uses the first copy, the phone the second one."""
        self.engine, self.client, self.first, self.second = engine, client, first, second
        self.redis_url = ""
        self.mac, self.phone, self.key = Link(engine), _phone_link(engine), Key()
        now = registry.datetime.now(registry.UTC)
        with Session(engine) as session, session.begin():
            session.add(
                RemoteComputerModel(
                    username=ALICE,
                    id=self.key.id,
                    link_id=self.mac.id,
                    removal_id=f"remove-{self.key.id[:8]}",
                    public_key=self.key.public,
                    name="Studio Mac",
                    platform="mac",
                    enabled=True,
                    created_at=now,
                    last_seen_at=now,
                )
            )
        # The contract id of each paired phone, by its link.
        self.phone_ids: dict[str, str] = {}
        self.pairing = self.pair(self.phone)
        self.names = self.names_of(self.pairing)
        self.channel, self.answers = self.new_channel(), self.new_channel()

    def names_of(self, pairing: str) -> dict[str, str]:
        """Return the ids of a phone as the stream gives them."""
        with Session(self.engine) as session:
            row = session.get_one(RemotePhoneModel, pairing)
            return {"phone_id": row.phone_id, "pairing_id": row.id}

    def new_channel(self, pairing: str | None = None) -> Channel:
        """Start a session of a paired phone."""
        return Channel(self.key.id, self.names_of(pairing or self.pairing)["phone_id"])

    @property
    def path(self) -> str:
        """Return the path of the computer."""
        return f"/remote-control/computers/{self.key.id}"

    def pair(self, phone: Link) -> str:
        """Pair a phone in the database and return the pairing id."""
        with Session(self.engine) as session:
            row, _, _ = registry.add_phone(
                session,
                ALICE,
                self.key.id,
                self.mac.id,
                phone_link_id=phone.id,
                name="Phone",
                device_public_key=Key().public,
                command_public_key=Key().public,
                now=registry.datetime.now(registry.UTC),
            )
            self.phone_ids[phone.id] = row.phone_id
            return row.id

    def remove(self, pairing: str | None = None) -> None:
        """Remove a phone in the database, as the web does."""
        with Session(self.engine) as session:
            now = registry.datetime.now(registry.UTC)
            registry.remove_phone(session, ALICE, pairing or self.pairing, now, phone_link_id=None)

    async def computer(self, copy: str | None = None, after: str | None = None) -> Sse:
        """Open the stream of the computer."""
        return await open_sse(self.client, f"{copy or self.first}{self.path}/commands", self.mac.headers, after)

    async def reader(self, copy: str | None = None, after: str | None = None, phone: Link | None = None) -> Sse:
        """Open the stream of a phone."""
        headers = (phone or self.phone).headers
        return await open_sse(self.client, f"{copy or self.second}{self.path}/events", headers, after)

    async def command(self, *texts: str, copy: str | None = None, phone: Link | None = None) -> tuple[int, Any]:
        """Send a batch of a phone and return the status, and the count or code."""
        headers = (phone or self.phone).headers
        url = f"{copy or self.second}{self.path}/commands"
        response = await self.client.post(url, headers=headers, json={"messages": list(texts)})
        body = response.json()
        return response.status_code, body.get("sent", body.get("code"))

    async def answer(self, *texts: str, copy: str | None = None, phone: Link | None = None) -> Any:
        """Send a batch of the computer to one phone and return the count of new messages, or the code."""
        body: dict[str, Any] = {"messages": list(texts)}
        if texts:
            is_pairing = '"kind":"pair.' in texts[0].replace(" ", "")
            link = phone or self.phone
            body |= {"phone_link_id": link.id} if is_pairing else {"phone_id": self.phone_ids.get(link.id, "p" * 32)}
        response = await self.client.post(
            f"{copy or self.first}{self.path}/events", headers=self.mac.headers, json=body
        )
        answer = response.json()
        return answer.get("sent", answer.get("code"))

    async def offer(self, text: str, offer_id: str = "one", copy: str | None = None) -> tuple[int, str | None]:
        """Open a pairing offer and return the status and the code of a refusal."""
        url = f"{copy or self.first}{self.path}/offers"
        response = await self.client.post(url, headers=self.mac.headers, json={"offer_id": offer_id, "offer": text})
        return response.status_code, response.json()["code"] if response.content else None

    async def close_offer(self, offer_id: str = "one") -> int:
        """Close a pairing offer and return the status."""
        url = f"{self.first}{self.path}/offers/{offer_id}"
        return (await self.client.delete(url, headers=self.mac.headers)).status_code

    def signed(self, kind: str, event_id: str = "turn:1", **over: Any) -> dict[str, Any]:
        """Return a push signal with the signature of the computer. ``over`` changes it after the signature."""
        signal = protocol.push_signal(kind, "chat-1", event_id, over.pop("skip", ()))
        message = protocol.signal_message(signal, self.key.id, self.mac.id)
        return {**signal, "signature": pairing.to_base64(pairing.sign(self.key.private, message)), **over}

    async def signal(self, body: dict[str, Any], link: Link | None = None, copy: str | None = None) -> Any:
        """Send a push signal and return the status, or the code of a refusal."""
        url, headers = f"{copy or self.first}{self.path}/signals", (link or self.mac).headers
        response = await self.client.post(url, headers=headers, json=body)
        return response.json().get("code", response.status_code) if response.content else response.status_code

    def stop_command(self, text: str = MARKER) -> str:
        """Seal a command that needs no consent."""
        return self.channel.seal("chats.stop", text)

    async def got(self, stream: Sse, count: int, channel: Channel | None = None) -> list[str]:
        """Return the texts of the next messages."""
        return [(channel or self.channel).open((await stream.next("message", 10))["text"])[1] for _ in range(count)]

    def audit(self) -> list[tuple[str, str]]:
        """Return the type and result of each command."""
        with Session(self.engine) as session:
            rows = session.scalars(select(RemoteAuditModel).where(RemoteAuditModel.actor == self.pairing)).all()
            return [(row.command_type, row.result) for row in rows if row.command_type not in {"pair", "remove"}]


def sqlite_engine(path: Path) -> Engine:
    """Return a database file that two servers can use."""
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 10, "check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _wal(connection: Any, _record: Any) -> None:
        """Let a reader work next to a writer."""
        connection.execute("PRAGMA journal_mode=WAL")

    return engine


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the session signing key and the key for stored secrets, and forget a stop signal of another test."""
    monkeypatch.setattr(relay, "_STOPPING", threading.Event())
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("test-backend-auth-secret-0123456789"))
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Return a database with the accounts of Alice and Bob."""
    database = sqlite_engine(tmp_path / "relay.db")
    Base.metadata.create_all(database)
    _add_users(database)
    yield database
    database.dispose()


@pytest.fixture
async def home(engine: Engine, redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Home]:
    """Return a paired home on two copies with one Redis."""
    # The tests with real processes prove the real times.
    monkeypatch.setattr(relay, "CHECK_SECONDS", 0.5)
    copies = [Copy(relay_app(engine, RedisStore(redis_server.url))) for _ in range(2)]
    async with http() as client:
        paired = Home(engine, client, copies[0].url, copies[1].url)
        paired.redis_url = redis_server.url
        yield paired
    for copy in copies:
        copy.stop()


# --- The message store: the same rules in memory and in Redis ---


@pytest.fixture(params=["memory", pytest.param("redis", marks=needs_redis)])
def store(request: pytest.FixtureRequest) -> RelayStore:
    """Return each store."""
    if request.param == "memory":
        return MemoryStore()
    return RedisStore(request.getfixturevalue("redis_server").url)


async def attached(store: RelayStore, box: str) -> bool:
    """Return whether a stream reads the mailbox now."""
    return await store.presence([box]) == ["open"]


async def _read(store: RelayStore, reader: str, cursor: Cursor, count: int) -> tuple[list[str], Cursor]:
    """Read ``count`` bodies and return them with the next cursor."""
    bodies: list[str] = []
    while len(bodies) < count:
        for entry in await store.read("box", reader, cursor.after, None):
            bodies.append(entry.body or "")
            cursor = Cursor(cursor.epoch, entry.id)
    return bodies, cursor


async def test_a_mailbox_keeps_the_order_and_a_new_reader_continues(store: RelayStore) -> None:
    """No message is lost or repeated over a reconnect, and a repeated POST adds nothing."""
    start = await store.attach("box", "one", None, 45)
    items = [Item({"n": n}, f"body {n}", f"s:{n}") for n in range(20)]
    assert await store.put("box", items[:10], need_reader=True) == [True] * 10
    first, cursor = await _read(store, "one", start, 5)
    await store.detach("box", "one")
    assert not await attached(store, "box")
    # The end of a batch can repeat the start of a lost one, and one batch can repeat itself.
    assert await store.put("box", [*items[8:], items[19]], need_reader=False) == [False] * 2 + [True] * 10 + [False]
    # A read of five can return more than the device got: it continues from its own cursor.
    cursor = await store.attach("box", "two", cursor, 45)
    rest, _ = await _read(store, "two", cursor, 20 - len(first))
    assert first + rest == [item.body for item in items]
    assert await store.read("box", "two", cursor.after, None) != []


async def test_only_the_newest_reader_gets_messages(store: RelayStore) -> None:
    """An older stream ends, and its late end does not close the new one."""
    old = await store.attach("box", "old", None, 45)
    new = await store.attach("box", "new", old, 45)
    await store.put("box", [Item({}, "text")], need_reader=True)
    with pytest.raises(StreamEndedError, match=r"remote\.stream_replaced"):
        await store.read("box", "old", old.after, None)
    await store.detach("box", "old")
    assert await attached(store, "box")
    assert [entry.body for entry in await store.read("box", "new", new.after, None)] == ["text"]


async def test_nothing_waits_for_a_closed_or_unknown_reader(store: RelayStore) -> None:
    """A command needs a reader. A new session without a cursor deletes what waits."""
    with pytest.raises(DomainError) as refused:
        await store.put("box", [Item({}, "text")], need_reader=False)
    assert refused.value.code == "remote.offline"
    cursor = await store.attach("box", "one", None, 45)
    await store.put("box", [Item({}, "old", "s:1")], need_reader=True)
    await store.detach("box", "one")
    with pytest.raises(DomainError) as refused:
        await store.put("box", [Item({}, "text")], need_reader=True)
    assert refused.value.code == "remote.offline"
    fresh = await store.attach("box", "two", None, 45)
    assert fresh.epoch != cursor.epoch
    assert await store.read("box", "two", fresh.after, None) == []
    # The deleted message counts as never sent.
    assert await store.put("box", [Item({}, "old", "s:1")], need_reader=True) == [True]


async def test_a_cursor_that_cannot_continue_is_refused(store: RelayStore) -> None:
    """A foreign epoch, a place after the end and other text get 410."""
    cursor = await store.attach("box", "one", None, 45)
    for bad in (Cursor("0" * 16, cursor.after), Cursor(cursor.epoch, "99999999999999-0")):
        with pytest.raises(DomainError) as refused:
            await store.attach("box", "two", bad, 45)
        assert (refused.value.status_code, refused.value.code) == (410, "remote.cursor_expired")
    for text in ("", "1-0", f"{cursor.epoch}.x", f"{cursor.epoch}.1-1\n", f"{cursor.epoch}.{'9' * 40}-0"):
        with pytest.raises(DomainError):
            Cursor.read(text)
    assert Cursor.read(str(cursor)) == cursor


async def test_a_mailbox_has_a_size_and_never_drops_an_unread_message(store: RelayStore) -> None:
    """A slow reader makes the sender wait. Space comes back only for what the reader sent on."""
    body = "x" * (1024 * 1024)
    cursor = await store.attach("box", "one", None, 45)
    for number in range(7):
        await store.put("box", [Item({}, body, f"s:{number}")], need_reader=True)
    with pytest.raises(DomainError) as refused:
        await store.put("box", [Item({}, body, "s:7"), Item({}, body, "s:8")], need_reader=True)
    assert (refused.value.status_code, refused.value.code) == (429, "remote.queue_full")
    assert refused.value.params == {"retry_after": relay.FULL_RETRY_SECONDS}
    assert refused.value.headers == {"Retry-After": str(relay.FULL_RETRY_SECONDS)}
    bodies, after = await _read(store, "one", cursor, 7)
    assert len(bodies) == 7
    # The next read tells that the messages before it are sent.
    await store.read("box", "one", after.after, None)
    assert await store.put("box", [Item({}, body, "s:7"), Item({}, body, "s:8")], need_reader=True) == [True, True]
    assert len((await _read(store, "one", after, 2))[0]) == 2
    with pytest.raises(DomainError):
        await store.attach("box", "two", cursor, 45)


async def test_each_phone_has_its_own_share_of_the_mailbox(store: RelayStore) -> None:
    """A full share refuses only its phone. It comes free when the messages are sent on, and the order stays."""
    body = "x" * (relay.PHONE_SHARE_BYTES // 4)
    cursor = await store.attach("box", "one", None, 45)
    for number in range(3):
        await store.put("box", [Item({}, f"{number}{body}")], need_reader=True, sender="a")
    for _ in range(2):
        with pytest.raises(DomainError) as refused:
            await store.put("box", [Item({}, body)], need_reader=True, sender="a")
        assert refused.value.code == "remote.queue_full"
    small = [Item({}, "b") for _ in range(relay.PHONE_SHARE_MESSAGES)]
    assert all(await store.put("box", small, need_reader=True, sender="b"))
    with pytest.raises(DomainError):
        await store.put("box", small[:1], need_reader=True, sender="b")
    # The first message of A is sent on. That frees the place of one message, and nothing of B.
    first = (await store.read("box", "one", cursor.after, None))[0]
    await store.read("box", "one", first.id, None)
    assert await store.put("box", [Item({}, f"3{body}")], need_reader=True, sender="a") == [True]
    with pytest.raises(DomainError):
        await store.put("box", [Item({}, body)], need_reader=True, sender="a")
    with pytest.raises(DomainError):
        await store.put("box", small[:1], need_reader=True, sender="b")
    rest, after = await _read(store, "one", Cursor(cursor.epoch, first.id), 3 + len(small))
    assert [text[0] for text in rest] == ["1", "2", *["b"] * len(small), "3"]
    await store.read("box", "one", after.after, None)
    assert all(await store.put("box", small, need_reader=True, sender="b"))
    # A new session starts with empty shares.
    await store.attach("box", "two", None, 45)
    for sender in ("a", "b"):
        assert all(await store.put("box", small, need_reader=True, sender=sender))


async def test_messages_end_after_ten_minutes_in_memory() -> None:
    """An old message is gone, a cursor before it is refused, and a mailbox with no heartbeat ends."""
    now = [1_000_000.0]
    store = MemoryStore(lambda: now[0])
    cursor = await store.attach("box", "one", None, 5000)
    await store.put("box", [Item({}, "old", "s:1")], need_reader=True)
    now[0] += relay.MESSAGE_SECONDS + 1
    with pytest.raises(StreamEndedError, match=r"remote\.stream_reset"):
        await store.read("box", "one", cursor.after, None)
    with pytest.raises(DomainError):
        await store.attach("box", "two", cursor, 45)
    await store.attach("box", "two", None, 45)
    now[0] += 44
    await store.touch("box", 45)
    now[0] += 44
    # Nobody reads it, but its reader can come back.
    assert await store.presence(["box"]) == ["closed"]
    now[0] += 2
    assert await store.presence(["box"]) == ["gone"]


@needs_redis
async def test_messages_end_after_their_life_in_redis(
    redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redis deletes an old message also while its reader stays, and each key has an end."""
    short = relay._LUA_COMMON.replace(f"LIFE = {relay.MESSAGE_SECONDS * 1000}", "LIFE = 500")
    assert short != relay._LUA_COMMON
    monkeypatch.setattr(relay, "_LUA_COMMON", short)
    monkeypatch.setattr(relay, "_LUA_READ", relay._LUA_READ.replace("30000", "0"))
    store = RedisStore(redis_server.url)
    cursor = await store.attach("box", "one", None, 45)
    await store.put("box", [Item({}, "old", "s:1")], need_reader=True)
    [old] = await store.read("box", "one", cursor.after, None)
    await asyncio.sleep(0.3)
    await store.put("box", [Item({}, "new", "s:2")], need_reader=True)
    await asyncio.sleep(0.3)
    [new] = await store.read("box", "one", old.id, None)
    state = redis_server.client.hgetall(next(key for key in redis_server.client.keys("*") if key.endswith("}")))
    assert state["n:"] == "1"
    keys = redis_server.client.keys("*")
    assert keys
    assert all(redis_server.client.ttl(key) >= 0 for key in keys)
    stored = redis_server.client.xrange(next(key for key in keys if key.endswith(":messages")))
    assert [fields["b"] for _, fields in stored] == ["new"]
    with pytest.raises(DomainError):
        await store.attach("box", "two", cursor, 45)
    assert (await store.attach("box", "two", Cursor(cursor.epoch, new.id), 45)).after == new.id
    # When the whole stream ends, its messages count no more.
    await asyncio.sleep(0.6)
    await store.put("box", [Item({}, "last", "s:3")], need_reader=True, sender="a")
    state = redis_server.client.hgetall(next(key for key in redis_server.client.keys("*") if key.endswith("}")))
    assert "n:" not in state
    assert state["n:a"] == "1"


@needs_redis
async def test_the_regular_clean_up_keeps_what_a_reader_can_need_again(
    redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message that was sent on stays for its 10 minutes, because the connection can break before it arrives."""
    monkeypatch.setattr(relay, "_LUA_READ", relay._LUA_READ.replace("> 30000", "> -1"))
    store = RedisStore(redis_server.url)
    start = await store.attach("box", "one", None, 45)
    for sender in ("", "a"):
        await store.put("box", [Item({}, f"text {sender}")], need_reader=True, sender=sender)
    bodies, after = await _read(store, "one", start, 2)
    await store.read("box", "one", after.after, None)
    again = await store.attach("box", "two", start, 45)
    assert (await _read(store, "two", again, 2))[0] == bodies


async def test_a_limit_is_one_count_and_a_refusal_costs_nothing(store: RelayStore) -> None:
    """Many calls at one time pass exactly the limit. A call with two limits takes both or none."""
    answers = await asyncio.gather(*(store.take([Limit("one", "key", 1, 5, 60)]) for _ in range(20)))
    assert Counter(refusal is None for refusal in answers) == {True: 5, False: 15}
    assert all(name == "one" and 0 < wait <= 60 for name, wait in filter(None, answers))
    free = Limit("free", "other", 4, 8, 60)
    for _ in range(3):
        refusal = await store.take([free, Limit("one", "key", 1, 5, 60)])
        assert refusal is not None
        assert refusal[0] == "one"
    assert await store.take([free, free._replace(key="third")]) is None
    assert await store.take([free]) is None
    assert (await store.take([free]) or ("",))[0] == "free"


async def test_a_mark_is_new_one_time_in_a_window(store: RelayStore) -> None:
    """The audit of a flood needs to know which command types have a row."""
    assert await store.mark(["a", "b"], 60) == [True, True]
    assert await store.mark(["b", "c"], 60) == [False, True]


async def test_a_new_value_only_does_not_replace_an_older_one(store: RelayStore) -> None:
    """A repeat of a push must not overwrite the list of the phones that got it."""
    assert await store.remember("k", "first", 60, name="e", only_new=True)
    assert not await store.remember("k", "second", 60, name="e", only_new=True)
    assert await store.recall("k") == "first"
    assert await store.remember("k", "third", 60, name="e")
    assert await store.recall("k") == "third"


# --- The message format ---


def _changed(change: Callable[[dict[str, Any]], Any]) -> str:
    """Return a session message after ``change``."""
    value = json.loads(Channel().seal("chats.stop", MARKER))
    change(value)
    return json.dumps(value)


def pair_request(computer_id: str) -> str:
    """Return a pairing request with the right form. Only the computer can check its MAC."""
    fields = {
        "versions": [1],
        "account": ALICE,
        "computer_id": computer_id,
        "commitment": pairing.to_base64(b"c" * 32),
        "phone_name": "Phone",
        "device_key": Key().public,
        "command_key": Key().public,
        "phone_nonce": pairing.to_base64(b"n" * pairing.NONCE_BYTES),
        "mac": pairing.to_base64(b"m" * 32),
    }
    return json.dumps({"kind": "pair.request", **fields})


INVALID = {
    "not json": MARKER,
    "a list": "[]",
    "no kind": "{}",
    "a kind of the computer": json.dumps({"kind": "session.hello"}),
    "a readable field": _changed(lambda value: value.update(note=MARKER)),
    "a readable header field": _changed(lambda value: value["header"].update(note=MARKER)),
    "a readable body": _changed(lambda value: value.update(ciphertext=f"{MARKER} !")),
    "no counter": _changed(lambda value: value["header"].pop("counter")),
    "a counter that is no number": _changed(lambda value: value["header"].update(counter=True)),
    "a header that is text": _changed(lambda value: value.update(header=MARKER)),
    "a repeated field": '{"kind": "session.answer", "kind": "session.message"}',
    "half a character": '{"kind": "session.answer", "x": "\ud800"}',
    "a readable version": _changed(lambda value: value["header"].update(versions=[MARKER])),
    "a readable id": _changed(lambda value: value["header"].update(phone_id=f"{MARKER} text")),
    "a pairing message with a readable field": json.dumps({**json.loads(pair_request("c" * 32)), "note": MARKER}),
    "deep": "[" * 100_000,
}


@pytest.mark.parametrize("case", INVALID)
def test_a_message_that_is_no_message_is_refused_without_its_text(case: str) -> None:
    """Nothing readable can pass, and the error does not repeat it."""
    with pytest.raises(DomainError) as refused:
        relay.read_message(INVALID[case], from_phone=True)
    assert (refused.value.status_code, refused.value.code) == (400, "remote.invalid_message")
    assert MARKER not in repr(vars(refused.value))
    assert refused.value.__suppress_context__


def test_only_a_command_of_the_message_list_passes() -> None:
    """An unknown type is refused in each direction, also the type of the other side."""
    for name, from_phone in (("chats.unknown", True), ("remote.events", True), ("chats.stop", False)):
        with pytest.raises(DomainError) as refused:
            relay.read_message(Channel().seal(name, ""), from_phone=from_phone)
        assert refused.value.code == "remote.unknown_command"


def test_a_real_session_message_of_each_type_passes_up_to_the_largest_size() -> None:
    """The messages come from the session module, so their header and size are the real ones."""
    computer_key, one_time_key = vectors.COMPUTER_KEY, vectors.make_test_key("relay one-time key")
    keys = [pairing.public_key_bytes(vectors.make_test_key(f"relay {name}")) for name in ("device", "command", "phone")]
    values = session.SessionValues(
        computer_versions=pairing.SUPPORTED_VERSIONS,
        phone_versions=pairing.SUPPORTED_VERSIONS,
        computer_id=pairing.computer_id_for(pairing.public_key_bytes(computer_key)),
        phone_id=pairing.phone_id_for(keys[0], keys[1]),
        computer_key=pairing.public_key_bytes(computer_key),
        device_key=keys[0],
        command_key=keys[1],
        session_id=b"s" * session.SESSION_ID_BYTES,
        computer_one_time_key=pairing.public_key_bytes(one_time_key),
        phone_one_time_key=keys[2],
    )
    for role, names in (("phone", protocol.COMMANDS), ("computer", relay._COMPUTER_MESSAGES)):
        key = vectors.make_test_key("relay phone") if role == "phone" else one_time_key
        opened = vectors.open_session(values, role, key)
        for counter, name in enumerate(names, 1):
            message = relay.read_message(opened.seal(name, b"{}"), from_phone=role == "phone")
            assert message.command == (name if role == "phone" else "")
            assert message.dedup_id.endswith(f":{counter}")
            assert (message.computer_id, message.phone_id) == (values.computer_id, values.phone_id)
        longest = max(names, key=len)
        text = opened.seal(longest, b"x" * protocol.MAX_PLAINTEXT_BYTES)
        assert len(text.encode()) <= protocol.MAX_WIRE_BYTES == settings.remote_control_max_batch_bytes
        assert relay.read_message(text, from_phone=role == "phone").text == text


def test_the_relay_reads_every_message_of_the_contract() -> None:
    """Each kind has the fields of the schema, and the valid test vectors pass in their direction only."""
    folder = Path(__file__).parents[4] / "contracts" / "remote-control"
    shapes = json.loads((folder / "pairing.schema.json").read_text())["$defs"].values()
    kinds = {
        shape["properties"]["kind"]["const"]: shape["properties"].keys() - {"kind"}
        for shape in shapes
        if "kind" in shape.get("properties", {})
    }
    readers = relay._PHONE_READERS | relay._COMPUTER_READERS
    assert kinds == {kind: fields.keys() for kind, fields in readers.items()}
    vectors = json.loads((folder / "vectors" / "pairing.json").read_text())
    texts = [*_wire_texts(vectors["pairing"]), *_wire_texts(vectors["session"])]
    passed = {
        (message.kind, from_phone)
        for text in texts
        for from_phone in (True, False)
        if (message := _try_read(text, from_phone)) is not None
    }
    assert passed >= {(kind, kind in relay._PHONE_READERS) for kind in kinds}
    assert {kind for kind, from_phone in passed if from_phone} == set(relay._PHONE_READERS)


def _wire_texts(value: Any) -> Iterator[str]:
    """Yield each message text in a part of the vectors."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _wire_texts(item)
    elif isinstance(value, str) and value.startswith('{"kind"'):
        yield value


def _try_read(text: str, from_phone: bool) -> relay.WireMessage | None:
    """Read a message, or return ``None`` when it is refused."""
    try:
        return relay.read_message(text, from_phone=from_phone)
    except DomainError:
        return None


def test_the_heartbeat_fits_the_load_balancer_and_the_silence_limit_of_the_devices() -> None:
    """Both environments use the default of the Terraform variable. A device waits for two heartbeats and a margin."""
    terraform = Path(__file__).parents[4] / "infra" / "terraform"
    variable = (terraform / "modules/environment/variables.tf").read_text().split('variable "alb_idle_timeout"')[1]
    default = re.search(r"default\s*=\s*(\d+)", variable)
    assert default is not None
    idle = int(default[1])
    assert not [path for path in (terraform / "environments").rglob("*.tf*") if "alb_idle_timeout" in path.read_text()]
    assert idle > relay.HEARTBEAT_SECONDS * 2
    assert relay.HEARTBEAT_SECONDS * 2 < relay.SILENCE_SECONDS < relay.HEARTBEAT_SECONDS * 3


# --- Push signals of a computer (SKY-1738) ---


@pytest.fixture
def pushes(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    """Record each push at the door of the Apple sender. The switches come from the database of the test."""
    sent: list[dict[str, Any]] = []

    def record(username: str, event_type: str, path: str, thread_id: str, **more: Any) -> str:
        """Keep one push."""
        links = sorted(more.pop("link_ids"))
        sent.append({"user": username, "event": event_type, "path": path, "thread": thread_id, "links": links, **more})
        return "queued"

    monkeypatch.setattr(dispatch, "send_push", record)
    configure_notification_preferences(engine)
    yield sent
    configure_notification_preferences(None)


@pytest.fixture
async def signals(engine: Engine, pushes: list[dict[str, Any]]) -> AsyncIterator[Home]:
    """Return a paired home on one copy, whose pushes are recorded."""
    copy = Copy(relay_app(engine, MemoryStore()))
    async with http() as client:
        yield Home(engine, client, copy.url, copy.url)
    copy.stop()


async def test_a_signal_gives_one_push_with_the_name_of_the_computer(
    signals: Home, pushes: list[dict[str, Any]]
) -> None:
    """A repeat gives no second push. The chat is only an id, and the push of a request does not wait a day."""
    for kind, event_id in (("needs_you", "t:1"), ("done", "t:end"), ("failed", "u:end")):
        for _ in range(2):
            assert await signals.signal(signals.signed(kind, event_id)) == 204
    path = f"/computers/{signals.key.id}/chats/chat-1"
    same = {"user": ALICE, "path": path, "thread": "chat-1", "links": [signals.phone.id], "name": "Studio Mac"}
    assert pushes == [
        {**same, "event": "computer_needs_you", "collapse_id": "t:1", "signal": "needs_you", "ttl": 900},
        {**same, "event": "computer_done", "collapse_id": "t:end", "signal": "done", "ttl": 86400},
        {**same, "event": "computer_failed", "collapse_id": "u:end", "signal": "failed", "ttl": 86400},
    ]


@needs_redis
async def test_two_copies_give_one_push(home: Home, pushes: list[dict[str, Any]]) -> None:
    """The mark is in Redis, so the same signal at two servers is one push."""
    body = home.signed("needs_you")
    assert await asyncio.gather(*(home.signal(body, copy=copy) for copy in (home.first, home.second))) == [204, 204]
    assert len(pushes) == 1
    assert await home.signal(home.signed("answered"), copy=home.second) == 204
    assert [push.get("answered") for push in pushes] == [None, "turn:1"]


async def test_only_the_paired_phones_of_this_computer_get_the_push(
    signals: Home, pushes: list[dict[str, Any]]
) -> None:
    """A phone that is not paired, a removed one, and one that follows the chat get nothing."""
    second, stranger = _phone_link(signals.engine), _phone_link(signals.engine)
    signals.pair(second)
    assert await signals.signal(signals.signed("done", "e1")) == 204
    signals.remove()
    assert await signals.signal(signals.signed("done", "e2")) == 204
    assert await signals.signal(signals.signed("done", "e3", skip=[signals.phone_ids[second.id]])) == 204
    assert [push["links"] for push in pushes] == [sorted([signals.phone.id, second.id]), [second.id]]
    assert stranger.id not in str(pushes)


async def test_a_signal_needs_the_key_of_the_computer(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """A changed signal, a key of another computer, a phone, a text and a second computer send nothing."""
    good = signals.signed("done")
    assert await signals.signal({**good, "type": "failed"}) == "remote.invalid_signature"
    assert await signals.signal({**good, "event_id": "other"}) == "remote.invalid_signature"
    assert await signals.signal({**good, "skip_phone_ids": ["p"]}) == "remote.invalid_signature"
    assert await signals.signal({**good, "signature": "x"}) == "remote.invalid_signature"
    real, signals.key.private = signals.key.private, Key().private
    assert await signals.signal(signals.signed("done")) == "remote.invalid_signature"
    signals.key.private = real
    assert await signals.signal({**good, "title": "Fix the login"}) not in (204, None)
    assert await signals.signal(good, link=signals.phone) not in (204, None)
    # Another computer of the same account, with its own sign-in.
    assert await signals.signal(good, link=Link(signals.engine)) not in (204, None)
    assert pushes == []


async def test_an_answer_removes_the_push_one_time(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """The phones that got the push get the removal. An answer to an unknown event does nothing."""
    second = _phone_link(signals.engine)
    signals.pair(second)
    await signals.signal(signals.signed("needs_you", "e1", skip=[signals.phone_ids[second.id]]))
    for event_id in ("e0", "e1", "e1"):
        assert await signals.signal(signals.signed("answered", event_id)) == 204
    assert [push.get("answered") for push in pushes] == [None, "e1"]
    assert pushes[1]["links"] == [signals.phone.id]
    assert "Studio" not in str(pushes[1])


async def test_a_repeat_keeps_the_list_of_the_phones(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """The phone that got the push opened the chat before the repeat. It still gets the removal, and one push."""
    second = _phone_link(signals.engine)
    signals.pair(second)
    first, other = (signals.phone_ids[link.id] for link in (signals.phone, second))
    for follows in (other, first):
        assert await signals.signal(signals.signed("needs_you", "e1", skip=[follows])) == 204
    assert await signals.signal(signals.signed("answered", "e1")) == 204
    assert [(push["links"], push.get("answered")) for push in pushes] == [
        ([signals.phone.id], None),
        ([signals.phone.id], "e1"),
    ]


async def test_an_answer_before_its_request_stops_the_push(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """The request can arrive late, for example from a try that the computer gave up."""
    for kind in ("answered", "needs_you", "answered", "needs_you"):
        assert await signals.signal(signals.signed(kind, "e1")) == 204
    assert pushes == []


async def test_a_repeat_in_a_full_hour_gives_no_summary(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """The phone has the push of this event already."""
    for number in range(relay.PUSHES_PER_HOUR):
        await signals.signal(signals.signed("done", f"e{number}"))
    assert await signals.signal(signals.signed("done", "e1")) == 204
    assert len(pushes) == relay.PUSHES_PER_HOUR


async def test_30_pushes_in_an_hour_and_then_one_summary(signals: Home, pushes: list[dict[str, Any]]) -> None:
    """A broken chat cannot fill the phone. The summary has no chat signal."""
    for number in range(relay.PUSHES_PER_HOUR + 5):
        assert await signals.signal(signals.signed("done", f"e{number}")) == 204
    assert len(pushes) == relay.PUSHES_PER_HOUR + 1
    assert (pushes[-1]["event"], pushes[-1].get("signal")) == ("computer_more", None)
    assert {push["event"] for push in pushes[:-1]} == {"computer_done"}


async def test_each_full_hour_gets_its_own_summary(engine: Engine, pushes: list[dict[str, Any]]) -> None:
    """The first summary comes late in its hour, and does not hold back the one of the next hour."""
    now = [1_000_000.0]
    copy = Copy(relay_app(engine, MemoryStore(lambda: now[0])))
    async with http() as client:
        home = Home(engine, client, copy.url, copy.url)
        for hour, full_after in enumerate((3500, 0)):
            for number in range(relay.PUSHES_PER_HOUR + 5):
                if number == relay.PUSHES_PER_HOUR:
                    now[0] += full_after
                assert await home.signal(home.signed("done", f"e{hour}-{number}")) == 204
            now[0] += 100
    copy.stop()
    hour_events = ["computer_done"] * relay.PUSHES_PER_HOUR + ["computer_more"]
    assert [push["event"] for push in pushes] == hour_events * 2


@pytest.mark.parametrize(
    ("off", "sent"),
    [
        (("answer_ready",), ["computer_needs_you"]),
        (("approval_needed",), ["computer_needs_you", "computer_done", "computer_failed"]),
        (("approval_needed", "question"), ["computer_done", "computer_failed"]),
    ],
)
async def test_the_switches_of_the_chat_events_hold(
    signals: Home, pushes: list[dict[str, Any]], off: tuple[str, ...], sent: list[str]
) -> None:
    """The iPhone switches that the person has now also cover the computer."""
    with Session(signals.engine) as session, session.begin():
        grid = {name: {"ios": False} for name in off}
        session.add(NotificationPreferenceModel(username=ALICE, channel_grid=grid))
    for number, kind in enumerate(("needs_you", "done", "failed")):
        assert await signals.signal(signals.signed(kind, f"e{number}")) == 204
    assert [push["event"] for push in pushes] == sent


async def test_a_push_that_failed_on_the_way_goes_out_with_the_repeat(
    signals: Home, pushes: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store loses its connection before it knows the event, so the computer sends the signal again."""
    real = MemoryStore.remember
    errors: list[Exception] = [DomainError("remote.unavailable", status=503)]

    async def remember(self: MemoryStore, *arguments: Any, **more: Any) -> Any:
        """Fail one time."""
        if errors:
            raise errors.pop()
        return await real(self, *arguments, **more)

    monkeypatch.setattr(MemoryStore, "remember", remember)
    assert await signals.signal(signals.signed("done")) == "remote.unavailable"
    assert await signals.signal(signals.signed("done")) == 204
    assert len(pushes) == 1


def test_the_written_contract_has_every_event_and_code_of_the_relay() -> None:
    """``relay.md`` is what the clients read, so a new name or time in the code needs a line there."""
    contract = (Path(__file__).parents[4] / "contracts" / "remote-control" / "relay.md").read_text()
    source = Path(relay.__file__).read_text() + Path(remote_control.__file__).read_text()
    codes = set(re.findall(r'"(remote\.(?!ready|result|events)[a-z_]+|ai_consent\.required)"', source))
    # The two codes of the read script.
    codes |= {"remote.stream_reset", "remote.stream_replaced"}
    assert len(codes) > 20
    assert sorted(code for code in codes if f"`{code}`" not in contract) == []
    events = set(re.findall(r'_emit\(\s*send,\s*"([a-z_]+)"', source)) | {
        "phone_connected",
        "message",
        "computer_online",
    }
    assert events >= {"ready", "closed", "removed_phones", "presence", "computer_offline"}
    assert sorted(event for event in events if f"`{event}`" not in contract) == []
    for seconds in (relay.HEARTBEAT_SECONDS, relay.SILENCE_SECONDS, relay.OFFLINE_SECONDS):
        assert f"{seconds:g} seconds" in contract


@pytest.mark.parametrize("kind", ["computer", "phone", "pairing"])
async def test_each_stream_has_an_idle_frame(engine: Engine, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """The relay sends it when it has nothing else to send, on each stream."""
    monkeypatch.setattr(relay, "HEARTBEAT_SECONDS", 1.0)
    copy = Copy(relay_app(engine, MemoryStore()))
    async with http() as client:
        home = Home(engine, client, copy.url, copy.url)
        if kind == "pairing":
            stream = await open_sse(client, f"{copy.url}/remote-control/pairing", home.phone.headers)
        else:
            stream = await (home.computer() if kind == "computer" else home.reader())
        await stream.next("ready")
        await asyncio.sleep(4.5)
        assert 2 <= stream.pings <= 4
        await stream.close()
    copy.stop()


# --- Two copies over HTTP ---


@needs_redis
async def test_two_copies_pass_messages_in_order_over_reconnects(home: Home) -> None:
    """The devices are on different copies and change them. Nothing is lost, repeated or out of order."""
    computer = await home.computer()
    assert await computer.next("ready") == {"resumed": False, "removed_phones": []}
    phone = await home.reader()
    assert await phone.next("ready") == {"resumed": False, "computer_online": True}
    assert await computer.next("phone_connected") == home.names
    assert set(home.names) == {"pairing_id", "phone_id"}
    assert len(set(home.names.values())) == 2

    texts = [f"{MARKER} {n}" for n in range(30)]
    sealed = [home.stop_command(text) for text in texts]
    assert await home.command(*sealed[:10]) == (200, 10)
    assert await home.got(computer, 10) == texts[:10]
    # The answer of this POST got lost, so the phone sends it again, to the other copy.
    assert await home.command(*sealed[8:15], copy=home.first) == (200, 5)
    await computer.close()
    # What the device read before the connection broke.
    early = await home.got(computer, computer.frames.qsize())
    computer = await home.computer(home.second, computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True
    assert await home.command(*sealed[15:]) == (200, 15)
    assert early + await home.got(computer, 20 - len(early)) == texts[10:]
    await computer.quiet()

    answers = [home.answers.seal("remote.events", text) for text in texts]
    assert await home.answer(*answers[:10]) == 10
    assert await home.got(phone, 10, home.answers) == texts[:10]
    await phone.close()
    # The phone is away. Its answers wait, and it continues on the other copy.
    assert await home.answer(*answers[5:20], copy=home.second) == 10
    phone = await home.reader(home.first, phone.last_id)
    assert (await phone.next("ready"))["resumed"] is True
    assert await home.answer(*answers[20:]) == 10
    assert await home.got(phone, 20, home.answers) == texts[10:]
    await phone.quiet()
    # A phone that continues does not start a new session.
    await computer.quiet(0.1)
    # One row for each command, also for the repeated ones.
    assert home.audit() == [("chats.stop", "ok")] * 30


@needs_redis
async def test_who_can_reach_a_computer(home: Home) -> None:
    """Another account gets 404. A phone that is not paired, was removed or signed out gets nothing."""
    computer = await home.computer()
    bob, stranger = _phone_link(home.engine, BOB), _phone_link(home.engine)
    second, bob_mac = Link(home.engine), Link(home.engine, BOB)
    not_found, not_paired = (404, "remote.computer_not_found"), (403, "remote.not_paired")

    async def phone_answers(phone: Link) -> set[tuple[int, Any]]:
        """Return the refusals of both phone routes."""
        with pytest.raises(SseError) as refused:
            await home.reader(phone=phone)
        return {refused.value.answer, await home.command(home.stop_command(), phone=phone)}

    assert await phone_answers(bob) == {not_found}
    assert await phone_answers(stranger) == {not_paired}
    for mac in (second, bob_mac):
        with pytest.raises(SseError) as refused:
            await open_sse(home.client, f"{home.first}{home.path}/commands", mac.headers)
        assert refused.value.answer == not_found
        body = {"messages": []}
        response = await home.client.post(f"{home.first}{home.path}/events", headers=mac.headers, json=body)
        assert (response.status_code, response.json()["code"]) == not_found
    for headers in (_web(), {}):
        for method, part in (("GET", "commands"), ("GET", "events"), ("POST", "commands"), ("POST", "events")):
            response = await home.client.request(method, f"{home.first}{home.path}/{part}", headers=headers, json={})
            assert response.status_code in {401, 403}, (method, part)
    # The computer cannot write to a phone of another account, or to one that it did not pair.
    for phone in (bob, stranger):
        assert await home.answer(home.answers.seal("remote.events", ""), phone=phone) == "remote.not_paired"
    home.remove()
    assert await phone_answers(home.phone) == {not_paired}
    home.phone.revoke()
    assert await phone_answers(home.phone) == {(401, "desktop.link_revoked")}
    await computer.close()


@needs_redis
async def test_a_message_names_the_devices_of_its_call(home: Home) -> None:
    """A session or request for another computer or phone does not go through."""
    computer = await home.computer()
    await computer.next("ready")
    wrong = (400, "remote.wrong_device")
    other_phone, other_computer = Channel(home.key.id), Channel(phone_id=home.names["phone_id"])
    for channel in (other_phone, other_computer):
        assert await home.command(channel.seal("chats.stop", "")) == wrong
        assert await home.answer(channel.seal("remote.events", "")) == "remote.wrong_device"
    assert await home.command(pair_request("c" * 32)) == wrong
    await computer.quiet()


@needs_redis
@pytest.mark.parametrize(
    ("values", "computer_code", "phone_code"),
    [
        # A new key on the same link leaves this row with no link (SKY-1736).
        ({"link_id": "", "enabled": False}, "remote.computer_not_found", "remote.phone_control_off"),
        ({"link_id": ""}, "remote.computer_not_found", "remote.computer_signed_out"),
        ({"enabled": False}, "remote.phone_control_off", "remote.phone_control_off"),
    ],
)
async def test_a_computer_that_is_off_or_has_no_link_is_closed(
    home: Home, values: dict[str, Any], computer_code: str, phone_code: str
) -> None:
    """Open streams end and new ones do not start."""
    computer, phone = await home.computer(), await home.reader()
    await phone.next("ready")
    await computer.next("ready")
    await computer.next("phone_connected")
    with Session(home.engine) as session, session.begin():
        session.execute(update(RemoteComputerModel).values(**values))
    assert await home.command(home.stop_command()) == (409, phone_code)
    assert (await phone.next("closed", 5))["code"] == phone_code
    assert (await computer.next("closed", 5))["code"] == computer_code
    for open_again, code in ((home.computer, computer_code), (home.reader, phone_code)):
        with pytest.raises(SseError) as refused:
            await open_again()
        assert refused.value.answer[1] == code


@needs_redis
async def test_a_computer_without_the_approval_of_a_person_is_closed(home: Home) -> None:
    """Its link stays signed in, but it has no ``remote`` scope any more. Open streams end, and no call works."""
    computer, phone = await home.computer(), await home.reader()
    await phone.next("ready")
    await computer.next("ready")
    await computer.next("phone_connected")
    with Session(home.engine) as session, session.begin():
        session.execute(
            update(DesktopLinkModel).where(DesktopLinkModel.id == home.mac.id).values(scopes="identity remotely sync")
        )
    assert await home.command(home.stop_command()) == (409, "remote.computer_signed_out")
    assert (await phone.next("closed", 5))["code"] == "remote.computer_signed_out"
    assert (await computer.next("closed", 5))["code"] == "desktop.scope_missing"
    assert await home.answer() == "desktop.scope_missing"
    for open_again, code in ((home.computer, "desktop.scope_missing"), (home.reader, "remote.computer_signed_out")):
        with pytest.raises(SseError) as refused:
            await open_again()
        assert refused.value.answer[1] == code
    # It is also not among the computers that a phone can pair with.
    with Session(home.engine) as session:
        assert relay._open_computers(session, ALICE) == []


@needs_redis
async def test_a_command_never_waits_for_a_computer(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """No connection, a closed one and one with no heartbeat are offline at once."""
    offline = (409, "remote.offline")
    assert await home.command(home.stop_command()) == offline
    computer = await home.computer()
    await computer.next("ready")
    assert await home.command(home.stop_command("first")) == (200, 1)
    await home.got(computer, 1)
    await computer.close()
    await asyncio.sleep(0.5)
    assert await home.command(home.stop_command()) == offline
    assert [result for _, result in home.audit()] == ["remote.offline", "ok", "remote.offline"]

    monkeypatch.setattr(relay, "OFFLINE_SECONDS", 2)
    computer = await home.computer()
    await computer.next("ready")
    for _ in range(3):
        await asyncio.sleep(1)
        assert await home.answer() == 0
    # The connection stays open, but the computer stops.
    assert await home.command(home.stop_command("late")) == (200, 1)
    await home.got(computer, 1)
    assert (await computer.next("closed", 5))["code"] == "remote.stream_reset"
    assert await home.command(home.stop_command()) == offline
    with pytest.raises(SseError) as refused:
        await home.computer(after=computer.last_id)
    assert refused.value.answer == (410, "remote.cursor_expired")


@needs_redis
async def test_a_new_session_of_the_computer_deletes_what_waits(home: Home) -> None:
    """A command that an old connection did not get never runs in a new session."""
    store = RedisStore(home.redis_url)
    box = relay.computer_box(ALICE, home.key.id)
    # The old connection is dead, but the server does not know it yet.
    await store.attach(box, "dead", None, 45)
    phone = await home.reader()
    await phone.next("ready")
    assert await home.command(home.stop_command("old")) == (200, 1)
    computer = await home.computer()
    await computer.next("ready")
    # The computer learns of the phone that is already there, because it starts the session.
    assert await computer.next("phone_connected") == home.names
    assert await home.command(home.stop_command("new")) == (200, 1)
    assert await home.got(computer, 1) == ["new"]


@needs_redis
async def test_the_newest_stream_wins_on_another_copy(home: Home) -> None:
    """A second stream of the same device closes the first one, and only it gets messages."""
    old_computer, old_phone = await home.computer(home.first), await home.reader(home.first)
    await old_computer.next("ready")
    await old_computer.next("phone_connected")
    await old_phone.next("ready")
    computer, phone = await home.computer(home.second), await home.reader(home.second)
    assert (await old_computer.next("closed"))["code"] == "remote.stream_replaced"
    assert (await old_phone.next("closed"))["code"] == "remote.stream_replaced"
    await computer.next("ready")
    await phone.next("ready")
    await computer.next("phone_connected")
    assert await home.command(home.stop_command("one")) == (200, 1)
    while (name := (await asyncio.wait_for(computer.frames.get(), 5)))[0] == "phone_connected":
        pass
    assert home.channel.open(name[1]["text"])[1] == "one"


@needs_redis
async def test_the_computer_gets_the_removals_first_and_confirms_them(home: Home) -> None:
    """A phone that was removed while the computer was offline is in the first event, and it can send nothing."""
    second = _phone_link(home.engine)
    second_id = home.pair(second)
    home.remove()
    computer = await home.computer()
    assert await computer.next("ready") == {"resumed": False, "removed_phones": [home.names]}
    assert await home.command(home.stop_command()) == (403, "remote.not_paired")
    other = home.new_channel(second_id)
    assert await home.command(other.seal("chats.stop", "good"), phone=second) == (200, 1)
    assert await home.got(computer, 1, other) == ["good"]

    def confirmed(pairing: str) -> bool:
        """Return whether the server stored the confirmation."""
        with Session(home.engine) as session:
            return session.get_one(RemotePhoneModel, pairing).removal_confirmed_at is not None

    # Sending the list stores nothing.
    await asyncio.sleep(relay.CHECK_SECONDS + 0.5)
    assert not confirmed(home.pairing)
    url = f"{home.second}{home.path}/phones/{home.pairing}/removed"
    assert (await home.client.post(url, headers=home.mac.headers)).status_code == 204
    assert confirmed(home.pairing)
    started = time.monotonic()
    home.remove(second_id)
    while True:
        phones = (await computer.next("removed_phones"))["removed_phones"]
        if [phone["pairing_id"] for phone in phones] == [second_id]:
            break
    assert time.monotonic() - started < 5
    assert not confirmed(second_id)


@needs_redis
async def test_a_waiting_command_of_a_removed_phone_does_not_reach_the_computer(home: Home) -> None:
    """The person removes the phone between its POST and the read of the computer."""
    first = await home.computer()
    await first.next("ready")
    await home.command(home.stop_command("one"))
    await home.got(first, 1)
    await first.close()
    # The connection breaks, and the server still takes one command for it.
    store = RedisStore(home.redis_url)
    box = relay.computer_box(ALICE, home.key.id)
    await store.attach(box, "dead", Cursor.read(first.last_id or ""), 45)
    assert await home.command(home.stop_command("two")) == (200, 1)
    home.remove()
    computer = await home.computer(after=first.last_id)
    assert (await computer.next("ready"))["removed_phones"] != []
    await computer.quiet()


@needs_redis
async def test_a_waiting_command_stays_dropped_after_the_confirmation(home: Home) -> None:
    """The computer confirms the removal and connects again from the same id. The old command still does not pass."""
    first = await home.computer()
    await first.next("ready")
    await home.command(home.stop_command("one"))
    await home.got(first, 1)
    await first.close()
    store = RedisStore(home.redis_url)
    box = relay.computer_box(ALICE, home.key.id)
    await store.attach(box, "dead", Cursor.read(first.last_id or ""), 45)
    assert await home.command(home.stop_command("two")) == (200, 1)
    home.remove()
    url = f"{home.second}{home.path}/phones/{home.pairing}/removed"
    assert (await home.client.post(url, headers=home.mac.headers)).status_code == 204
    computer = await home.computer(after=first.last_id)
    assert (await computer.next("ready"))["removed_phones"] == []
    await computer.quiet()


@needs_redis
async def test_a_phone_that_paired_a_moment_ago_reaches_the_computer(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream does not know the new pairing from its last check, and it still passes the first messages."""
    monkeypatch.setattr(relay, "CHECK_SECONDS", 30)
    computer = await home.computer()
    await computer.next("ready")
    second = _phone_link(home.engine)
    second_id = home.pair(second)
    stream = await home.reader(phone=second)
    await stream.next("ready")
    assert (await computer.next("phone_connected"))["pairing_id"] == second_id
    channel = home.new_channel(second_id)
    assert await home.command(channel.seal("chats.stop", "hello"), phone=second) == (200, 1)
    assert await home.got(computer, 1, channel) == ["hello"]


@needs_redis
async def test_a_batch_with_a_lost_answer_repeats_no_pairing_message(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The batch went in, but the device gets 503 and sends it again. This holds in both directions."""
    new_phone = _phone_link(home.engine)
    computer = await home.computer()
    await computer.next("ready")
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    assert await home.offer(offer) == (204, None)
    phone = await open_sse(home.client, f"{home.second}/remote-control/pairing", new_phone.headers)
    await phone.next("ready")
    await phone.next("message")
    real, is_lost = RedisStore.put, True

    async def failing(store: RedisStore, *args: Any, **options: Any) -> list[bool]:
        """Lose each second answer."""
        nonlocal is_lost
        answer = await real(store, *args, **options)
        is_lost = not is_lost
        if not is_lost:
            raise DomainError("remote.unavailable", status=503)
        return answer

    monkeypatch.setattr(RedisStore, "put", failing)
    reveal = json.dumps(
        {
            "kind": "pair.reveal",
            "computer_nonce": pairing.to_base64(b"n" * pairing.NONCE_BYTES),
            "mac": pairing.to_base64(b"m" * 32),
        }
    )
    assert await home.answer(reveal, phone=new_phone) == "remote.unavailable"
    assert await home.answer(reveal, phone=new_phone) == 0
    assert (await phone.next("message"))["text"] == reveal
    await phone.quiet()
    request = pair_request(home.key.id)
    assert await home.command(request, phone=new_phone) == (503, "remote.unavailable")
    assert await home.command(request, phone=new_phone) == (200, 0)
    assert (await computer.next("message"))["text"] == request
    await computer.quiet()


@needs_redis
async def test_an_empty_redis_in_a_turn_starts_new_sessions_and_runs_nothing_twice(
    home: Home, redis_server: RedisServer
) -> None:
    """Both ends learn of the loss. The phone repeats its command in the new session, and it runs one time."""
    runs: Counter[str] = Counter()

    async def work(stream: Sse) -> None:
        """Run commands as the computer does: a known command id does nothing."""
        [text] = await home.got(stream, 1)
        if not runs[text]:
            runs[text] += 1

    computer, phone = await home.computer(), await home.reader()
    await computer.next("ready")
    await computer.next("phone_connected")
    await phone.next("ready")
    old = home.stop_command("command id 1")
    assert await home.command(old) == (200, 1)
    await work(computer)
    redis_server.client.flushall()
    assert (await computer.next("closed"))["code"] == "remote.stream_reset"
    assert (await phone.next("closed"))["code"] == "remote.stream_reset"
    assert await home.command(old) == (409, "remote.offline")
    for again, stream in ((home.computer, computer), (home.reader, phone)):
        with pytest.raises(SseError) as refused:
            await again(after=stream.last_id)
        assert refused.value.answer == (410, "remote.cursor_expired")
    phone = await home.reader()
    computer = await home.computer()
    await computer.next("ready")
    await computer.next("phone_connected")
    await phone.next("ready")
    home.channel = home.new_channel()
    assert await home.command(home.stop_command("command id 1")) == (200, 1)
    await work(computer)
    assert await home.command(home.stop_command("command id 2")) == (200, 1)
    await work(computer)
    assert runs == {"command id 1": 1, "command id 2": 1}
    assert await home.answer(home.answers.seal("remote.result", "done")) == 1
    assert await home.got(phone, 1, home.answers) == ["done"]


# --- Consent and limits ---


@needs_redis
async def test_model_work_needs_consent_and_stop_does_not(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without consent each command of the list is refused. The person can still stop, deny and follow."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1000)
    computer = await home.computer()
    await computer.next("ready")
    refusal = (403, "ai_consent.required")
    # Written here too, so that a change of the message list needs a second look.
    needed = {
        "chats.send",
        "chats.queue",
        "chats.edit_queued",
        "chats.send_queued",
        "chats.resume_queue",
        "chats.steer",
        "chats.answer",
        "chats.compact",
        "new_chat.start",
        "controls.answer_plan",
    }
    for name in sorted(needed):
        assert await home.command(home.channel.seal(name, "")) == refusal, name
    # The whole batch is refused, so that nothing runs out of order.
    assert await home.command(home.stop_command(), home.channel.seal("chats.send", "")) == refusal
    free = sorted(protocol.COMMANDS.keys() - needed)
    assert {"chats.stop", "chats.deny", "chats.follow", "command.status"} <= set(free)
    assert await home.command(*(home.channel.seal(name, name) for name in free)) == (200, len(free))
    assert await home.got(computer, len(free)) == free
    results = Counter(result for _, result in home.audit())
    assert results == {"ai_consent.required": len(needed) + 2, "ok": len(free)}

    def accept(username: str, version: int) -> None:
        """Store the consent of an account to a version of the text."""
        with Session(home.engine) as session, session.begin():
            session.merge(AiConsentModel(username=username, text_version=version, accepted_at=datetime.now(UTC)))

    # Neither the consent of another person nor an old text counts.
    accept(BOB, phone_auth.AI_CONSENT_TEXT_VERSION)
    accept(ALICE, phone_auth.AI_CONSENT_TEXT_VERSION - 1)
    assert await home.command(home.channel.seal("chats.send", "hello")) == refusal
    accept(ALICE, phone_auth.AI_CONSENT_TEXT_VERSION)
    assert await home.command(home.channel.seal("chats.send", "hello")) == (200, 1)
    assert await home.got(computer, 1) == ["hello"]


@needs_redis
async def test_each_limit_has_its_own_code_and_both_copies_count_together(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commands and parts have two rates. A batch has a size and a length."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 5)
    monkeypatch.setattr(relay, "PARTS_PER_MINUTE", 8)
    computer = await home.computer()
    await computer.next("ready")
    copies = [home.first, home.second]
    answers = await asyncio.gather(*(home.command(home.stop_command(), copy=copies[n % 2]) for n in range(12)))
    assert Counter(answers) == {(200, 1): 5, (429, "remote.command_rate"): 7}
    parts = [home.channel.seal(name, "") for name in ("terminal.input", "files.read", "attachments.part") * 3]
    answers = [await home.command(part, copy=copies[n % 2]) for n, part in enumerate(parts)]
    assert answers == [(200, 1)] * 8 + [(429, "remote.part_rate")]
    # A flood writes one row for the refusals of a minute.
    assert Counter(result for _, result in home.audit()) == {"ok": 13, "remote.command_rate": 1, "remote.part_rate": 1}
    # Another command type gets its own row, and a repeat of it does not.
    for name in ("chats.deny", "chats.deny", "chats.stop"):
        assert await home.command(home.channel.seal(name, "")) == (429, "remote.command_rate")
    refused = [row for row in home.audit() if row[1] == "remote.command_rate"]
    assert sorted(refused) == [("chats.deny", "remote.command_rate"), ("chats.stop", "remote.command_rate")]
    limit = settings.remote_control_max_batch_bytes
    too_large = (413, "remote.batch_too_large")
    assert await home.command(home.channel.seal("chats.stop", "x" * limit)) == too_large
    assert await home.command("x" * (limit + 1)) == too_large
    assert await home.command("x" * (4 * limit)) == too_large
    assert await home.command(*["x"] * 101) == too_large
    assert await home.answer("x" * (limit + 1)) == "remote.batch_too_large"


@needs_redis
async def test_a_batch_over_one_limit_takes_nothing_from_the_others(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused batch leaves the parts and the pairing tries as they were."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1)
    monkeypatch.setattr(relay, "PARTS_PER_MINUTE", 8)
    computer = await home.computer()
    await computer.next("ready")
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    assert await home.offer(offer) == (204, None)
    assert await home.command(home.stop_command()) == (200, 1)

    def parts(count: int) -> list[str]:
        """Seal new parts of a file."""
        return [home.channel.seal("attachments.part", "") for _ in range(count)]

    for _ in range(6):
        batch = [pair_request(home.key.id), home.stop_command(), *parts(4)]
        assert await home.command(*batch) == (429, "remote.command_rate")
    assert await home.command(*parts(8)) == (200, 8)
    assert await home.command(*(pair_request(home.key.id) for _ in range(5))) == (200, 5)
    assert await home.command(pair_request(home.key.id)) == (429, "remote.pairing_tries")


@needs_redis
async def test_a_batch_that_can_never_fit_a_limit_names_the_limit(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """A retry can never help, so the answer is 413 with what fits, and it counts nothing."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 5)
    monkeypatch.setattr(relay, "PARTS_PER_MINUTE", 8)
    computer = await home.computer()
    await computer.next("ready")
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    assert await home.offer(offer) == (204, None)

    def commands(count: int, name: str = "chats.stop") -> list[str]:
        """Seal new commands."""
        return [home.channel.seal(name, "") for _ in range(count)]

    def requests(count: int) -> list[str]:
        """Make new pairing requests."""
        return [pair_request(home.key.id) for _ in range(count)]

    async def refusal(texts: list[str]) -> tuple[int, str, dict[str, Any]]:
        """Return the complete refusal."""
        url = f"{home.second}{home.path}/commands"
        response = await home.client.post(url, headers=home.phone.headers, json={"messages": texts})
        body = response.json()
        return response.status_code, body["code"], body["params"]

    code = "remote.batch_too_large"
    size = settings.remote_control_max_batch_bytes
    for _ in range(2):
        assert await refusal(commands(6)) == (413, code, {"limit": 5, "unit": "commands"})
        assert await refusal(commands(9, "attachments.part")) == (413, code, {"limit": 8, "unit": "parts"})
        assert await refusal(requests(6)) == (413, code, {"limit": 5, "unit": "pairing_requests"})
    assert await refusal(["x"] * 101) == (413, code, {"limit": 100, "unit": "messages"})
    assert await refusal(["x" * (size + 1)]) == (413, code, {"limit": size, "unit": "bytes"})
    assert sorted(home.audit()) == [("attachments.part", code), ("chats.stop", code)]
    assert await home.command(*commands(5), *commands(8, "attachments.part"), *requests(5)) == (200, 18)


@needs_redis
async def test_each_refusal_of_a_paired_phone_has_an_audit_row(home: Home, redis_server: RedisServer) -> None:
    """The row has the code, and a repeat in the same minute adds none, also with no Redis."""
    expected: list[tuple[str, str]] = []

    async def refused(status: int, code: str, *texts: str) -> None:
        """Send a batch three times and expect one row for each command type."""
        for _ in range(3):
            assert await home.command(*texts) == (status, code)
        expected.extend((name, code) for name in ("chats.deny", "chats.stop"))
        assert sorted(home.audit()) == sorted(expected)

    other = Channel(home.key.id)
    await refused(400, "remote.wrong_device", *(other.seal(name, "") for name in ("chats.stop", "chats.deny")))

    def batch() -> list[str]:
        """Seal new commands."""
        return [home.channel.seal(name, "") for name in ("chats.stop", "chats.deny", "chats.stop")]

    await refused(409, "remote.not_pairing", pair_request(home.key.id), *batch())

    def change(**values: Any) -> None:
        """Change the computer in the database."""
        with Session(home.engine) as session, session.begin():
            session.execute(update(RemoteComputerModel).values(**values))

    change(enabled=False)
    await refused(409, "remote.phone_control_off", *batch())
    change(enabled=True, link_id="")
    await refused(409, "remote.computer_signed_out", *batch())
    change(link_id=home.mac.id)
    redis_server.stop()
    await refused(503, "remote.unavailable", *batch())


@needs_redis
async def test_one_command_has_one_row_with_its_real_result(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """The computer got the command, and the answer was lost. No later refusal of the repeat changes the row."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 4)
    monkeypatch.setattr(phone_auth, "require_ai_consent", lambda *_: None)
    computer = await home.computer()
    await computer.next("ready")
    real, is_lost = RedisStore.put, True

    async def lost(store: RedisStore, *args: Any, **options: Any) -> list[bool]:
        """Lose the first answer."""
        nonlocal is_lost
        answer = await real(store, *args, **options)
        if is_lost:
            is_lost = False
            raise DomainError("remote.unavailable", status=503)
        return answer

    monkeypatch.setattr(RedisStore, "put", lost)
    sent = home.channel.seal("chats.send", "text")
    assert await home.command(sent) == (503, "remote.unavailable")
    # Nobody knows yet if it went through.
    assert home.audit() == [("chats.send", "remote.unavailable")]
    assert await home.command(sent, sent) == (200, 0)
    assert await home.got(computer, 1) == ["text"]
    done = [("chats.send", "ok")]
    assert home.audit() == done

    async def refuse(_store: RedisStore, *_: Any, **__: Any) -> list[bool]:
        """Refuse as a full mailbox does."""
        raise DomainError("remote.queue_full", status=429)

    monkeypatch.setattr(RedisStore, "put", refuse)
    assert (await home.command(sent))[1] == "remote.queue_full"
    monkeypatch.setattr(RedisStore, "put", real)
    assert await home.command(sent) == (429, "remote.command_rate")
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1000)

    def no_consent(*_: Any) -> None:
        """Refuse as without consent."""
        raise DomainError("ai_consent.required", status=403)

    monkeypatch.setattr(phone_auth, "require_ai_consent", no_consent)
    assert await home.command(sent) == (403, "ai_consent.required")
    await computer.close()
    await asyncio.sleep(0.5)
    monkeypatch.setattr(phone_auth, "require_ai_consent", lambda *_: None)
    assert await home.command(sent) == (409, "remote.offline")
    with Session(home.engine) as session, session.begin():
        session.execute(update(RemoteComputerModel).values(enabled=False))
    assert await home.command(sent) == (409, "remote.phone_control_off")
    assert home.audit() == done

    # The other way: refused first, then it goes through. The refusal of a repeat used up no mark of a new command.
    later = home.channel.seal("chats.send", "later")
    assert await home.command(sent, later) == (409, "remote.phone_control_off")
    assert sorted(home.audit()) == [*done, ("chats.send", "remote.phone_control_off")]
    with Session(home.engine) as session, session.begin():
        session.execute(update(RemoteComputerModel).values(enabled=True))
    assert await home.command(later) == (409, "remote.offline")
    computer = await home.computer(after=computer.last_id)
    assert await home.command(later) == (200, 1)
    assert home.audit() == done * 2


async def test_a_hosted_server_with_no_redis_also_writes_the_refusal(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database alone bounds the rows."""
    monkeypatch.setattr(settings, "redis_url", None)
    monkeypatch.setattr(settings, "local_mode", False)
    copy = Copy(relay_app(engine, None))
    async with http() as client:
        home = Home(engine, client, copy.url, copy.url)
        for _ in range(3):
            assert await home.command(home.stop_command(), home.stop_command()) == (503, "remote.unavailable")
        assert home.audit() == [("chats.stop", "remote.unavailable")]
    copy.stop()


@needs_redis
async def test_a_full_batch_of_one_message_passes(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """The largest message of the contract fits: 190 KB before the encryption."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1000)
    computer = await home.computer()
    await computer.next("ready")
    text = "x" * (190 * 1024)
    for _ in range(3):
        assert await home.command(home.stop_command(text)) == (200, 1)
        assert await home.got(computer, 1) == [text]


@needs_redis
@pytest.mark.parametrize("kind", ["phone", "pairing", "computer"])
async def test_a_loop_of_new_streams_is_refused_and_a_reconnect_is_not(
    home: Home, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Each new session counts. The refusal leaves the open stream alone and sends nothing to the computer."""
    monkeypatch.setattr(relay, "NEW_STREAMS_PER_MINUTE", 3, raising=False)
    new_phone = _phone_link(home.engine)

    async def open_again(copy: str, after: str | None = None) -> Sse:
        """Open the stream under test."""
        if kind == "computer":
            return await home.computer(copy, after)
        if kind == "phone":
            return await home.reader(copy, after)
        return await open_sse(home.client, f"{copy}/remote-control/pairing", new_phone.headers, after)

    computer = None if kind == "computer" else await home.computer()
    if computer:
        await computer.next("ready")
    copies = [home.first, home.second]
    for number in range(3):
        stream = await open_again(copies[number % 2])
        await stream.next("ready")
        if computer and kind == "phone":
            await computer.next("phone_connected")
    limited = (429, "remote.stream_rate")
    for number in range(3):
        with pytest.raises(SseError) as refused:
            await open_again(copies[number % 2])
        assert refused.value.answer == limited
    await stream.quiet()
    assert not stream.ended.is_set()
    # A phone that changes its network continues, as often as it must.
    for number in range(5):
        await stream.close()
        stream = await open_again(copies[number % 2], stream.last_id)
        assert (await stream.next("ready"))["resumed"] is True
    # A wrong cursor starts no session, so it counts nothing and tells nobody.
    for after in ("junk", f"{'0' * 16}.1-0"):
        with pytest.raises(SseError) as refused:
            await open_again(home.first, after)
        assert refused.value.answer == (410, "remote.cursor_expired")
    if computer:
        await computer.quiet()


async def test_a_limit_tells_when_to_try_again(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer has the seconds in the error and in the standard header."""
    monkeypatch.setattr(relay, "NEW_STREAMS_PER_MINUTE", 0, raising=False)
    passes = relay.Relay(_Store(engine), MemoryStore())
    with pytest.raises(DomainError) as refused:
        await passes.pairing_stream(ALICE, _phone_link(engine).id, None)
    wait = refused.value.params["retry_after"]
    assert 0 < wait <= 60
    assert refused.value.headers == {"Retry-After": str(wait)}


@needs_redis
async def test_the_backlog_of_one_phone_does_not_stop_another_phone(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The computer reads nothing now. Phone A fills its share, and the stop of phone B still arrives after it."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1000)
    second = _phone_link(home.engine)
    channel = home.new_channel(home.pair(second))
    store = RedisStore(home.redis_url)
    start = await store.attach(relay.computer_box(ALICE, home.key.id), "slow", None, 45)
    sent = []
    # Smaller and smaller, so that not even a stop fits any more.
    for size in (100_000, 10_000, 1_000, 0):
        while (answer := await home.command(home.stop_command("x" * size))) == (200, 1):
            sent.append("x" * size)
        assert answer == (429, "remote.queue_full")
    assert await home.command(channel.seal("chats.stop", "stop"), phone=second) == (200, 1)
    computer = await home.computer(after=str(start))
    await computer.next("ready")
    assert await home.got(computer, len(sent)) == sent
    assert await home.got(computer, 1, channel) == ["stop"]
    # The computer has all, so phone A can send again.
    await asyncio.sleep(1.2)
    assert await home.command(home.stop_command("again")) == (200, 1)


@needs_redis
async def test_a_phone_reads_the_open_offers_and_its_tries_are_counted(home: Home) -> None:
    """A typed code names no computer, so the phone gets each open offer of its account, early or late."""
    new_phone, bob = _phone_link(home.engine), _phone_link(home.engine, BOB)
    pairings = [pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE) for _ in range(2)]
    offer, second_offer = (opened.offer() for opened in pairings)

    async def pairing_stream(copy: str, phone: Link = new_phone) -> Sse:
        """Open the pairing stream of a phone."""
        stream = await open_sse(home.client, f"{copy}/remote-control/pairing", phone.headers)
        await stream.next("ready")
        return stream

    computer = await home.computer()
    await computer.next("ready")
    # The phone is first: it gets the offer when the computer shows a code.
    phone, stranger = await pairing_stream(home.second), await pairing_stream(home.first, bob)
    assert await home.command(pair_request(home.key.id), phone=new_phone) == (409, "remote.not_pairing")
    assert await home.offer(offer) == (204, None)
    assert await phone.next("message") == {"computer_id": home.key.id, "text": offer}
    # The code is first, also for a second phone.
    phone = await pairing_stream(home.first)
    assert await phone.next("message") == {"computer_id": home.key.id, "text": offer}
    for _ in range(5):
        request = pair_request(home.key.id)
        assert await home.command(request, phone=new_phone) == (200, 1)
        assert await computer.next("message") == {"offer_id": "one", "phone_link_id": new_phone.id, "text": request}
    # The same offer again, for example after a new connection, does not give new tries.
    assert await home.offer(offer) == (204, None)
    await phone.quiet()
    request = pair_request(home.key.id)
    assert await home.command(request, phone=new_phone) == (429, "remote.pairing_tries")
    assert await home.offer(second_offer, "two") == (204, None)
    assert (await phone.next("message"))["text"] == second_offer
    assert await home.command(request, phone=new_phone) == (200, 1)
    assert (await computer.next("message"))["offer_id"] == "two"
    # An old id closes nothing. After the close, no phone can ask.
    assert await home.close_offer("one") == 204
    assert await home.command(pair_request(home.key.id), phone=new_phone) == (200, 1)
    assert await home.close_offer("two") == 204
    assert await home.command(pair_request(home.key.id), phone=new_phone) == (409, "remote.not_pairing")
    await (await pairing_stream(home.first, _phone_link(home.engine))).quiet()
    await stranger.quiet()
    # Before the pairing, the phone can send nothing else, and the computer cannot send it a session message.
    assert await home.command(request, home.stop_command(), phone=new_phone) == (403, "remote.not_paired")
    assert await home.answer(home.answers.seal("remote.events", ""), phone=new_phone) == "remote.not_paired"
    new_phone.revoke()
    while (frame := await asyncio.wait_for(phone.frames.get(), 5))[0] == "message":
        pass
    assert frame[:2] == ("closed", {"code": "desktop.link_revoked"})


@pytest.mark.parametrize("kind", ["memory", pytest.param("redis", marks=needs_redis)])
async def test_a_late_close_of_an_old_offer_keeps_the_new_one(
    engine: Engine, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The close of offer A reaches the store after offer B is there. Only the present offer can be closed."""
    store = MemoryStore() if kind == "memory" else RedisStore(request.getfixturevalue("redis_server").url)
    home, passes = Home(engine, httpx.AsyncClient(), "", ""), relay.Relay(_Store(engine), store)
    offers = [pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer() for _ in range(2)]
    caller = (ALICE, home.mac.id, home.key.id)
    await passes.open_offer(*caller, "a", offers[0])
    real = type(store).forget

    async def late(self: Any, *args: Any) -> None:
        """Let the new code come first."""
        await passes.open_offer(*caller, "b", offers[1])
        await real(self, *args)

    monkeypatch.setattr(type(store), "forget", late)
    await passes.close_offer(*caller, "a")
    assert await passes._open_offer(ALICE, home.key.id) == ("b", offers[1])
    monkeypatch.setattr(type(store), "forget", real)
    await passes.close_offer(*caller, "a")
    assert await passes._open_offer(ALICE, home.key.id) == ("b", offers[1])
    await passes.close_offer(*caller, "b")
    assert await passes._open_offer(ALICE, home.key.id) is None


@needs_redis
async def test_a_phone_between_two_connections_misses_no_offer(home: Home, redis_server: RedisServer) -> None:
    """The phone continues with its id. It gets the offer that is open now, one time, and none that ended."""
    link = _phone_link(home.engine)
    raw = pairing.public_key_bytes(home.key.private)
    first, second, third, fourth = (pairing.ComputerPairing(raw, ALICE).offer() for _ in range(4))

    async def pairing_stream(after: str | None = None) -> Sse:
        """Open the pairing stream."""
        stream = await open_sse(home.client, f"{home.second}/remote-control/pairing", link.headers, after)
        assert (await stream.next("ready"))["resumed"] is (after is not None)
        return stream

    async def leave(stream: Sse) -> None:
        """Break the connection and wait until the server knows it."""
        await stream.close()
        await asyncio.sleep(0.4)

    phone = await pairing_stream()
    await leave(phone)
    assert await home.offer(first, "one") == (204, None)
    phone = await pairing_stream(phone.last_id)
    assert (await phone.next("message"))["text"] == first
    # Replaced in the gap: only the new one.
    await leave(phone)
    assert await home.offer(second, "two") == (204, None)
    assert await home.offer(third, "three") == (204, None)
    phone = await pairing_stream(phone.last_id)
    assert (await phone.next("message"))["text"] == third
    # Nothing new in the gap, then opened and closed in the gap.
    await leave(phone)
    phone = await pairing_stream(phone.last_id)
    await phone.quiet()
    await leave(phone)
    assert await home.offer(fourth, "four") == (204, None)
    assert await home.close_offer("four") == 204
    phone = await pairing_stream(phone.last_id)
    await phone.quiet()
    # Redis loses all. The computer opens its offer again, before or after the phone comes back.
    redis_server.client.flushall()
    assert (await phone.next("closed"))["code"] == "remote.stream_reset"
    assert await home.offer(third, "three") == (204, None)
    phone = await pairing_stream()
    assert (await phone.next("message"))["text"] == third


@needs_redis
async def test_a_new_session_of_one_side_reaches_the_other_one_in_its_gap(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side is between two connections and continues with its id."""
    monkeypatch.setattr(relay, "PRESENCE_SECONDS", 0.2)
    computer, phone = await home.computer(), await home.reader()
    await computer.next("ready")
    await computer.next("phone_connected")
    await phone.next("ready")
    # The phone starts new while the computer is away: the event waits.
    await computer.close()
    await phone.close()
    await asyncio.sleep(0.4)
    phone = await home.reader()
    await phone.next("ready")
    computer = await home.computer(after=computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True
    assert await computer.next("phone_connected") == home.names
    # The computer starts new while the phone is away. The phone does not start new, so its return is ``presence``.
    await phone.close()
    await computer.close()
    await asyncio.sleep(0.4)
    computer = await home.computer()
    await computer.next("ready")
    assert (await asyncio.wait_for(computer.presence.get(), 2))[1]["connected"] is False
    phone = await home.reader(after=phone.last_id)
    assert await phone.next("ready") == {"resumed": True, "computer_online": True}
    assert (await asyncio.wait_for(computer.presence.get(), 2))[1]["connected"] is True
    await computer.quiet(0.1)
    # A removal in the gap is in the next first frame.
    await computer.close()
    await asyncio.sleep(0.4)
    home.remove()
    computer = await home.computer(after=computer.last_id)
    assert (await computer.next("ready"))["removed_phones"] == [home.names]


@needs_redis
async def test_an_offer_is_checked_and_limited(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only an offer of this computer opens a pairing, and only over its own route. An account has a limit."""
    monkeypatch.setattr(relay, "OFFERS_PER_MINUTE", 2)
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    other = pairing.ComputerPairing(pairing.public_key_bytes(Key().private), ALICE).offer()
    assert await home.offer(other) == (400, "remote.wrong_device")
    assert await home.offer(home.answers.seal("remote.events", "")) == (400, "remote.invalid_message")
    assert await home.answer(offer) == "remote.invalid_message"
    for _ in range(2):
        assert await home.offer(offer) == (204, None)
    assert await home.offer(offer, copy=home.second) == (429, "remote.offer_rate")


@needs_redis
async def test_a_batch_has_one_phone_and_its_refusal_is_the_status(home: Home) -> None:
    """The computer ends the session of a phone with no mailbox. A phone that is away for a moment gets it later."""
    url = f"{home.first}{home.path}/events"
    text = home.answers.seal("remote.events", "one")

    async def post(body: dict[str, Any]) -> tuple[int, Any]:
        """Send a raw body."""
        response = await home.client.post(url, headers=home.mac.headers, json=body)
        return response.status_code, response.json().get("sent", response.json().get("code"))

    names = {"phone_id": home.names["phone_id"]}
    assert await post({"messages": [text], **names}) == (409, "remote.phone_offline")
    # The id of a batch is allowed and not necessary.
    assert await post({"messages": [], "batch_id": "b"}) == (200, 0)
    invalid = (400, "remote.invalid_message")
    assert await post({"messages": [text]}) == invalid
    assert await post({"messages": [text], **names, "phone_link_id": home.phone.id}) == invalid
    assert await post({"messages": [text], "phone_link_id": home.phone.id}) == invalid
    phone = await home.reader()
    await phone.next("ready")
    await phone.close()
    assert await post({"messages": [text], **names, "batch_id": "b"}) == (200, 1)
    assert await post({"messages": [text], **names, "batch_id": "b"}) == (200, 0)
    phone = await home.reader(after=phone.last_id)
    await phone.next("ready")
    assert await phone.next("message") == {"computer_id": home.key.id, "text": text}


@needs_redis
async def test_the_phone_learns_that_its_computer_is_away_and_back(
    home: Home, redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The devices are on different copies. The time counts from the last POST, and a lost Redis counts as away."""
    monkeypatch.setattr(relay, "PRESENCE_SECONDS", 0.2)
    monkeypatch.setattr(relay, "OFFLINE_SECONDS", 2)
    phone = await home.reader()
    assert await phone.next("ready") == {"resumed": False, "computer_online": False}
    computer = await home.computer()
    await computer.next("ready")
    online, offline = ("computer_online", {}), ("computer_offline", {"code": "remote.offline"})
    assert await asyncio.wait_for(phone.presence.get(), 2) == online
    for _ in range(3):
        await asyncio.sleep(1)
        assert await home.answer() == 0
    assert phone.presence.empty()
    # The connection of the computer stays open, but it sends nothing any more: a computer that sleeps.
    started = time.monotonic()
    assert await asyncio.wait_for(phone.presence.get(), 5) == offline
    assert 1.5 < time.monotonic() - started < 3
    # A short break is no news. The phone hears only that the computer is back.
    computer = await home.computer(home.second)
    await computer.next("ready")
    assert await asyncio.wait_for(phone.presence.get(), 2) == online
    monkeypatch.setattr(relay, "OFFLINE_SECONDS", 45)
    await home.answer()
    await computer.close()
    await asyncio.sleep(0.8)
    computer = await home.computer(home.first, computer.last_id)
    await asyncio.sleep(0.5)
    assert phone.presence.empty()
    # Redis loses all. The phone connects again and learns the new state at once.
    redis_server.client.flushall()
    assert (await phone.next("closed"))["code"] == "remote.stream_reset"
    phone = await home.reader()
    assert (await phone.next("ready"))["computer_online"] is False
    computer = await home.computer()
    assert await asyncio.wait_for(phone.presence.get(), 2) == online
    # Redis is gone for longer than a computer may be silent.
    monkeypatch.setattr(relay, "OFFLINE_SECONDS", 1)
    redis_server.stop()
    assert await asyncio.wait_for(phone.presence.get(), 5) == offline
    assert not phone.ended.is_set()


@needs_redis
async def test_the_computer_learns_that_a_phone_left_and_came_back(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """It gets the state of each paired phone, then each change, also for a phone whose copy was killed."""
    monkeypatch.setattr(relay, "PRESENCE_SECONDS", 0.2)
    monkeypatch.setattr(relay, "BEAT_LIMIT_SECONDS", 3)
    phone = await home.reader()
    await phone.next("ready")
    computer = await home.computer()
    await computer.next("ready")

    async def next_presence() -> bool:
        """Return the next state of the phone."""
        name, data = await asyncio.wait_for(computer.presence.get(), 6)
        assert name == "presence"
        assert data == {**home.names, "connected": data["connected"]}
        return data["connected"]

    assert await next_presence() is True
    await phone.close()
    assert await next_presence() is False
    phone = await home.reader(home.first, phone.last_id)
    assert await next_presence() is True
    await phone.close()
    assert await next_presence() is False
    # A copy that died leaves the mailbox open, but nobody reads it.
    store = RedisStore(home.redis_url)
    await store.attach(relay.phone_box(ALICE, home.key.id, home.phone.id), "dead", None, 600)
    assert await next_presence() is True
    assert await next_presence() is False


def redis_dump(server: RedisServer) -> str:
    """Return every key and value of Redis as one text."""
    client = server.client
    readers = {
        "string": client.get,
        "hash": client.hgetall,
        "stream": client.xrange,
        "zset": lambda name: client.zrange(name, 0, -1),
    }
    return "\n".join(f"{key} {readers[client.type(key)](key)}" for key in client.keys("*"))


@needs_redis
async def test_a_real_pairing_leaves_no_account_or_phone_name_in_redis(home: Home, redis_server: RedisServer) -> None:
    """Both devices finish the pairing over the relay, and Redis never holds what a snapshot could show."""
    link = _phone_link(home.engine)
    with vectors.fixed_randomness():
        on_computer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), vectors.ACCOUNT)
    on_phone = vectors.PhonePairing(vectors.SECRET)
    computer = await home.computer()
    await computer.next("ready")
    phone = await open_sse(home.client, f"{home.second}/remote-control/pairing", link.headers)
    await phone.next("ready")

    offer = on_computer.offer()
    assert await home.offer(offer) == (204, None)
    request = on_phone.request((await phone.next("message"))["text"])
    assert await home.command(request, phone=link) == (200, 1)
    asked = on_computer.receive_request((await computer.next("message"))["text"])
    assert asked.phone_name == vectors.PHONE_NAME
    assert await home.answer(asked.reveal, phone=link) == 1
    assert on_phone.digits((await phone.next("message"))["text"]) == asked.digits
    paired, result = on_computer.allow()
    assert await home.answer(result, phone=link) == 1
    on_phone.finish((await phone.next("message"))["text"], digits_confirmed=True)
    assert paired.name == vectors.PHONE_NAME

    hello = {
        "versions": [1],
        "computer_id": home.key.id,
        "phone_id": home.names["phone_id"],
        "session_id": pairing.to_base64(b"s" * 32),
        "one_time_key": Key().public,
    }
    reader = await home.reader()
    await reader.next("ready")
    text = json.dumps({"kind": "session.hello", **hello})
    assert await home.answer(text) == 1
    assert (await reader.next("message"))["text"] == text

    dump = redis_dump(redis_server)
    assert dump.count(":messages") >= 3
    for secret in (vectors.ACCOUNT, vectors.PHONE_NAME, ALICE, "phone_name", hello["one_time_key"]):
        assert secret not in dump
        assert json.dumps(secret)[1:-1] not in dump
    # Someone who knows a text cannot find it by its hash.
    for known in (offer, request, text):
        assert hashlib.sha256(known.encode()).hexdigest() not in dump
    # Someone who guesses the account cannot find its mailbox.
    guess = hashlib.sha256(f"computer\0{ALICE}\0{home.key.id}".encode()).hexdigest()
    box = relay.computer_box(ALICE, home.key.id)
    assert guess not in dump
    assert box in dump
    # A repeat is still a repeat.
    assert await home.command(request, phone=link) == (200, 0)
    assert await home.answer(text) == 0


def test_the_name_of_a_mailbox_needs_the_server_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same mailbox has another name under another key, so nobody can calculate it."""
    names = set()
    for _ in range(2):
        monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
        names.add(relay.computer_box(ALICE, "c"))
        assert relay.computer_box(ALICE, "c") in names
    assert len(names) == 2


@needs_redis
async def test_a_pairing_message_that_cannot_be_decrypted_is_dropped(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream stays open and gives the messages after it."""
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    first = await home.computer()
    await first.next("ready")
    assert await home.offer(offer) == (204, None)
    await first.close()
    store = RedisStore(home.redis_url)
    await store.attach(relay.computer_box(ALICE, home.key.id), "dead", Cursor.read(first.last_id or ""), 45)
    assert await home.command(pair_request(home.key.id), home.stop_command("after")) == (200, 2)
    other = Fernet(Fernet.generate_key())
    monkeypatch.setattr(relay, "vault_cipher", lambda: other)
    computer = await home.computer(after=first.last_id)
    await computer.next("ready")
    assert await home.got(computer, 1) == ["after"]
    await computer.quiet()
    assert not computer.ended.is_set()


@needs_redis
async def test_a_server_with_no_key_does_not_store_a_pairing_message(
    home: Home, redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It fails closed. Session messages are encrypted by the devices, so they still pass."""
    monkeypatch.setattr(settings, "byok_vault_key", None)
    computer = await home.computer()
    await computer.next("ready")
    offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
    assert await home.offer(offer) == (503, "remote.unavailable")
    assert ALICE not in redis_dump(redis_server)
    assert await home.command(home.stop_command("hello")) == (200, 1)
    assert await home.got(computer, 1) == ["hello"]


# --- Failures ---


@needs_redis
async def test_a_removal_closes_the_streams_with_a_silent_redis(
    home: Home, redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redis keeps its connections and answers nothing. A POST gets 503, and both streams still end in 5 seconds."""
    monkeypatch.setattr(relay, "CHECK_SECONDS", 3.0)
    computer, phone = await home.computer(), await home.reader()
    await computer.next("ready")
    await phone.next("ready")
    await computer.next("phone_connected")
    redis_server.freeze()
    try:
        command, answer, stream = await asyncio.gather(
            home.command(home.stop_command()),
            home.answer(home.answers.seal("remote.events", "")),
            home.reader(),
            return_exceptions=True,
        )
        assert command == (503, "remote.unavailable")
        assert answer == "remote.unavailable"
        assert isinstance(stream, SseError)
        assert stream.answer == (503, "remote.unavailable")
        # The streams wait for Redis while the devices stay paired.
        assert not computer.ended.is_set()
        assert not phone.ended.is_set()
        started = time.monotonic()
        home.remove()
        assert (await phone.next("closed"))["code"] == "remote.not_paired"
        assert len((await computer.next("removed_phones"))["removed_phones"]) == 1
        # At most 3 seconds until the next check. Nothing after it waits for Redis.
        assert time.monotonic() - started < 4
        started = time.monotonic()
        home.mac.revoke()
        assert (await computer.next("closed"))["code"] == "desktop.link_revoked"
        assert time.monotonic() - started < 4
    finally:
        redis_server.stop()


class _Call:
    """One stream with no socket: what the server sends, and a device that stays connected."""

    def __init__(self, stream: relay.RelayStream) -> None:
        """Serve the stream in a task."""
        self.sent: list[str] = []
        self.task = asyncio.create_task(stream({"type": "http"}, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        """Never disconnect."""
        await asyncio.Event().wait()
        raise AssertionError

    async def _send(self, message: Any) -> None:
        """Keep the text."""
        self.sent.append(message.get("body", b"").decode())


class _SlowStore(MemoryStore):
    """A store that answers some calls late, as a silent Redis does."""

    def __init__(self, **delays: float) -> None:
        """Set the seconds of delay by the name of the call."""
        super().__init__()
        self._delays = delays

    async def presence(self, boxes: Any) -> Any:
        """Answer late."""
        await asyncio.sleep(self._delays.get("presence", 0))
        return await super().presence(boxes)

    async def detach(self, box: str, reader: str) -> None:
        """Answer late."""
        await asyncio.sleep(self._delays.get("detach", 0))
        await super().detach(box, reader)


async def test_the_last_frame_does_not_wait_for_the_store(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The device gets ``closed`` and the end of the answer at once. The mailbox is closed after it."""
    monkeypatch.setattr(relay, "CHECK_SECONDS", 0.2)
    home, store = Home(engine, httpx.AsyncClient(), "", ""), _SlowStore(detach=1.5)
    call = _Call(await relay.Relay(_Store(engine), store).phone_stream(ALICE, home.phone.id, home.key.id, None))
    await asyncio.sleep(0.1)
    started = time.monotonic()
    home.remove()
    while not call.sent or call.sent[-1] != "" or len(call.sent) < 3:
        assert time.monotonic() - started < 1
        await asyncio.sleep(0.02)
    assert "remote.not_paired" in call.sent[-2]
    await asyncio.wait_for(call.task, 3)
    assert await store.presence([relay.phone_box(ALICE, home.key.id, home.phone.id)]) == ["closed"]


async def test_a_cancelled_request_still_closes_its_mailbox(engine: Engine) -> None:
    """The server cancels the request, and again while the store is slow."""
    home, store = Home(engine, httpx.AsyncClient(), "", ""), _SlowStore(detach=0.3)
    box = relay.computer_box(ALICE, home.key.id)
    call = _Call(await relay.Relay(_Store(engine), store).computer_stream(ALICE, home.mac.id, home.key.id, None))
    await asyncio.sleep(0.1)
    assert await store.presence([box]) == ["open"]
    for _ in range(2):
        call.task.cancel()
        await asyncio.sleep(0.05)
    await asyncio.gather(call.task, return_exceptions=True)
    await asyncio.sleep(0.5)
    assert await store.presence([box]) == ["closed"]


class _DeafStore(MemoryStore):
    """A store that loses one cancel, as the Redis client does when its answer comes at the same moment."""

    def __init__(self) -> None:
        """Start with no lost cancel."""
        super().__init__()
        self.has_lost = False

    async def presence(self, boxes: Any) -> Any:
        """Wait, and lose the first cancel."""
        if not self.has_lost:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.has_lost = True
        return await super().presence(boxes)


async def test_a_lost_cancel_does_not_keep_a_stream_open(engine: Engine) -> None:
    """One part of the stream goes on after its cancel. The stream still ends and closes its mailbox."""
    home, store = Home(engine, httpx.AsyncClient(), "", ""), _DeafStore()
    box = relay.computer_box(ALICE, home.key.id)
    call = _Call(await relay.Relay(_Store(engine), store).computer_stream(ALICE, home.mac.id, home.key.id, None))
    await asyncio.sleep(0.1)
    call.task.cancel()
    await asyncio.sleep(2)
    assert store.has_lost
    assert call.task.done()
    assert not relay._LEAVING
    assert await store.presence([box]) == ["closed"]


async def test_the_first_frame_does_not_wait_long_for_the_store(engine: Engine) -> None:
    """No check can end a stream before its first frame, so a slow look at the computer has its own limit."""
    home = Home(engine, httpx.AsyncClient(), "", "")
    passes = relay.Relay(_Store(engine), _SlowStore(presence=10))
    call = _Call(await passes.phone_stream(ALICE, home.phone.id, home.key.id, None))
    await asyncio.sleep(1.3)
    assert '"computer_online": false' in "".join(call.sent)
    call.task.cancel()
    await asyncio.gather(call.task, return_exceptions=True)


@needs_redis
async def test_many_streams_stay_open_with_a_slow_database_and_close_with_a_silent_one(
    engine: Engine, redis_server: RedisServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """300 streams and a check of 200 ms: none closes, a revoke takes less than 5 seconds, and silence closes all."""
    count, silent = 300, threading.Event()
    links = [_phone_link(engine) for _ in range(count)]
    now = registry.datetime.now(registry.UTC)
    computer = "c" * 32
    with Session(engine) as session, session.begin():
        row = {"username": ALICE, "public_key": "k", "name": "Mac", "platform": "mac", "enabled": True}
        times = {"created_at": now, "last_seen_at": now}
        session.add(RemoteComputerModel(id=computer, link_id=Link(engine).id, removal_id="r", **row, **times))
        for link in links:
            keys = {"device_public_key": "d", "command_public_key": "c", "phone_id": "p" * 32}
            pairing_row = {"id": f"rp_{link.id[3:]}", "username": ALICE, "computer_id": computer, "link_id": link.id}
            session.add(RemotePhoneModel(**pairing_row, **keys, name="Phone", created_at=now))
    # A check has about three statements.
    slow = 0.07

    @event.listens_for(engine, "before_cursor_execute")
    def _slow(*_: Any) -> None:
        """Delay only the checks of open streams."""
        if threading.current_thread().name.startswith("relay-check"):
            time.sleep(slow)
            while silent.is_set():
                time.sleep(0.05)

    passes = relay.Relay(_Store(engine), RedisStore(redis_server.url))
    calls = [_Call(await passes.phone_stream(ALICE, link.id, computer, None)) for link in links]
    try:
        await asyncio.sleep(9)
        assert [call.sent[-1] for call in calls if call.task.done()] == []
        started = time.monotonic()
        links[0].revoke()
        await asyncio.wait_for(calls[0].task, 5)
        assert "desktop.link_revoked" in "".join(calls[0].sent)
        assert time.monotonic() - started < 5
        assert not any(call.task.done() for call in calls[1:])
        silent.set()
        limit = relay.CHECK_SECONDS + relay.CHECK_LIMIT_SECONDS + 1
        await asyncio.wait_for(asyncio.gather(*(call.task for call in calls[1:])), limit)
        assert all("remote.unavailable" in "".join(call.sent) for call in calls[1:])
    finally:
        silent.clear()
        for call in calls:
            call.task.cancel()
        await asyncio.gather(*(call.task for call in calls), return_exceptions=True)


async def test_an_older_answer_that_comes_late_changes_nothing(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check of all streams reads first and answers last. The computer never sees the removal go away."""
    monkeypatch.setattr(relay, "CHECK_SECONDS", 0.3)
    has_read, real, is_first = threading.Event(), relay.check_streams, True

    def late(session: Session, keys: Any) -> Any:
        """Hold back the first answer of an open stream."""
        nonlocal is_first
        answer = real(session, keys)
        if is_first and threading.current_thread().name.startswith("relay-check"):
            is_first = False
            has_read.set()
            time.sleep(1)
        return answer

    home, store = Home(engine, httpx.AsyncClient(), "", ""), MemoryStore()
    passes = relay.Relay(_Store(engine), store)
    call = _Call(await passes.computer_stream(ALICE, home.mac.id, home.key.id, None))
    monkeypatch.setattr(relay, "check_streams", late)
    assert await asyncio.to_thread(has_read.wait, 5)
    # The held answer still has the phone. Then the person removes it, and a waiting message asks again.
    home.remove()
    second = home.pair(_phone_link(engine))
    for pairing_id in (second, home.pairing):
        await store.put(relay.computer_box(ALICE, home.key.id), [Item({"pairing_id": pairing_id})], need_reader=True)
    await asyncio.sleep(1.6)
    lists = [text for text in call.sent if text.startswith("event: removed_phones")]
    assert len(lists) == 1
    assert home.pairing in lists[0]
    call.task.cancel()
    await asyncio.gather(call.task, return_exceptions=True)


async def test_a_slow_answer_of_the_database_does_not_close_a_stream(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database has a real 5 seconds for each check, so an answer after 3 seconds is good."""
    monkeypatch.setattr(relay, "CHECK_SECONDS", 1.0)
    monkeypatch.setattr(relay, "CHECK_LIMIT_SECONDS", 2.0)

    @event.listens_for(engine, "before_cursor_execute")
    def _slow(*_: Any) -> None:
        """Need more than the limit minus the time between two checks, and less than the limit."""
        if threading.current_thread().name.startswith("relay-check"):
            time.sleep(0.45)

    link = _phone_link(engine)
    passes = relay.Relay(_Store(engine), MemoryStore())
    call = _Call(await passes.pairing_stream(ALICE, link.id, None))
    computer = Home(engine, httpx.AsyncClient(), "", "")
    other = _Call(await passes.computer_stream(ALICE, computer.mac.id, computer.key.id, None))
    await asyncio.sleep(5)
    assert not call.task.done()
    assert not other.task.done()
    for open_call in (call, other):
        open_call.task.cancel()
    await asyncio.gather(call.task, other.task, return_exceptions=True)


@needs_redis
async def test_a_phone_that_reads_nothing_is_cut_after_a_removal(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full socket blocks the messages, but never the check of the database."""
    monkeypatch.setattr(settings, "remote_control_commands_per_minute", 1000)
    port = int(home.second.rsplit(":", 1)[1])
    raw = socket.create_connection(("127.0.0.1", port))
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    token = home.phone.headers["Authorization"]
    raw.sendall(f"GET {home.path}/events HTTP/1.1\r\nHost: x\r\nAuthorization: {token}\r\n\r\n".encode())
    store = RedisStore(home.redis_url)
    box = relay.phone_box(ALICE, home.key.id, home.phone.id)
    while not await attached(store, box):  # noqa: ASYNC110 - the state is in Redis
        await asyncio.sleep(0.05)
    text = "x" * (180 * 1024)
    while await home.answer(home.answers.seal("remote.events", text)) == 1:
        pass
    assert await attached(store, box)
    home.remove()
    started = time.monotonic()
    while await attached(store, box):
        assert time.monotonic() - started < 5
        await asyncio.sleep(0.05)
    raw.close()


@needs_redis
async def test_a_device_that_leaves_and_a_server_that_stops_leave_no_stream(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each end frees the mailbox and the connections of Redis, and a stop signal ends every stream."""
    monkeypatch.setattr(relay, "HEARTBEAT_SECONDS", 0.3)
    store = RedisStore(home.redis_url)
    box = relay.computer_box(ALICE, home.key.id)
    computer = await home.computer()
    await asyncio.sleep(2.5)
    assert computer.pings >= 2
    assert len(relay._STREAMS) == 1
    await computer.close()
    await asyncio.sleep(0.5)
    assert not relay._STREAMS
    assert not await attached(store, box)
    computer, phone = await home.computer(), await home.reader()
    await computer.next("ready")
    await phone.next("ready")
    await computer.next("phone_connected")
    relay.close_streams()
    assert (await computer.next("closed"))["code"] == "remote.server_restart"
    assert (await phone.next("closed"))["code"] == "remote.server_restart"
    # The process can live for a while after the signal. A new stream would hold it, so the device goes elsewhere.
    for open_again in (home.computer, home.reader):
        with pytest.raises(SseError) as refused:
            await open_again()
        assert refused.value.answer == (503, "remote.unavailable")
    relay._STOPPING.clear()
    computer = await home.computer(home.second, computer.last_id)
    assert (await computer.next("ready"))["resumed"] is True


async def test_the_memory_store_serves_local_mode_and_a_hosted_server_needs_redis(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One copy works with no Redis in local mode only."""
    monkeypatch.setattr(settings, "redis_url", None)
    monkeypatch.setattr(settings, "local_mode", False)
    hosted, local = Copy(relay_app(engine, None)), Copy(relay_app(engine, MemoryStore()))
    async with http() as client:
        home = Home(engine, client, hosted.url, hosted.url)
        for call in (home.computer, home.reader):
            with pytest.raises(SseError) as refused:
                await call()
            assert refused.value.answer == (503, "remote.unavailable")
        assert await home.command(home.stop_command()) == (503, "remote.unavailable")
        assert await home.answer() == "remote.unavailable"
        home.first = home.second = local.url
        computer, phone = await home.computer(), await home.reader()
        await computer.next("ready")
        await phone.next("ready")
        await computer.next("phone_connected")
        assert await home.command(home.stop_command("hello")) == (200, 1)
        assert await home.got(computer, 1) == ["hello"]
        assert await home.answer(home.answers.seal("remote.events", "back")) == 1
        assert await home.got(phone, 1, home.answers) == ["back"]
    monkeypatch.setattr(settings, "local_mode", True)
    assert isinstance(relay.build_store(), MemoryStore)
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    assert isinstance(relay.build_store(), RedisStore)
    for copy in (hosted, local):
        copy.stop()


@needs_redis
async def test_an_error_report_has_no_message(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fault in the relay reaches Sentry with the production settings, but no part of the batch does."""
    reports: list[str] = []
    real = sentry_sdk.init
    before = sentry_sdk.get_global_scope().client

    def init(**options: Any) -> None:
        """Keep each report here."""
        real(**options, transport=lambda report: reports.append(json.dumps(report, default=str)))

    monkeypatch.setattr(sentry_sdk, "init", init)
    monkeypatch.setattr(settings, "sentry_dsn", SecretStr("http://key@127.0.0.1:1/1"))
    monkeypatch.setattr(error_reporting, "_configured", False)
    computer = await home.computer()
    await computer.next("ready")

    async def fault(*_: Any, **__: Any) -> None:
        """Fail inside the relay."""
        raise RuntimeError("relay fault")

    monkeypatch.setattr(RedisStore, "put", fault)
    try:
        assert error_reporting.configure_error_reporting("test")
        sealed = home.stop_command()
        url = f"{home.second}{home.path}/commands"
        body = {"messages": [sealed]}
        # The server cuts the connection after a fault, sometimes before the client reads the 500.
        with contextlib.suppress(httpx.HTTPError):
            await home.client.post(url, headers=home.phone.headers, json=body)
        await asyncio.sleep(0.2)
        assert await home.command(MARKER) == (400, "remote.invalid_message")
        sentry_sdk.flush(5)
    finally:
        # A new client would add trace variables to each process that a later test starts.
        sentry_sdk.get_client().close(timeout=0)
        sentry_sdk.get_global_scope().set_client(before)
    assert any("relay fault" in report for report in reports)
    ciphertext = json.loads(sealed)["ciphertext"]
    assert not [report for report in reports if MARKER in report or ciphertext[:20] in report]


async def test_a_redis_error_does_not_carry_a_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Redis repeats arguments in some errors. The log and the error report get only the type."""
    store = RedisStore("redis://127.0.0.1:1/0")

    async def broken(**_: Any) -> None:
        """Fail as Redis does for a command that it does not know."""
        raise relay.RedisError(f"unknown command, with args beginning with: '{MARKER}'")

    monkeypatch.setattr(store, "_put", broken)
    with pytest.raises(DomainError) as refused:
        await store.put("box", [Item({}, MARKER)], need_reader=True)
    assert refused.value.code == "remote.unavailable"
    assert refused.value.__cause__ is refused.value.__context__ is None
    assert "RedisError" in caplog.text
    assert MARKER not in caplog.text
    assert MARKER not in repr(Item({}, MARKER))


# --- The client of the computer (SKY-1706) ---


@needs_redis
async def test_the_client_of_the_computer_works_with_this_relay(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its own tests use a fake server. Here it proves its key, pairs, reads, answers and removes with the real one."""
    monkeypatch.setattr(settings, "hosted_api_url", home.first)
    monkeypatch.setattr(relay_client.computer_key, "signing_key", lambda *_: home.key.private)
    monkeypatch.setattr(relay_client.hosted_link, "access_token", lambda *_: home.mac.token)
    monkeypatch.setattr(relay_client, "_mac_name", lambda: "Studio Mac")
    monkeypatch.setattr(relay_client.platform, "system", lambda: "Darwin")
    phone_id = home.phone_ids[home.phone.id]
    client = relay_client.HostedRelay(home.engine, "local-user")
    # Turned off at the server, so only the proof of the key opens the stream.
    await client.turn_off()

    source = cast("AsyncGenerator[Any, None]", client.frames())
    async with contextlib.aclosing(source) as frames, asyncio.timeout(30):

        async def next_frame() -> Any:
            """Return the next frame that is no presence."""
            return await anext(frame async for frame in frames if not isinstance(frame, PhonePresence))

        assert await next_frame() == RemovedPhones(())
        await client.keep_phones([phone_id])

        offer = pairing.ComputerPairing(pairing.public_key_bytes(home.key.private), ALICE).offer()
        await client.open_offer("one", offer)
        new_phone = _phone_link(home.engine)
        waiting = await open_sse(home.client, f"{home.second}/remote-control/pairing", new_phone.headers)
        await waiting.next("ready")
        assert (await waiting.next("message"))["text"] == offer
        request = pair_request(home.key.id)
        assert await home.command(request, phone=new_phone) == (200, 1)
        assert await next_frame() == PairingText("one", new_phone.id, request)
        await client.close_offer("one")

        phone = await home.reader()
        assert await next_frame() == SessionWanted(phone_id)
        command = home.stop_command("stop")
        assert await home.command(command) == (200, 1)
        assert await next_frame() == PhoneText(phone_id, command)
        answer = home.answers.seal("remote.result", "done")
        await client.post("phone", phone_id, [answer])
        await phone.next("ready")
        assert (await phone.next("message"))["text"] == answer

        home.remove()
        assert await next_frame() == RemovedPhones((phone_id,))
        await client.confirm_removed([phone_id])
        with Session(home.engine) as session:
            assert session.get_one(RemotePhoneModel, home.pairing).removal_confirmed_at is not None
