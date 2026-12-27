"""Pair a phone with this computer through a server that nobody has to trust.

This is the computer side of the four pairing messages, and the byte forms,
key checks and strict JSON decoder that :mod:`core.remote_control.session`
also uses. ``contracts/remote-control/README.md`` holds the protocol and the
threats. The Swift package reads the same test vectors, so a change to a byte
form or an error code here must change there too.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NoReturn

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

SUPPORTED_VERSIONS = (1,)
SECRET_BYTES = 16
SECRET_SECONDS = 5 * 60
ANSWER_SECONDS = 5 * 60
MAX_WRONG_TRIES = 5
NONCE_BYTES = 32
PUBLIC_KEY_BYTES = 65
SIGNATURE_BYTES = 64
MAX_ACCOUNT_BYTES = 256
MAX_PHONE_NAME_CHARACTERS = 64
MAX_VERSIONS = 16
MAX_VERSION = 65535
# A JSON number above this loses digits in decoders that use a double.
MAX_JSON_INTEGER = 2**53 - 1
MAX_HANDSHAKE_WIRE_BYTES = 8 * 1024

COMPUTER = "computer"
PHONE = "phone"

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_BASE64URL = re.compile(r"[A-Za-z0-9_-]*")
_DEVICE_ID = re.compile(r"[a-z2-7]{32}")
# Cn (unassigned) is allowed: the phone can know a newer Unicode version.
_REFUSED_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})
# All that Unicode shows as nothing (Default_Ignorable_Code_Point, also where it has no character yet) and the empty
# Braille cell, except the categories above. ``PairingCode.swift`` has a copy.
_BLANK_IN_NAME = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u2800\u3164\ufe00-\ufe0f\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]"
)

# Module names, so that the vector generator can make them repeatable.
_random_bytes = secrets.token_bytes
_signature_algorithm = ec.ECDSA(hashes.SHA256())


class RemoteControlError(Exception):
    """A refused step. ``code`` is the same string in Python and in Swift."""

    def __init__(self, code: str) -> None:
        """Store the code.

        Args:
            code: One of the error codes in the contract README.
        """
        super().__init__(code)
        self.code = code


class Deadline:
    """A time limit that no single clock can extend.

    The monotonic clock can stop while the computer sleeps, and a person can
    set the wall clock back. The limit ends when either clock reaches it.
    """

    def __init__(self, seconds: float) -> None:
        """Start the limit now.

        Args:
            seconds: How long the limit lasts.
        """
        self._seconds = seconds
        self._monotonic = time.monotonic()
        self._wall = time.time()

    def passed(self) -> bool:
        """Tell if the limit is over.

        Returns:
            ``True`` from the first moment that is not allowed.
        """
        return time.monotonic() - self._monotonic >= self._seconds or time.time() - self._wall >= self._seconds


def canonical(label: str, *fields: bytes | str | int | Sequence[int]) -> bytes:
    """Build the only byte form that is signed, MACed, hashed or authenticated.

    Args:
        label: ASCII purpose label, different for each use.
        *fields: Bytes, text (UTF-8), a number (8 bytes) or a list of numbers.

    Returns:
        The label, then each field with a 4-byte length. A list is a 4-byte
        count and then each item as a field.
    """
    out = bytearray(label.encode("ascii"))
    for value in fields:
        if isinstance(value, (bytes, str, int)):
            out += _field(value)
        else:
            out += len(value).to_bytes(4, "big")
            for item in value:
                out += _field(item)
    return bytes(out)


def _field(value: bytes | str | int) -> bytes:
    """Encode one field with its length.

    Args:
        value: Bytes, text or a number.

    Returns:
        A 4-byte big-endian length and the bytes.
    """
    if isinstance(value, str):
        value = value.encode()
    elif isinstance(value, int):
        value = value.to_bytes(8, "big")
    return len(value).to_bytes(4, "big") + value


def hkdf(secret: bytes, info: bytes, size: int, salt: bytes | None = None) -> bytes:
    """Derive bytes with HKDF-SHA256.

    Args:
        secret: Input key material.
        info: Canonical purpose bytes.
        size: Number of bytes to make.
        salt: Optional salt.

    Returns:
        The derived bytes.
    """
    return HKDF(algorithm=hashes.SHA256(), length=size, salt=salt, info=info).derive(secret)


def _malformed(*_: object) -> NoReturn:
    """Refuse a value, also as a ``json.loads`` hook.

    Raises:
        RemoteControlError: Always, with ``malformed``.
    """
    raise RemoteControlError("malformed")


def _json_integer(text: str) -> int:
    """Read a JSON number that every decoder reads in the same way.

    Args:
        text: The digits from the JSON text.

    Returns:
        A number from 0 to ``MAX_JSON_INTEGER``.
    """
    if text.startswith("-") or len(text) > 16 or int(text) > MAX_JSON_INTEGER:
        _malformed()
    return int(text)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse an object that names a key twice.

    Args:
        pairs: The keys and values in the order of the text.

    Returns:
        The object.
    """
    value = dict(pairs)
    if len(value) != len(pairs):
        _malformed()
    return value


