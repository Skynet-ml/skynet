"""Tests for the files that a paired phone sends to this computer (SKY-1734).

The transfers run against the real chat media store over in-memory SQLite.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import litellm
import pytest
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...api import local_model_menu, model_catalog
from ...api.auth import AuthenticatedUser
from ...api.model_catalog import CatalogModel, ModelCatalogResponse
from ...api.routers import chat_media
from ...api.routers import generalist_agent as agent_mod
from ...api.routers.chat_media import MAX_ATTACHMENT_BYTES, MAX_MEDIA_BYTES
from ...billing.byok_vault import ProviderKeyVault, SyncedKey
from ...remote_control.pairing import to_base64
from ...storage.models import Base, ChatMediaModel, RemoteControlQueueModel
from ...storage.remote import RemoteDBJobStore
from ...storage.usage import UNSENT_MEDIA_RETENTION
from .. import hosted_link
from ..remote import policy
from ..remote.handlers import attachments, chats
from ..remote.handlers.attachments import (
    MAX_PART_BYTES,
    AttachmentRefusedError,
    AttachmentTransfers,
    Handler,
    attachment_transfers,
)
from ..remote.turns import TurnSettings, live_turns
from . import test_remote_bridge
from .fake_phone import FakePhone
from .test_remote_bridge import (
    CHAT,
    MODEL,
    USER,
    World,
    holding,
    on_thread,
    other_phone,
    put,
    queue_of,
    replace_part,
    until,
)

world = test_remote_bridge.world
_USER = AuthenticatedUser(username="alice@example.com", role="user", groups=())
_JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 1600
_TEXT = b"notes for the build\n" * 40


class _SQLiteJobStore(RemoteDBJobStore):
    """RemoteDBJobStore on in-memory SQLite (skips the pgvector bootstrap)."""

    def __init__(self, engine: Engine | None = None) -> None:
        """Take an engine, or build an in-memory one, and create the ORM tables.

        Args:
            engine: The engine of another fixture.
        """
        self._engine = engine or create_engine(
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
    """Delete the file on a cancel, and on a removal of the phone."""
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


def test_each_part_starts_the_time_limit_again(computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow transfer lives as long as parts come."""
    monkeypatch.setattr(attachments, "TRANSFER_SECONDS", 60)
    begun = _begin(computer.transfers, _JPEG)
    transfer = computer.transfers._transfers["phone-a"]
    first = transfer.timer
    computer.transfers.part("phone-a", begun["transfer_id"], index=0, data=_JPEG[:MAX_PART_BYTES])
    assert transfer.timer is not first
    assert first.finished.is_set()
    assert not transfer.timer.finished.is_set()


def test_another_file_replaces_a_transfer_that_the_phone_left(
    computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A phone that lost its cancel does not wait ten minutes."""
    left = _begin(computer.transfers, _JPEG)["transfer_id"]
    monkeypatch.setattr(attachments, "BUSY_SECONDS", 0)
    assert _begin(computer.transfers, _TEXT, name="notes.txt")["transfer_id"] != left
    assert [file.closed for file in computer.files] == [True, False]


def test_a_full_disk_is_refused_before_the_first_part(
    computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the free space that the other programs need."""
    free = attachments.MIN_FREE_BYTES + 3 * len(_TEXT)
    monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=free - 1))
    assert _refused(lambda: _begin(computer.transfers, _TEXT)) == "disk_full"
    assert computer.files == []
    monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=free))
    assert _begin(computer.transfers, _TEXT)["next_part"] == 0


