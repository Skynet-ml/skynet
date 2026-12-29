"""Push notifications to the user's iPhones, sent direct to Apple (SKY-1737).

:func:`send_push` is the one entry point. It only puts the push in a bounded
queue, so a slow or dead Apple service never slows the run or the request that
caused it. A few daemon threads take the pushes. Before each request they check
that the phone link is still live, and they hold no database transaction open
while they wait for Apple.

The text of a push has only fixed sentences, a name and a score. An event type
without a text in :data:`.catalog.PUSH_TEXTS` or ``COMPUTER_PUSH_TEXTS`` is refused, so a new type cannot leak a title.

Apple's rules: https://developer.apple.com/documentation/usernotifications
(hosts, headers, size limit, token age, status codes and reasons).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import math
import queue
import re
import threading
import time
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any, Literal

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import Engine, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..api.desktop_auth import as_utc, link_is_live
from ..api.phone_auth import is_phone
from ..config import settings
from ..i18n import CATALOG_PATH, t_locale
from ..storage.models import DesktopLinkModel, MobileDeviceModel
from .catalog import CHAT_EVENTS, COMPUTER_PUSH_TEXTS, INBOX_ONLY_EVENTS, PUSH_TEXTS
from .email_render import _format_number
from .inbox import unread_counts
from .preferences import notification_engine

logger = logging.getLogger(__name__)

PushState = Literal["queued", "failed", "unavailable"]

APNS_HOSTS: dict[str, str] = {
    "production": "https://api.push.apple.com",
    "sandbox": "https://api.sandbox.push.apple.com",
}
# Apple refuses a signed token older than 60 minutes, and more than one new token in 20 minutes.
PROVIDER_TOKEN_MAX_AGE_SECONDS = 40 * 60
# Apple keeps a push for a phone that is off this long; a day covers an overnight run.
PUSH_TTL_SECONDS = 24 * 3600
# The whole request, with one more attempt after a lost connection.
REQUEST_TIMEOUT_SECONDS = 10.0
# Shorter than the 350 s after which the AWS NAT gateway drops a quiet connection without a word.
_KEEPALIVE_SECONDS = 300.0
_COLLAPSE_ID_MAX_BYTES = 64
_NAME_MAX_CHARS = 100
_PATH_MAX_CHARS = 512
_THREAD_ID_MAX_CHARS = 128

QUEUE_LIMIT = 500
SENDER_THREADS = 4
_THREAD_NAME = "apns-push"

_APP_PATH = re.compile(r"/(?!/)[!-~]*")
# An id or a code that a caller adds: no space and no sign that free text, a path or an address needs.
_CODE = re.compile(r"[A-Za-z0-9_:-]{1,64}")
_REASON = re.compile(r"[A-Za-z]{1,64}")


class _SenderThreadFilter(logging.Filter):
    """Drop the records that the HTTP libraries write in a sender thread.

    They name the request path, which holds the phone's token, and the headers,
    which hold the signed token.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Return whether the record may be logged.

        Args:
            record: The library's log record.

        Returns:
            False for a record of a sender thread.
        """
        return record.threadName != _THREAD_NAME


for _name in ("httpx", "httpcore.connection", "httpcore.http2", "httpcore.proxy", "hpack.hpack", "hpack.table"):
    logging.getLogger(_name).addFilter(_SenderThreadFilter())


@dataclass(frozen=True)
class _Push:
    """One queued push for the phones of one user."""

    username: str
    event_type: str
    path: str
    thread_id: str
    name: str | None
    score: float | None
    link_ids: frozenset[str] | None
    collapse_id: str | None
    signal: str | None
    answered: str | None
    ttl: int


@dataclass(frozen=True)
class _Target:
    """One live phone, read just before the request to it."""

    device_id: str
    token: str
    environment: str
    registered_at: datetime
    payload: bytes


@lru_cache(maxsize=2)
def _signing_key(pem: str) -> ec.EllipticCurvePrivateKey | None:
    """Load the APNs signing key; a bad key turns the channel off and never stops the server.

    Args:
        pem: The text of Apple's ``.p8`` file. A one-line secret may hold ``\\n`` in place of line ends.

    Returns:
        The P-256 key, or ``None`` when the text holds none.
    """
    try:
        key = load_pem_private_key(pem.replace("\\n", "\n").encode(), password=None)
    except (ValueError, TypeError):
        key = None
    if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1):
        return key
    logger.warning("APNS_PRIVATE_KEY is not a P-256 private key; the iPhone channel is off")
    return None


def _credentials() -> tuple[ec.EllipticCurvePrivateKey, str, str] | None:
    """Return the signing key, its key id and the team id.

    Returns:
        The three values, or ``None`` while one is unset, blank or unusable.
    """
    secret = settings.apns_private_key
    pem = secret.get_secret_value().strip() if secret is not None else ""
    key_id, team_id = (settings.apns_key_id or "").strip(), (settings.apns_team_id or "").strip()
    if not (pem and key_id and team_id):
        return None
    key = _signing_key(pem)
    return None if key is None else (key, key_id, team_id)


def apns_configured() -> bool:
    """Return whether this server can send to a phone.

    Returns:
        True when the key, the key id and the team id are set and usable.
    """
    return _credentials() is not None


def _b64url(raw: bytes) -> str:
    """Return ``raw`` as unpadded base64url text."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class _ProviderToken:
    """The signed token of this process, shared by the sender threads."""

    def __init__(self) -> None:
        """Start without a token."""
        self._lock = threading.Lock()
        self._token = ""
        self._issued_at = 0
        self._identity: tuple[object, ...] = ()

    def get(self, key: ec.EllipticCurvePrivateKey, key_id: str, team_id: str) -> str:
        """Return the present token, or a new one when it is too old.

        Args:
            key: The signing key.
            key_id: Apple's id of the key.
            team_id: The developer team.

        Returns:
            An ES256 JWT.
        """
        identity = (id(key), key_id, team_id)
        with self._lock:
            now = int(time.time())
            if identity != self._identity or not 0 <= now - self._issued_at < PROVIDER_TOKEN_MAX_AGE_SECONDS:
                header = _b64url(json.dumps({"alg": "ES256", "kid": key_id}).encode())
                claims = _b64url(json.dumps({"iss": team_id, "iat": now}).encode())
                signed = f"{header}.{claims}"
                r, s = decode_dss_signature(key.sign(signed.encode("ascii"), ec.ECDSA(hashes.SHA256())))
                self._token = f"{signed}.{_b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
                self._issued_at, self._identity = now, identity
            return self._token


