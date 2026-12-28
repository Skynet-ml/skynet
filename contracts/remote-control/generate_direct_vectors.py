"""Make ``vectors/direct.json`` from the TEST keys of ``generate_vectors.py``.

Run it from ``backend``::

    PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_direct_vectors.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from generate_vectors import (
    ACCOUNT,
    COMMAND_KEY,
    COMPUTER_KEY,
    DEVICE_KEY,
    OTHER_KEY,
    PHONE_NAME,
    edited,
    make_test_bytes,
    make_test_key,
)

from core.local.remote.local_listener import MAX_ANSWER_BYTES, answer_bytes
from core.remote_control import pairing

VECTORS = Path(__file__).parent / "vectors" / "direct.json"
CHALLENGE = make_test_bytes("direct challenge")
COMPUTER_ID = pairing.computer_id_for(pairing.public_key_bytes(COMPUTER_KEY))
TLS_PUBLIC_KEY = make_test_key("tls key").public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
TLS_KEY_HASH = hashlib.sha256(TLS_PUBLIC_KEY).digest()


def make_phone(device_key: ec.EllipticCurvePrivateKey, command_key: ec.EllipticCurvePrivateKey) -> pairing.PairedPhone:
    """Make a paired phone from its two keys.

    Args:
        device_key: The key that signs answers.
        command_key: The key that needs the person.

    Returns:
        The phone as the computer stores it.
    """
    device, command = pairing.public_key_bytes(device_key), pairing.public_key_bytes(command_key)
    return pairing.PairedPhone(pairing.phone_id_for(device, command), PHONE_NAME, ACCOUNT, device, command)


PHONE = make_phone(DEVICE_KEY, COMMAND_KEY)
UNKNOWN_PHONE = make_phone(OTHER_KEY, COMMAND_KEY)


def answer(
    key: ec.EllipticCurvePrivateKey = DEVICE_KEY,
    phone_id: str = PHONE.phone_id,
    challenge: bytes = CHALLENGE,
    computer_id: str = COMPUTER_ID,
    tls_key_hash: bytes = TLS_KEY_HASH,
) -> str:
    """Do the part of the phone, also with values that must be refused.

    Args:
        key: The key that signs.
        phone_id: The phone that the answer names.
        challenge: The challenge that the phone saw.
        computer_id: The computer that the phone wants.
        tls_key_hash: The hash of the TLS key that the phone saw.

    Returns:
        The message ``direct.answer``.
    """
    signature = pairing.sign(key, answer_bytes(challenge, computer_id, phone_id, tls_key_hash))
    return pairing.encode_wire("direct.answer", {"phone_id": phone_id, "signature": pairing.to_base64(signature)})


def build() -> dict[str, Any]:
    """Make one valid answer and all invalid ones.

    Returns:
        The content of the vector file.
    """
    with patch.object(pairing, "_signature_algorithm", ec.ECDSA(hashes.SHA256(), deterministic_signing=True)):
        valid = answer()
        other_label = pairing.canonical(
            "skynet-remote/session/signature", CHALLENGE, COMPUTER_ID, PHONE.phone_id, TLS_KEY_HASH
        )
        cases = [
            ("unknown phone", "bad_signature", answer(OTHER_KEY, UNKNOWN_PHONE.phone_id)),
            ("unknown phone names a paired phone", "bad_signature", answer(OTHER_KEY)),
            ("signed by the command key", "bad_signature", answer(COMMAND_KEY)),
            ("other challenge", "bad_signature", answer(challenge=make_test_bytes("older challenge"))),
            ("other computer", "bad_signature", answer(computer_id=UNKNOWN_PHONE.phone_id)),
            ("other TLS key", "bad_signature", answer(tls_key_hash=make_test_bytes("other TLS key"))),
            (
                "label of a session signature",
                "bad_signature",
                edited(valid, signature=pairing.to_base64(pairing.sign(DEVICE_KEY, other_label))),
            ),
            (
                "signature of zeros",
                "bad_signature",
                edited(valid, signature=pairing.to_base64(bytes(64))),
            ),
            ("short signature", "malformed", edited(valid, signature=pairing.to_base64(bytes(63)))),
            ("phone id with capitals", "malformed", edited(valid, phone_id=PHONE.phone_id.upper())),
            ("unknown field", "malformed", edited(valid, name="x")),
            ("other kind", "malformed", edited(valid, kind="direct.challenge")),
            ("not JSON", "malformed", "hello"),
            ("more than 4 KB", "too_large", valid + " " * MAX_ANSWER_BYTES),
        ]
    return {
        "warning": "TEST KEYS ONLY. Everybody can read these private keys.",
        "computer_id": COMPUTER_ID,
        "phone_id": PHONE.phone_id,
        "public_keys": {
            "device": PHONE.device_key.hex(),
            "command": PHONE.command_key.hex(),
            "tls": TLS_PUBLIC_KEY.hex(),
        },
        "tls_hash": TLS_KEY_HASH.hex(),
        "challenge": CHALLENGE.hex(),
        "challenge_message": pairing.encode_wire("direct.challenge", {"challenge": pairing.to_base64(CHALLENGE)}),
        "answer_bytes": answer_bytes(CHALLENGE, COMPUTER_ID, PHONE.phone_id, TLS_KEY_HASH).hex(),
        "answer": valid,
        "invalid": [{"name": name, "error": error, "wire": wire} for name, error, wire in cases],
    }


def render() -> str:
    """Make the text of the vector file.

    Returns:
        The JSON text.
    """
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    VECTORS.write_text(render(), encoding="utf-8")
