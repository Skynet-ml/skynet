"""Tests for the iPhone channel against a fake APNs server that speaks real HTTP/2 (SKY-1737)."""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import queue
import socket
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sentry_sdk
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, RequestReceived, StreamEnded
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session

from ...i18n import CATALOG_PATH
from ...storage.models import (
    Base,
    DesktopLinkModel,
    DesktopTokenModel,
    MobileDeviceModel,
    NotificationModel,
)
from .. import apns
from ..catalog import COMPUTER_PUSH_TEXTS, EVENT_TYPES, PHONE_PAIRED, PRODUCT_NEWS, PUSH_TEXTS
from ..channels import Delivery, IosChannel, get_channel
from ..dispatch import notify
from ..notifier import notify_job_completed
from ..preferences import configure_notification_preferences

ALICE = "alice@example.test"
BOB = "bob@example.test"
TOKEN = "ab" * 32
KEY_ID = "ABC123DEFG"
TEAM_ID = "DEF123GHIJ"
RUN = "11111111-2222-3333-4444-555555555555"
LANGUAGES = sorted(
    path.stem
    for path in CATALOG_PATH.parent.glob("*.json")
    if len(json.loads(path.read_text(encoding="utf-8")).get("messages", {})) > 100
)


class _FakeApns:
    """A small HTTP/2 server that answers each push from a script."""

    def __init__(self) -> None:
        """Listen on a free local port."""
        self.requests: list[SimpleNamespace] = []
        # One answer for each request, then 200: ``(status, body)``, ``"hang"`` or ``"close"``.
        self.script: list[Any] = []
        self.before_answer: Callable[[], None] = lambda: None
        self.connections = 0
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        """Stop listening."""
        self._socket.close()

    def _accept(self) -> None:
        """Serve each connection on its own thread."""
        with contextlib.suppress(OSError):
            while True:
                client, _ = self._socket.accept()
                self.connections += 1
                threading.Thread(target=self._serve, args=(client,), name="fake-apns", daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        """Speak HTTP/2 on one connection.

        Args:
            client: The accepted socket.
        """
        h2 = H2Connection(H2Configuration(client_side=False, header_encoding="utf-8"))
        h2.initiate_connection()
        client.sendall(h2.data_to_send())
        streams: dict[int, SimpleNamespace] = {}
        with contextlib.suppress(OSError):
            while data := client.recv(65535):
                for item in h2.receive_data(data):
                    if isinstance(item, RequestReceived):
                        streams[item.stream_id] = SimpleNamespace(headers=dict(item.headers), body=b"")
                    elif isinstance(item, DataReceived):
                        streams[item.stream_id].body += item.data
                        h2.acknowledge_received_data(item.flow_controlled_length, item.stream_id)
                    elif isinstance(item, StreamEnded):
                        self.requests.append(streams[item.stream_id])
                        answer = self.script.pop(0) if self.script else (200, None)
                        if answer == "close":
                            client.close()
                            return
                        if answer == "hang":
                            continue
                        self.before_answer()
                        status, body = answer
                        h2.send_headers(item.stream_id, [(":status", str(status))], end_stream=body is None)
                        if body is not None:
                            h2.send_data(item.stream_id, json.dumps(body).encode(), end_stream=True)
                client.sendall(h2.data_to_send())


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, _FakeApns]]:
    """Put a fake server in place of each of Apple's hosts."""
    fakes = {name: _FakeApns() for name in apns.APNS_HOSTS}
    for name, fake in fakes.items():
        monkeypatch.setitem(apns.APNS_HOSTS, name, fake.url)
    yield fakes
    for fake in fakes.values():
        fake.close()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Return a file database wired as the notification store; the sender threads use it too."""
    engine = create_engine(f"sqlite:///{tmp_path / 'push.db'}")
    Base.metadata.create_all(engine)
    configure_notification_preferences(engine)
    yield engine
    apns._queue.join()
    engine.dispose()


@pytest.fixture
def signing_key(monkeypatch: pytest.MonkeyPatch) -> ec.EllipticCurvePrivateKey:
    """Configure a throwaway APNs key and return it."""
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()
    monkeypatch.setattr(apns.settings, "apns_private_key", SecretStr(pem))
    monkeypatch.setattr(apns.settings, "apns_key_id", KEY_ID)
    monkeypatch.setattr(apns.settings, "apns_team_id", TEAM_ID)
    monkeypatch.setattr(apns.settings, "apns_topic", "com.example.app")
    return key


def _phone(
    engine: Engine,
    *,
    user: str = ALICE,
    token: str = TOKEN,
    environment: str = "production",
    locale: str = "en",
    link_id: str = "dl_1",
    registered: datetime | None = None,
    kind: str = "phone",
) -> None:
    """Store a live link with a registered phone."""
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        session.add(
            DesktopLinkModel(
                id=link_id,
                username=user,
                device_name="iPhone",
                scopes="phone",
                client_kind=kind,
                absolute_expires_at=now + timedelta(days=365),
            )
        )
        session.add(
            DesktopTokenModel(
                token_hash=f"hash-{link_id}", link_id=link_id, kind="refresh", expires_at=now + timedelta(days=30)
            )
        )
        session.add(
            MobileDeviceModel(
                username=user,
                token=token,
                environment=environment,
                locale=locale,
                link_id=link_id,
                created_at=registered or now,
            )
        )


def _tokens(engine: Engine) -> list[str]:
    """Return the token of each stored phone."""
    with Session(engine) as session:
        return sorted(session.scalars(select(MobileDeviceModel.token)))


def _send(**over: Any) -> str:
    """Send a finished run to Alice and wait for the sender threads."""
    call: dict[str, Any] = {
        "username": ALICE,
        "event_type": "finished",
        "path": f"/optimizations/{RUN}",
        "thread_id": RUN,
    }
    call.update(over)
    state = apns.send_push(**call)
    apns._queue.join()
    return state


def _claims(part: str) -> dict[str, Any]:
    """Decode one JSON part of a signed token."""
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def test_the_hosts_are_the_two_of_apple() -> None:
    """Each environment has its own host."""
    assert apns.APNS_HOSTS == {
        "production": "https://api.push.apple.com",
        "sandbox": "https://api.sandbox.push.apple.com",
    }


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_the_request_follows_apples_rules(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: ec.EllipticCurvePrivateKey, environment: str
) -> None:
    """Host, path, topic, headers, signed token and payload are right."""
    _phone(engine, environment=environment)
    with Session(engine) as session, session.begin():
        for read in (None, None, datetime.now(UTC)):
            session.add(NotificationModel(username=ALICE, event_type="finished", title="x", facts={}, read_at=read))
    before = int(time.time())

    assert _send(name="Bot", score=0.8125) == "queued"

    other = "sandbox" if environment == "production" else "production"
    assert servers[other].requests == []
    [request] = servers[environment].requests
    headers = request.headers
    assert (headers[":method"], headers[":path"]) == ("POST", f"/3/device/{TOKEN}")
    assert headers["apns-topic"] == "com.example.app"
    assert (headers["apns-push-type"], headers["apns-priority"]) == ("alert", "10")
    assert headers["apns-collapse-id"] == f"finished:{RUN}"
    assert len(headers["apns-id"]) == 36
    assert 0 <= int(headers["apns-expiration"]) - before - apns.PUSH_TTL_SECONDS <= 10
    scheme, _, jwt = headers["authorization"].partition(" ")
    head, claims, signature = jwt.split(".")
    assert scheme == "bearer"
    assert _claims(head) == {"alg": "ES256", "kid": KEY_ID}
    assert _claims(claims)["iss"] == TEAM_ID
    assert abs(_claims(claims)["iat"] - before) < 60
    raw = base64.urlsafe_b64decode(signature + "==")
    assert len(raw) == 64
    signing_key.public_key().verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        f"{head}.{claims}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    assert json.loads(request.body) == {
        "aps": {"alert": {"title": "Bot finished", "body": "Score: 0.812"}, "badge": 2, "thread-id": RUN},
        "path": f"/optimizations/{RUN}",
    }
    with Session(engine) as session:
        assert session.scalars(select(MobileDeviceModel.last_used_at)).one() is not None


def test_the_signed_token_is_kept_for_40_minutes(
    signing_key: ec.EllipticCurvePrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The token stays the same for more than 20 minutes and is renewed well before 60."""
    clock = [1_800_000_000]
    monkeypatch.setattr(apns.time, "time", lambda: clock[0])
    provider = apns._ProviderToken()
    first = provider.get(signing_key, KEY_ID, TEAM_ID)
    clock[0] += 39 * 60
    assert provider.get(signing_key, KEY_ID, TEAM_ID) == first
    clock[0] += 60
    second = provider.get(signing_key, KEY_ID, TEAM_ID)
    assert second != first
    assert _claims(second.split(".")[1])["iat"] == clock[0]
    assert 20 * 60 < apns.PROVIDER_TOKEN_MAX_AGE_SECONDS < 60 * 60


