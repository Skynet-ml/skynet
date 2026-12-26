"""Check a local folder path against the folders the user picked in the desktop app (SKY-1007).

The desktop main process writes every folder that the user picks or creates
to ``<local state dir>/picked-folders.json``, a JSON list of absolute paths.
The web page cannot write that file, so the local folder routes read only a
folder on the list or below an entry. The backend adds a folder to the list
only when the user approves the agent's ``use_folder`` call. It never adds the
home folder, a system root, ~/Library, a hidden home folder, or a path that a
link or ``..`` sends somewhere else.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

PICKED_FOLDERS_FILE = "picked-folders.json"
# The same bound as MAX_PICKED_FOLDERS in desktop/src/main/folders.ts.
MAX_PICKED_FOLDERS = 200
# A grant of one of these would open every folder of the user's, or the system, to the chat.
_BROAD_ROOTS = (
    "/",
    "/Users",
    "/Volumes",
    "/System",
    "/Library",
    "/Applications",
    "/private",
    "/etc",
    "/usr",
    "/bin",
    "/opt",
)
_DATA_VOLUME = "/system/volumes/data"


def _canonical(path: str | Path) -> str:
    """Return a path as the file system finds it, so a case or alias change names the same folder.

    Args:
        path: An absolute path.

    Returns:
        The real path, case-folded, without the APFS data-volume prefix.
    """
    real = os.path.realpath(path).casefold()
    if real == _DATA_VOLUME or real.startswith(_DATA_VOLUME + "/"):
        real = real[len(_DATA_VOLUME) :] or "/"
    return real


def is_broad_root(path: str | Path) -> bool:
    """Tell whether a folder is the home folder or a system root that the agent may not take.

    Args:
        path: The folder's absolute path.

    Returns:
        True for the home folder, ``/``, ``/Users``, ``/Volumes`` and the system folders.
    """
    canonical = _canonical(path)
    return canonical in {_canonical(root) for root in (*_BROAD_ROOTS, Path.home())}


def folder_refusal(path: str) -> str | None:
    """Check a folder that the agent asks for before the user sees its approval card.

    The card shows the path as the agent wrote it, and the grant stores the
    resolved folder. So a path that a link or ``..`` moves is refused: the user
    then approves exactly the folder that the chat gets.

    Args:
        path: The path from the agent's call.

    Returns:
        The reason for a refusal, or ``None`` when the folder may be offered.
    """
    if not Path(path).is_absolute():
        return "The path must be absolute, in the desktop app."
    try:
        resolved = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return "The path is not a folder."
    if not resolved.is_dir():
        return "The path is not a folder."
    if is_broad_root(resolved):
        return "The folder is too broad. Use the project folder inside it."
    if str(resolved) != (path.rstrip("/") or "/"):
        return f"The path goes through a link or '..'. Ask for the real folder: {resolved}"
    canonical, home = _canonical(resolved), _canonical(Path.home())
    if canonical.startswith(home + "/"):
        top = canonical[len(home) + 1 :].split("/")[0]
        # App data and hidden tool setup (keys, logins, shell files) are not project folders.
        if top == "library" or top.startswith("."):
            return "The folder holds app data or hidden setup. Use a project folder."
    return None


def _picked_roots(state_dir: str) -> list[Path]:
    """Read the picked folders, resolved.

    Args:
        state_dir: The desktop app's local state folder.

    Returns:
        The resolved absolute entries. A missing or damaged list gives none.
    """
    try:
        entries = json.loads((Path(state_dir) / PICKED_FOLDERS_FILE).read_text(encoding="utf-8"))
    # A deeply nested list makes the parser raise RecursionError.
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(entries, list):
        return []
    roots: list[Path] = []
    for entry in entries:
        if not isinstance(entry, str) or not Path(entry).is_absolute():
            continue
        try:
            roots.append(Path(entry).resolve())
        except (OSError, ValueError, RuntimeError):
            continue
    return roots


def is_picked(path: str | Path, state_dir: str) -> bool:
    """Tell whether a folder is a picked folder or below one, after both are resolved.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        True when the resolved path is a picked folder or inside one.
    """
    return picked_root(path, state_dir) is not None


def picked_root(path: str | Path, state_dir: str) -> Path | None:
    """Find the picked folder that allows a read of a folder.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        The outermost picked folder that is or holds the resolved path, or ``None``.
    """
    if not state_dir or not Path(path).is_absolute():
        return None
    try:
        resolved = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    roots = [root for root in _picked_roots(state_dir) if resolved.is_relative_to(root)]
    return min(roots, key=lambda root: len(root.parts), default=None)


def record_picked(path: str | Path, state_dir: str) -> Path:
    """Add a folder to the picked list as its newest entry, as the desktop app's ``recordPickedFolder`` does.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder.

    Returns:
        The resolved folder that the list now holds.

    Raises:
        ValueError: The state folder is empty, or :func:`folder_refusal` refuses the path.
    """
    if not state_dir:
        raise ValueError("The path must be absolute, in the desktop app.")
    # Check again: a link can change between the approval card and this write.
    if refusal := folder_refusal(str(path)):
        raise ValueError(refusal)
    resolved = Path(path).resolve()
    file = Path(state_dir) / PICKED_FOLDERS_FILE
    try:
        entries = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        entries = []
    kept = (
        [entry for entry in entries if isinstance(entry, str) and entry != str(resolved)]
        if isinstance(entries, list)
        else []
    )
    file.parent.mkdir(parents=True, exist_ok=True)
    # Write and rename, so a reader never sees a half-written list.
    tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps([*kept, str(resolved)][-MAX_PICKED_FOLDERS:]), encoding="utf-8")
    tmp.replace(file)
    return resolved