_provider_token = _ProviderToken()


@lru_cache(maxsize=1)
def _catalog_locales() -> dict[str, str]:
    """Return each locale with a catalog, by its lower-case tag."""
    return {path.stem.lower(): path.stem for path in CATALOG_PATH.parent.glob("*.json")}


def text_locale(tag: str) -> str:
    """Return the catalog locale for the language tag of a phone.

    Args:
        tag: A tag as iOS writes it, for example ``he-IL``, ``pt_BR`` or ``zh-Hans-CN``.

    Returns:
        The closest locale with a catalog; English when there is none.
    """
    parts = tag.replace("_", "-").lower().split("-")
    locales = _catalog_locales()
    for end in range(len(parts), 0, -1):
        found = locales.get("-".join(parts[:end]))
        if found is not None:
            return found
    # The web app reads any other Chinese as Simplified too.
    return "zh-Hans" if parts[0] == "zh" else "en"


def _collapse_id(event_type: str, thread_id: str) -> str:
    """Return the id that lets a newer push replace the shown one of the same event and thread.

    Args:
        event_type: The event.
        thread_id: The thread.

    Returns:
        At most 64 bytes, Apple's limit.
    """
    raw = f"{event_type}:{thread_id}"
    if raw.isascii() and raw.isprintable() and len(raw) <= _COLLAPSE_ID_MAX_BYTES:
        return raw
    return hashlib.sha256(raw.encode()).hexdigest()