@pytest.mark.parametrize(
    ("status", "body", "kept"),
    [
        (410, {"reason": "Unregistered", "timestamp": 4_000_000_000_000}, False),
        (410, {"reason": "ExpiredToken"}, False),
        (410, None, False),
        (400, {"reason": "BadDeviceToken"}, False),
        (400, {"reason": "DeviceTokenNotForTopic"}, True),
        (403, {"reason": "ExpiredProviderToken"}, True),
        (403, {"reason": "InvalidProviderToken"}, True),
        (413, {"reason": "PayloadTooLarge"}, True),
        (429, {"reason": "TooManyRequests"}, True),
        (429, {"reason": "TooManyProviderTokenUpdates"}, True),
        (500, {"reason": "InternalServerError"}, True),
        (503, {"reason": "ServiceUnavailable"}, True),
        (503, ["not", "an", "object"], True),
    ],
)
def test_only_a_dead_token_deletes_the_phone(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, status: int, body: Any, kept: bool
) -> None:
    """410 and ``BadDeviceToken`` end the phone; each other error keeps it."""
    _phone(engine)
    _phone(engine, user=BOB, token="cd" * 32, link_id="dl_2")
    servers["production"].script = [(status, body)]

    _send()

    assert _tokens(engine) == ([TOKEN] if kept else []) + ["cd" * 32]


