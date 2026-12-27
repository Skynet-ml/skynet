"""Make ``vectors/pairing.json`` from fixed TEST keys. Never use these keys for anything else.

Run it from ``backend``::

    PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_vectors.py

The file also holds the phone side in Python. The product has the phone side
only in Swift, so the Python tests use the one here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from core.remote_control import pairing, session

VECTORS = Path(__file__).parent / "vectors" / "pairing.json"
ACCOUNT = "test-account-1"
PHONE_NAME = "Test phone אחת"
# The clean form is written by hand, so it also tests the cleaner of the phone.
PHONE_NAMES = [
    ("iPhone", "iPhone"),
    ("  My\u00a0phone \n", "My phone"),
    ("Cafe\u0301", "Caf\u00e9"),
    ("\u202eenohP\u200b", "enohP"),
    ("e\u200b\u0301", "\u00e9"),
    ("הטלפון של דנה", "הטלפון של דנה"),
    ("\U0001f4f1" * 70, "\U0001f4f1" * 64),
    ("a" * 63 + " b", "a" * 63),
    ("\u3164Dana\u2800 \u2764\ufe0f\U000e0100", "Dana \u2764"),
    ("a\u2065\ufff0\U000e0080\U000e0fffb", "ab"),
    ("\u2065 \U000e0080", ""),
    ("\u0301" * 3, ""),
    ("\u0301" * 64 + "a", ""),
]
BODY_TO_COMPUTER = '{"text":"שלום from the phone"}'.encode()
BODY_TO_PHONE = b'{"text":"hello from the computer"}'


def make_test_key(name: str) -> ec.EllipticCurvePrivateKey:
    """Make a TEST key that everybody can make again.

    Args:
        name: What the key is for.

    Returns:
        A P-256 private key.
    """
    return ec.derive_private_key(int.from_bytes(make_test_bytes(name, 31), "big"), ec.SECP256R1())


def make_test_bytes(name: str, size: int = 32) -> bytes:
    """Make TEST bytes that everybody can make again.

    Args:
        name: What the bytes are for.
        size: How many bytes, at most 32.

    Returns:
        The bytes.
    """
    return hashlib.sha256(f"skynet-remote TEST ONLY {name}".encode()).digest()[:size]


COMPUTER_KEY = make_test_key("computer key")
DEVICE_KEY = make_test_key("device key")
COMMAND_KEY = make_test_key("command key")
OTHER_KEY = make_test_key("other key")
SECRET = make_test_bytes("pairing secret", pairing.SECRET_BYTES)
COMPUTER_NONCE = make_test_bytes("computer nonce")
PHONE_NONCE = make_test_bytes("phone nonce")
SESSION_ID = make_test_bytes("session id")
COMPUTER_ONE_TIME_KEY = make_test_key("computer one-time key")
PHONE_ONE_TIME_KEY = make_test_key("phone one-time key")


@contextmanager
def fixed_randomness(
    secret: bytes = SECRET,
    computer_nonce: bytes = COMPUTER_NONCE,
    session_id: bytes = SESSION_ID,
    one_time_key: ec.EllipticCurvePrivateKey = COMPUTER_ONE_TIME_KEY,
) -> Iterator[None]:
    """Make the computer side repeatable, with RFC 6979 signatures.

    Args:
        secret: The next pairing secret.
        computer_nonce: The next pairing nonce.
        session_id: The next session id.
        one_time_key: The next one-time key.

    Yields:
        Nothing.
    """
    by_size = iter([secret, computer_nonce])
    with (
        patch.object(pairing, "_random_bytes", lambda size: next(by_size)),
        patch.object(session, "_random_bytes", lambda size: session_id),
        patch.object(session, "_new_one_time_key", lambda: one_time_key),
        patch.object(pairing, "_signature_algorithm", ec.ECDSA(hashes.SHA256(), deterministic_signing=True)),
    ):
        yield


class PhonePairing:
    """The phone side of the pairing."""

    def __init__(
        self,
        secret: bytes,
        account: str = ACCOUNT,
        name: str = PHONE_NAME,
        nonce: bytes = PHONE_NONCE,
        computer_id: str | None = None,
        device_key: ec.EllipticCurvePrivateKey = DEVICE_KEY,
        command_key: ec.EllipticCurvePrivateKey = COMMAND_KEY,
    ) -> None:
        """Take the code and the values of the phone.

        Args:
            secret: The secret from the code.
            account: Account that is signed in on the phone.
            name: Name of the phone.
            nonce: 32 bytes.
            computer_id: The id from a QR code.
            device_key: The key that signs sessions.
            command_key: The key that needs the person.
        """
        self.secret = secret
        self.account = account
        self.name = name
        self.nonce = nonce
        self.computer_id = computer_id
        self.device_key = pairing.public_key_bytes(device_key)
        self.command_key = pairing.public_key_bytes(command_key)
        self.values: pairing.PairingValues | None = None
        self.transcript = b""

    def request(self, offer: str) -> str:
        """Check the offer and make the request.

        Args:
            offer: Message 1.

        Returns:
            Message 2.
        """
        read = pairing.decode_wire(
            offer,
            "pair.offer",
            {
                "versions": pairing.read_versions,
                "account": pairing._read_account,
                "computer_id": pairing.read_device_id,
                "computer_key": pairing.read_public_key,
                "commitment": pairing.read_exact(32),
                "mac": pairing.read_exact(32),
            },
        )
        signed = pairing.offer_bytes(
            read["versions"], read["account"], read["computer_id"], read["computer_key"], read["commitment"]
        )
        require(read["mac"] == pairing.pairing_mac(self.secret, "computer", signed), "bad_mac")
        require(read["computer_id"] == pairing.computer_id_for(read["computer_key"]), "wrong_computer")
        require(self.computer_id in (None, read["computer_id"]), "wrong_computer")
        require(read["account"] == self.account, "wrong_account")
        require(len({read["computer_key"], self.device_key, self.command_key}) == 3, "reused_key")
        self.values = pairing.PairingValues(
            computer_versions=read["versions"],
            phone_versions=pairing.SUPPORTED_VERSIONS,
            account=self.account,
            computer_id=read["computer_id"],
            computer_key=read["computer_key"],
            commitment=read["commitment"],
            phone_name=self.name,
            device_key=self.device_key,
            command_key=self.command_key,
            phone_nonce=self.nonce,
        )
        return encode_request(self.values, self.secret)

    def digits(self, reveal: str) -> str:
        """Check the reveal and make the digits.

        Args:
            reveal: Message 3.

        Returns:
            The digits for the screen of the phone.
        """
        read = pairing.decode_wire(
            reveal,
            "pair.reveal",
            {"computer_nonce": pairing.read_exact(32), "mac": pairing.read_exact(32)},
        )
        self.transcript = self.values.transcript(read["computer_nonce"])
        expected = pairing.pairing_mac(self.secret, "computer", pairing.reveal_bytes(self.transcript))
        require(read["mac"] == expected, "bad_mac")
        commitment = pairing.commitment_for(read["computer_nonce"], self.values.computer_key)
        require(commitment == self.values.commitment, "bad_commitment")
        return pairing.digits_for(self.secret, self.transcript)

    def finish(self, result: str, digits_confirmed: bool | None = None) -> None:
        """Check the result. A return means that the phone may store the computer.

        Args:
            result: Message 4.
            digits_confirmed: What the person said on the phone about the digits.
        """
        read = pairing.decode_wire(
            result,
            "pair.result",
            {
                "decision": lambda value: value if value in ("allowed", "refused") else pairing._malformed(),
                "mac": pairing.read_exact(32),
            },
        )
        signed = pairing.result_bytes(self.transcript, read["decision"])
        require(read["mac"] == pairing.pairing_mac(self.secret, "computer", signed), "bad_mac")
        require(read["decision"] == "allowed", "refused")
        is_pinned = self.computer_id is not None
        require(digits_confirmed or (is_pinned and digits_confirmed is None), "digits_not_confirmed")


class PhoneHandshake:
    """The phone side of the three messages that open a session."""

    def __init__(
        self,
        one_time_key: ec.EllipticCurvePrivateKey = PHONE_ONE_TIME_KEY,
        device_key: ec.EllipticCurvePrivateKey = DEVICE_KEY,
        command_key: ec.EllipticCurvePrivateKey = COMMAND_KEY,
        computer_key: bytes = pairing.public_key_bytes(COMPUTER_KEY),
    ) -> None:
        """Take the keys of the phone and the stored key of the computer.

        Args:
            one_time_key: The key for this session.
            device_key: The key that signs sessions.
            command_key: The key that needs the person.
            computer_key: The stored public key of the computer.
        """
        self.one_time_key = one_time_key
        self.device_key = device_key
        self.device_public_key = pairing.public_key_bytes(device_key)
        self.command_public_key = pairing.public_key_bytes(command_key)
        self.computer_key = computer_key
        self.values: session.SessionValues | None = None

    def answer(self, hello: str, versions: tuple[int, ...] = pairing.SUPPORTED_VERSIONS) -> str:
        """Check the hello and sign the answer.

        Args:
            hello: Message 1.
            versions: Versions of the phone.

        Returns:
            Message 2.
        """
        read = pairing.decode_wire(
            hello,
            "session.hello",
            {
                "versions": pairing.read_versions,
                "computer_id": pairing.read_device_id,
                "phone_id": pairing.read_device_id,
                "session_id": pairing.read_exact(32),
                "one_time_key": pairing.read_public_key,
            },
        )
        require(read["computer_id"] == pairing.computer_id_for(self.computer_key), "wrong_computer")
        phone_id = pairing.phone_id_for(self.device_public_key, self.command_public_key)
        require(read["phone_id"] == phone_id, "wrong_phone")
        self.values = session.SessionValues(
            computer_versions=read["versions"],
            phone_versions=versions,
            computer_id=read["computer_id"],
            phone_id=read["phone_id"],
            computer_key=self.computer_key,
            device_key=self.device_public_key,
            command_key=self.command_public_key,
            session_id=read["session_id"],
            computer_one_time_key=read["one_time_key"],
            phone_one_time_key=pairing.public_key_bytes(self.one_time_key),
        )
        self.values.check_keys_differ()
        return encode_answer(self.values, self.device_key)

    def finish(self, finish: str) -> session.Session:
        """Check the signature of the computer and open the session.

        Args:
            finish: Message 3.

        Returns:
            The session of the phone.
        """
        read = pairing.decode_wire(
            finish,
            "session.finish",
            {"session_id": pairing.read_exact(32), "signature": pairing.read_exact(64)},
        )
        require(read["session_id"] == self.values.session_id, "wrong_session")
        signed = session.signature_bytes("computer", self.values.transcript())
        pairing.verify_signature(self.computer_key, read["signature"], signed)
        return open_session(self.values, "phone", self.one_time_key)


def require(condition: bool, code: str) -> None:
    """Refuse a step of the phone.

    Args:
        condition: What must be true.
        code: The error code when it is not.

    Raises:
        RemoteControlError: With the code.
    """
    if not condition:
        raise pairing.RemoteControlError(code)


def open_session(values: session.SessionValues, role: str, one_time_key: ec.EllipticCurvePrivateKey) -> session.Session:
    """Make the session of one side from its one-time key.

    Args:
        values: What both sides signed.
        role: The role of this side.
        one_time_key: The private one-time key of this side.

    Returns:
        The session.
    """
    peer = values.phone_one_time_key if role == "computer" else values.computer_one_time_key
    shared = one_time_key.exchange(ec.ECDH(), pairing.load_public_key(peer))
    return session.Session(values, role, shared, pairing.Deadline(session.SESSION_SECONDS), lambda: True)


def encode_request(values: pairing.PairingValues, secret: bytes, role: str = "phone") -> str:
    """Make a request with a correct MAC, also for values that must be refused.

    Args:
        values: The values.
        secret: The pairing secret.
        role: The role of the MAC key.

    Returns:
        Message 2.
    """
    return pairing.encode_wire(
        "pair.request",
        {
            "versions": values.phone_versions,
            "account": values.account,
            "computer_id": values.computer_id,
            "commitment": pairing.to_base64(values.commitment),
            "phone_name": values.phone_name,
            "device_key": pairing.to_base64(values.device_key),
            "command_key": pairing.to_base64(values.command_key),
            "phone_nonce": pairing.to_base64(values.phone_nonce),
            "mac": pairing.to_base64(pairing.pairing_mac(secret, role, values.request_bytes())),
        },
    )


def encode_answer(values: session.SessionValues, key: ec.EllipticCurvePrivateKey, role: str = "phone") -> str:
    """Make a signed answer, also for values that must be refused.

    Args:
        values: The values.
        key: The key that signs.
        role: The role in the signature.

    Returns:
        Message 2.
    """
    return pairing.encode_wire(
        "session.answer",
        {
            "versions": values.phone_versions,
            "session_id": pairing.to_base64(values.session_id),
            "one_time_key": pairing.to_base64(values.phone_one_time_key),
            "signature": pairing.to_base64(pairing.sign(key, session.signature_bytes(role, values.transcript()))),
        },
    )


def edited(text: str, **changes: object) -> str:
    """Change fields of a message and keep its MAC or signature.

    Args:
        text: A valid message.
        **changes: New JSON values by field name.

    Returns:
        The changed message.
    """
    return json.dumps({**json.loads(text), **changes}, separators=(",", ":"))


def flipped(encoded: str) -> str:
    """Change one bit of base64url bytes.

    Args:
        encoded: The base64url text.

    Returns:
        The changed text.
    """
    raw = bytearray(pairing.read_base64(encoded))
    raw[0] ^= 1
    return pairing.to_base64(bytes(raw))


def key_above_the_field() -> str:
    """Make a point of the curve with a coordinate that is written in a second way.

    Returns:
        The base64url text of x + p, where p is the prime of the field.
    """
    prime = 2**256 - 2**224 + 2**192 + 2**96 - 1
    b = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
    x = 5
    y = pow(x**3 - 3 * x + b, (prime + 1) // 4, prime)
    pairing.load_public_key(b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big"))
    return pairing.to_base64(b"\x04" + (x + prime).to_bytes(32, "big") + y.to_bytes(32, "big"))


def off_curve_key() -> str:
    """Make 65 bytes with the correct form that are not a point of the curve.

    Returns:
        The base64url text.
    """
    raw = bytearray(pairing.public_key_bytes(COMPUTER_KEY))
    raw[-1] ^= 1
    return pairing.to_base64(bytes(raw))


def build() -> dict[str, Any]:
    """Run one pairing and one session and record every value.

    Returns:
        The content of the vector file.
    """
    computer_public = pairing.public_key_bytes(COMPUTER_KEY)
    with fixed_randomness():
        computer = pairing.ComputerPairing(computer_public, ACCOUNT)
        offer = computer.offer()
        phone = PhonePairing(SECRET, computer_id=pairing.computer_id_for(computer_public))
        request = phone.request(offer)
        asked = computer.receive_request(request)
        digits = phone.digits(asked.reveal)
        paired, result = computer.allow()
        phone.finish(result)

        handshake = session.ComputerHandshake(COMPUTER_KEY, paired, lambda phone: True)
        hello = handshake.hello()
        phone_handshake = PhoneHandshake()
        answer = phone_handshake.answer(hello)
        finish, computer_session = handshake.finish(answer)
        phone_session = phone_handshake.finish(finish)
        to_computer = phone_session.seal("chats.send", BODY_TO_COMPUTER)
        to_phone = computer_session.seal("chats.event", BODY_TO_PHONE)
        invalid = invalid_cases(
            {
                "offer": offer,
                "request": request,
                "reveal": asked.reveal,
                "result": result,
                "hello": hello,
                "answer": answer,
                "finish": finish,
                "to_computer": to_computer,
                "to_phone": to_phone,
            },
            phone.values,
            phone_handshake.values,
        )

    values, session_values = phone.values, phone_handshake.values
    transcript, session_transcript = phone.transcript, session_values.transcript()
    offered = pairing.offer_bytes(
        values.computer_versions, values.account, values.computer_id, values.computer_key, values.commitment
    )
    return {
        "warning": "TEST KEYS ONLY. Everybody can read these private keys.",
        "keys": {
            name: pairing.public_key_bytes(key).hex()
            for name, key in {
                "computer": COMPUTER_KEY,
                "device": DEVICE_KEY,
                "command": COMMAND_KEY,
                "other": OTHER_KEY,
                "computer_one_time": COMPUTER_ONE_TIME_KEY,
                "phone_one_time": PHONE_ONE_TIME_KEY,
            }.items()
        },
        "pairing": {
            "account": ACCOUNT,
            "phone_name": PHONE_NAME,
            "qr_text": computer.qr_text,
            "typing_code": computer.typing_code,
            "computer_nonce": COMPUTER_NONCE.hex(),
            "phone_nonce": PHONE_NONCE.hex(),
            "computer_id": values.computer_id,
            "phone_id": paired.phone_id,
            "commitment": values.commitment.hex(),
            "offer_bytes": offered.hex(),
            "request_bytes": values.request_bytes().hex(),
            "transcript": transcript.hex(),
            "transcript_hash": hashlib.sha256(transcript).hexdigest(),
            "reveal_bytes": pairing.reveal_bytes(transcript).hex(),
            "result_bytes": pairing.result_bytes(transcript, "allowed").hex(),
            "digits": digits,
            "offer": offer,
            "request": request,
            "reveal": asked.reveal,
            "result": result,
        },
        "session": {
            "session_id": SESSION_ID.hex(),
            "transcript": session_transcript.hex(),
            "transcript_hash": hashlib.sha256(session_transcript).hexdigest(),
            "phone_signature_bytes": session.signature_bytes("phone", session_transcript).hex(),
            "computer_signature_bytes": session.signature_bytes("computer", session_transcript).hex(),
            "hello": hello,
            "answer": answer,
            "finish": finish,
            "to_computer": message_vector(phone_session, "phone", "chats.send", BODY_TO_COMPUTER, to_computer),
            "to_phone": message_vector(computer_session, "computer", "chats.event", BODY_TO_PHONE, to_phone),
        },
        "invalid": invalid,
        "strict_json": strict_json_cases(finish),
        "confirmations": [
            {"code": code, "confirmed": confirmed, "error": error}
            for code, confirmed, error in (
                ("typed", True, None),
                ("typed", None, "digits_not_confirmed"),
                ("typed", False, "digits_not_confirmed"),
                ("scanned", True, None),
                ("scanned", None, None),
                ("scanned", False, "digits_not_confirmed"),
            )
        ],
        "phone_names": [{"typed": typed, "clean": clean} for typed, clean in PHONE_NAMES],
        "typed_codes": typed_code_cases(computer.typing_code),
        "qr_texts": qr_text_cases(computer.qr_text),
    }


def message_vector(sender: session.Session, role: str, message_type: str, body: bytes, wire: str) -> dict[str, Any]:
    """Record the parts of the first message in one direction.

    Args:
        sender: The session that made it.
        role: The role that made it.
        message_type: The message name.
        body: The readable body.
        wire: The JSON text.

    Returns:
        The vector.
    """
    return {
        "type": message_type,
        "counter": 1,
        "nonce": session._nonce(1).hex(),
        "body": body.hex(),
        "header_bytes": sender._header_bytes(role, 1, message_type, len(body)).hex(),
        "wire": wire,
    }


def invalid_cases(
    valid: dict[str, str], values: pairing.PairingValues, session_values: session.SessionValues
) -> list[dict[str, str]]:
    """Make messages that must be refused, each with its error code.

    The reader of a case runs the valid messages up to ``step``, then gives
    ``wire`` to ``side`` in place of the valid message.

    Args:
        valid: The valid messages by step.
        values: The valid pairing values.
        session_values: The valid session values.

    Returns:
        The cases.
    """
    cases: list[dict[str, str]] = []

    def add(side: str, step: str, name: str, error: str, wire: str) -> None:
        """Add one case.

        Args:
            side: The side that must refuse.
            step: The message that the case replaces.
            name: What is wrong.
            error: The expected code.
            wire: The message.
        """
        cases.append({"name": f"{step}: {name}", "side": side, "step": step, "error": error, "wire": wire})

    encoded = pairing.to_base64
    other_public = pairing.public_key_bytes(OTHER_KEY)
    other_id = pairing.computer_id_for(other_public)

    def offer(role: str = "computer", **changes: Any) -> str:
        """Make an offer with a correct MAC over changed values.

        Args:
            role: The role of the MAC key.
            **changes: Changed values.

        Returns:
            Message 1.
        """
        used = {
            "versions": values.computer_versions,
            "account": values.account,
            "computer_id": values.computer_id,
            "computer_key": values.computer_key,
            "commitment": values.commitment,
            **changes,
        }
        mac = pairing.pairing_mac(SECRET, role, pairing.offer_bytes(**used))
        used["computer_key"], used["commitment"] = encoded(used["computer_key"]), encoded(used["commitment"])
        return pairing.encode_wire("pair.offer", {**used, "mac": encoded(mac)})

    text = valid["offer"]
    add("phone", "offer", "swapped computer key", "bad_mac", edited(text, computer_key=encoded(other_public)))
    add(
        "phone",
        "offer",
        "swapped computer key and id",
        "bad_mac",
        edited(text, computer_key=encoded(other_public), computer_id=other_id),
    )
    add("phone", "offer", "changed account", "bad_mac", edited(text, account="test-account-2"))
    add("phone", "offer", "changed commitment", "bad_mac", edited(text, commitment=encoded(make_test_bytes("x"))))
    add("phone", "offer", "changed version list", "bad_mac", edited(text, versions=[1, 2]))
    add("phone", "offer", "MAC key of the phone", "bad_mac", offer(role="phone"))
    add("phone", "offer", "id is not from the key", "wrong_computer", offer(computer_id=other_id))
    add(
        "phone",
        "offer",
        "other computer than the QR code",
        "wrong_computer",
        offer(computer_id=other_id, computer_key=other_public),
    )
    add("phone", "offer", "other account", "wrong_account", offer(account="test-account-2"))
    add("phone", "offer", "phone is older", "update_phone", offer(versions=(2, 3)))
    add("phone", "offer", "key is not on the curve", "bad_key", edited(text, computer_key=off_curve_key()))
    add(
        "phone",
        "offer",
        "compressed key form",
        "malformed",
        edited(text, computer_key=encoded(b"\x02" + values.computer_key[1:33])),
    )
    add(
        "phone",
        "offer",
        "key form 05",
        "bad_key",
        edited(text, computer_key=encoded(b"\x05" + values.computer_key[1:])),
    )
    add("phone", "offer", "empty version list", "malformed", edited(text, versions=[]))
    add("phone", "offer", "version list goes down", "malformed", edited(text, versions=[2, 1]))
    add("phone", "offer", "version twice", "malformed", edited(text, versions=[1, 1]))
    add("phone", "offer", "version zero", "malformed", edited(text, versions=[0, 1]))
    add("phone", "offer", "version too high", "malformed", edited(text, versions=[1, 65536]))
    add("phone", "offer", "version is true", "malformed", edited(text, versions=[True]))
    add("phone", "offer", "17 versions", "malformed", edited(text, versions=list(range(1, 18))))
    add("phone", "offer", "empty account", "malformed", edited(text, account=""))
    add("phone", "offer", "account of 257 bytes", "malformed", edited(text, account="a" * 257))
    add("phone", "offer", "unknown field", "malformed", edited(text, note="x"))
    add("phone", "offer", "other kind", "malformed", edited(text, kind="pair.request"))
    add("phone", "offer", "more than 8 KB", "too_large", text + " " * pairing.MAX_HANDSHAKE_WIRE_BYTES)

    def request(role: str = "phone", **changes: Any) -> str:
        """Make a request with a correct MAC over changed values.

        Args:
            role: The role of the MAC key.
            **changes: Changed values.

        Returns:
            Message 2.
        """
        return encode_request(pairing.PairingValues(**{**vars(values), **changes}), SECRET, role)

    text = valid["request"]
    add("computer", "request", "changed phone name", "bad_mac", edited(text, phone_name="Other phone"))
    add("computer", "request", "swapped device key", "bad_mac", edited(text, device_key=encoded(other_public)))
    add("computer", "request", "swapped command key", "bad_mac", edited(text, command_key=encoded(other_public)))
    add(
        "computer",
        "request",
        "device key and command key change places",
        "bad_mac",
        edited(text, device_key=encoded(values.command_key), command_key=encoded(values.device_key)),
    )
    add("computer", "request", "changed nonce", "bad_mac", edited(text, phone_nonce=encoded(make_test_bytes("x"))))
    add("computer", "request", "changed version list", "bad_mac", edited(text, versions=[1, 2]))
    add(
        "computer",
        "request",
        "MAC of the offer sent back",
        "bad_mac",
        edited(text, mac=json.loads(valid["offer"])["mac"]),
    )
    add("computer", "request", "MAC key of the computer", "bad_mac", request(role="computer"))
    add("computer", "request", "MAC over another computer key", "bad_mac", request(computer_key=other_public))
    add("computer", "request", "other account", "wrong_account", request(account="test-account-2"))
    add("computer", "request", "other computer id", "wrong_computer", request(computer_id=other_id))
    add("computer", "request", "other commitment", "bad_commitment", request(commitment=make_test_bytes("x")))
    add("computer", "request", "one key for both uses", "reused_key", request(command_key=values.device_key))
    add("computer", "request", "device key is the computer key", "reused_key", request(device_key=values.computer_key))
    add("computer", "request", "key is not on the curve", "bad_key", edited(text, device_key=off_curve_key()))
    for name, phone_name in {
        "empty name": "",
        "name of 65 characters": "a" * 65,
        "name with a line break": "Phone\nAllow",
        "name with a direction character": "Phone \u202eenohP",
        "name with a zero width character": "Pho\u200bne",
        "name with a wide space": "My\u3000phone",
        "name starts with a space": " Phone",
        "name is not NFC": "Cafe\u0301",
    }.items():
        add("computer", "request", name, "malformed", request(phone_name=phone_name))

    def reveal(nonce: bytes, role: str = "computer") -> str:
        """Make a reveal with a correct MAC for a nonce.

        Args:
            nonce: The nonce to show.
            role: The role of the MAC key.

        Returns:
            Message 3.
        """
        mac = pairing.pairing_mac(SECRET, role, pairing.reveal_bytes(values.transcript(nonce)))
        return pairing.encode_wire("pair.reveal", {"computer_nonce": encoded(nonce), "mac": encoded(mac)})

    text = valid["reveal"]
    add("phone", "reveal", "changed nonce", "bad_mac", edited(text, computer_nonce=encoded(make_test_bytes("x"))))
    add("phone", "reveal", "other nonce than the commitment", "bad_commitment", reveal(make_test_bytes("x")))
    add("phone", "reveal", "MAC key of the phone", "bad_mac", reveal(COMPUTER_NONCE, "phone"))
    add("phone", "reveal", "short nonce", "malformed", edited(text, computer_nonce=encoded(bytes(31))))

    text = valid["result"]
    refused = pairing.pairing_mac(
        SECRET, "computer", pairing.result_bytes(values.transcript(COMPUTER_NONCE), "refused")
    )
    late = pairing.pairing_mac(
        SECRET, "computer", pairing.result_bytes(values.transcript(make_test_bytes("x")), "allowed")
    )
    add("phone", "result", "person refused", "refused", edited(text, decision="refused", mac=encoded(refused)))
    add("phone", "result", "refused changed to allowed", "bad_mac", edited(text, mac=encoded(refused)))
    add("phone", "result", "MAC of the reveal", "bad_mac", edited(text, mac=json.loads(valid["reveal"])["mac"]))
    add("phone", "result", "result of another pairing", "bad_mac", edited(text, mac=encoded(late)))
    add("phone", "result", "unknown decision", "malformed", edited(text, decision="yes"))

    text = valid["hello"]
    add("phone", "hello", "key coordinate above the field", "bad_key", edited(text, one_time_key=key_above_the_field()))
    add("phone", "hello", "other computer", "wrong_computer", edited(text, computer_id=other_id))
    add("phone", "hello", "other phone", "wrong_phone", edited(text, phone_id=other_id))
    add("phone", "hello", "phone is older", "update_phone", edited(text, versions=[2]))
    add(
        "phone",
        "hello",
        "one-time key is the device key",
        "reused_key",
        edited(text, one_time_key=encoded(values.device_key)),
    )
    add("phone", "hello", "one-time key is not on the curve", "bad_key", edited(text, one_time_key=off_curve_key()))
    add("phone", "hello", "short session id", "malformed", edited(text, session_id=encoded(bytes(16))))

    def answer(key: ec.EllipticCurvePrivateKey = DEVICE_KEY, role: str = "phone", **changes: Any) -> str:
        """Sign an answer over changed values.

        Args:
            key: The key that signs.
            role: The role in the signature.
            **changes: Changed values.

        Returns:
            Message 2.
        """
        return encode_answer(session.SessionValues(**{**vars(session_values), **changes}), key, role)

    text = valid["answer"]
    other_one_time = pairing.public_key_bytes(make_test_key("one-time key of another session"))
    other_session = answer(
        session_id=make_test_bytes("other session id"),
        computer_one_time_key=pairing.public_key_bytes(make_test_key("older computer one-time key")),
        phone_one_time_key=other_one_time,
    )
    add("computer", "answer", "phone version list changed", "bad_signature", edited(text, versions=[1, 2]))
    add("computer", "answer", "phone saw another version list", "bad_signature", answer(computer_versions=(1, 2)))
    add(
        "computer",
        "answer",
        "no common version",
        "update_computer",
        answer(phone_versions=(2,), computer_versions=(1, 2)),
    )
    add("computer", "answer", "answer of another session", "wrong_session", other_session)
    add(
        "computer",
        "answer",
        "answer of another session with this id",
        "bad_signature",
        edited(other_session, session_id=encoded(SESSION_ID)),
    )
    add(
        "computer",
        "answer",
        "one-time key of another session",
        "bad_signature",
        edited(text, one_time_key=encoded(other_one_time)),
    )
    add(
        "computer",
        "answer",
        "phone saw another one-time key",
        "bad_signature",
        answer(computer_one_time_key=other_one_time),
    )
    add("computer", "answer", "wrong phone", "bad_signature", answer(key=OTHER_KEY))
    add("computer", "answer", "signed by the command key", "bad_signature", answer(key=COMMAND_KEY))
    add("computer", "answer", "signature with the role of the computer", "bad_signature", answer(role="computer"))
    add(
        "computer",
        "answer",
        "one-time key of the computer sent back",
        "reused_key",
        answer(phone_one_time_key=session_values.computer_one_time_key),
    )
    add("computer", "answer", "signature of zeros", "bad_signature", edited(text, signature=encoded(bytes(64))))
    add("computer", "answer", "short signature", "malformed", edited(text, signature=encoded(bytes(63))))

    text = valid["finish"]
    phone_signature = json.loads(valid["answer"])["signature"]
    wrong_role = pairing.sign(COMPUTER_KEY, session.signature_bytes("phone", session_values.transcript()))
    wrong_key = pairing.sign(OTHER_KEY, session.signature_bytes("computer", session_values.transcript()))
    older = session.SessionValues(**{**vars(session_values), "phone_one_time_key": other_one_time})
    old = pairing.sign(COMPUTER_KEY, session.signature_bytes("computer", older.transcript()))
    add("phone", "finish", "signature of the phone sent back", "bad_signature", edited(text, signature=phone_signature))
    add(
        "phone",
        "finish",
        "signature with the role of the phone",
        "bad_signature",
        edited(text, signature=encoded(wrong_role)),
    )
    add("phone", "finish", "wrong computer", "bad_signature", edited(text, signature=encoded(wrong_key)))
    add("phone", "finish", "finish of an old session", "bad_signature", edited(text, signature=encoded(old)))
    add("phone", "finish", "signature of zeros", "bad_signature", edited(text, signature=encoded(bytes(64))))
    add(
        "phone",
        "finish",
        "other session id",
        "wrong_session",
        edited(text, session_id=encoded(make_test_bytes("other session id"))),
    )

    for side, step, back in (("computer", "to_computer", "to_phone"), ("phone", "to_phone", "to_computer")):
        text = valid[step]
        header, box = json.loads(text)["header"], json.loads(text)["ciphertext"]
        for name, error, changes in (
            ("changed version list", "bad_message", {"versions": [1, 2]}),
            ("other computer", "wrong_computer", {"computer_id": other_id}),
            ("other phone", "wrong_phone", {"phone_id": other_id}),
            ("other session", "wrong_session", {"session_id": encoded(make_test_bytes("other session id"))}),
            ("changed counter", "bad_message", {"counter": 2}),
            ("counter zero", "malformed", {"counter": 0}),
            ("counter is true", "malformed", {"counter": True}),
            ("counter is too high", "malformed", {"counter": pairing.MAX_JSON_INTEGER + 1}),
            ("changed type", "bad_message", {"type": "chats.sent"}),
            ("type with a capital", "malformed", {"type": "Chats.send"}),
            ("type with a line break", "malformed", {"type": "chats.send\n"}),
            ("type of 65 characters", "malformed", {"type": "a" * 65}),
            ("changed size", "malformed", {"size": header["size"] + 1}),
            ("size above the limit", "too_large", {"size": session.MAX_BODY_BYTES + 1}),
            ("unknown header field", "malformed", {"chat_id": "x"}),
        ):
            add(side, step, name, error, edited(text, header={**header, **changes}))
        add(side, step, "changed byte", "bad_message", edited(text, ciphertext=flipped(box)))
        add(side, step, "own message sent back", "bad_message", valid[back])
        add(side, step, "no authentication tag", "malformed", edited(text, ciphertext="", header={**header, "size": 0}))
    return cases


def strict_json_cases(finish: str) -> list[dict[str, Any]]:
    """Make texts that two JSON decoders could read in different ways.

    Args:
        finish: A valid ``session.finish``.

    Returns:
        Each text, and if the decoder must accept its form as a finish message.
    """
    read = json.loads(finish)
    session_id, signature = read["session_id"], read["signature"]

    def text(session_text: str, more: str = "") -> str:
        """Build a finish message by hand.

        Args:
            session_text: The JSON text of the session id.
            more: Text after the last field.

        Returns:
            The JSON text.
        """
        return f'{{"kind":"session.finish","session_id":{session_text},"signature":"{signature}"{more}}}'

    # 32 bytes use 43 characters, so the last one has 2 bits that must be zero.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    unused_bit = session_id[:-1] + alphabet[alphabet.index(session_id[-1]) + 1]
    escaped = f"\\u{ord(session_id[0]):04x}{session_id[1:]}"
    cases: list[tuple[str, bool, str]] = [
        ("valid", True, finish),
        ("space around tokens", True, " \t\r\n" + text(f' "{session_id}" ') + "\n"),
        ("escaped letter", True, text(f'"{escaped}"')),
        ("escaped key", True, finish.replace('"kind"', '"\\u006bind"')),
        ("key twice", False, text(f'"{session_id}"', f',"session_id":"{session_id}"')),
        ("key twice, once escaped", False, text(f'"{session_id}"', f',"\\u0073ession_id":"{session_id}"')),
        ("missing field", False, f'{{"kind":"session.finish","session_id":"{session_id}"}}'),
        ("comma at the end", False, text(f'"{session_id}"', ",")),
        ("text after the object", False, finish + "{}"),
        ("byte order mark", False, "\ufeff" + finish),
        ("no-break space", False, "\u00a0" + finish),
        ("form feed", False, "\f" + finish),
        ("comment", False, finish + "//x"),
        ("array", False, f"[{finish}]"),
        ("empty text", False, ""),
        ("deep nesting", False, "[" * 4000),
        ("deep nesting in a field", False, text("[" * 2000 + "]" * 2000)),
        ("null", False, text("null")),
        ("number", False, text("1")),
        ("number with a point", False, text("1.0")),
        ("number with an exponent", False, text("1e3")),
        ("negative zero", False, text("-0")),
        ("NaN", False, text("NaN")),
        ("single quotes", False, finish.replace('"', "'")),
        ("base64 with padding", False, text(f'"{session_id}="')),
        ("base64 with an unused bit", False, text(f'"{unused_bit}"')),
        ("base64 with a line break", False, text(f'"{session_id}\\n"')),
        ("base64 of the other alphabet", False, text(f'"{"+/" + session_id[2:]}"')),
        ("base64 with a wide letter", False, text(f'"\uff21{session_id[1:]}"')),
        ("one character of base64", False, text('"A"')),
        ("raw line break in a string", False, text(f'"{session_id}\n"')),
        ("lone surrogate", False, text(f'"\\ud800{session_id}"')),
        ("lone surrogate in a key", False, text(f'"{session_id}"', ',"\\ud800":1')),
        ("unknown escape", False, text(f'"\\x41{session_id[1:]}"')),
        ("short escape", False, text(f'"{session_id[1:]}\\u41"')),
        ("wide digits in an escape", False, text(f'"\\u\uff10\uff10\uff14\uff11{session_id[1:]}"')),
    ]
    return [{"name": name, "accepted": accepted, "wire": wire} for name, accepted, wire in cases]


def typed_code_cases(code: str) -> list[dict[str, Any]]:
    """Make texts that a person could type for the pairing code.

    Args:
        code: The correct text.

    Returns:
        Each text, and if the phone must read the correct secret from it.
    """
    plain = code.replace("-", "")
    first_one, first_zero = "1" + plain[1:], "0" + plain[1:]
    cases = [
        ("as shown", True, code),
        ("no dashes", True, plain),
        ("small letters and spaces", True, f" {code.replace('-', ' ').lower()} "),
        ("one character missing", False, plain[:-1]),
        ("one character more", False, plain + "0"),
        ("letter U", False, "U" + plain[1:]),
        ("unused bits are not zero", False, plain[:-1] + "Z"),
        ("dotless i", False, "\u0131" + plain[1:]),
        ("wide digit", False, "\uff11" + plain[1:]),
        ("empty", False, ""),
    ]
    same = [
        ("I is 1", first_one, "I" + plain[1:]),
        ("small l is 1", first_one, "l" + plain[1:]),
        ("O is 0", first_zero, "O" + plain[1:]),
    ]
    return [{"name": name, "text": text, "same_as": code if valid else None} for name, valid, text in cases] + [
        {"name": name, "text": text, "same_as": other} for name, other, text in same
    ]


def qr_text_cases(text: str) -> list[dict[str, Any]]:
    """Make texts that a QR code could hold.

    Args:
        text: The correct text.

    Returns:
        Each text, and its error code or ``None``.
    """
    _, _, computer_id, secret = text.split(":")
    cases = [
        ("valid", text, None),
        ("newer version", f"skynet-pair:2:{computer_id}:{secret}", "update_phone"),
        ("newer version with more fields", f"skynet-pair:2:{computer_id}:{secret}:more", "update_phone"),
        ("newer version with fewer fields", "skynet-pair:2:other", "update_phone"),
        ("name only", "skynet-pair", "bad_code"),
        ("too many fields", f"{text}:more", "bad_code"),
        ("version zero", f"skynet-pair:0:{computer_id}:{secret}", "bad_code"),
        ("version with a zero in front", f"skynet-pair:01:{computer_id}:{secret}", "bad_code"),
        ("version with a sign", f"skynet-pair:+1:{computer_id}:{secret}", "bad_code"),
        ("wide version", f"skynet-pair:\uff11:{computer_id}:{secret}", "bad_code"),
        ("other name", f"https:1:{computer_id}:{secret}", "bad_code"),
        ("id with capitals", f"skynet-pair:1:{computer_id.upper()}:{secret}", "bad_code"),
        ("short id", f"skynet-pair:1:{computer_id[1:]}:{secret}", "bad_code"),
        ("short secret", f"skynet-pair:1:{computer_id}:{secret[1:]}", "bad_code"),
        ("one more field", f"{text}:x", "bad_code"),
        ("empty field", f"skynet-pair:1::{secret}", "bad_code"),
        ("line break", f"{text}\n", "bad_code"),
    ]
    return [{"name": name, "text": wire, "error": error} for name, wire, error in cases]


def render() -> str:
    """Make the text of the vector file.

    Returns:
        The JSON text.
    """
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    VECTORS.write_text(render(), encoding="utf-8")
