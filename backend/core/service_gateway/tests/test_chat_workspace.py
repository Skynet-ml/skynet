"""Tests for the saved files of a chat's repository copy (SKY-1403)."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import os
import shutil
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core.sandbox import sync_bridge
from core.sandbox.environment import ExecResult
from core.service_gateway.agents import chat_workspace
from core.service_gateway.agents.chat_workspace import (
    BoxLostError,
    DurableCopy,
    RepoChoice,
    SaveError,
    SupersededError,
    WorkspaceError,
    WorkspaceStore,
)
from core.service_gateway.tests.chat_shell_box import FolderSnapshots, ShellBox, chat_database, wait_for_deletes
from core.storage.models import AgentConversationModel, ChatWorkspaceModel, TreeObjectModel
from core.storage.object_store import LocalObjectStore

CHOICE = RepoChoice(repository="acme/shop", ref="dev", state="ok", commit="a" * 40)

BASE = {
    "app.py": b"print('old')\n",
    "run.sh": b"echo hi\n",
    "docs/a.md": b"a\n",
    "docs/b.md": b"b\n",
    "logo.bin": bytes(range(256)),
    ".gitignore": b"node_modules/\n*.log\n",
}


class CountingStore(LocalObjectStore):
    """Count the reads of the pack store."""

    reads = 0
    down = False

    def get(self, key: str, offset: int | None = None, length: int | None = None) -> bytes:
        """Read a range.

        Args:
            key: The pack.
            offset: The start.
            length: The length.

        Returns:
            The bytes.
        """
        self.reads += 1
        return super().get(key, cast(Any, offset), cast(Any, length))

    def put(self, key: str, data: bytes) -> None:
        """Write a pack.

        Args:
            key: The pack.
            data: The bytes.

        Raises:
            ConnectionError: When the test turned the store off.
        """
        if self.down:
            raise ConnectionError("no storage")
        super().put(key, data)


class Rig:
    """One chat with a store, and boxes that open one after the other."""

    def __init__(self, tmp_path: Path, user: str = "alice") -> None:
        """Make the store.

        Args:
            tmp_path: The test's folder.
            user: The chat's owner.
        """
        self.tmp_path = tmp_path
        self.engine: Engine = chat_database(tmp_path)
        self.objects = CountingStore(tmp_path / "objects")
        with Session(self.engine) as session:
            session.get_one(AgentConversationModel, "chat-1").username = user
            session.commit()
        self.store = WorkspaceStore(self.engine, self.objects, user, "chat-1")
        self.snapshots = FolderSnapshots(tmp_path)
        self.count = 0

    def open(self, choice: RepoChoice = CHOICE, image: str | None = None) -> tuple[ShellBox, DurableCopy]:
        """Start a box and restore the saved files into it.

        Args:
            choice: The selected repository.
            image: The snapshot to start from.

        Returns:
            The box and its copy.
        """
        self.count += 1
        box = ShellBox(self.tmp_path / f"box-{self.count}", self.tmp_path / image if image else None)
        sync_bridge.run(box.start)
        copy = DurableCopy(self.store, choice, f"box-{self.count}", self.snapshots)
        copy.attach(cast(Any, box))
        if image:
            copy.resume()
            return box, copy
        for path, data in BASE.items():
            target = box.root / "repo" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        copy.restore()
        return box, copy

    def row(self) -> ChatWorkspaceModel:
        """Read the workspace's row.

        Returns:
            The row.
        """
        with Session(self.engine) as session:
            row = session.scalars(select(ChatWorkspaceModel)).one()
            session.expunge(row)
            return row


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    """Return a chat with no saved workspace.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Removes the pause between tries.

    Returns:
        The rig.
    """
    monkeypatch.setattr(chat_workspace, "_CALL_WAIT_SECONDS", 0)
    return Rig(tmp_path)


def files_of(box: ShellBox) -> dict[str, tuple[str, int, bytes]]:
    """Read every file, link and folder that the agent can see.

    Args:
        box: The box.

    Returns:
        Each path's kind, execute bit and content.
    """
    found: dict[str, tuple[str, int, bytes]] = {}
    for path in sorted(box.root.rglob("*")):
        name = path.relative_to(box.root).as_posix()
        if name.startswith(".skynet-"):
            continue
        if path.is_symlink():
            found[name] = ("link", 0, str(path.readlink()).encode())
        elif path.is_dir():
            found[name] = ("dir", 0, b"")
        else:
            found[name] = ("file", path.stat().st_mode & 0o100, path.read_bytes())
    return found


def change_everything(box: ShellBox) -> None:
    """Make each kind of change.

    Args:
        box: The box.
    """
    repo = box.root / "repo"
    (repo / "app.py").write_bytes(b"print('new')\n")
    (repo / "run.sh").chmod(0o755)
    (repo / "docs/a.md").unlink()
    (repo / "docs/b.md").rename(repo / "docs/moved b.md")
    (repo / "logo.bin").write_bytes(bytes(reversed(range(256))))
    (repo / "new/deep").mkdir(parents=True)
    (repo / "new/deep/קובץ.txt").write_text("שלום\n", encoding="utf-8")
    (repo / "new/link").symlink_to("deep/קובץ.txt")
    (repo / "new/broken").symlink_to("/no/such/file")
    (repo / "empty").mkdir()
    (repo / "zero").write_bytes(b"")
    (repo / "node_modules/x").mkdir(parents=True)
    (repo / "node_modules/x/i.js").write_text("1")
    os.link(repo / "app.py", repo / "hard.py")
    (box.root / "notes.txt").write_text("outside the repository")


def test_a_new_box_has_every_change(rig: Rig) -> None:
    """Changed, new, deleted, renamed, binary, linked, executable and empty things all come back.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    second, again = rig.open()
    assert files_of(second) == files_of(box)
    assert again.take_note() == ""
    again.save()
    third, _ = rig.open()
    assert files_of(third) == files_of(box)


