"""Show a paired phone the files of the approved folders, and change nothing (SKY-1711). [INTERNAL]

A phone names a file by the id of an approved folder and a path below it. Each
folder on the way is opened from the open folder above it, and only when the
listing of ``folder_tree`` holds its exact name. So a symbolic link, a
``..``, an ignored file or a short Windows name never leads to a read.

The bridge decodes, logs and checks each command first, and asks the limits
again before it sends the answer. The calls block on the disk, so they run in a
worker thread.
"""

from __future__ import annotations

import base64
import codecs
import contextlib
import itertools
import os
import re
import stat
import unicodedata
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import Any, BinaryIO

from ....api.routers.chat_media import sniff_media
from ....platform_compat import IS_WINDOWS
from ....remote_control.pairing import to_base64
from ....remote_control.protocol import FILE_PART_BYTES, Code, Result
from ....safe_paths import check_links, open_file
from ...folder_tree import FOLDER_ENTRIES_MAX, ListedChild, ListedFolder, open_listed
from ..policy import LimitError
from ..private_files import is_private_file, is_private_or_denied
from .base import CommandContext, GroupHandler, Run, failed

PAGE_ENTRIES = 500
MAX_RESULTS = 100
MAX_TEXT_BYTES = 1024 * 1024
MAX_PICTURE_BYTES = 5 * 1024 * 1024
# The longest path that a phone can send.
MAX_PATH = 1024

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
            code: ``private`` for a path that no phone may read, ``not_found`` for a path that the listing does not
                hold, ``unreadable``, ``changed`` when the file changed during the read, or ``invalid``.
        """
        super().__init__(code)
        self.code = code


def is_plain_path(path: str) -> bool:
    """Check that no system can read a path as something other than names below a folder.

    The rules of Windows apply on every system, so a refused path is refused everywhere.

    Args:
        path: The path from the phone, with ``/`` between the names.

    Returns:
        False for a full path, ``..``, an empty name, a drive, a network path, a backslash, a stream, a device, a
        short name such as ``GIT~1``, a dot or space at the end of a name, a ``~`` at the start, and a path that is
        too long.
    """
    return len(path) <= MAX_PATH and not path.startswith("~") and all(map(_is_plain_name, path.split("/")))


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


def list_folder(root: Path, path: str = "", after: str | None = None) -> dict[str, Any]:
    """List one folder, folders first.

    Args:
        root: The real path of the approved folder.
        path: The path of the folder below it; empty for the approved folder.
        after: ``next`` of the page before.

    Returns:
        ``entries`` with at most :data:`PAGE_ENTRIES` names, and ``next`` when there are more.

    Raises:
        FileRefusedError: When the computer refuses the command.
    """
    start = None if after is None else _read_mark(after)
    with _opened(root, path) as top, top.below(path) as folder:
        _check_opened(folder.path, folder.descriptor)
        if not IS_WINDOWS:
            # A folder that gives its names but not its files would look empty. This look at itself needs the same right.
            os.stat(".", dir_fd=folder.descriptor)
        prefix = f"{path}/" if path else ""
        # A phone cannot send a longer path back.
        children = sorted((child for child in folder.children() if is_plain_path(prefix + child.name)), key=_order)
    if start is not None:
        children = [child for child in children if _order(child) > start]
    page = children[:PAGE_ENTRIES]
    entries = [
        {"name": child.name, "private": False}
        | ({"kind": "folder"} if child.is_dir else {"kind": "file", "size": child.size})
        for child in page
    ]
    return {"entries": entries, **({"next": _mark(page[-1])} if len(children) > PAGE_ENTRIES else {})}


def search_files(root: Path, query: str) -> dict[str, Any]:
    """Find files by name. A query with a ``/`` looks in the whole path below the folder.

    Args:
        root: The real path of the approved folder.
        query: A part of the name. Letter case does not matter.

    Returns:
        ``paths`` with at most :data:`MAX_RESULTS` paths. ``truncated`` tells that there can be more.

    Raises:
        FileRefusedError: When the computer refuses the command.
    """
    wanted = _folded(query.strip())
    if not wanted:
        raise FileRefusedError("invalid")
    paths: list[str] = []
    with _opened(root) as top, contextlib.closing(top.walk()) as walk:
        for path, child in itertools.islice(walk, FOLDER_ENTRIES_MAX):
            if not child.is_dir and wanted in _folded(path if "/" in wanted else child.name) and is_plain_path(path):
                if len(paths) == MAX_RESULTS:
                    return {"paths": paths, "truncated": True}
                paths.append(path)
        truncated = next(walk, None) is not None
    return {"paths": paths, "truncated": truncated}


def read_file(root: Path, path: str, offset: int = 0, version: str | None = None) -> dict[str, Any]:
    """Read one part of a file.

    Args:
        root: The real path of the approved folder.
        path: The path of the file below it.
        offset: ``next`` of the part before.
        version: ``version`` of the part before.

    Returns:
        ``kind`` (``text``, ``image`` or ``other``), ``size`` of the file, ``version``, ``data`` in base64url with at
        most :data:`FILE_PART_BYTES`, ``next`` when there is another part, ``media_type`` of an image, and ``cut``
        when the phone does not get the whole file. Text is UTF-8. Another file, and an image that is too large, have
        no data.

    Raises:
        FileRefusedError: When the computer refuses the command.
    """
    parent, _, name = path.rpartition("/")
    with _opened(root, path) as top, top.below(parent) as folder:
        child = folder.child(name)
        if child is None or child.is_dir:
            raise FileRefusedError("not_found")
        with os.fdopen(open_file(folder.descriptor, name), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise FileRefusedError("not_found")
            # On Windows, ``open_file`` compared the place of the open file. A second look at the name would follow a
            # link that took it since then, and send the user's login to the server that the link names.
            if not IS_WINDOWS:
                _check_opened(folder.path / name, file.fileno())
            now = _version(file)
            if (offset or version is not None) and version != now:
                raise FileRefusedError("changed")
            answer = _part(file, offset)
            if _version(file) != now:
                raise FileRefusedError("changed")
    return {**answer, "data": to_base64(answer["data"]), "version": now}


@contextlib.contextmanager
def _opened(root: Path, path: str = "") -> Generator[ListedFolder]:
    """Check a path, and open its approved folder.

    Args:
        root: The real path of the approved folder.
        path: The path below it.

    Yields:
        The open folder.

    Raises:
        FileRefusedError: When the computer refuses the path, or cannot do the work.
    """
    if path and not is_plain_path(path):
        raise FileRefusedError("private")
    try:
        # Windows would send the user's login to a server that a link leads to.
        check_links(root)
        if path and is_private_or_denied(root, path):
            raise FileRefusedError("private")
        with open_listed(root, _is_hidden) as top:
            _check_opened(root, top.descriptor)
            yield top
    except PermissionError as error:
        raise FileRefusedError("unreadable") from error
    except OSError as error:
        raise FileRefusedError("not_found") from error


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


def _mark(child: ListedChild) -> str:
    """Name the place of a child in its folder, for the next page.

    Args:
        child: The last child of a page.

    Returns:
        The mark.
    """
    return to_base64((("d" if child.is_dir else "f") + child.name).encode())


def _read_mark(mark: str) -> tuple[bool, str, str]:
    """Read a mark of :func:`_mark`.

    Args:
        mark: The mark from the phone.

    Returns:
        The sort key of the child that it names.

    Raises:
        FileRefusedError: ``invalid`` when no page gave this mark.
    """
    try:
        text = base64.urlsafe_b64decode(mark + "=" * (-len(mark) % 4)).decode()
    except ValueError as error:
        raise FileRefusedError("invalid") from error
    if text[:1] not in ("d", "f"):
        raise FileRefusedError("invalid")
    return _order(ListedChild(text[1:], text[0] == "d", 0))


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
        The answer of :func:`read_file` without the version, with the bytes of the part as ``data``.

    Raises:
        FileRefusedError: ``invalid`` when the offset is past the end.
    """
    size = os.fstat(file.fileno()).st_size
    media = sniff_media(file.read(64))
    if media is not None and media.kind == "image":
        kind, cut = "image", size > MAX_PICTURE_BYTES
        total = 0 if cut else size
        file.seek(min(offset, total))
        data = file.read(min(FILE_PART_BYTES, max(0, total - offset)))
    else:
        file.seek(0)
        text = _text(file.read(MAX_TEXT_BYTES), cut=size > MAX_TEXT_BYTES)
        kind = "other" if text is None else "text"
        shown = (text or "").encode()
        cut = text is not None and (size > MAX_TEXT_BYTES or len(shown) > MAX_TEXT_BYTES)
        # UTF-16 can grow in UTF-8. The end can be in the middle of a character.
        shown = shown[:MAX_TEXT_BYTES].decode(errors="ignore").encode()
        total, data = len(shown), shown[offset : offset + FILE_PART_BYTES]
    if offset and offset >= total:
        raise FileRefusedError("invalid")
    end = offset + len(data)
    return {
        "kind": kind,
        "size": size,
        "data": data,
        "cut": cut,
        **({"next": end} if end < total else {}),
        **({"media_type": media.mime_type} if media is not None and kind == "image" else {}),
    }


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


