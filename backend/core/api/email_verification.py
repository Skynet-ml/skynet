"""Emailed sign-in code lifecycle.

Leaf module (imports no routers). The web and Mac app email-code sign-in in
:mod:`core.api.routers.accounts` issues a one-time code here, and the code
proves that the user controls the address. The check of the code lives with
the sign-in, because the code stays usable until the second factor passes.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..storage.models import EmailVerificationAttemptModel, EmailVerificationCodeModel
from .passwords import hash_password

VERIFY_CODE_TTL = timedelta(minutes=30)
# Failed guesses per (email, client address). The per-address count stops
# one client from locking the email for everyone (SKY-1195).
VERIFY_CODE_MAX_ATTEMPTS = 5
# Failed guesses per email from all addresses together, the brute-force
# ceiling against a guesser that spreads over many addresses.
VERIFY_CODE_MAX_EMAIL_ATTEMPTS = 25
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
    every cooldown does not give new guesses each time (SKY-1195). A row at
    the per-email ceiling also keeps its expiry, so the lock lasts until it ends.
    A new code for an expired row starts every count again, as a verify on the
    expired row does.

    Args:
        session: Open ORM session (caller commits).
        email: Normalized account email.

    Returns:
        The plaintext 6-digit code to deliver.
    """
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = datetime.now(UTC)
    row = session.get(EmailVerificationCodeModel, email)
    expired = row is not None and _aware(row.expires_at) <= now
    if row is None:
        row = EmailVerificationCodeModel(email=email, attempts=0)
        session.add(row)
    elif expired:
        row.attempts = 0
    row.code_hash = hash_password(code)
    if int(row.attempts) < VERIFY_CODE_MAX_EMAIL_ATTEMPTS:
        row.expires_at = now + VERIFY_CODE_TTL
    row.sent_at = now
    if expired:
        # Write the code row before the address rows, the order a verify
        # locks them in, so the two cannot deadlock.
        session.flush()
        clear_failed_guesses(session, email)
    return code


def source_locked(session: Session, email: str, source: str, now: datetime) -> bool:
    """Return whether one client address used up its guesses for an email.

    Args:
        session: Open ORM session.
        email: Normalized account email.
        source: Client address of the sign-in request.
        now: Current UTC time.

    Returns:
        True when the address has an unexpired count at the per-address cap.
    """
    row = session.get(EmailVerificationAttemptModel, (email, source))
    if row is None or _aware(row.expires_at) <= now:
        return False
    return int(row.attempts) >= VERIFY_CODE_MAX_ATTEMPTS


def record_failed_guess(session: Session, code_row: EmailVerificationCodeModel, source: str, now: datetime) -> None:
    """Count one failed code or second factor for the email and the address.

    An expired per-address count starts again at one, with a new lifetime.

    Args:
        session: Open ORM session (caller commits).
        code_row: The email's active code row, which holds the per-email count.
        source: Client address of the sign-in request.
        now: Current UTC time.
    """
    code_row.attempts = int(code_row.attempts) + 1
    # The lock keeps another guess's sweep from deleting an expired row
    # before this update writes it.
    row = session.get(EmailVerificationAttemptModel, (code_row.email, source), with_for_update=True)
    if row is None:
        row = EmailVerificationAttemptModel(email=code_row.email, source=source, attempts=0)
        session.add(row)
    if row.expires_at is None or _aware(row.expires_at) <= now:
        row.attempts = 0
        row.expires_at = now + VERIFY_CODE_TTL
    row.attempts = int(row.attempts) + 1
    _delete_expired_guesses(session, now)


def _delete_expired_guesses(session: Session, now: datetime) -> None:
    """Delete expired per-address counts of any email.

    A count for an email that never signs in again would otherwise keep its
    client address forever (SKY-1195). SKIP LOCKED leaves rows that another
    sign-in holds, so the sweep never waits on a lock and cannot deadlock.

    Args:
        session: Open ORM session (caller commits).
        now: Current UTC time.
    """
    stale = session.scalars(
        select(EmailVerificationAttemptModel)
        .where(EmailVerificationAttemptModel.expires_at <= now)
        .limit(100)
        .with_for_update(skip_locked=True)
    ).all()
    for row in stale:
        session.delete(row)


def clear_failed_guesses(session: Session, email: str) -> None:
    """Delete the per-address guess counts of an email.

    Args:
        session: Open ORM session (caller commits).
        email: Normalized account email.
    """
    session.query(EmailVerificationAttemptModel).filter(EmailVerificationAttemptModel.email == email).delete()
