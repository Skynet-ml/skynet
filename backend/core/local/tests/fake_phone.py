"""A relay in memory and the phone side of phone control, for the tests of the bridge (SKY-1706).

The phone uses the phone side of the vector generators, so it shares no code with the bridge. All keys are test keys.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec

from ...remote_control import pairing, protocol
from ...remote_control.pairing import PairedPhone
from ...remote_control.tests.test_protocol import phone as phone_side
from ..remote.relay import QUEUE_FULL, Frame, PhoneText, Receiver, RelayError, RemovedPhones, SessionWanted

base = phone_side.base


class FakeRelay:
    """The server. It keeps what the computer posts, and gives the frames that a test pushes."""

    def __init__(self) -> None:
        """Start with no connection."""
        self.connections = 0
        self.removed: tuple[str, ...] = ()
        self.confirmed: list[str] = []
        self.kept: list[list[str]] = []
        self.signals: list[dict[str, Any]] = []
        self.offers: dict[str, str] = {}
        self.closed_offers: list[str] = []
        self.added: list[PairedPhone] = []
        self.added_links: list[str] = []
        self.times_off = 0
        # Why the server refuses a push signal now: ``None`` after a registration.
        self.refusal: str | None = "remote.computer_not_found"
        self.refuses_phones = False
        self.is_down = False
        self.frames_in: asyncio.Queue[Frame | None] = asyncio.Queue()
        self.posted: defaultdict[str, asyncio.Queue[str]] = defaultdict(asyncio.Queue)
        # How often the mailbox of a receiver is still full, and the receivers with no mailbox.
        self.full: dict[str, int] = {}
        self.gone: set[str] = set()

    async def frames(self) -> AsyncIterator[Frame]:
        """Give the list of removed phones, then each pushed frame. ``None`` cuts the connection."""
        self.connections += 1
        if self.is_down:
            raise RelayError("unreachable")
        self.refusal = None
        yield RemovedPhones(self.removed)
        while (frame := await self.frames_in.get()) is not None:
            yield frame

    async def post(self, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Take a batch one time."""
        if self.is_down:
            raise RelayError("unreachable")
        if self.full.get(to, 0):
            self.full[to] -= 1
            raise RelayError(QUEUE_FULL)
        if to in self.gone:
            raise RelayError("remote.offline", final=True)
        for text in texts:
            assert len(text) <= protocol.MAX_WIRE_BYTES
            self.posted[to].put_nowait(text)

    async def open_offer(self, offer_id: str, offer: str) -> None:
        """Keep an offer."""
        self.offers[offer_id] = offer

    async def close_offer(self, offer_id: str) -> None:
        """Note the end of an offer."""
        self.closed_offers.append(offer_id)

    async def add_phone(self, phone: PairedPhone, phone_link_id: str) -> None:
        """Keep a new phone, or refuse the sixth one."""
        if self.refuses_phones:
            raise RelayError("remote.too_many_phones", final=True)
        self.added.append(phone)
        self.added_links.append(phone_link_id)

    async def turn_off(self) -> None:
        """Count a turn-off."""
        self.times_off += 1
        self.refusal = "remote.phone_control_off"

    async def confirm_removed(self, phone_ids: Sequence[str]) -> None:
        """Note the confirmation."""
        self.confirmed.extend(phone_ids)

    async def signal(self, signal: Mapping[str, Any]) -> None:
        """Keep a push signal, or refuse it as the real route does."""
        if self.refusal is not None:
            raise RelayError(self.refusal, final=True)
        self.signals.append(dict(signal))

    async def keep_phones(self, phone_ids: Sequence[str]) -> None:
        """Note the list of the computer."""
        self.kept.append(list(phone_ids))


