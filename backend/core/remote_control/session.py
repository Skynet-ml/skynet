"""Encrypt messages between this computer and a phone that it paired.

Each session makes new keys from one-time keys of both sides, which the
computer key and the device key of the phone sign. The module does not know
which route carries the text. ``contracts/remote-control/README.md`` holds the
protocol. Python cannot erase memory, so "delete" here means that this module
drops its last reference to a key.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from .pairing import (
    COMPUTER,
    MAX_JSON_INTEGER,
    PHONE,
    SIGNATURE_BYTES,
    SUPPORTED_VERSIONS,
    Deadline,
    PairedPhone,
    RemoteControlError,
    _random_bytes,
    canonical,
    choose_version,
    computer_id_for,
    decode_wire,
    encode_wire,
    hkdf,
    load_public_key,
    phone_id_for,
    public_key_bytes,
    read_base64,
    read_device_id,
    read_exact,
    read_fields,
    read_integer,
    read_public_key,
    read_versions,
    sign,
    to_base64,
    verify_signature,
)

SESSION_ID_BYTES = 32
SESSION_SECONDS = 24 * 60 * 60
HANDSHAKE_SECONDS = 60
# The relay and the direct connection take at most 256 KB for one sealed message, and base64 makes a body a third larger.
MAX_BODY_BYTES = 190 * 1024
TAG_BYTES = 16
# The base64 of the largest body, and at least 2 KB for the header.
MAX_MESSAGE_WIRE_BYTES = 256 * 1024

_MESSAGE_TYPE = re.compile(r"[a-z_.]{1,64}")


def _new_one_time_key() -> ec.EllipticCurvePrivateKey:
    """Make a key for one session. The vector generator replaces this function.

    Returns:
        A new P-256 private key.
    """
    return ec.generate_private_key(ec.SECP256R1())


@dataclass(frozen=True, repr=False)
class SessionValues:
    """All values that both signatures and the traffic keys cover."""

    computer_versions: tuple[int, ...]
    phone_versions: tuple[int, ...]
    computer_id: str
    phone_id: str
    computer_key: bytes
    device_key: bytes
    command_key: bytes
    session_id: bytes
    computer_one_time_key: bytes
    phone_one_time_key: bytes

    @property
    def version(self) -> int:
        """Return the version that both sides use."""
        return choose_version(self.computer_versions, self.phone_versions)

    def transcript(self) -> bytes:
        """Encode all values in the order of the contract.

        Returns:
            The canonical transcript.
        """
        return canonical(
            "skynet-remote/session/transcript",
            COMPUTER,
            PHONE,
            self.computer_versions,
            self.phone_versions,
            self.version,
            self.computer_id,
            self.phone_id,
            self.computer_key,
            self.device_key,
            self.command_key,
            self.session_id,
            self.computer_one_time_key,
            self.phone_one_time_key,
        )

    def check_keys_differ(self) -> None:
        """Refuse a one-time key that is also another key of this session.

        Raises:
            RemoteControlError: ``reused_key``.
        """
        keys = {
            self.computer_key,
            self.device_key,
            self.command_key,
            self.computer_one_time_key,
            self.phone_one_time_key,
        }
        if len(keys) != 5:
            raise RemoteControlError("reused_key")


def signature_bytes(role: str, transcript: bytes) -> bytes:
    """Build the bytes that one role signs. A signature of one role never fits the other.

    Args:
        role: The role that signs.
        transcript: The session transcript.

    Returns:
        The canonical bytes.
    """
    return canonical("skynet-remote/session/signature", role, transcript)


def traffic_key(shared_secret: bytes, transcript: bytes, sender: str) -> bytes:
    """Make the key for one direction of one session.

    Args:
        shared_secret: The ECDH result, 32 bytes.
        transcript: The session transcript.
        sender: The role that encrypts with this key.

    Returns:
        A 32-byte key.
    """
    info = canonical("skynet-remote/session/traffic-key", sender)
    return hkdf(shared_secret, info, 32, hashlib.sha256(transcript).digest())


@dataclass(frozen=True)
class OpenedMessage:
    """A message that the other device made. ``missed`` counts the lost ones before it."""

    type: str
    body: bytes = field(repr=False)
    counter: int
    missed: int


class Session:
    """One open session. It ends after 24 hours, on removal or on :meth:`close`.

    Methods can run in different threads. The lock also makes sure that no two
    messages get the same nonce.
    """

    def __init__(
        self,
        values: SessionValues,
        role: str,
        shared_secret: bytes,
        deadline: Deadline,
        is_paired: Callable[[], bool],
    ) -> None:
        """Make the keys of both directions. Only a finished handshake calls this.

        Args:
            values: What both sides signed.
            role: The role of this side.
            shared_secret: The ECDH result.
            deadline: The end of the session, counted from the start of the handshake.
            is_paired: Tells if the other device is still paired now.
        """
        transcript = values.transcript()
        self._values = values
        self._role = role
        self._peer = PHONE if role == COMPUTER else COMPUTER
        self._send_key: ChaCha20Poly1305 | None = ChaCha20Poly1305(traffic_key(shared_secret, transcript, role))
        self._receive_key: ChaCha20Poly1305 | None = ChaCha20Poly1305(
            traffic_key(shared_secret, transcript, self._peer)
        )
        self._deadline = deadline
        self._is_paired = is_paired
        self._sent = 0
        self._received = 0
        self._end_code = "closed"
        self._lock = threading.RLock()

    @property
    def session_id(self) -> bytes:
        """Return the random id of this session."""
        return self._values.session_id

    @property
    def version(self) -> int:
        """Return the protocol version of this session."""
        return self._values.version

    def close(self) -> None:
        """Drop the keys. Every later use is refused."""
        self._end("closed")

    def is_expired(self) -> bool:
        """Tell if the time of the session is over, and drop its keys then.

        The module has no timer. The owner of the connection must call this
        regularly, or an idle session keeps its keys after 24 hours.

        Returns:
            ``True`` when the session ended because of its time.
        """
        with self._lock:
            if self._deadline.passed():
                self._end("expired")
            return self._end_code == "expired"

    def _end(self, code: str) -> None:
        """Drop the keys and keep the first reason.

        Args:
            code: The error code for each later use.
        """
        with self._lock:
            if self._send_key is not None:
                self._end_code = code
            self._send_key = self._receive_key = None

    def _keys(self) -> tuple[ChaCha20Poly1305, ChaCha20Poly1305]:
        """Return the keys if the session may still be used.

        Returns:
            The send key and the receive key.

        Raises:
            RemoteControlError: ``closed``, ``expired`` or ``removed``.
        """
        if not self.is_expired() and self._send_key is not None and not self._is_paired():
            self._end("removed")
        if self._send_key is None or self._receive_key is None:
            raise RemoteControlError(self._end_code)
        return self._send_key, self._receive_key

    def seal(self, message_type: str, body: bytes) -> str:
        """Encrypt one message for the other device.

        Args:
            message_type: Readable name of the message, such as ``chats.send``.
            body: At most 190 KB.

        Returns:
            The JSON text to send.

        Raises:
            RemoteControlError: The code says why. Nothing is sent.
        """
        with self._lock:
            key, _ = self._keys()
            if not _MESSAGE_TYPE.fullmatch(message_type):
                raise RemoteControlError("malformed")
            if len(body) > MAX_BODY_BYTES:
                raise RemoteControlError("too_large")
            if self._sent >= MAX_JSON_INTEGER:
                raise RemoteControlError("session_full")
            # Counts before the encryption, so an error can never free a used nonce.
            self._sent += 1
            counter = self._sent
            data = self._header_bytes(self._role, counter, message_type, len(body))
            box = key.encrypt(_nonce(counter), body, data)
        header = {
            "versions": self._versions(self._role),
            "computer_id": self._values.computer_id,
            "phone_id": self._values.phone_id,
            "session_id": to_base64(self._values.session_id),
            "counter": counter,
            "type": message_type,
            "size": len(body),
        }
        return encode_wire("session.message", {"header": header, "ciphertext": to_base64(box)})

    def open(self, text: str) -> OpenedMessage:
        """Check and decrypt one message from the other device.

        A refused message changes nothing, so a bad server cannot end a session
        with one changed byte.

        Args:
            text: The JSON text.

        Returns:
            The message, and how many before it did not arrive.

        Raises:
            RemoteControlError: The code says why.
        """
        with self._lock:
            _, key = self._keys()
            message = decode_wire(
                text,
                "session.message",
                {"header": lambda value: read_fields(value, _HEADER_READERS), "ciphertext": read_base64},
                MAX_MESSAGE_WIRE_BYTES,
            )
            header, box = message["header"], message["ciphertext"]
            if header["session_id"] != self._values.session_id:
                raise RemoteControlError("wrong_session")
            if header["computer_id"] != self._values.computer_id:
                raise RemoteControlError("wrong_computer")
            if header["phone_id"] != self._values.phone_id:
                raise RemoteControlError("wrong_phone")
            if header["versions"] != self._versions(self._peer):
                raise RemoteControlError("bad_message")
            if header["size"] > MAX_BODY_BYTES:
                raise RemoteControlError("too_large")
            if len(box) != header["size"] + TAG_BYTES or header["counter"] < 1:
                raise RemoteControlError("malformed")
            counter = header["counter"]
            if counter <= self._received:
                raise RemoteControlError("replayed")
            data = self._header_bytes(self._peer, counter, header["type"], header["size"])
            try:
                body = key.decrypt(_nonce(counter), box, data)
            except InvalidTag:
                raise RemoteControlError("bad_message") from None
            missed = counter - self._received - 1
            self._received = counter
            return OpenedMessage(type=header["type"], body=body, counter=counter, missed=missed)

    def _versions(self, sender: str) -> tuple[int, ...]:
        """Return the version list of one side.

        Args:
            sender: The role that sends the message.

        Returns:
            The versions.
        """
        return self._values.computer_versions if sender == COMPUTER else self._values.phone_versions

    def _header_bytes(self, sender: str, counter: int, message_type: str, size: int) -> bytes:
        """Build the bytes that the cipher authenticates but does not hide.

        Args:
            sender: The role that sends the message.
            counter: The number of the message in its direction.
            message_type: The readable message name.
            size: The number of bytes of the body.

        Returns:
            The canonical header.
        """
        return canonical(
            "skynet-remote/session/message",
            sender,
            self.version,
            self._versions(sender),
            self._values.computer_id,
            self._values.phone_id,
            self._values.session_id,
            counter,
            message_type,
            size,
        )


def _read_message_type(value: object) -> str:
    """Read a message name. This module does not know the list of names.

    Args:
        value: A decoded JSON value.

    Returns:
        The name.
    """
    if not isinstance(value, str) or not _MESSAGE_TYPE.fullmatch(value):
        raise RemoteControlError("malformed")
    return value


_HEADER_READERS = {
    "versions": read_versions,
    "computer_id": read_device_id,
    "phone_id": read_device_id,
    "session_id": read_exact(SESSION_ID_BYTES),
    "counter": read_integer,
    "type": _read_message_type,
    "size": read_integer,
}


def _nonce(counter: int) -> bytes:
    """Make the nonce of a message. Each key encrypts in one direction of one session only.

    Args:
        counter: The number of the message, from 1.

    Returns:
        4 zero bytes and the counter in 8 bytes.
    """
    return counter.to_bytes(12, "big")


class ComputerHandshake:
    """The computer side of the three messages that open one session.

    Each step works once. An error ends the handshake.
    """

    def __init__(
        self,
        computer_key: ec.EllipticCurvePrivateKey,
        phone: PairedPhone,
        is_paired: Callable[[PairedPhone], bool],
    ) -> None:
        """Prepare a session with one paired phone. The time limits start here.

        Args:
            computer_key: Private signing key of this computer.
            phone: The stored phone.
            is_paired: Tells if exactly this phone is still paired. The module
                asks again before each use of the session, so it must be fast.

        Raises:
            RemoteControlError: ``wrong_phone`` when the id does not match the
                stored keys.
        """
        load_public_key(phone.device_key)
        load_public_key(phone.command_key)
        if phone_id_for(phone.device_key, phone.command_key) != phone.phone_id:
            raise RemoteControlError("wrong_phone")
        self._computer_key = computer_key
        self._computer_public_key = public_key_bytes(computer_key)
        self._phone = phone
        self._is_paired = is_paired
        self._session_id = _random_bytes(SESSION_ID_BYTES)
        self._started = False
        self._one_time_key: ec.EllipticCurvePrivateKey | None = None
        self._answer_deadline = Deadline(HANDSHAKE_SECONDS)
        self._session_deadline = Deadline(SESSION_SECONDS)
        self._lock = threading.Lock()

    def hello(self) -> str:
        """Make message 1.

        Returns:
            The hello for the phone.

        Raises:
            RemoteControlError: ``wrong_state`` on a second call, or ``removed``.
        """
        with self._lock:
            if self._started:
                raise RemoteControlError("wrong_state")
            self._started = True
            self._check_paired()
            self._one_time_key = _new_one_time_key()
            return encode_wire(
                "session.hello",
                {
                    "versions": SUPPORTED_VERSIONS,
                    "computer_id": computer_id_for(self._computer_public_key),
                    "phone_id": self._phone.phone_id,
                    "session_id": to_base64(self._session_id),
                    "one_time_key": to_base64(public_key_bytes(self._one_time_key)),
                },
            )

    def finish(self, text: str) -> tuple[str, Session]:
        """Check message 2, make message 3 and open the session.

        Args:
            text: The answer from the phone.

        Returns:
            The finish message for the phone, and the session.

        Raises:
            RemoteControlError: The code says why. The handshake is over.
        """
        with self._lock:
            one_time_key, self._one_time_key = self._one_time_key, None
        if one_time_key is None:
            raise RemoteControlError("wrong_state")
        if self._answer_deadline.passed():
            raise RemoteControlError("expired")
        self._check_paired()
        message = decode_wire(
            text,
            "session.answer",
            {
                "versions": read_versions,
                "session_id": read_exact(SESSION_ID_BYTES),
                "one_time_key": read_public_key,
                "signature": read_exact(SIGNATURE_BYTES),
            },
        )
        if message["session_id"] != self._session_id:
            raise RemoteControlError("wrong_session")
        values = SessionValues(
            computer_versions=SUPPORTED_VERSIONS,
            phone_versions=message["versions"],
            computer_id=computer_id_for(self._computer_public_key),
            phone_id=self._phone.phone_id,
            computer_key=self._computer_public_key,
            device_key=self._phone.device_key,
            command_key=self._phone.command_key,
            session_id=self._session_id,
            computer_one_time_key=public_key_bytes(one_time_key),
            phone_one_time_key=message["one_time_key"],
        )
        values.check_keys_differ()
        transcript = values.transcript()
        verify_signature(self._phone.device_key, message["signature"], signature_bytes(PHONE, transcript))
        finish = encode_wire(
            "session.finish",
            {
                "session_id": to_base64(self._session_id),
                "signature": to_base64(sign(self._computer_key, signature_bytes(COMPUTER, transcript))),
            },
        )
        shared_secret = one_time_key.exchange(ec.ECDH(), load_public_key(values.phone_one_time_key))
        phone, is_paired = self._phone, self._is_paired
        return finish, Session(values, COMPUTER, shared_secret, self._session_deadline, lambda: is_paired(phone))

    def _check_paired(self) -> None:
        """Refuse a phone that a person removed.

        Raises:
            RemoteControlError: ``removed``.
        """
        if not self._is_paired(self._phone):
            raise RemoteControlError("removed")
