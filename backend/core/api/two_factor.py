"""Second-factor verification shared by sign-in and security settings.

Leaf module (imports no routers) so both :mod:`core.api.routers.accounts`
(the email-code sign-in) and :mod:`core.api.routers.account_security`
(enrollment) can use it without a cycle. Covers the two accepted factors for
email-code sign-ins: TOTP codes from an authenticator app and single-use
recovery codes.
"""

from __future__ import annotations

import json
import secrets

import pyotp

from ..brand import APP_NAME
from ..storage.models import UserModel
from .passwords import hash_password, verify_password

TOTP_ISSUER = APP_NAME
_RECOVERY_CODE_COUNT = 8
# Unambiguous Crockford-style alphabet (no 0/O/1/I) so codes survive being
# read aloud or retyped from paper.
_RECOVERY_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"


def generate_totp_secret() -> str:
    """Return a fresh base32 TOTP secret."""
    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, email: str) -> str:
    """Build the ``otpauth://`` URI an authenticator app enrolls from.

    Args:
        secret: Base32 TOTP secret.
        email: Account email shown as the account label in the app.

    Returns:
        The provisioning URI (rendered as a QR code by the frontend).
    """
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=TOTP_ISSUER)


def verify_totp(secret: str, code: str) -> bool:
    """Check a 6-digit TOTP code against a secret.

    Args:
        secret: Base32 TOTP secret.
        code: User-supplied code; spaces are tolerated.

    Returns:
        True when the code matches the current or adjacent time step.
    """
    cleaned = code.strip().replace(" ", "")
    if not cleaned:
        return False
    return pyotp.TOTP(secret).verify(cleaned, valid_window=1)


def generate_recovery_codes() -> list[str]:
    """Return a fresh set of plaintext recovery codes (shown to the user once)."""
    return [
        "-".join("".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4)) for _ in range(2))
        for _ in range(_RECOVERY_CODE_COUNT)
    ]


def hash_recovery_codes(codes: list[str]) -> str:
    """Hash plaintext recovery codes into the JSON blob stored on the user row.

    Args:
        codes: Plaintext codes from :func:`generate_recovery_codes`.

    Returns:
        A JSON array of scrypt hashes.
    """
    return json.dumps([hash_password(_normalise_recovery_code(code)) for code in codes])


def _normalise_recovery_code(code: str) -> str:
    """Uppercase a recovery code and strip separators so retyping is forgiving."""
    return code.strip().upper().replace("-", "").replace(" ", "")


def consume_recovery_code(row: UserModel, code: str) -> bool:
    """Verify a recovery code and burn it on success.

    Args:
        row: The user's ORM row (mutated in place; caller commits).
        code: User-supplied recovery code.

    Returns:
        True when the code matched an unused entry.
    """
    cleaned = _normalise_recovery_code(code)
    if not cleaned:
        return False
    try:
        hashes: list[str] = json.loads(str(row.recovery_codes or "[]"))
    except ValueError:
        return False
    for stored in hashes:
        if verify_password(cleaned, stored):
            hashes.remove(stored)
            row.recovery_codes = json.dumps(hashes)
            return True
    return False


def second_factor_methods(row: UserModel) -> list[str]:
    """Return the second-factor methods currently usable for this account.

    Args:
        row: The user's ORM row.

    Returns:
        ``["totp"]`` when an authenticator app is enrolled; empty when 2FA is off.
    """
    return ["totp"] if row.totp_secret else []