def test_changes_after_a_restore_add_up(rig: Rig) -> None:
    """A file that came back can change, go away, or become a folder, and the next box has that.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    box, copy = rig.open()
    repo = box.root / "repo"
    (repo / "app.py").unlink()
    (repo / "app.py").mkdir()
    (repo / "app.py/inner").write_text("a folder now")
    shutil.rmtree(repo / "docs")
    (repo / "docs").write_text("a file now")
    (repo / "new/link").unlink()
    (repo / "run.sh").chmod(0o644)
    (repo / "logo.bin").write_bytes(BASE["logo.bin"])
    copy.save()
    second, _ = rig.open()
    assert files_of(second) == files_of(box)


def test_an_unchanged_workspace_costs_one_call_and_no_objects(rig: Rig) -> None:
    """A command that changes no file reads and stores nothing.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    before = len(box.seen)
    copy.save()
    assert len(box.seen) == before + 2
    assert rig.row().tree_id is None
    with Session(rig.engine) as session:
        assert session.scalar(select(func.count()).select_from(TreeObjectModel)) == 0


def test_a_change_that_keeps_size_and_time_is_seen(rig: Rig) -> None:
    """A rewrite with the old size and the old modification time is still a change.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    target = box.root / "repo/app.py"
    old = target.stat()
    target.write_bytes(b"print('NEW')\n")
    os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
    copy.save()
    second, _ = rig.open()
    assert (second.root / "repo/app.py").read_bytes() == b"print('NEW')\n"


def test_old_objects_go_away_and_reads_are_grouped(rig: Rig) -> None:
    """A save keeps only its own objects, and a restore does not read file by file.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    for index in range(200):
        (box.root / f"repo/f{index}").write_text(f"text {index}")
    copy.save()
    for index in range(150):
        (box.root / f"repo/f{index}").unlink()
    copy.save()
    with Session(rig.engine) as session:
        # 50 files, the repository folder and the root.
        assert session.scalar(select(func.count()).select_from(TreeObjectModel)) == 52
    rig.objects.reads = 0
    second, _ = rig.open()
    assert files_of(second) == files_of(box)
    assert rig.objects.reads < 12


