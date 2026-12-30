"""Hosted relay that gives the CLI-control MCP server of a Mac a public address.

The Mac opens one WebSocket to ``/mac/connect`` with its desktop access token.
A request to ``/mac/<id>/...`` then goes to that Mac, and the reply comes back
in frames, so an event stream works. The relay only passes messages: the Mac
issues and checks every token, and the user approves each app on the Mac.

The WebSocket and the request can be on different processes. Redis pub/sub
carries the frames between them, because it stores nothing. Do not log a body,
a header or a query here.

The relay is a middleware outside the app, so the app's own middlewares, routes
and request logs never see this traffic. ``CLI_MCP_RELAY_ENABLED`` turns it on.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from redis import asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config import settings
from ..storage.models import DesktopLinkModel
from .desktop_auth import link_is_live, resolve_desktop_principal
from .errors import DomainError
from .rate_limit import RateLimiter, shared_redis_client

logger = logging.getLogger(__name__)

ENABLED_ENV = "CLI_MCP_RELAY_ENABLED"
CONNECT_PATH = "/mac/connect"
MCP_PATH = "/cli-mcp"
_RESOURCE_METADATA = "/.well-known/oauth-protected-resource"
_ISSUER_METADATA = "/.well-known/oauth-authorization-server"

# The only routes of a Mac that the relay can reach. The Mac checks the same table.
# The consent routes are not here: the user approves an app on the Mac.
ALLOWED: dict[str, frozenset[str]] = {
    MCP_PATH: frozenset({"GET", "POST", "DELETE"}),
    "/oauth/authorize": frozenset({"GET"}),
    "/oauth/token": frozenset({"POST"}),
    "/oauth/register": frozenset({"POST"}),
    "/oauth/revoke": frozenset({"POST"}),
    f"{_RESOURCE_METADATA}{MCP_PATH}": frozenset({"GET"}),
    _ISSUER_METADATA: frozenset({"GET"}),
}
REQUEST_HEADERS = frozenset(
    {
        "accept",
        "authorization",
        "content-type",
        "last-event-id",
        "mcp-protocol-version",
        "mcp-session-id",
        "user-agent",
    }
)
_REPLY_HEADERS = frozenset(
    {
        "allow",
        "cache-control",
        "content-type",
        "location",
        "mcp-protocol-version",
        "mcp-session-id",
        "retry-after",
        "www-authenticate",
    }
)
# No HTML: a Mac must not serve a web page from the API's own domain.
_REPLY_TYPES = frozenset({"application/json", "text/event-stream", "text/plain"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

MAC_ID = re.compile(r"[A-Za-z0-9_-]{43}")
_MAC_PATH = re.compile(rf"/mac/({MAC_ID.pattern})(/.*)")
# RFC 8414 and RFC 9728 put the well-known part between the host and the path.
_METADATA_PATH = re.compile(
    rf"({re.escape(_RESOURCE_METADATA)}|{re.escape(_ISSUER_METADATA)})/mac/({MAC_ID.pattern})(/cli-mcp)?"
)

MAX_BODY_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 10 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
# A chunk in base64, with space for the rest of its frame.
_MAX_FRAME_CHARS = 2 * CHUNK_BYTES
_MAX_QUERY_BYTES = 4096
MAX_OPEN_PER_MAC = 16
_MAX_OPEN_PER_CALLER = 8
_MAC_REQUESTS_PER_MINUTE = 600
_CALLER_REQUESTS_PER_MINUTE = 120
_CONNECTS_PER_MINUTE = 30
_BODY_SECONDS = 30.0
_HEAD_SECONDS = 100.0
TOTAL_SECONDS = 600.0
_HEARTBEAT_SECONDS = 10.0
_KEY_SECONDS = 45
_REDIS_SECONDS = 5.0
_PREFIX = "skynet:mcp-relay:"


class _LostError(Exception):
    """The reply cannot continue. The text is the public error code."""


@dataclass
class _Reply:
    """The frames of one reply that wait for the agent's request."""

    frames: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    size: int = 0


