"""Async client for the local chat engine (``adapter/src/headless.ts``).

The engine listens on 127.0.0.1 only. The desktop app gives its port and token to the backend.
Never send the token to a browser.
"""

import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import TracebackType
from typing import Any, ClassVar, Self
from urllib.parse import quote

import httpx

from ..paired_access import may_sign_out

# A new worktree or a rewind can take minutes, and a call is never repeated by itself.
_CALL_TIMEOUT = httpx.Timeout(300.0, connect=5.0)
# The engine sends a heartbeat every 15 seconds, so 60 silent seconds mean a dead stream.
_STREAM_TIMEOUT = httpx.Timeout(60.0, connect=5.0)


# The adapter gives a change of a permission mode the same reason.
NOT_SENT = "not_sent"


class T3EngineError(Exception):
    """An error answer of the engine. Subclasses name the codes that a caller can act on."""

    codes: ClassVar[tuple[str, ...]] = ()

    def __init__(self, code: str, message: str, t3_tag: str | None = None, reason: str | None = None) -> None:
        """Store the parts of the error answer.

        Args:
            code: The error code of the engine, for example ``refused``.
            message: The text for a person.
            t3_tag: The name of T3's own error, when T3 gave one.
            reason: A machine-readable reason, when the method has several.
        """
        super().__init__(message)
        self.code = code
        self.message = message
        self.t3_tag = t3_tag
        self.reason = reason


class T3DisconnectedError(T3EngineError):
    """The call was not sent, or its answer was lost. Read the state before a new try.

    The reason :data:`NOT_SENT` tells that it changed nothing.
    """

    codes = ("disconnected",)


class T3RefusedError(T3EngineError):
    """T3 answered with an error."""

    codes = ("refused",)


class T3InvalidError(T3EngineError):
    """The arguments are not acceptable, or the request is too large."""

    codes = ("invalid", "too_large")


class T3NotFoundError(T3EngineError):
    """The chat, the session or the method does not exist."""

    codes = ("not_found",)


class T3UnsupportedError(T3EngineError):
    """T3, this provider or this version of the adapter cannot do it."""

    codes = ("unsupported", "not_implemented")


class T3AuthError(T3EngineError):
    """The engine does not accept this token or this kind of client."""

    codes = ("unauthorized", "forbidden")


_ERRORS = {code: kind for kind in T3EngineError.__subclasses__() for code in kind.codes}