def test_a_failed_store_is_an_error_and_the_next_save_works(rig: Rig) -> None:
    """A save that could not store its files does not count, and loses nothing.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    rig.objects.down = True
    with pytest.raises(SaveError, match="storage"):
        copy.save()
    assert copy.failure
    assert rig.row().tree_id is None
    rig.objects.down = False
    copy.save()
    assert copy.failure == ""
    second, _ = rig.open()
    assert files_of(second) == files_of(box)


# The command holds no place, so only the read needs the short time.
@pytest.mark.parametrize(("call", "slot_seconds"), [("/out/raw", 600), ("/out/0.b64", 1)])
def test_slow_sandboxes_do_not_block_another_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, slot_seconds: float
) -> None:
    """Sandboxes that give no answer, to a command or to a read, hold up only their own chats.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Shortens the time that a read may hold a place.
        call: The call that gets no answer.
        slot_seconds: How long the slow sandboxes may hold a place.
    """
    monkeypatch.setattr(chat_workspace, "_SLOT_SECONDS", slot_seconds)
    monkeypatch.setattr(chat_workspace, "_CALL_WAIT_SECONDS", 0)
    boxes, threads = [], []
    errors: list[Exception] = []
    waiting = threading.Semaphore(0)
    ended = threading.Event()

    async def hang(box: ShellBox, text: str) -> None:
        """Give no answer until the end of the test, because an answer would hide a missing deadline.

        Args:
            box: The sandbox.
            text: The call's command or path.
        """
        if box.hangs and box.hangs in text:
            waiting.release()
            while not ended.is_set():  # noqa: ASYNC110 - the test thread sets it, so no asyncio.Event
                await asyncio.sleep(0.02)

    monkeypatch.setattr(ShellBox, "_hang", hang)

    def save(copy: DurableCopy) -> None:
        """Save, and keep the failure.

        Args:
            copy: The chat's copy.
        """
        try:
            copy.save()
        except WorkspaceError as error:
            errors.append(error)

    for user in ("bob", "carol"):
        (tmp_path / user).mkdir()
        box, copy = Rig(tmp_path / user, user).open()
        change_everything(box)
        box.hangs = call
        boxes.append(box)
        threads.append(threading.Thread(target=save, args=(copy,), daemon=True))
        threads[-1].start()
    # Both sandboxes hang now. The short time is for them only, so a loaded computer cannot fail the good save.
    for _ in boxes:
        assert waiting.acquire(timeout=60)
    monkeypatch.setattr(chat_workspace, "_SLOT_SECONDS", 600)
    (tmp_path / "alice").mkdir()
    alice = Rig(tmp_path / "alice")

    def open_and_save() -> None:
        """Open the third user's chat and save it; the open reads the sandbox too, so it can block as well."""
        box, copy = alice.open()
        change_everything(box)
        save(copy)

    good = threading.Thread(target=open_and_save, daemon=True)
    good.start()
    # Only bounds a real block: the two sandboxes give no answer before the end.
    good.join(60)
    saved = not good.is_alive()
    ended.set()
    for thread in (*threads, good):
        thread.join(20)
    assert saved
    assert alice.row().tree_id is not None


def test_one_user_never_holds_every_save_slot() -> None:
    """A second read of one user waits, other users pass, and a wait ends in a save error."""
    slots = chat_workspace._SaveSlots(2)
    with slots.hold("alice", 1):
        with pytest.raises(SaveError, match="busy"), slots.hold("alice", 0.05):
            pass
        with slots.hold("bob", 1), pytest.raises(SaveError, match="busy"), slots.hold("carol", 0.05):
            pass
        with slots.hold("carol", 1):
            pass
    with slots.hold("alice", 0):
        pass


@pytest.mark.parametrize("call", ["sha256sum", "/out/raw", "/out/0.b64"])
def test_a_save_that_times_out_loses_nothing(rig: Rig, monkeypatch: pytest.MonkeyPatch, call: str) -> None:
    """The earlier saved files stay, and the command stays recorded until a save holds its changes.

    Args:
        rig: The chat.
        monkeypatch: Shortens the save's deadline.
        call: The call that gets no answer.
    """
    monkeypatch.setattr(chat_workspace, "_CALL_WAIT_SECONDS", 0)
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    before = rig.row().tree_id
    command = copy.begin("make data")
    (box.root / "repo/late").write_text("late")
    box.hangs = call
    with monkeypatch.context() as patch:
        patch.setattr(chat_workspace, "_SAVE_SECONDS", 0.5, raising=False)
        with pytest.raises(SaveError, match="too long"):
            copy.save(done=command)
    assert rig.row().tree_id == before
    assert copy.failure
    box.hangs = ""
    copy.begin("ls")
    assert "make data" in [item["command"] for item in rig.row().commands]

    copy.save()

    assert "make data" not in [item["command"] for item in rig.row().commands]
    second, _ = rig.open()
    assert files_of(second) == files_of(box)


def _next_note(rig: Rig) -> str:
    """Open a new box and read what the agent hears about the last one.

    Args:
        rig: The chat.

    Returns:
        The note.
    """
    _, again = rig.open()
    again.begin("pwd")
    return again.take_note()


