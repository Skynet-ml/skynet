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

import secrets
import uuid
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, and_, delete, exists, func, select, update
from sqlalchemy.orm import Session

from ..api.desktop_auth import REMOTE_SCOPE, as_utc, has_live_refresh_token
from ..api.errors import DomainError
from ..api.phone_auth import CLIENT_KIND_DESKTOP
from ..api.token_hashing import hash_api_token
from ..config import settings
from ..storage.models import (
    DesktopLinkCodeModel,
    DesktopLinkModel,
    RemoteAuditModel,
    RemoteComputerModel,
    RemotePhoneModel,
    UserModel,
)
from .pairing import (
    SIGNATURE_BYTES,
    RemoteControlError,
    canonical,
    computer_id_for,
    phone_id_for,
    read_exact,
    read_public_key,
    to_base64,
    verify_signature,
)
from .protocol import signal_message

CHALLENGE_TTL = timedelta(seconds=120)
# How long the web warns about the phones of a detached computer. A computer that gets no list of removed phones from
# this server for 24 hours refuses direct commands (SKY-1697, point 14), so after that the warning is not true any more.
DETACHED_WARNING = timedelta(hours=24)
AUDIT_RETENTION = timedelta(days=90)
ACTOR_COMPUTER = "computer"
ACTOR_WEB = "web"
RESULT_OK = "ok"

_CHALLENGE_BYTES = 32
# The link of a computer that a person removed, or whose link proved another key. No link has this id.
_NO_LINK = ""


def _contract(read: Callable[[object], bytes], value: str, code: str) -> bytes:
    """Read one value with a reader of the pairing contract.

    Args:
        read: Reader from :mod:`core.remote_control.pairing`.
        value: Text from the request.
        code: Error code of the API for a value that the contract refuses.

    Returns:
        The bytes.

    Raises:
        DomainError: 400 with ``code``.
    """
    try:
        return read(value)
    except RemoteControlError as error:
        raise DomainError(code, status=400) from error


def registration_message(challenge: bytes, computer: str, link_id: str) -> bytes:
    """Build the canonical bytes that a computer signs to prove its key to this server.

    The contract has no message between a device and the server, so this label
    is only here and in its table of labels. It keeps the signature apart from
    each other use of the key. The link id keeps it apart from each other
    session.

    Args:
        challenge: The raw challenge of the server.
        computer: The computer id.
        link_id: The desktop link of the caller.

    Returns:
        The message.
    """
    return canonical("skynet-remote/server/register", challenge, computer, link_id)


def check_signal(
    session: Session, username: str, link_id: str, computer: str, signal: Mapping[str, Any], signature: str
) -> str:
    """Check that a computer of this link signed a push signal.

    Args:
        session: Open session.
        username: The account of the caller.
        link_id: The desktop link of the caller.
        computer: The computer id.
        signal: A value of ``SIGNAL``.
        signature: Signature over :func:`signal_message`.

    Returns:
        The name of the computer.

    Raises:
        DomainError: 400 ``remote.invalid_signature``; 404 ``remote.computer_not_found``.
    """
    row = session.get(RemoteComputerModel, (username, computer))
    if row is None or row.link_id != link_id:
        raise DomainError("remote.computer_not_found", status=404)
    proof = _contract(read_exact(SIGNATURE_BYTES), signature, "remote.invalid_signature")
    try:
        verify_signature(read_public_key(row.public_key), proof, signal_message(signal, computer, link_id))
    except RemoteControlError as error:
        raise DomainError("remote.invalid_signature", status=400) from error
    return row.name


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
        actor: ``web``, ``computer``, a pairing id or the link id of a phone.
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


