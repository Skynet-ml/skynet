"""Read-only file diff between two tree snapshots of a run, for the replay viewer.

The step log writer (:class:`~core.storage.step_log_store.StepLogStore`) owns
a flusher thread, so the API does not build one. This reader finds flushed
tree objects the same way the writer does: by the run owner's object rows on
each shard, the run's own shard first.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .base import ObjectStore
from .models import JobModel, TreeObjectModel
from .shard_map import MAIN, ShardMap
from .tree_store import TreeEntry, decode_tree, object_id_of

_BLOB_HEADER = b"blob\0"
# The walk stops after this many visited entries, files and folders alike, so a huge
# repository cannot stall a request.
TREE_ENTRIES_MAX = 20_000
# A tree object above this many stored bytes is not read; the cap of entries fits well under it.
TREE_OBJECT_BYTES_MAX = 4 * 1024 * 1024
# The walk stops when the paths it built hold this many characters in total. Each path
# repeats its parent's prefix, so a deep chain of long names grows with depth even under
# the cap of entries.
TREE_PATH_CHARS_MAX = 8_000_000
# The diff returns at most this many changed files; the rest only count.
DIFF_FILES_MAX = 100
# A file above this many stored bytes shows as changed with no text.
BLOB_TEXT_MAX = 64 * 1024


class _Objects:
    """Find and read one run owner's flushed tree objects."""

    def __init__(self, main: Engine, shards: ShardMap, objects: ObjectStore, run_id: str) -> None:
        """Bind the reader to the run's owner and shards.

        Args:
            main: The main database, which holds ``jobs``.
            shards: The step log shard map.
            objects: The pack store.
            run_id: The job id.
        """
        with Session(main) as session:
            row = session.execute(
                select(func.coalesce(JobModel.username, ""), JobModel.step_log_shard).where(
                    JobModel.optimization_id == run_id
                )
            ).first()
        self.owner = None if row is None else row[0]
        first = (row[1] if row is not None else None) or MAIN
        names = shards.names()
        self._shards = shards
        # The run's own shard first; another run of the account can have stored the object on another shard.
        self._order = list(dict.fromkeys(name for name in (first, *names) if name in names))
        self._objects = objects

    def location(self, object_id: str) -> tuple[str, int, int] | None:
        """Return where an object lies in its pack.

        Args:
            object_id: The object's content hash.

        Returns:
            The pack key, offset and length, or ``None`` when the owner has no such object.
        """
        if self.owner is None:
            return None
        for name in self._order:
            with Session(self._shards.engine(name)) as session:
                row = session.scalars(
                    select(TreeObjectModel).where(
                        TreeObjectModel.object_id == object_id, TreeObjectModel.username == self.owner
                    )
                ).first()
            if row is not None:
                return row.pack_key, row.pack_offset, row.pack_length
        return None

    def read(self, object_id: str, max_bytes: int | None = None) -> bytes | None:
        """Return an object's stored bytes after a check that they hash to the id.

        Args:
            object_id: The object's content hash.
            max_bytes: Skip an object longer than this; ``None`` reads any size.

        Returns:
            The stored bytes, or ``None`` when the object is missing, too long, or does not match its id.
        """
        location = self.location(object_id)
        if location is None or (max_bytes is not None and location[2] > max_bytes):
            return None
        try:
            stored = self._objects.get(*location)
        except KeyError:
            # The compactor can retire a pack between the row read and the body read.
            return None
        return stored if object_id_of(stored) == object_id else None


