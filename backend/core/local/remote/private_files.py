"""Placeholder for the shared check of private files. SKY-1739 owns this module and replaces it. [INTERNAL]"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from ...safe_paths import is_redirect
from ..folder_tree import is_private_name

_KEY_NAMES = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "id_*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
)


def is_private_file(folder: Path, path: str) -> bool:
    """Tell whether a phone may not see a file of a folder.

    Args:
        folder: The real path of the folder.
        path: The path of the file below it, with ``/`` between the parts. The file may be gone.

    Returns:
        True when a part of the path is a link, a private name or a key file. Letter case does not matter.
    """
    place = folder
    for name in path.split("/"):
        place /= name
        if is_private_name(name) or is_redirect(place):
            return True
        if any(fnmatchcase(name.lower(), pattern) for pattern in _KEY_NAMES):
            return True
    return False