def _body(push: _Push, alert: dict[str, str], badge: int) -> bytes:
    """Encode a push that the person sees.

    Args:
        push: The queued push.
        alert: The shown text.
        badge: Unread inbox items of the user.

    Returns:
        The encoded body.
    """
    aps = {"alert": alert, "badge": badge, "thread-id": push.thread_id}
    extra = {} if push.signal is None else {"signal": push.signal}
    return json.dumps({"aps": aps, "path": push.path, **extra}, ensure_ascii=False, separators=(",", ":")).encode()


def _payload(push: _Push, locale: str, badge: int) -> bytes:
    """Build the JSON body of a push in the language of the phone.

    The length limits of each part keep it below Apple's 4096 bytes.

    Args:
        push: The queued push.
        locale: A catalog locale.
        badge: Unread inbox items of the user.

    Returns:
        The encoded body.
    """
    if push.event_type in COMPUTER_PUSH_TEXTS:
        # One sentence and no title, so iOS shows the name of the app over it.
        alert = {"body": t_locale(locale, COMPUTER_PUSH_TEXTS[push.event_type], computer=push.name or "")}
        return _body(push, alert, badge)
    prefix = PUSH_TEXTS[push.event_type]
    if push.name:
        title = t_locale(locale, f"{prefix}.headline", title=push.name)
    else:
        title = t_locale(locale, f"{prefix}.status")
    if push.event_type in CHAT_EVENTS:
        body = t_locale(locale, f"{prefix}.headline")
    elif push.score is not None:
        body = f"{t_locale(locale, 'email.fact.score')}: {_format_number(push.score)}"
    else:
        body = t_locale(locale, f"{prefix}.button")
    return _body(push, {"title": title, "body": body}, badge)


def _silent_payload(answered: str) -> bytes:
    """Build the JSON body of a background push; Apple allows only ``content-available`` in its ``aps``.

    Args:
        answered: The id of what the person answered.

    Returns:
        The encoded body.
    """
    return json.dumps({"aps": {"content-available": 1}, "answered": answered}, separators=(",", ":")).encode()


def register_device(
    session: Session, link_id: str, username: str, *, token: str, environment: str, locale: str, app_version: str | None
) -> bool:
    """Make ``token`` the one phone of a link; it leaves any other link or account that had it.

    Each call makes a new row, so ``id`` and ``created_at`` name this
    registration, and an old answer from Apple cannot delete it.

    Args:
        session: Session without an open transaction; the caller commits.
        link_id: The phone link of the caller.
        username: The account of the caller.
        token: APNs device token in lower-case hex.
        environment: ``sandbox`` or ``production``.
        locale: Language tag of the phone.
        app_version: Version of the app, when it sent one.

    Returns:
        False when the link can no longer authenticate; nothing is stored then.
    """
    now = datetime.now(UTC)
    # Link, then device: a revoke and an account deletion lock in the same order, so no device outlives its link.
    link = session.get(DesktopLinkModel, link_id, with_for_update=True)
    if link is None or link.username != username or not link_is_live(session, link, now):
        return False
    mine = or_(MobileDeviceModel.link_id == link_id, MobileDeviceModel.token == token)
    # Two phones that swap tokens lock the same two rows. The order prevents a deadlock.
    session.execute(select(MobileDeviceModel.id).where(mine).order_by(MobileDeviceModel.token).with_for_update())
    session.execute(delete(MobileDeviceModel).where(mine).execution_options(synchronize_session=False))
    values = {
        "id": str(uuid.uuid4()),
        "username": username,
        "token": token,
        "environment": environment,
        "locale": locale,
        "app_version": app_version,
        "link_id": link_id,
        "created_at": now,
        "last_used_at": None,
    }
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    # Two links can add the same new token at the same time. The last one gets it.
    session.execute(
        insert(MobileDeviceModel)
        .values(**values)
        .on_conflict_do_update(index_elements=[MobileDeviceModel.token], set_=values)
    )
    return True


