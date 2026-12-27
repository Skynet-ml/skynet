"""Tests for the files that a paired phone sends to this computer (SKY-1734).

The transfers run against the real chat media store over in-memory SQLite.
"""

from __future__ import annotations

import hashlib
import stat
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...api.auth import AuthenticatedUser
from ...api.routers import chat_media
from ...api.routers.chat_media import MAX_ATTACHMENT_BYTES, MAX_MEDIA_BYTES
from ...storage.models import Base, ChatMediaModel
from ...storage.remote import RemoteDBJobStore
from ..remote.handlers import attachments
from ..remote.handlers.attachments import (
    MAX_PART_BYTES,
    AttachmentRefusedError,
    AttachmentTransfers,
    attachment_transfers,
)

_USER = AuthenticatedUser(username="alice@example.com", role="user", groups=())
_JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 1600
_TEXT = b"notes for the build\n" * 40


class _SQLiteJobStore(RemoteDBJobStore):
    """RemoteDBJobStore on in-memory SQLite (skips the pgvector bootstrap)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


@pytest.fixture
def computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[SimpleNamespace]:
    """Build the transfers of one computer over the real media store.

    Args:
        monkeypatch: Swaps in a fake Redis and records each temporary file.
        tmp_path: The local state folder.

    Yields:
        ``transfers``, ``files`` (each temporary file that was opened), ``state``
        (the local state folder) and ``stored`` (reads the stored rows).
    """
    redis = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr(chat_media, "shared_redis_client", lambda: redis)
    files: list[Any] = []
    folders: list[Path] = []
    real_open = attachments.TemporaryFile

    def _open(*, dir: Path) -> Any:
        """Open a temporary file and record it.

        Args:
            dir: The folder of the file.

        Returns:
            The open file.
        """
        folders.append(dir)
        files.append(real_open(dir=dir))
        return files[-1]

    monkeypatch.setattr(attachments, "TemporaryFile", _open)
    store = _SQLiteJobStore()

    def _stored() -> list[ChatMediaModel]:
        """Return the stored media rows."""
        with Session(store.engine, expire_on_commit=False) as session:
            return list(session.scalars(select(ChatMediaModel)))

    transfers = attachment_transfers(store, _USER, tmp_path)
    yield SimpleNamespace(transfers=transfers, files=files, folders=folders, state=tmp_path, stored=_stored)
    transfers.drop("phone-a")
    transfers.drop("phone-b")


def _begin(transfers: AttachmentTransfers, data: bytes, phone: str = "phone-a", **changed: Any) -> dict[str, Any]:
    """Begin a transfer of ``data``.

    Args:
        transfers: The transfers of the computer.
        data: The file.
        phone: The phone that sends.
        **changed: Fields that replace the correct ones.

    Returns:
        The answer of the computer.
    """
    fields: dict[str, Any] = {
        "name": "photo.jpg",
        "mime_type": "image/jpeg",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    return transfers.begin(phone, **(fields | changed))


def _send(
    transfers: AttachmentTransfers, transfer_id: str, data: bytes, phone: str = "phone-a", start: int = 0
) -> None:
    """Send the parts of ``data`` from the part ``start``.

    Args:
        transfers: The transfers of the computer.
        transfer_id: The open transfer.
        data: The whole file.
        phone: The phone that sends.
        start: The first part to send.
    """
    for index in range(start, -(-len(data) // MAX_PART_BYTES)):
        offset = index * MAX_PART_BYTES
        transfers.part(phone, transfer_id, index=index, data=data[offset : offset + MAX_PART_BYTES])


def _refused(call: Callable[[], Any]) -> str:
    """Return the code with which the computer refuses a command.

    Args:
        call: The command.

    Returns:
        The code.
    """
    with pytest.raises(AttachmentRefusedError) as refused:
        call()
    return refused.value.code


def _assert_nothing_left(computer: SimpleNamespace) -> None:
    """Check that no temporary file is open or on disk, and that nothing is stored.

    Args:
        computer: The fixture.
    """
    assert computer.files
    assert all(file.closed for file in computer.files)
    assert [path for path in computer.state.rglob("*") if path.is_file()] == []
    assert computer.stored() == []


def test_a_photo_arrives_in_parts_and_is_stored_for_the_user(computer: SimpleNamespace) -> None:
    """Store the exact bytes with the real type, and leave no temporary file."""
    begun = _begin(computer.transfers, _JPEG)
    assert begun["next_part"] == 0
    _send(computer.transfers, begun["transfer_id"], _JPEG)
    answer = computer.transfers.end("phone-a", begun["transfer_id"])

    (row,) = computer.stored()
    assert (row.id, row.username, row.data) == (answer["id"], _USER.username, _JPEG)
    assert (row.kind, row.mime_type, row.filename) == ("image", "image/jpeg", "photo.jpg")
    assert all(file.closed for file in computer.files)


@pytest.mark.parametrize(
    ("name", "data", "mime"),
    [
        ("notes.txt", _TEXT, "application/octet-stream"),
        ("empty.txt", b"", "application/octet-stream"),
        ("plan.pdf", b"%PDF-1.7\n", "application/pdf"),
    ],
)
def test_a_file_that_is_not_media_is_stored_as_an_original(
    computer: SimpleNamespace, name: str, data: bytes, mime: str
) -> None:
    """Keep a file of any type, as the desktop does."""
    begun = _begin(computer.transfers, data, name=name, mime_type="text/plain")
    _send(computer.transfers, begun["transfer_id"], data)
    computer.transfers.end("phone-a", begun["transfer_id"])
    (row,) = computer.stored()
    assert (row.kind, row.mime_type, row.data) == ("document", mime, data)


def test_a_wrong_hash_leaves_no_file(computer: SimpleNamespace) -> None:
    """Refuse the end, and forget the transfer."""
    begun = _begin(computer.transfers, _JPEG, sha256="0" * 64)
    _send(computer.transfers, begun["transfer_id"], _JPEG)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "wrong_hash"
    _assert_nothing_left(computer)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "not_found"


def test_a_file_that_ends_early_leaves_no_file(computer: SimpleNamespace) -> None:
    """Refuse an end before all bytes arrived."""
    begun = _begin(computer.transfers, _JPEG)
    computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_JPEG[:MAX_PART_BYTES])
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "wrong_size"
    _assert_nothing_left(computer)


def test_a_file_over_the_limit_is_refused_before_a_part(computer: SimpleNamespace) -> None:
    """Use the present limit of a chat, and open no file."""
    assert _refused(lambda: _begin(computer.transfers, b"", size=MAX_ATTACHMENT_BYTES + 1)) == "too_large"
    assert computer.files == []
    assert _begin(computer.transfers, b"", size=MAX_ATTACHMENT_BYTES)["next_part"] == 0


def test_an_image_over_the_image_limit_is_refused_at_the_first_part(computer: SimpleNamespace) -> None:
    """Do not receive a whole image that the media store refuses."""
    begun = _begin(computer.transfers, _JPEG, size=MAX_MEDIA_BYTES["image"] + 1)
    part = _JPEG[:MAX_PART_BYTES]
    assert _refused(lambda: computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=part)) == "too_large"
    _assert_nothing_left(computer)


def test_more_bytes_than_the_phone_named_leave_no_file(computer: SimpleNamespace) -> None:
    """Check the size at each part."""
    begun = _begin(computer.transfers, _TEXT, size=len(_TEXT) - 1)
    assert (
        _refused(lambda: computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_TEXT)) == "too_large"
    )
    _assert_nothing_left(computer)


@pytest.mark.parametrize("size", [0, MAX_PART_BYTES + 1])
def test_a_part_with_a_wrong_size_leaves_no_file(computer: SimpleNamespace, size: int) -> None:
    """Refuse an empty part and a part over 128 KB."""
    begun = _begin(computer.transfers, _JPEG)
    assert MAX_PART_BYTES == 128 * 1024
    assert (
        _refused(lambda: computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_JPEG[:size]))
        == "invalid_part"
    )
    _assert_nothing_left(computer)


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("../../.ssh/authorized_keys", "authorized_keys"),
        ("/etc/passwd", "passwd"),
        ("..\\..\\Windows\\win.ini", "win.ini"),
        ("C:\\Users\\alice\\notes.txt", "notes.txt"),
        ("a/b\\c/../notes\x00.txt", "notes.txt"),
    ],
)
def test_a_name_with_a_path_keeps_only_the_file_name(computer: SimpleNamespace, name: str, safe: str) -> None:
    """Write only in the folder of the computer, and store only the file name."""
    begun = _begin(computer.transfers, _TEXT, name=name)
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    assert computer.transfers.end("phone-a", begun["transfer_id"])["name"] == safe
    assert [row.filename for row in computer.stored()] == [safe]
    (folder,) = computer.folders
    assert folder.parent == computer.state
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert [path for path in computer.state.rglob("*") if path.is_file()] == []


def test_a_repeated_part_is_written_one_time(computer: SimpleNamespace) -> None:
    """Accept the same last part again, because its answer can get lost."""
    begun = _begin(computer.transfers, _JPEG)
    first = _JPEG[:MAX_PART_BYTES]
    for _ in range(3):
        answer = computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=first)
        assert answer == {"next_part": 1}
    _send(computer.transfers, begun["transfer_id"], _JPEG, start=1)
    computer.transfers.end("phone-a", begun["transfer_id"])
    assert [row.data for row in computer.stored()] == [_JPEG]
    assert all(file.closed for file in computer.files)


def test_a_repeated_part_with_other_bytes_leaves_no_file(computer: SimpleNamespace) -> None:
    """Refuse a part number that comes again with a different content."""
    begun = _begin(computer.transfers, _JPEG)
    computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=b"\xff\xd8\xff1")
    changed = b"\xff\xd8\xff2"
    assert (
        _refused(lambda: computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=changed))
        == "wrong_part"
    )
    _assert_nothing_left(computer)


def test_a_part_out_of_order_changes_nothing(computer: SimpleNamespace) -> None:
    """Refuse a gap; the phone can continue from the right part."""
    begun = _begin(computer.transfers, _JPEG)
    part = _JPEG[:MAX_PART_BYTES]
    assert (
        _refused(lambda: computer.transfers.part("phone-a", begun["transfer_id"], index=1, data=part)) == "wrong_part"
    )
    _send(computer.transfers, begun["transfer_id"], _JPEG)
    computer.transfers.end("phone-a", begun["transfer_id"])
    assert [row.data for row in computer.stored()] == [_JPEG]


def test_the_same_begin_continues_from_the_last_part(computer: SimpleNamespace) -> None:
    """Resume after a network change."""
    begun = _begin(computer.transfers, _JPEG)
    computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_JPEG[:MAX_PART_BYTES])
    again = _begin(computer.transfers, _JPEG)
    assert again == {"transfer_id": begun["transfer_id"], "next_part": 1}
    assert len(computer.files) == 1
    _send(computer.transfers, again["transfer_id"], _JPEG, start=1)
    computer.transfers.end("phone-a", again["transfer_id"])
    assert [row.data for row in computer.stored()] == [_JPEG]


def test_a_repeated_end_returns_the_same_file(computer: SimpleNamespace) -> None:
    """Store one file when the answer to the end gets lost."""
    begun = _begin(computer.transfers, _TEXT, name="notes.txt")
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    answer = computer.transfers.end("phone-a", begun["transfer_id"])
    assert computer.transfers.end("phone-a", begun["transfer_id"]) == answer
    assert len(computer.stored()) == 1


def test_a_second_transfer_of_one_phone_is_refused(computer: SimpleNamespace) -> None:
    """Allow one transfer at a time, and the next one after the end."""
    begun = _begin(computer.transfers, _TEXT, name="notes.txt")
    assert _refused(lambda: _begin(computer.transfers, _JPEG)) == "busy"
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    computer.transfers.end("phone-a", begun["transfer_id"])
    assert _begin(computer.transfers, _JPEG)["next_part"] == 0


def test_a_phone_cannot_touch_the_transfer_of_another_phone(computer: SimpleNamespace) -> None:
    """Answer another phone as if the transfer did not exist."""
    mine = _begin(computer.transfers, _TEXT, name="notes.txt")["transfer_id"]
    other = _begin(computer.transfers, _TEXT, phone="phone-b", name="notes.txt")["transfer_id"]
    assert mine != other
    assert _refused(lambda: computer.transfers.part("phone-b", mine, index=0, data=_TEXT)) == "not_found"
    assert _refused(lambda: computer.transfers.end("phone-b", mine)) == "not_found"
    computer.transfers.cancel("phone-b", mine)
    computer.transfers.drop("phone-b")
    _send(computer.transfers, mine, _TEXT)
    computer.transfers.end("phone-a", mine)
    assert [row.data for row in computer.stored()] == [_TEXT]


@pytest.mark.parametrize("stop", ["cancel", "drop"])
def test_a_stopped_transfer_leaves_no_file(computer: SimpleNamespace, stop: str) -> None:
    """Delete the file on a cancel, and on a disconnect or a removal of the phone."""
    begun = _begin(computer.transfers, _JPEG)
    computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_JPEG[:MAX_PART_BYTES])
    if stop == "cancel":
        computer.transfers.cancel("phone-a", begun["transfer_id"])
    else:
        computer.transfers.drop("phone-a")
    _assert_nothing_left(computer)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "not_found"
    assert _begin(computer.transfers, _JPEG)["next_part"] == 0


def test_a_transfer_that_is_not_complete_in_time_leaves_no_file(
    computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delete the file with no further command from the phone."""
    assert attachments.TRANSFER_SECONDS == 600
    monkeypatch.setattr(attachments, "TRANSFER_SECONDS", 0.05)
    begun = _begin(computer.transfers, _JPEG)
    deadline = time.monotonic() + 5
    while not computer.files[0].closed and time.monotonic() < deadline:
        time.sleep(0.01)
    _assert_nothing_left(computer)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "not_found"


