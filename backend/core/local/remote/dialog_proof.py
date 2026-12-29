"""Hold a change of phone control until the person agrees in a native dialog (SKY-1739).

A local program can call the local routes, so a route never turns on or raises a
limit. It only asks: this module keeps the change with an id and a random
challenge. The desktop main process reads the change, shows it in a native
dialog, and proves the answer with an HMAC under ``REMOTE_CONSENT_SECRET``,
which only the secrets file holds. A web page, a chat's command in the sandbox
and a child process do not have that key. It is not a setting, so a value in the
environment or in a ``.env`` file does nothing.

The proof is HMAC-SHA256 over :func:`canonical`. The desktop process builds
those bytes from the values that it showed, so a proof is worth nothing for
other values. A change ends after its one use, after :data:`CHANGE_SECONDS`, and
when the backend stops, because it is only in memory.

The change for a phone also has two functions of the pairing. ``allow`` gives the
phone with its keys, and only a correct proof leads to its call. ``refuse`` runs
one time when the change ends and no phone is stored, so that the phone hears it.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from ...config import read_secrets_file
from ...remote_control.pairing import PairedPhone

logger = logging.getLogger(__name__)

SECRET_KEY = "REMOTE_CONSENT_SECRET"
LABEL = b"skynet-remote-consent-v1"
CHANGE_SECONDS = 120
# More open questions than a person can answer. The oldest one goes away, so the memory stays small.
_WAITING_MAX = 20
_SECRET_FORM = re.compile(r"[0-9a-f]{64}")


class ConsentError(Exception):
    """Say that a change of phone control did not happen."""


class NoDialogError(ConsentError):
    """The desktop app gave no secret, so nobody can prove an answer."""


class ChangeEndedError(ConsentError):
    """The change is not known, was used, or is too old."""


class WrongProofError(ConsentError):
    """The proof does not belong to this change."""


@dataclass(frozen=True)
class Change:
    """A change that needs the person. ``fields`` are the names and values that the dialog shows, in order."""

    action: str
    fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class WaitingChange:
    """A change that waits for the dialog. ``expires_at`` is in Unix seconds."""

    id: str
    username: str
    # Not in the repr: it holds the digits of a pairing and the title of a chat.
    change: Change = field(repr=False)
    challenge: bytes = field(repr=False)
    expires_at: int
    # The wall clock can go back, and the monotonic clock can stop in sleep. The first one that ends counts.
    ends_monotonic: float = field(repr=False)
    allow: Callable[[], PairedPhone] | None = field(default=None, repr=False)
    refuse: Callable[[], None] | None = field(default=None, repr=False)

    def ended(self) -> bool:
        """Tell whether the time for the answer is over.

        Returns:
            True when one of the two clocks says so.
        """
        return time.time() >= self.expires_at or time.monotonic() >= self.ends_monotonic

    def tell_refused(self) -> None:
        """Tell the phone that it is not paired. An error there, such as a closed connection, changes nothing here."""
        if self.refuse is None:
            return
        try:
            self.refuse()
        except Exception as exc:
            logger.warning("A phone did not get the refusal of its pairing (%s)", type(exc).__name__)


_waiting: dict[str, WaitingChange] = {}
_lock = threading.Lock()


def _secret() -> bytes:
    """Read the key of the proofs.

    Returns:
        The 32 bytes.

    Raises:
        NoDialogError: The secrets file is missing or damaged, or its key is missing or has another form.
    """
    try:
        text = read_secrets_file().get(SECRET_KEY, "")
    except (OSError, ValueError):
        # Without the cause: the error of a damaged file can quote a part of a secret.
        raise NoDialogError from None
    if not _SECRET_FORM.fullmatch(text):
        raise NoDialogError
    return bytes.fromhex(text)


def _framed(parts: Iterable[bytes]) -> bytes:
    """Join byte strings so that no two lists give the same bytes.

    Args:
        parts: The byte strings.

    Returns:
        Each one after its length as four bytes, highest byte first.
    """
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def canonical(waiting: WaitingChange) -> bytes:
    """Build the exact bytes that a proof covers.

    Args:
        waiting: The change.

    Returns:
        :data:`LABEL` with no length, then with a length before each one: the change id, the challenge, the expiry
        as decimal text and the action. Then the count of the fields as four bytes, and each name and value with a length.
    """
    head = (waiting.id.encode(), waiting.challenge, str(waiting.expires_at).encode(), waiting.change.action.encode())
    pairs = [part.encode() for pair in waiting.change.fields for part in pair]
    return LABEL + _framed(head) + len(waiting.change.fields).to_bytes(4, "big") + _framed(pairs)


def ask(
    username: str,
    change: Change,
    *,
    allow: Callable[[], PairedPhone] | None = None,
    refuse: Callable[[], None] | None = None,
) -> WaitingChange:
    """Keep a change until the person answers.

    Args:
        username: The local user.
        change: The change.
        allow: For a phone: gives the phone after "Allow".
        refuse: For a phone: tells it that the change ended. It must not wait and must not use the database, because
            the caller can hold a lock there.

    Returns:
        The change with its id and its challenge.

    Raises:
        NoDialogError: No proof is possible, so the change is refused at once.
    """
    _secret()
    waiting = WaitingChange(
        id=secrets.token_urlsafe(16),
        username=username,
        change=change,
        challenge=secrets.token_bytes(32),
        expires_at=int(time.time()) + CHANGE_SECONDS,
        ends_monotonic=time.monotonic() + CHANGE_SECONDS,
        allow=allow,
        refuse=refuse,
    )
    with _lock:
        ended = [key for key, value in _waiting.items() if value.ended()]
        extra = len(_waiting) - len(ended) - _WAITING_MAX + 1
        ended += [key for key in _waiting if key not in ended][: max(extra, 0)]
        gone = [_waiting.pop(key) for key in ended]
        _waiting[waiting.id] = waiting
    for old in gone:
        old.tell_refused()
    if refuse is not None:
        # Nobody may ask for the change again, and the phone still waits for its answer.
        timer = threading.Timer(CHANGE_SECONDS, drop, (username, waiting.id))
        timer.daemon = True
        timer.start()
    return waiting


def _find(username: str, change_id: str) -> WaitingChange:
    """Look a change up. The caller holds the lock.

    Args:
        username: The local user.
        change_id: The id of the change.

    Returns:
        The change.

    Raises:
        ChangeEndedError: It does not wait any more, or it belongs to another user.
    """
    found = _waiting.get(change_id)
    if found is None or found.username != username or found.ended():
        raise ChangeEndedError
    return found


def read(username: str, change_id: str) -> WaitingChange:
    """Return a change for the dialog.

    Args:
        username: The local user.
        change_id: The id of the change.

    Returns:
        The change.

    Raises:
        ChangeEndedError: It does not wait any more.
    """
    with _lock:
        return _find(username, change_id)


def take(username: str, change_id: str, proof: str) -> WaitingChange:
    """Check the proof of the person's answer, and use the change up.

    Args:
        username: The local user.
        change_id: The id of the change.
        proof: The HMAC as 64 lower-case hex digits.

    Returns:
        The change that the person allowed. When the caller does not store it, it calls
        :meth:`WaitingChange.tell_refused`.

    Raises:
        NoDialogError: The backend has no key.
        ChangeEndedError: It does not wait any more.
        WrongProofError: The proof is for something else. The change still waits.
    """
    key = _secret()
    with _lock:
        waiting = _find(username, change_id)
        expected = hmac.new(key, canonical(waiting), hashlib.sha256).hexdigest()
        # As bytes, because compare_digest refuses text that is not ASCII with an error.
        if not hmac.compare_digest(expected.encode(), proof.encode("utf-8", "replace")):
            raise WrongProofError
        return _waiting.pop(change_id)


def drop(username: str, change_id: str) -> None:
    """End a change that the person refused, or whose time is over.

    Args:
        username: The local user.
        change_id: The id of the change.
    """
    with _lock:
        found = _waiting.get(change_id)
        if found is None or found.username != username:
            return
        del _waiting[change_id]
    found.tell_refused()


def drop_all(username: str) -> None:
    """End each change of a user.

    Args:
        username: The local user.
    """
    with _lock:
        gone = [_waiting.pop(key) for key in [key for key, value in _waiting.items() if value.username == username]]
    for waiting in gone:
        waiting.tell_refused()
