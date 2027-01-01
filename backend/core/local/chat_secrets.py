"""Hold the secrets that a CLI chat on this Mac asks its user for.

The user types a value in a card, and the agent gets one of two things. A
``secretRef`` works once, in the chat that asked, and only Skynet's own tools
can open it. A ``file`` is an owner-only file that the agent's commands read.
A value waits only in this process's memory or in that file. It never goes to
the database, the chat, the event stream, a log or an error text. Both ways end
after 24 hours, or when the chat is deleted.

Ported from T3 Code (``apps/server/src/secrets/SecretRequests.ts`` and
``packages/contracts/src/secretRequest.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from ..config import settings

logger = logging.getLogger(__name__)

SECRET_TTL_SECONDS = 24 * 60 * 60
_SWEEP_SECONDS = 60 * 60
MAX_VALUE_CHARS = 65_536
DELIVERY_REF = "secretRef"
DELIVERY_FILE = "file"
# The one value of a card that has no fields.
SINGLE_FIELD = "value"

_REF = re.compile(r"^secret-ref:[0-9a-f]{32}$")
_FILE_NAME = re.compile(r"^[0-9a-f]{32}(\.partial)?$")
_SAVED_FILE_NOTE = "Read it inside commands and never print it. Skynet deletes it after 24 hours."
_NOTES = {
    "declined": "The user declined. Do not ask for it in the chat or another way. Say what is blocked and go on without it.",
    "cancelled": "The card closed with the run. Ask again with a new clientRequestId only if you still need the secret.",
    "timed_out": "No answer in time. Do not ask in the chat. Ask again with a new clientRequestId only if you still need it.",
}


class ChatSecretError(Exception):
    """A refused step, with a reason code that never holds a value."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: The reason code.
        """
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Card:
    """A card that waits for the user."""

    owner: str
    conversation_id: str
    delivery: str
    # Whether the user must fill each field, by its name.
    fields: dict[str, bool]
    request_id: str | None
    values: dict[str, str] | None = field(default=None, repr=False)


@dataclass
class _Stored:
    """A value that waits for its one use."""

    owner: str
    conversation_id: str
    saved_at: float
    value: str = field(repr=False)


class ChatSecrets:
    """The open cards, the one-use values and the secret files of this Mac's chats."""

    def __init__(self, root: Path) -> None:
        """Start with no card and no value.

        Args:
            root: The folder for the secret files, outside every repository.
        """
        self._root = root
        self._lock = threading.RLock()
        self._cards: dict[tuple[str, str], _Card] = {}
        self._stored: dict[str, _Stored] = {}
        self._timer: threading.Timer | None = None
        # What a call with a clientRequestId ended with, so a retry shows no second card.
        self._ended: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}

    def earlier_result(self, owner: str, conversation_id: str, request_id: str | None) -> dict[str, Any] | None:
        """Return the result of an earlier call with the same id.

        Args:
            owner: The chat's user.
            conversation_id: The chat.
            request_id: The call's ``clientRequestId``.

        Returns:
            The earlier result, or ``None`` when the card must show.

        Raises:
            ChatSecretError: ``already_open`` while the earlier card still waits.
        """
        if not request_id:
            return None
        self.sweep()
        with self._lock:
            if any(
                (card.owner, card.conversation_id, card.request_id) == (owner, conversation_id, request_id)
                for card in self._cards.values()
            ):
                raise ChatSecretError("already_open")
            ended = self._ended.get((owner, conversation_id, request_id))
        return ended[1] if ended else None

    def open(
        self,
        owner: str,
        conversation_id: str,
        call_id: str,
        *,
        delivery: str,
        fields: Mapping[str, bool] | None = None,
        request_id: str | None = None,
    ) -> None:
        """Start to wait for a card's values.

        Args:
            owner: The chat's user, the only one who may answer.
            conversation_id: The chat.
            call_id: The tool call, which the card names.
            delivery: ``secretRef`` or ``file``.
            fields: Whether each field is required, by its name; a card with one value has none.
            request_id: The call's ``clientRequestId``.
        """
        self.sweep()
        with self._lock:
            self._cards[(owner, call_id)] = _Card(
                owner, conversation_id, delivery, dict(fields or {SINGLE_FIELD: True}), request_id or None
            )

    def answer(self, owner: str, call_id: str, values: Mapping[str, str]) -> None:
        """Keep what the user typed until the card's approval arrives.

        Args:
            owner: The signed-in user.
            call_id: The card's tool call.
            values: The typed values by field; one value has the field ``value``.

        Raises:
            ChatSecretError: ``not_found``, ``already_answered`` or ``fields_mismatch``.
        """
        filled = {name: value for name, value in values.items() if value}
        with self._lock:
            card = self._cards.get((owner, call_id))
            if card is None:
                raise ChatSecretError("not_found")
            if card.values is not None:
                raise ChatSecretError("already_answered")
            required = {name for name, needed in card.fields.items() if needed}
            if not filled or not required <= filled.keys() <= card.fields.keys():
                raise ChatSecretError("fields_mismatch")
            if any(len(value) > MAX_VALUE_CHARS for value in filled.values()):
                raise ChatSecretError("fields_mismatch")
            card.values = filled

    def close(self, owner: str, call_id: str, outcome: str) -> dict[str, Any]:
        """End a card and build what the agent reads.

        An approval with no value, such as one that came from outside the card, counts as declined.

        Args:
            owner: The chat's user.
            call_id: The card's tool call.
            outcome: ``saved``, ``declined``, ``cancelled`` or ``timed_out``.

        Returns:
            The result, which never holds a value.

        Raises:
            ChatSecretError: ``store_failed`` when the file cannot be written; nothing of the card stays then.
        """
        with self._lock:
            card = self._cards.pop((owner, call_id), None)
            if outcome != "saved" or card is None or card.values is None:
                outcome = "declined" if outcome == "saved" else outcome
                result: dict[str, Any] = {"status": outcome, "note": _NOTES[outcome]}
            elif card.delivery == DELIVERY_FILE:
                result = self._save_files(card, card.values)
            else:
                ref = f"secret-ref:{secrets.token_hex(16)}"
                self._stored[ref] = _Stored(owner, card.conversation_id, time.time(), card.values[SINGLE_FIELD])
                result = {"status": "saved", "secretRef": ref}
            if card is not None and card.request_id:
                self._ended[(owner, card.conversation_id, card.request_id)] = (time.time(), result)
            return result

    def consume(self, owner: str, conversation_id: str, refs: Sequence[str]) -> list[str]:
        """Take the values of one-use references, all of them or none.

        Only a Skynet tool may call this, and it must not return or log what it gets.

        Args:
            owner: The chat's user.
            conversation_id: The chat that uses them.
            refs: The references.

        Returns:
            The values in the same order.

        Raises:
            ChatSecretError: ``invalid_ref``, ``ref_expired``, or ``ref_unavailable`` for a used or unknown
                reference and for one of another chat.
        """
        if not all(isinstance(ref, str) and _REF.fullmatch(ref) for ref in refs):
            raise ChatSecretError("invalid_ref")
        with self._lock:
            found = [self._stored.get(ref) for ref in refs]
            if len(set(refs)) != len(refs):
                raise ChatSecretError("ref_unavailable")
            for stored in found:
                if stored is None or (stored.owner, stored.conversation_id) != (owner, conversation_id):
                    raise ChatSecretError("ref_unavailable")
                if time.time() - stored.saved_at >= SECRET_TTL_SECONDS:
                    self.sweep()
                    raise ChatSecretError("ref_expired")
            return [self._stored.pop(ref).value for ref in refs]

    def forget_chat(self, conversation_id: str) -> None:
        """Delete everything of a deleted chat: its cards, its values and its files.

        Args:
            conversation_id: The chat.
        """
        with self._lock:
            self._cards = {key: card for key, card in self._cards.items() if card.conversation_id != conversation_id}
            self._stored = {ref: kept for ref, kept in self._stored.items() if kept.conversation_id != conversation_id}
            self._ended = {key: kept for key, kept in self._ended.items() if key[1] != conversation_id}
            shutil.rmtree(self._folder(conversation_id), ignore_errors=True)

    def sweep(self) -> None:
        """Delete the values and the files that are older than 24 hours."""
        oldest = time.time() - SECRET_TTL_SECONDS
        with self._lock:
            self._stored = {ref: kept for ref, kept in self._stored.items() if kept.saved_at > oldest}
            self._ended = {key: kept for key, kept in self._ended.items() if kept[0] > oldest}
            for path in self._root.glob("*/*"):
                try:
                    if _FILE_NAME.fullmatch(path.name) and path.lstat().st_mtime <= oldest:
                        path.unlink()
                        path.parent.rmdir()
                except OSError:
                    # The folder still holds a newer file, or the file is gone already.
                    continue

    def sweep_hourly(self) -> None:
        """Sweep now, and each hour while a file is left. The app calls this at its start."""
        with self._lock:
            self._timer = None
            self.sweep()
            if any(self._root.glob("*/*")):
                self._plan_sweep()

    def _save_files(self, card: _Card, values: Mapping[str, str]) -> dict[str, Any]:
        """Write each value of a card to its own file.

        Args:
            card: The card.
            values: The values by field.

        Returns:
            The result with the path of one value, or the path of each field.

        Raises:
            ChatSecretError: ``store_failed``; no file of the card stays then.
        """
        written: dict[str, Path] = {}
        try:
            for name, value in values.items():
                written[name] = self._write(card.conversation_id, value)
        except ChatSecretError:
            for path in written.values():
                path.unlink(missing_ok=True)
            raise
        if card.fields.keys() == {SINGLE_FIELD}:
            return {"status": "saved", "file": str(written[SINGLE_FIELD]), "note": _SAVED_FILE_NOTE}
        return {
            "status": "saved",
            "files": {name: str(path) for name, path in written.items()},
            "note": _SAVED_FILE_NOTE,
        }

    def _write(self, conversation_id: str, value: str) -> Path:
        """Write a value to a new owner-only file, and plan its deletion.

        Args:
            conversation_id: The chat.
            value: The value.

        Returns:
            The file.

        Raises:
            ChatSecretError: ``store_failed`` when the disk refuses.
        """
        folder = self._folder(conversation_id)
        path = folder / secrets.token_hex(16)
        partial = path.with_name(f"{path.name}.partial")
        try:
            for part in (self._root, folder):
                part.mkdir(mode=0o700, parents=True, exist_ok=True)
                part.chmod(0o700)
            descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(value.encode())
            partial.replace(path)
            written = True
        except (OSError, UnicodeEncodeError):
            partial.unlink(missing_ok=True)
            written = False
        if not written:
            # Outside the handler: an encode error holds the text, and the new error would keep it as its context.
            logger.warning("A secret file of a chat could not be written.")
            raise ChatSecretError("store_failed")
        self._plan_sweep()
        return path

    def _plan_sweep(self) -> None:
        """Sweep again in an hour, unless a sweep is planned already."""
        with self._lock:
            if self._timer is None:
                self._timer = threading.Timer(_SWEEP_SECONDS, self.sweep_hourly)
                self._timer.daemon = True
                self._timer.start()

    def _folder(self, conversation_id: str) -> Path:
        """Return the folder of a chat's files.

        Args:
            conversation_id: The chat.

        Returns:
            The folder; its name is a hash, so no chat id can name a path.
        """
        return self._root / hashlib.sha256(conversation_id.encode()).hexdigest()[:32]


@cache
def get_chat_secrets() -> ChatSecrets:
    """Return this process's store.

    Returns:
        The store, with its files in the app's data folder.
    """
    root = Path(settings.local_state_dir) if settings.local_state_dir else Path(tempfile.gettempdir())
    return ChatSecrets(root / "chat-secrets")
