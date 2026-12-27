"""The computers and paired phones of an account (SKY-1736).

A computer is known only after it signs a challenge of this server with its
own key. Its id comes from that key, so another key is always another
computer. Only the computer adds a phone, after a person there pressed
"Allow". The server passes no message here, and it never sees a private key or
the pairing secret.

A pairing ends when someone removes it, and also when the link of the phone
ends: the next sign-in of that phone has another link, so the old pairing can
never work again. :func:`pairing_ended` holds this one rule. The removal is
confirmed only when the computer says that it deleted the phone.

Lock order: the user row first, as the account deletion takes it, then the
rows of this module.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import ColumnElement, Engine, and_, delete, exists, func, select, update
from sqlalchemy.orm import Session

from ..api.desktop_auth import has_live_refresh_token
from ..api.errors import DomainError
from ..api.phone_auth import CLIENT_KIND_DESKTOP
from ..api.token_hashing import hash_api_token
from ..config import settings
from ..storage.models import (
    DesktopLinkModel,
    RemoteAuditModel,
    RemoteComputerModel,
    RemotePhoneModel,
    UserModel,
)

CHALLENGE_TTL = timedelta(seconds=120)
AUDIT_RETENTION = timedelta(days=90)
ACTOR_COMPUTER = "computer"
ACTOR_WEB = "web"
RESULT_OK = "ok"

_CHALLENGE_BYTES = 32
# The link of a computer whose own link proved another key. No link has this id.
_NO_LINK = ""
_REGISTER_LABEL = b"skynet-remote-register-v1"


# --- The byte formats. SKY-1727 owns the contract; only these functions know it. ---


def _decode(value: str, code: str) -> bytes:
    """Decode standard base64 text with padding.

    Args:
        value: Text from the request.
        code: Error code for text that is not base64.

    Returns:
        The bytes.

    Raises:
        DomainError: 400 with ``code``.
    """
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise DomainError(code, status=400) from error


def load_public_key(value: str) -> tuple[ec.EllipticCurvePublicKey, bytes]:
    """Read a P-256 public key: base64 of the 65 byte uncompressed X9.63 point.

    Only this one form is accepted, so one key has one text and one id.

    Args:
        value: Key text from the request.

    Returns:
        The key and its 65 bytes.

    Raises:
        DomainError: 400 ``remote.invalid_key`` for any other form or curve.
    """
    raw = _decode(value, "remote.invalid_key")
    try:
        if len(raw) != 65 or base64.b64encode(raw).decode() != value:
            raise ValueError("not the one accepted form")
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw), raw
    except ValueError as error:
        raise DomainError("remote.invalid_key", status=400) from error


def computer_id(public_key: bytes) -> str:
    """Return the id of a computer: the SHA-256 hex of its public key bytes."""
    return hashlib.sha256(public_key).hexdigest()


def registration_message(challenge: bytes, computer: str, link_id: str) -> bytes:
    """Build the bytes that a computer signs to prove its key.

    The label keeps this signature apart from each other use of the key. The
    link id keeps it apart from each other session. Each field has its length
    before it, as 4 bytes, big-endian.

    Args:
        challenge: The raw challenge of the server.
        computer: The computer id.
        link_id: The desktop link of the caller.

    Returns:
        The message.
    """
    fields = (_REGISTER_LABEL, challenge, computer.encode(), link_id.encode())
    return b"".join(len(field).to_bytes(4, "big") + field for field in fields)


def _verify(key: ec.EllipticCurvePublicKey, signature: str, message: bytes) -> None:
    """Check an ECDSA signature with SHA-256: base64 of the DER form.

    Args:
        key: The public key of the computer.
        signature: Signature text from the request.
        message: The signed bytes.

    Raises:
        DomainError: 400 ``remote.invalid_signature`` when it does not match.
    """
    try:
        key.verify(_decode(signature, "remote.invalid_signature"), message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as error:
        raise DomainError("remote.invalid_signature", status=400) from error


# --- Rows ---


def _live_link(now: datetime, *, phone: bool) -> tuple[ColumnElement[bool], ...]:
    """Build the conditions for a link row of the right kind that can still sign in.

    Args:
        now: Current UTC time.
        phone: True for a phone link, False for a computer link.

    Returns:
        The conditions on :class:`DesktopLinkModel`.
    """
    kind = DesktopLinkModel.client_kind
    return (
        kind != CLIENT_KIND_DESKTOP if phone else kind == CLIENT_KIND_DESKTOP,
        DesktopLinkModel.revoked_at.is_(None),
        DesktopLinkModel.absolute_expires_at > now,
        has_live_refresh_token(DesktopLinkModel.id, now),
    )


def _computer_linked(now: datetime) -> ColumnElement[bool]:
    """Build the clause for a computer whose link can still sign in."""
    return (
        exists()
        .where(DesktopLinkModel.id == RemoteComputerModel.link_id, *_live_link(now, phone=False))
        .correlate(RemoteComputerModel)
    )


def pairing_ended(now: datetime) -> ColumnElement[bool]:
    """Build the clause for a pairing that gives the phone no access any more.

    Args:
        now: Current UTC time.

    Returns:
        True for a removed phone, and for a phone whose link ended.
    """
    linked = (
        exists()
        .where(DesktopLinkModel.id == RemotePhoneModel.link_id, *_live_link(now, phone=True))
        .correlate(RemotePhoneModel)
    )
    return RemotePhoneModel.removed_at.is_not(None) | ~linked


def record_audit(
    session: Session, username: str, *, actor: str, computer: str, command_type: str, result: str, now: datetime
) -> None:
    """Add one audit row. Never give it a text, an argument or a name.

    Args:
        session: Open session; the caller commits.
        username: Owner of the computer.
        actor: ``web``, ``computer`` or a pairing id.
        computer: The computer id.
        command_type: The type of the action.
        result: Its result code.
        now: Current UTC time.
    """
    session.add(
        RemoteAuditModel(
            username=username,
            actor=actor,
            computer_id=computer,
            command_type=command_type,
            result=result,
            created_at=now,
        )
    )


def purge_old_audit(engine: Engine) -> int:
    """Delete the audit rows that are older than 90 days.

    Args:
        engine: The database engine.

    Returns:
        The number of deleted rows.
    """
    with engine.begin() as connection:
        return connection.execute(
            delete(RemoteAuditModel).where(RemoteAuditModel.created_at < datetime.now(UTC) - AUDIT_RETENTION)
        ).rowcount


def _lock_account(session: Session, username: str) -> None:
    """Lock the user row, so that the changes of one account run one after the other.

    Args:
        session: Open session.
        username: The account.

    Raises:
        DomainError: 401 ``auth.invalid_token`` when the account is gone.
    """
    if session.get(UserModel, username, with_for_update=True, populate_existing=True) is None:
        raise DomainError("auth.invalid_token", status=401)


def _end_pairings(session: Session, username: str, now: datetime, *clauses: ColumnElement[bool]) -> None:
    """End each present pairing that a call of the computer replaces, with one audit row for each.

    The caller holds the account lock. The computer must still confirm each removal.

    Args:
        session: Open session; the caller commits.
        username: The account.
        now: Current UTC time.
        *clauses: Conditions that name the pairings.
    """
    ended = session.scalars(
        update(RemotePhoneModel)
        .where(RemotePhoneModel.username == username, RemotePhoneModel.removed_at.is_(None), *clauses)
        .values(removed_at=now)
        .returning(RemotePhoneModel.computer_id),
        execution_options={"synchronize_session": False},
    ).all()
    for computer in ended:
        record_audit(
            session,
            username,
            actor=ACTOR_COMPUTER,
            computer=computer,
            command_type="remove",
            result=RESULT_OK,
            now=now,
        )


def _detach_other_computers(session: Session, username: str, link_id: str, computer: str, now: datetime) -> None:
    """End each other computer row of a link, so that one link holds one computer.

    A new key on the same link means that the computer lost its old key. The
    caller holds the account lock.

    Args:
        session: Open session; the caller commits.
        username: The account.
        link_id: The link that proved a key.
        computer: The computer of that key.
        now: Current UTC time.
    """
    others = session.scalars(
        select(RemoteComputerModel)
        .where(
            RemoteComputerModel.username == username,
            RemoteComputerModel.link_id == link_id,
            RemoteComputerModel.id != computer,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for other in others:
        other.enabled = False
        other.link_id = _NO_LINK
        record_audit(
            session,
            username,
            actor=ACTOR_COMPUTER,
            computer=other.id,
            command_type="turn_off",
            result=RESULT_OK,
            now=now,
        )
        _end_pairings(session, username, now, RemotePhoneModel.computer_id == other.id)


def _own_computer(session: Session, username: str, computer: str, link_id: str) -> RemoteComputerModel:
    """Return a computer for a caller on its present link, with the row locked.

    Args:
        session: Open session.
        username: The account of the caller.
        computer: The computer id from the path.
        link_id: The desktop link of the caller.

    Returns:
        The row.

    Raises:
        DomainError: 404 ``remote.computer_not_found`` for every other caller,
            also for another link of the same account.
    """
    row = session.get(RemoteComputerModel, (username, computer), with_for_update=True, populate_existing=True)
    if row is None or row.link_id != link_id:
        raise DomainError("remote.computer_not_found", status=404)
    return row


# --- The computer ---


def create_challenge(session: Session, link_id: str, now: datetime) -> str:
    """Make the one open challenge of a link. A new one ends the one before it.

    Args:
        session: Open session; committed here.
        link_id: The desktop link of the caller.
        now: Current UTC time.

    Returns:
        The challenge, as base64. The database holds only its hash.

    Raises:
        DomainError: 401 ``desktop.link_revoked`` when the link ended.
    """
    challenge = base64.b64encode(secrets.token_bytes(_CHALLENGE_BYTES)).decode()
    stored = session.scalar(
        update(DesktopLinkModel)
        .where(DesktopLinkModel.id == link_id, DesktopLinkModel.revoked_at.is_(None))
        .values(remote_challenge_hash=hash_api_token(challenge), remote_challenge_expires_at=now + CHALLENGE_TTL)
        .returning(DesktopLinkModel.id),
        execution_options={"synchronize_session": False},
    )
    session.commit()
    if stored is None:
        raise DomainError("desktop.link_revoked", status=401)
    return challenge


def register_computer(
    session: Session,
    username: str,
    link_id: str,
    *,
    challenge: str,
    public_key: str,
    signature: str,
    name: str,
    platform: str,
    now: datetime,
) -> RemoteComputerModel:
    """Store a computer that proves its key, and turn phone control on for it.

    The same key on a new link moves the computer to that link and keeps its
    phones. Another key on the same link ends the computer row before it. The
    first try uses up the challenge, also when it fails.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        link_id: The desktop link of the caller.
        challenge: The open challenge of this link.
        public_key: The public key of the computer.
        signature: Signature over :func:`registration_message`.
        name: Name that the account sees.
        platform: ``mac`` or ``windows``.
        now: Current UTC time.

    Returns:
        The stored row.

    Raises:
        DomainError: 400 ``remote.challenge_invalid``, ``remote.invalid_key``
            or ``remote.invalid_signature``; 401 when the account is gone; 409
            ``remote.computer_limit``.
    """
    # One UPDATE decides, so two calls with one challenge cannot both pass.
    used = session.scalar(
        update(DesktopLinkModel)
        .where(
            DesktopLinkModel.id == link_id,
            DesktopLinkModel.revoked_at.is_(None),
            DesktopLinkModel.remote_challenge_hash == hash_api_token(challenge),
            DesktopLinkModel.remote_challenge_expires_at > now,
        )
        .values(remote_challenge_hash=None, remote_challenge_expires_at=None)
        .returning(DesktopLinkModel.id),
        execution_options={"synchronize_session": False},
    )
    session.commit()
    if used is None:
        raise DomainError("remote.challenge_invalid", status=400)
    key, raw = load_public_key(public_key)
    computer = computer_id(raw)
    _verify(key, signature, registration_message(_decode(challenge, "remote.challenge_invalid"), computer, link_id))

    _lock_account(session, username)
    _detach_other_computers(session, username, link_id, computer, now)
    # A computer that signed out frees its place: its link ended, so no phone can use it.
    others = session.scalar(
        select(func.count())
        .select_from(RemoteComputerModel)
        .where(
            RemoteComputerModel.username == username,
            RemoteComputerModel.id != computer,
            _computer_linked(now),
        )
    )
    if (others or 0) >= settings.remote_control_max_computers:
        raise DomainError("remote.computer_limit", status=409, limit=settings.remote_control_max_computers)
    row = session.get(RemoteComputerModel, (username, computer), with_for_update=True)
    if row is None:
        row = RemoteComputerModel(username=username, id=computer, public_key=public_key, created_at=now)
        session.add(row)
    row.link_id = link_id
    row.name = name
    row.platform = platform
    row.enabled = True
    row.last_seen_at = now
    record_audit(
        session, username, actor=ACTOR_COMPUTER, computer=computer, command_type="turn_on", result=RESULT_OK, now=now
    )
    session.commit()
    return row


def turn_off(session: Session, username: str, computer: str, link_id: str, now: datetime) -> None:
    """Turn phone control off for a computer. Only a new proof of its key turns it on.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id.
        link_id: The desktop link of the caller.
        now: Current UTC time.

    Raises:
        DomainError: 404 ``remote.computer_not_found``.
    """
    row = _own_computer(session, username, computer, link_id)
    row.enabled = False
    row.last_seen_at = now
    record_audit(
        session, username, actor=ACTOR_COMPUTER, computer=computer, command_type="turn_off", result=RESULT_OK, now=now
    )
    session.commit()


def add_phone(
    session: Session,
    username: str,
    computer: str,
    link_id: str,
    *,
    phone_link_id: str,
    name: str,
    device_public_key: str,
    command_public_key: str,
    now: datetime,
) -> tuple[RemotePhoneModel, str, bool]:
    """Store a phone that a person allowed on the computer.

    A repeat of the same call returns the present row. A phone that pairs
    again brings new keys: its row before that is then removed.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id.
        link_id: The desktop link of the caller.
        phone_link_id: The link of the phone session that paired.
        name: Name of the phone.
        device_public_key: Public key that signs sessions.
        command_public_key: Public key that signs commands.
        now: Current UTC time.

    Returns:
        The row, the name of the computer, and True when the phone is new.

    Raises:
        DomainError: 400 ``remote.invalid_key``; 401 when the account is gone;
            404 ``remote.computer_not_found`` or ``remote.phone_not_found``;
            409 ``remote.phone_control_off``, ``remote.phone_key_used`` or
            ``remote.phone_limit``.
    """
    load_public_key(device_public_key)
    load_public_key(command_public_key)
    # One key for both would skip the Face ID question of the command key.
    if device_public_key == command_public_key:
        raise DomainError("remote.invalid_key", status=400)
    _lock_account(session, username)
    row = _own_computer(session, username, computer, link_id)
    computer_name = row.name
    if not row.enabled:
        raise DomainError("remote.phone_control_off", status=409)
    owned = session.scalar(
        select(DesktopLinkModel.id).where(
            DesktopLinkModel.id == phone_link_id,
            DesktopLinkModel.username == username,
            *_live_link(now, phone=True),
        )
    )
    if owned is None:
        raise DomainError("remote.phone_not_found", status=404)
    known = session.scalar(
        select(RemotePhoneModel).where(
            RemotePhoneModel.username == username,
            RemotePhoneModel.computer_id == computer,
            RemotePhoneModel.device_public_key == device_public_key,
        )
    )
    if known is not None:
        if (
            known.removed_at is None
            and known.link_id == phone_link_id
            and known.command_public_key == command_public_key
        ):
            return known, computer_name, False
        # A late repeat of the call must not bring back a phone that the person removed.
        raise DomainError("remote.phone_key_used", status=409)
    others = session.scalar(
        select(func.count(func.distinct(RemotePhoneModel.link_id))).where(
            RemotePhoneModel.username == username,
            RemotePhoneModel.link_id != phone_link_id,
            ~pairing_ended(now),
        )
    )
    if (others or 0) >= settings.remote_control_max_phones:
        raise DomainError("remote.phone_limit", status=409, limit=settings.remote_control_max_phones)
    _end_pairings(
        session,
        username,
        now,
        RemotePhoneModel.computer_id == computer,
        RemotePhoneModel.link_id == phone_link_id,
    )
    phone = RemotePhoneModel(
        id=f"rp_{uuid.uuid4()}",
        username=username,
        computer_id=computer,
        link_id=phone_link_id,
        name=name,
        device_public_key=device_public_key,
        command_public_key=command_public_key,
        created_at=now,
    )
    session.add(phone)
    row.last_seen_at = now
    record_audit(session, username, actor=phone.id, computer=computer, command_type="pair", result=RESULT_OK, now=now)
    session.commit()
    return phone, computer_name, True


def computer_phones(
    session: Session, username: str, computer: str, link_id: str, now: datetime
) -> list[tuple[RemotePhoneModel, bool]]:
    """List the phones of a computer that it must know or must still delete.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id.
        link_id: The desktop link of the caller.
        now: Current UTC time.

    Returns:
        Each phone with no confirmed removal, and True when its pairing ended.

    Raises:
        DomainError: 404 ``remote.computer_not_found``.
    """
    _own_computer(session, username, computer, link_id).last_seen_at = now
    session.commit()
    return _open_phones(session, username, now, RemotePhoneModel.computer_id == computer)


def _open_phones(
    session: Session, username: str, now: datetime, *clauses: ColumnElement[bool]
) -> list[tuple[RemotePhoneModel, bool]]:
    """List the phones of an account with no confirmed removal, oldest first.

    Args:
        session: Open session.
        username: The account.
        now: Current UTC time.
        *clauses: More conditions.

    Returns:
        Each phone, and True when its pairing ended.
    """
    rows = session.execute(
        select(RemotePhoneModel, pairing_ended(now))
        .where(RemotePhoneModel.username == username, RemotePhoneModel.removal_confirmed_at.is_(None), *clauses)
        .order_by(RemotePhoneModel.created_at, RemotePhoneModel.id)
    ).all()
    return [(phone, bool(ended)) for phone, ended in rows]


def confirm_removal(session: Session, username: str, computer: str, link_id: str, phone_id: str, now: datetime) -> None:
    """Store that the computer deleted a phone, also when the removal starts there.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id.
        link_id: The desktop link of the caller.
        phone_id: The pairing.
        now: Current UTC time.

    Raises:
        DomainError: 404 ``remote.computer_not_found`` or ``remote.phone_not_found``.
    """
    _own_computer(session, username, computer, link_id).last_seen_at = now
    phone = session.get(RemotePhoneModel, phone_id, with_for_update=True)
    if phone is None or phone.username != username or phone.computer_id != computer:
        raise DomainError("remote.phone_not_found", status=404)
    if phone.removal_confirmed_at is None:
        phone.removed_at = phone.removed_at or now
        phone.removal_confirmed_at = now
        record_audit(
            session,
            username,
            actor=ACTOR_COMPUTER,
            computer=computer,
            command_type="confirm_removal",
            result=RESULT_OK,
            now=now,
        )
    session.commit()


# --- The web and the phone ---


def account_devices(
    session: Session, username: str, now: datetime
) -> list[tuple[RemoteComputerModel, list[tuple[RemotePhoneModel, bool]]]]:
    """List each computer of an account with its phones, for the web.

    Args:
        session: Open session.
        username: The account.
        now: Current UTC time.

    Returns:
        The computers by name. Each phone has True when its pairing ended.
    """
    phones = _open_phones(session, username, now)
    computers = session.scalars(
        select(RemoteComputerModel)
        .where(RemoteComputerModel.username == username)
        .order_by(RemoteComputerModel.name, RemoteComputerModel.id)
    ).all()
    return [(computer, [entry for entry in phones if entry[0].computer_id == computer.id]) for computer in computers]


def phone_computers(
    session: Session, username: str, phone_link_id: str, now: datetime
) -> list[tuple[RemoteComputerModel, str | None]]:
    """List the computers that a phone can see.

    A computer that the phone is not paired with is in the list only while it
    can pair: phone control is on and its link is live. The caller must give
    the phone only its name.

    Args:
        session: Open session.
        username: The account of the phone.
        phone_link_id: The link of the phone session.
        now: Current UTC time.

    Returns:
        The computers by name, each with the pairing id of this phone, if any.
    """
    rows = session.execute(
        select(RemoteComputerModel, RemotePhoneModel.id)
        .outerjoin(
            RemotePhoneModel,
            and_(
                RemotePhoneModel.username == RemoteComputerModel.username,
                RemotePhoneModel.computer_id == RemoteComputerModel.id,
                RemotePhoneModel.link_id == phone_link_id,
                ~pairing_ended(now),
            ),
        )
        .where(
            RemoteComputerModel.username == username,
            RemotePhoneModel.id.is_not(None) | (RemoteComputerModel.enabled.is_(True) & _computer_linked(now)),
        )
        .order_by(RemoteComputerModel.name, RemoteComputerModel.id)
    ).all()
    return [(computer, pairing) for computer, pairing in rows]


def remove_phone(session: Session, username: str, phone_id: str, now: datetime, *, phone_link_id: str | None) -> None:
    """End one pairing. The computer must still confirm it.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        phone_id: The pairing.
        now: Current UTC time.
        phone_link_id: The link of a phone that ends its own pairing, or
            ``None`` for the web, which can end each pairing of the account.

    Raises:
        DomainError: 404 ``remote.phone_not_found``, also for the pairing of another phone.
    """
    phone = session.get(RemotePhoneModel, phone_id, with_for_update=True)
    if phone is None or phone.username != username or phone_link_id not in (None, phone.link_id):
        raise DomainError("remote.phone_not_found", status=404)
    if phone.removed_at is None:
        phone.removed_at = now
        record_audit(
            session,
            username,
            actor=ACTOR_WEB if phone_link_id is None else phone.id,
            computer=phone.computer_id,
            command_type="remove",
            result=RESULT_OK,
            now=now,
        )
    session.commit()