def test_a_command_with_unsaved_changes_is_named_after_a_loss(rig: Rig) -> None:
    """The next sandbox names a command that ended when its changes never reached the storage.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    command = copy.begin("make data")
    copy.begin("make slow")
    change_everything(box)
    rig.objects.down = True
    with pytest.raises(SaveError):
        copy.save(done=command)
    rig.objects.down = False

    note = _next_note(rig)

    finished, _, unknown = note.partition("no end was recorded")
    assert "finished, but their file changes were not saved:\n- make data" in finished
    assert "- make slow" in unknown
    assert "make data" not in unknown


def test_a_command_with_no_recorded_end_is_unknown(rig: Rig) -> None:
    """When the storage of the end failed too, the next sandbox does not say that the command finished.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    command = copy.begin("make data")
    change_everything(box)
    rig.objects.down = True
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rig.store, "set_commands", lambda *_: (_ for _ in ()).throw(ConnectionError("no database")))
        with pytest.raises(SaveError):
            copy.save(done=command)
    rig.objects.down = False

    note = _next_note(rig)

    assert "no end was recorded" in note
    assert "make data" in note
    assert "finished" not in note


def test_a_background_process_is_not_called_an_unfinished_command(rig: Rig) -> None:
    """A command that ended and was saved, but left a process, is named as that.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    server = copy.begin("npm run dev &")
    box.keep_alive(server)
    copy.save(done=server)

    note = _next_note(rig)

    assert "left a background process, which stopped:\n- npm run dev &" in note
    assert "no end was recorded" not in note


@pytest.mark.parametrize("closed", ["repo/app.py", "repo/docs", "repo/secret", "repo/new"])
def test_one_unreadable_path_does_not_stop_the_save(rig: Rig, closed: str) -> None:
    """The other files are saved, the path is named with the cause, and its last saved content stays.

    Args:
        rig: The chat.
        closed: What the agent makes unreadable.
    """
    box, copy = rig.open()
    repo = box.root / "repo"
    (repo / "secret").write_text("one")
    (repo / "new").mkdir()
    (repo / "new/f").write_text("one")
    copy.save()
    before = files_of(box)
    (repo / "ok.txt").write_text("ok")
    path = box.root / closed
    if path.is_file():
        path.write_text("two")
    path.chmod(0)

    copy.save()

    assert copy.skipped == (closed,)
    assert "ok.txt" in str(rig.store.tree(copy.saved)[0])
    second, _ = rig.open()
    assert files_of(second) == before | {"repo/ok.txt": ("file", 0, b"ok")}
    path.chmod(0o755)


@pytest.mark.parametrize("folder", [False, True])
def test_a_path_that_is_readable_again_is_saved(rig: Rig, folder: bool) -> None:
    """The next save takes the content that the last one skipped, and a real delete is a delete.

    Args:
        rig: The chat.
        folder: Whether a folder was closed, not a file.
    """
    box, copy = rig.open()
    repo = box.root / "repo"
    (repo / "docs/a.md").write_text("two")
    closed = repo / "docs" if folder else repo / "docs/a.md"
    closed.chmod(0)
    copy.save()
    assert copy.skipped
    closed.chmod(0o755 if folder else 0o644)
    (repo / "docs/b.md").unlink()
    copy.save()
    assert copy.skipped == ()
    second, _ = rig.open()
    assert files_of(second) == files_of(box)


def _hide(box: ShellBox, name: str, files: dict[str, int], folder: bool) -> None:
    """Write files, or a folder with them, for a save that the test then makes unreadable.

    Args:
        box: The sandbox.
        name: The folder, or the start of each file's name.
        files: Each file's size.
        folder: Whether the files go into a folder.
    """
    if folder:
        (box.root / "repo" / name).mkdir()
    for file, size in files.items():
        (box.root / "repo" / (f"{name}/{file}" if folder else f"{name}-{file}")).write_bytes(os.urandom(size))


def _shut(box: ShellBox, name: str) -> None:
    """Make every path that starts with a name unreadable.

    Args:
        box: The sandbox.
        name: The start of the name.
    """
    for path in (box.root / "repo").glob(f"{name}*"):
        path.chmod(0)


@pytest.mark.parametrize("folder", [False, True])
@pytest.mark.parametrize(("limit", "value"), [("MAX_SAVED_BYTES", 2000), ("MAX_SAVED_FILES", 5)])
@pytest.mark.parametrize("reopen", [False, True])
def test_unreadable_files_count_against_the_limits(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, folder: bool, limit: str, value: int, reopen: bool
) -> None:
    """Rounds of save, close and add never store more than the limit, and the last good save stays.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
        folder: Whether the agent closes a folder, not the files.
        limit: The limit's name.
        value: The limit without folders.
        reopen: Whether a new sandbox takes over between the rounds.
    """
    # Two rounds fit and a third one does not; a folder is one entry more for each round.
    monkeypatch.setattr(chat_workspace, limit, value + 2 * folder)
    box, copy = rig.open()
    for index in range(2):
        _hide(box, f"r{index}", {"a": 450, "b": 450}, folder)
        copy.save()
        if reopen:
            box, copy = rig.open()
        _shut(box, f"r{index}")
        copy.save()
    good = rig.row().tree_id
    _hide(box, "r2", {"a": 450, "b": 450}, folder)
    with pytest.raises(SaveError, match="above the limit"):
        copy.save()
    assert rig.row().tree_id == good
    assert len(rig.store.tree(copy.saved)[0]) == 4


@pytest.mark.parametrize(("limit", "value"), [("MAX_SAVED_BYTES", 1000), ("MAX_SAVED_FILES", 5)])
def test_the_exact_limit_with_unreadable_files(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    """A state at the limit is saved, and one byte or one file more is not.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
        limit: The limit's name.
        value: The limit.
    """
    monkeypatch.setattr(chat_workspace, limit, value)
    box, copy = rig.open()
    _hide(box, "old", {"a": 300, "b": 300}, True)
    copy.save()
    _shut(box, "old")
    _hide(box, "new", {"a": 200, "b": 200}, False)
    copy.save()
    assert len(rig.store.tree(copy.saved)[0]) == 4
    (box.root / "repo/more").write_bytes(b"x")
    with pytest.raises(SaveError, match="above the limit"):
        copy.save()


def test_growing_files_count_together_with_the_kept_ones(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bytes that arrive are added to the bytes of the files that the save does not read again.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limits and makes a file larger than its listed size.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_BYTES", 2000)
    monkeypatch.setattr(chat_workspace, "_GROWTH_BYTES", 0)
    box, copy = rig.open()
    _hide(box, "kept", {"a": 700}, True)
    _hide(box, "same", {"a": 700}, False)
    copy.save()
    _shut(box, "kept")
    (box.root / "repo/grows").write_bytes(b"x")
    monkeypatch.setattr(
        chat_workspace, "_read_files", lambda _box, files: ((path, "file", b"x" * 700) for path in files)
    )
    with pytest.raises(SaveError, match="above the limit"):
        copy.save()


def test_an_unreadable_ignored_folder_goes_out_with_the_others(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Above the limit an old saved version of an ignored file is left out, and one that git keeps is not.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_BYTES", 2000)
    box, copy = rig.open()
    _hide(box, "node_modules", {"a": 900}, True)
    _hide(box, "notes", {"a": 900}, True)
    copy.save()
    _shut(box, "node_modules")
    _shut(box, "notes")
    (box.root / "repo/new").write_bytes(b"x" * 900)
    copy.save()
    assert set(rig.store.tree(copy.saved)[0]) == {"repo/notes/a", "repo/new"}
    assert rig.row().left_out == ["repo/node_modules"]


def test_no_image_is_kept_of_a_box_with_unread_files(rig: Rig) -> None:
    """The image would hold content that the saved state does not know.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    (box.root / "repo/app.py").chmod(0)
    copy.save()
    with pytest.raises(WorkspaceError):
        copy.close([])
    assert rig.snapshots.events == []


