"""Refuse links, private names and key files, for each feature that shows files to a phone (SKY-1739).

A path here is relative to an approved folder, with ``/`` between the parts. The
names compare without letter case, because the disks of macOS and Windows ignore it.
"""

from __future__ import annotations

import contextlib
import io
import re
import stat
import unicodedata

from ...safe_paths import StrPath, check_names, entry_mode, open_below, parent_of
from ..folder_tree import is_private_name

# ``.git-credentials`` holds a password in plain text, and ``_netrc`` is the Windows name of ``.netrc``.
_KEY_NAMES = frozenset({".ssh", ".aws", ".gnupg", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials"})
_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_DRIVE = re.compile(r"[A-Za-z]:")


class PrivateFileError(ValueError):
    """Say that a phone may not see a file."""


def is_private(name: str) -> bool:
    """Tell whether a phone may not see a file or folder with this name.

    Args:
        name: One part of a path.

    Returns:
        True for each :func:`~core.local.folder_tree.is_private_name`, a folder or file with keys or logins, a
        name that starts with ``id_``, and a key file by its ending.
    """
    # HFS+ ignores invisible format characters, so ".g<U+200C>it" opens ".git" there.
    plain = "".join(char for char in unicodedata.normalize("NFKC", name) if unicodedata.category(char) != "Cf")
    plain = plain.casefold()
    # Windows drops dots and spaces at the end, and reads ".env::$DATA" as ".env".
    return any(
        is_private_name(form) or form in _KEY_NAMES or form.startswith("id_") or form.endswith(_KEY_SUFFIXES)
        for form in (plain.rstrip(". "), plain.split(":", 1)[0].rstrip(". "))
    )


def check_path(root: StrPath, path: str) -> None:
    """Refuse a path that is not plain, has a private part, or goes through a link.

    The path may be missing, so that a caller can check a deleted file. A link can come after this check: to
    read a file, use :func:`open_shown`.

    Args:
        root: The real path of the approved folder.
        path: The path below it.

    Raises:
        PrivateFileError: The phone may not see this path.
    """
    parts = path.split("/")
    if not {"", ".", ".."}.isdisjoint(parts) or "\0" in path or "\\" in path or _DRIVE.match(path):
        raise PrivateFileError("The path is not a plain path in the folder.")
    if any(is_private(part) for part in parts):
        raise PrivateFileError("The path names a private file.")
    try:
        # On Windows this also refuses a second name of a file, such as "GIT~1".
        check_names(root, path)
        with contextlib.suppress(FileNotFoundError), parent_of(root, path) as (folder, name):
            if stat.S_ISLNK(entry_mode(folder, name)):
                raise PrivateFileError("The path is a link.")
    except OSError as exc:
        raise PrivateFileError("The path goes through a link or cannot be read.") from exc


def open_shown(root: StrPath, path: str) -> io.BufferedReader:
    """Open a file that a phone may see. No link can come in between the check and the read.

    Args:
        root: The real path of the approved folder.
        path: The path below it.

    Returns:
        The open file. The caller closes it.

    Raises:
        PrivateFileError: The phone may not see this path, or it is not a regular file.
    """
    check_path(root, path)
    try:
        return open_below(root, path)
    except OSError as exc:
        raise PrivateFileError("The file cannot be read.") from exc