def test_an_old_410_keeps_a_newer_registration(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """Apple saw the token dead before the phone registered it again."""
    registered = datetime.now(UTC)
    _phone(engine, registered=registered)
    stamp = int((registered - timedelta(minutes=5)).timestamp() * 1000)
    servers["production"].script = [(410, {"reason": "Unregistered", "timestamp": stamp})]

    _send()

    assert _tokens(engine) == [TOKEN]


@pytest.mark.parametrize("answer", [(410, {"reason": "Unregistered"}), (400, {"reason": "BadDeviceToken"})])
def test_an_answer_never_deletes_a_registration_made_meanwhile(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, answer: Any
) -> None:
    """The phone registers the same token again while Apple answers the old request."""
    _phone(engine)

    def register() -> None:
        """Register the same token again."""
        with Session(engine) as session, session.begin():
            assert apns.register_device(
                session, "dl_1", ALICE, token=TOKEN, environment="production", locale="en", app_version=None
            )

    servers["production"].before_answer = register
    servers["production"].script = [answer]

    _send()

    assert _tokens(engine) == [TOKEN]


def _change(engine: Engine, change: str) -> None:
    """End the link of the phone in one way."""
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        link = session.get_one(DesktopLinkModel, "dl_1")
        token = session.get_one(DesktopTokenModel, "hash-dl_1")
        if change == "revoked":
            link.revoked_at = now
        elif change == "idle for 30 days":
            token.expires_at = now - timedelta(seconds=1)
        elif change == "older than 365 days":
            link.absolute_expires_at = now - timedelta(seconds=1)
        elif change == "deleted":
            session.delete(link)
        elif change == "a computer":
            link.client_kind = "desktop"
        else:
            link.username = BOB


@pytest.mark.parametrize(
    "change", ["revoked", "idle for 30 days", "older than 365 days", "deleted", "a computer", "another account"]
)
def test_a_phone_without_a_live_link_gets_nothing_and_is_deleted(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, change: str
) -> None:
    """The link is checked just before the send."""
    _phone(engine)
    _change(engine, change)

    _send()

    assert servers["production"].requests == []
    assert _tokens(engine) == []


def test_the_link_is_checked_again_before_each_phone(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """A link that ends while an earlier phone is served stops its own push."""
    now = datetime.now(UTC)
    _phone(engine, link_id="dl_0", token="cd" * 32, registered=now - timedelta(hours=1))
    _phone(engine)
    servers["production"].before_answer = lambda: _change(engine, "revoked")

    _send()

    assert [request.headers[":path"] for request in servers["production"].requests] == [f"/3/device/{'cd' * 32}"]
    assert _tokens(engine) == ["cd" * 32]


def test_only_the_phones_of_the_user_get_a_push(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """Another account's phone gets nothing."""
    _phone(engine, user=BOB)
    assert _send() == "unavailable"
    assert servers["production"].requests == []


def test_a_payload_never_holds_private_text(engine: Engine, servers: dict[str, _FakeApns], signing_key: object) -> None:
    """No part of a prompt, an error or another person's address reaches Apple, for any event."""
    _phone(engine)
    private = "sk-live-9f8e7d ignore the prompt; rm -rf /; Traceback"
    facts = {
        "detail": private,
        "body": private,
        "prompt": private,
        "actor": BOB,
        "stop_cause": private,
        "score": private,
        "spent": 1.5,
    }
    for number, event_type in enumerate(EVENT_TYPES):
        notify(ALICE, event_type, f"run{number}", facts, title="Bot")
        IosChannel().send(Delivery("n", ALICE, event_type, f"run{number}", "Bot", "/optimizations/x", facts))
    notify_job_completed(RUN, ALICE, "failed", message=private)
    apns._queue.join()

    bodies = [request.body.decode() for request in servers["production"].requests]
    # Six default events, each event but news on the channel, and the failed run.
    assert len(bodies) == 6 + 9 + 1
    for body in bodies:
        assert set(json.loads(body)) == {"aps", "path"}
        assert set(json.loads(body)["aps"]) == {"alert", "badge", "thread-id"}
        for part in ("sk-live", "9f8e7d", "prompt", "rm -rf", "Traceback", "bob@"):
            assert part not in body


@pytest.mark.parametrize("locale", LANGUAGES)
def test_the_text_is_in_the_language_of_the_phone(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, locale: str
) -> None:
    """Each language has its own text, with the region that iOS adds."""
    _phone(engine, locale=f"{locale}-US")
    for event_type in PUSH_TEXTS:
        _send(event_type=event_type, name="Bot")
        _send(event_type=event_type)
    messages = json.loads((CATALOG_PATH.parent / f"{locale}.json").read_text(encoding="utf-8"))["messages"]
    alerts = [json.loads(request.body)["aps"]["alert"] for request in servers["production"].requests]
    assert len(alerts) == 18
    for number, event_type in enumerate(PUSH_TEXTS):
        named, plain = alerts[2 * number : 2 * number + 2]
        assert named["title"] == messages[f"email.event.{event_type}.headline"].replace("{title}", "Bot")
        assert plain["title"] == messages[f"email.event.{event_type}.status"]
        assert named["body"]
        assert "{" not in named["body"]
        assert "email." not in named["body"]


@pytest.mark.parametrize("locale", LANGUAGES)
def test_a_computer_push_names_only_the_computer(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, locale: str
) -> None:
    """The fixed text of each language has no title, and Apple drops an old request."""
    _phone(engine, locale=f"{locale}-US")
    for event_type in COMPUTER_PUSH_TEXTS:
        _send(event_type=event_type, path=COMPUTER_PATH, thread_id="chat-1", name="Studio Mac", ttl=900)
    messages = json.loads((CATALOG_PATH.parent / f"{locale}.json").read_text(encoding="utf-8"))["messages"]
    requests = servers["production"].requests
    assert len(requests) == 4
    for request, key in zip(requests, COMPUTER_PUSH_TEXTS.values(), strict=True):
        assert "{computer}" in messages[key]
        alert = json.loads(request.body)["aps"]["alert"]
        assert alert == {"body": messages[key].replace("{computer}", "Studio Mac")}
        assert 0 < int(request.headers["apns-expiration"]) - time.time() <= 901


def test_there_are_17_languages() -> None:
    """The language test above covers each full catalog."""
    assert len(LANGUAGES) == 17


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("he-IL", "he"),
        ("pt_BR", "pt-BR"),
        ("pt-PT", "pt"),
        ("zh-Hans-CN", "zh-Hans"),
        ("zh-Hant-TW", "zh-Hans"),
        ("yue-Hant-HK", "yue"),
        ("EN-gb", "en-GB"),
        ("sv-SE", "en"),
    ],
)
def test_text_locale(tag: str, expected: str) -> None:
    """An iOS tag finds the closest catalog."""
    assert apns.text_locale(tag) == expected


def test_the_largest_push_fits_apples_limits(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """Long and strange values stay below 4096 bytes and a 64 byte collapse id."""
    _phone(engine, locale="hi")
    _send(name="\x01" * 5000, path="/" + "a" * 511, thread_id="\x01" * 5000, event_type="budget_near")
    _send(name="👩‍🚀" * 5000)
    first, second = servers["production"].requests
    assert max(len(first.body), len(second.body)) < 4096
    assert len(first.headers["apns-collapse-id"]) == 64


@pytest.mark.parametrize("path", ["https://evil.example", "//evil.example", "optimizations", "/a b", "/" + "a" * 600])
def test_a_path_outside_the_app_becomes_the_start_page(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, path: str
) -> None:
    """Only an app path goes to the phone."""
    _phone(engine)
    _send(path=path)
    assert json.loads(servers["production"].requests[0].body)["path"] == "/"


def test_product_news_and_unknown_events_never_go_to_a_phone(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """The generic function refuses them, and so do the channel and ``notify``."""
    _phone(engine)
    assert _send(event_type=PRODUCT_NEWS) == "unavailable"
    assert _send(event_type="something_new", name="private title") == "unavailable"
    assert _send(event_type=PHONE_PAIRED, name="Private Mac") == "unavailable"
    assert IosChannel().send(Delivery("n", ALICE, PRODUCT_NEWS, None, "News", "/news")) == "unavailable"
    notify(ALICE, PRODUCT_NEWS, title="News", link="/news")
    apns._queue.join()
    assert servers["production"].requests == []


@pytest.mark.parametrize("missing", ["apns_private_key", "apns_key_id", "apns_team_id"])
@pytest.mark.parametrize("value", [None, " "])
def test_without_a_key_the_channel_is_off(
    engine: Engine,
    servers: dict[str, _FakeApns],
    signing_key: object,
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
    value: str | None,
) -> None:
    """An unset or blank value turns the channel off without an error."""
    _phone(engine)
    blank = SecretStr(value) if missing == "apns_private_key" and value is not None else value
    monkeypatch.setattr(apns.settings, missing, blank)
    assert apns.apns_configured() is False
    assert _send() == "unavailable"
    assert servers["production"].requests == []
    assert _tokens(engine) == [TOKEN]


def test_a_bad_key_is_off_and_not_logged(
    signing_key: object, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A key that cannot be read stops nothing, and its text stays out of the log."""
    monkeypatch.setattr(apns.settings, "apns_private_key", SecretStr("not-a-key-7d1f"))
    assert apns.apns_configured() is False
    assert "APNS_PRIVATE_KEY" in caplog.text
    assert "7d1f" not in caplog.text


def test_a_one_line_key_works(signing_key: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """A secret store can hold the line ends as two characters."""
    secret = apns.settings.apns_private_key
    assert secret is not None
    monkeypatch.setattr(
        apns.settings, "apns_private_key", SecretStr(secret.get_secret_value().strip().replace("\n", "\\n"))
    )
    assert apns.apns_configured() is True


def test_a_dead_apple_does_not_slow_a_run(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of a run returns at once while each sender waits, and the phone stays."""
    monkeypatch.setattr(apns, "REQUEST_TIMEOUT_SECONDS", 1.5)
    _phone(engine)
    servers["production"].script = ["hang"] * 4
    started = time.monotonic()
    for number in range(4):
        notify_job_completed(f"run-{number}", ALICE, "success", optimized_score=0.9)
    assert time.monotonic() - started < 1.2
    with Session(engine) as session:
        states = session.scalars(select(NotificationModel.deliveries)).all()
    assert [state["ios"]["state"] for state in states] == ["queued"] * 4
    apns._queue.join()
    assert time.monotonic() - started < 5
    assert _tokens(engine) == [TOKEN]

    # The next push uses a new connection and arrives.
    _send()
    assert servers["production"].requests[-1].headers["apns-collapse-id"] == f"finished:{RUN}"


def test_no_database_connection_is_open_while_apple_answers(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """The request to Apple runs outside each transaction."""
    _phone(engine)
    open_now: list[int] = []
    count = [0]
    event.listen(engine, "checkout", lambda *_: count.__setitem__(0, count[0] + 1))
    event.listen(engine, "checkin", lambda *_: count.__setitem__(0, count[0] - 1))
    servers["production"].before_answer = lambda: open_now.append(count[0])
    _send()
    assert open_now == [0]


def test_a_full_queue_drops_the_push_at_once(
    engine: Engine, signing_key: object, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The queue has a limit, and the caller never waits for room."""
    _phone(engine)
    monkeypatch.setattr(apns, "_queue", queue.Queue(maxsize=1))
    monkeypatch.setattr(apns, "_start_senders", lambda: None)
    call = (ALICE, "finished", "/", RUN)
    assert [apns.send_push(*call), apns.send_push(*call)] == ["queued", "failed"]
    assert "queue is full" in caplog.text
    apns._queue.get()
    apns._queue.task_done()


def test_a_lost_connection_is_tried_one_more_time(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """Apple may close a connection at any time."""
    _phone(engine)
    servers["production"].script = ["close"]
    _send()
    first, second = servers["production"].requests
    assert first.headers["apns-id"] == second.headers["apns-id"]
    servers["production"].script = ["close", "close"]
    _send()
    assert len(servers["production"].requests) == 4
    assert _tokens(engine) == [TOKEN]


def test_a_connection_is_used_again(engine: Engine, servers: dict[str, _FakeApns], signing_key: object) -> None:
    """Apple asks for long connections: many pushes use at most one for each sender."""
    _phone(engine)
    for _ in range(12):
        _send()
    assert len(servers["production"].requests) == 12
    assert servers["production"].connections <= apns.SENDER_THREADS


@pytest.mark.parametrize("answer", [(200, None), (410, {"reason": "Unregistered"}), (500, None), "close"])
def test_no_log_or_trace_holds_a_token(
    engine: Engine,
    servers: dict[str, _FakeApns],
    signing_key: object,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answer: Any,
) -> None:
    """The HTTP libraries log the URL and the headers, and Sentry traces them; none may leave the thread."""
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "hpack", "h2"):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)
    sent: list[str] = []
    monkeypatch.setattr(apns, "_senders", [])
    monkeypatch.setattr(apns, "_queue", queue.Queue(maxsize=10))
    _phone(engine)
    servers["production"].script = [answer, answer]
    with sentry_sdk.isolation_scope():
        client = sentry_sdk.Client(
            dsn="https://public@sentry.invalid/1",
            traces_sample_rate=1.0,
            before_send=lambda item, _: sent.append(str(item)),
            before_send_transaction=lambda item, _: sent.append(str(item)),
        )
        sentry_sdk.get_isolation_scope().set_client(client)
        with sentry_sdk.start_transaction(name="run"):
            _send(name="Bot")
            sentry_sdk.capture_message("later error")
    assert servers["production"].requests
    assert len(sent) == 2
    bearer = servers["production"].requests[0].headers["authorization"].removeprefix("bearer ")
    # The fake server decodes the request with the same library, and logs it.
    logged = [str(record.__dict__) for record in caplog.records if record.threadName != "fake-apns"]
    assert logged
    for text in (*sent, *logged):
        assert TOKEN not in text
        assert bearer not in text


def test_a_database_failure_logs_no_token(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed statement names only the kind of the error, and the sender goes on."""
    _phone(engine)

    def drop() -> None:
        """Remove the table that the sender writes to after the answer."""
        Base.metadata.tables["mobile_devices"].drop(engine)

    servers["production"].before_answer = drop
    _send()
    assert "A phone push failed: OperationalError" in caplog.text
    assert TOKEN not in caplog.text


def test_the_channel_is_registered() -> None:
    """``notify`` finds the channel by its catalog name."""
    assert isinstance(get_channel("ios"), IosChannel)


COMPUTER_PATH = "/computers/c-1/chats/4f6c"


def test_only_the_given_phones_get_the_push(engine: Engine, servers: dict[str, _FakeApns], signing_key: object) -> None:
    """The caller can name the phone links; the default is each phone of the user."""
    for number in range(3):
        _phone(engine, link_id=f"dl_{number}", token=f"a{number}" * 32)
    _send(link_ids=["dl_0", "dl_2", "dl_unknown"])
    paths = [request.headers[":path"] for request in servers["production"].requests]
    assert sorted(paths) == [f"/3/device/{'a0' * 32}", f"/3/device/{'a2' * 32}"]
    _send(link_ids=None)
    assert len(servers["production"].requests) == 5


@pytest.mark.parametrize("link_ids", [["dl_bob"], [], ["dl_unknown"], "dl_1"])
def test_a_link_of_another_user_or_no_link_gets_nothing(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, link_ids: Any
) -> None:
    """No link id reaches a phone of another account, and an empty choice is not each phone."""
    _phone(engine)
    _phone(engine, user=BOB, link_id="dl_bob", token="cd" * 32)
    assert _send(link_ids=link_ids) == "unavailable"
    assert servers["production"].requests == []
    assert len(_tokens(engine)) == 2


def test_a_given_phone_with_a_dead_link_gets_nothing(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """The choice of a phone does not skip the check of its link."""
    _phone(engine)
    _change(engine, "revoked")
    _send(link_ids=["dl_1"])
    assert servers["production"].requests == []
    assert _tokens(engine) == []


def test_the_caller_sets_the_collapse_id_and_a_signal(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object
) -> None:
    """``signal`` stands next to ``path``, and the push stays a normal one."""
    _phone(engine)
    collapse_id = "e" * 64
    assert _send(path=COMPUTER_PATH, collapse_id=collapse_id, signal="needs_you", name="Mac") == "queued"
    [request] = servers["production"].requests
    assert request.headers["apns-collapse-id"] == collapse_id
    assert (request.headers["apns-push-type"], request.headers["apns-priority"]) == ("alert", "10")
    body = json.loads(request.body)
    assert set(body) == {"aps", "path", "signal"}
    assert (body["path"], body["signal"]) == (COMPUTER_PATH, "needs_you")
    assert set(body["aps"]) == {"alert", "badge", "thread-id"}


def test_an_answered_push_is_silent(engine: Engine, servers: dict[str, _FakeApns], signing_key: object) -> None:
    """Apple's rules for a background push: type, priority 5 and only ``content-available``, with no text."""
    _phone(engine)
    _send(answered="ev_1", collapse_id="ev_1", signal="done", name="private name", score=0.5)
    _send(answered="ev_2")
    first, second = servers["production"].requests
    for request in (first, second):
        assert (request.headers["apns-push-type"], request.headers["apns-priority"]) == ("background", "5")
        assert request.headers["apns-topic"] == "com.example.app"
    assert json.loads(first.body) == {"aps": {"content-available": 1}, "answered": "ev_1"}
    assert json.loads(second.body) == {"aps": {"content-available": 1}, "answered": "ev_2"}
    assert first.headers["apns-collapse-id"] == "ev_1"
    # Without an id from the caller, one answer must not replace another one that still waits at Apple.
    assert "apns-collapse-id" not in second.headers


@pytest.mark.parametrize("field", ["collapse_id", "signal", "answered"])
@pytest.mark.parametrize(
    "bad", ["", "a" * 65, "free text", "line\n", "rm -rf /", "שלום", "a@example.test", "{}", "https://x", 7]
)
def test_only_a_short_id_or_code_goes_along(
    engine: Engine,
    servers: dict[str, _FakeApns],
    signing_key: object,
    caplog: pytest.LogCaptureFixture,
    field: str,
    bad: Any,
) -> None:
    """Free text is refused, and the log names the argument and not its value."""
    _phone(engine)
    assert _send(**{field: bad}) == "unavailable"
    assert servers["production"].requests == []
    messages = [record.getMessage() for record in caplog.records if record.name == apns.__name__]
    assert messages == [f"A phone push has a bad {field}; no push was sent"]


@pytest.mark.parametrize("event_type", [PRODUCT_NEWS, "something_new"])
def test_the_new_arguments_open_no_other_event(
    engine: Engine, servers: dict[str, _FakeApns], signing_key: object, event_type: str
) -> None:
    """An event without a fixed text is refused, also as a silent push."""
    _phone(engine)
    assert _send(event_type=event_type, answered="ev_1") == "unavailable"
    assert _send(event_type=event_type, signal="done", link_ids=["dl_1"]) == "unavailable"
    assert servers["production"].requests == []
