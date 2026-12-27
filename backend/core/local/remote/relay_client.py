"""Call the relay and the list of devices of the hosted server over HTTPS (SKY-1706).

This is the one file that knows routes and frames. **Fixed** by SKY-1736: the proof of the key, the list of phones, a new
phone, a confirmed removal and the turn-off. **Fixed** by SKY-1700: the two paths of the relay, the names of the events,
``Last-Event-ID`` with ``410``, a batch at least every 45 seconds, and ``phone_link_id`` with a pairing message.
**Not fixed yet**, so a proposal of this file: the fields of a batch and of each event, how an offer comes to the phones,
and the route for push signals.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine

from ...api.errors import DomainError
from ...api.routers.local_hosted_link import _mac_name
from ...config import settings
from ...remote_control.pairing import (
    PairedPhone,
    RemoteControlError,
    canonical,
    computer_id_for,
    public_key_bytes,
    read_base64,
    read_device_id,
    sign,
    to_base64,
)
from ...remote_control.protocol import MAX_WIRE_BYTES
from .. import hosted_link
from . import computer_key
from .relay import (
    SILENCE_SECONDS,
    Frame,
    PairingText,
    PhoneText,
    Receiver,
    RelayError,
    RemovedPhones,
    SessionWanted,
)

logger = logging.getLogger(__name__)

# One encrypted text in JSON, with room for the names around it.
MAX_EVENT_BYTES = 2 * MAX_WIRE_BYTES + 4096
MAX_ANSWER_BYTES = 1024 * 1024
_MAX_PHONES = 1_000
_MAX_ID_CHARS = 128
_MAX_NAME_CHARS = 128
# The server takes a computer for offline after 45 seconds with no batch, also when the stream is open.
BEAT_SECONDS = 15.0
# The direct route needs a list that is not old, and a connection can live for days.
LIST_SECONDS = 60 * 60.0
_UNKNOWN_COMPUTER = "remote.computer_not_found"
_PLATFORMS = {"Darwin": "mac", "Windows": "windows"}
# A frame with its place in the stream, or how the connection ended.
_Item = tuple[Frame | None, str | None] | RelayError | None
_TIMEOUT = httpx.Timeout(15.0, read=SILENCE_SECONDS)
_REFRESH_CODES = frozenset({"desktop.token_expired", "auth.invalid_token"})


@dataclass(frozen=True)
class Routes:
    """The paths of the server."""

    link: str = "/desktop/v1/whoami"
    challenge: str = "/remote-control/challenge"
    computers: str = "/remote-control/computers"
    off: str = "/remote-control/computers/{computer_id}/off"
    phones: str = "/remote-control/computers/{computer_id}/phones"
    commands: str = "/remote-control/computers/{computer_id}/commands"
    events: str = "/remote-control/computers/{computer_id}/events"
    # Not fixed yet.
    signals: str = "/remote-control/computers/{computer_id}/signals"
    pairings: str = "/remote-control/computers/{computer_id}/pairings"


class HostedRelay:
    """The :class:`~.relay.Transport` over the hosted server."""

    def __init__(
        self,
        engine: Engine,
        username: str,
        *,
        routes: Routes = Routes(),
        make_transport: Callable[[], httpx.AsyncBaseTransport | None] = lambda: None,
    ) -> None:
        """Prepare the client. It connects only when the bridge calls it.

        Args:
            engine: The local database, with the desktop link.
            username: The local user.
            routes: The paths.
            make_transport: Gives the HTTP transport. Tests give a fake one.
        """
        self._engine = engine
        self._username = username
        self._routes = routes
        self._make_transport = make_transport
        self._last_event_id: str | None = None
        self._key: ec.EllipticCurvePrivateKey | None = None
        # The server allows 60 challenges an hour, so not each connection proves the key again.
        self._is_proved = False
        # The server names a pairing in a path with its own id, not with the phone id.
        self._pairing_ids: dict[str, str] = {}

    async def _signing_key(self) -> ec.EllipticCurvePrivateKey:
        """Return the key of this computer."""
        if self._key is None:
            self._key = await asyncio.to_thread(computer_key.signing_key, self._engine, self._username)
        return self._key

    async def _path(self, template: str) -> str:
        """Fill the id of this computer into a path.

        Args:
            template: The path of :class:`Routes`.

        Returns:
            The path.
        """
        return template.format(computer_id=computer_id_for(public_key_bytes(await self._signing_key())))

    async def _token(self, stale: str | None = None) -> str:
        """Return the desktop access token.

        Args:
            stale: The token that the server refused, or ``None``.

        Returns:
            The token.

        Raises:
            RelayError: The computer is not signed in, or the server gives no new token.
        """
        try:
            if stale is None:
                return await asyncio.to_thread(hosted_link.access_token, self._engine, self._username)
            return await asyncio.to_thread(
                hosted_link.refresh_after, self._engine, self._username, stale_access_token=stale
            )
        except DomainError as error:
            raise RelayError(error.code) from None

    def _client(self) -> httpx.AsyncClient:
        """Return an HTTP client for the server.

        Raises:
            RelayError: The build has no server.
        """
        if not settings.hosted_api_url:
            raise RelayError("not_configured")
        return httpx.AsyncClient(
            base_url=settings.hosted_api_url, timeout=_TIMEOUT, transport=self._make_transport(), follow_redirects=False
        )

    async def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        """Send one request, and one more time with a new token.

        Args:
            method: The HTTP verb.
            path: The path.
            body: The JSON body.

        Returns:
            The JSON answer, or ``None`` for one that is not JSON.

        Raises:
            RelayError: The server refused it, did not answer or answered too much.
        """
        token = await self._token()
        async with self._client() as client:
            for is_last in (False, True):
                headers = {"Authorization": f"Bearer {token}"}
                try:
                    async with client.stream(method, path, json=body, headers=headers) as answer:
                        content = await _read_all(answer)
                except httpx.HTTPError:
                    raise RelayError("unreachable") from None
                if answer.is_success:
                    return _json(content)
                code = _code(content)
                if code == _UNKNOWN_COMPUTER:
                    # Another link, or phone control is off there: the next connection proves the key again.
                    self._is_proved = False
                if is_last or answer.status_code != 401 or code not in _REFRESH_CODES:
                    raise _refusal(answer.status_code, code)
                token = await self._token(token)
        raise RelayError("unreachable")

    async def _register(self) -> None:
        """Prove the key of this computer to the server, which turns phone control on there.

        Raises:
            RelayError: The server refused, or it does not take this kind of computer.
        """
        system = _PLATFORMS.get(platform.system())
        if system is None:
            raise RelayError("unsupported_platform", final=True)
        key = await self._signing_key()
        who, challenge = await self._call("GET", self._routes.link), await self._call("POST", self._routes.challenge)
        try:
            link_id = who["link_id"]
            nonce = read_base64(challenge["challenge"])
            public_key = public_key_bytes(key)
            signed = canonical("skynet-remote/server/register", nonce, computer_id_for(public_key), link_id)
        except (KeyError, TypeError, ValueError, RemoteControlError):
            raise RelayError("bad_answer") from None
        body = {
            "challenge": challenge["challenge"],
            "public_key": to_base64(public_key),
            "signature": to_base64(sign(key, signed)),
            "name": _plain_name(await asyncio.to_thread(_mac_name)),
            "platform": system,
        }
        await self._call("POST", self._routes.computers, body)
        self._is_proved = True

    async def _removed(self) -> RemovedPhones:
        """Read the list of phones, and find the ones that this computer must remove.

        Returns:
            The full list of removed phones.

        Raises:
            RelayError: The list is wrong. The connection must not go on without it.
        """
        rows = await self._call("GET", await self._path(self._routes.phones))
        if not isinstance(rows, list) or len(rows) > _MAX_PHONES:
            raise RelayError("bad_answer")
        found: dict[str, str] = {}
        removed: list[str] = []
        for row in rows:
            try:
                phone_id = read_device_id(row["phone_id"])
                found[phone_id] = _read_pairing_id(row["id"])
                if not isinstance(row["removed"], bool):
                    raise RelayError("bad_answer")
            except (KeyError, TypeError, ValueError, RemoteControlError):
                raise RelayError("bad_answer") from None
            if row["removed"]:
                removed.append(phone_id)
        self._pairing_ids = found
        return RemovedPhones(tuple(removed))

    async def frames(self) -> AsyncIterator[Frame]:
        """Prove the key, open the stream and read it until it ends, and stay online in the meantime.

        Yields:
            The frames.

        Raises:
            RelayError: The server refused the stream, was silent, or sent something wrong.
        """
        if not self._is_proved:
            await self._register()
        # One place: a stream that is faster than the bridge waits.
        waiting: asyncio.Queue[_Item] = asyncio.Queue(maxsize=1)
        is_ready = asyncio.Event()

        async def run(work: Coroutine[Any, Any, None]) -> None:
            """Do one part of the connection, and end the connection with it.

            Args:
                work: The part.
            """
            end: RelayError | None = None
            try:
                await work
            except RelayError as error:
                end = error
            except Exception as error:
                # Without the text: it can quote what the relay sent.
                end = RelayError("unreachable" if isinstance(error, httpx.HTTPError) else type(error).__name__)
            await waiting.put(end)

        parts = (self._read_stream(waiting, is_ready), self._stay_online(waiting, is_ready))
        tasks = [asyncio.create_task(run(part)) for part in parts]
        try:
            while (item := await waiting.get()) is not None:
                if isinstance(item, RelayError):
                    raise item
                frame, event_id = item
                if event_id is not None:
                    # Only now: the bridge never gets a frame that still waits when the connection ends, so the relay
                    # must send that one again.
                    self._last_event_id = event_id
                if frame is not None:
                    yield frame
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _read_stream(self, waiting: asyncio.Queue[_Item], is_ready: asyncio.Event) -> None:
        """Read the stream of commands to its end.

        Args:
            waiting: Gets the frames.
            is_ready: Set after the first list of removed phones.
        """
        path, token = await self._path(self._routes.commands), await self._token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        if self._last_event_id is not None:
            headers["Last-Event-ID"] = self._last_event_id
        async with self._client() as client, client.stream("GET", path, headers=headers) as answer:
            if not answer.is_success:
                code = _code(await _read_all(answer))
                if answer.status_code == 410:
                    # The place in the stream is gone. The next try has no id, and starts at the newest command.
                    self._last_event_id = None
                if code == _UNKNOWN_COMPUTER:
                    self._is_proved = False
                raise _refusal(answer.status_code, code)
            async for name, data, event_id in read_events(answer.aiter_bytes()):
                frame: Frame | None = None
                if name in ("ready", "removed_phones"):
                    # The event only says that the list changed. The list of the registry has both ids of each phone.
                    frame = await self._removed()
                elif name == "closed":
                    raise RelayError(_code(data.encode()) or "closed")
                else:
                    frame = read_frame(name, data)
                if frame is not None or event_id is not None:
                    await waiting.put((frame, event_id))
                if isinstance(frame, RemovedPhones):
                    is_ready.set()

    async def _stay_online(self, waiting: asyncio.Queue[_Item], is_ready: asyncio.Event) -> None:
        """Send an empty batch every few seconds, and read the list of removed phones each hour.

        Args:
            waiting: Gets the list.
            is_ready: Set when the stream is ready.
        """
        await is_ready.wait()
        listed = time.monotonic()
        while True:
            try:
                await self._send_batch({"batch_id": uuid4().hex, "messages": []})
            except RelayError as error:
                if error.final:
                    raise
                logger.info("The relay did not hear that this computer is online (%s)", error.code)
            await asyncio.sleep(BEAT_SECONDS)
            if time.monotonic() - listed >= LIST_SECONDS:
                await waiting.put((await self._removed(), None))
                listed = time.monotonic()

    async def _send_batch(self, body: Mapping[str, Any]) -> None:
        """Send a batch to the relay.

        Args:
            body: Its ``batch_id`` and its messages. The names of the fields are not fixed yet.
        """
        await self._call("POST", await self._path(self._routes.events), body)

    async def post(self, batch_id: str, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Send texts to one receiver.

        Args:
            batch_id: Names the batch, so that a second try is no second message.
            kind: What ``to`` names.
            to: The phone or the pairing.
            texts: The texts.
        """
        await self._send_batch({"batch_id": batch_id, f"{kind}_id": to, "messages": list(texts)})

    async def turn_off(self) -> None:
        """Turn phone control off at the server. Only a new proof of the key turns it on again."""
        self._is_proved = False
        self._last_event_id = None
        await self._call("POST", await self._path(self._routes.off))

    async def open_pairing(self, pairing_id: str, offer: str) -> None:
        """Let the phones of the account read an offer.

        Args:
            pairing_id: Names the pairing.
            offer: Message 1.
        """
        body = {"pairing_id": pairing_id, "offer": offer}
        await self._call("POST", await self._path(self._routes.pairings), body)

    async def close_pairing(self, pairing_id: str) -> None:
        """End a pairing.

        Args:
            pairing_id: The pairing.
        """
        await self._call("DELETE", f"{await self._path(self._routes.pairings)}/{quote(pairing_id, safe='')}")

    async def add_phone(self, phone: PairedPhone, phone_link_id: str) -> None:
        """Tell the server about a phone that the person allowed.

        Args:
            phone: The phone.
            phone_link_id: The sign-in of the phone, from the server's own pairing message.
        """
        body = {
            "phone_link_id": phone_link_id,
            "name": phone.name,
            "device_public_key": to_base64(phone.device_key),
            "command_public_key": to_base64(phone.command_key),
        }
        answer = await self._call("POST", await self._path(self._routes.phones), body)
        try:
            self._pairing_ids[phone.phone_id] = _read_pairing_id(answer["id"])
        except (KeyError, TypeError, ValueError):
            raise RelayError("bad_answer") from None

    async def confirm_removed(self, phone_ids: Sequence[str]) -> None:
        """Say that this computer removed the phones. A removal can also start here.

        Args:
            phone_ids: The phones.
        """
        for phone_id in phone_ids:
            pairing_id = self._pairing_ids.get(phone_id)
            if pairing_id is None:
                continue
            path = f"{await self._path(self._routes.phones)}/{quote(pairing_id, safe='')}/removed"
            try:
                await self._call("POST", path)
            except RelayError as error:
                if error.code != "remote.phone_not_found":
                    raise
            self._pairing_ids.pop(phone_id, None)

    async def keep_phones(self, phone_ids: Sequence[str]) -> None:
        """Say which phones are paired here, so that the server ends the pairing of each other one.

        Args:
            phone_ids: All phones.
        """
        await self.confirm_removed([phone_id for phone_id in self._pairing_ids if phone_id not in phone_ids])

    async def signal(self, signal: Mapping[str, Any]) -> None:
        """Ask the server for a push.

        Args:
            signal: A value of ``SIGNAL``.
        """
        await self._call("POST", await self._path(self._routes.signals), signal)


