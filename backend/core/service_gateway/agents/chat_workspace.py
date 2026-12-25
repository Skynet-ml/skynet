"""Keep the workspace files of a web chat, so a new sandbox starts with them (SKY-1403).

A sandbox can end at any time. After each command the backend reads what
changed against the chosen commit and saves it as a content-addressed tree,
with the same store and size limits as an optimization run. A new sandbox
gets the commit's files, then the saved difference. The user sees no
difference. A chat without a repository has no commit, so its workspace starts
empty and every file is part of the difference. When an idle sandbox closes,
the provider also keeps an image of it for a fast return. The saved tree stays
the truth, because an image can expire or be lost.

Everything that comes back from the sandbox is untrusted: the agent's code
runs there. So a path must stay inside the workspace, and sizes have limits.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import json
import logging
import re
import tarfile
import threading
import time
import zlib
from collections.abc import Awaitable, Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal, Protocol, TypeVar
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...sandbox import sync_bridge
from ...sandbox.environment import ExecResult, SandboxEnvironment
from ...sandbox.errors import sandbox_api_error
from ...sandbox.providers.vercel import VercelEnvironment
from ...sandbox.snapshots import BuiltSnapshot
from ...sandbox.trees import MAX_ARCHIVE_BYTES, MAX_TREE_DEPTH, MAX_TREE_MEMBERS
from ...storage.artifacts import make_storable
from ...storage.models import AgentConversationModel, ChatWorkspaceModel, TreeObjectModel, chat_owner
from ...storage.object_store import pack_store
from ...storage.shard_map import ShardMap
from ...storage.step_log_store import StepLogStore
from ...storage.tree_purge import drop_unused_objects
from ...storage.tree_store import (
    TreeEntry,
    TreeStore,
    decode_tree,
    encode_blob,
    encode_tree,
    is_git_part,
    object_id_of,
)
from .background_thread import start_thread

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Gilad, 2026-12-24: close an idle sandbox after 5 minutes, but come back to it fast.
IDLE_CLOSE_SECONDS = 300
# The most that one chat saves: the limits of an optimization run's checkout.
MAX_SAVED_BYTES = MAX_ARCHIVE_BYTES
MAX_SAVED_FILES = MAX_TREE_MEMBERS
# One file is read into memory whole.
MAX_SAVED_FILE_BYTES = 128 * 1024 * 1024
# The provider counts this from the image's last use. The chat's delete removes the image earlier.
SNAPSHOT_DAYS = 7
REPO_FOLDER = "repo"
# Holds a folder for each repository that the user added; ``chat_workspace_group`` saves each one apart.
EXTRA_FOLDER = "added-repos"

_STATE = ".skynet-state"
_UPLOAD_PART_BYTES = 3_000_000
# The sandbox's file reads are capped at 16 MiB, and base64 adds a third.
_PART_BYTES = 6 * 1024 * 1024
_READ_SECONDS = 600
_TOO_LARGE_EXIT = 73
_BATCH_BYTES = 64 * 1024 * 1024
_BATCH_FILES = 20_000
_LIST_BYTES = 64 * 1024 * 1024
# Files and folders that one listing may name: a commit at its limit, and four times as many ignored files. A path
# can take a few bytes, so without this the size limit above would let millions of them into memory.
_MAX_ROWS = 5 * MAX_TREE_MEMBERS
# Linux takes no longer path in one call. The size limit above would let one path become millions of parts.
_MAX_PATH_BYTES = 4096
# A file can grow between the listing and the read.
_GROWTH_BYTES = 8 * 1024 * 1024
_PACK_READ_BYTES = 16 * 1024 * 1024
_PACK_GAP_BYTES = 64 * 1024
_SAVE_TRIES = 3
_CALL_TRIES = 3
_CALL_WAIT_SECONDS = 1.0
_COMMAND_CHARS = 200
_COMMAND_ID = re.compile(r"[0-9a-f]{32}")
# One backend serves many chats, and each of these reads holds a batch of files in memory.
_READS_AT_ONCE = 2
# The most that one save may take, and the most that it may keep a place in memory from other chats.
_SAVE_SECONDS = 600
_SLOT_SECONDS = 120

_PRUNE = (
    rf"\( -path ./attachments -o -path ./{EXTRA_FOLDER} -o -path './.skynet-*' -o \( ! -path . -iname .git \) \) -prune"
)
# ``ctime`` and the inode show every change, also one that keeps the size and the modification time.
_LIST_SCRIPT = rf"""export LC_ALL=C; S={_STATE}; mkdir -p $S && : > $S/errors || exit 1
find . {_PRUNE} -o -type d -print0 > $S/dirs 2>> $S/errors
find . {_PRUNE} -o \( -type f -o -type l \) -exec stat --printf '%f|%s|%z|%i|%n\0' {{}} + > $S/files 2>> $S/errors
find . {_PRUNE} -o \( -type d \( ! -readable -o ! -executable \) -o -type f ! -readable \) -print0 > $S/shut 2> /dev/null
if grep -v -e 'No such file or directory' -e 'Permission denied' $S/errors > $S/refused; then
  head -c 500 $S/refused; exit 1; fi
if grep -q 'Permission denied' $S/errors && ! [ -s $S/shut ]; then echo 'their permissions changed'; exit 1; fi
{{ cat $S/dirs; printf '\0'; cat $S/shut; printf '\0'; cat $S/files; }} > $S/list
echo "list $(sha256sum < $S/list | cut -d ' ' -f 1)"
cat /proc/[0-9]*/environ 2>/dev/null | tr '\0' '\n' | sed -n 's/^SKYNET_COMMAND_ID=/run /p' | sort -u"""


class WorkspaceError(RuntimeError):
    """The chat's workspace cannot be used now; the text says why, for the agent."""


class BoxLostError(WorkspaceError):
    """The sandbox does not answer any more."""


class SaveError(WorkspaceError):
    """The sandbox is open, but its files could not be saved."""


class SupersededError(WorkspaceError):
    """A newer sandbox of the same chat took over, or the chat was deleted."""


class _MovedError(RuntimeError):
    """The files changed while they were read."""


@dataclass(frozen=True)
class RepoChoice:
    """The repository and branch that a chat has selected, and the user's access to it now."""

    repository: str
    # The branch the user selected; empty for the default branch.
    ref: str
    # ``gone`` is a deleted branch of a repository that the user can still read.
    state: Literal["ok", "refused", "outage", "gone"]
    # The branch's newest commit; empty unless the state is ``ok``.
    commit: str = ""
    # Downloads the files at a commit, in the backend: a gzip tar of folders, regular files and links.
    fetch: Callable[[str], bytes] | None = None
    # Lists the paths of a commit that the downloaded archive does not hold as they are.
    gaps: Callable[[str, bytes], list[str]] | None = None
    # Why no copy can open now, for the agent.
    problem: str = ""
    # Reads one file of ``commit`` in the backend, up to a size: the answer of ``connectors.github.config_file_at``.
    read: Callable[[str, int], dict[str, Any]] | None = None


# The choice of a chat that works without a repository: its workspace starts empty and has no commit.
NO_REPOSITORY = RepoChoice("", "", "ok")


@dataclass(frozen=True)
class SavedWorkspace:
    """One row of ``chat_workspaces``, as the save that wrote it left it."""

    id: str
    repository: str
    ref: str
    commit: str
    tree_id: str | None = None
    # Paths of the commit that the difference removes or replaces; a restore removes them first.
    deleted: tuple[str, ...] = ()
    left_out: tuple[str, ...] = ()
    snapshot: Mapping[str, Any] | None = None
    # The commands of an earlier sandbox that it did not finish and save: each one's state and text.
    stopped: tuple[tuple[str, str], ...] = ()
    # No sandbox opened this workspace before.
    fresh: bool = False

    @property
    def name(self) -> str:
        """Name the workspace in a text for the agent."""
        return self.repository or "the workspace without a repository"

    def state(self) -> str:
        """Name the saved files, so an image of an older or newer state is never used.

        Returns:
            A digest of what a restore would build.
        """
        parts = [self.commit, self.tree_id, sorted(self.deleted), sorted(self.left_out)]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    @property
    def image(self) -> Mapping[str, Any] | None:
        """Return the image that a return can use: it holds exactly the saved files, and always did.

        The user pays for an image only while this names it.
        """
        image = self.snapshot
        return image if image and "ended" not in image and image.get("state") == self.state() else None


@dataclass(frozen=True)
class SavedFile:
    """One file or link of a saved tree."""

    mode: str
    object_id: str