class Handler(GroupHandler):
    """Answer ``files.list``, ``files.search`` and ``files.read``. No command writes."""

    group = "files"

    def commands(self) -> Mapping[str, Run]:
        """Return the function of each command."""
        works: dict[str, Callable[[Path, dict[str, Any]], dict[str, Any]]] = {
            "files.list": lambda root, body: list_folder(root, body.get("path", ""), body.get("after")),
            "files.search": lambda root, body: search_files(root, body["query"]),
            "files.read": lambda root, body: read_file(root, body["path"], body.get("offset", 0), body.get("version")),
        }
        return {name: self._command(work) for name, work in works.items()}

    @staticmethod
    def _command(work: Callable[[Path, dict[str, Any]], dict[str, Any]]) -> Run:
        """Wrap the work of one command with the approved folder, the log and the refusals.

        Args:
            work: Gets the approved folder and the body.

        Returns:
            The function for the bridge.
        """

        def run(context: CommandContext) -> Result:
            """Do the work.

            Args:
                context: The command.

            Returns:
                The answer.

            Raises:
                LimitError: The policy approved no folder.
            """
            if context.folder is None:
                raise LimitError("folder")
            body = context.body
            # Before the work, so that the log also names a path that is refused. For a search it is the text.
            context.detail.update(folder=context.folder, path=body.get("path", body.get("query", "")))
            try:
                return Result(Code.OK, work(Path(context.folder), body))
            except FileRefusedError as error:
                if error.code == "private":
                    return Result(Code.NOT_ALLOWED, reason="private")
                return Result(Code.NOT_FOUND) if error.code == "not_found" else failed(error.code)

        return run
