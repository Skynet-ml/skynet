"""Emailed sign-in code lifecycle.

Leaf module (imports no routers). The web and Mac app email-code sign-in in
:mod:`core.api.routers.accounts` issues a one-time code here, and the code
proves that the user controls the address. The check of the code lives with
the sign-in, because the code stays usable until the second factor passes.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from ..storage.models import EmailVerificationCodeModel
from .passwords import hash_password

VERIFY_CODE_TTL = timedelta(minutes=30)
VERIFY_CODE_MAX_ATTEMPTS = 5
# Ceiling on how often a fresh code is emailed to one address. Sending a code
# takes no proof of anything, so this cooldown is the mail-bomb guard.
VERIFY_CODE_RESEND_COOLDOWN = timedelta(seconds=60)


def _aware(value: datetime) -> datetime:
    """Return a timezone-aware copy of a datetime, assuming UTC when naive.

    SQLite round-trips ``DateTime(timezone=True)`` columns as naive, so a value
    read back from the test store needs its UTC tzinfo restored before it can be
    compared against :func:`datetime.now`.

    Args:
        value: A datetime that may be naive (from SQLite) or aware (Postgres).

    Returns:
        The same instant with UTC tzinfo attached when it was missing.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def verification_code_on_cooldown(session: Session, email: str) -> bool:
    """Return whether a sign-in code was emailed to this address too recently.

    Args:
        session: Open ORM session.
        email: Normalized account email.

    Returns:
        True when an unexpired-cooldown code exists, so the caller should skip
        re-sending; False when no code exists or the cooldown has elapsed.
    """
    row = session.get(EmailVerificationCodeModel, email)
    if row is None:
        return False
    return _aware(row.sent_at) + VERIFY_CODE_RESEND_COOLDOWN > datetime.now(UTC)


def issue_verification_code(session: Session, email: str) -> str:
    """Create (or replace) the active sign-in code for an email address.

    A new code for an unexpired row keeps its failed-attempt count, so a resend
    every cooldown does not give 5 new guesses each time (SKY-1195). A row at
    the attempt cap also keeps its expiry, so the lock lasts until it ends.

    Args:
        session: Open ORM session (caller commits).
        email: Normalized account email.

    Returns:
        The plaintext 6-digit code to deliver.
    """
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = datetime.now(UTC)
    row = session.get(EmailVerificationCodeModel, email)
    if row is None:
        row = EmailVerificationCodeModel(email=email, attempts=0)
        session.add(row)
    elif _aware(row.expires_at) <= now:
        row.attempts = 0
    row.code_hash = hash_password(code)
    if int(row.attempts) < VERIFY_CODE_MAX_ATTEMPTS:
        row.expires_at = now + VERIFY_CODE_TTL
    row.sent_at = now
    return code