def _flatten(source: _Objects, tree_id: str) -> tuple[dict[str, tuple[str, str]], bool]:
    """Map every path of a tree to its mode and object id.

    A subtree that appears at several paths is read and decoded once. Its
    entries still count toward :data:`TREE_ENTRIES_MAX` at every path, so a
    tree that repeats one folder many times cannot grow the walk past the cap.
    The total length of the built paths counts toward :data:`TREE_PATH_CHARS_MAX`,
    so a deep chain of long folder names cannot grow memory past that budget.

    Args:
        source: The object reader.
        tree_id: The root tree.

    Returns:
        The path map, and whether the walk stopped early (a missing or oversized subtree, the entry cap or the path budget).
    """
    files: dict[str, tuple[str, str]] = {}
    expanded: dict[str, list[TreeEntry] | None] = {}
    pending = [("", tree_id)]
    visited = 0
    path_chars = 0
    partial = False
    while pending:
        prefix, object_id = pending.pop()
        if object_id not in expanded:
            expanded[object_id] = _entries(source, object_id)
        entries = expanded[object_id]
        if entries is None:
            partial = True
            continue
        for entry in entries:
            if visited >= TREE_ENTRIES_MAX:
                return files, True
            visited += 1
            path_chars += len(prefix) + len(entry.name)
            if path_chars > TREE_PATH_CHARS_MAX:
                return files, True
            path = f"{prefix}{entry.name}"
            if entry.mode == "tree":
                pending.append((f"{path}/", entry.object_id))
            else:
                files[path] = (entry.mode, entry.object_id)
    return files, partial


def _entries(source: _Objects, object_id: str) -> list[TreeEntry] | None:
    """Read and decode one tree object.

    Args:
        source: The object reader.
        object_id: The tree's object id.

    Returns:
        The tree's entries, or ``None`` when the object is missing, longer than
        :data:`TREE_OBJECT_BYTES_MAX`, or not a valid tree.
    """
    stored = source.read(object_id, TREE_OBJECT_BYTES_MAX)
    if stored is None:
        return None
    try:
        return decode_tree(stored)
    except ValueError:
        return None


def _text(source: _Objects, entry: tuple[str, str] | None) -> tuple[str | None, bool]:
    """Return a file's text for the diff.

    Args:
        source: The object reader.
        entry: The file's mode and object id; ``None`` when the side has no such file.

    Returns:
        The text (``None`` when the side has no file or no readable text), and whether the file is binary or too
        long to show.
    """
    if entry is None:
        return None, False
    stored = source.read(entry[1], BLOB_TEXT_MAX + len(_BLOB_HEADER))
    if stored is None or not stored.startswith(_BLOB_HEADER):
        return None, True
    try:
        return stored[len(_BLOB_HEADER) :].decode("utf-8"), False
    except UnicodeDecodeError:
        return None, True


def read_tree_diff(
    main: Engine, shards: ShardMap, objects: ObjectStore | None, run_id: str, *, base: str, head: str
) -> dict[str, Any]:
    """Return the files that differ between two trees of a run, with the text of each side.

    Args:
        main: The main database.
        shards: The step log shard map.
        objects: The pack store; ``None`` when this pod has none, and then the diff is empty and partial.
        run_id: The job id.
        base: The earlier tree.
        head: The later tree.

    Returns:
        ``files`` (``path``, ``status`` of ``added``/``removed``/``modified``, ``before``, ``after``,
        ``binary``), ``files_omitted`` past the cap, and ``partial`` when a tree could not be read in full.
        A partial side lists no file as added or removed only because that side did not reach it.
    """
    if objects is None:
        return {"files": [], "files_omitted": 0, "partial": True}
    source = _Objects(main, shards, objects, run_id)
    before, cut_before = _flatten(source, base)
    after, cut_after = _flatten(source, head)
    # A cut walk does not reach every path, so a path that its side lacks can exist there.
    # Such a path counts as changed only when it is on both sides; the result stays partial.
    changed = sorted(
        path
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path)
        and not (cut_before and path not in before)
        and not (cut_after and path not in after)
    )
    files = []
    for path in changed[:DIFF_FILES_MAX]:
        old, new = before.get(path), after.get(path)
        old_text, old_binary = _text(source, old)
        new_text, new_binary = _text(source, new)
        files.append(
            {
                "path": path,
                "status": "added" if old is None else "removed" if new is None else "modified",
                "before": old_text,
                "after": new_text,
                "binary": old_binary or new_binary,
            }
        )
    return {
        "files": files,
        "files_omitted": max(0, len(changed) - DIFF_FILES_MAX),
        "partial": cut_before or cut_after,
    }