Reader = Callable[[Any], Any]


def read_fields(value: object, readers: Mapping[str, Reader]) -> dict[str, Any]:
    """Read an object that has exactly the named fields.

    Args:
        value: A decoded JSON value.
        readers: One reader for each field.

    Returns:
        The checked values by field name.
    """
    if not isinstance(value, dict) or value.keys() != readers.keys():
        _malformed()
    return {name: read(value[name]) for name, read in readers.items()}


def decode_wire(
    text: str, kind: str, readers: Mapping[str, Reader], limit: int = MAX_HANDSHAKE_WIRE_BYTES
) -> dict[str, Any]:
    """Decode one message and refuse each form that another decoder could read differently.

    Args:
        text: The JSON text from the other device.
        kind: The one message kind that is expected now.
        readers: One reader for each field besides ``kind``.
        limit: Largest number of UTF-8 bytes.

    Returns:
        The checked values by field name.

    Raises:
        RemoteControlError: ``too_large``, ``malformed`` or ``bad_key``.
    """
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        _malformed()
    if size > limit:
        raise RemoteControlError("too_large")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_int=_json_integer,
            parse_float=_malformed,
            parse_constant=_malformed,
        )
    except (ValueError, RecursionError):
        _malformed()
    fields = read_fields(value, {"kind": lambda found: found == kind or _malformed(), **readers})
    del fields["kind"]
    return fields


def encode_wire(kind: str, fields: Mapping[str, object]) -> str:
    """Encode one message.

    Args:
        kind: The message kind.
        fields: JSON values, with bytes already in base64url.

    Returns:
        The JSON text.
    """
    return json.dumps({"kind": kind, **fields}, separators=(",", ":"))


def to_base64(value: bytes) -> str:
    """Encode bytes as base64url with no padding.

    Args:
        value: The bytes.

    Returns:
        The text.
    """
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def read_base64(value: object) -> bytes:
    """Read base64url and refuse padding and unused bits that are not zero.

    Args:
        value: A decoded JSON value.

    Returns:
        The bytes.
    """
    if not isinstance(value, str) or not _BASE64URL.fullmatch(value):
        _malformed()
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error:
        _malformed()
    if to_base64(raw) != value:
        _malformed()
    return raw


def read_exact(size: int) -> Reader:
    """Make a reader for base64url bytes of one length.

    Args:
        size: The only allowed number of bytes.

    Returns:
        The reader.
    """

    def read(value: object) -> bytes:
        """Read the bytes and check their length.

        Args:
            value: A decoded JSON value.

        Returns:
            The bytes.
        """
        raw = read_base64(value)
        return raw if len(raw) == size else _malformed()

    return read


def read_integer(value: object) -> int:
    """Read a number. ``True`` is a Python ``int`` but not a JSON number.

    Args:
        value: A decoded JSON value.

    Returns:
        The number.
    """
    return value if type(value) is int else _malformed()


def read_versions(value: object) -> tuple[int, ...]:
    """Read a version list: 1 to 16 numbers that only go up.

    Args:
        value: A decoded JSON value.

    Returns:
        The versions.
    """
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_VERSIONS:
        _malformed()
    versions = tuple(read_integer(item) for item in value)
    if versions[0] < 1 or versions[-1] > MAX_VERSION or list(versions) != sorted(set(versions)):
        _malformed()
    return versions