class T3Client:
    """One connection pool to one engine. Safe for many concurrent calls and streams."""

    def __init__(self, base_url: str, token: str) -> None:
        """Create the client. It opens no connection yet.

        Args:
            base_url: The engine address, for example ``http://127.0.0.1:51234``.
            token: The bearer token that the engine got at its start.
        """
        self._http = httpx.AsyncClient(
            base_url=f"{base_url}/v1/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=_CALL_TIMEOUT,
            # Each open chat holds one connection, and the default pool stops at 100.
            limits=httpx.Limits(max_connections=None),
            # A proxy from the environment would see the token and could not reach this address.
            trust_env=False,
        )

    async def __aenter__(self) -> Self:
        """Return the client itself."""
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        """Close the client.

        Args:
            kind: The type of the error that ended the block, if any.
            error: The error that ended the block, if any.
            trace: The traceback of that error, if any.
        """
        await self.close()

    @property
    def closed(self) -> bool:
        """Tell whether the client is closed. It never opens again."""
        return self._http.is_closed

    async def close(self) -> None:
        """Close all connections. Open streams end with an error."""
        await self._http.aclose()

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Call one method of the adapter, for example ``call("turns", "stop", chat_id)``.

        Args:
            group: The group in ``LocalChat``, for example ``threads``.
            method: The method in that group.
            *args: The arguments as JSON values. ``bytes`` become base64, as attachments need.

        Returns:
            The JSON result, or ``None`` for a method without a result.

        Raises:
            T3EngineError: The engine refused the call or is not reachable.
        """
        if self.closed:
            raise T3DisconnectedError("disconnected", "The chat engine stopped.", reason=NOT_SENT)
        try:
            response = await self._http.post(_path(group, method), content=_encode(args), headers=_rights())
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise T3DisconnectedError(
                "disconnected", f"No connection to the chat engine: {error!r}", reason=NOT_SENT
            ) from error
        except httpx.TransportError as error:
            raise T3DisconnectedError("disconnected", f"No answer from the chat engine: {error!r}") from error
        if response.is_success:
            return response.json()["result"]
        raise _error(response.content, response.status_code)

    async def call_session(self, session_id: str, method: str, *args: Any) -> None:
        """Call a method of an open session, for example ``reply`` of a sign-in or ``write`` of a terminal.

        Args:
            session_id: The ``id`` from the first line of ``open_session``.
            method: The method of the session.
            *args: The arguments as JSON values.

        Raises:
            T3EngineError: The session is over, or the engine refused the call.
        """
        await self.call("session", f"{session_id}/{method}", *args)

    def stream(self, chat_id: str) -> AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]]:
        """Follow one chat: ``async with client.stream(chat_id) as updates: async for update in updates``.

        A ``snapshot`` update replaces all that came before it. It can come again at any time.

        Args:
            chat_id: The chat to follow.

        Returns:
            A context manager with the updates. Its end closes the stream in the engine.
        """
        return self._lines("GET", _path("stream", chat_id))

    def watch(
        self, name: str, chat_id: str | None = None, repository: str | None = None
    ) -> AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]]:
        """Follow a list or a state. Each line is ``{"type": "value", "value": ...}`` with the full new value.

        Args:
            name: ``threads``, ``providers`` or ``connection``. For one chat: ``worktrees`` or ``suggestions``.
                A suggestion is ``{"turnId": ..., "text": ...}``, or ``None`` when there is none now.
            chat_id: The chat, for a watch of one chat.
            repository: For ``git``, one repository below the folder of the chat.

        Returns:
            A context manager with the lines.
        """
        return self._lines("GET", _path("watch", name, *(part for part in (chat_id, repository) if part is not None)))

    def open_session(
        self, group: str, method: str, *args: Any
    ) -> AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]]:
        """Start ``providers.signIn`` or ``terminal.open`` and follow it.

        The first line is ``{"type": "session", "id": ...}``. The end of the block cancels the sign-in
        or detaches the terminal.

        Args:
            group: ``providers`` or ``terminal``.
            method: ``signIn`` or ``open``.
            *args: The arguments as JSON values.

        Returns:
            A context manager with the lines.
        """
        return self._lines("POST", _path(group, method), _encode(args))

    @asynccontextmanager
    async def _lines(
        self, method: str, path: str, content: bytes | None = None
    ) -> AsyncGenerator[AsyncIterator[dict[str, Any]], None]:
        """Open one NDJSON answer.

        Args:
            method: The HTTP method.
            path: The path below ``/v1/``.
            content: The request body, if any.

        Yields:
            The iterator over the lines.
        """
        request = self._http.build_request(method, path, content=content, headers=_rights(), timeout=_STREAM_TIMEOUT)
        try:
            response = await self._http.send(request, stream=True)
        except httpx.TransportError as error:
            raise T3DisconnectedError("disconnected", f"No answer from the chat engine: {error!r}") from error
        try:
            if not response.is_success:
                try:
                    body = await response.aread()
                except httpx.TransportError as error:
                    raise T3DisconnectedError("disconnected", f"No answer from the chat engine: {error!r}") from error
                raise _error(body, response.status_code)
            yield _read_lines(response)
        finally:
            await response.aclose()


async def _read_lines(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield the lines of one answer without the heartbeats.

    Args:
        response: The open answer.

    Yields:
        Each line as a dictionary.

    Raises:
        T3EngineError: The stream sent an error line, or the connection broke.
    """
    # Not ``aiter_lines``: it also splits at characters such as U+2028, which JSON strings may hold.
    pending = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            start = len(pending)
            pending += chunk
            if pending.find(b"\n", start) < 0:
                continue
            *complete, rest = pending.split(b"\n")
            pending = rest
            for raw in complete:
                line = json.loads(raw)
                if line["type"] == "error":
                    raise _typed(line["error"])
                if line["type"] != "heartbeat":
                    yield line
    except httpx.TransportError as error:
        raise T3DisconnectedError("disconnected", f"The chat stream broke: {error!r}") from error


def _rights() -> dict[str, str]:
    """Tell the engine when the call is for a browser that may not sign an account out.

    Returns:
        The header, or nothing for the user's own window.
    """
    return {} if may_sign_out.get() else {"x-skynet-no-sign-out": "1"}


def _path(*parts: str) -> str:
    """Join path parts. An id can hold any character; only a session call has its own ``/``.

    Args:
        *parts: The parts below ``/v1/``.

    Returns:
        The escaped path.
    """
    safe = "/" if parts[0] == "session" else ""
    return "/".join(quote(part, safe=safe) for part in parts)


def _encode(args: tuple[Any, ...]) -> bytes:
    """Encode the arguments as a JSON array.

    Args:
        args: The arguments of the call.

    Returns:
        The request body.
    """
    return json.dumps(args, default=_to_base64).encode()


def _to_base64(value: Any) -> str:
    """Encode bytes for JSON.

    Args:
        value: A value that JSON does not know.

    Returns:
        The base64 text.

    Raises:
        TypeError: The value is not bytes.
    """
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    message = f"{type(value).__name__} is not a JSON value"
    raise TypeError(message)


def _error(body: bytes, status: int) -> T3EngineError:
    """Read an error answer.

    Args:
        body: The answer body.
        status: The HTTP status, for an answer that is not from the engine.

    Returns:
        The typed error.
    """
    try:
        return _typed(json.loads(body)["error"])
    except (ValueError, KeyError, TypeError):
        return T3EngineError("internal", f"The chat engine answered with HTTP {status}.")


def _typed(error: dict[str, Any]) -> T3EngineError:
    """Choose the error class for an error object.

    Args:
        error: The ``error`` object of an answer or a line.

    Returns:
        The typed error.
    """
    return _ERRORS.get(error["code"], T3EngineError)(error["code"], error["message"], error.get("t3Tag"), error.get("reason"))
