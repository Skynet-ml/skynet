"""Show a paired phone the files of the approved folders, and change nothing (SKY-1711). [INTERNAL]

A phone names a file by the id of an approved folder and a path below it. Each
folder on the way is opened from the open folder above it, and only when the
listing of ``folder_tree`` holds its exact name. So a link, a ``..``, an
ignored file or a second name of a file never leads to a read.

The bridge decodes and checks each command first. The calls block on the disk,
so call them from a worker thread.
"""

from __future__ import annotations

import codecs
import contextlib
import itertools
import os
import re
import stat
import unicodedata
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from ....api.routers.chat_media import sniff_media
from ....platform_compat import IS_WINDOWS
from ....safe_paths import check_links, open_file
from ...folder_tree import FOLDER_ENTRIES_MAX, ListedChild, ListedFolder, open_listed
from ..private_files import is_private_file

PAGE_ENTRIES = 500
MAX_RESULTS = 100
MAX_TEXT_BYTES = 1024 * 1024
MAX_PICTURE_BYTES = 5 * 1024 * 1024
# A message of the relay holds 256 KB, so a file goes in parts.
PART_BYTES = 128 * 1024
MAX_PATH = 4096

# A separator, a drive or a stream (``.env::$DATA``), or a dot or space that Windows drops from the end.
_WINDOWS_FORM = re.compile(r".*[\x00-\x1f\x7f\\:].*|.*[. ]", re.DOTALL)
_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\..*)?", re.IGNORECASE)
# ``GIT~1`` is a second name for ``.git``.
_SHORT_NAME = re.compile(r"[^.]{0,6}~[0-9]{1,6}(?:\.[^.]{0,3})?")
_TEXT_MARKS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))


class FileRefusedError(Exception):
    """A command that the computer refuses, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``not_allowed`` when files are off or the folder is not approved, ``private`` for a path that no
                phone may read, ``not_found`` for a path that the listing does not hold, ``unreadable``,
                ``changed`` when the file changed during the read, or ``invalid``.
        """
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FileAccess:
    """One line of the local log. For a search, ``path`` is the text that the phone looks for."""

    phone_id: str
    command: str
    folder_id: str
    path: str
    time: datetime


def is_plain_path(path: str) -> bool:
    """Check that no system can read a path as something other than names below a folder.

    The rules of Windows apply on every system, so a refused path is refused everywhere.

    Args:
        path: The path from the phone, with ``/`` between the names.

    Returns:
        False for a full path, ``..``, an empty name, a drive, a network path, a backslash, a stream, a device, a
        short name such as ``GIT~1``, a dot or space at the end of a name, and a path that is too long.
    """
    return len(path) <= MAX_PATH and all(map(_is_plain_name, path.split("/")))


def _is_plain_name(name: str) -> bool:
    """Check one name for :func:`is_plain_path`.

    Args:
        name: The name.

    Returns:
        Whether the name is only a name, on every system.
    """
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return bool(name) and not any(form.fullmatch(name) for form in (_WINDOWS_FORM, _DEVICE, _SHORT_NAME))


def _is_hidden(folder: Path, name: str) -> bool:
    """Tell whether the listing leaves out a name, on top of the rules of ``folder_tree``.

    Args:
        folder: The folder that holds the name.
        name: The name.

    Returns:
        True for a private file, and for a name that a phone cannot send back.
    """
    return not _is_plain_name(name) or is_private_file(folder, name)


