"""Receive the photos and files that a paired phone sends into a chat (SKY-1734). [INTERNAL]

A phone begins a transfer, sends its parts in order and ends it. The bytes stay
in a temporary file until the size and the hash are correct. Then the present
chat media route stores them, so its limits and types also apply here.

The bridge checks the form and the limits of each command first. ``Handler``
then calls ``AttachmentTransfers`` with the id of the phone. The calls block on
the disk and the database, so they run in a worker thread.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryFile
from threading import Lock, RLock, Timer
from typing import Any, BinaryIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from fastapi.routing import APIRoute
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from ....api.auth import AuthenticatedUser
from ....api.routers.chat_media import (
    MAX_ATTACHMENT_BYTES,
    MAX_MEDIA_BYTES,
    create_chat_media_router,
    sniff_media,
)
from ....config import settings
from ....remote_control.pairing import RemoteControlError, read_base64
from ....remote_control.protocol import Code, Result
from ....storage.models import ChatMediaModel
from ....storage.usage import queued_chat_media, sweep_unsent_chat_media
from ..policy import LimitError
from .base import CommandContext, GroupHandler, PhoneEnd, Run, Services, failed

logger = logging.getLogger(__name__)

MAX_PART_BYTES = 128 * 1024
# An open transfer goes away this long after its last part. A lost connection does not end it, so the phone can continue.
TRANSFER_SECONDS = 600
# After this time with no part, another file can take the place of a transfer that the phone left behind.
BUSY_SECONDS = 30
# The database writes the file one more time in its journal, and the disk must not get full for the other programs.
MIN_FREE_BYTES = 200 * 1024 * 1024
_FOLDER = "remote-attachments"
_SENT = "sent.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STORE_CODES = {409: "storage_full", 413: "too_large", 415: "unsupported_type", 429: "rate_limited"}


class AttachmentRefusedError(Exception):
    """A command that the computer refuses, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``busy``, ``disk_full``, ``invalid``, ``invalid_part``, ``not_found``, ``not_saved``,
                ``rate_limited``, ``storage_full``, ``too_large``, ``unsupported_type``,
                ``wrong_hash``, ``wrong_part`` or ``wrong_size``.
        """
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Offer:
    """What the phone says about a file before it sends the bytes."""

    name: str
    mime_type: str
    size: int
    sha256: str


@dataclass
class _Transfer:
    """One transfer of one phone.

    ``stored`` is the answer to the end, kept so that a repeated end returns it.
    ``storing`` is held while the end runs. A second end waits for it and gets the same file.
    """

    offer: _Offer
    file: BinaryIO
    timer: Timer
    id: str
    original: bool = True
    received: int = 0
    next_part: int = 0
    last_part: bytes = b""
    last_seen: float = field(default_factory=time.monotonic)
    digest: Any = field(default_factory=hashlib.sha256)
    stored: dict[str, Any] | None = None
    storing: Lock = field(default_factory=Lock)


# Stores the file: the open file, its offer and whether it is a file original.
StoreFile = Callable[[BinaryIO, _Offer, bool], dict[str, Any]]


class AttachmentTransfers:
    """The transfers of all paired phones, at most one for each phone."""

    def __init__(self, store: StoreFile, folder: Path) -> None:
        """Keep the store and the folder.

        Args:
            store: Stores a complete file and returns the answer for the phone.
            folder: The private folder for the temporary files.
        """
        self._store = store
        self._folder = folder
        self._transfers: dict[str, _Transfer] = {}
        # The store of a large file takes long, so it runs without this lock.
        self._lock = RLock()

    def begin(self, phone_id: str, *, name: str, mime_type: str, size: int, sha256: str) -> dict[str, Any]:
        """Open a transfer, or continue the open transfer of the same file.

        Args:
            phone_id: The phone that sends.
            name: The file name on the phone. It never becomes a path.
            mime_type: The type that the phone claims.
            size: The number of bytes.
            sha256: The hash of the file, in lowercase hex.

        Returns:
            ``transfer_id``, and ``next_part``: the number of the part to send next.

        Raises:
            AttachmentRefusedError: ``invalid``, ``too_large``, ``busy`` or ``disk_full``.
        """
        texts = isinstance(name, str) and isinstance(mime_type, str) and isinstance(sha256, str)
        if not texts or type(size) is not int or size < 0 or not _SHA256.fullmatch(sha256):
            raise AttachmentRefusedError("invalid")
        if size > MAX_ATTACHMENT_BYTES:
            raise AttachmentRefusedError("too_large")
        offer = _Offer(name, mime_type, size, sha256)
        with self._lock:
            transfer = self._transfers.get(phone_id)
            if transfer is None or transfer.stored is not None or transfer.offer != offer:
                if transfer and transfer.stored is None and time.monotonic() - transfer.last_seen < BUSY_SECONDS:
                    raise AttachmentRefusedError("busy")
                self.drop(phone_id)
                transfer = self._open(phone_id, offer)
            return {"transfer_id": transfer.id, "next_part": transfer.next_part}

    def part(self, phone_id: str, transfer_id: str, *, index: int, data: bytes) -> dict[str, Any]:
        """Add the next part to a transfer.

        The last part can come again, because its answer can get lost.

        Args:
            phone_id: The phone that sends.
            transfer_id: The open transfer.
            index: The number of the part, from 0.
            data: The bytes of the part.

        Returns:
            ``next_part``: the number of the part to send next.

        Raises:
            AttachmentRefusedError: ``not_found``, ``wrong_part``, ``invalid_part`` or
                ``too_large``. Only ``wrong_part`` for a gap keeps the transfer.
        """
        with self._lock:
            transfer = self._find(phone_id, transfer_id)
            if transfer.stored is not None:
                raise AttachmentRefusedError("not_found")
            if transfer.next_part and index == transfer.next_part - 1:
                if hashlib.sha256(data).digest() != transfer.last_part:
                    raise self._stop(phone_id, "wrong_part")
                return {"next_part": transfer.next_part}
            if index != transfer.next_part:
                raise AttachmentRefusedError("wrong_part")
            if not 0 < len(data) <= MAX_PART_BYTES:
                raise self._stop(phone_id, "invalid_part")
            if transfer.received + len(data) > transfer.offer.size:
                raise self._stop(phone_id, "too_large")
            if index == 0:
                media = sniff_media(data, transfer.offer.mime_type)
                transfer.original = media is None or media.kind == "document"
                if media and transfer.offer.size > MAX_MEDIA_BYTES[media.kind]:
                    raise self._stop(phone_id, "too_large")
            try:
                transfer.file.write(data)
            except OSError as error:
                raise self._stop(phone_id, "not_saved") from error
            transfer.digest.update(data)
            transfer.last_part = hashlib.sha256(data).digest()
            transfer.received += len(data)
            transfer.next_part += 1
            transfer.last_seen = time.monotonic()
            transfer.timer.cancel()
            transfer.timer = self._timer(phone_id, transfer.id)
            return {"next_part": transfer.next_part}

    def end(self, phone_id: str, transfer_id: str) -> dict[str, Any]:
        """Check the whole file and store it.

        Args:
            phone_id: The phone that sends.
            transfer_id: The transfer with all its parts.

        Returns:
            The answer of the store: the media id, name, kind, type and size.

        Raises:
            AttachmentRefusedError: ``not_found``, ``wrong_size``, ``wrong_hash`` or a
                refusal of the store. The transfer is then gone.
        """
        with self._lock:
            transfer = self._find(phone_id, transfer_id)
        with transfer.storing:
            with self._lock:
                self._find(phone_id, transfer_id)
                if transfer.stored is not None:
                    return transfer.stored
            try:
                if transfer.received != transfer.offer.size:
                    raise AttachmentRefusedError("wrong_size")
                if transfer.digest.hexdigest() != transfer.offer.sha256:
                    raise AttachmentRefusedError("wrong_hash")
                transfer.stored = self._save(transfer)
            except AttachmentRefusedError:
                self.cancel(phone_id, transfer_id)
                raise
            finally:
                transfer.file.close()
            return transfer.stored

    def _save(self, transfer: _Transfer) -> dict[str, Any]:
        """Give a complete file to the store.

        Args:
            transfer: The transfer.

        Returns:
            The answer of the store.

        Raises:
            AttachmentRefusedError: The store refused the file, or failed.
        """
        try:
            transfer.file.seek(0)
            return self._store(transfer.file, transfer.offer, transfer.original)
        except HTTPException as error:
            raise AttachmentRefusedError(_STORE_CODES.get(error.status_code, "not_saved")) from error
        except Exception as error:
            # A full disk comes from the database as one of many errors. The text can hold the file, so only the
            # type goes to the log.
            logger.warning("Did not store a file from a phone: %s", type(error).__name__)
            raise AttachmentRefusedError("not_saved") from error

    def cancel(self, phone_id: str, transfer_id: str) -> str | None:
        """Delete a transfer that the phone cancels. A transfer that is gone is no error.

        Args:
            phone_id: The phone that sends.
            transfer_id: The transfer.

        Returns:
            The media id, when the store already has the file of this transfer.
        """
        with self._lock:
            transfer = self._transfers.get(phone_id)
            if transfer is None or transfer.id != transfer_id:
                return None
            self.drop(phone_id)
            return transfer.stored["id"] if transfer.stored else None

    def drop(self, phone_id: str) -> None:
        """Delete the transfer of a phone.

        Args:
            phone_id: The phone.
        """
        with self._lock:
            transfer = self._transfers.pop(phone_id, None)
            if transfer is not None:
                transfer.timer.cancel()
                # The store still reads the file. The end closes it.
                if not transfer.storing.locked():
                    transfer.file.close()

    def _open(self, phone_id: str, offer: _Offer) -> _Transfer:
        """Open the temporary file of a transfer and start its time limit.

        Args:
            phone_id: The phone that sends.
            offer: The file that the phone offers.

        Returns:
            The transfer.

        Raises:
            AttachmentRefusedError: ``disk_full`` with too little free space, or ``not_saved`` when the computer
                cannot make the file.
        """
        try:
            _make_private(self._folder)
            # One copy for the temporary file, one for the database and one for its journal.
            if shutil.disk_usage(self._folder).free < MIN_FREE_BYTES + 3 * offer.size:
                raise AttachmentRefusedError("disk_full")
            # The file has no name, or the system deletes it with the process. A crash leaves nothing.
            file = TemporaryFile(dir=self._folder)  # noqa: SIM115 - closed in drop() and end()
        except OSError as error:
            raise AttachmentRefusedError("not_saved") from error
        transfer_id = str(uuid4())
        transfer = _Transfer(offer, file, self._timer(phone_id, transfer_id), transfer_id)
        self._transfers[phone_id] = transfer
        return transfer

    def _timer(self, phone_id: str, transfer_id: str) -> Timer:
        """Start the time limit of a transfer.

        Args:
            phone_id: The phone that sends.
            transfer_id: The transfer.

        Returns:
            The running timer.
        """
        timer = Timer(TRANSFER_SECONDS, self.cancel, (phone_id, transfer_id))
        timer.daemon = True
        timer.start()
        return timer

    def _find(self, phone_id: str, transfer_id: str) -> _Transfer:
        """Return the transfer of this phone.

        Args:
            phone_id: The phone that sends.
            transfer_id: The id that the phone names.

        Returns:
            The transfer.

        Raises:
            AttachmentRefusedError: ``not_found``, also for the transfer of another phone.
        """
        transfer = self._transfers.get(phone_id)
        if transfer is None or transfer.id != transfer_id:
            raise AttachmentRefusedError("not_found")
        return transfer

    def _stop(self, phone_id: str, code: str) -> AttachmentRefusedError:
        """Delete the transfer of a phone and build the refusal.

        Args:
            phone_id: The phone that sends.
            code: The code for the phone.

        Returns:
            The error to raise.
        """
        self.drop(phone_id)
        return AttachmentRefusedError(code)


def _make_private(folder: Path) -> None:
    """Make a folder that only this user can open.

    Args:
        folder: The folder.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)


