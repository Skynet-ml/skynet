"""Public address of the CLI-control MCP server on this Mac.

While the switch is on, this Mac holds one outgoing WebSocket to the relay of
the hosted backend (:mod:`core.api.mcp_relay`). A request from the relay runs
through this app in process, and only for the paths in ``ALLOWED``. It carries
``PUBLIC_BASE_KEY`` in its ASGI scope, which no network request can set, so a
route always knows that the request is not local.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import random
import threading
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Scope
from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.connection import Connection
from websockets.exceptions import InvalidStatus, WebSocketException

from ..config import settings
from ..local import hosted_link
from .errors import DomainError
from .mcp_relay import (
    ALLOWED,
    CHUNK_BYTES,
    CONNECT_PATH,
    MAC_ID,
    MAX_BODY_BYTES,
    MAX_OPEN_PER_MAC,
    MAX_REPLY_BYTES,
    REQUEST_HEADERS,
    TOTAL_SECONDS,
)

logger = logging.getLogger(__name__)
# The WebSocket library logs each frame at the debug level, and a frame holds tokens.
_socket_logger = logging.getLogger(f"{__name__}.socket")
_socket_logger.setLevel(logging.WARNING)

PUBLIC_BASE_KEY = "skynet.public_base"

_MAX_WAIT_SECONDS = 60.0
# A connection that lived this long was good, so the next wait starts small again.
_GOOD_SECONDS = 30.0
_SIGN_IN_CHECK_SECONDS = 2.0
_HELLO_SECONDS = 10.0
_PROBE_SECONDS = 3.0
_PROBE_KEEP_SECONDS = 60.0

_lock = threading.Lock()


def _state_path() -> Path | None:
    """Return the file with the switch.

    Returns:
        The path, or ``None`` when the app has no state folder.
    """
    return Path(settings.local_state_dir).absolute() / "cli-mcp-tunnel.json" if settings.local_state_dir else None


def _enabled() -> bool:
    """Tell whether the user turned the public address on.

    Returns:
        The switch. Off when the file is missing or not valid.
    """
    path = _state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("enabled") is True


def _reply_frames(request_id: str, message: Message, count: int) -> list[dict[str, Any]]:
    """Turn one ASGI message of a reply into frames.

    Args:
        request_id: The request.
        message: The message.
        count: The number of frames sent before.

    Returns:
        The frames, each with its number, so the relay sees a lost one.
    """
    frames: list[dict[str, Any]] = []
    if message["type"] == "http.response.start":
        headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", [])]
        frames.append({"t": "head", "status": message["status"], "headers": headers})
    elif message["type"] == "http.response.body":
        body = message.get("body", b"")
        frames.extend(
            {"t": "body", "data": base64.b64encode(body[start : start + CHUNK_BYTES]).decode()}
            for start in range(0, len(body), CHUNK_BYTES)
        )
        if not message.get("more_body"):
            frames.append({"t": "end"})
    return [{**frame, "id": request_id, "n": count + index} for index, frame in enumerate(frames)]


class TunnelConnector:
    """Holds the connection to the relay while the switch is on and the Mac is signed in."""

    def __init__(self, app: ASGIApp, job_store: Any) -> None:
        """Bind the connector.

        Args:
            app: This Mac's app, which answers the requests.
            job_store: The store with the local database engine.
        """
        self._app = app
        self._job_store = job_store
        # The form of ``POST /auth/local-login``, which makes this account.
        self._username = settings.local_user_email.strip().lower()
        self._changed = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._task: asyncio.Task[None] | None = None
        self._probe = (0.0, False)
        self.base: str | None = None
        self.state = "off"
        self.message: str | None = None

    def start(self) -> None:
        """Start to follow the switch."""
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Close the connection."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def wake(self) -> None:
        """Read the switch again now. Any thread can call this."""
        self._loop.call_soon_threadsafe(self._changed.set)

    def signed_in(self) -> bool:
        """Tell whether this Mac has a Skynet account.

        Returns:
            True when the hosted link is stored.
        """
        return hosted_link.link_status(self._job_store.engine, self._username) is not None

    def relay_exists(self) -> bool:
        """Ask the hosted backend whether it has a relay, at most once a minute.

        Returns:
            True when it has one.
        """
        if self.state == "connected":
            return True
        asked, found = self._probe
        if asked and time.monotonic() - asked < _PROBE_KEEP_SECONDS:
            return found
        try:
            with hosted_link._client(httpx.Timeout(_PROBE_SECONDS)) as client:
                answer = client.get(CONNECT_PATH)
                found = answer.status_code == 200 and answer.json() == {"relay": True}
        except (httpx.HTTPError, DomainError, ValueError):
            found = False
        self._probe = (time.monotonic(), found)
        return found

    def _may_connect(self) -> bool:
        """Tell whether the address may be open now.

        Returns:
            True while the switch is on and the Mac is signed in.
        """
        return _enabled() and self.signed_in()

    async def _wait_for_change(self, seconds: float | None) -> None:
        """Wait until the switch changes.

        Args:
            seconds: The longest wait, or ``None`` for no limit.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._changed.wait()
        self._changed.clear()

    async def _run(self) -> None:
        """Connect, and connect again with growing waits, until stopped."""
        failures = 0
        while True:
            started = time.monotonic()
            try:
                if not await asyncio.to_thread(self._may_connect):
                    self.state, self.message, failures = "off", None, 0
                    # The switch wakes this. Only a new sign-in needs the poll.
                    await self._wait_for_change(_SIGN_IN_CHECK_SECONDS if _enabled() else None)
                    continue
                self.state = "connecting"
                await self._session()
                failures = 0
                continue
            except (WebSocketException, DomainError, OSError, TimeoutError, ValueError, KeyError, TypeError) as exc:
                # Not the text of the error: it can hold a header.
                logger.info("The public MCP address is not connected (%s)", type(exc).__name__)
            except Exception as exc:
                logger.warning("The public MCP address failed (%s)", type(exc).__name__)
            self.state, self.message = "error", "Skynet could not connect. It tries again automatically."
            failures = 0 if time.monotonic() - started > _GOOD_SECONDS else failures + 1
            longest = min(_MAX_WAIT_SECONDS, 2.0**failures)
            # The random part keeps all Macs from a return at the same time after a deploy.
            await self._wait_for_change(random.uniform(longest / 2, longest))

    async def _open(self) -> ClientConnection:
        """Open the WebSocket with the Mac's desktop token.

        Returns:
            The connection.
        """
        engine = self._job_store.engine
        token = await asyncio.to_thread(hosted_link.access_token, engine, self._username)
        # http becomes ws, and https becomes wss.
        url = f"ws{settings.hosted_api_url.removeprefix('http')}{CONNECT_PATH}"
        for last in (False, True):
            try:
                return await connect(
                    url,
                    additional_headers={"Authorization": f"Bearer {token}"},
                    max_size=2 * MAX_BODY_BYTES,
                    logger=_socket_logger,
                )
            except InvalidStatus as exc:
                if last or exc.response.status_code not in {401, 403}:
                    raise
                # Hosted can drop a token before its time. A revoked link raises here and is cleared.
                token = await asyncio.to_thread(
                    partial(hosted_link.refresh_after, engine, self._username, stale_access_token=token)
                )
        raise AssertionError("unreachable")

    async def _session(self) -> None:
        """Serve the relay until the switch goes off, the user signs out, or the connection ends.

        Raises:
            WebSocketException: The connection ended.
        """
        async with await self._open() as socket:
            hello = json.loads(await asyncio.wait_for(socket.recv(), _HELLO_SECONDS))
            if hello["t"] != "hello" or not MAC_ID.fullmatch(hello["id"]):
                raise ValueError("bad hello")
            work = [asyncio.create_task(self._serve(socket)), asyncio.create_task(self._until_off())]
            try:
                self.base = f"{settings.hosted_api_url}/mac/{hello['id']}"
                self.state, self.message = "connected", None
                done, _ = await asyncio.wait(work, return_when=asyncio.FIRST_COMPLETED)
            finally:
                self.base = None
                for task in work:
                    task.cancel()
                await asyncio.gather(*work, return_exceptions=True)
            for task in done:
                task.result()

    async def _until_off(self) -> None:
        """Wait until the address must close."""
        while await asyncio.to_thread(self._may_connect):
            await self._wait_for_change(_SIGN_IN_CHECK_SECONDS)

    async def _serve(self, socket: Connection) -> None:
        """Answer the requests of the relay until the connection ends.

        Args:
            socket: The connection.
        """
        running: dict[str, asyncio.Task[None]] = {}
        try:
            while True:
                frame = json.loads(await socket.recv())
                request_id = frame["id"]
                if frame["t"] == "cancel":
                    if task := running.get(request_id):
                        task.cancel()
                elif frame["t"] == "req" and request_id not in running and len(running) < MAX_OPEN_PER_MAC:
                    task = running[request_id] = asyncio.create_task(self._answer(socket, frame))
                    task.add_done_callback(lambda _task, key=request_id: running.pop(key, None))
                else:
                    await socket.send(json.dumps({"t": "fail", "id": request_id}))
        finally:
            tasks = list(running.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _answer(self, socket: Connection, frame: dict[str, Any]) -> None:
        """Run one request through this app and send its reply.

        Args:
            socket: The connection.
            frame: The request.
        """
        request_id = frame["id"]
        count = size = 0
        ended = False

        async def send(message: Message) -> None:
            """Send one part of the reply.

            Args:
                message: The ASGI message.
            """
            nonlocal count, size, ended
            size += len(message.get("body", b""))
            if size > MAX_REPLY_BYTES:
                raise ValueError("reply too large")
            for part in _reply_frames(request_id, message, count):
                await socket.send(json.dumps(part))
                count += 1
                ended = part["t"] == "end"

        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                scope, body = self._request(frame)
                if not await asyncio.to_thread(self._may_connect):
                    raise ValueError("off")
                await self._call(scope, body, send)
        except (WebSocketException, OSError):
            return
        except Exception as exc:
            logger.info("A public MCP request failed (%s)", type(exc).__name__)
        if not ended:
            with contextlib.suppress(WebSocketException, OSError):
                await socket.send(json.dumps({"t": "fail", "id": request_id}))

    def _request(self, frame: dict[str, Any]) -> tuple[Scope, bytes]:
        """Check a request of the relay and build its ASGI scope.

        The hosted relay checks the same rules, but this Mac does not trust it.

        Args:
            frame: The request.

        Returns:
            The scope and the body.

        Raises:
            ValueError: The path, the method or the size is not allowed.
        """
        method, path = frame["method"], frame["path"]
        body = base64.b64decode(frame["body"])
        if method not in ALLOWED.get(path, frozenset()) or len(body) > MAX_BODY_BYTES or self.base is None:
            raise ValueError("not allowed")
        headers = [
            (name.encode("latin-1"), value.encode("latin-1"))
            for name, value in frame["headers"]
            if name in REQUEST_HEADERS
        ]
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "root_path": "",
            "query_string": frame["query"].encode("latin-1"),
            "headers": [*headers, (b"host", b"127.0.0.1"), (b"content-length", str(len(body)).encode())],
            "client": (f"relay:{frame['caller']}", 0),
            "server": ("127.0.0.1", settings.port),
            PUBLIC_BASE_KEY: self.base,
        }
        return scope, body

    async def _call(self, scope: Scope, body: bytes, send: Callable[[Message], Any]) -> None:
        """Run a request through this app.

        Args:
            scope: The ASGI scope.
            body: The body.
            send: Takes the parts of the reply.
        """
        parts = [body]

        async def receive() -> Message:
            """Give the body once. A cancel of the task replaces the disconnect message.

            Returns:
                The body.
            """
            if not parts:
                await asyncio.Event().wait()
            return {"type": "http.request", "body": parts.pop(), "more_body": False}

        await self._app(scope, receive, send)