def test_a_lost_box_is_not_a_save_error(rig: Rig) -> None:
    """A dead sandbox has its own error, and the saved files stay.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    expected = files_of(box)
    (box.root / "repo/late").write_text("not saved")
    box.lost = True
    with pytest.raises(BoxLostError):
        copy.save()
    second, _ = rig.open()
    assert files_of(second) == expected


def test_only_the_newest_box_may_save(rig: Rig) -> None:
    """Two backend tasks cannot overwrite each other's files.

    Args:
        rig: The chat.
    """
    old, first = rig.open()
    new, second = rig.open()
    (old.root / "repo/app.py").write_text("old box")
    (new.root / "repo/app.py").write_text("new box")
    with pytest.raises(SupersededError):
        first.save()
    with pytest.raises(SupersededError):
        first.begin("ls")
    second.save()
    third, _ = rig.open()
    assert (third.root / "repo/app.py").read_text() == "new box"


def test_a_deleted_chat_takes_no_save_and_no_claim(rig: Rig) -> None:
    """A box that outlives its chat writes nothing.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    with Session(rig.engine) as session:
        session.delete(session.get(ChatWorkspaceModel, copy.saved.id))
        session.delete(session.get(AgentConversationModel, "chat-1"))
        session.commit()
    (box.root / "repo/app.py").write_text("late")
    with pytest.raises(SupersededError):
        copy.save()
    with pytest.raises(SupersededError):
        rig.open()