def _device_ids(engine: Engine, username: str, link_ids: frozenset[str] | None) -> list[str]:
    """Return the ids of a user's phones.

    Args:
        engine: Database engine.
        username: The user.
        link_ids: Only the phones of these links, or ``None`` for each phone.

    Returns:
        The ids, oldest registration first.
    """
    query = select(MobileDeviceModel.id).where(MobileDeviceModel.username == username)
    if link_ids is not None:
        query = query.where(MobileDeviceModel.link_id.in_(link_ids))
    with Session(engine) as session:
        return list(session.scalars(query.order_by(MobileDeviceModel.created_at)))


def _live_target(engine: Engine, device_id: str, push: _Push) -> _Target | None:
    """Check the link of a phone and build its push; delete the phone when the link is dead.

    Args:
        engine: Database engine.
        device_id: The phone.
        push: The queued push.

    Returns:
        What to send, or ``None`` when this phone gets nothing.
    """
    with Session(engine) as session:
        device = session.get(MobileDeviceModel, device_id)
        if device is None or device.username != push.username:
            return None
        link = session.get(DesktopLinkModel, device.link_id)
        if (
            link is None
            or link.username != device.username
            or not is_phone(link.client_kind)
            or not link_is_live(session, link, datetime.now(UTC))
        ):
            session.execute(delete(MobileDeviceModel).where(MobileDeviceModel.id == device_id))
            session.commit()
            return None
        if push.answered is not None:
            payload = _silent_payload(push.answered)
        else:
            badge = unread_counts(session, push.username)["everything"]
            payload = _payload(push, text_locale(device.locale), badge)
        return _Target(
            device_id=device_id,
            token=device.token,
            environment=device.environment,
            registered_at=as_utc(device.created_at),
            payload=payload,
        )


def _answer(response: httpx.Response) -> tuple[str, datetime | None]:
    """Read the reason and the time from an error answer of Apple.

    Args:
        response: The answer.

    Returns:
        ``(reason, timestamp)``; the time says when a 410 token was last seen dead.
    """
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return "", None
    reason, stamp = body.get("reason"), body.get("timestamp")
    when = None
    if isinstance(stamp, int | float) and not isinstance(stamp, bool):
        with contextlib.suppress(ValueError, OverflowError, OSError):
            when = datetime.fromtimestamp(stamp / 1000, UTC)
    return (reason if isinstance(reason, str) and _REASON.fullmatch(reason) else ""), when


def _finish(engine: Engine, target: _Target, response: httpx.Response) -> None:
    """Record Apple's answer: the last use, or the end of a dead token.

    Only a 410 or ``BadDeviceToken`` deletes the phone. Each other error is about
    this server or the moment, so the phone stays.

    Args:
        engine: Database engine.
        target: The phone that got the request.
        response: The answer.
    """
    now = datetime.now(UTC)
    # The id is new for each registration, so this never touches a phone that registered again meanwhile.
    this_registration = MobileDeviceModel.id == target.device_id
    if response.status_code == 200:
        with Session(engine) as session:
            session.execute(update(MobileDeviceModel).where(this_registration).values(last_used_at=now))
            session.commit()
        return
    reason, dead_since = _answer(response)
    logger.warning("Apple refused a phone push: %s %s", response.status_code, reason or "no reason")
    if response.status_code != 410 and reason != "BadDeviceToken":
        return
    if response.status_code == 410 and dead_since is not None and dead_since < target.registered_at:
        # The phone registered the token after Apple saw it dead, so the token works again.
        return
    with Session(engine) as session:
        session.execute(delete(MobileDeviceModel).where(this_registration))
        session.commit()