def read_device_id(value: object) -> str:
    """Read a computer id or a phone id.

    Args:
        value: A decoded JSON value.

    Returns:
        The id.
    """
    return value if isinstance(value, str) and _DEVICE_ID.fullmatch(value) else _malformed()


def read_public_key(value: object) -> bytes:
    """Read a P-256 public key and check that it is on the curve.

    Args:
        value: A decoded JSON value.

    Returns:
        The 65-byte uncompressed form.
    """
    raw = read_exact(PUBLIC_KEY_BYTES)(value)
    load_public_key(raw)
    return raw


def _read_account(value: object) -> str:
    """Read an account name as opaque text.

    Args:
        value: A decoded JSON value.

    Returns:
        The account.
    """
    if not isinstance(value, str):
        _malformed()
    try:
        size = len(value.encode())
    except UnicodeEncodeError:
        _malformed()
    return value if 1 <= size <= MAX_ACCOUNT_BYTES else _malformed()


def _read_phone_name(value: object) -> str:
    """Read the name that the person sees next to "Allow".

    Control and direction characters could make the question on the screen
    read as something else, so a name that has one is refused.

    Args:
        value: A decoded JSON value.

    Returns:
        The name.
    """
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_PHONE_NAME_CHARACTERS
        or value != value.strip(" ")
        or any(_is_refused_in_name(character) for character in value)
        or all(character == " " or unicodedata.category(character).startswith("M") for character in value)
        or unicodedata.normalize("NFC", value) != value
    ):
        _malformed()
    return value


def read_phone_name(value: object) -> str:
    """Read a phone name in the only form that a pairing accepts, for a caller outside this package.

    Args:
        value: The name.

    Returns:
        The same name.

    Raises:
        RemoteControlError: ``malformed`` for every other form.
    """
    return _read_phone_name(value)


def _is_refused_in_name(character: str) -> bool:
    """Tell if a phone name must not hold a character.

    Args:
        character: One code point.

    Returns:
        ``True`` for control, format, private and blank characters and for
        every space but U+0020.
    """
    category = unicodedata.category(character)
    return (
        category in _REFUSED_NAME_CATEGORIES
        or (category == "Zs" and character != " ")
        or _BLANK_IN_NAME.fullmatch(character) is not None
    )


def load_public_key(raw: bytes) -> ec.EllipticCurvePublicKey:
    """Load an uncompressed P-256 key.

    Args:
        raw: The 65-byte X9.63 form.

    Returns:
        The key.

    Raises:
        RemoteControlError: ``bad_key`` when it is another form or not on the curve.
    """
    if len(raw) != PUBLIC_KEY_BYTES or raw[0] != 4:
        raise RemoteControlError("bad_key")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError:
        raise RemoteControlError("bad_key") from None