def test_a_disk_that_fails_at_the_end_has_a_code(computer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone gets a reason, and nothing stays."""
    begun = _begin(computer.transfers, _TEXT, name="notes.txt")
    _send(computer.transfers, begun["transfer_id"], _TEXT)

    def full(*_args: Any) -> int:
        """Fail as a full disk does."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(RemoteDBJobStore, "get_effective_user_storage_quota", full)
    assert _refused(lambda: computer.transfers.end("phone-a", begun["transfer_id"])) == "not_saved"
    _assert_nothing_left(computer)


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


# Over the bridge


@pytest.fixture
def files(world: World, monkeypatch: pytest.MonkeyPatch) -> Handler:
    """Give the computer of the bridge tests the real handler of this group.

    Args:
        world: The computer.
        monkeypatch: Swaps in a fake Redis.

    Returns:
        The handler.
    """
    redis = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr(chat_media, "shared_redis_client", lambda: redis)
    services = replace(world.bridge.handlers["attachments"].services, job_store=_SQLiteJobStore(world.engine))
    handler = Handler(services)
    world.bridge.handlers["attachments"] = handler
    world.bridge._commands.update(handler.commands())
    return handler


def _offer(data: bytes, name: str = "notes.txt") -> dict[str, Any]:
    """Make the body of a begin.

    Args:
        data: The file.
        name: Its name.

    Returns:
        The body.
    """
    digest = to_base64(hashlib.sha256(data).digest())
    return {"name": name, "media_type": "text/plain", "size": len(data), "sha256": digest}


async def _upload(phone: FakePhone, data: bytes = _TEXT) -> str:
    """Send a file over the relay.

    Args:
        phone: The phone.
        data: The file, in one part.

    Returns:
        The media id.
    """
    begun = await phone.ask("attachments.begin", _offer(data))
    transfer = {"transfer_id": begun["body"]["transfer_id"]}
    assert (await phone.ask("attachments.part", {**transfer, "index": 0, "data": to_base64(data)}))["code"] == "ok"
    ended = await phone.ask("attachments.end", transfer)
    assert ended["code"] == "ok"
    return ended["body"]["media_id"]


def _state_files() -> list[str]:
    """Return the names of the files in the private folder of the attachments."""
    folder = Path(attachments.settings.local_state_dir) / "remote-attachments"
    return [path.name for path in folder.rglob("*") if path.is_file()]


async def test_a_file_of_the_phone_reaches_the_turn(world: World, files: Handler) -> None:
    """The phone sends a file and then a text with its id. The turn gets the file."""
    phone = await world.phone()
    media_id = await _upload(phone)
    body = {"client_turn_id": "1", "text": "read it", "media_ids": [media_id]}
    assert (await phone.ask("chats.send", body, chat=CHAT))["code"] == "ok"
    await until(lambda: world.calls)
    with Session(world.engine) as session:
        row = session.scalars(select(ChatMediaModel)).one()
    assert (row.id, row.data, row.conversation_id) == (media_id, _TEXT, CHAT)
    assert _state_files() == ["sent.json"]


def _catalog(monkeypatch: pytest.MonkeyPatch, *models: tuple[str, bool]) -> None:
    """Set the catalog that the computer has in memory.

    Args:
        monkeypatch: Swaps the catalog in.
        models: The value of each model, and whether it sees images.
    """
    rows = [CatalogModel(value=value, label="M", provider="openrouter", supports_vision=sees) for value, sees in models]
    monkeypatch.setattr(chats, "catalog_snapshot", lambda: ModelCatalogResponse(providers=[], models=rows))


async def test_an_image_for_a_model_that_sees_none_does_not_go(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal comes before the turn or the queue. The same file goes after a change of the model."""
    phone = await world.phone()
    image, text = await _upload(phone, _JPEG[:2000]), await _upload(phone)
    _catalog(monkeypatch, (MODEL, False))
    body = {"client_turn_id": "1", "text": "look", "media_ids": [text, image]}
    for command in ("chats.send", "chats.queue"):
        refused = await phone.ask(command, body, chat=CHAT)
        assert (refused["code"], refused["reason"]) == ("failed", "no_images")
    assert not world.calls
    world.script = holding(asyncio.Event())
    first = {"client_turn_id": "2", "text": "one", "media_ids": [text]}
    assert (await phone.ask("chats.send", first, chat=CHAT))["code"] == "ok"
    refused = await phone.ask("chats.queue", body, chat=CHAT)
    assert (refused["code"], refused["reason"]) == ("failed", "no_images")
    assert not queue_of(world).messages
    _catalog(monkeypatch, (MODEL, True))
    assert (await phone.ask("chats.queue", body, chat=CHAT))["code"] == "ok"
    assert len(queue_of(world).messages) == 1


@pytest.mark.parametrize("models", [(), (("another-model", False),)])
async def test_an_image_goes_to_a_model_that_the_catalog_does_not_have(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch, models: tuple[tuple[str, bool], ...]
) -> None:
    """Only a known "no" stops an image."""
    phone = await world.phone()
    image = await _upload(phone, _JPEG[:2000])
    _catalog(monkeypatch, *models)
    body = {"client_turn_id": "1", "text": "look", "media_ids": [image]}
    assert (await phone.ask("chats.send", body, chat=CHAT))["code"] == "ok"
    await until(lambda: world.calls)


def _read_menu(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, *, own: tuple[CatalogModel, ...], managed: tuple[CatalogModel, ...]
) -> None:
    """Read the model menu of the packaged app, which has no catalog of its own.

    Args:
        monkeypatch: Swaps the sources of the menu in.
        engine: The local database.
        own: The models of the saved keys.
        managed: The models on Skynet credit.
    """
    monkeypatch.setattr(chats, "catalog_snapshot", lambda: None)
    monkeypatch.setattr(agent_mod, "catalog_snapshot", lambda: None)
    monkeypatch.setattr(local_model_menu, "_vision", {})
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda *_: SimpleNamespace(models=own))
    monkeypatch.setattr(local_model_menu, "_managed_models", lambda *_: list(managed))
    local_model_menu.key_and_managed_models(engine, USER)


def _row(value: str, sees: bool, key: str | None = None) -> CatalogModel:
    """Make a model of the menu.

    Args:
        value: Its value.
        sees: Whether it sees images.
        key: The provider of the saved key that runs it, or ``None`` for Skynet credit.

    Returns:
        The model.
    """
    return CatalogModel(
        value=value, label="M", provider="openrouter", byok_provider=key, supports_vision=sees, available=True
    )


@pytest.mark.parametrize("pick", ["openrouter/a/blind", "openrouter::openrouter/a/blind"])
async def test_an_image_for_a_menu_model_that_sees_none_does_not_go(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch, pick: str
) -> None:
    """The packaged app has no catalog, so the last menu answers, for a model on credit and on a saved key."""
    phone = await world.phone()
    image = await _upload(phone, _JPEG[:2000])
    keyed = "::" in pick
    row = _row("openrouter/a/blind", False, "openrouter" if keyed else None)
    _read_menu(monkeypatch, world.engine, own=(row,) if keyed else (), managed=() if keyed else (row,))
    replace_part(world.bridge.handlers["controls"], "settings", lambda _chat: TurnSettings(model=pick))
    body = {"client_turn_id": "1", "text": "look", "media_ids": [image]}
    for command in ("chats.send", "chats.queue"):
        refused = await phone.ask(command, body, chat=CHAT)
        assert (refused["code"], refused["reason"]) == ("failed", "no_images")
    assert not world.calls


@pytest.mark.parametrize("command", ["chats.send", "chats.queue"])
@pytest.mark.parametrize("from_menu", [True, False])
async def test_an_image_goes_when_the_menu_does_not_know_if_the_model_sees_it(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch, command: str, from_menu: bool
) -> None:
    """LiteLLM has no flag for this model, so the row's "no" is no answer, in the menu and in the catalog."""
    phone = await world.phone()
    image = await _upload(phone, _JPEG[:2000])
    key = SyncedKey("k", "openrouter", None, None, {}, "fake-key", "verified", False)
    ProviderKeyVault(engine=world.engine).store_synced_key(
        USER, key, key_id=None, hosted_key_id="k", digest="d", hosted_account="a"
    )
    # The listing of the key fails, and the test opens no connection.
    monkeypatch.setattr(model_catalog, "_fetch_json", lambda *_: None)
    name = "openrouter/openai/gpt-5-codex"
    monkeypatch.setitem(litellm.model_cost, name, {"litellm_provider": "openrouter", "mode": "chat"})
    row = _row(name, False, "openrouter")
    _read_menu(monkeypatch, world.engine, own=(row,) if from_menu else (), managed=())
    if not from_menu:
        monkeypatch.setattr(chats, "catalog_snapshot", lambda: SimpleNamespace(models=[row]))
    replace_part(world.bridge.handlers["controls"], "settings", lambda _chat: TurnSettings(model=f"openrouter::{name}"))
    reply = await phone.ask(command, {"client_turn_id": "1", "text": "look", "media_ids": [image]}, chat=CHAT)
    assert reply["code"] == "ok", reply
    await until(lambda: len(world.calls) == 1)


async def test_an_own_endpoint_is_not_refused_for_a_model_with_the_same_name(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The endpoint says nothing about images, also when Skynet credit has a model with that name."""
    phone = await world.phone()
    image = await _upload(phone, _JPEG[:2000])
    key = SyncedKey("k", "openrouter", None, "https://203.0.113.7/v1", {}, "fake-key", "verified", False)
    ProviderKeyVault(engine=world.engine).store_synced_key(
        USER, key, key_id=None, hosted_key_id="k", digest="d", hosted_account="a"
    )
    pick = "openrouter::openrouter/a/blind"
    own, managed = _row(pick, False, "openrouter"), _row("openrouter/a/blind", False)
    _read_menu(monkeypatch, world.engine, own=(own,), managed=(managed,))
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    message = chats.QueuedMessage(phone.id, phone.name, "look", TurnSettings(model=pick), media=((image, "photo.jpg"),))
    assert not await handler._has_unseen_image(message)
    plain = replace(message, settings=TurnSettings(model="openrouter/a/blind"))
    assert await handler._has_unseen_image(plain)
    # With no account link the key runs the plain id too.
    monkeypatch.setattr(hosted_link, "link_status", lambda *_: None)
    assert not await handler._has_unseen_image(plain)


async def test_a_menu_model_that_sees_images_gets_the_image_itself(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn reads the same menu, so in the packaged app the model gets more than the name of the image."""
    phone = await world.phone()
    image = await _upload(phone, _JPEG[:2000])
    _read_menu(monkeypatch, world.engine, own=(), managed=(_row("openrouter/a/sees", True),))
    settings = TurnSettings(model="openrouter/a/sees")
    replace_part(world.bridge.handlers["controls"], "settings", lambda _chat: settings)
    body = {"client_turn_id": "1", "text": "look", "media_ids": [image]}
    assert (await phone.ask("chats.send", body, chat=CHAT))["code"] == "ok"
    await until(lambda: world.calls)
    (sent,) = world.calls[0]["images"]
    assert sent.startswith("data:image/jpeg;base64,")


async def test_the_bridge_refuses_a_name_with_a_path_and_a_wrong_hash(world: World, files: Handler) -> None:
    """Nothing of a refused file stays on the computer."""
    phone = await world.phone()
    for name in ("../x.txt", "/etc/x.txt", "a\\b.txt"):
        assert (await phone.ask("attachments.begin", _offer(_TEXT, name)))["code"] != "ok"
    begun = await phone.ask("attachments.begin", _offer(b"other"))
    transfer = {"transfer_id": begun["body"]["transfer_id"]}
    await phone.ask("attachments.part", {**transfer, "index": 0, "data": to_base64(b"OTHER")})
    ended = await phone.ask("attachments.end", transfer)
    assert (ended["code"], ended["reason"]) == ("failed", "wrong_hash")
    assert _state_files() == []
    with Session(world.engine) as session:
        assert session.scalars(select(ChatMediaModel)).all() == []


async def test_only_the_phone_that_sent_a_file_can_use_it(world: World, files: Handler) -> None:
    """A restart keeps the file of the draft. Another phone, a removal and a deleted file end it."""
    phone = await world.phone()
    second = await world.phone(other_phone(world.relay))
    media_id = await _upload(phone)
    body = {"client_turn_id": "1", "text": "read it", "media_ids": [media_id]}
    refused = await second.ask("chats.send", body, chat=CHAT)
    assert (refused["code"], refused["reason"]) == ("failed", "unknown_file")
    restarted = Handler(files.services)
    assert await on_thread(restarted.is_own_file, phone.id, media_id)
    await on_thread(files.phone_ended, phone.id, "ended")
    assert await on_thread(files.is_own_file, phone.id, media_id)

    other = await _upload(phone, b"more notes")
    with Session(world.engine) as session, session.begin():
        session.execute(delete(ChatMediaModel).where(ChatMediaModel.id == media_id))
    assert not await on_thread(files.is_own_file, phone.id, media_id)
    assert await on_thread(files.is_own_file, phone.id, other)

    await on_thread(policy.remove_phone, world.engine, USER, phone.id)
    await on_thread(world.bridge.limits_changed)
    await until(lambda: not files._sent.has(phone.id, other))


@pytest.mark.parametrize("reason", ["ended", "removed", "off", "quit"])
async def test_only_a_lost_connection_keeps_an_open_transfer(world: World, files: Handler, reason: Any) -> None:
    """The phone continues after a network change, and nothing stays when the phone or the switch is gone."""
    phone = await world.phone()
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    await on_thread(files.phone_ended, phone.id, reason)
    assert (phone.id in files._transfers._transfers) == (reason == "ended")
    again = await phone.ask("attachments.begin", _offer(_TEXT))
    assert (again["body"] == begun["body"]) == (reason == "ended")
    await phone.ask("attachments.cancel", again["body"])
    assert files._transfers._transfers == {}


async def test_a_file_that_no_message_used_goes_after_a_day(world: World, files: Handler) -> None:
    """The next transfer deletes it, but not a file that waits in the queue."""
    phone = await world.phone()
    unused, queued = await _upload(phone, b"unused"), await _upload(phone, b"queued")
    message = {"media": [[queued, "notes.txt"]]}
    with Session(world.engine) as session, session.begin():
        for row in session.scalars(select(ChatMediaModel)):
            row.created_at = datetime.now(UTC) - UNSENT_MEDIA_RETENTION - timedelta(hours=1)
        session.add(RemoteControlQueueModel(conversation_id=CHAT, username=USER, held=False, messages=[message]))
    await phone.ask("attachments.begin", _offer(_TEXT))
    with Session(world.engine) as session:
        assert session.scalars(select(ChatMediaModel.id)).all() == [queued]
    assert not await on_thread(files.is_own_file, phone.id, unused)


def _make_old(world: World) -> datetime:
    """Give each stored file an age of more than a day.

    Args:
        world: The computer.

    Returns:
        The new time of the files, as the database gives it back.
    """
    with Session(world.engine) as session, session.begin():
        for row in session.scalars(select(ChatMediaModel)):
            row.created_at = datetime.now(UTC) - UNSENT_MEDIA_RETENTION - timedelta(hours=1)
    return _stored_at(world)


def _stored_at(world: World) -> datetime:
    """Return the time of the one stored file.

    Args:
        world: The computer.
    """
    with Session(world.engine) as session:
        return session.scalars(select(ChatMediaModel.created_at)).one()


async def test_an_old_file_that_the_phone_takes_back_reaches_the_next_turn(world: World, files: Handler) -> None:
    """The file waited in the queue for more than a day. The draft that has it now can still send it."""
    phone, release = await world.phone(), asyncio.Event()
    world.script = holding(release)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    media_id = await _upload(phone)
    waiting = await put(phone, "read it", media_ids=[media_id])
    _make_old(world)
    taken = await phone.ask("chats.take_back", {"queued_message_id": waiting}, chat=CHAT)
    assert taken["body"] == {"text": "read it", "media_ids": [media_id]}
    release.set()
    await until(lambda: not live_turns.running(CHAT))
    sent = await phone.ask("chats.send", {"client_turn_id": "2", **taken["body"]}, chat=CHAT)
    assert sent["code"] == "ok", sent
    with Session(world.engine) as session:
        assert session.scalars(select(ChatMediaModel.conversation_id)).all() == [CHAT]


async def test_only_the_phone_of_a_file_takes_its_message_back(world: World, files: Handler) -> None:
    """Another phone could not send the file, so it gets a refusal and the message keeps its file."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    media_id = await _upload(phone)
    named = {"queued_message_id": await put(phone, "read it", media_ids=[media_id])}
    before, old = queue_of(world), _make_old(world)
    refused = await second.ask("chats.take_back", named, chat=CHAT)
    assert (refused["code"], refused["reason"]) == ("failed", "other_phone")
    assert queue_of(world) == before
    assert _stored_at(world) == old
    taken = await phone.ask("chats.take_back", named, chat=CHAT)
    assert taken["body"] == {"text": "read it", "media_ids": [media_id]}


async def test_a_take_back_of_a_removed_phone_renews_no_file(world: World, files: Handler) -> None:
    """The file keeps its age when its phone does not get it back."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    waiting = await put(phone, "read it", media_ids=[await _upload(phone)])
    old = _make_old(world)

    def refuse() -> AbstractContextManager[None]:
        """Refuse the commit, as the bridge does for a removed phone."""
        raise policy.LimitError("phone")

    [message] = queue_of(world).messages
    chats: Any = world.bridge.handlers["chats"]
    queues = chats.queues
    with pytest.raises(policy.LimitError):
        await queues.change(CHAT, lambda queue: queue.without(waiting), refuse, [message.media[0][0]])
    assert queue_of(world).find(waiting)
    assert _stored_at(world) == old


async def test_a_record_that_does_not_save_keeps_the_transfer(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone can end the transfer again, and gets the one stored file."""
    phone = await world.phone()
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    await phone.ask("attachments.part", {**begun["body"], "index": 0, "data": to_base64(_TEXT)})

    def full(*_args: Any) -> None:
        """Fail as a full disk does."""
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files._sent, "_write", full)
        ended = await phone.ask("attachments.end", begun["body"])
        assert (ended["code"], ended["reason"]) == ("failed", "not_saved")
    ended = await phone.ask("attachments.end", begun["body"])
    with Session(world.engine) as session:
        assert session.scalars(select(ChatMediaModel.id)).all() == [ended["body"]["media_id"]]


async def test_a_try_again_after_a_record_that_does_not_save_leaves_one_copy(
    world: World, files: Handler, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone cancels the failed transfer, and the person sends the file from the start."""
    phone = await world.phone()
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    await phone.ask("attachments.part", {**begun["body"], "index": 0, "data": to_base64(_TEXT)})

    def full(*_args: Any) -> None:
        """Fail as a full disk does."""
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files._sent, "_write", full)
        assert (await phone.ask("attachments.end", begun["body"]))["reason"] == "not_saved"
        assert (await phone.ask("attachments.cancel", begun["body"]))["code"] == "ok"
    media_id = await _upload(phone)
    assert _stored_ids(world) == [media_id]


def _stored_ids(world: World) -> list[str]:
    """Return the ids of the stored files.

    Args:
        world: The computer.
    """
    with Session(world.engine) as session:
        return list(session.scalars(select(ChatMediaModel.id)))


async def _stored_transfer(phone: FakePhone) -> tuple[dict[str, Any], str]:
    """Send a file, and keep the id of its transfer.

    Args:
        phone: The phone.

    Returns:
        The body that names the transfer, and the media id.
    """
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    named = {"transfer_id": begun["body"]["transfer_id"]}
    await phone.ask("attachments.part", {**named, "index": 0, "data": to_base64(_TEXT)})
    return named, (await phone.ask("attachments.end", named))["body"]["media_id"]


async def test_a_cancel_after_the_store_leaves_no_file(world: World, files: Handler) -> None:
    """The person removes the file before the phone has the answer to the end."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    named, media_id = await _stored_transfer(phone)
    assert (await second.ask("attachments.cancel", named))["code"] == "ok"
    assert _stored_ids(world) == [media_id]
    assert (await phone.ask("attachments.cancel", named))["code"] == "ok"
    assert _stored_ids(world) == []
    assert not files._sent.has(phone.id, media_id)


async def test_a_cancel_during_the_store_leaves_no_file(
    world: World, files: Handler, slow_store: SimpleNamespace
) -> None:
    """The cancel waits for the end, because the computer keeps the order of these commands."""
    phone = await world.phone()
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    named = {"transfer_id": begun["body"]["transfer_id"]}
    await phone.ask("attachments.part", {**named, "index": 0, "data": to_base64(_TEXT)})
    end = phone.command("attachments.end", named)
    await until(slow_store.began.is_set)
    cancel = phone.command("attachments.cancel", named)
    slow_store.go_on.set()
    media_id = (await phone.result(end))["body"]["media_id"]
    assert (await phone.result(cancel))["code"] == "ok"
    assert _stored_ids(world) == []
    assert not files._sent.has(phone.id, media_id)


@pytest.mark.parametrize("place", ["message", "queue"])
async def test_a_late_cancel_keeps_a_file_in_use(world: World, files: Handler, place: str) -> None:
    """A message or a message in the queue has the file, so the cancel ends only the transfer."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    if place == "queue":
        await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    named, media_id = await _stored_transfer(phone)
    if place == "queue":
        await put(phone, "read it", media_ids=[media_id])
    else:
        body = {"client_turn_id": "1", "text": "read it", "media_ids": [media_id]}
        assert (await phone.ask("chats.send", body, chat=CHAT))["code"] == "ok"
    assert (await phone.ask("attachments.cancel", named))["code"] == "ok"
    assert _stored_ids(world) == [media_id]
    assert await on_thread(files.is_own_file, phone.id, media_id)


@pytest.fixture
def slow_store(files: Handler, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Hold the media store of the computer in the middle of its work.

    Args:
        files: The handler.
        monkeypatch: Swaps in the slow store.

    Yields:
        ``began`` and ``go_on``: the store runs from the first event, and ends after the second.
    """
    began, go_on = threading.Event(), threading.Event()
    real = files._transfers._store

    def store(*args: Any) -> dict[str, Any]:
        """Wait, and then store the file."""
        began.set()
        assert go_on.wait(10)
        return real(*args)

    monkeypatch.setattr(files._transfers, "_store", store)
    yield SimpleNamespace(began=began, go_on=go_on)
    go_on.set()


async def test_a_slow_store_holds_back_nothing(world: World, files: Handler, slow_store: SimpleNamespace) -> None:
    """The person can change the limits, and another phone can send its file."""
    phone = await world.phone()
    second = await world.phone(other_phone(world.relay))
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    await phone.ask("attachments.part", {**begun["body"], "index": 0, "data": to_base64(_TEXT)})
    end = asyncio.create_task(phone.ask("attachments.end", begun["body"]))
    await until(slow_store.began.is_set)

    async with asyncio.timeout(3):
        await on_thread(world.bridge.limits_changed)
        other = await second.ask("attachments.begin", _offer(b"other"))
        sent = await second.ask("attachments.part", {**other["body"], "index": 0, "data": to_base64(b"other")})
    assert sent["code"] == "ok"

    slow_store.go_on.set()
    ended = await end
    assert ended["code"] == "ok"
    assert await on_thread(files.is_own_file, phone.id, ended["body"]["media_id"])


@pytest.mark.parametrize("change", ["phone", "switch"])
async def test_a_file_that_is_not_allowed_at_the_end_does_not_stay(
    world: World, files: Handler, slow_store: SimpleNamespace, change: str
) -> None:
    """The person removes the phone or turns phone control off while the computer stores the file."""
    phone = await world.phone()
    begun = await phone.ask("attachments.begin", _offer(_TEXT))
    await phone.ask("attachments.part", {**begun["body"], "index": 0, "data": to_base64(_TEXT)})
    end = asyncio.create_task(phone.ask("attachments.end", begun["body"]))
    await until(slow_store.began.is_set)
    if change == "phone":
        await on_thread(policy.remove_phone, world.engine, USER, phone.id)
    else:
        await on_thread(policy.set_switch, world.engine, USER, "enabled", False)
    await on_thread(world.bridge.limits_changed)
    deleted: list[str] = []
    real = files._delete

    def delete(media_id: str) -> None:
        """Delete the file and note its id."""
        real(media_id)
        deleted.append(media_id)

    files._delete = delete
    slow_store.go_on.set()

    await until(lambda: deleted)
    with Session(world.engine) as session:
        assert session.scalars(select(ChatMediaModel)).all() == []
    assert not files._sent.has(phone.id, deleted[0])
    assert phone.id not in files._transfers._transfers
    end.cancel()


def test_a_transfer_that_stops_during_the_store_closes_its_file_later(computer: SimpleNamespace) -> None:
    """The store reads the whole file, and the temporary file goes after it."""
    begun = _begin(computer.transfers, _TEXT, name="notes.txt")
    _send(computer.transfers, begun["transfer_id"], _TEXT)
    real = computer.transfers._store

    def store(*args: Any) -> dict[str, Any]:
        """Lose the transfer, and then store the file."""
        thread = threading.Thread(target=computer.transfers.drop, args=("phone-a",))
        thread.start()
        thread.join(3)
        assert not thread.is_alive()
        return real(*args)

    computer.transfers._store = store
    computer.transfers.end("phone-a", begun["transfer_id"])
    assert [row.data for row in computer.stored()] == [_TEXT]
    assert computer.files[0].closed
    assert computer.transfers._transfers == {}