class _Sender(threading.Thread):
    """One sender thread with its own event loop and connections."""

    def __init__(self, pushes: queue.Queue[_Push]) -> None:
        """Bind the thread to the queue.

        Args:
            pushes: The queued pushes.
        """
        super().__init__(name=_THREAD_NAME, daemon=True)
        self._pushes = pushes
        self._client: httpx.AsyncClient | None = None

    async def _close(self) -> None:
        """Drop the connections; a dead one would take each later push."""
        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(1):
                    await client.aclose()

    async def _post(self, url: str, headers: dict[str, str], body: bytes) -> httpx.Response:
        """Send one request inside the total time limit.

        Args:
            url: Host and path of the phone.
            headers: Request headers.
            body: The payload.

        Returns:
            Apple's answer.

        Raises:
            httpx.HTTPError: The connection failed two times.
            TimeoutError: The time is over.
        """
        async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
            for attempt in range(2):
                if self._client is None:
                    # APNs speaks only HTTP/2.
                    self._client = httpx.AsyncClient(
                        http1=False,
                        http2=True,
                        timeout=REQUEST_TIMEOUT_SECONDS,
                        limits=httpx.Limits(keepalive_expiry=_KEEPALIVE_SECONDS),
                    )
                try:
                    return await self._client.post(url, headers=headers, content=body)
                except httpx.TransportError:
                    # Apple closes a connection at any time. The same apns-collapse-id makes a repeat harmless.
                    await self._close()
                    if attempt:
                        raise
        raise AssertionError("unreachable")

    async def _request(self, target: _Target, push: _Push, bearer: str) -> httpx.Response | None:
        """Send a push to one phone.

        Args:
            target: The phone and its payload.
            push: The queued push.
            bearer: The signed token.

        Returns:
            Apple's answer, or ``None`` when there was none.
        """
        headers = {
            "authorization": f"bearer {bearer}",
            "apns-topic": settings.apns_topic,
            # Apple's rule for a background push: this type, and priority 5 only.
            "apns-push-type": "alert" if push.answered is None else "background",
            "apns-priority": "10" if push.answered is None else "5",
            "apns-expiration": str(int(time.time()) + push.ttl),
            "apns-id": str(uuid.uuid4()),
            "content-type": "application/json",
        }
        if push.collapse_id is not None:
            headers["apns-collapse-id"] = push.collapse_id
        elif push.answered is None:
            # Two answers in one thread are two facts, so a silent push has no default id.
            headers["apns-collapse-id"] = _collapse_id(push.event_type, push.thread_id)
        try:
            return await self._post(
                f"{APNS_HOSTS[target.environment]}/3/device/{target.token}", headers, target.payload
            )
        except (httpx.HTTPError, TimeoutError) as exc:
            # The type only: a message or a traceback can hold the URL.
            logger.warning("Apple did not answer a phone push: %s", type(exc).__name__)
            await self._close()
            return None

    def _deliver(self, push: _Push, runner: asyncio.Runner) -> None:
        """Send one queued push to each live phone of its user.

        Args:
            push: The queued push.
            runner: The loop of this thread.
        """
        engine, credentials = notification_engine(), _credentials()
        if engine is None or credentials is None:
            return
        for device_id in _device_ids(engine, push.username, push.link_ids):
            target = _live_target(engine, device_id, push)
            if target is None:
                continue
            response = runner.run(self._request(target, push, _provider_token.get(*credentials)))
            if response is not None:
                _finish(engine, target, response)

    def run(self) -> None:
        """Send queued pushes until the process ends."""
        with asyncio.Runner() as runner:
            while True:
                push = self._pushes.get()
                try:
                    self._deliver(push, runner)
                except Exception as exc:
                    # The type only: a database error message holds the statement's values, so the token.
                    logger.warning("A phone push failed: %s", type(exc).__name__)
                finally:
                    self._pushes.task_done()


_queue: queue.Queue[_Push] = queue.Queue(maxsize=QUEUE_LIMIT)
_start_lock = threading.Lock()
_senders: list[_Sender] = []