def public_key_bytes(key: ec.EllipticCurvePrivateKey) -> bytes:
    """Return the public half of a P-256 key.

    Args:
        key: The private key.

    Returns:
        The 65-byte X9.63 form.

    Raises:
        RemoteControlError: ``bad_key`` when the key is on another curve.
    """
    if not isinstance(key.curve, ec.SECP256R1):
        raise RemoteControlError("bad_key")
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def sign(key: ec.EllipticCurvePrivateKey, data: bytes) -> bytes:
    """Sign canonical bytes with ECDSA P-256 and SHA-256.

    Args:
        key: The private key.
        data: The bytes from :func:`canonical`.

    Returns:
        ``r`` and ``s``, 32 bytes each.
    """
    r, s = decode_dss_signature(key.sign(data, _signature_algorithm))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify_signature(public_key: bytes, signature: bytes, data: bytes) -> None:
    """Check an ECDSA signature.

    Args:
        public_key: The 65-byte key that must have signed.
        signature: ``r`` and ``s``, 32 bytes each.
        data: The bytes from :func:`canonical`.

    Raises:
        RemoteControlError: ``bad_signature`` when it does not match.
    """
    key = load_public_key(public_key)
    if len(signature) != SIGNATURE_BYTES:
        raise RemoteControlError("bad_signature")
    der = encode_dss_signature(int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big"))
    try:
        key.verify(der, data, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise RemoteControlError("bad_signature") from None


def _device_id(label: str, *keys: bytes) -> str:
    """Make an id from public keys.

    Args:
        label: The purpose label of the id.
        *keys: The public keys that the id names.

    Returns:
        The first 160 bits of the hash, in lowercase base32.
    """
    return base64.b32encode(hashlib.sha256(canonical(label, *keys)).digest()[:20]).decode("ascii").lower()


def computer_id_for(computer_key: bytes) -> str:
    """Make the id of a computer from its signing key.

    Args:
        computer_key: The public signing key.

    Returns:
        The computer id.
    """
    return _device_id("skynet-remote/computer-id", computer_key)


def phone_id_for(device_key: bytes, command_key: bytes) -> str:
    """Make the id of a phone from its two keys.

    Args:
        device_key: The public key that signs sessions.
        command_key: The public key that needs Face ID or the passcode.

    Returns:
        The phone id.
    """
    return _device_id("skynet-remote/phone-id", device_key, command_key)


def choose_version(computer_versions: Sequence[int], phone_versions: Sequence[int]) -> int:
    """Choose the highest version that both sides have.

    Args:
        computer_versions: Versions of the computer.
        phone_versions: Versions of the phone.

    Returns:
        The version.

    Raises:
        RemoteControlError: ``update_phone`` or ``update_computer``, for the
            side whose newest version is older.
    """
    common = set(computer_versions) & set(phone_versions)
    if common:
        return max(common)
    raise RemoteControlError("update_phone" if max(phone_versions) < max(computer_versions) else "update_computer")


@dataclass(frozen=True)
class PairedPhone:
    """A phone that a person at this computer allowed. The caller stores it."""

    phone_id: str
    name: str
    account: str
    device_key: bytes
    command_key: bytes


@dataclass(frozen=True)
class PhoneRequest:
    """What the person must see before they allow or refuse a phone.

    It has no key, so a caller cannot store the phone before the answer. The
    id comes from both keys, so an answer for the id is an answer for the keys.
    """

    phone_id: str
    phone_name: str
    digits: str = field(repr=False)
    reveal: str = field(repr=False)


@dataclass(frozen=True, repr=False)
class PairingValues:
    """All values that both sides must agree on before the nonce is shown."""

    computer_versions: tuple[int, ...]
    phone_versions: tuple[int, ...]
    account: str
    computer_id: str
    computer_key: bytes
    commitment: bytes
    phone_name: str
    device_key: bytes
    command_key: bytes
    phone_nonce: bytes

    def request_bytes(self) -> bytes:
        """Build the bytes that the phone puts a MAC on.

        Returns:
            The canonical request.
        """
        return self._canonical("skynet-remote/pair/request")

    def transcript(self, computer_nonce: bytes) -> bytes:
        """Build the bytes that the digits and the last two MACs cover.

        Args:
            computer_nonce: The nonce behind the commitment.

        Returns:
            The canonical transcript.
        """
        return self._canonical("skynet-remote/pair/transcript", computer_nonce)

    def _canonical(self, label: str, *more: bytes) -> bytes:
        """Encode all values in the order of the contract.

        Args:
            label: The purpose label.
            *more: Fields after the shared ones.

        Returns:
            The canonical bytes.
        """
        return canonical(
            label,
            COMPUTER,
            PHONE,
            self.computer_versions,
            self.phone_versions,
            choose_version(self.computer_versions, self.phone_versions),
            self.account,
            self.computer_id,
            self.computer_key,
            self.commitment,
            self.phone_name,
            self.device_key,
            self.command_key,
            self.phone_nonce,
            *more,
        )


def offer_bytes(
    versions: Sequence[int], account: str, computer_id: str, computer_key: bytes, commitment: bytes
) -> bytes:
    """Build the bytes that the MAC of the offer covers.

    Args:
        versions: Versions of the computer.
        account: Account that is signed in on the computer.
        computer_id: Id of the computer.
        computer_key: Public signing key of the computer.
        commitment: Hash of the nonce that the computer shows later.

    Returns:
        The canonical offer.
    """
    return canonical(
        "skynet-remote/pair/offer", COMPUTER, PHONE, versions, account, computer_id, computer_key, commitment
    )


def commitment_for(computer_nonce: bytes, computer_key: bytes) -> bytes:
    """Bind the computer to a nonce that it does not show yet.

    Args:
        computer_nonce: 32 random bytes.
        computer_key: Public signing key of the computer.

    Returns:
        The hash that goes in the offer.
    """
    return hashlib.sha256(canonical("skynet-remote/pair/commitment", computer_nonce, computer_key)).digest()


def pairing_mac(secret: bytes, role: str, data: bytes) -> bytes:
    """Make a MAC with the key of one role, so the other role cannot send it back.

    Args:
        secret: The one-time pairing secret.
        role: The role that sends the message.
        data: Canonical bytes.

    Returns:
        HMAC-SHA256, 32 bytes.
    """
    key = hkdf(secret, canonical("skynet-remote/pair/mac-key", role), 32)
    return hmac.digest(key, data, "sha256")


def reveal_bytes(transcript: bytes) -> bytes:
    """Build the bytes that the MAC of the reveal covers.

    Args:
        transcript: The pairing transcript.

    Returns:
        The canonical reveal.
    """
    return canonical("skynet-remote/pair/reveal", transcript)


def result_bytes(transcript: bytes, decision: str) -> bytes:
    """Build the bytes that the MAC of the result covers.

    Args:
        transcript: The pairing transcript.
        decision: ``allowed`` or ``refused``.

    Returns:
        The canonical result.
    """
    return canonical("skynet-remote/pair/result", transcript, decision)


def digits_for(secret: bytes, transcript: bytes) -> str:
    """Make the 6 digits that the person compares on both screens.

    Args:
        secret: The one-time pairing secret.
        transcript: The pairing transcript.

    Returns:
        Exactly 6 digits.
    """
    raw = hkdf(secret, canonical("skynet-remote/pair/digits", COMPUTER, PHONE), 8, hashlib.sha256(transcript).digest())
    return f"{int.from_bytes(raw, 'big') % 1_000_000:06d}"


def _crockford(secret: bytes) -> str:
    """Encode the secret in letters and digits that are easy to type.

    Args:
        secret: 16 bytes.

    Returns:
        26 characters. The last 2 bits are zero.
    """
    number = int.from_bytes(secret, "big") << 2
    return "".join(_CROCKFORD[number >> shift & 31] for shift in range(125, -1, -5))


class ComputerPairing:
    """One pairing code and the one phone that it can pair.

    Methods can run in different threads. The first valid request wins.
    """

    def __init__(self, computer_key: bytes, account: str) -> None:
        """Make a new secret and start its 5 minutes.

        Args:
            computer_key: Public signing key of this computer.
            account: Account that is signed in on this computer.
        """
        load_public_key(computer_key)
        self._computer_key = computer_key
        self._account = _read_account(account)
        self._computer_id = computer_id_for(computer_key)
        self._secret = _random_bytes(SECRET_BYTES)
        self._nonce = _random_bytes(NONCE_BYTES)
        self._commitment = commitment_for(self._nonce, computer_key)
        self._deadline = Deadline(SECRET_SECONDS)
        self._wrong_tries = 0
        self._request_refusal: str | None = None
        self._pending: PairingValues | None = None
        self._lock = threading.Lock()

    @property
    def typing_code(self) -> str:
        """Return the secret as text that a person can type."""
        code = _crockford(self._secret)
        return "-".join(code[start : start + 4] for start in range(0, len(code), 4))

    @property
    def qr_text(self) -> str:
        """Return the text for the QR code, which also names this computer."""
        return f"skynet-pair:{max(SUPPORTED_VERSIONS)}:{self._computer_id}:{_crockford(self._secret)}"

    def offer(self) -> str:
        """Make message 1. Each call gives the same text, so a new try can fetch it again.

        Returns:
            The offer for the phone.
        """
        data = offer_bytes(SUPPORTED_VERSIONS, self._account, self._computer_id, self._computer_key, self._commitment)
        return encode_wire(
            "pair.offer",
            {
                "versions": SUPPORTED_VERSIONS,
                "account": self._account,
                "computer_id": self._computer_id,
                "computer_key": to_base64(self._computer_key),
                "commitment": to_base64(self._commitment),
                "mac": to_base64(pairing_mac(self._secret, COMPUTER, data)),
            },
        )

    def receive_request(self, text: str) -> PhoneRequest:
        """Check message 2 and make message 3.

        A request with a correct MAC uses up the secret, also when another
        check then refuses it.

        Args:
            text: The request from the phone.

        Returns:
            The name and digits to show, and the reveal to send to the phone.

        Raises:
            RemoteControlError: The code says why. Nothing is paired.
        """
        with self._lock:
            if self._request_refusal is not None:
                raise RemoteControlError(self._request_refusal)
            if self._deadline.passed():
                self._request_refusal = "expired"
                raise RemoteControlError("expired")
            message = decode_wire(
                text,
                "pair.request",
                {
                    "versions": read_versions,
                    "account": _read_account,
                    "computer_id": read_device_id,
                    "commitment": read_exact(32),
                    "phone_name": _read_phone_name,
                    "device_key": read_public_key,
                    "command_key": read_public_key,
                    "phone_nonce": read_exact(NONCE_BYTES),
                    "mac": read_exact(32),
                },
            )
            mac = message.pop("mac")
            values = PairingValues(
                computer_versions=SUPPORTED_VERSIONS,
                phone_versions=message.pop("versions"),
                computer_key=self._computer_key,
                **message,
            )
            self._check_mac(values, mac)
            self._request_refusal = "used"
            if values.account != self._account:
                raise RemoteControlError("wrong_account")
            if values.computer_id != self._computer_id:
                raise RemoteControlError("wrong_computer")
            if values.commitment != self._commitment:
                raise RemoteControlError("bad_commitment")
            if len({self._computer_key, values.device_key, values.command_key}) != 3:
                raise RemoteControlError("reused_key")
            self._pending = values
            self._deadline = Deadline(ANSWER_SECONDS)
            transcript = values.transcript(self._nonce)
            reveal = encode_wire(
                "pair.reveal",
                {
                    "computer_nonce": to_base64(self._nonce),
                    "mac": to_base64(pairing_mac(self._secret, COMPUTER, reveal_bytes(transcript))),
                },
            )
            return PhoneRequest(
                phone_id_for(values.device_key, values.command_key),
                values.phone_name,
                digits_for(self._secret, transcript),
                reveal,
            )

    def _check_mac(self, values: PairingValues, mac: bytes) -> None:
        """Check the MAC of a request and count a wrong one.

        Args:
            values: What the phone says, and the key of this computer.
            mac: The MAC from the phone.
        """
        try:
            expected = pairing_mac(self._secret, PHONE, values.request_bytes())
            if hmac.compare_digest(expected, mac):
                return
            raise RemoteControlError("bad_mac")
        except RemoteControlError:
            self._wrong_tries += 1
            if self._wrong_tries >= MAX_WRONG_TRIES:
                self._request_refusal = "too_many_tries"
            raise

    def allow(self) -> tuple[PairedPhone, str]:
        """Record that the person compared the digits and chose "Allow".

        Returns:
            The phone to store, and message 4 for the phone.
        """
        values, result = self._answer("allowed")
        phone = PairedPhone(
            phone_id=phone_id_for(values.device_key, values.command_key),
            name=values.phone_name,
            account=values.account,
            device_key=values.device_key,
            command_key=values.command_key,
        )
        return phone, result

    def refuse(self) -> str:
        """Record that the person did not allow the phone.

        Returns:
            Message 4 for the phone.
        """
        return self._answer("refused")[1]

    def _answer(self, decision: str) -> tuple[PairingValues, str]:
        """End the question and make the result message.

        Args:
            decision: ``allowed`` or ``refused``.

        Returns:
            The values of the phone, and the result message.

        Raises:
            RemoteControlError: ``wrong_state`` with no open question, or
                ``expired`` when the answer comes too late.
        """
        with self._lock:
            values, self._pending = self._pending, None
            if values is None:
                raise RemoteControlError("wrong_state")
            if self._deadline.passed():
                raise RemoteControlError("expired")
            mac = pairing_mac(self._secret, COMPUTER, result_bytes(values.transcript(self._nonce), decision))
            return values, encode_wire("pair.result", {"decision": decision, "mac": to_base64(mac)})