def test_two_ends_at_one_time_store_one_file(computer: SimpleNamespace) -> None:
    """Return one stored file to both calls."""
    begun = _begin(computer.transfers, _TEXT, name="notes.txt")
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    answers: list[dict[str, Any]] = []
    threads = [
        threading.Thread(target=lambda: answers.append(computer.transfers.end("phone-a", begun["transfer_id"])))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers[0] == answers[1]
    assert len(computer.stored()) == 1


@pytest.mark.parametrize(
    "changed",
    [{"size": -1}, {"size": True}, {"size": "5"}, {"sha256": "abc"}, {"sha256": "A" * 64}, {"name": 5}],
)
def test_a_begin_with_a_bad_field_opens_no_file(computer: SimpleNamespace, changed: dict[str, Any]) -> None:
    """Refuse a value that the protocol does not allow."""
    assert _refused(lambda: _begin(computer.transfers, _TEXT, **changed)) == "invalid"
    assert computer.files == []


def test_a_refusal_of_the_media_store_leaves_no_file(
    computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give the phone a code for a wrong type, a full storage and the hourly limit."""
    begun = _begin(computer.transfers, _TEXT, name="plan.pdf")
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "unsupported_type"

    # The first try takes the one upload of the hour.
    monkeypatch.setattr(RemoteDBJobStore, "get_effective_user_storage_quota", lambda *_: 1)
    monkeypatch.setattr(chat_media.settings, "rate_limit_attachments_per_hour", 1)
    for code in ("storage_full", "rate_limited"):
        transfer_id = _begin(computer.transfers, _TEXT, name="notes.txt")["transfer_id"]
        _send(computer.transfers, transfer_id, _TEXT)
        with pytest.raises(AttachmentRefusedError, match=code):
            computer.transfers.end("phone-a", transfer_id)
    _assert_nothing_left(computer)