def _end_pairings(
    session: Session, username: str, now: datetime, *clauses: ColumnElement[bool], actor: str = ACTOR_COMPUTER
) -> None:
    """End each present pairing that a change of the computer ends, with one audit row for each.

    The caller holds the account lock. The computer must still confirm each removal.

    Args:
        session: Open session; the caller commits.
        username: The account.
        now: Current UTC time.
        *clauses: Conditions that name the pairings.
        actor: Who makes the change.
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
            actor=actor,
            computer=computer,
            command_type="remove",
            result=RESULT_OK,
            now=now,
        )


def _detach(
    session: Session, row: RemoteComputerModel, now: datetime, *, actor: str = ACTOR_COMPUTER, command_type: str
) -> None:
    """Turn a computer off, take its link away and end its pairings.

    The caller holds the account lock.

    Args:
        session: Open session; the caller commits.
        row: The computer.
        now: Current UTC time.
        actor: Who makes the change.
        command_type: The type for the audit row.
    """
    row.enabled = False
    row.link_id = _NO_LINK
    record_audit(
        session, row.username, actor=actor, computer=row.id, command_type=command_type, result=RESULT_OK, now=now
    )
    _end_pairings(session, row.username, now, RemotePhoneModel.computer_id == row.id, actor=actor)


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
        _detach(session, other, now, command_type="turn_off")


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


def create_challenge(session: Session, link_id: str, now: datetime) -> str:
    """Make the one open challenge of a link. A new one ends the one before it.

    Args:
        session: Open session; committed here.
        link_id: The desktop link of the caller.
        now: Current UTC time.

    Returns:
        The challenge, as base64url. The database holds only its hash.

    Raises:
        DomainError: 401 ``desktop.link_revoked`` when the link ended.
    """
    challenge = to_base64(secrets.token_bytes(_CHALLENGE_BYTES))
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


def _take_remote_scope(session: Session, link_id: str) -> None:
    """Take the ``remote`` scope from a link, which stays signed in for everything else.

    Args:
        session: Open session; the caller commits.
        link_id: The desktop link.
    """
    link = session.get(DesktopLinkModel, link_id, with_for_update=True, populate_existing=True)
    if link is not None:
        link.scopes = " ".join(scope for scope in link.scopes.split() if scope != REMOTE_SCOPE)


def _approved_at(session: Session, link_id: str) -> datetime:
    """Return when a person approved a link in the browser.

    The link starts only when the computer exchanges the code, up to a minute
    after the approval.

    Args:
        session: Open session.
        link_id: A desktop link that exists.

    Returns:
        The time of the link code, or of the link when it has no code.
    """
    approved = session.scalar(
        select(func.min(DesktopLinkCodeModel.created_at)).where(DesktopLinkCodeModel.link_id == link_id)
    )
    return as_utc(approved or session.get_one(DesktopLinkModel, link_id).created_at)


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
            or ``remote.invalid_signature``; 401 when the account is gone; 403
            ``desktop.scope_missing`` when the computer was removed after the
            person approved this link; 409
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
    raw = _contract(read_public_key, public_key, "remote.invalid_key")
    proof = _contract(read_exact(SIGNATURE_BYTES), signature, "remote.invalid_signature")
    nonce = _contract(read_exact(_CHALLENGE_BYTES), challenge, "remote.challenge_invalid")
    computer = computer_id_for(raw)
    try:
        verify_signature(raw, proof, registration_message(nonce, computer, link_id))
    except RemoteControlError as error:
        raise DomainError("remote.invalid_signature", status=400) from error

    _lock_account(session, username)
    # Again, under the lock: a removal of this computer took the scope while this call waited.
    scopes = session.scalar(
        select(DesktopLinkModel.scopes).where(DesktopLinkModel.id == link_id, *_live_link(now, phone=False))
    )
    if REMOTE_SCOPE not in (scopes or "").split():
        raise DomainError("desktop.scope_missing", status=403, scope=REMOTE_SCOPE)
    row = session.get(RemoteComputerModel, (username, computer), with_for_update=True, populate_existing=True)
    if row is not None and row.removed_at is not None and _approved_at(session, link_id) <= as_utc(row.removed_at):
        # The key shows that this link belongs to the removed computer, so it loses the scope as the other one did.
        _take_remote_scope(session, link_id)
        session.commit()
        raise DomainError("desktop.scope_missing", status=403, scope=REMOTE_SCOPE)
    _detach_other_computers(session, username, link_id, computer, now)
    # A computer that signed out or turned phone control off frees its place: no phone can use it.
    others = session.scalar(
        select(func.count())
        .select_from(RemoteComputerModel)
        .where(
            RemoteComputerModel.username == username,
            RemoteComputerModel.id != computer,
            RemoteComputerModel.enabled.is_(True),
            _computer_linked(now),
        )
    )
    if (others or 0) >= settings.remote_control_max_computers:
        raise DomainError("remote.computer_limit", status=409, limit=settings.remote_control_max_computers)
    if row is None:
        row = RemoteComputerModel(username=username, id=computer, public_key=public_key, created_at=now)
        session.add(row)
    if row.link_id in (None, _NO_LINK):
        # Also for a computer that comes back, so that a late repeat of its removal does nothing.
        row.removal_id = f"rc_{uuid.uuid4()}"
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
    device_key = _contract(read_public_key, device_public_key, "remote.invalid_key")
    command_key = _contract(read_public_key, command_public_key, "remote.invalid_key")
    _lock_account(session, username)
    row = _own_computer(session, username, computer, link_id)
    computer_name = row.name
    # The contract refuses a shared key. One key for both roles would skip the Face ID question of the command key.
    if len({row.public_key, device_public_key, command_public_key}) != 3:
        raise DomainError("remote.invalid_key", status=400)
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
        phone_id=phone_id_for(device_key, command_key),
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
        _confirm(session, phone, now)
    session.commit()


def _confirm(session: Session, phone: RemotePhoneModel, now: datetime) -> None:
    """Mark a pairing as removed and confirmed.

    Args:
        session: Open session; the caller commits.
        phone: The locked pairing.
        now: Current UTC time.
    """
    phone.removed_at = phone.removed_at or now
    phone.removal_confirmed_at = now
    record_audit(
        session,
        phone.username,
        actor=ACTOR_COMPUTER,
        computer=phone.computer_id,
        command_type="confirm_removal",
        result=RESULT_OK,
        now=now,
    )


def sync_phones(
    session: Session, username: str, computer: str, link_id: str, phone_ids: Collection[str], now: datetime
) -> None:
    """Confirm the removal of each phone that the computer does not have any more.

    A phone that the computer names keeps its state, so a phone that a person
    removed stays removed.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        computer: The computer id.
        link_id: The desktop link of the caller.
        phone_ids: The contract ids of all phones that are paired on the computer.
        now: Current UTC time.

    Raises:
        DomainError: 404 ``remote.computer_not_found``.
    """
    _own_computer(session, username, computer, link_id).last_seen_at = now
    gone = session.scalars(
        select(RemotePhoneModel)
        .where(
            RemotePhoneModel.username == username,
            RemotePhoneModel.computer_id == computer,
            RemotePhoneModel.removal_confirmed_at.is_(None),
            RemotePhoneModel.phone_id.not_in(phone_ids),
        )
        .order_by(RemotePhoneModel.id)
        .with_for_update()
    ).all()
    for phone in gone:
        _confirm(session, phone, now)
    session.commit()


def account_devices(
    session: Session, username: str, now: datetime
) -> list[tuple[RemoteComputerModel, list[tuple[RemotePhoneModel, bool]]]]:
    """List each computer of an account with its phones, for the web.

    A computer that a person removed or that a key change detached comes only
    with the phones whose removal it did not confirm, and only while they can
    still have a direct connection to it. The rows stay unconfirmed after that: if
    the key comes back, that computer still learns which phones it must delete.

    Args:
        session: Open session.
        username: The account.
        now: Current UTC time.

    Returns:
        The computers by name. Each phone has True when its pairing ended.
    """
    phones: dict[str, list[tuple[RemotePhoneModel, bool]]] = {}
    for phone, ended in _open_phones(session, username, now):
        phones.setdefault(phone.computer_id, []).append((phone, ended))
    computers = session.scalars(
        select(RemoteComputerModel)
        .where(RemoteComputerModel.username == username)
        .order_by(RemoteComputerModel.name, RemoteComputerModel.id)
    ).all()
    devices = []
    for computer in computers:
        own = phones.get(computer.id, [])
        if is_detached(computer):
            own = [(phone, ended) for phone, ended in own if _can_still_connect(phone, now)]
            if not own:
                continue
        devices.append((computer, own))
    return devices


def is_detached(computer: RemoteComputerModel) -> bool:
    """Return whether a person removed a computer, or a key change replaced it."""
    return computer.link_id == _NO_LINK


def _can_still_connect(phone: RemotePhoneModel, now: datetime) -> bool:
    """Return whether a removed phone can still have a direct connection to a computer that did not hear of it."""
    return phone.removed_at is not None and as_utc(phone.removed_at) + DETACHED_WARNING > now


def signed_out_computers(session: Session, username: str, now: datetime) -> set[str]:
    """Return the ids of the computers whose link cannot sign in any more.

    Args:
        session: Open session.
        username: The account.
        now: Current UTC time.

    Returns:
        The computer ids.
    """
    return set(
        session.scalars(
            select(RemoteComputerModel.id).where(RemoteComputerModel.username == username, ~_computer_linked(now))
        )
    )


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


def remove_computer(session: Session, username: str, removal_id: str, now: datetime, *, actor: str) -> None:
    """Remove a computer: it goes off, its pairings end and its place is free.

    The link of the computer also loses the ``remote`` scope. The program on
    the computer has the key and could prove it again by itself, so only a new
    approval in the browser, by a person, can bring the computer back. The
    link stays signed in for everything else.

    Args:
        session: Open session; committed here.
        username: The account of the caller.
        removal_id: The id from the list of the web or of a phone.
        now: Current UTC time.
        actor: ``web`` or the link id of a phone.

    Raises:
        DomainError: 401 when the account is gone; 404 ``remote.computer_not_found``.
    """
    _lock_account(session, username)
    row = session.scalar(
        select(RemoteComputerModel)
        .where(RemoteComputerModel.username == username, RemoteComputerModel.removal_id == removal_id)
        .with_for_update()
    )
    if row is None:
        raise DomainError("remote.computer_not_found", status=404)
    if row.link_id == _NO_LINK:
        return
    _take_remote_scope(session, row.link_id)
    # The row stays, so register_computer can refuse a link that a person approved before this moment.
    row.removed_at = now
    _detach(session, row, now, actor=actor, command_type="remove_computer")
    session.commit()