_connector: TunnelConnector | None = None


def public_base() -> str | None:
    """Return the public address of this Mac.

    Returns:
        ``https://<hosted api>/mac/<id>`` while connected, else ``None``.
    """
    return _connector.base if _connector is not None and _enabled() else None


def tunnel_status() -> dict[str, Any]:
    """Return the state of the public address, for ``GET /local/cli-mcp``.

    This can wait for the hosted backend, so do not call it on the event loop.

    Returns:
        ``{available, enabled, state, message}``. ``available`` is false when the hosted
        backend has no relay or this Mac has no Skynet account.
    """
    enabled = _enabled()
    connector = _connector
    if connector is None:
        return {"available": False, "enabled": enabled, "state": "off", "message": None}
    return {
        "available": connector.signed_in() and connector.relay_exists(),
        "enabled": enabled,
        "state": connector.state if enabled else "off",
        "message": connector.message if enabled else None,
    }


def set_tunnel_enabled(enabled: bool) -> None:
    """Turn the public address of this Mac on or off. Off closes it at once.

    Args:
        enabled: The switch.

    Raises:
        OSError: When the app has no state folder, or the file cannot be written.
    """
    path = _state_path()
    if path is None:
        raise OSError("the app has no state folder")
    with _lock:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
        new.replace(path)
    if _connector is not None:
        _connector.wake()


def mount_tunnel(app: FastAPI, *, job_store: Any) -> None:
    """Follow the switch while this Mac's app runs.

    Args:
        app: This Mac's app.
        job_store: The store with the local database engine.
    """
    app.router.lifespan_context = partial(_lifespan, job_store=job_store, parent=app.router.lifespan_context)


@asynccontextmanager
async def _lifespan(
    app: Any, *, job_store: Any, parent: Callable[[Any], AbstractAsyncContextManager[Any]]
) -> AsyncGenerator[Any]:
    """Run the connector with the app.

    Args:
        app: This Mac's app.
        job_store: The store with the local database engine.
        parent: The app's own lifespan.

    Yields:
        The state of the app's own lifespan.
    """
    global _connector
    async with parent(app) as state:
        connector = _connector = TunnelConnector(app, job_store)
        connector.start()
        try:
            yield state
        finally:
            _connector = None
            await connector.stop()
