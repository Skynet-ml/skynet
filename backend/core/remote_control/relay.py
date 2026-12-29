"""Pass encrypted messages between a phone and its computer (SKY-1700).

Both devices only call this server. Each one reads a long SSE ``GET`` and sends
``POST`` batches. The server cannot read the body of a session message: the
devices encrypt it, and only its header is readable. Pairing and handshake
messages are not encrypted by the devices: a pairing request has the account and
the name of the phone. The server checks them, passes them on and never logs
them.

**In Redis.** A session message is there as the devices made it. The server
encrypts the text of each other message with the vault key of the stored secrets,
and names it only by a keyed hash. The names of the mailboxes are keyed hashes
too. So a snapshot of the cache shows the headers of session messages and the
random ids of links, pairings and devices, but no account, no phone name and no
key. After a change of the vault key each device starts a new session. A text
that the server cannot decrypt is dropped.

**Mailbox.** Each reader has one mailbox: the computer, a phone for one
computer, and a phone that wants to pair. In Redis it is a hash and a stream,
so the two devices can be on different API copies. A mailbox has a random
epoch. The SSE id is ``<epoch>.<stream id>``. A reader that comes back with this
id continues there. When Redis lost the data, the epoch is gone too, and the
reader gets 410 ``remote.cursor_expired`` and starts a new session.

**Offline.** Nothing waits for a computer that is not connected. The computer
must send a ``POST`` each 15 seconds, also with no message, because an open TCP
connection does not show that a computer still runs. After 45 seconds with no
``POST`` it is offline, and its next session starts new.

**Revoke.** The database is the truth. :class:`StreamChecks` reads it every 3
seconds for all open streams of the process, and holds no connection between two
reads. It states how fast a stream ends. Redis has no part in it.

**Presence.** The state of a mailbox shows if its reader is there. The stream of
a phone tells when its computer goes offline and comes back, and the stream of a
computer tells the same about each phone. Both read the state each 3 seconds, so
it works between API copies, after a killed copy and after a loss of Redis.

``contracts/remote-control/relay.md`` has the routes, events, codes and times for
the two devices.

No function here logs a message or the text of a Redis error, because such an
error can repeat the arguments of a command.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, NoReturn, Protocol

from cryptography.fernet import InvalidToken
from fastapi.concurrency import run_in_threadpool
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import ColumnElement, exists, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from ..api.desktop_auth import REMOTE_SCOPE
from ..api.errors import DomainError
from ..config import settings
from ..connectors.vault import vault_cipher
from ..notifications.dispatch import clear_computer, computer_push_wanted, notify_computer
from ..storage.models import DesktopLinkModel, RemoteAuditModel, RemoteComputerModel, RemotePhoneModel
from .pairing import (
    MAX_HANDSHAKE_WIRE_BYTES,
    NONCE_BYTES,
    SIGNATURE_BYTES,
    Reader,
    RemoteControlError,
    _read_account,
    decode_wire,
    read_base64,
    read_device_id,
    read_exact,
    read_fields,
    read_phone_name,
    read_public_key,
    read_versions,
    to_base64,
)
from .protocol import COMMANDS, RATE_PARTS
from .registry import RESULT_OK, _computer_linked, _live_link, check_signal, pairing_ended
from .session import _HEADER_READERS, MAX_MESSAGE_WIRE_BYTES, SESSION_ID_BYTES

logger = logging.getLogger(__name__)

# The staging and production load balancers close a connection after 120 idle seconds (``alb_idle_timeout``).
HEARTBEAT_SECONDS = 20.0
# What ``relay.md`` tells both devices: no byte for this time means that the connection is dead. Close it and connect
# again. It is two heartbeats and a margin. Only the devices use it.
SILENCE_SECONDS = 45.0
# How often a stream looks if the other side is still there.
PRESENCE_SECONDS = 3.0
# An open stream reads its mailbox each second. One that did not for this time has a dead copy or a blocked device.
BEAT_LIMIT_SECONDS = 15
CHECK_SECONDS = 3.0
CHECK_LIMIT_SECONDS = 5.0
_CHECK_TIMEOUT = "5000ms"
OFFLINE_SECONDS = 45
# A full mailbox has space again when its reader reads on, so there is no exact time.
FULL_RETRY_SECONDS = 5
MESSAGE_SECONDS = 600
LAST_SEEN_STEP = timedelta(seconds=60)

MAX_BATCH_MESSAGES = 100
# One mailbox. A large answer of a computer has at most 64 parts, and its reader empties the mailbox meanwhile.
MAX_MAILBOX_BYTES = 8 * 1024 * 1024
MAX_MAILBOX_MESSAGES = 2000
# All phones of a computer share its mailbox, so each one has its own part of it. The number of paired phones is limited,
# and all phones that only pair have one part together.
PHONE_SHARE_BYTES = 1536 * 1024
PHONE_SHARE_MESSAGES = 400
# File parts and terminal input come many at a time: a picture of 5 MB is 40 parts, and each key press is one input.
PARTS_PER_MINUTE = 600
PAIRING_SECONDS = 300
# New sessions for each mailbox. A change of the network continues with a cursor and does not count, so this has room
# for a phone that also loses its session each 3 seconds.
NEW_STREAMS_PER_MINUTE = 20
# Pairing offers of one account. Each new connection of the computer gives the open offer again.
OFFERS_PER_MINUTE = 20
# Pushes of one computer. The next one in the hour is a summary, and then nothing comes until an hour later.
PUSHES_PER_HOUR = 30
# A repeated signal comes within minutes. This is far longer, and as long as Apple keeps a push.
PUSH_EVENT_SECONDS = 24 * 3600

_READ_COUNT = 8
_READ_WAIT_SECONDS = 1.0
_KEY_PREFIX = "skynet:remote:"
# Marks a body in Redis that this server encrypted.
_SEALED = "sealed"


# ``COMMANDS`` of the message list says which commands exist, which rate counts them and which ones need the consent.
_PAIR_REQUEST = "pair.request"
_PAIR_OFFER = "pair.offer"
_SESSION_MESSAGE = "session.message"


def _read_decision(value: object) -> str:
    """Read the answer of the person at the computer."""
    if value not in ("allowed", "refused"):
        raise RemoteControlError("malformed")
    return str(value)


# The fields of each message with their readers, so that no readable text can pass next to them.
_SESSION_READERS: dict[str, Reader] = {
    "header": lambda value: read_fields(value, _HEADER_READERS),
    "ciphertext": read_base64,
}
_PHONE_READERS: dict[str, dict[str, Reader]] = {
    _PAIR_REQUEST: {
        "versions": read_versions,
        "account": _read_account,
        "computer_id": read_device_id,
        "commitment": read_exact(32),
        "phone_name": read_phone_name,
        "device_key": read_public_key,
        "command_key": read_public_key,
        "phone_nonce": read_exact(NONCE_BYTES),
        "mac": read_exact(32),
    },
    "session.answer": {
        "versions": read_versions,
        "session_id": read_exact(SESSION_ID_BYTES),
        "one_time_key": read_public_key,
        "signature": read_exact(SIGNATURE_BYTES),
    },
    _SESSION_MESSAGE: _SESSION_READERS,
}
_COMPUTER_READERS: dict[str, dict[str, Reader]] = {
    _PAIR_OFFER: {
        "versions": read_versions,
        "account": _read_account,
        "computer_id": read_device_id,
        "computer_key": read_public_key,
        "commitment": read_exact(32),
        "mac": read_exact(32),
    },
    "pair.reveal": {"computer_nonce": read_exact(NONCE_BYTES), "mac": read_exact(32)},
    "pair.result": {"decision": _read_decision, "mac": read_exact(32)},
    "session.hello": {
        "versions": read_versions,
        "computer_id": read_device_id,
        "phone_id": read_device_id,
        "session_id": read_exact(SESSION_ID_BYTES),
        "one_time_key": read_public_key,
    },
    "session.finish": {"session_id": read_exact(SESSION_ID_BYTES), "signature": read_exact(SIGNATURE_BYTES)},
    _SESSION_MESSAGE: _SESSION_READERS,
}
_COMPUTER_MESSAGES = frozenset({"remote.ready", "remote.result", "remote.events"})


@dataclass(frozen=True)
class WireMessage:
    """What the server knows of one message."""

    text: str = field(repr=False)
    kind: str
    # The command of a phone. Empty for a pairing or handshake message, and for each message of a computer.
    command: str = ""
    # A repeat of a lost POST has the same id: the session and counter, or the keyed hash of another message. Each
    # pairing and handshake message has a random value, so only a repeat has the same text.
    dedup_id: str = ""
    # The devices that the message names. Empty when it names none.
    computer_id: str = ""
    phone_id: str = ""

    @property
    def is_encrypted(self) -> bool:
        """Return whether the devices encrypted the body."""
        return self.kind == _SESSION_MESSAGE

    @property
    def is_pairing(self) -> bool:
        """Return whether a phone that is not paired can send or get it."""
        return self.kind.startswith("pair.")


def _keyed_hash(label: str, value: str) -> str:
    """Name a value in Redis with a hash under the vault key. The same value always has the same name.

    A plain hash would let someone with a copy of the cache check a guess of
    the value.

    Args:
        label: What the value is, so that two kinds never share a name.
        value: The value.

    Returns:
        The name. With no vault key it is a plain hash, and then
        :class:`RedisStore` refuses to store a readable message.
    """
    key = settings.byok_vault_key
    data = f"skynet-relay-{label}-v1:{value}".encode()
    if key is None:
        return hashlib.sha256(data).hexdigest()
    return hmac.new(key.get_secret_value().encode(), data, hashlib.sha256).hexdigest()


def _text_id(text: str) -> str:
    """Name a readable message for the check of repeats."""
    return _keyed_hash("message", text)


def read_message(text: str, *, from_phone: bool) -> WireMessage:
    """Read one message as the other device does, and keep only its kind and header.

    A message has exactly the fields of the contract, and the body of a session
    message is encrypted, so no other readable text can pass next to it.

    Args:
        text: The JSON text of the device.
        from_phone: Whether a phone sent it.

    Returns:
        The message.

    Raises:
        DomainError: 400 ``remote.invalid_message``, or 400
            ``remote.unknown_command`` for a type that is not in the list.
    """
    try:
        kind = json.loads(text)["kind"]
        value = decode_wire(
            text,
            kind,
            (_PHONE_READERS if from_phone else _COMPUTER_READERS)[kind],
            MAX_MESSAGE_WIRE_BYTES if kind == _SESSION_MESSAGE else MAX_HANDSHAKE_WIRE_BYTES,
        )
    except (RemoteControlError, ValueError, KeyError, TypeError, RecursionError):
        raise DomainError("remote.invalid_message", status=400) from None
    # Only these messages name the devices, and a session message does it in its header.
    header = value.get("header", value)
    computer_id, phone_id = header.get("computer_id", ""), header.get("phone_id", "")
    if kind != _SESSION_MESSAGE:
        return WireMessage(text, kind, "", _text_id(text), computer_id, phone_id)
    name = header["type"]
    if name not in (COMMANDS if from_phone else _COMPUTER_MESSAGES):
        raise DomainError("remote.unknown_command", status=400)
    return WireMessage(
        text,
        kind,
        name if from_phone else "",
        f"{to_base64(header['session_id'])}:{header['counter']}",
        computer_id,
        phone_id,
    )


@dataclass(frozen=True)
class Cursor:
    """A place in a mailbox, as the SSE id."""

    epoch: str
    after: str

    def __str__(self) -> str:
        """Return the SSE id."""
        return f"{self.epoch}.{self.after}"

    @classmethod
    def read(cls, text: str) -> Cursor:
        """Read an SSE id that a device sends back.

        Args:
            text: The ``Last-Event-ID`` header.

        Returns:
            The cursor.

        Raises:
            DomainError: 410 ``remote.cursor_expired`` for text that is no id of this server.
        """
        match = re.fullmatch(r"([0-9a-f]{16})\.([0-9]{1,15}-[0-9]{1,15})", text, re.ASCII)
        if match is None:
            _refuse_cursor()
        return cls(match[1], match[2])


@dataclass(frozen=True)
class Entry:
    """One message in a mailbox. ``meta`` is what the server adds to it."""

    id: str
    meta: dict[str, Any]
    # ``None`` for a text that the server cannot decrypt any more.
    body: str | None = field(repr=False)


@dataclass(frozen=True)
class Item:
    """One message to put into a mailbox. With a ``dedup_id`` it goes in only one time."""

    meta: dict[str, Any]
    body: str = field(default="", repr=False)
    dedup_id: str = ""
    # The devices did not encrypt the body, so a store outside this process must.
    is_readable: bool = False


class Limit(NamedTuple):
    """One count in a fixed window, and what a batch adds to it. ``code`` is the refusal when the window is full."""

    code: str
    key: str
    cost: int
    most: int
    window: int


class StreamEndedError(Exception):
    """The reader of a mailbox must stop."""

    def __init__(self, code: str) -> None:
        """Keep the code for the device.

        Args:
            code: ``remote.stream_replaced`` or ``remote.stream_reset``.
        """
        super().__init__(code)
        self.code = code


def _refuse_cursor() -> NoReturn:
    """Refuse a cursor from which the mailbox cannot continue."""
    raise DomainError("remote.cursor_expired", status=410)


def _unavailable() -> DomainError:
    """Build the answer for a relay that cannot pass messages now."""
    return DomainError("remote.unavailable", status=503)


def _too_many(code: str, wait: int) -> DomainError:
    """Build the refusal of a limit.

    Args:
        code: The code of the limit.
        wait: Seconds until the sender can try again.

    Returns:
        The 429, with the seconds in the error and in the standard header.
    """
    error = DomainError(code, status=429, params={"retry_after": wait})
    error.headers = {"Retry-After": str(wait)}
    return error


def _box(*parts: str) -> str:
    """Name a mailbox, counter or mark. The hash keeps the email of the account out of the names of the keys."""
    return _keyed_hash("box", "\0".join(parts))


def computer_box(username: str, computer: str) -> str:
    """Name the mailbox that a computer reads."""
    return _box("computer", username, computer)


def phone_box(username: str, computer: str, link_id: str) -> str:
    """Name the mailbox that a paired phone reads for one computer."""
    return _box("phone", username, computer, link_id)


def pairing_box(link_id: str) -> str:
    """Name the mailbox that a phone reads while it pairs."""
    return _box("pairing", link_id)


def _sender(link_id: str | None) -> str:
    """Name a phone in the mailbox of a computer.

    Args:
        link_id: The link of a paired phone, or ``None`` for each phone that only pairs.

    Returns:
        The sender.
    """
    return link_id or "pairing"


def _share(sender: str) -> tuple[int, int]:
    """Return the most bytes and messages of one sender in a mailbox."""
    return (PHONE_SHARE_BYTES, PHONE_SHARE_MESSAGES) if sender else (MAX_MAILBOX_BYTES, MAX_MAILBOX_MESSAGES)


Presence = Literal["open", "closed", "gone"]


class RelayStore(Protocol):
    """Where the messages wait. All functions raise 503 ``remote.unavailable`` when it does not answer."""

    async def attach(self, box: str, reader: str, cursor: Cursor | None, ttl: int) -> Cursor:
        """Make ``reader`` the one reader of a mailbox. The newest reader wins.

        Args:
            box: The mailbox.
            reader: Random id of the stream.
            cursor: Where to continue, or ``None`` to delete all that waits and start new.
            ttl: Seconds after which the mailbox ends when nobody uses it.

        Returns:
            The place to read from.

        Raises:
            DomainError: 410 ``remote.cursor_expired`` when messages after the cursor are gone.
        """
        ...

    async def read(self, box: str, reader: str, after: str, ttl: int | None) -> list[Entry]:
        """Return the next messages, or nothing after about a second.

        Args:
            box: The mailbox.
            reader: The id that attached.
            after: The id of the last message that this reader sent on.
            ttl: The new life of the mailbox, or ``None`` when reading does not extend it.

        Returns:
            The messages in order.

        Raises:
            StreamEndedError: Another reader took the mailbox, or its data is gone.
        """
        ...

    async def put(self, box: str, items: Sequence[Item], *, need_reader: bool, sender: str = "") -> list[bool]:
        """Add all messages in one step, or none.

        Args:
            box: The mailbox.
            items: The messages in order.
            need_reader: Refuse when no reader is attached now. Else a mailbox
                whose reader can still come back is enough.
            sender: The phone, for the mailbox of a computer. Each sender has its
                own share, so the messages of one phone never refuse another one.

        Returns:
            For each message, True when it is new and False for a repeat.

        Raises:
            DomainError: 409 ``remote.offline`` or 429 ``remote.queue_full``.
        """
        ...

    async def touch(self, box: str, ttl: int) -> None:
        """Extend the life of a mailbox that exists."""
        ...

    async def detach(self, box: str, reader: str) -> None:
        """Say that a stream closed. A newer reader keeps the mailbox."""
        ...

    async def presence(self, boxes: Sequence[str]) -> list[Presence]:
        """Tell about each mailbox if its reader is there.

        Args:
            boxes: The mailboxes.

        Returns:
            ``open`` while a stream reads it, ``closed`` while the reader can
            still come back, and ``gone`` when the mailbox ended.
        """
        ...

    async def take(self, limits: Sequence[Limit]) -> tuple[str, int] | None:
        """Count against all limits in one step, or against none.

        Args:
            limits: The limits of one batch.

        Returns:
            ``None`` when all allow it. Else the code of the first limit that
            refuses, and the seconds until its window ends.
        """
        ...

    async def mark(self, keys: Sequence[str], ttl: int) -> list[bool]:
        """Set a mark on each key for ``ttl`` seconds.

        Args:
            keys: The marks.
            ttl: Their life.

        Returns:
            For each key, True when it had no mark.
        """
        ...

    async def remember(self, key: str, value: str, ttl: int, *, name: str = "", only_new: bool = False) -> bool:
        """Store a small value for ``ttl`` seconds. A store outside this process encrypts it.

        Args:
            key: Where to store it.
            value: The value.
            ttl: Its life.
            name: Names this value, so that :meth:`forget` never deletes a newer one.
            only_new: Keep a value that is there already. This is one step for all API copies.

        Returns:
            True when it stored the value.
        """
        ...

    async def recall(self, key: str) -> str | None:
        """Return a small value, or ``None`` when it is gone."""
        ...

    async def forget(self, key: str, name: str) -> None:
        """Delete a small value in one step, only when it still has this name."""
        ...


# Each script is one atomic step for all API copies. The time is the time of Redis, so the copies share one clock.
# Hash of a mailbox: ``epoch``, ``reader``, ``open`` (1 while a reader is attached), ``last`` (newest id), ``pos`` (last
# id that the reader sent on), ``gone`` (newest id that was deleted), ``swept`` (time of the last clean-up), ``beat`` (time
# of the last read), and for each
# sender ``b:<sender>`` and ``n:<sender>`` (its bytes and messages in the stream).
_LUA_COMMON = f"""
local H, S, D = KEYS[1], KEYS[2], KEYS[3]
local LIFE = {MESSAGE_SECONDS * 1000}
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local function parts(id)
  local ms, seq = string.match(id, '(%d+)-(%d+)')
  return tonumber(ms), tonumber(seq)