class FakePhone:
    """One phone with its keys."""

    def __init__(
        self,
        relay: FakeRelay,
        name: str = "Test phone",
        device_key: ec.EllipticCurvePrivateKey = base.DEVICE_KEY,
        command_key: ec.EllipticCurvePrivateKey = base.COMMAND_KEY,
    ) -> None:
        """Take the keys.

        Args:
            relay: The way to the computer.
            name: The name.
            device_key: The key that signs with no question.
            command_key: The key that needs the person.
        """
        self.relay = relay
        self.name = name
        self.keys = {protocol.DEVICE_KEY: device_key, protocol.COMMAND_KEY: command_key}
        public = [pairing.public_key_bytes(key) for key in (device_key, command_key)]
        self.id = pairing.phone_id_for(public[0], public[1])
        self.paired = PairedPhone(self.id, name, base.ACCOUNT, public[0], public[1])
        self.session: Any = None
        self.counter = 0
        self.sequence = 0
        self.parts: list[bytes] = []
        self.ready: dict[str, Any] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []

    async def text(self) -> str:
        """Wait for the next text of the computer."""
        return await asyncio.wait_for(self.relay.posted[self.id].get(), 10)

    def push(self, text: str) -> None:
        """Send a text to the computer.

        Args:
            text: The text.
        """
        self.relay.frames_in.put_nowait(PhoneText(self.id, text))

    async def connect(self) -> FakePhone:
        """Open a session, and read the first message."""
        self.relay.frames_in.put_nowait(SessionWanted(self.id))
        handshake = base.PhoneHandshake(
            ec.generate_private_key(ec.SECP256R1()), self.keys[protocol.DEVICE_KEY], self.keys[protocol.COMMAND_KEY]
        )
        self.push(handshake.answer(await self.text()))
        self.session = handshake.finish(await self.text())
        self.counter = self.sequence = 0
        await self.read()
        return self

    async def read(self) -> str:
        """Read one whole message.

        Returns:
            Its kind.
        """
        while True:
            message = self.session.open(await self.text())
            count = int.from_bytes(message.body[4:8], "big")
            self.parts.append(message.body[8:])
            assert int.from_bytes(message.body[:4], "big") == len(self.parts)
            if len(self.parts) == count:
                break
        line, _, body = b"".join(self.parts).partition(b"\n")
        self.parts = []
        head, value = json.loads(line), json.loads(body)
        if message.type == "remote.ready":
            self.ready = value
        elif message.type == "remote.result":
            self.results[head["command_id"]] = {**head, "body": value}
        else:
            signed = protocol.events_bytes(
                1, phone_side.COMPUTER_ID, self.id, self.session.session_id, head["sequence"], body
            )
            key = pairing.public_key_bytes(base.COMPUTER_KEY)
            pairing.verify_signature(key, pairing.read_base64(head["signature"]), signed)
            assert head["sequence"] == self.sequence + 1
            self.sequence += 1
            self.events += value["events"]
        return message.type

    def command(
        self, command_type: str, body: Mapping[str, Any] | None = None, command_id: bytes | None = None, **ids: Any
    ) -> str:
        """Sign and send a command.

        Args:
            command_type: Its name.
            body: Its body.
            command_id: The id of a repeat.
            **ids: ``chat``, ``turn`` and ``call``.

        Returns:
            The id of the command.
        """
        self.counter += 1
        chosen = command_id or secrets.token_bytes(16)
        data = phone_side.command(
            command_type,
            dict(body or {}),
            ids=ids,
            key=self.keys[protocol.COMMANDS[command_type].key],
            signed={"phone_id": self.id, "session_id": self.session.session_id},
            command_id=chosen,
            counter=self.counter,
            expires_at=int(time.time() * 1000) + 60_000,
        )
        self.push(self.session.seal(command_type, data))
        return pairing.to_base64(chosen)

    async def result(self, command_id: str) -> dict[str, Any]:
        """Read until the answer to a command is here.

        Args:
            command_id: The id.

        Returns:
            The head and the body.
        """
        while command_id not in self.results:
            await self.read()
        return self.results.pop(command_id)

    async def ask(self, command_type: str, body: Mapping[str, Any] | None = None, **more: Any) -> dict[str, Any]:
        """Send a command and wait for its answer.

        Args:
            command_type: Its name.
            body: Its body.
            **more: As :meth:`command`.

        Returns:
            The head and the body.
        """
        return await self.result(self.command(command_type, body, **more))

    async def event(self, event_type: str) -> dict[str, Any]:
        """Read until an event of a type is here, and take it and each one before it.

        Args:
            event_type: The type.

        Returns:
            The event.
        """
        while True:
            for index, event in enumerate(self.events):
                if event["type"] == event_type:
                    del self.events[: index + 1]
                    return event
            await self.read()
