"""Show a paired phone the files that a chat changed, and one diff at a time (SKY-1731). [INTERNAL]

The list comes from the ``changes`` that each host CLI reports for its edit
tools, which the chat keeps on its tool calls. A command that edits a file
reports nothing. In a Git repository, the list also has the files that changed
while the chat worked (:mod:`..turn_changes`), with the mark ``during_turn``: a
command, the person or another chat can be the author.

A diff is the text that the chat already stores. The handler opens no file and
starts no program, so a link that changes later cannot lead it to another file.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from types import MappingProxyType
from typing import Any

from ....remote_control.pairing import RemoteControlError
from ....remote_control.protocol import CHANGED_PATH, Code, Result, _check
from ..policy import LimitError
from ..private_files import is_private_file
from ..turn_changes import TurnFile, read_turn_files
from .base import CommandContext, GroupHandler, Run, Services
from .tasks import chat_calls_reader, running_events

MAX_FILES = 300
MAX_DIFF_BYTES = 256 * 1024
# The contract allows 2,000 rows. The hidden files take the rows that are left.
_MAX_HIDDEN = 2_000 - MAX_FILES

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
    """One file that the chat changed, with its edits in order.

    ``origin`` is its path before the chat, or ``None`` for a file that the chat made. ``gone`` says that it is deleted.
    """

    origin: str | None
    gone: bool = False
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

    def add_earlier(self, other: _File) -> None:
        """Put the edits of a file that this one replaced before its own edits.

        Args:
            other: The replaced file.
        """
        self.hunks = other.hunks + self.hunks
        self.added += other.added
        self.removed += other.removed
        self.binary = self.binary or other.binary

    def summary(self, path: str) -> dict[str, Any]:
        """Describe the file for the phone.

        Args:
            path: The file's path in the folder.

        Returns:
            The row of the contract: the path, the old path, the change, the line counts, and a note when there are no
            lines to show.
        """
        old_path = self.origin if self.origin != path else None
        change = "deleted" if self.gone else "added" if self.origin is None else "renamed" if old_path else "modified"
        note = "binary" if self.binary else None if self.hunks else "no_diff"
        return {
            "path": path,
            "change": change,
            "added_lines": self.added,
            "deleted_lines": self.removed,
            "hidden": False,
            **({"old_path": old_path} if old_path else {}),
            **({"note": note} if note else {}),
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
        # The changed files that the phone may not see, each one under its last name.
        self.hidden: set[str] = set()
        # Every name that a private text had. Such a name stays refused, also after the file moves on.
        self._private: set[str] = set()
        for call in calls:
            if call.get("status") == "done":
                for change in (call.get("payload") or {}).get("changes") or []:
                    self._add(change)

    def visible(self, path: str) -> str | None:
        """Return the name of a file that the phone may see.

        Args:
            path: A full path, or a path in the folder.

        Returns:
            The path below the folder, with ``/`` between the parts, or ``None``.
        """
        name = self._name(path)
        if ".." in PurePath(path).parts or PurePath(name).is_absolute() or name in self._private:
            return None
        try:
            # A name that the contract refuses would break the whole list, and no phone could ask for its diff.
            _check(name, CHANGED_PATH)
            inside = not is_private_file(self._root, name) and (self._root / name).resolve().is_relative_to(self._root)
        except (OSError, RuntimeError, ValueError, RemoteControlError):
            return None
        return name if inside else None

    def _name(self, path: str) -> str:
        """Give one name to a file, whatever form of its path the CLI reported.

        Args:
            path: A full path, or a path in the folder.

        Returns:
            The path below the folder, or the full path of a file outside.
        """
        full = Path(os.path.normpath(self._folder / path))
        base = next((base for base in (self._folder, self._root) if full.is_relative_to(base)), None)
        return (full.relative_to(base) if base else full).as_posix()

    def add_turn_files(self, files: Mapping[str, TurnFile]) -> dict[str, dict[str, Any]]:
        """Add the files that changed while the chat worked and that no edit tool reported.

        The rules for private files hold as they are now, and also as they were at the turn.

        Args:
            files: The files by their path in the folder.

        Returns:
            The row of each file that the phone may see, by its path. The others go to ``hidden``.
        """
        known = {*self.files, *self.hidden, *(file.origin for file in self.files.values())}
        rows = {}
        for path, file in files.items():
            if path in known:
                continue
            if file.hidden or self.visible(path) != path:
                self.hidden.add(path)
                continue
            row = {"path": path, "change": file.change, "added_lines": 0, "deleted_lines": 0, "hidden": False}
            rows[path] = {**row, "note": "no_diff", "during_turn": True}
        return rows

    def _add(self, change: dict[str, Any]) -> None:
        """Add one change of a call.

        Args:
            change: The stored change: ``path``, ``change``, ``diff`` and, for a move or a copy, ``oldPath``.
        """
        kind, name = change["change"], self._name(change["path"])
        source = change.get("oldPath")
        old_name = self._name(source) if source else None
        # Codex reports a rename as an edit with an old path.
        moves = old_name is not None and old_name != name and kind != "copy"
        # The text of a private file goes with it to its new name, so the new name stays private too.
        if self.visible(change["path"]) is None or (source and self.visible(source) is None):
            if moves:
                self.files.pop(old_name or "", None)
                self.hidden.discard(old_name or "")
            target = self.files.get(name)
            if target is not None and target.origin and target.origin != name:
                self._release(name)
            self.files.pop(name, None)
            self._private.add(name)
            self.hidden.add(name)
            return
        if moves and old_name:
            file = self.files.pop(old_name, None) or _File(old_name)
            self._replace(name, file)
        else:
            file = self.files.setdefault(name, _File(None if kind in ("add", "copy") else name))
        file.gone = kind == "delete"
        file.add(change["diff"])
        if file.gone and file.origin and file.origin != name:
            # A renamed file that goes away leaves only its old name, and a later file here is a new one.
            self._release(name)

    def _replace(self, name: str, file: _File) -> None:
        """Put a moved file at a name, and keep the edits of the file that had the name.

        Args:
            name: The new name.
            file: The moved file.
        """
        target = self.files.get(name)
        if target is not None and target.origin and target.origin != name:
            self._release(name)
        elif target is not None:
            file.add_earlier(target)
            file.origin = file.origin or target.origin
        self.files[name] = file

    def _release(self, name: str) -> None:
        """Move the entry of a renamed file that is gone back to its name before the chat.

        Args:
            name: The name that the file had last.
        """
        file = self.files.pop(name)
        origin = file.origin or name
        later = self.files.get(origin)
        if later is None:
            file.gone = True
            self.files[origin] = file
        else:
            later.add_earlier(file)
            later.origin = later.origin or origin


def list_changes(
    calls: Iterable[dict[str, Any]], folder: Path, turn_files: Mapping[str, TurnFile] = MappingProxyType({})
) -> dict[str, Any]:
    """List the files that the chat changed, and the ones that changed while it worked.

    Args:
        calls: The tool calls of the chat, in order.
        folder: The chat's folder.
        turn_files: The files that changed while the chat worked.

    Returns:
        ``files`` with at most :data:`MAX_FILES` files, first the chat's own edits in the order of their first change,
        and then one row with no name for each changed file that the phone may not see. ``truncated`` tells that files
        are left out.
    """
    changes = _Changes(calls, folder)
    seen = changes.add_turn_files(turn_files)
    rows = [*(file.summary(path) for path, file in changes.files.items()), *seen.values()]
    files = rows[:MAX_FILES]
    # Only the number of these rows has a meaning. The name of a private file can be private too.
    unnamed = {"path": "", "change": "modified", "added_lines": 0, "deleted_lines": 0, "hidden": True}
    hidden = [unnamed] * min(len(changes.hidden), _MAX_HIDDEN)
    return {"files": files + hidden, "truncated": len(rows) > MAX_FILES}


def read_diff(
    calls: Iterable[dict[str, Any]],
    folder: Path,
    path: str,
    turn_files: Mapping[str, TurnFile] = MappingProxyType({}),
) -> dict[str, Any]:
    """Read the edits of one changed file, one after the other.

    Args:
        calls: The tool calls of the chat, in order.
        folder: The chat's folder.
        path: The file's path from :func:`list_changes`.
        turn_files: The files that changed while the chat worked.

    Returns:
        ``file``, the row of the list, and ``diff``, the hunks as text, at most :data:`MAX_DIFF_BYTES`. The diff is
        empty for a file that no edit tool reported. ``truncated`` tells that the diff goes on.

    Raises:
        ChangeRefusedError: ``not_allowed`` or ``not_found``.
    """
    changes = _Changes(calls, folder)
    if (name := changes.visible(path)) is None:
        raise ChangeRefusedError("not_allowed")
    file = changes.files.get(name)
    if file is None:
        seen = changes.add_turn_files(turn_files)
        if name in turn_files and name not in seen and name in changes.hidden:
            raise ChangeRefusedError("not_allowed")
        if name not in seen:
            raise ChangeRefusedError("not_found")
        return {"file": seen[name], "diff": "", "truncated": False}
    text = "" if file.binary else "\n".join(file.hunks)
    data = text.encode("utf-8", "replace")
    cut = len(data) > MAX_DIFF_BYTES
    if cut:
        end = data.rfind(b"\n", 0, MAX_DIFF_BYTES)
        # End with a whole line, but show a part of a very long line and not only the lines before it.
        data = data[: end if end > MAX_DIFF_BYTES // 2 else MAX_DIFF_BYTES]
    return {"file": file.summary(name), "diff": data.decode("utf-8", "ignore"), "truncated": cut}


class Handler(GroupHandler):
    """Answer ``changes.list`` and ``changes.diff``."""

    group = "changes"

    def __init__(self, services: Services) -> None:
        """Build the reader of the tool calls.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        self._read_calls = chat_calls_reader(services.job_store, services.user)

    def commands(self) -> Mapping[str, Run]:
        """Return the function of each command."""
        return {"changes.list": self._list, "changes.diff": self._diff}

    def _list(self, context: CommandContext) -> Result:
        """List the changed files of the chat.

        Args:
            context: The command.

        Returns:
            The result.
        """
        calls, folder = self._source(context)
        turn_files, compared = read_turn_files(self.services.engine, context.command.chat_id)
        answer = {**list_changes(calls, folder, turn_files), "compared": compared}
        if any(turn.dropped for turn in context.turns):
            # A very long turn forgets its oldest events, so its first changes are missing until its reply is stored.
            answer["truncated"] = True
        return Result(Code.OK, answer)

    def _diff(self, context: CommandContext) -> Result:
        """Read the diff of one changed file of the chat.

        Args:
            context: The command.

        Returns:
            The result.
        """
        calls, folder = self._source(context)
        turn_files, _ = read_turn_files(self.services.engine, context.command.chat_id)
        try:
            answer = read_diff(calls, folder, context.body["path"], turn_files)
        except ChangeRefusedError as error:
            if error.code == "not_found":
                return Result(Code.NOT_FOUND)
            return Result(Code.NOT_ALLOWED, reason="private")
        if any(turn.dropped for turn in context.turns):
            # The first hunks of this file can be missing, as in the list.
            answer["truncated"] = True
        return Result(Code.OK, answer)

    def _source(self, context: CommandContext) -> tuple[Iterable[dict[str, Any]], Path]:
        """Read the tool calls of the chat.

        Args:
            context: The command.

        Returns:
            The calls, and the folder of the chat.

        Raises:
            LimitError: The chat has no approved folder.
        """
        if context.folder is None:
            raise LimitError("folder")
        return self._read_calls(context.command.chat_id, running_events(context.turns)), Path(context.folder)
