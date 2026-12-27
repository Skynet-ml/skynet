"""Call the relay of the hosted server over HTTPS (SKY-1706).

This is the one file that knows routes and frames. SKY-1700 and SKY-1736 fix only some of it: a long SSE ``GET`` for
what comes, ``POST`` batches of at most 256 KB for what goes, the desktop link with the scope ``remote``, 45 seconds
of silence, the first list of removed phones, and the confirmations. The names in :class:`Routes`, the names of the
events and the fields of each body are this file's proposal. Compare them with the server before the first release.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine

from ...api.errors import DomainError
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
_MAX_REMOVED = 1_000
_MAX_ID_CHARS = 128
_TIMEOUT = httpx.Timeout(15.0, read=SILENCE_SECONDS)
_REFRESH_CODES = frozenset({"desktop.token_expired", "auth.invalid_token"})


@dataclass(frozen=True)
class Routes:
    """The paths of the server."""

    challenge: str = "/remote-control/computers/challenge"
    computers: str = "/remote-control/computers"
    events: str = "/remote-control/computers/{computer_id}/events"
    messages: str = "/remote-control/computers/{computer_id}/messages"
    phones: str = "/remote-control/computers/{computer_id}/phones"
    removed: str = "/remote-control/computers/{computer_id}/phones/removed"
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

    async def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Send one request, and one more time with a new token.

        Args:
            method: The HTTP verb.
            path: The path.
            body: The JSON body.

        Returns:
            The JSON answer.

        Raises:
            RelayError: The server refused it or did not answer.
        """
        token = await self._token()
        async with self._client() as client:
            for is_last in (False, True):
                try:
                    answer = await client.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"})
                except httpx.HTTPError:
                    raise RelayError("unreachable") from None
                if answer.is_success:
                    with suppress(ValueError):
                        value = answer.json()
                        return value if isinstance(value, dict) else {}
                    return {}
                code = _code(answer.content)
                if is_last or answer.status_code != 401 or code not in _REFRESH_CODES:
                    raise _refusal(answer.status_code, code)
                token = await self._token(token)
        raise RelayError("unreachable")

    async def _register(self) -> None:
        """Prove the key of this computer to the server, with a signature on its challenge."""
        key = await self._signing_key()
        challenge = await self._call("POST", self._routes.challenge, {})
        try:
            nonce = read_base64(challenge.get("challenge"))
        except RemoteControlError:
            raise RelayError("bad_answer") from None
        public_key = public_key_bytes(key)
        signed = canonical("skynet-remote/register", nonce, computer_id_for(public_key), public_key)
        body = {
            "computer_key": to_base64(public_key),
            "challenge": to_base64(nonce),
            "signature": to_base64(sign(key, signed)),
            "name": (platform.node().removesuffix(".local") or "Computer")[:100],
            "platform": {"Darwin": "macos", "Windows": "windows"}.get(platform.system(), "linux"),
        }
        await self._call("POST", self._routes.computers, body)

    async def frames(self) -> AsyncIterator[Frame]:
        """Prove the key, open the stream and read it until it ends.

        Yields:
            The frames.

        Raises:
            RelayError: The server refused the stream, was silent, or sent something wrong.
        """
        await self._register()
        path, token = await self._path(self._routes.events), await self._token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        if self._last_event_id is not None:
            headers["Last-Event-ID"] = self._last_event_id
        try:
            async with self._client() as client, client.stream("GET", path, headers=headers) as answer:
                if not answer.is_success:
                    # When the place in the stream is gone, the next try starts at the newest one.
                    self._last_event_id = None
                    raise _refusal(answer.status_code, "")
                async for name, data, event_id in read_events(answer.aiter_bytes()):
                    if event_id is not None:
                        self._last_event_id = event_id
                    frame = read_frame(name, data)
                    if frame is not None:
                        yield frame
        except httpx.HTTPError:
            raise RelayError("unreachable") from None

    async def post(self, batch_id: str, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Send texts to one receiver.

        Args:
            batch_id: Names the batch, so that a second try is no second message.
            kind: What ``to`` names.
            to: The phone or the pairing.
            texts: The texts.
        """
        body = {"batch_id": batch_id, f"{kind}_id": to, "messages": list(texts)}
        await self._call("POST", await self._path(self._routes.messages), body)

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

    async def add_phone(self, phone: PairedPhone) -> None:
        """Tell the server about a phone that the person allowed.

        Args:
            phone: The phone.
        """
        body = {
            "phone_id": phone.phone_id,
            "name": phone.name,
            "device_key": to_base64(phone.device_key),
            "command_key": to_base64(phone.command_key),
        }
        await self._call("POST", await self._path(self._routes.phones), body)

    async def confirm_removed(self, phone_ids: Sequence[str]) -> None:
        """Say that this computer removed the phones.

        Args:
            phone_ids: The phones.
        """
        await self._call("POST", await self._path(self._routes.removed), {"phone_ids": list(phone_ids)})

    async def keep_phones(self, phone_ids: Sequence[str]) -> None:
        """Say which phones are paired here.

        Args:
            phone_ids: All phones.
        """
        await self._call("PUT", await self._path(self._routes.phones), {"phone_ids": list(phone_ids)})

    async def signal(self, signal: Mapping[str, Any]) -> None:
        """Ask the server for a push.

        Args:
            signal: A value of ``SIGNAL``.
        """
        await self._call("POST", await self._path(self._routes.signals), signal)


def _code(body: bytes) -> str:
    """Read the code of a refusal.

    Args:
        body: The answer.

    Returns:
        The code, or an empty text.
    """
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return ""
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
    """Read one event of the relay.

    Args:
        name: The name of the event.
        data: Its JSON text.

    Returns:
        The frame, or ``None`` for one that this version does not know or that is wrong. A wrong list of removed
        phones is an error, because the connection must not go on without it.

    Raises:
        RelayError: The list of removed phones is wrong.
    """
    try:
        value = json.loads(data)
        if name == "removed":
            phone_ids = value["phone_ids"]
            if not isinstance(phone_ids, list) or len(phone_ids) > _MAX_REMOVED:
                raise RelayError("bad_event")
            return RemovedPhones(tuple(read_device_id(phone_id) for phone_id in phone_ids))
        if name == "session":
            return SessionWanted(read_device_id(value["phone_id"]))
        if name == "presence":
            return PhonePresence(read_device_id(value["phone_id"]), value["connected"] is True)
        if name in ("message", "pairing") and isinstance(value["text"], str) and len(value["text"]) <= MAX_WIRE_BYTES:
            if name == "message":
                return PhoneText(read_device_id(value["phone_id"]), value["text"])
            return PairingText(str(value["pairing_id"])[:_MAX_ID_CHARS], value["text"])
    except (ValueError, RecursionError, KeyError, TypeError, RemoteControlError):
        if name == "removed":
            raise RelayError("bad_event") from None
    return None