class ProjectFiles:
    """The read-only files of the approved folders."""

    def __init__(self, folders: Callable[[], Mapping[str, Path]], log: Callable[[FileAccess], None]) -> None:
        """Keep the limits and the log.

        Args:
            folders: Gives the real path of each approved folder by its opaque id, as the limits are now. It gives
                nothing while files are off.
            log: Writes a line to the log on this computer. When it fails, the command fails.
        """
        self._folders = folders
        self._log = log

    def list(self, phone_id: str, folder_id: str, path: str = "", after: str | None = None) -> dict[str, Any]:
        """List one folder, folders first.

        Args:
            phone_id: The phone that asks.
            folder_id: The approved folder.
            path: The path of the folder below it; empty for the approved folder.
            after: ``next`` of the page before.

        Returns:
            ``entries`` with at most :data:`PAGE_ENTRIES` names, and ``next`` when there are more.

        Raises:
            FileRefusedError: When the computer refuses the command.
        """
        with self._open(phone_id, "list", folder_id, path) as top, top.below(path) as folder:
            _check_opened(folder.path, folder.descriptor)
            children = sorted(folder.children(), key=_order)
            if after is not None:
                start = _order(ListedChild(after[1:], after[:1] == "d", 0))
                children = [child for child in children if _order(child) > start]
        page = children[:PAGE_ENTRIES]
        return {
            "entries": [
                {"name": child.name, "type": "dir"}
                if child.is_dir
                else {"name": child.name, "type": "file", "size": child.size}
                for child in page
            ],
            "next": ("d" if page[-1].is_dir else "f") + page[-1].name if len(children) > PAGE_ENTRIES else None,
        }

    def search(self, phone_id: str, folder_id: str, query: str) -> dict[str, Any]:
        """Find files by name. A query with a ``/`` looks in the whole path below the folder.

        Args:
            phone_id: The phone that asks.
            folder_id: The approved folder.
            query: A part of the name. Letter case does not matter.

        Returns:
            ``results`` with at most :data:`MAX_RESULTS` paths. ``cut`` tells that there can be more.

        Raises:
            FileRefusedError: When the computer refuses the command.
        """
        wanted = _folded(query.strip())
        if not wanted or len(query) > MAX_PATH:
            raise FileRefusedError("invalid")
        results: list[dict[str, Any]] = []
        with self._open(phone_id, "search", folder_id, "", text=query) as top, contextlib.closing(top.walk()) as walk:
            for path, child in itertools.islice(walk, FOLDER_ENTRIES_MAX):
                if not child.is_dir and wanted in _folded(path if "/" in wanted else child.name):
                    if len(results) == MAX_RESULTS:
                        return {"results": results, "cut": True}
                    results.append({"path": path, "size": child.size})
            cut = next(walk, None) is not None
        return {"results": results, "cut": cut}

    def read(
        self, phone_id: str, folder_id: str, path: str, offset: int = 0, version: str | None = None
    ) -> dict[str, Any]:
        """Read one part of a file.

        Args:
            phone_id: The phone that asks.
            folder_id: The approved folder.
            path: The path of the file below it.
            offset: ``next`` of the part before.
            version: ``version`` of the part before.

        Returns:
            ``kind`` (``text``, ``picture`` or ``binary``), ``size`` of the file, ``version``, ``data`` with at most
            :data:`PART_BYTES`, ``next`` when there is another part, and ``cut`` when the phone does not get the whole
            file. Text is UTF-8. A binary file and a picture that is too large have no data.

        Raises:
            FileRefusedError: When the computer refuses the command.
        """
        if offset < 0:
            raise FileRefusedError("invalid")
        parent, _, name = path.rpartition("/")
        with self._open(phone_id, "read", folder_id, path) as top, top.below(parent) as folder:
            child = folder.child(name)
            if child is None or child.is_dir:
                raise FileRefusedError("not_found")
            with os.fdopen(open_file(folder.descriptor, name), "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise FileRefusedError("not_found")
                # On Windows, ``open_file`` compared the place of the open file. A second look at the name would follow
                # a link that took it since then, and send the user's login to the server that the link names.
                if not IS_WINDOWS:
                    _check_opened(folder.path / name, file.fileno())
                now = _version(file)
                if (offset or version is not None) and version != now:
                    raise FileRefusedError("changed")
                answer = _part(file, offset)
                if _version(file) != now:
                    raise FileRefusedError("changed")
        return {**answer, "version": now}

    @contextlib.contextmanager
    def _open(
        self, phone_id: str, command: str, folder_id: str, path: str, *, text: str | None = None
    ) -> Generator[ListedFolder]:
        """Check and log a command, open its folder, and check the limits again after the work.

        Args:
            phone_id: The phone that asks.
            command: The name of the command.
            folder_id: The approved folder.
            path: The path below it.
            text: The text for the log in place of the path.

        Yields:
            The open folder.

        Raises:
            FileRefusedError: When the computer refuses the command, or cannot do it.
        """
        root = self._root(folder_id)
        logged = path if text is None else text
        self._log(FileAccess(phone_id, command, folder_id, logged[:MAX_PATH], datetime.now(UTC)))
        if path and not is_plain_path(path):
            raise FileRefusedError("private")
        try:
            # Windows would send the user's login to a server that a link leads to.
            check_links(root)
            if path and is_private_file(root, path):
                raise FileRefusedError("private")
            with open_listed(root, _is_hidden) as top:
                _check_opened(root, top.descriptor)
                yield top
        except PermissionError as error:
            raise FileRefusedError("unreadable") from error
        except OSError as error:
            raise FileRefusedError("not_found") from error
        # The person can turn files off while the computer reads.
        self._root(folder_id)

    def _root(self, folder_id: str) -> Path:
        """Return an approved folder.

        Args:
            folder_id: Its opaque id.

        Returns:
            Its real path.

        Raises:
            FileRefusedError: ``not_allowed``.
        """
        root = self._folders().get(folder_id)
        if root is None:
            raise FileRefusedError("not_allowed")
        return root


def _check_opened(path: Path, descriptor: int) -> None:
    """Check that an open file or folder is still the one at its path, and that no link leads there.

    Args:
        path: The path that was opened, below an approved folder.
        descriptor: The open file or folder.

    Raises:
        FileRefusedError: ``private`` when the real path is another one, ``changed`` when another file took the path.
        OSError: When nothing is there now.
    """
    try:
        real = path.resolve(strict=True)
    except RuntimeError as error:
        raise FileRefusedError("private") from error
    if real != path:
        raise FileRefusedError("private")
    # On Windows, ``safe_paths`` compares the path of the open file itself.
    if not IS_WINDOWS and not os.path.samestat(os.fstat(descriptor), path.lstat()):
        raise FileRefusedError("changed")


def _order(child: ListedChild) -> tuple[bool, str, str]:
    """Give the sort key of a child: folders first, then by name.

    Args:
        child: The child.

    Returns:
        The key. No two children of a folder have the same one.
    """
    return (not child.is_dir, child.name.casefold(), child.name)


def _folded(text: str) -> str:
    """Fold a text for the search. A Mac can store an accent as its own character.

    Args:
        text: The text.

    Returns:
        The text without letter case, in one normal form.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _version(file: BinaryIO) -> str:
    """Name the state of an open file, so that all parts come from one state.

    Args:
        file: The open file.

    Returns:
        The state as text.
    """
    info = os.fstat(file.fileno())
    return f"{info.st_ino:x}-{info.st_size:x}-{info.st_mtime_ns:x}"


def _part(file: BinaryIO, offset: int) -> dict[str, Any]:
    """Read one part of an open file.

    Args:
        file: The open file, at its start.
        offset: Where the part starts in the bytes that the phone gets.

    Returns:
        The answer of :meth:`ProjectFiles.read` without the version.

    Raises:
        FileRefusedError: ``invalid`` when the offset is past the end.
    """
    size = os.fstat(file.fileno()).st_size
    media = sniff_media(file.read(64))
    if media is not None and media.kind == "image":
        kind, cut = "picture", size > MAX_PICTURE_BYTES
        total = 0 if cut else size
        file.seek(min(offset, total))
        data = file.read(min(PART_BYTES, max(0, total - offset)))
    else:
        file.seek(0)
        text = _text(file.read(MAX_TEXT_BYTES), cut=size > MAX_TEXT_BYTES)
        kind = "binary" if text is None else "text"
        shown = (text or "").encode()
        cut = text is not None and (size > MAX_TEXT_BYTES or len(shown) > MAX_TEXT_BYTES)
        # UTF-16 can grow in UTF-8. The end can be in the middle of a character.
        shown = shown[:MAX_TEXT_BYTES].decode(errors="ignore").encode()
        total, data = len(shown), shown[offset : offset + PART_BYTES]
    if offset and offset >= total:
        raise FileRefusedError("invalid")
    end = offset + len(data)
    return {"kind": kind, "size": size, "data": data, "next": end if end < total else None, "cut": cut}


def _text(data: bytes, *, cut: bool) -> str | None:
    """Decode the start of a file as text.

    Args:
        data: The first bytes of the file.
        cut: Whether the file goes on, so that the last character can be incomplete.

    Returns:
        The text, or ``None`` for a binary file.
    """
    mark, encoding = next((item for item in _TEXT_MARKS if data.startswith(item[0])), (b"", "utf-8"))
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(data[len(mark) :], final=not cut)
        text.encode()
    except UnicodeError:
        return None
    return None if "\0" in text else text
