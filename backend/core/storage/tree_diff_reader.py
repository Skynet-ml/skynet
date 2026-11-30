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


def _changes(
    source: _Objects, base: str, head: str
) -> tuple[dict[str, tuple[tuple[str, str] | None, tuple[str, str] | None]], bool]:
    """Walk two trees together and map each changed file path to its two sides.

    A subtree with the same object id on both sides holds no change, so the
    walk skips it and it does not count toward the caps: a large unchanged
    folder cannot hide a real change. Each name of a folder that differs counts
    toward :data:`TREE_ENTRIES_MAX`, and its built path toward
    :data:`TREE_PATH_CHARS_MAX`. A folder that one side cannot read is skipped,
    so no path in it shows as added or removed only because that side is unknown.

    Args:
        source: The object reader.
        base: The earlier root tree.
        head: The later root tree.

    Returns:
        Each changed file path with its mode and object id on each side (``None`` where the side has no file),
        and whether the walk stopped early (a missing or oversized subtree, the entry cap or the path budget).
    """
    changes: dict[str, tuple[tuple[str, str] | None, tuple[str, str] | None]] = {}
    expanded: dict[str, list[TreeEntry] | None] = {}

    def entries(object_id: str | None) -> list[TreeEntry] | None:
        """Return one side's folder entries, read once for each object id.

        Args:
            object_id: The folder's tree id; ``None`` when the side has no folder at this path.

        Returns:
            The entries (none for a side with no folder), or ``None`` when the tree cannot be read.
        """
        if object_id is None:
            return []
        if object_id not in expanded:
            expanded[object_id] = _entries(source, object_id)
        return expanded[object_id]

    pending: list[tuple[str, str | None, str | None]] = [("", base, head)]
    visited = 0
    path_chars = 0
    partial = False
    while pending:
        prefix, old_id, new_id = pending.pop()
        if old_id == new_id:
            continue
        old_entries, new_entries = entries(old_id), entries(new_id)
        if old_entries is None or new_entries is None:
            partial = True
            continue
        old_by_name = {entry.name: entry for entry in old_entries}
        new_by_name = {entry.name: entry for entry in new_entries}
        for name in sorted(old_by_name.keys() | new_by_name.keys()):
            if visited >= TREE_ENTRIES_MAX:
                return changes, True
            visited += 1
            path_chars += len(prefix) + len(name)
            if path_chars > TREE_PATH_CHARS_MAX:
                return changes, True
            old, new = old_by_name.get(name), new_by_name.get(name)
            if old == new:
                continue
            path = f"{prefix}{name}"
            old_tree = old.object_id if old is not None and old.mode == "tree" else None
            new_tree = new.object_id if new is not None and new.mode == "tree" else None
            if old_tree is not None or new_tree is not None:
                pending.append((f"{path}/", old_tree, new_tree))
            old_file = (old.mode, old.object_id) if old is not None and old.mode != "tree" else None
            new_file = (new.mode, new.object_id) if new is not None and new.mode != "tree" else None
            if old_file != new_file:
                changes[path] = (old_file, new_file)
    return changes, partial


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
        ``binary``), ``files_omitted`` past the cap, and ``partial`` when the walk stopped early. The diff
        lists only the paths that the walk reached on both sides.
    """
    if objects is None:
        return {"files": [], "files_omitted": 0, "partial": True}
    source = _Objects(main, shards, objects, run_id)
    changes, partial = _changes(source, base, head)
    changed = sorted(changes)
    files = []
    for path in changed[:DIFF_FILES_MAX]:
        old, new = changes[path]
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
        "partial": partial,
    }
