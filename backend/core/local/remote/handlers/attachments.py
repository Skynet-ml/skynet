"""Receive the photos and files that a paired phone sends into a chat (SKY-1734). [INTERNAL]

A phone begins a transfer, sends its parts in order and ends it. The bytes stay
in a temporary file until the size and the hash are correct. Then the present
chat media route stores them, so its limits and types also apply here.

The bridge decodes and checks each command first. It then calls
``AttachmentTransfers`` with the id of the phone. The calls block on the disk
and the database, so call them from a worker thread.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryFile
from threading import RLock, Timer
from typing import Any, BinaryIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from fastapi.routing import APIRoute
from starlette.datastructures import Headers

from ....api.auth import AuthenticatedUser
from ....api.routers.chat_media import (
    MAX_ATTACHMENT_BYTES,
    MAX_MEDIA_BYTES,
    create_chat_media_router,
    sniff_media,
)

MAX_PART_BYTES = 192 * 1024
TRANSFER_SECONDS = 600
_FOLDER = "remote-attachments"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STORE_CODES = {409: "storage_full", 413: "too_large", 415: "unsupported_type", 429: "rate_limited"}


class AttachmentRefusedError(Exception):
    """A command that the computer refuses, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``busy``, ``invalid``, ``invalid_part``, ``not_found``, ``not_saved``,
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
    """

    offer: _Offer
    file: BinaryIO
    timer: Timer
    id: str = field(default_factory=lambda: str(uuid4()))
    original: bool = True
    received: int = 0
    next_part: int = 0
    last_part: bytes = b""
    digest: Any = field(default_factory=hashlib.sha256)
    stored: dict[str, Any] | None = None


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
        # The store runs under the lock too, so a second end waits and gets the same file.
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
            AttachmentRefusedError: ``invalid``, ``too_large`` or ``busy``.
        """
        texts = isinstance(name, str) and isinstance(mime_type, str) and isinstance(sha256, str)
        if not texts or type(size) is not int or size < 0 or not _SHA256.fullmatch(sha256):
            raise AttachmentRefusedError("invalid")
        if size > MAX_ATTACHMENT_BYTES:
            raise AttachmentRefusedError("too_large")
        offer = _Offer(name, mime_type, size, sha256)
        with self._lock:
            transfer = self._transfers.get(phone_id)
            if transfer is None or transfer.stored is not None:
                self.drop(phone_id)
                transfer = self._open(phone_id, offer)
            elif transfer.offer != offer:
                raise AttachmentRefusedError("busy")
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
            if transfer.stored is not None:
                return transfer.stored
            if transfer.received != transfer.offer.size:
                raise self._stop(phone_id, "wrong_size")
            if transfer.digest.hexdigest() != transfer.offer.sha256:
                raise self._stop(phone_id, "wrong_hash")
            try:
                transfer.file.seek(0)
                transfer.stored = self._store(transfer.file, transfer.offer, transfer.original)
            except HTTPException as error:
                raise self._stop(phone_id, _STORE_CODES.get(error.status_code, "not_saved")) from error
            except Exception:
                self.drop(phone_id)
                raise
            transfer.file.close()
            return transfer.stored

    def cancel(self, phone_id: str, transfer_id: str) -> None:
        """Delete a transfer that the phone cancels. A transfer that is gone is no error.

        Args:
            phone_id: The phone that sends.
            transfer_id: The transfer.
        """
        with self._lock:
            transfer = self._transfers.get(phone_id)
            if transfer is not None and transfer.id == transfer_id:
                self.drop(phone_id)

    def drop(self, phone_id: str) -> None:
        """Delete the transfer of a phone that disconnects or that the person removes.

        Args:
            phone_id: The phone.
        """
        with self._lock:
            transfer = self._transfers.pop(phone_id, None)
            if transfer is not None:
                transfer.timer.cancel()
                transfer.file.close()

    def _open(self, phone_id: str, offer: _Offer) -> _Transfer:
        """Open the temporary file of a transfer and start its time limit.

        Args:
            phone_id: The phone that sends.
            offer: The file that the phone offers.

        Returns:
            The transfer.

        Raises:
            AttachmentRefusedError: ``not_saved`` when the computer cannot make the file.
        """
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._folder.chmod(0o700)
            # The file has no name, or the system deletes it with the process. A crash leaves nothing.
            file = TemporaryFile(dir=self._folder)  # noqa: SIM115 - closed in drop() and end()
        except OSError as error:
            raise AttachmentRefusedError("not_saved") from error
        timer = Timer(TRANSFER_SECONDS, lambda: self.cancel(phone_id, transfer.id))
        timer.daemon = True
        transfer = _Transfer(offer, file, timer)
        self._transfers[phone_id] = transfer
        timer.start()
        return transfer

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
