"""Show a paired phone the files that a chat changed, and one diff at a time (SKY-1731). [INTERNAL]

The list comes from the ``changes`` that each host CLI reports for its edit
tools, which the chat keeps on its tool calls. A command that edits a file
reports nothing, so its edits are not here.

A diff is the text that the chat already stores. The handler opens no file and
starts no program, so a link that changes later cannot lead it to another file.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any

from ..private_files import is_private_file

MAX_FILES = 300
MAX_DIFF_BYTES = 256 * 1024

_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_BINARY = ("Binary files ", "GIT binary patch")


class ChangeRefusedError(Exception):
    """A diff that the computer does not send, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``not_allowed`` for a file that the phone may not see, or ``not_found``.
        """
        super().__init__(code)
        self.code = code


@dataclass
class _File:
    """One file that the chat changed, with its edits in order."""

    change: str
    old_path: str | None = None
    hunks: list[str] = field(default_factory=list)
    added: int = 0
    removed: int = 0
    binary: bool = False

    def add(self, diff: str) -> None:
        """Add the diff of one edit, without its file headers: they can name a full path of the computer.

        Args:
            diff: The unified diff that the CLI reported.
        """
        old = new = 0
        self.binary = self.binary or "\0" in diff
        for line in diff.split("\n"):
            if old > 0 or new > 0:
                # The counts of the hunk header decide, because a removed "-- a" looks like a file header.
                sign = line[:1]
                if sign == "+":
                    new -= 1
                    self.added += 1
                elif sign == "-":
                    old -= 1
                    self.removed += 1
                elif sign != "\\":
                    old -= 1
                    new -= 1
            elif match := _HUNK.match(line):
                old, new = (int(count or 1) for count in match.groups())
            elif not (self.hunks and line.startswith("\\")):
                self.binary = self.binary or line.startswith(_BINARY)
                continue
            self.hunks.append(line)

    def summary(self, path: str) -> dict[str, Any]:
        """Describe the file for the phone.

        Args:
            path: The file's path in the folder.

        Returns:
            The path, the old path, the change, the line counts, and a note when there are no lines to show.
        """
        note = "binary" if self.binary else None if self.hunks else "no_diff"
        return {
            "path": path,
            "old_path": self.old_path,
            "change": self.change,
            "added": self.added,
            "removed": self.removed,
            "note": note,
        }


class _Changes:
    """The files that a chat changed in its folder, and the ones that the phone may not see."""

    def __init__(self, calls: Iterable[dict[str, Any]], folder: Path) -> None:
        """Read the changes of the calls that ended well.

        Args:
            calls: The tool calls of the chat, in order.
            folder: The chat's folder.
        """
        self._folder = folder
        self._root = folder.resolve()
        self.files: dict[str, _File] = {}
        self.hidden: set[str] = set()
        for call in calls:
            if call.get("status") == "done":
                for change in (call.get("payload") or {}).get("changes") or []:
                    self._add(change)

    def place(self, path: str) -> str | None:
        """Return a path below the chat's folder.

        Args:
            path: A full path, or a path in the folder.

        Returns:
            The path with ``/`` between the parts, or ``None`` when the phone may not see the file.
        """
        full = self._folder / path
        base = next((base for base in (self._folder, self._root) if full.is_relative_to(base)), None)
        if base is None or full == base or ".." in PurePath(path).parts:
            return None
        name = full.relative_to(base).as_posix()
        try:
            inside = not is_private_file(self._root, name) and (self._root / name).resolve().is_relative_to(self._root)
        except (OSError, RuntimeError, ValueError):
            return None
        return name if inside else None

    def _add(self, change: dict[str, Any]) -> None:
        """Add one change of a call.

        Args:
            change: The stored change: ``path``, ``change``, ``diff`` and, for a move or a copy, ``oldPath``.
        """
        path = self.place(change["path"])
        source = change.get("oldPath")
        old_path = self.place(source) if source else None
        # The text of a private file goes with it to its new name, so the new name stays private too.
        if path is None or path in self.hidden or (source and (old_path is None or old_path in self.hidden)):
            self.hidden.add(path or change["path"])
            self.files.pop(path or "", None)
            return
        kind = change["change"]
        file = self.files.get(path)
        # Codex reports a rename as an edit with an old path.
        if old_path and old_path != path and kind != "copy":
            file = self.files.pop(old_path, None) or _File("edited")
            if file.change != "added":
                file.old_path = file.old_path or old_path
                file.change = "edited" if file.old_path == path else "renamed"
                file.old_path = None if file.old_path == path else file.old_path
        elif kind == "delete":
            file = file or _File("deleted")
            file.change = "deleted"
        elif file is None:
            file = _File("added" if kind in ("add", "copy") else "edited")
        elif file.change == "deleted":
            file.change = "edited"
        self.files[path] = file
        file.add(change["diff"])


def list_changes(calls: Iterable[dict[str, Any]], folder: Path) -> dict[str, Any]:
    """List the files that the chat changed.

    Args:
        calls: The tool calls of the chat, in order.
        folder: The chat's folder.

    Returns:
        ``files`` with at most :data:`MAX_FILES` files in the order of their first change, ``file_count`` with the
        number of all of them, and ``hidden`` with the number of changed files that the phone may not see.
    """
    changes = _Changes(calls, folder)
    files = [file.summary(path) for path, file in list(changes.files.items())[:MAX_FILES]]
    return {"files": files, "file_count": len(changes.files), "hidden": len(changes.hidden)}


def read_diff(calls: Iterable[dict[str, Any]], folder: Path, path: str) -> dict[str, Any]:
    """Read the edits of one changed file, one after the other.

    Args:
        calls: The tool calls of the chat, in order.
        folder: The chat's folder.
        path: The file's path from :func:`list_changes`.

    Returns:
        The entry of the list, with ``diff``: the hunks as text, at most :data:`MAX_DIFF_BYTES`. ``cut`` tells
        that the diff goes on.

    Raises:
        ChangeRefusedError: ``not_allowed`` or ``not_found``.
    """
    changes = _Changes(calls, folder)
    if (name := changes.place(path)) is None or name in changes.hidden:
        raise ChangeRefusedError("not_allowed")
    file = changes.files.get(name)
    if file is None:
        raise ChangeRefusedError("not_found")
    text = "" if file.binary else "\n".join(file.hunks)
    data = text.encode("utf-8", "replace")
    cut = len(data) > MAX_DIFF_BYTES
    if cut:
        end = data.rfind(b"\n", 0, MAX_DIFF_BYTES)
        # End with a whole line, but show a part of a very long line and not only the lines before it.
        text = data[: end if end > MAX_DIFF_BYTES // 2 else MAX_DIFF_BYTES].decode("utf-8", "ignore")
    return {**file.summary(name), "diff": text, "cut": cut}
