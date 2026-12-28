"""Call the relay and the list of devices of the hosted server over HTTPS (SKY-1706).

This is the one file that knows routes and frames. SKY-1736 fixes the calls of the registry, and SKY-1700 the ones of
the relay (``contracts/remote-control/relay.md``).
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
from ...remote_control.protocol import MAX_WIRE_BYTES, signal_message
from .. import hosted_link
from . import computer_key
from .relay import (
    SILENCE_SECONDS,
    Frame,
    PairingText,
    PhonePresence,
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
# The server does not know this computer on this link, or thinks that phone control is off. A new proof helps.
_UNPROVED_CODES = frozenset({"remote.computer_not_found", "remote.phone_control_off"})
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
    offers: str = "/remote-control/computers/{computer_id}/offers"
    signals: str = "/remote-control/computers/{computer_id}/signals"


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
        # By phone id: the id of the pairing at the server, which its paths have.
        self._server_ids: dict[str, str] = {}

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
                if code in _UNPROVED_CODES:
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
        before = dict(self._server_ids)
        rows = await self._call("GET", await self._path(self._routes.phones))
        if not isinstance(rows, list) or len(rows) > _MAX_PHONES:
            raise RelayError("bad_answer")
        found: dict[str, str] = {}
        removed: list[str] = []
        for row in rows:
            try:
                phone_id = read_device_id(row["phone_id"])
                found[phone_id] = _read_server_id(row["id"])
                if not isinstance(row["removed"], bool):
                    raise RelayError("bad_answer")
            except (KeyError, TypeError, ValueError, RemoteControlError):
                raise RelayError("bad_answer") from None
            if row["removed"]:
                removed.append(phone_id)
        # The server can make the list before it stores a phone that paired during the request.
        added = {phone_id: ids for phone_id, ids in self._server_ids.items() if before.get(phone_id) != ids}
        self._server_ids = found | added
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
                if code in _UNPROVED_CODES:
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
                await self._call("POST", await self._path(self._routes.events), {"messages": []})
            except RelayError as error:
                if error.final:
                    raise
                logger.info("The relay did not hear that this computer is online (%s)", error.code)
            await asyncio.sleep(BEAT_SECONDS)
            if time.monotonic() - listed >= LIST_SECONDS:
                await waiting.put((await self._removed(), None))
                listed = time.monotonic()

    async def post(self, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Send texts to one receiver.

        Args:
            kind: What ``to`` names.
            to: The phone id, or the sign-in of a phone that pairs.
            texts: The texts.

        Raises:
            RelayError: ``QUEUE_FULL`` when the phone must read first.
        """
        name = "phone_id" if kind == "phone" else "phone_link_id"
        await self._call("POST", await self._path(self._routes.events), {"messages": list(texts), name: to})

    async def open_offer(self, offer_id: str, offer: str) -> None:
        """Let the phones of the account read an offer.

        Args:
            offer_id: Names the offer.
            offer: Message 1.
        """
        await self._call("POST", await self._path(self._routes.offers), {"offer_id": offer_id, "offer": offer})

    async def close_offer(self, offer_id: str) -> None:
        """End an offer.

        Args:
            offer_id: The offer.
        """
        await self._call("DELETE", f"{await self._path(self._routes.offers)}/{quote(offer_id, safe='')}")

    async def turn_off(self) -> None:
        """Turn phone control off at the server. Only a new proof of the key turns it on again."""
        self._is_proved = False
        self._last_event_id = None
        await self._call("POST", await self._path(self._routes.off))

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
            self._server_ids[phone.phone_id] = _read_server_id(answer["id"])
        except (KeyError, TypeError, ValueError):
            raise RelayError("bad_answer") from None

    async def confirm_removed(self, phone_ids: Sequence[str]) -> None:
        """Say that this computer removed the phones. A removal can also start here.

        Args:
            phone_ids: The phones.
        """
        for phone_id in phone_ids:
            known = self._server_ids.get(phone_id)
            if known is None:
                continue
            path = f"{await self._path(self._routes.phones)}/{quote(known, safe='')}/removed"
            try:
                await self._call("POST", path)
            except RelayError as error:
                if error.code != "remote.phone_not_found":
                    raise
            self._server_ids.pop(phone_id, None)

    async def keep_phones(self, phone_ids: Sequence[str]) -> None:
        """Say which phones are paired here, so that the server ends the pairing of each other one.

        Args:
            phone_ids: All phones.
        """
        await self._call("PUT", await self._path(self._routes.phones), {"phone_ids": list(phone_ids)})

    async def signal(self, signal: Mapping[str, Any]) -> None:
        """Sign a signal with the key of this computer, and ask the server for a push.

        Args:
            signal: A value of ``SIGNAL``.

        Raises:
            RelayError: The server refused it, or did not answer.
        """
        key, who = await self._signing_key(), await self._call("GET", self._routes.link)
        try:
            signed = signal_message(signal, computer_id_for(public_key_bytes(key)), who["link_id"])
        except (KeyError, TypeError, ValueError):
            raise RelayError("bad_answer") from None
        body = {**signal, "signature": to_base64(sign(key, signed))}
        await self._call("POST", await self._path(self._routes.signals), body)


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


def _read_server_id(value: object) -> str:
    """Read the id that the server gives to a pairing or to the sign-in of a phone.

    Args:
        value: The value from an answer.

    Returns:
        The id.

    Raises:
        ValueError: It has another form.
    """
    if not isinstance(value, str) or not value or len(value) > _MAX_ID_CHARS or not value.isascii():
        raise ValueError("An id of the server has another form.")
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
    return _clean_code(value.get("code") if isinstance(value, dict) else None)


def _clean_code(code: object) -> str:
    """Let only the form of a code go to the log.

    Args:
        code: The value from the server.

    Returns:
        The code, or an empty text.
    """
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
    """Read one event of the relay about a phone or an offer.

    Args:
        name: The name of the event.
        data: Its JSON text.

    Returns:
        The frame, or ``None`` for one that this version does not know or that is wrong.
    """
    value = _json(data.encode("utf-8", "replace"))
    try:
        if name == "phone_connected":
            return SessionWanted(read_device_id(value["phone_id"]))
        if name == "presence" and isinstance(value["connected"], bool):
            return PhonePresence(read_device_id(value["phone_id"]), value["connected"])
        if name == "message" and isinstance(value["text"], str) and len(value["text"]) <= MAX_WIRE_BYTES:
            if "offer_id" not in value:
                return PhoneText(read_device_id(value["phone_id"]), value["text"])
            ids = _read_server_id(value["offer_id"]), _read_server_id(value["phone_link_id"])
            return PairingText(*ids, value["text"])
    except (ValueError, KeyError, TypeError, RemoteControlError):
        pass
    return None