@dataclass(frozen=True)
class _Listed:
    """One file or link of the sandbox."""

    # Changes with every write, rename and mode change.
    meta: str
    mode: str
    size: int


@dataclass(frozen=True)
class _Listing:
    """The sandbox's files at one moment."""

    digest: str
    files: dict[str, _Listed]
    dirs: set[str]
    # The files and folders that the sandbox's user may not read. Nothing below such a folder is in the listing.
    shut: frozenset[str]

    def shape(self) -> str:
        """Name the paths, modes and sizes; unlike the digest it survives a copy of the disk.

        Returns:
            The digest.
        """
        rows = [[path, item.mode, item.size] for path, item in sorted(self.files.items())]
        return hashlib.sha256(json.dumps([rows, sorted(self.dirs)]).encode()).hexdigest()


def _parents(path: str) -> Iterator[str]:
    """Yield a path's folders, the nearest one first.

    Args:
        path: A workspace path.

    Yields:
        Each parent folder's path.
    """
    while "/" in path:
        path = path.rpartition("/")[0]
        yield path


def _ancestors(paths: Iterable[str]) -> set[str]:
    """Collect every folder above some paths.

    Args:
        paths: Workspace paths.

    Returns:
        The folders.
    """
    found: set[str] = set()
    for path in paths:
        for parent in _parents(path):
            if parent in found:
                break
            found.add(parent)
    return found


def _under(path: str, roots: set[str]) -> bool:
    """Tell whether a path is one of some paths, or inside one of them.

    Args:
        path: A workspace path.
        roots: The paths.

    Returns:
        True when it is.
    """
    return bool(roots) and (path in roots or any(parent in roots for parent in _parents(path)))


def _workspace_path(raw: bytes) -> str:
    """Check a path that the sandbox gave.

    Args:
        raw: The path as ``find .`` printed it.

    Returns:
        The path, relative to the workspace.

    Raises:
        SaveError: When the path cannot be saved.
    """
    if len(raw) > _MAX_PATH_BYTES:
        raise SaveError(f"a path is longer than {_MAX_PATH_BYTES} bytes: {raw[:200]!r}.")
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SaveError(f"a file name is not UTF-8 text: {raw[:200]!r}. Rename the file.") from error
    parts = path.split("/")
    if parts[0] != "." or len(parts) - 1 > MAX_TREE_DEPTH or any(part in ("", ".", "..") for part in parts[1:]):
        raise SaveError(f"a path cannot be saved: {path[:200]!r}.")
    if any(is_git_part(part) for part in parts[1:]):
        raise SaveError(f"git keeps this name for itself: {path[:200]!r}. Rename the file.")
    return path[2:]


class _SaveSlots:
    """Limit the batches in memory, with at most one for each user, so no user can stop the saves of the others."""

    def __init__(self, count: int) -> None:
        """Start with every place free.

        Args:
            count: The places.
        """
        self._count = count
        self._users: set[str] = set()
        self._changed = threading.Condition()

    @contextmanager
    def hold(self, user: str, seconds: float) -> Generator[None]:
        """Hold a place.

        Args:
            user: Who saves.
            seconds: The longest wait for the place.

        Yields:
            Nothing, while the place is held.

        Raises:
            SaveError: When no place was free in time.
        """
        with self._changed:
            if not self._changed.wait_for(
                lambda: len(self._users) < self._count and user not in self._users, timeout=max(seconds, 0)
            ):
                raise SaveError("the server is busy with other saves.")
            self._users.add(user)
        try:
            yield
        finally:
            with self._changed:
                self._users.discard(user)
                self._changed.notify_all()


_SAVE_SLOTS = _SaveSlots(_READS_AT_ONCE)


