"""Pair a phone with this computer, one code at a time (SKY-1706).

The relay carries the messages, and :class:`~core.remote_control.pairing.ComputerPairing` checks them. The person
answers in a native dialog of the desktop app: :func:`~.policy.ask_phone` keeps the question, and only a correct proof
stores the phone. The phone hears "allowed" after it is stored, never before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Engine

from ...remote_control.pairing import (
    MAX_WRONG_TRIES,
    SECRET_SECONDS,
    ComputerPairing,
    PairedPhone,
    RemoteControlError,
)
from . import dialog_proof, policy
from .relay import RelayConnection, RelayError

logger = logging.getLogger(__name__)

PairingState = Literal["waiting", "asking", "paired", "refused", "expired", "failed"]
# Texts that are no request do not count as tries. A relay that sends many of them ends the pairing.
_MAX_MESSAGES = 30
# An account has few phones. A relay that names more changes nothing.
_MAX_PHONES = 10
# The pairing module counts these as guesses, and refuses each request after the last one.
_GUESS_CODES = frozenset({"bad_mac", "update_phone", "update_computer"})
_FINAL_CODES = frozenset({"used", "too_many_tries", "expired", "wrong_account", "wrong_computer", "bad_commitment"})

# What the screen shows for a pairing that nobody knows.
_UNKNOWN = {"state": "expired", "change_id": None, "phone_name": None, "code": None}


@dataclass(eq=False)
class Pairing:
    """One code and its state."""

    code: ComputerPairing = field(repr=False)
    # Message 1, the same for each phone that waits.
    offer: str = field(repr=False)
    expires_at: int
    ends: float
    id: str = field(default_factory=lambda: uuid4().hex)
    state: PairingState = "waiting"
    change_id: str | None = None
    phone_name: str | None = None
    digits: str | None = field(default=None, repr=False)
    messages: int = 0
    guesses: int = 0
    # The sign-in of the phone whose request was right. The relay names it, and only the server uses it.
    phone_link_id: str = ""
    # What ``allow`` gave: the phone and the message for it. The message goes out after the phone is stored.
    allowed: tuple[PairedPhone, str] | None = field(default=None, repr=False)

    def view(self) -> dict[str, Any]:
        """Return the state for the settings screen."""
        # The screen opens the dialog with the id of the change, so it hears of the question after the id is there.
        is_early = self.state == "asking" and self.change_id is None
        if is_early:
            return {**_UNKNOWN, "state": "waiting"}
        return {
            "state": self.state,
            "change_id": self.change_id,
            "phone_name": self.phone_name,
            "code": self.digits,
        }


class Pairings:
    """The pairing that is open now. A new one ends the old one. All methods are for the event loop."""

    def __init__(self, engine: Engine, relay: RelayConnection, on_paired: Callable[[], None]) -> None:
        """Start with no pairing.

        Args:
            engine: The local database.
            relay: The connection to the relay.
            on_paired: Called after a new phone is stored.
        """
        self._engine = engine
        self._relay = relay
        self._on_paired = on_paired
        self._now: Pairing | None = None
        self._username = ""
        # The sign-ins of the phones that want to pair. One that is gone gets no offer, and that is no error.
        self._phones: OrderedDict[str, None] = OrderedDict()

    @property
    def open_id(self) -> str:
        """Return the id of the last pairing, or an empty text. Safe to read from any thread."""
        now = self._now
        return now.id if now is not None else ""

    def start(self, username: str, computer_key: bytes, account: str) -> dict[str, Any]:
        """Make a new code.

        Args:
            username: The local user.
            computer_key: The public signing key of this computer.
            account: The account that is signed in.

        Returns:
            ``id``, ``qr_text``, ``typing_code`` and ``expires_at`` in Unix seconds.
        """
        self.end("expired")
        code = ComputerPairing(computer_key, account)
        now = Pairing(code, code.offer(), int(time.time()) + SECRET_SECONDS, time.monotonic() + SECRET_SECONDS)
        self._now = now
        self._username = username
        # A phone can wait already, because its person opened the screen first.
        for phone_link_id in self._phones:
            self._relay.send("pairing", phone_link_id, [now.offer])
        return {
            "id": now.id,
            "qr_text": code.qr_text,
            "typing_code": code.typing_code,
            "expires_at": now.expires_at,
        }

    def wanted(self, phone_link_id: str) -> None:
        """Send the offer to a phone that wants to pair, now or as soon as there is a code.

        Args:
            phone_link_id: The sign-in of the phone.
        """
        self._phones.pop(phone_link_id, None)
        self._phones[phone_link_id] = None
        if len(self._phones) > _MAX_PHONES:
            self._phones.popitem(last=False)
        now = self._now
        if now is not None and now.state == "waiting" and not self._late(now):
            self._relay.send("pairing", phone_link_id, [now.offer])

    @staticmethod
    def _late(now: Pairing) -> bool:
        """Tell whether the time of the code is over, by one of the two clocks.

        Args:
            now: The pairing.

        Returns:
            True after 5 minutes.
        """
        return time.time() >= now.expires_at or time.monotonic() >= now.ends

    def view(self, pairing_id: str) -> dict[str, Any]:
        """Return the state of a pairing.

        Args:
            pairing_id: Its id.

        Returns:
            The state. An unknown pairing is ``expired``.
        """
        now = self._now
        if now is None or now.id != pairing_id:
            return dict(_UNKNOWN)
        if now.state == "waiting" and self._late(now):
            self._finish(now, "expired")
        return now.view()

    def end(self, state: PairingState = "refused", pairing_id: str | None = None) -> None:
        """End the open pairing, and the question about it.

        Args:
            state: What the settings screen shows then.
            pairing_id: End only this one. ``None`` ends any.
        """
        now = self._now
        if now is None or (pairing_id is not None and now.id != pairing_id):
            return
        if now.state == "asking" and now.change_id is not None and now.allowed is None:
            # The change calls ``refuse``, which tells the phone.
            dialog_proof.drop(self._username, now.change_id)
        if now.state in ("waiting", "asking"):
            self._finish(now, state)

    def _finish(self, now: Pairing, state: PairingState) -> None:
        """Set the last state. The server forgets the offer after its own 5 minutes.

        Args:
            now: The pairing.
            state: The state.
        """
        now.state = state
        now.digits = None

    def expects(self) -> bool:
        """Tell whether a message of a phone can change something.

        Returns:
            False without an open code, and after the request of a phone.
        """
        return self._now is not None and self._now.state == "waiting"

    async def receive(self, phone_link_id: str, text: str) -> None:
        """Take a message of the phone.

        Args:
            phone_link_id: The sign-in of the phone that the relay names.
            text: The message.
        """
        now = self._now
        if now is None or not self.expects():
            return
        now.messages += 1
        if _is_for_another_offer(text, now.offer):
            # A phone can answer the offer of an earlier code late. That is no try of this code, and only a flood of
            # it ends the pairing.
            if now.messages >= _MAX_MESSAGES:
                self._finish(now, "failed")
            return
        try:
            request = now.code.receive_request(text)
        except RemoteControlError as error:
            logger.info("A pairing request was refused (%s)", error.code)
            now.guesses += error.code in _GUESS_CODES
            is_over = now.guesses >= MAX_WRONG_TRIES or now.messages >= _MAX_MESSAGES
            if error.code in _FINAL_CODES or is_over:
                self._finish(now, "expired" if error.code == "expired" else "failed")
            return
        now.state = "asking"
        now.phone_link_id = phone_link_id
        now.phone_name, now.digits = request.phone_name, request.digits
        loop = asyncio.get_running_loop()

        def allow() -> PairedPhone:
            """End the pairing. Only a correct proof leads here.

            Returns:
                The phone.
            """
            now.allowed = now.code.allow()
            return now.allowed[0]

        def refuse() -> None:
            """Tell the phone. It runs in any thread, without a wait."""
            loop.call_soon_threadsafe(self._refused, now)

        try:
            waiting = await asyncio.to_thread(
                policy.ask_phone, self._engine, self._username, request, allow=allow, refuse=refuse
            )
        except Exception as error:
            # ``refuse`` does not run then. The usual reasons: phone control went off, or there is no desktop app.
            logger.warning("A pairing failed (%s)", type(error).__name__)
            self._refused(now, "failed")
            return
        now.change_id = waiting.id
        if now is not self._now or now.state != "asking":
            dialog_proof.drop(self._username, waiting.id)
            return
        self._relay.send("pairing", now.phone_link_id, [request.reveal])

    def _refused(self, now: Pairing, state: PairingState = "refused") -> None:
        """Send the refusal when no phone was stored.

        Args:
            now: The pairing.
            state: What the settings screen shows.
        """
        if now.state == "paired":
            return
        try:
            self._relay.send("pairing", now.phone_link_id, [now.code.refuse()])
        except RemoteControlError:
            # The answer was given already, or its time is over. The phone then waits for its own limit.
            logger.info("A pairing ended with no answer to the phone")
        if now.state == "asking":
            self._finish(now, state)

    async def confirmed(self, phone_id: str) -> None:
        """Tell the server and the phone, after the phone is stored.

        Args:
            phone_id: The phone of the change that the person allowed.
        """
        now = self._now
        if now is None or now.allowed is None or now.allowed[0].phone_id != phone_id:
            return
        phone, result = now.allowed
        try:
            await self._relay.transport.add_phone(phone, now.phone_link_id)
        except RelayError as error:
            # The server does not pass a message of a phone that it does not know.
            logger.warning("The server did not take a new phone (%s)", error.code)
            await asyncio.to_thread(policy.remove_phone, self._engine, self._username, phone_id)
            self._finish(now, "failed")
            self._on_paired()
            return
        self._relay.send("pairing", now.phone_link_id, [result])
        now.allowed = None
        self._finish(now, "paired")
        self._on_paired()


def _is_for_another_offer(text: str, offer: str) -> bool:
    """Tell whether a request answers another offer than the open one.

    Args:
        text: The message of a phone. It can be anything.
        offer: The open offer.

    Returns:
        False also for a text that is no request, which the pairing then refuses.
    """
    try:
        commitment = json.loads(text)["commitment"]
    except (ValueError, RecursionError, KeyError, TypeError):
        return False
    return commitment != json.loads(offer)["commitment"]