@dataclass
class _Mac:
    """One open WebSocket of a Mac on this process."""

    connection: str
    mac_id: str
    link_id: str
    # Full means that the Mac does not read.
    outgoing: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=64))
    # Request id -> (process that waits for the reply, caller).
    open: dict[str, tuple[str, str]] = field(default_factory=dict)
    closed: asyncio.Event = field(default_factory=asyncio.Event)


def relay_enabled() -> bool:
    """Tell whether this backend serves the relay.

    Returns:
        True only on a hosted backend with the setting on, and with Redis and the auth secret.
    """
    if settings.local_mode or os.environ.get(ENABLED_ENV, "").strip().lower() not in {"1", "true"}:
        return False
    if not settings.redis_url or settings.backend_auth_secret is None:
        logger.warning("%s needs REDIS_URL and BACKEND_AUTH_SECRET, so the relay stays off", ENABLED_ENV)
        return False
    return True


def mac_id_of(link_id: str) -> str:
    """Return the public id of a Mac's link.

    The id comes from the link and a server secret. So nobody can guess or
    choose an id, and it needs no table.

    Args:
        link_id: The desktop link.

    Returns:
        43 URL-safe characters.
    """
    secret = settings.backend_auth_secret
    if secret is None:
        raise DomainError("auth.not_configured", status=500)
    digest = hmac.new(secret.get_secret_value().encode(), f"cli-mcp-relay:{link_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def match_path(path: str) -> tuple[str, str] | None:
    """Split a public path into the Mac's id and the Mac's own path.

    Args:
        path: The decoded path of the request.

    Returns:
        ``(id, local path)``, or ``None`` when the relay does not pass the path.
    """
    if found := _MAC_PATH.fullmatch(path):
        return (found[1], found[2]) if found[2] in ALLOWED else None
    if found := _METADATA_PATH.fullmatch(path):
        local = found[1] + (found[3] or "")
        return (found[2], local) if local in ALLOWED else None
    return None


def _reply_headers(status: int, headers: Iterable[Any]) -> list[tuple[bytes, bytes]]:
    """Keep the safe headers of a Mac's reply.

    Args:
        status: The status of the reply.
        headers: ``[name, value]`` pairs from the Mac.

    Returns:
        The headers for the agent.

    Raises:
        _LostError: The reply is a web page, goes to a host that is not loopback, or is not valid.
    """
    kept: list[tuple[bytes, bytes]] = []
    for name, value in headers:
        name = name.lower()
        if name not in _REPLY_HEADERS:
            continue
        # The HTTP server does not check values, and a line break would start a new header.
        if not value.isprintable():
            raise _LostError("bad_reply")
        if name == "content-type" and value.split(";")[0].strip().lower() not in _REPLY_TYPES:
            raise _LostError("bad_reply")
        if name == "location" and not _is_loopback(value):
            raise _LostError("bad_reply")
        kept.append((name.encode("latin-1"), value.encode("latin-1")))
    names = {name for name, _value in kept}
    if 300 <= status < 400 and b"location" not in names:
        raise _LostError("bad_reply")
    if b"cache-control" not in names:
        kept.append((b"cache-control", b"no-store"))
    return [
        *kept,
        (b"x-content-type-options", b"nosniff"),
        (b"content-security-policy", b"default-src 'none'; sandbox"),
        (b"referrer-policy", b"no-referrer"),
    ]


def _is_loopback(url: str) -> bool:
    """Tell whether a redirect goes to the user's own computer.

    Args:
        url: The redirect target.

    Returns:
        True for an http or https loopback address.
    """
    try:
        parts = urlsplit(url)
        # A browser reads a backslash as a slash, so the host would differ from the one read here.
        return (
            parts.scheme in {"http", "https"}
            and parts.hostname in _LOOPBACK_HOSTS
            and "@" not in parts.netloc
            and "\\" not in url
        )
    except ValueError:
        return False


async def _refuse(
    scope: Scope, receive: Receive, send: Send, status: int, code: str, headers: dict[str, str] | None = None
) -> None:
    """Answer a request that the relay does not pass.

    Args:
        scope: The request.
        receive: The ASGI receive.
        send: The ASGI send.
        status: The HTTP status.
        code: The error code.
        headers: More headers.
    """
    answer = JSONResponse({"error": code}, status_code=status, headers={"cache-control": "no-store", **(headers or {})})
    await answer(scope, receive, send)


async def _read_body(receive: Receive) -> bytes:
    """Read a request body up to the limit.

    Args:
        receive: The ASGI receive.

    Returns:
        The body.

    Raises:
        _LostError: ``body_too_large``, or ``gone`` when the caller left.
    """
    body = b""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise _LostError("gone")
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
            raise _LostError("body_too_large")
        if not message.get("more_body"):
            return body


class Relay:
    """Passes requests to the Macs, on every process of the hosted backend."""

    def __init__(self, app: FastAPI, job_store: Any, redis: aioredis.Redis) -> None:
        """Bind the relay.

        Args:
            app: The hosted app, whose store holds the desktop links.
            job_store: The store with the database engine.
            redis: The client that carries the frames.
        """
        self._app = app
        self._job_store = job_store
        self._redis = redis
        self._process = secrets.token_hex(16)
        self._macs: dict[str, _Mac] = {}
        self._replies: dict[str, _Reply] = {}
        self._listening = asyncio.Event()
        self._listener: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start to read the frames for this process."""
        self._listener = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        """Close the Macs of this process and stop. Each Mac then connects to another process."""
        for mac in self._macs.values():
            mac.closed.set()
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
        await self._redis.aclose()

    async def _listen(self) -> None:
        """Deliver the frames for this process until stopped."""
        while True:
            try:
                async with self._redis.pubsub() as channel:
                    await channel.subscribe(f"{_PREFIX}process:{self._process}")
                    self._listening.set()
                    while True:
                        message = await channel.get_message(ignore_subscribe_messages=True, timeout=_REDIS_SECONDS)
                        if message is not None:
                            self._deliver(json.loads(message["data"]))
            except (RedisError, OSError) as exc:
                logger.warning("The MCP relay lost Redis (%s)", type(exc).__name__)
                self._listening.clear()
                for reply in self._replies.values():
                    reply.frames.put_nowait({"t": "fail", "code": "relay_unavailable"})
                await asyncio.sleep(1)

    async def _publish(self, process: str, frame: dict[str, Any]) -> bool:
        """Send a frame to a process.

        Args:
            process: The process.
            frame: The frame.

        Returns:
            Whether the process got it.
        """
        async with asyncio.timeout(_REDIS_SECONDS):
            return bool(await self._redis.publish(f"{_PREFIX}process:{process}", json.dumps(frame)))

    def _deliver(self, frame: dict[str, Any]) -> None:
        """Pass a frame to the Mac or the request that it is for.

        Args:
            frame: The frame.
        """
        kind, request_id = frame["t"], frame.get("id", "")
        if kind in {"req", "cancel", "close"}:
            mac = self._macs.get(frame["connection"])
            if kind == "req":
                self._to_mac(mac, frame)
            elif mac is not None and kind == "close":
                mac.closed.set()
            elif mac is not None and mac.open.pop(request_id, None) is not None:
                self._queue(mac, {"t": "cancel", "id": request_id})
            return
        reply = self._replies.get(request_id)
        if reply is None:
            return
        # Counted here, so a slow agent cannot make the queue grow without a limit.
        reply.size += len(frame.get("data", "")) * 3 // 4
        if reply.size > MAX_REPLY_BYTES:
            frame = {"t": "fail", "code": "reply_too_large"}
        reply.frames.put_nowait(frame)
        if frame["t"] == "fail":
            del self._replies[request_id]

    def _to_mac(self, mac: _Mac | None, frame: dict[str, Any]) -> None:
        """Pass a request to a Mac of this process, or refuse it.

        Args:
            mac: The Mac, or ``None`` when its connection closed.
            frame: The request.
        """
        request_id, process, caller = frame["id"], frame.pop("process"), frame["caller"]
        code = ""
        if mac is None or mac.closed.is_set():
            code = "mac_offline"
        elif (
            len(mac.open) >= MAX_OPEN_PER_MAC
            or sum(other == caller for _process, other in mac.open.values()) >= _MAX_OPEN_PER_CALLER
        ):
            code = "too_many_open_requests"
        if mac is None or code:
            self._spawn_fail(process, request_id, code)
            return
        mac.open[request_id] = (process, caller)
        del frame["connection"]
        self._queue(mac, frame)

    def _queue(self, mac: _Mac, frame: dict[str, Any]) -> None:
        """Queue a frame for a Mac. A Mac that does not read loses its connection.

        Args:
            mac: The Mac.
            frame: The frame.
        """
        try:
            mac.outgoing.put_nowait(frame)
        except asyncio.QueueFull:
            mac.closed.set()

    def _spawn_fail(self, process: str, request_id: str, code: str) -> None:
        """Tell the waiting process that a request failed, without a wait in the listener.

        Args:
            process: The process that waits.
            request_id: The request.
            code: The error code.
        """
        task = asyncio.create_task(self._fail(process, request_id, code))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)

    async def _fail(self, process: str, request_id: str, code: str) -> None:
        """Tell the waiting process that a request failed.

        Args:
            process: The process that waits.
            request_id: The request.
            code: The error code.
        """
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            await self._publish(process, {"t": "fail", "id": request_id, "code": code})

    def _link_is_live(self, link_id: str) -> bool:
        """Tell whether the Mac is still signed in.

        Args:
            link_id: The desktop link.

        Returns:
            False after a sign-out, a revoke or an expiry.
        """
        with Session(self._job_store.engine) as session:
            link = session.get(DesktopLinkModel, link_id)
            return link is not None and link_is_live(session, link, datetime.now(UTC))

    async def connect(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve the WebSocket of a Mac.

        Args:
            scope: The WebSocket scope.
            receive: The ASGI receive.
            send: The ASGI send.
        """
        await receive()
        headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
        scheme, _, token = headers.get("authorization", "").partition(" ")
        try:
            # Only the Mac app connects. A browser always sends an origin.
            if scheme.lower() != "bearer" or "origin" in headers:
                raise DomainError("auth.invalid_token", status=401)
            link_id = await run_in_threadpool(self._authenticate, token.strip())
        except DomainError as exc:
            logger.info("Refused a Mac connection (%s)", exc.code)
            await send({"type": "websocket.close", "code": 1008})
            return
        mac = _Mac(connection=secrets.token_hex(16), mac_id=mac_id_of(link_id), link_id=link_id)
        self._macs[mac.connection] = mac
        try:
            old = await self._claim(mac)
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": json.dumps({"t": "hello", "id": mac.mac_id})})
            if old is not None:
                await self._publish(old["process"], {"t": "close", "connection": old["connection"]})
            tasks = [
                asyncio.create_task(work)
                for work in (
                    self._from_mac(mac, receive),
                    self._write_to_mac(mac, send),
                    self._keep(mac),
                    mac.closed.wait(),
                )
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                for result in await asyncio.gather(*tasks, return_exceptions=True):
                    if isinstance(result, Exception):
                        logger.info("A Mac connection ended (%s)", type(result).__name__)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("A Mac connection failed (%s)", type(exc).__name__)
        finally:
            del self._macs[mac.connection]
            await self._drop(mac)
            # The Mac may have closed the socket first.
            with contextlib.suppress(Exception):
                await send({"type": "websocket.close", "code": 1001})

    def _authenticate(self, token: str) -> str:
        """Check the desktop access token of a Mac.

        Args:
            token: The token.

        Returns:
            The Mac's link.

        Raises:
            DomainError: The token is not valid, belongs to a phone, or connects too often.
        """
        request = Request({"type": "http", "app": self._app, "method": "GET", "path": CONNECT_PATH, "headers": []})
        principal = resolve_desktop_principal(request, token, "connectors")
        if principal.phone:
            raise DomainError("auth.phone_route_not_allowed", status=403)
        RateLimiter(shared_redis_client()).enforce(
            f"mcp-relay-connect:{principal.link_id}", limit=_CONNECTS_PER_MINUTE, window_seconds=60
        )
        return principal.link_id

    async def _claim(self, mac: _Mac) -> dict[str, str] | None:
        """Make this the connection of the Mac's address. The newest connection of a link wins.

        Args:
            mac: The Mac.

        Returns:
            The older connection to close, or ``None``.
        """
        async with asyncio.timeout(_REDIS_SECONDS):
            old = await self._redis.set(_PREFIX + mac.mac_id, self._record(mac), ex=_KEY_SECONDS, get=True)
        return json.loads(old) if old else None

    def _record(self, mac: _Mac) -> str:
        """Return the stored record of a connection.

        Args:
            mac: The Mac.

        Returns:
            JSON with the process, the connection and the link.
        """
        return json.dumps({"process": self._process, "connection": mac.connection, "link": mac.link_id})

    async def _keep(self, mac: _Mac) -> None:
        """Keep the address while the Mac is signed in and no newer connection has it.

        Args:
            mac: The Mac.
        """
        while True:
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            if not await run_in_threadpool(self._link_is_live, mac.link_id):
                return
            async with asyncio.timeout(_REDIS_SECONDS):
                stored = await self._redis.get(_PREFIX + mac.mac_id)
                if stored and json.loads(stored)["connection"] != mac.connection:
                    return
                await self._redis.set(_PREFIX + mac.mac_id, self._record(mac), ex=_KEY_SECONDS)

    async def _drop(self, mac: _Mac) -> None:
        """Remove the address of a closed connection and end its open requests.

        Args:
            mac: The Mac.
        """
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            async with asyncio.timeout(_REDIS_SECONDS):
                stored = await self._redis.get(_PREFIX + mac.mac_id)
                if stored and json.loads(stored)["connection"] == mac.connection:
                    await self._redis.delete(_PREFIX + mac.mac_id)
        for request_id, (process, _caller) in list(mac.open.items()):
            await self._fail(process, request_id, "mac_offline")

    async def _write_to_mac(self, mac: _Mac, send: Send) -> None:
        """Send the queued frames to the Mac.

        Args:
            mac: The Mac.
            send: The ASGI send.
        """
        while True:
            await send({"type": "websocket.send", "text": json.dumps(await mac.outgoing.get())})

    async def _from_mac(self, mac: _Mac, receive: Receive) -> None:
        """Pass the Mac's reply frames on. A frame that is not valid ends the connection.

        Args:
            mac: The Mac.
            receive: The ASGI receive.
        """
        while True:
            message = await receive()
            text = message.get("text")
            if message["type"] == "websocket.disconnect" or not text or len(text) > _MAX_FRAME_CHARS:
                return
            frame = json.loads(text)
            # A Mac can answer only the requests that this connection gave it.
            waiting = mac.open.get(frame["id"])
            if waiting is None:
                continue
            kind = frame["t"]
            # Rebuilt, so a wrong type fails here and not in the process that waits.
            passed: dict[str, Any] = {"t": kind, "id": frame["id"]}
            if kind == "fail":
                passed["code"] = "no_reply"
            elif kind in {"head", "body", "end"}:
                passed["n"] = int(frame["n"])
            else:
                return
            if kind == "head":
                passed |= {"status": int(frame["status"]), "headers": [(str(k), str(v)) for k, v in frame["headers"]]}
            elif kind == "body":
                passed["data"] = str(frame["data"])
            if kind in {"end", "fail"}:
                del mac.open[frame["id"]]
            await self._publish(waiting[0], passed)

    async def serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass one request of an agent to its Mac.

        Args:
            scope: The request.
            receive: The ASGI receive.
            send: The ASGI send.
        """
        refuse = partial(_refuse, scope, receive, send)
        if scope["path"] == CONNECT_PATH and scope["method"] == "GET":
            # A Mac asks this to learn that the hosted backend has a relay.
            await JSONResponse({"relay": True})(scope, receive, send)
            return
        target = match_path(scope["path"])
        if target is None:
            await refuse(404, "not_found")
            return
        mac_id, path = target
        if scope["method"] not in ALLOWED[path]:
            await refuse(405, "method_not_allowed", {"allow": ", ".join(sorted(ALLOWED[path]))})
            return
        if len(scope["query_string"]) > _MAX_QUERY_BYTES:
            await refuse(414, "query_too_long")
            return
        caller = scope["client"][0] if scope.get("client") else "unknown"
        try:
            async with asyncio.timeout(_REDIS_SECONDS):
                stored = await self._redis.get(_PREFIX + mac_id)
            record = json.loads(stored) if stored else None
            if record is None or not await run_in_threadpool(self._link_is_live, record["link"]):
                await refuse(503, "mac_offline", {"retry-after": "30"})
                return
            await run_in_threadpool(self._count, record["link"], caller)
            async with asyncio.timeout(_BODY_SECONDS):
                body = await _read_body(receive)
        except DomainError as exc:
            await refuse(exc.status_code, "too_many_requests", {"retry-after": str(exc.params.get("retry_after", 60))})
            return
        except _LostError as exc:
            if str(exc) != "gone":
                await refuse(413, str(exc))
            return
        except (RedisError, OSError, TimeoutError):
            await refuse(503, "relay_unavailable", {"retry-after": "30"})
            return
        headers = [(name.decode("latin-1").lower(), value.decode("latin-1")) for name, value in scope["headers"]]
        frame = {
            "t": "req",
            "id": secrets.token_hex(16),
            "connection": record["connection"],
            "process": self._process,
            "caller": caller,
            "method": scope["method"],
            "path": path,
            "query": scope["query_string"].decode("latin-1"),
            "headers": [pair for pair in headers if pair[0] in REQUEST_HEADERS],
            "body": base64.b64encode(body).decode(),
        }
        await self._exchange(record["process"], frame, receive, send, refuse)

    def _count(self, link_id: str, caller: str) -> None:
        """Count a request against the rate limits of the Mac and the caller.

        Args:
            link_id: The Mac's link.
            caller: The caller's address.

        Raises:
            DomainError: 429 over a limit.
        """
        limiter = RateLimiter(shared_redis_client())
        limiter.enforce(f"mcp-relay:{link_id}:{caller}", limit=_CALLER_REQUESTS_PER_MINUTE, window_seconds=60)
        limiter.enforce(f"mcp-relay:{link_id}", limit=_MAC_REQUESTS_PER_MINUTE, window_seconds=60)

    async def _exchange(
        self, process: str, frame: dict[str, Any], receive: Receive, send: Send, refuse: Callable[..., Any]
    ) -> None:
        """Send a request to the Mac's process and pass the reply on.

        Args:
            process: The process with the Mac's WebSocket.
            frame: The request.
            receive: The ASGI receive, which now only tells when the agent leaves.
            send: The ASGI send.
            refuse: Answers with an error, while no reply started.
        """
        request_id = frame["id"]
        reply = self._replies[request_id] = _Reply()
        leaves = asyncio.create_task(self._wait_for_leave(receive, reply))
        started = ended = False
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                if not self._listening.is_set() or not await self._publish(process, frame):
                    raise _LostError("mac_offline")
                async for message in self._messages(reply):
                    ended = message["type"] == "http.response.body" and not message["more_body"]
                    await send(message)
                    started = True
        except (_LostError, RedisError, OSError, TimeoutError, KeyError, TypeError, ValueError) as exc:
            code = str(exc) if isinstance(exc, _LostError) else "no_reply"
            # After the start, a return without the last part makes the server cut the
            # connection. So the agent cannot read a partial reply as a full one.
            if not started and code != "gone":
                offline = code in {"mac_offline", "relay_unavailable"}
                status = 429 if code == "too_many_open_requests" else 503 if offline else 504
                await refuse(status, code, {"retry-after": "30"})
        finally:
            leaves.cancel()
            self._replies.pop(request_id, None)
            if not ended:
                with contextlib.suppress(RedisError, OSError, TimeoutError):
                    await self._publish(process, {"t": "cancel", "id": request_id, "connection": frame["connection"]})

    async def _wait_for_leave(self, receive: Receive, reply: _Reply) -> None:
        """End the reply when the agent closes its connection.

        Args:
            receive: The ASGI receive.
            reply: The reply.
        """
        while (await receive())["type"] != "http.disconnect":
            pass
        reply.frames.put_nowait({"t": "fail", "code": "gone"})

    async def _messages(self, reply: _Reply) -> AsyncIterator[Message]:
        """Turn the Mac's frames into the ASGI messages of the reply.

        Args:
            reply: The reply.

        Yields:
            The start, the parts and the end.

        Raises:
            _LostError: The Mac refused, left, or sent a reply that is not allowed.
        """
        count, status = 0, 0
        while True:
            async with asyncio.timeout(None if status else _HEAD_SECONDS):
                frame = await reply.frames.get()
            if frame["t"] == "fail":
                raise _LostError(str(frame.get("code", "no_reply")))
            # Pub/sub can lose a frame when Redis reconnects.
            if frame["n"] != count or (frame["t"] == "head") != (count == 0):
                raise _LostError("bad_reply")
            count += 1
            if frame["t"] == "head":
                status = int(frame["status"])
                if not 200 <= status <= 599:
                    raise _LostError("bad_reply")
                yield {
                    "type": "http.response.start",
                    "status": status,
                    "headers": _reply_headers(status, frame["headers"]),
                }
            elif frame["t"] == "end":
                yield {"type": "http.response.body", "body": b"", "more_body": False}
                return
            elif status not in {204, 304}:
                yield {"type": "http.response.body", "body": base64.b64decode(frame["data"]), "more_body": True}


_tasks: set[asyncio.Task[None]] = set()


class RelayDispatch:
    """ASGI middleware that takes the relay's paths before the app."""

    def __init__(self, app: ASGIApp, *, relay: Relay) -> None:
        """Bind the middleware.

        Args:
            app: The hosted app.
            relay: The relay.
        """
        self._app = app
        self._relay = relay

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve a relay path, or pass the call to the app.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive.
            send: The ASGI send.
        """
        path = scope.get("path", "")
        if scope["type"] == "websocket" and path == CONNECT_PATH:
            await self._relay.connect(scope, receive, send)
        elif scope["type"] == "http" and (path.startswith("/mac/") or _METADATA_PATH.fullmatch(path)):
            await self._relay.serve(scope, receive, send)
        else:
            await self._app(scope, receive, send)


def mount_relay(app: FastAPI, *, job_store: Any, redis: aioredis.Redis | None = None) -> None:
    """Serve the relay in front of the hosted app.

    Args:
        app: The hosted app.
        job_store: The store with the database engine.
        redis: The Redis client. The default uses ``REDIS_URL``.
    """
    client = redis or aioredis.Redis.from_url(
        settings.redis_url or "",
        socket_connect_timeout=_REDIS_SECONDS,
        socket_timeout=_REDIS_SECONDS,
        decode_responses=True,
    )
    relay = Relay(app, job_store, client)
    app.add_middleware(RelayDispatch, relay=relay)
    app.router.lifespan_context = partial(_lifespan, relay=relay, parent=app.router.lifespan_context)


@asynccontextmanager
async def _lifespan(
    app: Any, *, relay: Relay, parent: Callable[[Any], AbstractAsyncContextManager[Any]]
) -> AsyncIterator[Any]:
    """Run the relay with the app.

    Args:
        app: The hosted app.
        relay: The relay.
        parent: The app's own lifespan.

    Yields:
        The state of the app's own lifespan.
    """
    async with parent(app) as state:
        relay.start()
        try:
            yield state
        finally:
            await relay.stop()