class _TimedBox:
    """Give one read of a sandbox a total deadline, because the sandbox can be slow on purpose."""

    def __init__(self, env: SandboxEnvironment, user: str) -> None:
        """Start the clock.

        Args:
            env: The sandbox.
            user: The chat's owner.
        """
        self._env = env
        self._user = user
        self._ends = time.monotonic() + _SAVE_SECONDS
        self._slot_ends = self._ends

    def _left(self) -> float:
        """Return the time that the next call may take.

        Returns:
            The seconds, above zero.

        Raises:
            SaveError: When there is no time left.
        """
        left = min(self._ends, self._slot_ends) - time.monotonic()
        if left <= 0:
            raise SaveError(_SLOW_TEXT)
        return left

    @contextmanager
    def slot(self) -> Generator[None]:
        """Hold a place in memory for the calls inside, which get a shorter deadline.

        Yields:
            Nothing, while the place is held.
        """
        with _SAVE_SLOTS.hold(self._user, self._left()):
            self._slot_ends = time.monotonic() + _SLOT_SECONDS
            try:
                yield
            finally:
                self._slot_ends = self._ends

    @staticmethod
    async def _within(left: float, call: Awaitable[T]) -> T:
        """Wait for a call until the deadline.

        Args:
            left: The seconds.
            call: The call.

        Returns:
            Its result.

        Raises:
            SaveError: When the deadline came first.
        """
        task = asyncio.ensure_future(call)
        try:
            done, _ = await asyncio.wait({task}, timeout=left)
        finally:
            # Nothing waits for the end of the cancelled call, because a cleanup can hang too.
            task.cancel()
        if not done:
            raise SaveError(_SLOW_TEXT)
        return task.result()

    async def exec(self, command: str, *, timeout_sec: float) -> ExecResult:
        """Run a command.

        Args:
            command: The shell command.
            timeout_sec: The command's own limit.

        Returns:
            The result.
        """
        left = self._left()
        return await self._within(left, self._env.exec(command, timeout_sec=min(timeout_sec, left)))

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files.

        Args:
            files: Each path's text.
        """
        await self._within(self._left(), self._env.upload_files(files))

    async def download_file(self, path: str) -> str | None:
        """Read a text file.

        Args:
            path: The path.

        Returns:
            The text, or None when there is no such file.
        """
        return await self._within(self._left(), self._env.download_file(path))


_SLOW_TEXT = "the sandbox took too long to answer. Stop heavy background commands."


def _call(func: Callable[..., Any], *args: Any) -> Any:
    """Run a sandbox call that is safe to repeat, and repeat it after a short failure.

    Args:
        func: The coroutine function.
        *args: Its arguments.

    Returns:
        Its result.

    Raises:
        BoxLostError: When every try failed.
        WorkspaceError: When the time for the call is over; no try follows.
    """
    for tries_left in reversed(range(_CALL_TRIES)):
        try:
            return sync_bridge.run(func, *args)
        except WorkspaceError:
            raise
        except Exception as error:
            if not tries_left:
                raise BoxLostError(f"The sandbox stopped ({type(error).__name__}).") from error
            time.sleep(_CALL_WAIT_SECONDS)
    raise AssertionError("unreachable")


def upload_bytes(env: SandboxEnvironment | _TimedBox, path: str, data: bytes) -> None:
    """Write bytes to a sandbox file through base64 parts, because an upload takes only text.

    Args:
        env: The sandbox.
        path: The file, which needs no quotes in a shell.
        data: The bytes.

    Raises:
        BoxLostError: When the sandbox does not answer.
        WorkspaceError: When the sandbox cannot write the file.
    """
    # A part of whole 3-byte groups encodes with no padding, so the joined parts decode as one text.
    view = memoryview(data)
    for index, start in enumerate(range(0, max(len(view), 1), _UPLOAD_PART_BYTES)):
        part = base64.b64encode(view[start : start + _UPLOAD_PART_BYTES]).decode("ascii")
        _call(env.upload_files, {f"{path}.b64.{index:06d}": part})
    result = _call(partial(env.exec, f"cat {path}.b64.* | base64 -d > {path}", timeout_sec=_READ_SECONDS))
    _call(partial(env.exec, f"rm -f {path}.b64.*", timeout_sec=_READ_SECONDS))
    if not result.ok:
        raise WorkspaceError(f"The sandbox could not write a file: {result.stderr[-300:]}")


@contextmanager
def _read_out(box: _TimedBox, producer: str, limit: int) -> Generator[bytes]:
    """Run a command in the sandbox and read its standard output as bytes, which hold a place in memory until the exit.

    Args:
        box: The sandbox.
        producer: The shell command that writes the bytes.
        limit: The most bytes to accept, before and after the transfer's compression.

    Yields:
        The bytes.

    Raises:
        _MovedError: When the output is larger, or is not what the command writes.
    """
    out = f"{_STATE}/out"
    command = (
        f"rm -rf {out} && mkdir -p {out} && ( {producer}\n) | gzip -1 > {out}/raw || exit 1;"
        f' [ "$(wc -c < {out}/raw)" -le {limit} ] || {{ rm -rf {out}; exit {_TOO_LARGE_EXIT}; }};'
        f" split -b {_PART_BYTES} -a 4 {out}/raw {out}/part. || exit 1;"
        f' n=0; for p in {out}/part.*; do [ -f "$p" ] || continue;'
        f' base64 < "$p" > {out}/$n.b64 || exit 1; n=$((n+1)); done; rm -f {out}/raw {out}/part.*; echo "$n"'
    )
    result = _call(partial(box.exec, command, timeout_sec=_READ_SECONDS))
    count = result.stdout.strip()
    if not result.ok or not re.fullmatch(r"[0-9]{1,3}", count) or int(count) > limit // _PART_BYTES + 1:
        raise _MovedError
    with box.slot():
        unpack = zlib.decompressobj(wbits=31)
        data = bytearray()
        try:
            for index in range(int(count)):
                text = _call(partial(box.download_file, f"{out}/{index}.b64"))
                if text is None:
                    raise _MovedError
                data += unpack.decompress(base64.b64decode(text), limit + 1 - len(data))
                if len(data) > limit:
                    raise _MovedError
        except (binascii.Error, ValueError, zlib.error) as error:
            raise _MovedError from error
        if not unpack.eof:
            raise _MovedError
        yield bytes(data)


def _parse_listing(data: bytes, digest: str) -> _Listing:
    """Check a whole listing, so the code after it can trust its shape and its size.

    Args:
        data: The folders, an empty name, the unreadable paths, an empty name, and a row for each file.
        digest: The digest that the sandbox gave for them.

    Returns:
        The listing. The folders above each path are in it, so the row limit counts them too.

    Raises:
        SaveError: When a name cannot be saved, or there are too many of them.
        _MovedError: When the rows do not fit the digest, or are not one tree.
    """
    if data.count(b"\0") > _MAX_ROWS:
        raise SaveError(f"the sandbox holds more than {_MAX_ROWS} files and folders. Delete some of them.")
    if hashlib.sha256(data).hexdigest() != digest:
        raise _MovedError
    folders, _, rest = data.partition(b"\0\0")
    # With no unreadable path, the second empty name follows at once.
    closed, _, rows = (b"", b"", rest[1:]) if rest.startswith(b"\0") else rest.partition(b"\0\0")
    if b"." in closed.split(b"\0"):
        raise SaveError("the workspace folder itself cannot be read. Restore its permissions.")
    files: dict[str, _Listed] = {}
    for row in rows.split(b"\0"):
        if not row:
            continue
        fields = row.split(b"|", 4)
        if len(fields) != 5:
            raise _MovedError
        meta = row[: len(row) - len(fields[4])].decode("ascii", "replace")
        try:
            mode, size = int(fields[0], 16), int(fields[1])
        except ValueError as error:
            raise _MovedError from error
        kind = "symlink" if mode & 0o170000 == 0o120000 else "exec" if mode & 0o100 else "file"
        files[_workspace_path(fields[4])] = _Listed(meta, kind, max(size, 0))
    dirs = {_workspace_path(raw) for raw in folders.split(b"\0") if raw and raw != b"."}
    # A folder can also appear between the two parts of an honest listing. The next try sees it in both.
    if not dirs.isdisjoint(files) or any(
        parent and parent not in dirs for path in (*files, *dirs) for parent in (path.rpartition("/")[0],)
    ):
        raise _MovedError
    return _Listing(digest, files, dirs, frozenset(_workspace_path(raw) for raw in closed.split(b"\0") if raw))


def _list_box(box: _TimedBox, known: _Listing | None) -> tuple[_Listing, set[str]]:
    """List the workspace's files, and the commands that still run in the background.

    Args:
        box: The sandbox.
        known: The last listing; it comes back when nothing changed, so an unchanged workspace costs one call.

    Returns:
        The listing, and the ids of the commands with a live process.

    Raises:
        SaveError: When the files cannot be listed, or the sandbox holds too many of them.
        _MovedError: When the sandbox gave no valid list.
    """
    result = _call(partial(box.exec, _LIST_SCRIPT, timeout_sec=_READ_SECONDS))
    lines = result.stdout.splitlines()
    if not result.ok or not lines or (found := re.fullmatch(r"list ([0-9a-f]{64})", lines[0])) is None:
        reason = result.stdout.strip()[:300] or "the sandbox could not list them"
        raise SaveError(f"some files cannot be read: {reason}")
    alive = {line[4:] for line in lines[1:] if line.startswith("run ") and _COMMAND_ID.fullmatch(line[4:])}
    if known is not None and known.digest == found[1]:
        return known, alive
    with _read_out(box, f"cat {_STATE}/list", _LIST_BYTES) as data:
        return _parse_listing(data, found[1]), alive


def _batches(files: Mapping[str, int]) -> Iterator[list[str]]:
    """Split files into groups that fit in memory.

    Args:
        files: Each file's size.

    Yields:
        The paths of one group.
    """
    batch: list[str] = []
    total = 0
    for path, size in sorted(files.items()):
        if batch and (total + size > _BATCH_BYTES or len(batch) >= _BATCH_FILES):
            yield batch
            batch, total = [], 0
        batch.append(path)
        total += size
    if batch:
        yield batch


def _read_files(box: _TimedBox, files: Mapping[str, _Listed]) -> Generator[tuple[str, str, bytes]]:
    """Read files and links out of the sandbox.

    Args:
        box: The sandbox.
        files: What to read, by path.

    Yields:
        Each path, its mode, and its bytes; a link's bytes are its target.

    Raises:
        _MovedError: When a file is gone, or the sandbox sent something else.
    """
    for batch in _batches({path: item.size for path, item in files.items()}):
        upload_bytes(box, f"{_STATE}/want", b"".join(b"./" + path.encode() + b"\0" for path in batch))
        # An archive header, a long-name record and padding for each file.
        limit = sum(files[path].size + 2 * len(path.encode()) + 8192 for path in batch) + _GROWTH_BYTES
        wanted = set(batch)
        with _read_out(box, f"tar --no-recursion --null -T {_STATE}/want -cf - 2>/dev/null", limit) as data:
            try:
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
                    for member in tar:
                        path = member.name.removeprefix("./")
                        if path not in wanted:
                            raise _MovedError
                        wanted.remove(path)
                        if member.issym():
                            yield path, "symlink", member.linkname.encode("utf-8")
                            continue
                        # A hard link names an earlier file of this archive, and extractfile follows it.
                        source = tar.extractfile(member) if member.isreg() or member.islnk() else None
                        if source is None or member.size > MAX_SAVED_FILE_BYTES:
                            raise _MovedError
                        yield path, "exec" if member.mode & 0o100 else "file", source.read(MAX_SAVED_FILE_BYTES)
            except (tarfile.TarError, OSError, ValueError, KeyError, EOFError) as error:
                raise _MovedError from error
        if wanted:
            raise _MovedError


class WorkspaceStore:
    """Read and write the saved workspaces of one chat, for its owner only."""

    def __init__(self, engine: Any, objects: Any, username: str, conversation_id: str) -> None:
        """Bind the store.

        Args:
            engine: The SQLAlchemy engine.
            objects: The pack store.
            username: The chat's owner.
            conversation_id: The chat.
        """
        self._engine = engine
        self._objects = objects
        self._username = username
        self._conversation_id = conversation_id
        # Tree objects have their rows in the main database only.
        self._shards = ShardMap(engine)

    @property
    def owner(self) -> str:
        """Return the chat's owner."""
        return self._username

    def _row(self, session: Session, repository: str, ref: str, *, lock: bool = False) -> ChatWorkspaceModel | None:
        """Find the workspace of a repository and branch, when the user still owns the chat.

        Args:
            session: The open session.
            repository: ``owner/name``.
            ref: The selected branch.
            lock: Lock the row until the commit.

        Returns:
            The row, or None.
        """
        query = (
            select(ChatWorkspaceModel)
            .join(AgentConversationModel, AgentConversationModel.id == ChatWorkspaceModel.conversation_id)
            .where(
                AgentConversationModel.username == self._username,
                ChatWorkspaceModel.conversation_id == self._conversation_id,
                ChatWorkspaceModel.repository == repository,
                ChatWorkspaceModel.ref == ref,
            )
        )
        return session.scalar(query.with_for_update(of=ChatWorkspaceModel) if lock else query)

    @staticmethod
    def _saved(row: ChatWorkspaceModel, stopped: Iterable[tuple[str, str]] = ()) -> SavedWorkspace:
        """Copy a row out of its session.

        Args:
            row: The row.
            stopped: The commands of an earlier sandbox.

        Returns:
            The copy.
        """
        return SavedWorkspace(
            id=row.id,
            repository=row.repository,
            ref=row.ref,
            commit=row.commit,
            tree_id=row.tree_id,
            deleted=tuple(row.deleted),
            left_out=tuple(row.left_out),
            snapshot=row.snapshot,
            stopped=tuple(stopped),
        )

    def load(self, repository: str, ref: str) -> SavedWorkspace | None:
        """Read the saved state of a repository and branch.

        Args:
            repository: ``owner/name``.
            ref: The selected branch.

        Returns:
            The state, or None when the chat has none.
        """
        with Session(self._engine) as session:
            row = self._row(session, repository, ref)
            return None if row is None else self._saved(row)

    def claim(self, choice: RepoChoice, box_id: str) -> SavedWorkspace:
        """Make a new sandbox the only one that may save, and read what it must hold.

        A workspace with no saved change moves to the branch's newest commit.
        One with changes stays at its commit, so an edit never meets other code.

        Args:
            choice: The selected repository.
            box_id: The new sandbox.

        Returns:
            The saved state.

        Raises:
            WorkspaceError: When there is no commit to open.
            SupersededError: When the chat is gone, or another account owns it now.
        """
        for _ in range(2):
            with Session(self._engine) as session:
                # The lock waits for a delete or a transfer of the chat, so no workspace appears behind it. The
                # chat comes before the workspace, as in tree_purge.
                owned = (
                    select(AgentConversationModel.id)
                    .where(
                        AgentConversationModel.id == self._conversation_id,
                        AgentConversationModel.username == self._username,
                    )
                    .with_for_update(read=True, key_share=True)
                )
                if session.scalar(owned) is None:
                    raise SupersededError("This chat was deleted.")
                row = self._row(session, choice.repository, choice.ref, lock=True)
                fresh = row is None
                if row is None:
                    if choice.repository and not choice.commit:
                        raise WorkspaceError(choice.problem)
                    row = ChatWorkspaceModel(
                        id=str(uuid4()),
                        conversation_id=self._conversation_id,
                        repository=choice.repository,
                        ref=choice.ref,
                        commit=choice.commit,
                        deleted=[],
                        left_out=[],
                        commands=[],
                    )
                    session.add(row)
                elif choice.commit and row.tree_id is None and not row.deleted and not row.left_out:
                    row.commit = choice.commit
                self._end_useless_image(row)
                row.box_id = box_id
                saved = self._saved(row, [(item.get("state", ""), item["command"]) for item in row.commands])
                try:
                    session.commit()
                except IntegrityError:  # another backend task made the row just now
                    continue
                return replace(saved, fresh=fresh)
        raise SupersededError("Another sandbox of this chat opened.")

    @classmethod
    def _end_useless_image(cls, row: ChatWorkspaceModel) -> None:
        """Record when a return can no longer use the row's image, in the transaction that causes it.

        The charge ends at this time, also when the process stops before it deletes the image.

        Args:
            row: The locked row, with its new files or commit.
        """
        if row.snapshot and "ended" not in row.snapshot and cls._saved(row).image is None:
            row.snapshot = {**row.snapshot, "ended": datetime.now(UTC).isoformat()}

    def _held(self, session: Session, workspace_id: str, box_id: str) -> ChatWorkspaceModel:
        """Lock a workspace that this sandbox may write.

        Args:
            session: The open session.
            workspace_id: The workspace.
            box_id: The sandbox.

        Returns:
            The locked row.

        Raises:
            SupersededError: When a newer sandbox has it, or it is gone.
        """
        row = session.scalar(select(ChatWorkspaceModel).where(ChatWorkspaceModel.id == workspace_id).with_for_update())
        if row is None or row.box_id != box_id:
            raise SupersededError("Another sandbox of this chat opened, or the chat was deleted.")
        return row

    def set_commands(self, workspace_id: str, box_id: str, commands: list[dict[str, str]]) -> None:
        """Record the commands that run now, before they start.

        Args:
            workspace_id: The workspace.
            box_id: The sandbox.
            commands: Each command's id and text.

        Raises:
            SupersededError: When this sandbox may not write any more.
        """
        with Session(self._engine) as session:
            self._held(session, workspace_id, box_id).commands = make_storable(commands)
            session.commit()

    def set_snapshot(self, workspace_id: str, box_id: str, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
        """Record or forget the provider's image of the workspace.

        Args:
            workspace_id: The workspace.
            box_id: The sandbox.
            snapshot: The image, or None.

        Returns:
            The image that the row named before.

        Raises:
            SupersededError: When this sandbox may not write any more.
        """
        with Session(self._engine) as session:
            row = self._held(session, workspace_id, box_id)
            old, row.snapshot = row.snapshot, snapshot
            session.commit()
            return old

    def forget_image(self, workspace_id: str, snapshot_id: str) -> None:
        """Forget an image that is deleted and paid.

        Args:
            workspace_id: The workspace.
            snapshot_id: The image.
        """
        forget_image(self._engine, workspace_id, snapshot_id)

    def save(
        self,
        saved: SavedWorkspace,
        box_id: str,
        write: Callable[[TreeStore], tuple[SavedWorkspace, set[str]]],
        commands: Callable[[], list[dict[str, str]]],
    ) -> SavedWorkspace:
        """Store the objects of a new state, then make the workspace point at them.

        Args:
            saved: The state now.
            box_id: The sandbox.
            write: Puts the new objects, and returns the new state and every object id that it uses.
            commands: Returns the commands that still run.

        Returns:
            The new state.

        Raises:
            SupersededError: When this sandbox may not write any more.
        """
        log = StepLogStore(self._engine, self._objects, f"chat-{uuid4().hex}", shards=self._shards)
        try:
            state, keep = write(TreeStore(log))
        except BaseException:
            with suppress(Exception):
                log.close()
            raise
        # The close writes the objects, so a row never names one that is not stored.
        log.close()
        with Session(self._engine) as session:
            row = self._held(session, saved.id, box_id)
            row.tree_id, row.deleted, row.left_out = state.tree_id, list(state.deleted), list(state.left_out)
            row.commands = make_storable(commands())
            row.updated_at = datetime.now(UTC)
            self._end_useless_image(row)
            state = replace(state, snapshot=row.snapshot)
            drop_unused_objects(session, saved.id, keep)
            session.commit()
        return state

    def sizes(self, workspace_id: str, object_ids: Iterable[str]) -> dict[str, int]:
        """Read the sizes of saved files, without the files.

        Args:
            workspace_id: The workspace.
            object_ids: The files' object ids.

        Returns:
            Each found file's size in bytes.
        """
        header = len(encode_blob(b""))
        return {object_id: row[3] - header for object_id, row in self._locate(workspace_id, set(object_ids)).items()}

    def _locate(self, workspace_id: str, object_ids: set[str]) -> dict[str, tuple[str, int, int, int]]:
        """Find where objects are stored.

        Args:
            workspace_id: The workspace, which owns them.
            object_ids: The objects.

        Returns:
            Each found object's pack, offset, length and size.
        """
        found: dict[str, tuple[str, int, int, int]] = {}
        wanted = sorted(object_ids)
        table = TreeObjectModel
        with Session(self._engine) as session:
            for start in range(0, len(wanted), 5000):
                rows = session.execute(
                    select(table.object_id, table.pack_key, table.pack_offset, table.pack_length, table.byte_size)
                    .where(table.username == chat_owner(workspace_id))
                    .where(table.object_id.in_(wanted[start : start + 5000]))
                )
                found |= {row[0]: (row[1], row[2], row[3], row[4]) for row in rows}
        return found

    def objects(self, workspace_id: str, object_ids: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        """Read stored objects with few requests: neighbors in a pack come in one read.

        Args:
            workspace_id: The workspace.
            object_ids: The objects.

        Yields:
            Each object's id and stored bytes, in the packs' order.

        Raises:
            WorkspaceError: When an object is missing or damaged.
        """
        left = set(object_ids)
        for _ in range(_SAVE_TRIES):
            if not left:
                return
            rows = sorted((*row[:3], object_id) for object_id, row in self._locate(workspace_id, left).items())
            index = 0
            while index < len(rows):
                pack, start, length, _ = rows[index]
                end, last = start + length, index + 1
                while (
                    last < len(rows)
                    and rows[last][0] == pack
                    and rows[last][1] - end <= _PACK_GAP_BYTES
                    and rows[last][1] + rows[last][2] - start <= _PACK_READ_BYTES
                ):
                    end = max(end, rows[last][1] + rows[last][2])
                    last += 1
                try:
                    data = self._objects.get(pack, start, end - start)
                except KeyError:  # the compactor moved the objects to a new pack
                    index = last
                    continue
                for _, offset, size, object_id in rows[index:last]:
                    stored = data[offset - start : offset - start + size]
                    if object_id_of(stored) != object_id:
                        raise WorkspaceError("A saved file is damaged.")
                    left.discard(object_id)
                    yield object_id, stored
                index = last
        if left:
            raise WorkspaceError("A saved file is missing.")

    def tree(self, saved: SavedWorkspace) -> tuple[dict[str, SavedFile], dict[str, str]]:
        """Read a saved tree's names, level by level.

        Args:
            saved: The workspace.

        Returns:
            Its files by path, and the object id of each folder; the root is ``""``.
        """
        files: dict[str, SavedFile] = {}
        dirs: dict[str, str] = {}
        level = {"": saved.tree_id} if saved.tree_id is not None else {}
        while level:
            dirs |= level
            trees = {
                object_id: decode_tree(stored) for object_id, stored in self.objects(saved.id, set(level.values()))
            }
            below: dict[str, str] = {}
            for folder, tree_id in level.items():
                for entry in trees[tree_id]:
                    path = f"{folder}/{entry.name}" if folder else entry.name
                    if entry.mode == "tree":
                        below[path] = entry.object_id
                    else:
                        files[path] = SavedFile(entry.mode, entry.object_id)
            level = below
        return files, dirs


def end_image(engine: Any, workspace_id: str, snapshot_id: str, now: datetime) -> bool:
    """Record the end of an image before its delete, so no new sandbox starts from it.

    Args:
        engine: The SQLAlchemy engine.
        workspace_id: The workspace.
        snapshot_id: The image.
        now: The end, unless the workspace recorded an earlier one.

    Returns:
        Whether the workspace still names the image.
    """
    with Session(engine) as session:
        row = session.scalar(select(ChatWorkspaceModel).where(ChatWorkspaceModel.id == workspace_id).with_for_update())
        if row is None or not row.snapshot or row.snapshot["id"] != snapshot_id:
            return False
        row.snapshot = {"ended": now.isoformat(), **row.snapshot}
        session.commit()
        return True


def forget_image(engine: Any, workspace_id: str, snapshot_id: str) -> None:
    """Remove an image from its workspace, when the workspace still names it.

    Args:
        engine: The SQLAlchemy engine.
        workspace_id: The workspace.
        snapshot_id: The image.
    """
    with Session(engine) as session:
        row = session.scalar(select(ChatWorkspaceModel).where(ChatWorkspaceModel.id == workspace_id).with_for_update())
        if row is not None and row.snapshot and row.snapshot["id"] == snapshot_id:
            row.snapshot = None
            session.commit()


class SnapshotKeeper(Protocol):
    """Make and delete the provider's images of closed sandboxes."""

    def take(self, env: SandboxEnvironment, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Stop a sandbox and keep an image of it; raise when that failed.

        Args:
            env: The running sandbox.
            stopped: Hears that the provider stopped the sandbox, directly after it did.
        """
        ...

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete an image; a failure is logged and not raised.

        Args:
            snapshot: What :meth:`take` returned; ``ended`` is the time when it became useless, if it did before now.

        Returns:
            Whether the image is gone and nobody pays for it any more.
        """
        ...

    def take_cents(self) -> int:
        """Take the whole cents that the user paid for deleted images since the last call."""
        ...


def read_receipt(env: SandboxEnvironment) -> None:
    """Read the provider's last count of a sandbox that its image stopped; a failure is only logged.

    The delete of an image also deletes the sandbox that made it, and the count goes with it. So this comes before any
    other work can learn the name of the image. The stop runs once, so the runner's own stop later waits for nothing.

    Args:
        env: The sandbox.
    """
    try:
        sync_bridge.run(env.stop)
    except Exception as error:
        logger.warning("The last transfer count of a chat sandbox was not read: %s", type(error).__name__)


class VercelSnapshots:
    """Keep the images as Vercel Sandbox snapshots."""

    def take(self, env: SandboxEnvironment, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Stop a sandbox and keep a snapshot of its disk.

        Args:
            env: The running sandbox.
            stopped: Hears that the provider stopped the sandbox, directly after it did.

        Returns:
            The snapshot's id, the name of the box that made it, and its stored bytes.

        Raises:
            WorkspaceError: When the sandbox is not a Vercel sandbox.
        """
        if not isinstance(env, VercelEnvironment):
            raise WorkspaceError("This sandbox provider keeps no image.")
        # The provider adds one day after the deadline.
        deadline = datetime.now(UTC) + timedelta(days=SNAPSHOT_DAYS - 1)
        try:
            built = sync_bridge.run(partial(env.snapshot, run_deadline=deadline))
        except Exception:
            # The provider can make the image and lose the answer, and then nobody would know the image.
            with suppress(Exception):
                if left := self.find(env.name):
                    # Only for an image that exists, because that sandbox is stopped. The caller ends any other one, and
                    # tries again when the provider refuses.
                    stopped()
                    read_receipt(env)
                    self.drop(left)
            raise
        stopped()
        return {"id": built.snapshot_id, "builder": built.builder_name, "size": built.size_bytes}

    def find(self, builder: str) -> dict[str, Any] | None:
        """Find the snapshot that a box left.

        Args:
            builder: The provider's name of the box.

        Returns:
            The snapshot, or None when the provider has none.
        """
        found = sync_bridge.run(VercelEnvironment.find_snapshot, builder)
        return None if found is None else {"id": found.snapshot_id, "builder": found.builder_name}

    def drop(self, snapshot: Mapping[str, Any]) -> bool:
        """Delete a snapshot and the stopped box that made it.

        Args:
            snapshot: What :meth:`take` returned.

        Returns:
            Whether the provider has no such snapshot any more; nobody pays for these images.
        """
        try:
            sync_bridge.run(
                VercelEnvironment.delete_snapshot, BuiltSnapshot(str(snapshot["id"]), str(snapshot["builder"]))
            )
        except Exception as error:
            if getattr(sandbox_api_error(error), "status_code", None) in (404, 410):
                return True
            logger.warning("Could not delete a chat sandbox snapshot: %s", type(error).__name__)
            return False
        return True

    def take_cents(self) -> int:
        """Return 0, because nobody pays for these images."""
        return 0


def drop_snapshots(
    snapshots: Sequence[Mapping[str, Any]],
    keeper: SnapshotKeeper | None = None,
    forget: Callable[[str], None] | None = None,
) -> threading.Thread | None:
    """Delete images in the background, so no step of the user waits for the provider or the wallet.

    Args:
        snapshots: The images.
        keeper: Deletes them; Vercel by default.
        forget: Gets the id of each image that nobody pays for any more.

    Returns:
        The started thread, or None when there are no images or the thread did not start. Then this call tries the
        delete itself, because the usage job never sees an image with no hold: one of a deleted account or of unknown
        size. The provider call still needs the sandbox bridge thread. If that cannot start either, the error is
        logged and the image stays until it expires.
    """
    if not snapshots:
        return None
    drop = (keeper or VercelSnapshots()).drop

    def run() -> None:
        """Delete each image; the usage job ends a charge that fails here."""
        for snapshot in snapshots:
            try:
                if drop(snapshot) and forget is not None:
                    forget(str(snapshot["id"]))
            except Exception as error:
                logger.warning("An old image was not deleted: %s", type(error).__name__)

    thread = threading.Thread(target=run, name="chat-snapshot-delete", daemon=True)
    return thread if start_thread(thread, or_run=True) else None


@dataclass
class _Known:
    """What the saved state says about the files in the sandbox."""

    listing: _Listing | None = None
    # The commit's files that nobody changed, with the listing's meta.
    base: dict[str, str] = field(default_factory=dict)
    base_dirs: set[str] = field(default_factory=set)
    # The saved files as the sandbox showed them, but with the size that is really stored.
    files: dict[str, tuple[_Listed, SavedFile]] = field(default_factory=dict)
    # Every stored object of the last save.
    objects: set[str] = field(default_factory=set)


class DurableCopy:
    """Link one open sandbox to its saved workspace."""

    def __init__(self, store: WorkspaceStore, choice: RepoChoice, box_id: str, snapshots: SnapshotKeeper) -> None:
        """Take over the workspace for a new sandbox, which :meth:`attach` gives.

        Args:
            store: The chat's store.
            choice: The selected repository.
            box_id: The sandbox's id.
            snapshots: Makes and deletes the images.
        """
        self.box_id = box_id
        self.saved = store.claim(choice, box_id)
        self._snapshots = snapshots
        self._store = store
        self._box: SandboxEnvironment | None = None
        self._lock = threading.RLock()
        self._known = _Known()
        self._commands: dict[str, str] = {}
        self._running: set[str] = set()
        # Commands that ended, but whose file changes no save holds yet.
        self._ended: set[str] = set()
        self._alive: set[str] = set()
        # The paths that the last save could not read, and the ones that the agent knows about.
        self.skipped: tuple[str, ...] = ()
        self._told: tuple[str, ...] = ()
        self._note = ""
        # The reason why the last save failed, until one works.
        self.failure = ""
        self._deletion: threading.Thread | None = None

    @property
    def background(self) -> bool:
        """Tell whether a finished command left a process that still ran at the last save."""
        return bool(self._alive)

    def attach(self, env: SandboxEnvironment) -> None:
        """Set the running sandbox to read and write.

        Args:
            env: The sandbox.
        """
        self._box = env

    @property
    def _env(self) -> SandboxEnvironment:
        """Return the sandbox.

        Returns:
            The sandbox of the last :meth:`attach`.

        Raises:
            BoxLostError: When there is none.
        """
        if self._box is None:
            raise BoxLostError("The sandbox did not start.")
        return self._box

    def check(self) -> None:
        """Ask the sandbox for a sign of life.

        Raises:
            BoxLostError: When it does not answer.
        """
        _call(partial(self._env.exec, "true", timeout_sec=_READ_SECONDS))

    def matches(self, choice: RepoChoice) -> bool:
        """Tell whether this is the copy of the selected repository and branch.

        Args:
            choice: The selection.

        Returns:
            True when it is.
        """
        return (self.saved.repository, self.saved.ref) == (choice.repository, choice.ref)

    def restore(self) -> None:
        """Put the saved difference over the commit's files, which the caller unpacked.

        Raises:
            WorkspaceError: When the sandbox does not hold exactly the saved files afterwards.
        """
        files, dirs = self._store.tree(self.saved)
        if self.saved.deleted:
            upload_bytes(
                self._env, f"{_STATE}/gone", b"".join(b"./" + path.encode() + b"\0" for path in self.saved.deleted)
            )
            self._run(f"xargs -0 rm -rf -- < {_STATE}/gone")
        self._write_saved(files, dirs)
        self._adopt(files, dirs)
        if self.saved.left_out:
            folders = ", ".join(self.saved.left_out[:20])
            self._note += (
                f"Note: these ignored folders are too large to save, so they are not here now: {folders}. "
                "Install or build them again when you need them.\n\n"
            )

    def shape(self) -> str:
        """Name the sandbox's files, for :meth:`resume`.

        Returns:
            The hash of the last listing.

        Raises:
            WorkspaceError: When the sandbox holds files that no save could read, or none at all.
        """
        listing = self._known.listing
        if listing is None or listing.shut:
            raise WorkspaceError("The sandbox does not hold exactly the saved files.")
        return listing.shape()

    def resume(self, shape: str | None = None) -> None:
        """Take over the files of a sandbox that started from the image of this state.

        Args:
            shape: What :meth:`shape` returned for the image; None reads it from the saved state.

        Raises:
            WorkspaceError: When the files are not the ones that the image was made of.
        """
        self._adopt(*self._store.tree(self.saved))
        listing = self._known.listing
        if listing is None or listing.shape() != (shape or (self.saved.snapshot or {}).get("shape")):
            raise WorkspaceError("The image does not hold the saved files.")

    def _run(self, command: str) -> None:
        """Run a command that must work.

        Args:
            command: The shell command.

        Raises:
            WorkspaceError: When it failed.
        """
        result = _call(partial(self._env.exec, command, timeout_sec=_READ_SECONDS))
        if not result.ok:
            raise WorkspaceError(f"The sandbox could not take the saved files: {result.stderr[-300:]}")

    def _write_saved(self, files: Mapping[str, SavedFile], dirs: Collection[str]) -> None:
        """Unpack the saved files into the sandbox, in archives that fit in memory.

        Args:
            files: The files by path.
            dirs: The folders, which can be empty.
        """
        paths: dict[str, list[str]] = {}
        for path, item in files.items():
            paths.setdefault(item.object_id, []).append(path)
        buffer = io.BytesIO()
        tar = tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1)  # noqa: SIM115
        held = 0

        def add(path: str, kind: bytes, mode: int, data: bytes = b"", link: str = "") -> None:
            """Add one member.

            Args:
                path: The workspace path.
                kind: The tar member type.
                mode: The file mode.
                data: The file's bytes.
                link: The link's target.
            """
            info = tarfile.TarInfo(f"./{path}")
            info.type, info.mode, info.size, info.linkname = kind, mode, len(data), link
            tar.addfile(info, io.BytesIO(data) if data else None)

        def send() -> None:
            """Unpack the archive so far in the sandbox."""
            tar.close()
            upload_bytes(self._env, f"{_STATE}/saved.tgz", buffer.getvalue())
            self._run(f"tar -xzf {_STATE}/saved.tgz --no-same-owner && rm -f {_STATE}/saved.tgz")

        for path in sorted(set(dirs) - {""}):
            add(path, tarfile.DIRTYPE, 0o755)
        header = len(encode_blob(b""))
        for object_id, stored in self._store.objects(self.saved.id, paths):
            data = stored[header:]
            for path in paths[object_id]:
                if files[path].mode == "symlink":
                    add(path, tarfile.SYMTYPE, 0o777, link=data.decode("utf-8"))
                else:
                    add(path, tarfile.REGTYPE, 0o755 if files[path].mode == "exec" else 0o644, data)
                held += len(data) + 512
                if held > _BATCH_BYTES:
                    send()
                    buffer, held = io.BytesIO(), 0
                    tar = tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1)  # noqa: SIM115
        if files or dirs:
            send()

    def _adopt(self, files: Mapping[str, SavedFile], dirs: Mapping[str, str]) -> None:
        """Learn which files in the sandbox are the commit's and which are the saved ones.

        Args:
            files: The saved files.
            dirs: The saved folders with their object ids.

        Raises:
            WorkspaceError: When a saved file is not there.
        """
        try:
            listing, _ = _list_box(_TimedBox(self._env, self._store.owner), None)
        except _MovedError as error:
            raise WorkspaceError("The new sandbox could not list its files.") from error
        for path, item in files.items():
            if (there := listing.files.get(path)) is None or there.mode != item.mode:
                raise WorkspaceError("A saved file did not reach the new sandbox.")
        # The new sandbox's own word about a size is not enough for the limits.
        sizes = self._store.sizes(self.saved.id, {item.object_id for item in files.values()})
        left_out = set(self.saved.left_out)
        base = {
            path: item.meta for path, item in listing.files.items() if path not in files and not _under(path, left_out)
        }
        self._known = _Known(
            listing=listing,
            base=base,
            base_dirs=_ancestors([*base, *self.saved.deleted]),
            files={
                path: (replace(listing.files[path], size=sizes[item.object_id]), item) for path, item in files.items()
            },
            objects={*dirs.values(), *(item.object_id for item in files.values())},
        )

    def begin(self, command: str) -> str:
        """Record a command before it starts, so its loss is never silent.

        Args:
            command: The agent's command.

        Returns:
            The command's id, for :func:`tag_command`.

        Raises:
            SupersededError: When a newer sandbox took over.
        """
        with self._lock:
            command_id = uuid4().hex
            self._commands[command_id] = command[:_COMMAND_CHARS]
            self._running.add(command_id)
            try:
                self._store.set_commands(self.saved.id, self.box_id, self._open_commands())
            except BaseException:
                self._running.discard(command_id)
                raise
            if self.saved.stopped:
                self._note += stopped_note(self.saved.stopped)
                self.saved = replace(self.saved, stopped=())
            return command_id

    def forget(self, command_id: str) -> None:
        """Drop a command whose sandbox is lost, because its result already says so.

        Args:
            command_id: What :meth:`begin` returned.
        """
        with self._lock:
            self._running.discard(command_id)
            self._ended.discard(command_id)
            with suppress(Exception):
                self._store.set_commands(self.saved.id, self.box_id, self._open_commands())

    def tell_gaps(self, paths: Collection[str]) -> None:
        """Say which paths of the commit the sandbox does not hold as they are.

        Args:
            paths: The paths.
        """
        if paths:
            self._note += (
                f"Note: the copy in {REPO_FOLDER}/ is not complete. GitHub's archive leaves out these paths or gives "
                f"them with other content: {_named(paths)}. Do not create, change or delete them, because a pull "
                "request cannot hold that.\n\n"
            )

    def take_note(self) -> str:
        """Take the text to put before the next command's result.

        Returns:
            The text, or an empty string.
        """
        with self._lock:
            note, self._note = self._note, ""
            return note

    def _open_commands(self) -> list[dict[str, str]]:
        """List the commands that a loss of the sandbox would touch, and forget the others.

        Returns:
            Each command's id and text, and its state when its end is known.
        """
        open_ids = self._running | self._alive
        self._commands = {key: text for key, text in self._commands.items() if key in open_ids}
        rows = []
        for key, text in self._commands.items():
            state = _UNSAVED if key in self._ended else "" if key in self._running else _BACKGROUND
            rows.append({"id": key, "command": text} | ({"state": state} if state else {}))
        return rows

    def take_skipped(self) -> str:
        """Take the text about files that no save can read, when they are other ones than the last time.

        Returns:
            The text, or an empty string.
        """
        with self._lock:
            told, self._told = self._told, self.skipped
            return skipped_text(self.skipped) if self.skipped and self.skipped != told else ""

    def save(self, done: str | None = None, *, complete: bool = True) -> None:
        """Save every change since the last save.

        Args:
            done: The command that just ended.
            complete: Whether no other copy of this sandbox failed to save. Without it the ended commands stay unsaved.

        Raises:
            BoxLostError: When the sandbox does not answer.
            SaveError: When the files cannot be saved; the next save tries again.
            SupersededError: When a newer sandbox took over.
        """
        with self._lock:
            if done is not None:
                self._ended.add(done)
            commands, running = self._commands, self._running
            ended = self._ended
            # The row forgets these commands in the same transaction that stores their file changes.
            self._running, self._ended = running - ended, set()
            try:
                self._save()
                if complete:
                    ended = set()
                self.failure = ""
            except SaveError as error:
                self.failure = str(error)
                raise
            except WorkspaceError:
                raise
            except Exception as error:
                # A database error carries the row's values: command text and paths of the user.
                logger.warning("Could not save a chat workspace: %s", type(error).__name__)
                self.failure = f"the storage did not answer ({type(error).__name__})."
                raise SaveError(self.failure) from error
            finally:
                if ended:
                    self._commands, self._running, self._ended = commands, running, ended
                    # A new sandbox must not call these commands unfinished.
                    with suppress(Exception):
                        self._store.set_commands(self.saved.id, self.box_id, self._open_commands())
            self._drop_useless_image()

    def _save(self) -> None:
        """Save once, and again when the files move during the read.

        Raises:
            SaveError: When the files never stay still.
        """
        box = _TimedBox(self._env, self._store.owner)
        for _ in range(_SAVE_TRIES):
            try:
                listing, alive = _list_box(box, self._known.listing)
                self._alive = alive & set(self._commands)
                if listing is self._known.listing:
                    self._store.set_commands(self.saved.id, self.box_id, self._open_commands())
                else:
                    self._save_listing(box, listing)
                self.skipped = tuple(sorted(listing.shut))
                return
            except _MovedError:
                continue
        raise SaveError("the files changed all the time during the save. Stop the background commands.")

    def _save_listing(self, box: _TimedBox, listing: _Listing) -> None:
        """Save the difference between the commit and a listing.

        Args:
            box: The sandbox.
            listing: The sandbox's files now.

        Raises:
            SaveError: When the difference is above a limit.
        """
        known = self._known
        # What cannot be read stays as the last save knew it. It is not a delete and not a new version.
        shut = set(listing.shut)
        base = {
            path: meta
            for path, meta in known.base.items()
            if _under(path, shut) or ((item := listing.files.get(path)) is not None and item.meta == meta)
        }
        base_dirs = {path for path in known.base_dirs if path in listing.dirs or _under(path, shut)}
        # A changed file of the commit counts as removed and added, so it is never taken for a new ignored file.
        removed = {*self.saved.deleted, *(known.base.keys() - base.keys()), *(known.base_dirs - base_dirs)}
        deleted = {path for path in removed if not any(parent in removed for parent in _parents(path))}
        reused = {
            path: old
            for path, old in known.files.items()
            if _under(path, shut) or ((item := listing.files.get(path)) is not None and item.meta == old[0].meta)
        }
        changed = {path: item for path, item in listing.files.items() if path not in base and not _under(path, shut)}
        # The limits are for the whole saved state, so the files that this save does not read count too.
        changed |= {path: item for path, (item, _) in reused.items()}
        dirs = {path for path in listing.dirs - base_dirs if not _under(path, shut)}
        dirs |= {path for path in _ancestors(reused) if _under(path, shut)}
        left_out: set[str] = set()
        if _too_large(changed, dirs):
            left_out = self._ignored_roots(box, changed, dirs, listing, base, deleted)
            changed = {path: item for path, item in changed.items() if not _under(path, left_out)}
            dirs = {path for path in dirs if not _under(path, left_out)}
            if _too_large(changed, dirs):
                raise SaveError(self._limit_text())
        files = {path: old for path, old in reused.items() if path in changed}
        to_read = {path: item for path, item in changed.items() if path not in files}
        keep: set[str] = set()

        def write(trees: TreeStore) -> tuple[SavedWorkspace, set[str]]:
            """Store the changed files and the tree above them.

            Args:
                trees: The store.

            Returns:
                The new state and its objects.
            """
            total = sum(item.size for item, _ in files.values())
            # The close frees the place in memory at once when the loop raises.
            with closing(_read_files(box, to_read)) as found:
                for path, mode, data in found:
                    total += len(data)
                    if total > MAX_SAVED_BYTES + _GROWTH_BYTES:
                        raise SaveError(self._limit_text())
                    stored = SavedFile(mode, trees.put_blob(self.saved.id, data))
                    files[path] = (replace(to_read[path], size=len(data)), stored)
            tree_id = _put_tree(
                trees, self.saved.id, {path: item for path, (_, item) in files.items()}, dirs, known.objects, keep
            )
            state = SavedWorkspace(
                id=self.saved.id,
                repository=self.saved.repository,
                ref=self.saved.ref,
                commit=self.saved.commit,
                tree_id=tree_id,
                deleted=tuple(sorted(deleted)),
                left_out=tuple(sorted(left_out)),
                snapshot=self.saved.snapshot,
                stopped=self.saved.stopped,
            )
            return state, keep

        self.saved = self._store.save(self.saved, self.box_id, write, self._open_commands)
        self._known = _Known(listing=listing, base=base, base_dirs=base_dirs, files=files, objects=keep)

    def _limit_text(self) -> str:
        """Say why the files are not saved.

        Returns:
            The limits and the repair.
        """
        hint = "Remove large files"
        # Without a repository no .gitignore counts, so that repair would not work.
        hint += ", or keep them in a folder that .gitignore names." if self.saved.repository else "."
        return f"{_LIMIT_TEXT} {hint}"

    def _ignored_roots(
        self,
        box: _TimedBox,
        changed: Mapping[str, _Listed],
        dirs: Collection[str],
        listing: _Listing,
        base: Collection[str],
        deleted: set[str],
    ) -> set[str]:
        """Find the ignored folders to leave out when the difference is too large.

        Args:
            box: The sandbox.
            changed: The files to save, also the ones that cannot be read now.
            dirs: The folders to save.
            listing: Everything in the sandbox.
            base: The commit's files that nobody changed.
            deleted: The commit's files that changed or are gone.

        Returns:
            The highest folders and files that hold only new, ignored files and folders.

        Raises:
            _MovedError: When git names more files than it was asked about.
        """
        if not self.saved.repository:
            return set()
        prefix = f"{REPO_FOLDER}/"
        empty = listing.dirs - _ancestors([*listing.files, *listing.dirs])
        # A folder with something in it goes or stays with its content.
        new = [
            path
            for path in (*changed, *dirs)
            if path.startswith(prefix) and not _under(path, deleted) and (path in changed or path in empty)
        ]
        upload_bytes(box, f"{_STATE}/new", b"".join(b"./" + p.removeprefix(prefix).encode() + b"\0" for p in new))
        git = f"git --git-dir=$S/git --work-tree=$S/../{REPO_FOLDER}"
        # Git exits with 1 when it ignores none of them. The repository has no history here, so git gets an empty one.
        asked = (
            f'S="$PWD/{_STATE}"; rm -rf $S/git; git init -q --bare $S/git && cd {REPO_FOLDER}'
            f" && {git} check-ignore -z --stdin --no-index < $S/new"
        )
        with _read_out(box, asked, _LIST_BYTES) as found:
            if found.count(b"\0") > len(new):
                raise _MovedError
            names = {name.decode("utf-8", "replace").removeprefix("./") for name in found.split(b"\0") if name}
        ignored = {path for path in new if path.removeprefix(prefix) in names}
        stays = [path for path in {*listing.files, *changed, *base, *empty} if path not in ignored]
        kept = {*stays, *_ancestors(stays), REPO_FOLDER}
        roots: set[str] = set()
        for path in ignored:
            folders = [path, *_parents(path)]
            roots.add(next(folder for folder in reversed(folders) if folder not in kept))
        return roots

    def close(
        self,
        copied: Iterable[str],
        extras: Mapping[str, Any] | None = None,
        stopped: Callable[[], None] = lambda: None,
    ) -> None:
        """Keep an image of the saved sandbox, stop it, and delete the image that this one replaces.

        Args:
            copied: The chat's attached files that the sandbox holds.
            extras: The state and shape of the added repositories' copies, by workspace id.
            stopped: Hears that the provider stopped the sandbox, directly after it did.

        Raises:
            WorkspaceError: When the sandbox holds files that no save could read, or none at all.
            Exception: The provider kept no image; the caller must stop the sandbox.
        """
        with self._lock:
            shape = self.shape()
            image = self._snapshots.take(self._env, stopped)
            read_receipt(self._env)
            entry = {**image, "state": self.saved.state(), "shape": shape, "files": sorted(copied)}
            if extras:
                entry["extras"] = dict(extras)
            try:
                old = self._store.set_snapshot(self.saved.id, self.box_id, entry)
            except Exception:
                # The chat is gone or has a newer sandbox, so nothing would ever name this image.
                self._snapshots.drop(image)
                return
        if old:
            self._snapshots.drop(old)

    def forget_snapshot(self) -> None:
        """Delete an image that did not open."""
        old = self._store.set_snapshot(self.saved.id, self.box_id, None)
        self.saved = replace(self.saved, snapshot=None)
        if old:
            drop_snapshots([old], self._snapshots)

    def _drop_useless_image(self) -> None:
        """Start the delete of the last sandbox's image when no return can use it.

        The save recorded the end of its charge, so the usage job can finish a delete that fails or never runs.
        """
        with self._lock:
            image = self.saved.snapshot
            if not image or self.saved.image is not None:
                return
            self.saved = replace(self.saved, snapshot=None)
            if self._deletion is not None and self._deletion.is_alive():
                # The row names the image until its delete ends, so every save in between reads it again.
                return
            self._deletion = drop_snapshots([image], self._snapshots, partial(self._store.forget_image, self.saved.id))


_UNSAVED = "unsaved"
_BACKGROUND = "background"
# What the agent hears about each state of a command whose sandbox is gone.
_STATES = {
    _UNSAVED: "These commands finished, but their file changes were not saved",
    _BACKGROUND: "These commands finished and left a background process, which stopped",
    "": "These commands were stopped or lost, no end was recorded, and their result is unknown",
}


def stopped_note(stopped: Iterable[tuple[str, str]]) -> str:
    """Name the commands of the last sandbox, each one with what Skynet knows about its end.

    Args:
        stopped: Each command's state and text.

    Returns:
        The note.
    """
    groups: dict[str, list[str]] = {}
    for state, text in stopped:
        groups.setdefault(state if state in _STATES else "", []).append(f"- {text}")
    shown = "\n".join(f"{_STATES[state]}:\n" + "\n".join(groups[state]) for state in _STATES if state in groups)
    return (
        "Note: the sandbox of this chat is new. None of the last sandbox's commands runs now, and Skynet did not "
        f"start them again. Check what they did.\n{shown}\n\n"
    )


def _named(paths: Collection[str]) -> str:
    """Name the first paths of a list.

    Args:
        paths: The paths.

    Returns:
        At most 20 paths, and how many more there are.
    """
    return ", ".join(sorted(paths)[:20]) + (f" and {len(paths) - 20} more" if len(paths) > 20 else "")


def skipped_text(paths: Collection[str]) -> str:
    """Say which files no save could read.

    Args:
        paths: The files and folders.

    Returns:
        The sentence, with the cause and the repair.
    """
    return (
        f"These paths are not saved, because their permissions do not let the sandbox's user read them: {_named(paths)}. All "
        "other files are saved. If the paths had an older saved version, it stays. Make them readable or delete them."
    )


_LIMIT_TEXT = (
    f"the changed files are above the limit of {MAX_SAVED_BYTES // 1024**2} MB, {MAX_SAVED_FILES} files and folders or "
    f"{MAX_SAVED_FILE_BYTES // 1024**2} MB for one file."
)


def _too_large(files: Mapping[str, _Listed], dirs: Collection[str]) -> bool:
    """Check files against the save limits.

    Args:
        files: The files.
        dirs: The new folders; each one is a stored tree, so it counts like a file.

    Returns:
        True when they are above a limit.
    """
    if len(files) + len(dirs) > MAX_SAVED_FILES or sum(item.size for item in files.values()) > MAX_SAVED_BYTES:
        return True
    return any(item.size > MAX_SAVED_FILE_BYTES for item in files.values())


def _put_tree(
    trees: TreeStore,
    workspace_id: str,
    files: Mapping[str, SavedFile],
    dirs: set[str],
    stored: set[str],
    keep: set[str],
) -> str | None:
    """Store the folders above some files.

    Args:
        trees: The store.
        workspace_id: The workspace.
        files: The files by path.
        dirs: More folders, which can be empty.
        stored: The objects that are already stored.
        keep: Takes every object id of the tree.

    Returns:
        The root's object id, or None when there is nothing to store.
    """
    if not files and not dirs:
        return None
    folders: dict[str, list[TreeEntry]] = {"": []}
    for folder in dirs | _ancestors([*files, *dirs]):
        folders.setdefault(folder, [])
    for path, item in files.items():
        parent, _, name = path.rpartition("/")
        folders[parent].append(TreeEntry(name, item.mode, item.object_id))
        keep.add(item.object_id)
    root = ""
    # The deepest folder first, because a folder's id needs the ids below it.
    for folder in sorted(folders, key=lambda path: path.count("/") + 1 if path else 0, reverse=True):
        object_id = object_id_of(encode_tree(folders[folder]))
        if object_id not in stored:
            trees.put_tree(workspace_id, folders[folder])
        keep.add(object_id)
        if folder:
            parent, _, name = folder.rpartition("/")
            folders[parent].append(TreeEntry(name, "tree", object_id))
        else:
            root = object_id
    return root


def tag_command(command: str, command_id: str) -> str:
    """Mark a command's processes, so a save sees the ones that stay in the background.

    The mark is in the command's text and not in the sandbox call's
    environment, because a sandbox that got values there keeps no image.

    Args:
        command: The shell command.
        command_id: What :meth:`DurableCopy.begin` returned.

    Returns:
        The command to run.
    """
    return f"export SKYNET_COMMAND_ID={command_id}\n{command}"


def workspace_store(engine: Any, username: str, conversation_id: str) -> WorkspaceStore | None:
    """Return the chat's store.

    Args:
        engine: The SQLAlchemy engine.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        The store, or None when this deployment has no place for the files.
    """
    objects = pack_store()
    return None if objects is None else WorkspaceStore(engine, objects, username, conversation_id)


__all__ = [
    "EXTRA_FOLDER",
    "IDLE_CLOSE_SECONDS",
    "NO_REPOSITORY",
    "REPO_FOLDER",
    "BoxLostError",
    "DurableCopy",
    "RepoChoice",
    "SaveError",
    "SavedFile",
    "SavedWorkspace",
    "SnapshotKeeper",
    "SupersededError",
    "VercelSnapshots",
    "WorkspaceError",
    "WorkspaceStore",
    "drop_snapshots",
    "skipped_text",
    "stopped_note",
    "tag_command",
    "upload_bytes",
    "workspace_store",
]