class SentFiles:
    """The media ids that each phone sent, on the disk, so that a draft still works after a restart of the app."""

    def __init__(self, folder: Path) -> None:
        """Keep the folder.

        Args:
            folder: The private folder of the attachments.
        """
        self._folder = folder
        self._lock = RLock()

    def has(self, phone_id: str, media_id: str) -> bool:
        """Tell whether a phone sent a file.

        Args:
            phone_id: The phone.
            media_id: The id that it names.
        """
        with self._lock:
            return media_id in self._read().get(phone_id, ())

    def add(self, phone_id: str, media_id: str, is_stored: Callable[[list[str]], set[str]]) -> None:
        """Record a file, and leave out the files that are gone.

        Args:
            phone_id: The phone.
            media_id: The new file.
            is_stored: Returns those of some ids that the media store still has.
        """
        with self._lock:
            sent = self._read()
            stored = is_stored([file for files in sent.values() for file in files])
            kept = {phone: [file for file in files if file in stored] for phone, files in sent.items()}
            files = kept.setdefault(phone_id, [])
            if media_id not in files:
                files.append(media_id)
            self._write({phone: files for phone, files in kept.items() if files})

    def remove(self, phone_id: str, media_id: str) -> None:
        """Take out a file that is gone.

        Args:
            phone_id: The phone that sent it.
            media_id: The file.
        """
        with self._lock:
            sent = self._read()
            if media_id in sent.get(phone_id, ()):
                sent[phone_id].remove(media_id)
                self._write({phone: files for phone, files in sent.items() if files})

    def forget(self, phone_id: str) -> None:
        """Forget the files of a phone that the person removed.

        Args:
            phone_id: The phone.
        """
        with self._lock:
            sent = self._read()
            if sent.pop(phone_id, None) is not None:
                self._write(sent)

    def _read(self) -> dict[str, list[str]]:
        """Read the record. With no record that can be read, no phone has a file."""
        try:
            return json.loads((self._folder / _SENT).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, sent: Mapping[str, list[str]]) -> None:
        """Replace the record in one step.

        Args:
            sent: The ids of each phone.
        """
        _make_private(self._folder)
        new = self._folder / f"{_SENT}.new"
        new.write_text(json.dumps(sent), encoding="utf-8")
        new.replace(self._folder / _SENT)