def test_another_user_reads_nothing(rig: Rig) -> None:
    """The saved files belong to the chat's owner.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    other = WorkspaceStore(rig.engine, rig.objects, "mallory", "chat-1")
    assert other.load("acme/shop", "dev") is None
    with pytest.raises(SupersededError):
        other.claim(CHOICE, "box-x")


def test_the_commit_moves_only_with_no_edits(rig: Rig) -> None:
    """A clean copy opens at the newest commit; an edited one stays at its own.

    Args:
        rig: The chat.
    """
    rig.open()
    newer = RepoChoice(repository="acme/shop", ref="dev", state="ok", commit="b" * 40)
    box, copy = rig.open(newer)
    assert copy.saved.commit == "b" * 40
    (box.root / "repo/app.py").write_text("edit")
    copy.save()
    _, copy = rig.open(CHOICE)
    assert copy.saved.commit == "b" * 40


def test_a_stopped_command_is_named_once(rig: Rig) -> None:
    """The next box lists the commands that ran when the last one stopped, and starts none of them.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    server = copy.begin("npm run dev &")
    box.keep_alive(server)
    copy.save(done=server)
    assert copy.background
    copy.begin("make deploy")
    second, again = rig.open()
    again.begin("ls")
    note = again.take_note()
    assert "npm run dev" in note
    assert "make deploy" in note
    assert again.take_note() == ""
    assert not any("make deploy" in text for text in second.seen)
    _, third = rig.open()
    third.begin("ls")
    assert "make deploy" not in third.take_note()


def test_a_finished_command_is_not_named(rig: Rig) -> None:
    """A command that ended before the loss is not a stopped one.

    Args:
        rig: The chat.
    """
    _, copy = rig.open()
    copy.save(done=copy.begin("ls"))
    assert not copy.background
    _, again = rig.open()
    again.begin("pwd")
    assert again.take_note() == ""