async def _read_all(answer: httpx.Response) -> bytes:
    """Read an answer that is not a stream, with a limit.

    Args:
        answer: The open answer.

    Returns:
        Its bytes.

    Raises:
        RelayError: It is too large.
    """
    content = bytearray()
    async for chunk in answer.aiter_bytes():
        content += chunk
        if len(content) > MAX_ANSWER_BYTES:
            raise RelayError("too_large")
    return bytes(content)


def _json(content: bytes) -> Any:
    """Read a JSON answer.

    Args:
        content: The bytes.

    Returns:
        The value, or ``None``.
    """
    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        return None


def _read_pairing_id(value: object) -> str:
    """Read the id that the server gives to a pairing.

    Args:
        value: The value from an answer.

    Returns:
        The id.

    Raises:
        ValueError: It has another form.
    """
    if not isinstance(value, str) or not value or len(value) > _MAX_ID_CHARS or not value.isascii():
        raise ValueError("A pairing id has another form.")
    return value


def _plain_name(name: str) -> str:
    """Leave out of the name of the computer what the server refuses.

    Args:
        name: The name from the system settings.

    Returns:
        At most 128 visible characters.
    """
    shown = "".join(char for char in name if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"})
    return shown.strip()[:_MAX_NAME_CHARS].strip() or "Computer"


def _code(body: bytes) -> str:
    """Read the code of a refusal.

    Args:
        body: The answer.

    Returns:
        The code, or an empty text.
    """
    value = _json(body)
    code = value.get("code") if isinstance(value, dict) else None
    # Only the form of a code goes to the log.
    return (
        code if isinstance(code, str) and len(code) <= 64 and code.replace(".", "").replace("_", "").isalnum() else ""
    )


def _refusal(status: int, code: str) -> RelayError:
    """Build the error of a refused call.

    Args:
        status: The HTTP status.
        code: The code of the server.

    Returns:
        The error. A refusal of the call itself is final. A limit, a lost sign-in and an error of the server can pass.
    """
    return RelayError(code or f"http_{status}", final=400 <= status < 500 and status not in (401, 408, 425, 429))


async def read_events(chunks: AsyncIterator[bytes]) -> AsyncIterator[tuple[str, str, str | None]]:
    """Read Server-Sent Events with a limit for each one.

    Args:
        chunks: The bytes of the stream.

    Yields:
        The name, the data and the id of each event.

    Raises:
        RelayError: An event is too large or is not UTF-8.
    """
    waiting = bytearray()
    name, event_id = "message", None
    data: list[str] = []
    size = 0
    async for chunk in chunks:
        waiting += chunk
        while (end := waiting.find(b"\n")) >= 0:
            try:
                line = waiting[:end].decode().removesuffix("\r")
            except UnicodeDecodeError:
                raise RelayError("bad_event") from None
            del waiting[: end + 1]
            size += len(line)
            if size > MAX_EVENT_BYTES:
                raise RelayError("too_large")
            if not line:
                if data:
                    yield name, "\n".join(data), event_id
                name, event_id, data, size = "message", None, [], 0
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                name = value
            elif field == "data":
                data.append(value)
            elif field == "id" and len(value) <= _MAX_ID_CHARS and value.isascii() and value.isprintable():
                event_id = value
        if len(waiting) > MAX_EVENT_BYTES:
            raise RelayError("too_large")


def read_frame(name: str, data: str) -> Frame | None:
    """Read one event of the relay about a phone or a pairing.

    Args:
        name: The name of the event.
        data: Its JSON text. The names of its fields are not fixed yet.

    Returns:
        The frame, or ``None`` for one that this version does not know or that is wrong.
    """
    value = _json(data.encode("utf-8", "replace"))
    try:
        if name == "phone_connected":
            return SessionWanted(read_device_id(value["phone_id"]))
        if name == "message" and isinstance(value["text"], str) and len(value["text"]) <= MAX_WIRE_BYTES:
            if "phone_link_id" not in value:
                return PhoneText(read_device_id(value["phone_id"]), value["text"])
            ids = _read_pairing_id(value["pairing_id"]), _read_pairing_id(value["phone_link_id"])
            return PairingText(ids[0], value["text"], ids[1])
    except (ValueError, KeyError, TypeError, RemoteControlError):
        pass
    return None