def attachment_transfers(job_store: Any, user: AuthenticatedUser, state_dir: Path) -> AttachmentTransfers:
    """Build the transfers of this computer over the present chat media store.

    Args:
        job_store: The application job store.
        user: The local user, who owns the stored files.
        state_dir: The local state folder of the app.

    Returns:
        The transfers.
    """
    routes = create_chat_media_router(job_store=job_store).routes
    # The route function holds all checks of an upload, so the phone gets the same ones.
    upload = next(route.endpoint for route in routes if isinstance(route, APIRoute) and route.name == "upload_media")

    def store(file: BinaryIO, offer: _Offer, original: bool) -> dict[str, Any]:
        """Store a file with the upload route.

        Args:
            file: The file, at its start.
            offer: What the phone said about the file.
            original: Whether to store the file as an original of any type.

        Returns:
            The stored file's id, name, kind, type and size.
        """
        declared = offer.mime_type.encode("ascii", "ignore").decode()
        headers = Headers({"content-type": declared})
        return upload(user, UploadFile(file, headers=headers), original, offer.name).model_dump()

    return AttachmentTransfers(store, state_dir / _FOLDER)


class Handler(GroupHandler):
    """The handler of the group ``attachments``."""

    group = "attachments"

    def __init__(self, services: Services) -> None:
        """Prepare the transfers. Nothing goes to the disk before a phone sends a file.

        Args:
            services: The services.
        """
        super().__init__(services)
        state_dir = Path(settings.local_state_dir)
        self._transfers = attachment_transfers(services.job_store, services.user, state_dir)
        self._sent = SentFiles(state_dir / _FOLDER)

    def commands(self) -> Mapping[str, Run]:
        """Return the commands of this group."""
        return {
            "attachments.begin": self._begin,
            "attachments.part": self._part,
            "attachments.end": self._end,
            "attachments.cancel": self._cancel,
        }

    def phone_ended(self, phone_id: str, reason: PhoneEnd) -> None:
        """Delete the open transfer, but keep it after a lost connection so that the phone can continue.

        Args:
            phone_id: The phone.
            reason: Why it is gone.
        """
        if reason == "ended":
            return
        self._transfers.drop(phone_id)
        if reason == "removed":
            self._sent.forget(phone_id)

    def is_own_file(self, phone_id: str, media_id: str) -> bool:
        """Tell whether a phone sent a file itself since it was paired, and the media store still has it.

        Args:
            phone_id: The phone.
            media_id: The id that the phone names.
        """
        return self._sent.has(phone_id, media_id) and bool(self._stored([media_id]))

    def _stored(self, media_ids: list[str]) -> set[str]:
        """Return those of some ids that the media store still has for the local user.

        Args:
            media_ids: The ids.
        """
        with Session(self.services.engine) as session:
            return set(
                session.scalars(
                    select(ChatMediaModel.id).where(
                        ChatMediaModel.id.in_(media_ids), ChatMediaModel.username == self.services.user.username
                    )
                )
            )

    def _begin(self, context: CommandContext) -> Result:
        """Open or continue a transfer. The old files that no message used go first, so they take no space.

        Args:
            context: The command.

        Returns:
            The id of the transfer, or the reason of the refusal.
        """
        body = context.body
        if not settings.local_state_dir:
            return failed("not_saved")
        try:
            sha256 = read_base64(body["sha256"]).hex()
            with context.commit():
                sweep_unsent_chat_media(self.services.engine, self.services.user.username)
                begun = self._transfers.begin(
                    context.phone_id, name=body["name"], mime_type=body["media_type"], size=body["size"], sha256=sha256
                )
        except RemoteControlError:
            return failed("invalid")
        except AttachmentRefusedError as error:
            return failed(error.code)
        return Result(Code.OK, {"transfer_id": begun["transfer_id"]})

    def _part(self, context: CommandContext) -> Result:
        """Add a part.

        Args:
            context: The command.

        Returns:
            An empty result, or the reason of the refusal.
        """
        body = context.body
        try:
            data = read_base64(body["data"])
            with context.commit():
                self._transfers.part(context.phone_id, body["transfer_id"], index=body["index"], data=data)
        except RemoteControlError:
            self._transfers.cancel(context.phone_id, body["transfer_id"])
            return failed("invalid_part")
        except AttachmentRefusedError as error:
            return failed(error.code)
        return Result(Code.OK)

    def _end(self, context: CommandContext) -> Result:
        """Store the complete file, and record that this phone sent it.

        Args:
            context: The command.

        Returns:
            The media id, or the reason of the refusal.
        """
        transfer_id = context.body["transfer_id"]
        try:
            # The commit holds back each change of the limits, so the slow store comes before it.
            media_id = self._transfers.end(context.phone_id, transfer_id)["id"]
        except AttachmentRefusedError as error:
            return failed(error.code)
        try:
            with context.commit():
                self._sent.add(context.phone_id, media_id, self._stored)
        except OSError:
            # The transfer stays, so the phone can end it again. With no record it could not send the file.
            return failed("not_saved")
        except LimitError:
            # A repeated end can come after the phone got the file.
            if not self._sent.has(context.phone_id, media_id):
                self._transfers.cancel(context.phone_id, transfer_id)
                self._delete(media_id)
            raise
        return Result(Code.OK, {"media_id": media_id})

    def _delete(self, media_id: str) -> None:
        """Delete a stored file that no chat and no message in a queue has.

        Args:
            media_id: The file.
        """
        with Session(self.services.engine) as session, session.begin():
            session.execute(
                delete(ChatMediaModel).where(
                    ChatMediaModel.id == media_id,
                    ChatMediaModel.conversation_id.is_(None),
                    ChatMediaModel.id.not_in(queued_chat_media(session, self.services.user.username)),
                )
            )

    def _cancel(self, context: CommandContext) -> Result:
        """Delete a transfer, and its file when the store already has it and no message uses it.

        Args:
            context: The command.

        Returns:
            An empty result, also when the transfer is gone.
        """
        media_id = self._transfers.cancel(context.phone_id, context.body["transfer_id"])
        if media_id is not None:
            self._delete(media_id)
            if not self._stored([media_id]):
                # On a full disk the id stays, and the record of the next file leaves it out.
                with suppress(OSError):
                    self._sent.remove(context.phone_id, media_id)
        return Result(Code.OK)