def test_large_ignored_folders_stay_out_with_a_note(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Above the limit only ignored folders are left out, and a tracked file never is.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_BYTES", 2000)
    box, copy = rig.open()
    repo = box.root / "repo"
    (repo / "node_modules/x").mkdir(parents=True)
    (repo / "node_modules/x/i.js").write_bytes(os.urandom(3000))
    (repo / "pkg/node_modules").mkdir(parents=True)
    (repo / "pkg/node_modules/j.js").write_bytes(b"j")
    (repo / "pkg/main.py").write_text("main")
    (repo / "app.py").write_text("edit")
    copy.save()
    assert rig.row().left_out == ["repo/node_modules", "repo/pkg/node_modules"]
    second, again = rig.open()
    note = again.take_note()
    assert "repo/node_modules" in note
    assert "Install" in note
    assert (second.root / "repo/pkg/main.py").read_text() == "main"
    assert (second.root / "repo/app.py").read_text() == "edit"
    assert not (second.root / "repo/node_modules").exists()


def test_large_files_that_git_would_keep_are_an_error(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing the user could want is left out in silence.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_BYTES", 2000)
    box, copy = rig.open()
    (box.root / "repo/data.bin").write_bytes(os.urandom(3000))
    with pytest.raises(SaveError, match="above the limit"):
        copy.save()
    (box.root / "repo/data.bin").unlink()
    copy.save()


def test_folders_count_against_the_member_limit(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Many empty folders are refused like many files, and ignored ones stay out.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_FILES", 5)
    box, copy = rig.open()
    repo = box.root / "repo"
    (repo / "keep").mkdir()
    for index in range(6):
        (repo / f"node_modules/p{index}").mkdir(parents=True)
    copy.save()
    assert rig.row().left_out == ["repo/node_modules"]
    second, again = rig.open()
    assert (second.root / "repo/keep").is_dir()
    assert not (second.root / "repo/node_modules").exists()
    for index in range(6):
        (second.root / f"repo/many/{index}").mkdir(parents=True)
    with pytest.raises(SaveError, match="above the limit"):
        again.save()


@pytest.mark.parametrize("kind", ["files", "folders"])
def test_a_list_with_too_many_rows_is_not_parsed(rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """The backend counts the rows before it builds a path of any of them.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit and fails when a row is parsed.
        kind: What the sandbox has too many of.
    """
    box, copy = rig.open()
    monkeypatch.setattr(chat_workspace, "_MAX_ROWS", 40)
    for index in range(41):
        path = box.root / f"repo/many/{index}"
        path.mkdir(parents=True)
        if kind == "files":
            path.rmdir()
            path.write_text("x")
    monkeypatch.setattr(chat_workspace, "_workspace_path", lambda raw: pytest.fail("a row was parsed"))
    with pytest.raises(SaveError, match="more than 40 files and folders"):
        copy.save()


def test_a_failed_save_logs_no_command_text(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A database error carries the row's values, so only its type reaches the log.

    Args:
        rig: The chat.
        monkeypatch: Makes the database fail.
        caplog: The log.
    """
    box, copy = rig.open()
    (box.root / "repo/private-name.txt").write_text("x")
    copy.begin("curl -H secret-word")

    def fail(*_args: Any) -> None:
        """Fail as the database does.

        Raises:
            OperationalError: Always, with the values of the row.
        """
        raise OperationalError("UPDATE", {"commands": "curl -H secret-word"}, Exception("private-name.txt"))

    monkeypatch.setattr(rig.store, "save", fail)
    with pytest.raises(SaveError) as caught:
        copy.save()
    assert "OperationalError" in caplog.text
    for text in ("secret-word", "private-name"):
        assert text not in caplog.text
        assert text not in str(caught.value)


@pytest.mark.parametrize(
    "forge",
    [
        lambda data: data.replace(b"./repo/app.py", b"./../../../etc"),
        lambda data: data.replace(b"./repo/app.py", b"/etc/pass1234"),
        lambda data: data.replace(b"./repo/app.py", b"./rep/.git/ab"),
        lambda data: data[: len(data) // 2],
    ],
)
def test_a_forged_answer_is_refused(rig: Rig, forge: Callable[[bytes], bytes]) -> None:
    """A path outside the workspace, or half an answer, saves nothing.

    Args:
        rig: The chat.
        forge: Changes the sandbox's answer.
    """
    box, copy = rig.open()
    (box.root / "repo/app.py").write_text("edit")

    def change(_path: str, data: bytes) -> bytes:
        """Forge the packed answer.

        Returns:
            The forged answer.
        """
        return chat_workspace.zlib.compress(forge(chat_workspace.zlib.decompress(data, 31)), wbits=31)

    box.forge = change
    with pytest.raises(SaveError):
        copy.save()
    assert rig.row().tree_id is None


def _forge_list(box: ShellBox, folders: list[bytes], files: list[bytes], digest: str | None = None) -> None:
    """Make a box answer with a list of its own choice, and with the digest that fits it.

    Args:
        box: The box.
        folders: The folder names, as ``find`` prints them.
        files: The file names.
        digest: Another digest to claim.
    """
    names = b"".join(name + b"\0" for name in [b".", *folders])
    rows = b"".join(b"81a4|1|1.0|7|" + name + b"\0" for name in files)
    claimed = digest or hashlib.sha256(names + b"\0\0" + rows).hexdigest()
    run = box.exec

    async def execute(command: str, **options: Any) -> ExecResult:
        """Replace the digest line of a listing.

        Args:
            command: The command.
            **options: The call's options.

        Returns:
            The result.
        """
        result = await run(command, **options)
        if command == chat_workspace._LIST_SCRIPT:
            return ExecResult(stdout=f"list {claimed}\n", stderr="", exit_code=0)
        return result

    box.exec = execute  # type: ignore[method-assign]
    box.forge = lambda _path, _data: gzip.compress(names + b"\0\0" + rows)


@pytest.mark.parametrize(
    ("folders", "files"),
    [
        ([], [b"./repo/" + b"/".join([b"d"] * 200) + b"/file"]),
        ([b"./repo", b"./repo/" + b"/".join([b"d"] * 200)], []),
        ([b"./repo"], [b"./repo", b"./repo/file"]),
    ],
    ids=["file without its folders", "folder without its folders", "file that is a folder"],
)
def test_a_list_that_is_no_tree_is_refused(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, folders: list[bytes], files: list[bytes]
) -> None:
    """A few deep paths cannot make the backend build folders that the row limit did not count.

    Args:
        rig: The chat.
        monkeypatch: Fails when the backend builds the folders above a path.
        folders: The forged folders.
        files: The forged files.
    """
    box, copy = rig.open()
    _forge_list(box, folders, files)
    monkeypatch.setattr(chat_workspace, "_ancestors", lambda _paths: pytest.fail("implied folders were built"))
    with pytest.raises(SaveError, match="changed all the time"):
        copy.save()
    assert rig.row().tree_id is None


def test_a_list_must_match_its_digest(rig: Rig) -> None:
    """The digest skips the next read, so it must belong to the rows that came.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    _forge_list(box, [b"./repo"], [], "0" * 64)
    with pytest.raises(SaveError, match="changed all the time"):
        copy.save()
    assert rig.row().tree_id is None


def test_a_very_long_path_is_refused_before_it_is_split(rig: Rig) -> None:
    """One path of the whole list size would become millions of parts.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    _forge_list(box, [b"./repo"], [b"./repo/" + b"n" * 5000])
    with pytest.raises(SaveError, match="longer than 4096 bytes"):
        copy.save()


def test_git_cannot_name_more_files_than_it_was_asked_about(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer about ignored files is untrusted too, and is counted before it is split.

    Args:
        rig: The chat.
        monkeypatch: Lowers the limit, so the save asks git.
    """
    monkeypatch.setattr(chat_workspace, "MAX_SAVED_FILES", 1)
    box, copy = rig.open()
    for name in ("a", "b", "c"):
        (box.root / f"repo/{name}").write_text("x")
    read = chat_workspace._read_out

    def forged(box: Any, producer: str, limit: int) -> AbstractContextManager[bytes]:
        """Answer the question about ignored files with too many names.

        Args:
            box: The box.
            producer: The command.
            limit: The size limit.

        Returns:
            The bytes, inside their place in memory.
        """
        return nullcontext(b"x\0" * 50) if "check-ignore" in producer else read(box, producer, limit)

    monkeypatch.setattr(chat_workspace, "_read_out", forged)
    with pytest.raises(SaveError, match="changed all the time"):
        copy.save()


def test_a_missing_object_stops_the_restore(rig: Rig) -> None:
    """A restore that cannot be complete is an error and not a clean checkout.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    shutil.rmtree(rig.tmp_path / "objects")
    with pytest.raises(WorkspaceError, match="missing"):
        rig.open()


def test_a_box_resumes_from_its_snapshot(rig: Rig) -> None:
    """A snapshot brings the files back with no upload, and later saves still work.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    copy.close(["file-1"])
    entry = rig.row().snapshot
    assert entry is not None
    assert entry["files"] == ["file-1"]
    assert entry["state"] == copy.saved.state()
    second, again = rig.open(image=entry["id"])
    assert files_of(second) == files_of(box)
    assert not any(".b64" in text and "saved" in text for text in second.seen)
    (second.root / "repo/app.py").write_text("after the resume")
    (second.root / "repo/.gitignore").unlink()
    again.save()
    wait_for_deletes()
    third, _ = rig.open()
    assert files_of(third) == files_of(second)
    again = rig.open()[1]
    again.close([])
    # The image went with the save of newer files, before the next one.
    assert rig.snapshots.events == ["take", f"drop {entry['id']}", "take"]


def test_a_snapshot_with_other_files_is_refused(rig: Rig) -> None:
    """The saved files are the truth, not the snapshot.

    Args:
        rig: The chat.
    """
    box, copy = rig.open()
    change_everything(box)
    copy.save()
    copy.close([])
    entry = rig.row().snapshot
    assert entry is not None
    (rig.tmp_path / entry["id"] / "repo/extra").write_text("x")
    with pytest.raises(WorkspaceError, match="image"):
        rig.open(image=entry["id"])


def test_a_snapshot_for_a_newer_box_is_deleted(rig: Rig) -> None:
    """An image that no row can name does not stay at the provider.

    Args:
        rig: The chat.
    """
    _, copy = rig.open()
    rig.open()
    copy.close([])
    assert rig.snapshots.events == ["take", "drop snap-1"]
    assert rig.row().snapshot is None