end
local function newer(x, y)
  local a, b = parts(x)
  local c, d = parts(y)
  return a > c or (a == c and b > d)
end
local function gone()
  if redis.call('EXISTS', S) == 0 then return redis.call('HGET', H, 'last') end
  return redis.call('HGET', H, 'gone')
end
-- Deletes what is too old, and what the reader already sent on when the sender needs the space. Tells if it fits.
local function sweep(sender, size, count, cap, most)
  local deleted = gone()
  if redis.call('EXISTS', S) == 0 then
    for _, name in ipairs(redis.call('HKEYS', H)) do
      if string.match(name, '^[bn]:') then redis.call('HDEL', H, name) end
    end
  end
  local pos, full = redis.call('HGET', H, 'pos'), nil
  while true do
    full = tonumber(redis.call('HGET', H, 'b:' .. sender) or 0) + size > cap
      or tonumber(redis.call('HGET', H, 'n:' .. sender) or 0) + count > most
    local first = redis.call('XRANGE', S, '-', '+', 'COUNT', 1)[1]
    if not first or (parts(first[1]) >= now - LIFE and (not full or newer(first[1], pos))) then break end
    redis.call('XDEL', S, first[1])
    deleted = first[1]
    redis.call('HINCRBY', H, 'b:' .. first[2][6], -#first[2][2] - #first[2][4])
    redis.call('HINCRBY', H, 'n:' .. first[2][6], -1)
  end
  redis.call('HSET', H, 'gone', deleted, 'swept', now)
  return not full
end
"""
_LUA_ATTACH = """
local reader, epoch, after, fresh, ttl = ARGV[1], ARGV[2], ARGV[3], ARGV[4], ARGV[5]
if epoch ~= '' then
  if redis.call('HGET', H, 'epoch') ~= epoch then return 0 end
  if newer(gone(), after) or newer(after, redis.call('HGET', H, 'last')) then return 0 end
  redis.call('HSET', H, 'reader', reader, 'open', 1, 'pos', after, 'beat', now)
else
  redis.call('DEL', H, S, D)
  redis.call('HSET', H, 'epoch', fresh, 'reader', reader, 'open', 1, 'last', '0-0', 'pos', '0-0',
    'gone', '0-0', 'swept', now, 'beat', now)
end
redis.call('EXPIRE', H, ttl)
return 1
"""
_LUA_READ = f"""
local reader, after, ttl = ARGV[1], ARGV[2], ARGV[3]
local present = redis.call('HGET', H, 'reader')
if not present then return 'remote.stream_reset' end
if present ~= reader then return 'remote.stream_replaced' end
if now - redis.call('HGET', H, 'swept') > 30000 then sweep('', 0, 0, math.huge, math.huge) end
if newer(gone(), after) then return 'remote.stream_reset' end
redis.call('HSET', H, 'pos', after, 'beat', now)
if ttl ~= '' then redis.call('EXPIRE', H, ttl) end
return redis.call('XRANGE', S, '(' .. after, '+', 'COUNT', {_READ_COUNT})
"""
_LUA_PUT = """
local present = redis.call('HGET', H, 'open')
if not present or (ARGV[1] == '1' and present ~= '1') then return 'offline' end
redis.call('ZREMRANGEBYSCORE', D, '-inf', now - LIFE)
local sender, cap, most = ARGV[2], tonumber(ARGV[3]), tonumber(ARGV[4])
local answer, fresh, seen, size = {}, {}, {}, 0
for i = 5, #ARGV, 3 do
  local id = ARGV[i]
  if id ~= '' and (seen[id] or redis.call('ZSCORE', D, id)) then
    answer[#answer + 1] = 0
  else
    seen[id], fresh[#fresh + 1], answer[#answer + 1] = true, i, 1
    size = size + #ARGV[i + 1] + #ARGV[i + 2]
  end
end
if #fresh == 0 then return answer end
if not sweep(sender, size, #fresh, cap, most) then return 'full' end
local last = redis.call('HGET', H, 'last')
for _, i in ipairs(fresh) do
  local ms, seq = parts(last)
  if now > ms then ms, seq = now, 0 else seq = seq + 1 end
  last = string.format('%.0f-%.0f', ms, seq)
  redis.call('XADD', S, last, 'm', ARGV[i + 1], 'b', ARGV[i + 2], 'f', sender)
  if ARGV[i] ~= '' then redis.call('ZADD', D, now, ARGV[i]) end
end
redis.call('HSET', H, 'last', last)
redis.call('HINCRBY', H, 'b:' .. sender, size)
redis.call('HINCRBY', H, 'n:' .. sender, #fresh)
redis.call('PEXPIRE', S, LIFE)
redis.call('PEXPIRE', D, LIFE)
return answer
"""
_LUA_DETACH = """
if redis.call('HGET', KEYS[1], 'reader') == ARGV[1] then redis.call('HSET', KEYS[1], 'open', 0) end
"""
_LUA_PRESENCE = """
local t = redis.call('TIME')
local answer = {}
for i, key in ipairs(KEYS) do
  local state = redis.call('HMGET', key, 'open', 'beat')
  if not state[1] then
    answer[i] = 'gone'
  elseif state[1] == '1' and t[1] * 1000 + math.floor(t[2] / 1000) - state[2] <= ARGV[1] * 1000 then
    answer[i] = 'open'
  else
    answer[i] = 'closed'
  end
end
return answer
"""
_LUA_FORGET = """
local value = redis.call('GET', KEYS[1])
if value and string.sub(value, 1, #ARGV[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end
"""
_LUA_TAKE = """
for i, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or 0) + ARGV[3 * i - 2] > tonumber(ARGV[3 * i - 1]) then
    return {i, redis.call('TTL', key)}
  end
end
for i, key in ipairs(KEYS) do
  redis.call('INCRBY', key, ARGV[3 * i - 2])
  if redis.call('TTL', key) < 0 then redis.call('EXPIRE', key, ARGV[3 * i]) end
end
return {0, 0}
"""


class RedisStore:
    """The store of the hosted server. All API copies share it."""

    def __init__(self, url: str) -> None:
        """Make a client of its own: the client of the rate limits is synchronous and gives up too early.

        Args:
            url: Redis connection URL. The client connects at the first call.
        """
        # A blocked read holds one connection for a second, so the timeout must be longer.
        self._redis = Redis.from_url(url, socket_connect_timeout=1, socket_timeout=3, decode_responses=True)
        self._attach = self._redis.register_script(_LUA_COMMON + _LUA_ATTACH)
        self._read = self._redis.register_script(_LUA_COMMON + _LUA_READ)
        self._put = self._redis.register_script(_LUA_COMMON + _LUA_PUT)
        self._detach = self._redis.register_script(_LUA_DETACH)
        self._take = self._redis.register_script(_LUA_TAKE)
        self._forget = self._redis.register_script(_LUA_FORGET)
        self._presence = self._redis.register_script(_LUA_PRESENCE)
        self._log_again_at = 0.0

    @staticmethod
    def _keys(box: str) -> list[str]:
        """Return the hash, stream and repeat list of a mailbox."""
        name = f"{_KEY_PREFIX}{{{box}}}"
        return [name, f"{name}:messages", f"{name}:seen"]

    async def _run(self, call: Awaitable[Any]) -> Any:
        """Wait for Redis, and hide its error text, which can repeat a message.

        Args:
            call: The Redis call.

        Returns:
            Its answer.

        Raises:
            DomainError: 503 ``remote.unavailable``.
        """
        try:
            return await call
        except (RedisError, OSError) as error:
            # Each open stream tries again and again, so one line in 10 seconds is enough.
            if time.monotonic() >= self._log_again_at:
                self._log_again_at = time.monotonic() + 10
                logger.warning("Phone control relay: Redis call failed (%s)", type(error).__name__)
        raise _unavailable()

    @staticmethod
    def _encrypt(text: str) -> str:
        """Encrypt a readable text with the cipher of the stored secrets.

        Args:
            text: The text.

        Returns:
            The encrypted text.

        Raises:
            DomainError: 503 ``remote.unavailable`` when the server has no usable key.
        """
        try:
            return vault_cipher().encrypt(text.encode()).decode()
        except (DomainError, ValueError) as error:
            logger.warning("Phone control relay: no usable vault key, so no phone can pair (%s)", type(error).__name__)
        raise _unavailable()

    @staticmethod
    def _decrypt(text: str) -> str | None:
        """Decrypt a text of :meth:`_encrypt`, or return ``None`` when the key does not fit."""
        try:
            return vault_cipher().decrypt(text.encode()).decode()
        except (InvalidToken, DomainError, ValueError) as error:
            logger.warning("Phone control relay: dropped a text that does not decrypt (%s)", type(error).__name__)
        return None

    async def attach(self, box: str, reader: str, cursor: Cursor | None, ttl: int) -> Cursor:
        """See :meth:`RelayStore.attach`."""
        fresh = Cursor(secrets.token_hex(8), "0-0")
        epoch, after = (cursor.epoch, cursor.after) if cursor else ("", "")
        if not await self._run(self._attach(keys=self._keys(box), args=[reader, epoch, after, fresh.epoch, ttl])):
            _refuse_cursor()
        return cursor or fresh

    async def read(self, box: str, reader: str, after: str, ttl: int | None) -> list[Entry]:
        """See :meth:`RelayStore.read`."""
        keys = self._keys(box)
        for wait in (True, False):
            answer = await self._run(self._read(keys=keys, args=[reader, after, ttl or ""]))
            if isinstance(answer, str):
                raise StreamEndedError(answer)
            if answer or not wait:
                entries = []
                for id_, fields in answer:
                    meta, body = json.loads(fields[1]), fields[3]
                    is_sealed = meta.pop(_SEALED, False)
                    entries.append(Entry(id_, meta, self._decrypt(body) if is_sealed else body))
                return entries
            # Only wakes this reader. The script reads again, so an old reader never gets a message.
            await self._run(self._redis.xread({keys[1]: after}, count=1, block=int(_READ_WAIT_SECONDS * 1000)))
        return []

    async def put(self, box: str, items: Sequence[Item], *, need_reader: bool, sender: str = "") -> list[bool]:
        """See :meth:`RelayStore.put`."""
        args: list[Any] = [int(need_reader), sender, *_share(sender)]
        for item in items:
            is_readable = item.is_readable
            meta = {**item.meta, _SEALED: True} if is_readable else item.meta
            body = self._encrypt(item.body) if is_readable else item.body
            args += (item.dedup_id, json.dumps(meta), body)
        answer = await self._run(self._put(keys=self._keys(box), args=args))
        if answer == "offline":
            raise DomainError("remote.offline", status=409)
        if answer == "full":
            raise _too_many("remote.queue_full", FULL_RETRY_SECONDS)
        return [bool(new) for new in answer]

    async def touch(self, box: str, ttl: int) -> None:
        """See :meth:`RelayStore.touch`."""
        await self._run(self._redis.expire(self._keys(box)[0], ttl))

    async def detach(self, box: str, reader: str) -> None:
        """See :meth:`RelayStore.detach`."""
        await self._run(self._detach(keys=self._keys(box)[:1], args=[reader]))

    async def presence(self, boxes: Sequence[str]) -> list[Presence]:
        """See :meth:`RelayStore.presence`."""
        if not boxes:
            return []
        return await self._run(self._presence(keys=[self._keys(box)[0] for box in boxes], args=[BEAT_LIMIT_SECONDS]))

    async def take(self, limits: Sequence[Limit]) -> tuple[str, int] | None:
        """See :meth:`RelayStore.take`."""
        keys = [f"{_KEY_PREFIX}{limit.key}:count" for limit in limits]
        args = [value for limit in limits for value in (limit.cost, limit.most, limit.window)]
        refused, ttl = await self._run(self._take(keys=keys, args=args))
        if not refused:
            return None
        limit = limits[refused - 1]
        return limit.code, ttl if ttl > 0 else limit.window

    async def mark(self, keys: Sequence[str], ttl: int) -> list[bool]:
        """See :meth:`RelayStore.mark`."""
        pipe = self._redis.pipeline()
        for key in keys:
            pipe.set(f"{_KEY_PREFIX}{key}:mark", 1, nx=True, ex=ttl)
        return [bool(new) for new in await self._run(pipe.execute())]

    async def remember(self, key: str, value: str, ttl: int, *, name: str = "", only_new: bool = False) -> bool:
        """See :meth:`RelayStore.remember`."""
        stored = self._tag(name) + self._encrypt(value)
        return bool(await self._run(self._redis.set(f"{_KEY_PREFIX}{key}", stored, ex=ttl, nx=only_new)))

    async def recall(self, key: str) -> str | None:
        """See :meth:`RelayStore.recall`."""
        value = await self._run(self._redis.get(f"{_KEY_PREFIX}{key}"))
        return None if value is None else self._decrypt(value.partition(":")[2])

    @staticmethod
    def _tag(name: str) -> str:
        """Return the readable start of a stored value: a keyed hash of its name, for a comparison inside Redis."""
        return _keyed_hash("name", name) + ":"

    async def forget(self, key: str, name: str) -> None:
        """See :meth:`RelayStore.forget`."""
        await self._run(self._forget(keys=[f"{_KEY_PREFIX}{key}"], args=[self._tag(name)]))


def _order(entry_id: str) -> tuple[int, int]:
    """Return the two numbers of a stream id, to compare it."""
    ms, _, sequence = entry_id.partition("-")
    return int(ms), int(sequence)


@dataclass
class _MemoryBox:
    """One mailbox in memory. The fields are those of the Redis hash."""

    epoch: str
    reader: str
    ends: float
    beat: float
    open: bool = True
    last: str = "0-0"
    pos: str = "0-0"
    gone: str = "0-0"
    # Each message with its sender and size.
    entries: deque[tuple[Entry, str, int]] = field(default_factory=deque)
    seen: dict[str, float] = field(default_factory=dict)

    def sweep(self, now: float, sender: str = "", sizes: Sequence[int] = ()) -> bool:
        """Delete what is too old, and what was sent on when the sender needs the space.

        Args:
            now: Present time in seconds.
            sender: Who sends new messages.
            sizes: The bytes of each new message.

        Returns:
            Whether they fit.
        """
        oldest = (now - MESSAGE_SECONDS) * 1000
        cap, most = _share(sender)
        while True:
            own = [size for _, name, size in self.entries if name == sender]
            full = bool(sizes) and (sum(own) + sum(sizes) > cap or len(own) + len(sizes) > most)
            if not self.entries:
                return not full
            first = _order(self.entries[0][0].id)
            if first[0] >= oldest and (not full or first > _order(self.pos)):
                return not full
            self.gone = self.entries.popleft()[0].id


class MemoryStore:
    """The store for local mode and tests. It works in one process only."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        """Start with no mailbox.

        Args:
            clock: Gives the present time in seconds.
        """
        self._clock = clock
        self._boxes: dict[str, _MemoryBox] = {}
        self._values: dict[str, tuple[str, float]] = {}
        self._names: dict[str, str] = {}

    def _find(self, box: str) -> _MemoryBox | None:
        """Return a mailbox that did not end."""
        found = self._boxes.get(box)
        if found is not None and found.ends <= self._clock():
            del self._boxes[box]
            return None
        return found

    async def attach(self, box: str, reader: str, cursor: Cursor | None, ttl: int) -> Cursor:
        """See :meth:`RelayStore.attach`."""
        now = self._clock()
        if cursor is None:
            # The one place that adds a mailbox, so it also drops the ended ones.
            self._boxes = {name: value for name, value in self._boxes.items() if value.ends > now}
            self._boxes[box] = _MemoryBox(secrets.token_hex(8), reader, now + ttl, now)
            return Cursor(self._boxes[box].epoch, "0-0")
        found = self._find(box)
        if (
            found is None
            or found.epoch != cursor.epoch
            or not _order(found.gone) <= _order(cursor.after) <= _order(found.last)
        ):
            _refuse_cursor()
        found.reader, found.open, found.pos, found.ends, found.beat = reader, True, cursor.after, now + ttl, now
        return cursor

    async def read(self, box: str, reader: str, after: str, ttl: int | None) -> list[Entry]:
        """See :meth:`RelayStore.read`."""
        for _ in range(int(_READ_WAIT_SECONDS / 0.02)):
            found = self._find(box)
            if found is None:
                raise StreamEndedError("remote.stream_reset")
            if found.reader != reader:
                raise StreamEndedError("remote.stream_replaced")
            found.sweep(self._clock())
            if _order(found.gone) > _order(after):
                raise StreamEndedError("remote.stream_reset")
            found.pos, found.beat = after, self._clock()
            if ttl is not None:
                found.ends = self._clock() + ttl
            entries = [entry for entry, _, _ in found.entries if _order(entry.id) > _order(after)]
            if entries:
                return entries[:_READ_COUNT]
            await asyncio.sleep(0.02)
        return []

    async def put(self, box: str, items: Sequence[Item], *, need_reader: bool, sender: str = "") -> list[bool]:
        """See :meth:`RelayStore.put`."""
        found, now = self._find(box), self._clock()
        if found is None or (need_reader and not found.open):
            raise DomainError("remote.offline", status=409)
        found.seen = {name: at for name, at in found.seen.items() if at > now - MESSAGE_SECONDS}
        answer: list[bool] = []
        fresh: list[Item] = []
        for item in items:
            is_new = not item.dedup_id or (
                item.dedup_id not in found.seen and item.dedup_id not in {other.dedup_id for other in fresh}
            )
            answer.append(is_new)
            if is_new:
                fresh.append(item)
        sizes = [len(json.dumps(item.meta)) + len(item.body.encode()) for item in fresh]
        if fresh and not found.sweep(now, sender, sizes):
            raise _too_many("remote.queue_full", FULL_RETRY_SECONDS)
        for item, size in zip(fresh, sizes, strict=True):
            ms, sequence = _order(found.last)
            present = int(now * 1000)
            found.last = f"{present}-0" if present > ms else f"{ms}-{sequence + 1}"
            found.entries.append((Entry(found.last, dict(item.meta), item.body), sender, size))
            if item.dedup_id:
                found.seen[item.dedup_id] = now
        return answer

    async def touch(self, box: str, ttl: int) -> None:
        """See :meth:`RelayStore.touch`."""
        if (found := self._find(box)) is not None:
            found.ends = self._clock() + ttl

    async def detach(self, box: str, reader: str) -> None:
        """See :meth:`RelayStore.detach`."""
        if (found := self._find(box)) is not None and found.reader == reader:
            found.open = False

    async def presence(self, boxes: Sequence[str]) -> list[Presence]:
        """See :meth:`RelayStore.presence`."""
        answer: list[Presence] = []
        for box in boxes:
            found = self._find(box)
            if found is None:
                answer.append("gone")
            else:
                is_read = found.open and self._clock() - found.beat <= BEAT_LIMIT_SECONDS
                answer.append("open" if is_read else "closed")
        return answer

    async def take(self, limits: Sequence[Limit]) -> tuple[str, int] | None:
        """See :meth:`RelayStore.take`."""
        now = self._clock()
        counts: dict[str, tuple[str, float]] = {}
        for limit in limits:
            key = f"{limit.key}:count"
            count, ends = self._values.get(key, ("0", 0.0))
            if ends <= now:
                count, ends = "0", now + limit.window
            if int(count) + limit.cost > limit.most:
                return limit.code, max(int(ends - now), 1)
            counts[key] = (str(int(count) + limit.cost), ends)
        self._values |= counts
        return None

    async def mark(self, keys: Sequence[str], ttl: int) -> list[bool]:
        """See :meth:`RelayStore.mark`."""
        answer = []
        for key in keys:
            answer.append(await self.recall(f"{key}:mark") is None)
            if answer[-1]:
                await self.remember(f"{key}:mark", "1", ttl)
        return answer

    async def remember(self, key: str, value: str, ttl: int, *, name: str = "", only_new: bool = False) -> bool:
        """See :meth:`RelayStore.remember`."""
        if only_new and await self.recall(key) is not None:
            return False
        now = self._clock()
        self._values = {name: held for name, held in self._values.items() if held[1] > now}
        self._names = {held: other for held, other in self._names.items() if held in self._values}
        self._values[key], self._names[key] = (value, now + ttl), name
        return True

    async def recall(self, key: str) -> str | None:
        """See :meth:`RelayStore.recall`."""
        value, ends = self._values.get(key, ("", 0.0))
        return value if ends > self._clock() else None

    async def forget(self, key: str, name: str) -> None:
        """See :meth:`RelayStore.forget`."""
        if self._names.get(key) == name:
            self._values.pop(key, None)


def build_store() -> RelayStore | None:
    """Choose the store of this process.

    Returns:
        Redis when it is set, memory in local mode, and ``None`` on a hosted
        server with no Redis: two API copies would not see each other.
    """
    if settings.redis_url:
        return RedisStore(settings.redis_url)
    return MemoryStore() if settings.local_mode else None


# Each database function below runs in a thread with a session of its own.


@dataclass(frozen=True)
class Phone:
    """One paired phone. ``pairing_id`` is the row, and ``phone_id`` is the id that both devices make from its keys."""

    link_id: str
    pairing_id: str
    phone_id: str

    def names(self) -> dict[str, str]:
        """Return the ids in the form of the stream."""
        return {"phone_id": self.phone_id, "pairing_id": self.pairing_id}


@dataclass(frozen=True)
class ComputerAccess:
    """The phones of a computer that may use the relay now."""

    # By the link of the phone.
    paired: dict[str, Phone]
    # Each phone that the computer must still delete.
    removed: tuple[Phone, ...]


@dataclass(frozen=True)
class StreamKey:
    """What an open stream belongs to. ``computer`` is empty for a phone that pairs."""

    is_phone: bool
    username: str
    link_id: str
    computer: str = ""


Access = ComputerAccess | Phone | None


def _computer_approved() -> ColumnElement[bool]:
    """Build the clause for a computer whose link still has the ``remote`` scope, which only a person gives."""
    return (
        exists()
        .where(
            DesktopLinkModel.id == RemoteComputerModel.link_id,
            (literal(" ") + DesktopLinkModel.scopes + " ").contains(f" {REMOTE_SCOPE} "),
        )
        .correlate(RemoteComputerModel)
    )


def check_streams(session: Session, keys: Collection[StreamKey]) -> dict[StreamKey, Access | DomainError]:
    """Read who may use the relay now, for any number of streams with at most three queries.

    A ``POST`` uses it for its one caller, so there is one rule for both.

    Args:
        session: Open session.
        keys: The streams.

    Returns:
        For a computer its phones, for a paired phone its names, for a phone
        that only pairs ``None``, and for each refused one the error:

        * computer: 404 ``remote.computer_not_found``, 401
          ``desktop.link_revoked``, 403 ``desktop.scope_missing`` when no
          person allows phone control there any more, or 409
          ``remote.phone_control_off``;
        * phone: 404 ``remote.computer_not_found``, also for the computer of
          another account; 401 ``desktop.link_revoked``; 409
          ``remote.phone_control_off``; 409 ``remote.computer_signed_out``; 403
          ``remote.not_paired``.
    """
    now = datetime.now(UTC)
    wanted = {key.computer for key in keys if key.computer}
    computers = {
        (row.username, row.id): row
        for row in (
            session.execute(
                select(
                    RemoteComputerModel.username,
                    RemoteComputerModel.id,
                    RemoteComputerModel.link_id,
                    RemoteComputerModel.enabled,
                    _computer_linked(now).label("linked"),
                    _computer_approved().label("approved"),
                ).where(RemoteComputerModel.id.in_(wanted))
            )
            if wanted
            else ()
        )
    }
    phones: dict[tuple[str, str], list[tuple[Phone, bool]]] = {}
    if wanted:
        for row in session.execute(
            select(
                RemotePhoneModel.username,
                RemotePhoneModel.computer_id,
                RemotePhoneModel.link_id,
                RemotePhoneModel.id,
                RemotePhoneModel.phone_id,
                pairing_ended(now).label("ended"),
            )
            .where(RemotePhoneModel.computer_id.in_(wanted), RemotePhoneModel.removal_confirmed_at.is_(None))
            .order_by(RemotePhoneModel.created_at, RemotePhoneModel.id)
        ):
            phone = Phone(row.link_id, row.id, row.phone_id)
            phones.setdefault((row.username, row.computer_id), []).append((phone, bool(row.ended)))
    links = {key.link_id for key in keys if key.is_phone}
    signed_in: set[tuple[str, str]] = set()
    if links:
        signed_in = {
            (row.username, row.id)
            for row in session.execute(
                select(DesktopLinkModel.username, DesktopLinkModel.id).where(
                    DesktopLinkModel.id.in_(links), *_live_link(now, phone=True)
                )
            )
        }

    def read(key: StreamKey) -> Access:
        """Apply the rules to one stream."""
        own = phones.get((key.username, key.computer), [])
        computer = computers.get((key.username, key.computer))
        if key.computer and (computer is None or (not key.is_phone and computer.link_id != key.link_id)):
            raise DomainError("remote.computer_not_found", status=404)
        if key.is_phone and (key.username, key.link_id) not in signed_in:
            raise DomainError("desktop.link_revoked", status=401)
        if computer is None:
            return None
        if not key.is_phone and not computer.linked:
            raise DomainError("desktop.link_revoked", status=401)
        if not key.is_phone and not computer.approved:
            raise DomainError("desktop.scope_missing", status=403, scope=REMOTE_SCOPE)
        if not computer.enabled:
            raise DomainError("remote.phone_control_off", status=409)
        if not computer.linked or not computer.approved:
            raise DomainError("remote.computer_signed_out", status=409)
        if not key.is_phone:
            return ComputerAccess(
                paired={phone.link_id: phone for phone, ended in own if not ended},
                removed=tuple(phone for phone, ended in own if ended),
            )
        for phone, ended in own:
            if phone.link_id == key.link_id and not ended:
                return phone
        raise DomainError("remote.not_paired", status=403)

    answers: dict[StreamKey, Access | DomainError] = {}
    for key in keys:
        try:
            answers[key] = read(key)
        except DomainError as refusal:
            answers[key] = refusal
    return answers


def stream_access(session: Session, key: StreamKey) -> Any:
    """Check one caller.

    Args:
        session: Open session.
        key: The caller.

    Returns:
        What :func:`check_streams` found.

    Raises:
        DomainError: The refusal of :func:`check_streams`.
    """
    answer = check_streams(session, [key])[key]
    if isinstance(answer, DomainError):
        raise answer
    return answer


def computer_access(session: Session, username: str, computer: str, link_id: str) -> ComputerAccess:
    """Check a call of a computer, and store that the server saw it.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id from the path.
        link_id: The desktop link of the caller.

    Returns:
        Its phones.
    """
    access = stream_access(session, StreamKey(False, username, link_id, computer))
    now = datetime.now(UTC)
    session.execute(
        update(RemoteComputerModel)
        .where(
            RemoteComputerModel.username == username,
            RemoteComputerModel.id == computer,
            RemoteComputerModel.last_seen_at < now - LAST_SEEN_STEP,
        )
        .values(last_seen_at=now),
        execution_options={"synchronize_session": False},
    )
    session.commit()
    return access


def phone_access(session: Session, username: str, computer: str, link_id: str) -> Phone | None:
    """Check a ``POST`` of a phone.

    Args:
        session: Open session.
        username: The account of the phone.
        computer: The computer id from the path.
        link_id: The link of the phone session.

    Returns:
        The paired phone, or ``None`` for a phone that is not paired: it can only pair.
    """
    try:
        return stream_access(session, StreamKey(True, username, link_id, computer))
    except DomainError as refusal:
        if refusal.code == "remote.not_paired":
            return None
        raise


def _present_pairing(session: Session, username: str, computer: str, link_id: str) -> Phone | None:
    """Return the pairing of a phone, also when its computer is off or signed out.

    Args:
        session: Open session.
        username: The account of the phone.
        computer: The computer id.
        link_id: The link of the phone session.

    Returns:
        The paired phone, or ``None``.
    """
    row = session.execute(
        select(RemotePhoneModel.id, RemotePhoneModel.phone_id).where(
            RemotePhoneModel.username == username,
            RemotePhoneModel.computer_id == computer,
            RemotePhoneModel.link_id == link_id,
            ~pairing_ended(datetime.now(UTC)),
        )
    ).one_or_none()
    return None if row is None else Phone(link_id, row.id, row.phone_id)


def pairing_links(session: Session, username: str) -> set[str]:
    """List the phone links of an account that can sign in now.

    Args:
        session: Open session.
        username: The account.

    Returns:
        The link ids.
    """
    return set(
        session.scalars(
            select(DesktopLinkModel.id).where(
                DesktopLinkModel.username == username, *_live_link(datetime.now(UTC), phone=True)
            )
        )
    )


def _open_computers(session: Session, username: str) -> list[str]:
    """List the computers of an account that a phone can pair with now."""
    return list(
        session.scalars(
            select(RemoteComputerModel.id).where(
                RemoteComputerModel.username == username,
                RemoteComputerModel.enabled.is_(True),
                _computer_linked(datetime.now(UTC)),
                _computer_approved(),
            )
        )
    )


# A silent database can block these threads, but never the threads of other requests. One check runs at a time, so the
# other threads only replace ones that still wait for a dead connection.
_CHECKS = ThreadPoolExecutor(max_workers=16, thread_name_prefix="relay-check")
_STREAMS: set[RelayStream] = set()
# Set by the stop signal. The process can live for a while after it, and a new stream would hold it.
_STOPPING = threading.Event()
# The event loop keeps only weak references to its tasks.
_LEAVING: set[asyncio.Task[None]] = set()


def close_streams() -> None:
    """End each open stream when the process gets a stop signal, so that the server can stop.

    The devices connect again to another copy and continue from their last id.
    This copy opens no stream any more. Safe in a signal handler.
    """
    _STOPPING.set()
    for stream in tuple(_STREAMS):
        stream.stop()


class StreamChecks:
    """The database checks of all open streams of one app.

    One batched check runs for all streams, and the next one starts 3 seconds
    after its start. So the load does not grow with the number of streams, and
    no stream waits behind another one. Each check has a real 5 seconds from its
    own start, also for a new try after an error.

    The bound, from the commit of a revoke to the end of the stream: 3 seconds
    plus the time of one check. This is less than 5 seconds while the database
    answers a check in less than 2 seconds. When the database is silent, every
    stream ends 5 seconds after the start of the check, which is at most 8
    seconds after the last good check started.
    """

    def __init__(self, job_store: Any) -> None:
        """Start with no stream.

        Args:
            job_store: Job-store instance whose ORM engine has the pairings.
        """
        self._job_store = job_store
        self._streams: set[RelayStream] = set()
        self._task: asyncio.Task[None] | None = None

    def add(self, stream: RelayStream) -> None:
        """Check a stream from now on. Its caller made the first check."""
        self._streams.add(stream)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    def discard(self, stream: RelayStream) -> None:
        """Forget a stream that ended."""
        self._streams.discard(stream)

    async def check(self, streams: Collection[RelayStream]) -> None:
        """Read the state of some streams and give each one its answer.

        An error gets a new try. When no good answer comes for 5 seconds, the
        streams get 503 ``remote.unavailable``.

        Args:
            streams: The open streams.
        """
        started, answers = await self._ask({stream.key for stream in streams})
        for stream in streams:
            stream.checked(started, _unavailable() if answers is None else answers[stream.key])

    async def _ask(self, keys: Collection[StreamKey]) -> tuple[float, dict[StreamKey, Access | DomainError] | None]:
        """Run one check, with a new try after an error.

        Args:
            keys: The streams.

        Returns:
            Loop time at the start of the last try, and its answers or ``None``.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + CHECK_LIMIT_SECONDS
        while (left := deadline - loop.time()) > 0:
            started = loop.time()
            try:
                return started, await asyncio.wait_for(loop.run_in_executor(_CHECKS, self._read, keys), left)
            except TimeoutError:
                break
            except Exception as error:
                # Any fault counts as no answer: a stream must never stay open with no check.
                logger.warning("Phone control stream check failed (%s)", type(error).__name__)
                await asyncio.sleep(0.25)
        return started, None

    def _read(self, keys: Collection[StreamKey]) -> dict[StreamKey, Access | DomainError]:
        """Run one batched check in a thread."""
        with Session(self._job_store.engine) as session:
            if session.get_bind().dialect.name == "postgresql":
                # Frees the thread and the connection when a lock blocks the check.
                session.execute(text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": _CHECK_TIMEOUT})
            return check_streams(session, keys)

    async def _loop(self) -> None:
        """Check all streams until none is left."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            while self._streams:
                await asyncio.sleep(max(0.0, started + CHECK_SECONDS - loop.time()))
                started = loop.time()
                await self.check(tuple(self._streams))
        finally:
            # Fail closed if this task ends for a reason that nobody expects.
            for stream in tuple(self._streams):
                stream.checked(loop.time(), _unavailable())


class RelayStream(Response):
    """One long SSE answer to a computer or a phone.

    Its parts run side by side, so no slow part can stop another one: the
    messages, the answers of :class:`StreamChecks`, the new removals, and the
    end of the connection. The first that ends closes the stream.
    """

    media_type = "text/event-stream"

    def __init__(
        self,
        store: RelayStore,
        box: str,
        cursor: Cursor,
        *,
        reader: str,
        resumed: bool,
        reading_extends: int | None,
        checks: StreamChecks,
        key: StreamKey,
        access: Access,
    ) -> None:
        """Prepare the stream. The caller already attached the reader and made the first check.

        Args:
            store: Where the messages wait.
            box: The mailbox.
            cursor: The place to read from.
            reader: The id that attached.
            resumed: Whether the device continues an earlier stream.
            reading_extends: The life of the mailbox after each read, or ``None``.
            checks: The database checks of the app.
            key: What the stream belongs to.
            access: The answer of the first check, which the caller made.
        """
        self.status_code = 200
        self.background = None
        # An unknown length keeps the answer open. A proxy must not collect it.
        self.init_headers({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        self._store, self._box, self._cursor, self._reader = store, box, cursor, reader
        self._resumed, self._ttl, self._checks = resumed, reading_extends, checks
        self.key, self._access, self._checked_at = key, access, 0.0
        # The pairings that ended. A pairing never comes back, so no second check is necessary.
        self._ended: set[str] = set()
        self._loop = asyncio.get_running_loop()
        self._stopped, self._changed = asyncio.Event(), asyncio.Event()
        self._refusal: asyncio.Future[str] = self._loop.create_future()
        self._is_online = False
        self._sent_at = 0.0

    def stop(self) -> None:
        """End the stream from any thread."""
        self._loop.call_soon_threadsafe(self._stopped.set)

    def checked(self, started: float, answer: Access | DomainError) -> None:
        """Take the answer of a check. A refusal ends the stream.

        Two checks can run at one time. The one that started last read the
        newest state, so an older answer that comes after it changes nothing.

        Args:
            started: Loop time at the start of the check.
            answer: The new state, or the refusal.
        """
        if started < self._checked_at:
            return
        self._checked_at = started
        if isinstance(answer, DomainError):
            if not self._refusal.done():
                self._refusal.set_result(answer.code)
            return
        before, self._access = self._removed, answer
        if self._removed != before:
            self._changed.set()

    @property
    def _removed(self) -> tuple[Phone, ...]:
        """Return the phones that this computer must still delete."""
        return self._access.removed if isinstance(self._access, ComputerAccess) else ()

    def _removed_list(self) -> dict[str, Any]:
        """Return the removed phones in the form of the stream."""
        return {"removed_phones": [phone.names() for phone in self._removed]}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve the stream until one side ends it.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        tasks: list[asyncio.Task[Any]] = []
        code = None
        _STREAMS.add(self)
        if _STOPPING.is_set():
            # The signal came after the caller opened the stream, so ``close_streams`` did not see it.
            self._stopped.set()
        self._checks.add(self)
        try:
            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            # The list of removed phones comes first, so the computer knows it before each command.
            ready: dict[str, Any] = {"resumed": self._resumed}
            if isinstance(self._access, ComputerAccess):
                ready |= self._removed_list()
            elif self.key.computer:
                # No check can end the stream before its tasks run, so a silent Redis must not hold this.
                with contextlib.suppress(DomainError, TimeoutError):
                    self._is_online = await asyncio.wait_for(self._computer_presence(), 1) == "open"
                ready["computer_online"] = self._is_online
            await self._emit(send, "ready", ready, str(self._cursor))
            tasks = [
                asyncio.create_task(part)
                for part in (
                    self._messages(send),
                    self._refused(),
                    self._removals(send),
                    self._presence(send),
                    self._left(receive),
                )
            ]
            tasks.append(asyncio.create_task(self._stopped.wait()))
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            code = self._result(done)
        finally:
            _STREAMS.discard(self)
            self._checks.discard(self)
            for task in tasks:
                task.cancel()
            try:
                if code is not None:
                    await self._close(send, code)
            finally:
                # In a task of its own: a second cancel of the request must not stop it.
                leaving = asyncio.create_task(self._leave(tasks))
                _LEAVING.add(leaving)
                leaving.add_done_callback(_LEAVING.discard)
                await asyncio.shield(leaving)

    async def _close(self, send: Send, code: str) -> None:
        """Send the last frame and end the answer. Nothing before it may wait for Redis or the database.

        Args:
            send: The ASGI send channel.
            code: Why the stream ends.
        """
        # A device that reads nothing blocks this. The server then cuts the connection.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(0.5):
                await self._emit(send, "closed", {"code": code})
                await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def _leave(self, tasks: Sequence[asyncio.Task[Any]]) -> None:
        """Wait for the cancelled tasks and tell the store that nobody reads the mailbox now.

        Args:
            tasks: The parts of the stream.
        """
        waiting = set(tasks)
        while waiting:
            _, waiting = await asyncio.wait(waiting, timeout=1)
            # A Redis call that ends at the moment of the cancel can lose it, and then the task goes on.
            for task in waiting:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(DomainError, TimeoutError):
            await asyncio.wait_for(self._store.detach(self._box, self._reader), 2)

    @staticmethod
    def _result(done: set[asyncio.Task[Any]]) -> str | None:
        """Return why the stream ends.

        Args:
            done: The tasks that ended.

        Returns:
            The code for the device, or ``None`` when the device left.
        """
        for task in done:
            if (error := task.exception()) is not None:
                logger.error("Phone control stream failed (%s)", type(error).__name__)
                return "remote.unavailable"
        results = [task.result() for task in done]
        if None in results:
            return None
        # ``Event.wait`` gives True: this process stops.
        return next((result for result in results if isinstance(result, str)), "remote.server_restart")

    async def _emit(self, send: Send, event: str, data: dict[str, Any], id_: str | None = None) -> None:
        """Send one SSE event as one part, so two tasks can never mix their events.

        Args:
            send: The ASGI send channel.
            event: The event name.
            data: Its JSON. The encoder escapes each line break.
            id_: The SSE id, for a place in the mailbox.
        """
        head = f"id: {id_}\n" if id_ else ""
        text = f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"
        await send({"type": "http.response.body", "body": text.encode(), "more_body": True})
        self._sent_at = self._loop.time()

    async def _messages(self, send: Send) -> str:
        """Send the messages in order, and a heartbeat when there is nothing to send.

        Args:
            send: The ASGI send channel.

        Returns:
            The code of the end.
        """
        after = self._cursor.after
        while True:
            entries: list[Entry] = []
            try:
                entries = await self._store.read(self._box, self._reader, after, self._ttl)
            except StreamEndedError as end:
                return end.code
            except DomainError:
                # Redis can come back with its data. The database still closes a revoked stream.
                await asyncio.sleep(0.5)
            for entry in entries:
                after = entry.id
                if entry.body is None:
                    continue
                if not await self._may_pass(entry.meta.get("pairing_id")):
                    if self._refusal.done():
                        # The stream ends, and the device continues before this message.
                        return await self._refusal
                    continue
                data = dict(entry.meta)
                event = data.pop("event", "message")
                if event == "message":
                    data["text"] = entry.body
                await self._emit(send, event, data, f"{self._cursor.epoch}.{entry.id}")
            if self._loop.time() - self._sent_at >= HEARTBEAT_SECONDS:
                await send({"type": "http.response.body", "body": b": ping\n\n", "more_body": True})
                self._sent_at = self._loop.time()

    async def _refused(self) -> str:
        """Wait until a check refuses the stream.

        Returns:
            The code: the pairing or a link ended, or the database is silent.
        """
        return await self._refusal

    async def _may_pass(self, pairing_id: str | None) -> bool:
        """Tell if a waiting message of a phone may still reach the computer.

        Args:
            pairing_id: The pairing at the time of the ``POST``. A phone that pairs has none.

        Returns:
            False for a pairing that ended, also when the computer confirmed the removal already.
        """
        if pairing_id is None or not isinstance(self._access, ComputerAccess):
            return True
        if pairing_id in self._ended:
            return False
        if pairing_id not in {phone.pairing_id for phone in self._access.paired.values()}:
            # It ended, or it began after the last check.
            await self._checks.check([self])
            if self._refusal.done():
                return False
            if pairing_id not in {phone.pairing_id for phone in self._access.paired.values()}:
                self._ended.add(pairing_id)
                return False
        return True

    async def _presence(self, send: Send) -> str:
        """Tell the device when the other side leaves and comes back.

        Args:
            send: The ASGI send channel.

        Returns:
            Never.
        """
        if not self.key.computer:
            await asyncio.Event().wait()
        told: dict[str, bool] = {}
        proved_at = self._loop.time()
        while True:
            # A short time without Redis says nothing about the other side.
            with contextlib.suppress(DomainError):
                if isinstance(self._access, ComputerAccess):
                    told = await self._phones_presence(send, self._access, told)
                elif (state := await self._computer_presence()) == "gone":
                    proved_at = -OFFLINE_SECONDS
                else:
                    proved_at = self._loop.time()
                    if state == "open" and not self._is_online:
                        self._is_online = True
                        await self._emit(send, "computer_online", {})
            if self._is_online and self._loop.time() - proved_at >= OFFLINE_SECONDS:
                self._is_online = False
                await self._emit(send, "computer_offline", {"code": "remote.offline"})
            await asyncio.sleep(PRESENCE_SECONDS)

    async def _computer_presence(self) -> Presence:
        """Read if the computer of this phone is there.

        Its mailbox ends 45 seconds after its last ``POST``, so ``gone`` means
        offline. ``closed`` is only a new connection of the computer.
        """
        return (await self._store.presence([computer_box(self.key.username, self.key.computer)]))[0]

    async def _phones_presence(self, send: Send, access: ComputerAccess, told: dict[str, bool]) -> dict[str, bool]:
        """Tell the computer about each paired phone, and then about each change.

        Args:
            send: The ASGI send channel.
            access: The paired phones.
            told: What the computer knows, by pairing id.

        Returns:
            What it knows now.
        """
        phones = tuple(access.paired.values())
        states = await self._store.presence(
            [phone_box(self.key.username, self.key.computer, phone.link_id) for phone in phones]
        )
        now = {}
        for phone, state in zip(phones, states, strict=True):
            now[phone.pairing_id] = is_there = state == "open"
            if told.get(phone.pairing_id) != is_there:
                await self._emit(send, "presence", {**phone.names(), "connected": is_there})
        return now

    async def _removals(self, send: Send) -> str:
        """Send the list of removed phones to the computer after each change.

        Args:
            send: The ASGI send channel.

        Returns:
            Never.
        """
        while True:
            await self._changed.wait()
            self._changed.clear()
            await self._emit(send, "removed_phones", self._removed_list())

    @staticmethod
    async def _left(receive: Receive) -> None:
        """Wait until the device closes the connection.

        Args:
            receive: The ASGI receive channel.
        """
        while (await receive())["type"] != "http.disconnect":
            pass


class Relay:
    """The relay of one app. The router checks the credential before each call."""

    def __init__(self, job_store: Any, store: RelayStore | None = None) -> None:
        """Keep the database and the store.

        Args:
            job_store: Job-store instance whose ORM engine has the pairings.
            store: The message store; chosen from the settings at the first call when not given.
        """
        self._job_store = job_store
        self._store = store
        self._checks = StreamChecks(job_store)

    def _require_store(self) -> RelayStore:
        """Return the message store.

        Returns:
            The store.

        Raises:
            DomainError: 503 ``remote.unavailable`` on a hosted server with no Redis.
        """
        if self._store is None:
            self._store = build_store()
        if self._store is None:
            raise _unavailable()
        return self._store

    def _read(self, query: Callable[..., Any], *args: Any) -> Any:
        """Run one database function in a session that ends with it."""
        with Session(self._job_store.engine) as session:
            return query(session, *args)

    async def _open(
        self,
        box: str,
        last_event_id: str | None,
        ttl: int,
        reading_extends: int | None,
        greet: Callable[[Any], Awaitable[None]],
        key: StreamKey,
        *,
        greets_again: bool = False,
    ) -> RelayStream:
        """Check the caller and attach a new stream.

        Each new session tells the other side, so a device can start only
        ``NEW_STREAMS_PER_MINUTE`` of them for each mailbox. This is a mailbox
        for each phone link and computer, one for each phone link that pairs,
        and one for each computer. A refused open does not touch the stream
        that is open now. An open with a cursor starts no session, tells
        nobody and does not count: a good cursor continues, so a phone can
        change its network at any rate, and a wrong one gets 410.

        Args:
            box: The mailbox.
            last_event_id: The ``Last-Event-ID`` of the device, if any.
            ttl: The first life of the mailbox in seconds.
            reading_extends: The life of the mailbox after each read, or ``None``.
            greet: Runs for a new session, with what the check found.
            key: The caller.
            greets_again: Run ``greet`` also for a stream that continues.

        Returns:
            The stream.

        Raises:
            DomainError: 429 ``remote.stream_rate``, 410
                ``remote.cursor_expired``, or a refusal of :func:`check_streams`.
        """
        store = self._require_store()
        if _STOPPING.is_set():
            raise _unavailable()
        access = await run_in_threadpool(self._read, stream_access, key)
        cursor = Cursor.read(last_event_id) if last_event_id else None
        if cursor is None:
            opens = Limit("remote.stream_rate", _box("open", box), 1, NEW_STREAMS_PER_MINUTE, 60)
            if (refused := await store.take([opens])) is not None:
                raise _too_many(*refused)
        reader = secrets.token_hex(8)
        place = await store.attach(box, reader, cursor, ttl)
        try:
            if cursor is None or greets_again:
                await greet(access)
        except BaseException:
            # No stream will close this reader.
            with contextlib.suppress(DomainError):
                await store.detach(box, reader)
            raise
        return RelayStream(
            store,
            box,
            place,
            reader=reader,
            resumed=cursor is not None,
            reading_extends=reading_extends,
            checks=self._checks,
            key=key,
            access=access,
        )

    async def _tell_computer(self, box: str, phone: Phone) -> None:
        """Tell a computer that a phone opened a new stream, because the computer starts each session.

        Args:
            box: The mailbox of the computer.
            phone: The phone.
        """
        try:
            await self._require_store().put(
                box,
                [Item({"event": "phone_connected", **phone.names()})],
                need_reader=False,
                sender=_sender(phone.link_id),
            )
        except DomainError as error:
            # A computer that connects later asks for the phones itself.
            if error.code != "remote.offline":
                raise

    async def computer_stream(
        self, username: str, link_id: str, computer: str, last_event_id: str | None
    ) -> RelayStream:
        """Open the stream of a computer. A new session deletes each command that waits.

        Args:
            username: The account of the caller.
            link_id: The desktop link of the caller.
            computer: The computer id from the path.
            last_event_id: Where to continue.

        Returns:
            The SSE answer.
        """
        box = computer_box(username, computer)

        async def greet(access: ComputerAccess) -> None:
            """Name the phones that are connected already."""
            phones = tuple(access.paired.values())
            boxes = [phone_box(username, computer, phone.link_id) for phone in phones]
            for phone, state in zip(phones, await self._require_store().presence(boxes), strict=True):
                if state == "open":
                    await self._tell_computer(box, phone)

        key = StreamKey(False, username, link_id, computer)
        return await self._open(box, last_event_id, OFFLINE_SECONDS, None, greet, key)

    async def phone_stream(self, username: str, link_id: str, computer: str, last_event_id: str | None) -> RelayStream:
        """Open the stream of a paired phone for one computer.

        Args:
            username: The account of the phone.
            link_id: The link of the phone session.
            computer: The computer id from the path.
            last_event_id: Where to continue.

        Returns:
            The SSE answer.
        """

        async def greet(phone: Phone) -> None:
            """Ask the computer for a new session."""
            await self._tell_computer(computer_box(username, computer), phone)

        box = phone_box(username, computer, link_id)
        life = MESSAGE_SECONDS
        return await self._open(box, last_event_id, life, life, greet, StreamKey(True, username, link_id, computer))

    async def pairing_stream(self, username: str, link_id: str, last_event_id: str | None) -> RelayStream:
        """Open the stream of a phone that wants to pair.

        A typed code names no computer. So the phone gets the open offer of each
        computer of its account, and finds the right one by its MAC. A phone
        that continues gets the offers too, because :meth:`open_offer` tells
        only the phones that are connected. The mailbox takes each offer one
        time.

        Args:
            username: The account of the phone.
            link_id: The link of the phone session.
            last_event_id: Where to continue.

        Returns:
            The SSE answer.
        """

        box = pairing_box(link_id)

        async def greet(_: None) -> None:
            """Give the phone each offer that is open now."""
            store = self._require_store()
            for computer in await run_in_threadpool(self._read, _open_computers, username):
                if (offer := await self._open_offer(username, computer)) is not None:
                    await store.put(box, [_offer_item(computer, offer[1])], need_reader=False)

        life = PAIRING_SECONDS
        key = StreamKey(True, username, link_id)
        return await self._open(box, last_event_id, life, life, greet, key, greets_again=True)

    async def _open_offer(self, username: str, computer: str) -> tuple[str, str] | None:
        """Return the id and the text of the offer that a computer shows now, if any."""
        stored = await self._require_store().recall(_box("offer", username, computer))
        return None if stored is None else tuple(json.loads(stored))

    async def open_offer(self, username: str, link_id: str, computer: str, offer_id: str, text: str) -> None:
        """Let the phones of the account read the offer of a new pairing code, for 5 minutes.

        A new offer ends the one before it. The same offer again extends it and
        does not give new tries.

        Args:
            username: The account of the caller.
            link_id: The desktop link of the caller.
            computer: The computer id from the path.
            offer_id: A name of the computer for the offer. It comes back with each request of a phone.
            text: The ``pair.offer`` message.

        Raises:
            DomainError: 400 ``remote.invalid_message`` or
                ``remote.wrong_device``, 429 ``remote.offer_rate``, or a
                refusal of :func:`check_streams`.
        """
        store = self._require_store()
        message = read_message(text, from_phone=False)
        if message.kind != _PAIR_OFFER:
            raise DomainError("remote.invalid_message", status=400)
        await run_in_threadpool(self._read, computer_access, username, computer, link_id)
        if message.computer_id != computer:
            raise DomainError("remote.wrong_device", status=400)
        opens = Limit("remote.offer_rate", _box("offers", username), 1, OFFERS_PER_MINUTE, 60)
        if (refused := await store.take([opens])) is not None:
            raise _too_many(*refused)
        # First the value and then the phones. A phone that is away or connects in between reads the value itself.
        await store.remember(
            _box("offer", username, computer), json.dumps([offer_id, text]), PAIRING_SECONDS, name=offer_id
        )
        for phone in await run_in_threadpool(self._read, pairing_links, username):
            try:
                await store.put(pairing_box(phone), [_offer_item(computer, text)], need_reader=True)
            except DomainError as refusal:
                # A phone that does not pair now, or that does not read, must not stop the others.
                if refusal.status_code == 503:
                    raise

    async def close_offer(self, username: str, link_id: str, computer: str, offer_id: str) -> None:
        """End an offer, so that no phone can answer it. An id that is not open does nothing.

        Args:
            username: The account of the caller.
            link_id: The desktop link of the caller.
            computer: The computer id from the path.
            offer_id: The name of the offer.
        """
        store = self._require_store()
        await run_in_threadpool(self._read, computer_access, username, computer, link_id)
        await store.forget(_box("offer", username, computer), offer_id)

    async def send_signal(
        self, username: str, link_id: str, computer: str, signal: Mapping[str, Any], signature: str
    ) -> None:
        """Push a signal of a computer to its paired phones: one push for each event.

        A signal that needs no push is no error: the switch is off, each phone
        follows the chat, or it is a repeat.

        Args:
            username: The account of the caller.
            link_id: The desktop link of the caller.
            computer: The computer id from the path.
            signal: A value of ``SIGNAL``.
            signature: The signature of the computer key over the signal.

        Raises:
            DomainError: A refusal of :func:`computer_access` or :func:`check_signal`, or 503 ``remote.unavailable``.
        """
        store = self._require_store()
        access = await run_in_threadpool(self._read, computer_access, username, computer, link_id)
        name = await run_in_threadpool(self._read, check_signal, username, link_id, computer, signal, signature)
        kind, chat_id, event_id = signal["type"], signal["chat_id"], signal["event_id"]
        # One value for each event: it is the mark against a repeat, and it lists the phones that a removal must reach.
        pushed = _box("pushed", username, computer, event_id)
        if kind == "answered":
            # An answer that comes before its request leaves an empty list, so that the late request pushes nothing.
            if await store.remember(pushed, "[]", PUSH_EVENT_SECONDS, name=event_id, only_new=True):
                return
            links = set(json.loads(await store.recall(pushed) or "[]")) & access.paired.keys()
            if links:
                await run_in_threadpool(clear_computer, username, links, chat_id=chat_id, event_id=event_id)
                await store.remember(pushed, "[]", PUSH_EVENT_SECONDS, name=event_id)
            return
        skipped = signal.get("skip_phone_ids", ())
        links = {link for link, phone in access.paired.items() if phone.phone_id not in skipped}
        if not links or not await run_in_threadpool(computer_push_wanted, username, kind):
            return
        refused = await store.take([Limit("", _box("pushes", username, computer), 1, PUSHES_PER_HOUR, 3600)])
        # A summary has no event, and only a request gets a removal.
        reached = json.dumps(sorted(links) if kind == "needs_you" and refused is None else [])
        # After an error before this step, a repeat of the signal still gets out.
        if not await store.remember(pushed, reached, PUSH_EVENT_SECONDS, name=event_id, only_new=True):
            return
        # The mark ends with the hour that is full, so that the next full hour gets its own summary.
        if refused is None or (await store.mark([_box("push-summary", username, computer)], refused[1]))[0]:
            await run_in_threadpool(
                notify_computer,
                username,
                kind,
                links,
                computer=computer,
                name=name,
                chat_id=chat_id,
                event_id=event_id,
                is_summary=refused is not None,
            )

    async def send_commands(
        self, username: str, link_id: str, computer: str, texts: Sequence[str], require_consent: Callable[[], None]
    ) -> int:
        """Pass a batch of a phone to its computer: all messages, or none.

        **One command, one row.** The id of an audit row comes from the message,
        so a repeat finds the row of the first try. The row has the result that
        is known last, and ``ok`` stays: it means that the relay gave the
        command to the connected computer. ``remote.unavailable`` means that
        nobody knows, because Redis did not answer or this process died.

        A command of a paired phone that is inside the rate limits has a row
        also when it is refused, for example with no consent or because the
        computer is offline. The rate limits bound the number of these rows.

        A command that a rate limit refuses, or that is refused before the
        limits count it, has no such bound: a phone can send any number of
        them. So these write one row for each command type, code and window,
        which is a minute or the rest of the window of the limit.

        Redis counts these windows for all API copies. When Redis does not
        answer, the database does it: a type and code that has a row from the
        last minute gets no other one.

        A batch that the server cannot read has no commands, so it has no row:
        too many bytes or messages, an invalid message or an unknown command.
        A phone that is not paired has no row either.

        Args:
            username: The account of the phone.
            link_id: The link of the phone session.
            computer: The computer id from the path.
            texts: The messages in order.
            require_consent: Raises when the person did not accept outside AI.

        Returns:
            The number of messages that are new.

        Raises:
            DomainError: The code says why the batch was refused.
        """
        messages = [read_message(text, from_phone=True) for text in texts]
        commands = [message for message in messages if message.command]
        phone: Phone | None = None
        try:
            phone = await run_in_threadpool(self._read, phone_access, username, computer, link_id)
            store, offer_id = await self._admit(username, link_id, computer, phone, messages)
        except DomainError as refusal:
            if commands:
                # The refusal of a computer that is off or signed out does not name the phone.
                phone = phone or await run_in_threadpool(self._read, _present_pairing, username, computer, link_id)
            if commands and phone:
                await self._audit_refusal(username, phone, computer, commands, refusal)
            raise

        async def audit(result: str) -> None:
            """Write the result of each command."""
            if phone and commands:
                await run_in_threadpool(self._read, _save_audit, username, phone, computer, commands, result)

        if any(COMMANDS[message.command].consent for message in commands):
            try:
                await run_in_threadpool(require_consent)
            except DomainError as refusal:
                await audit(refusal.code)
                raise
        # Written before the computer can run it, so no command is without a row.
        await audit(_UNKNOWN_RESULT)
        items = [
            Item(
                phone.names() if phone and not message.is_pairing else {"offer_id": offer_id, "phone_link_id": link_id},
                message.text,
                message.dedup_id,
                not message.is_encrypted,
            )
            for message in messages
        ]
        try:
            is_new = await store.put(
                computer_box(username, computer), items, need_reader=True, sender=_sender(phone and phone.link_id)
            )
        except DomainError as refusal:
            await audit(refusal.code)
            raise
        try:
            await audit(RESULT_OK)
        except SQLAlchemyError as error:
            # The computer has the commands, so the phone must not hear of a failure. The rows say "not known".
            logger.warning("Phone control relay: an audit result was not stored (%s)", type(error).__name__)
        return sum(is_new)

    async def _admit(
        self, username: str, link_id: str, computer: str, phone: Phone | None, messages: Sequence[WireMessage]
    ) -> tuple[RelayStore, str | None]:
        """Check a batch before anything of it is stored, and count it against all limits in one step.

        A batch that is refused later still counts. Each of its commands writes
        one audit row, and the limits bound these rows.

        Args:
            username: The account of the phone.
            link_id: The link of the phone session.
            computer: The computer id.
            phone: The paired phone, if any.
            messages: The batch.

        Returns:
            The message store, and the id of the offer that a pairing request answers.

        Raises:
            DomainError: 403 ``remote.not_paired``; 400 ``remote.wrong_device``;
                413 ``remote.batch_too_large`` for a batch that no window can
                hold, with the limit and its unit; 409 ``remote.not_pairing``
                when the computer shows no offer now; 429 with the code of the
                limit; 503 ``remote.unavailable``.
        """
        if phone is None and not all(message.is_pairing for message in messages):
            raise DomainError("remote.not_paired", status=403)
        if any(_names_another(message, computer, phone) for message in messages):
            raise DomainError("remote.wrong_device", status=400)
        tries = sum(message.is_pairing for message in messages)
        parts = sum(message.command != "" and COMMANDS[message.command].rate == RATE_PARTS for message in messages)
        tries_most = settings.remote_control_pairing_tries
        part, command = "remote.part_rate", "remote.command_rate"
        part_limit = Limit(part, _box(part, username, computer, link_id), parts, PARTS_PER_MINUTE, 60)
        command_limit = Limit(
            command,
            _box(command, username, computer, link_id),
            len(messages) - tries - parts,
            settings.remote_control_commands_per_minute,
            60,
        )
        for unit, cost, most in (
            ("pairing_requests", tries, tries_most),
            ("parts", parts, part_limit.most),
            ("commands", command_limit.cost, command_limit.most),
        ):
            if cost > most:
                raise DomainError("remote.batch_too_large", status=413, limit=most, unit=unit)
        store = self._require_store()
        limits = [limit for limit in (part_limit, command_limit) if limit.cost]
        offer_id = None
        if tries:
            # The tries belong to the offer, so a new secret starts a new count.
            offer = await self._open_offer(username, computer)
            if offer is None:
                raise DomainError("remote.not_pairing", status=409)
            offer_id = offer[0]
            key = _box("tries", username, computer, offer[1])
            limits.insert(0, Limit("remote.pairing_tries", key, tries, tries_most, PAIRING_SECONDS))
        if (refused := await store.take(limits)) is not None:
            raise _too_many(*refused)
        return store, offer_id

    async def _audit_refusal(
        self, username: str, phone: Phone, computer: str, commands: Sequence[WireMessage], refusal: DomainError
    ) -> None:
        """Write the rows of a batch that no rate limit counted: one for each command type, code and window.

        Args:
            username: Owner of the computer.
            phone: The paired phone.
            computer: The computer id.
            commands: The commands of the batch.
            refusal: Why the batch was refused.
        """
        # A repeat of a command that went through has its row, and it must not use up the row of another command.
        done = await run_in_threadpool(self._read, _finished, phone, computer, commands)
        by_type = {command.command: command for command in reversed(commands) if command.dedup_id not in done}
        first = [by_type[name] for name in sorted(by_type)]
        if not first:
            return
        args = (username, phone, computer)
        if refusal.status_code != 503 and self._store is not None:
            marks = [
                _box("refused", refusal.code, username, computer, phone.link_id, command.command) for command in first
            ]
            try:
                is_new = await self._store.mark(marks, refusal.params.get("retry_after", 60))
            except DomainError:
                # Redis failed only now.
                pass
            else:
                first = [command for command, new in zip(first, is_new, strict=True) if new]
                await run_in_threadpool(self._read, _save_audit, *args, first, refusal.code)
                return
        await run_in_threadpool(self._read, _save_audit_once_a_minute, *args, first, refusal.code)

    async def send_events(
        self,
        username: str,
        link_id: str,
        computer: str,
        texts: Sequence[str],
        phone_id: str | None,
        phone_link_id: str | None,
    ) -> int:
        """Pass a batch of a computer to one phone: all messages, or none.

        Each batch is also the heartbeat of the computer, also an empty one and
        one that is refused after the check of the computer.

        Args:
            username: The account of the caller.
            link_id: The desktop link of the caller.
            computer: The computer id from the path.
            texts: The messages in order.
            phone_id: The paired phone of a session.
            phone_link_id: The phone of a pairing. Only one of the two is given.

        Returns:
            The number of messages that are new.

        Raises:
            DomainError: 400 ``remote.invalid_message`` or
                ``remote.wrong_device``; 403 ``remote.not_paired``; 409
                ``remote.phone_offline`` for a phone that is away for more than
                10 minutes; 429 ``remote.queue_full``; or a refusal of
                :func:`check_streams`.
        """
        store = self._require_store()
        messages = [read_message(text, from_phone=False) for text in texts]
        access = await run_in_threadpool(self._read, computer_access, username, computer, link_id)
        await store.touch(computer_box(username, computer), OFFLINE_SECONDS)
        if not messages:
            return 0
        is_pairing = phone_link_id is not None
        if (phone_id is not None) == is_pairing or any(
            message.is_pairing != is_pairing or message.kind == _PAIR_OFFER for message in messages
        ):
            raise DomainError("remote.invalid_message", status=400)
        phone: Phone | None = None
        if phone_link_id is not None:
            if phone_link_id not in await run_in_threadpool(self._read, pairing_links, username):
                raise DomainError("remote.not_paired", status=403)
            box = pairing_box(phone_link_id)
        else:
            phone = next((phone for phone in access.paired.values() if phone.phone_id == phone_id), None)
            if phone is None:
                raise DomainError("remote.not_paired", status=403)
            box = phone_box(username, computer, phone.link_id)
        if any(_names_another(message, computer, phone) for message in messages):
            raise DomainError("remote.wrong_device", status=400)
        items = [
            Item({"computer_id": computer}, message.text, message.dedup_id, not message.is_encrypted)
            for message in messages
        ]
        try:
            return sum(await store.put(box, items, need_reader=False))
        except DomainError as refusal:
            if refusal.code == "remote.offline":
                raise DomainError("remote.phone_offline", status=409) from None
            raise


def _offer_item(computer: str, text: str) -> Item:
    """Build the message with an offer for a phone that pairs."""
    return Item({"computer_id": computer}, text, _text_id(text), True)


def _names_another(message: WireMessage, computer: str, phone: Phone | None) -> bool:
    """Return whether a message names another computer or phone than the call.

    Args:
        message: The message.
        computer: The computer id from the path.
        phone: The paired phone of the call, if any.

    Returns:
        True when the other device would refuse it too.
    """
    return (message.computer_id or computer) != computer or (
        phone is not None and (message.phone_id or phone.phone_id) != phone.phone_id
    )


# The first result of a command, until the relay knows more.
_UNKNOWN_RESULT = "remote.unavailable"


def _audit_id(phone: Phone, computer: str, command: WireMessage) -> str:
    """Name the audit row of a command. Each repeat of the message has the same name."""
    parts = (phone.pairing_id, computer, command.dedup_id, command.command)
    return str(uuid.uuid5(uuid.NAMESPACE_OID, "\0".join(parts)))


def _finished(session: Session, phone: Phone, computer: str, commands: Sequence[WireMessage]) -> set[str]:
    """Return the ``dedup_id`` of each command that the computer got already.

    Args:
        session: Open session.
        phone: The paired phone.
        computer: The computer id.
        commands: The commands.

    Returns:
        The ids.
    """
    names = {_audit_id(phone, computer, command): command.dedup_id for command in commands}
    rows = session.scalars(
        select(RemoteAuditModel.id).where(RemoteAuditModel.id.in_(names), RemoteAuditModel.result == RESULT_OK)
    )
    return {names[row] for row in rows}


def _save_audit(
    session: Session, username: str, phone: Phone, computer: str, commands: Sequence[WireMessage], result: str
) -> None:
    """Store the result of each command in its one row. It never has a body.

    A row that says ``ok`` stays, whatever a repeat of the command gets. Nothing is stored for a phone whose account
    is deleted.

    Args:
        session: Open session; committed here.
        username: Owner of the computer.
        phone: The paired phone.
        computer: The computer id.
        commands: The commands.
        result: The result code of all of them.
    """
    now = datetime.now(UTC)
    names = {_audit_id(phone, computer, command): command.command for command in commands}
    if not names:
        return
    # A deletion of the account deletes the phones first and the audit last. The lock waits for an open one, and a
    # deletion that starts later waits for this row and deletes it too. A removed phone keeps its row.
    if (
        session.scalar(
            select(RemotePhoneModel.id)
            .where(RemotePhoneModel.id == phone.pairing_id)
            .with_for_update(read=True, key_share=True)
        )
        is None
    ):
        return
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    session.execute(
        insert(RemoteAuditModel)
        .values(
            [
                {
                    "id": name,
                    "username": username,
                    "actor": phone.pairing_id,
                    "computer_id": computer,
                    "command_type": names[name],
                    "result": result,
                    "created_at": now,
                }
                # One order for all, so that two repeats never wait for each other.
                for name in sorted(names)
            ]
        )
        .on_conflict_do_update(
            index_elements=[RemoteAuditModel.id],
            set_={"result": result},
            where=RemoteAuditModel.result != RESULT_OK,
        )
    )
    session.commit()


def _save_audit_once_a_minute(
    session: Session, username: str, phone: Phone, computer: str, commands: Sequence[WireMessage], result: str
) -> None:
    """Store the result of each command whose type has no row with this result from the last minute.

    Args:
        session: Open session; committed here.
        username: Owner of the computer.
        phone: The paired phone.
        computer: The computer id.
        commands: The commands, one for each type.
        result: The result code.
    """
    # The lock makes two batches of one phone wait for each other, so they cannot both see no row.
    session.execute(select(RemotePhoneModel.id).where(RemotePhoneModel.id == phone.pairing_id).with_for_update())
    known = set(
        session.scalars(
            select(RemoteAuditModel.command_type).where(
                RemoteAuditModel.username == username,
                RemoteAuditModel.actor == phone.pairing_id,
                RemoteAuditModel.computer_id == computer,
                RemoteAuditModel.result == result,
                RemoteAuditModel.created_at > datetime.now(UTC) - timedelta(minutes=1),
            )
        )
    )
    _save_audit(session, username, phone, computer, [one for one in commands if one.command not in known], result)