def _start_senders() -> None:
    """Start the sender threads on the first push."""
    with _start_lock:
        while len(_senders) < SENDER_THREADS:
            sender = _Sender(_queue)
            # An empty context: Sentry would tie the thread to the caller's trace, and its spans hold the URL.
            contextvars.Context().run(sender.start)
            _senders.append(sender)


def send_push(
    username: str,
    event_type: str,
    path: str,
    thread_id: str,
    *,
    name: str | None = None,
    score: float | None = None,
    link_ids: Collection[str] | None = None,
    collapse_id: str | None = None,
    signal: str | None = None,
    answered: str | None = None,
    ttl: int = PUSH_TTL_SECONDS,
) -> PushState:
    """Send one event to the iPhones of a user, without a wait for Apple.

    It never raises. It does not read the user's settings: ``notify`` applies
    the grid to its events, and any other caller checks its own switch first.

    ``collapse_id``, ``signal`` and ``answered`` are ids or codes of 1 to 64
    letters, digits, ``_``, ``:`` and ``-``. Another form is refused, so no free
    text goes to Apple in them.

    Args:
        username: The account that gets the push.
        event_type: An event with a text in ``catalog.PUSH_TEXTS`` or ``COMPUTER_PUSH_TEXTS``. ``product_news`` and
            each unknown type are refused.
        path: App path that a tap opens, for example ``/optimizations/<id>`` or ``/chat?chat=<id>``.
        thread_id: Groups the pushes on the phone, and a newer push of the same event replaces the old one.
        name: A name to show, never text from a prompt, an answer or an error.
        score: A score to show.
        link_ids: Only the phones of these phone links; ``None`` is each phone of the user. A link of
            another user gets nothing.
        collapse_id: Replaces the default id, by which a newer push takes the place of the shown one.
        signal: A code for the app, next to ``path``.
        answered: Makes the push a silent one that holds only this id, so that the app can remove a
            shown notification. The other texts, ``path`` and ``signal`` stay out. iOS does not
            promise to deliver it, and Apple advises at most two or three an hour.
        ttl: Seconds that Apple keeps the push for a phone that is off.

    Returns:
        ``"queued"``; ``"unavailable"`` when the channel is off, the event or an argument is refused or no
        phone matches; ``"failed"`` when the queue is full.
    """
    try:
        engine = notification_engine()
        if event_type in INBOX_ONLY_EVENTS or engine is None or not username or not apns_configured():
            return "unavailable"
        if event_type not in PUSH_TEXTS and event_type not in COMPUTER_PUSH_TEXTS:
            logger.warning("Event %s has no phone text; no push was sent", event_type)
            return "unavailable"
        for label, code in (("collapse_id", collapse_id), ("signal", signal), ("answered", answered)):
            if code is not None and not (isinstance(code, str) and _CODE.fullmatch(code)):
                logger.warning("A phone push has a bad %s; no push was sent", label)
                return "unavailable"
        links = None if link_ids is None else frozenset(link_ids)
        if not _device_ids(engine, username, links):
            return "unavailable"
        push = _Push(
            username=username,
            event_type=event_type,
            path=path if len(path) <= _PATH_MAX_CHARS and _APP_PATH.fullmatch(path) else "/",
            thread_id=thread_id[:_THREAD_ID_MAX_CHARS],
            name=" ".join(name.split())[:_NAME_MAX_CHARS] if name else None,
            score=score if score is not None and math.isfinite(score) else None,
            link_ids=links,
            collapse_id=collapse_id,
            signal=signal,
            answered=answered,
            ttl=ttl,
        )
        _start_senders()
        _queue.put_nowait(push)
    except queue.Full:
        logger.warning("The phone push queue is full; a %s push was dropped", event_type)
        return "failed"
    except Exception as exc:
        logger.warning("A phone push could not be queued: %s", type(exc).__name__)
        return "failed"
    return "queued"
