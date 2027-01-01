"""Check a local folder path against the folders the user picked in the desktop app (SKY-1007).

The desktop main process writes every folder that the user picks or creates
to ``<local state dir>/picked-folders.json``, a JSON list of absolute paths.
The web page cannot write that file, so the local folder routes read only a
folder on the list or below an entry. The backend adds a folder to the list
only when the user approves the agent's ``use_folder`` call, or chooses the
folder in a browser that used a pairing link. It never adds the
home folder, a system root, ~/Library, a hidden home folder, or a path that a
link or ``..`` sends somewhere else. On Windows it also never adds a drive
root, a system folder or ``AppData``, nor a folder in one of them.

One more folder is open without a pick: the chat engine's own folder for the
chats that have no project. Nothing else in the engine's data folder is.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path, PureWindowsPath

from ..config import settings
from ..platform_compat import IS_WINDOWS
from ..safe_paths import check_links, replace_file
from . import wsl_engine

PICKED_FOLDERS_FILE = "picked-folders.json"
# The Git worktrees of picked projects that a chat works in: ``{worktree: project folder}``.
WORKTREE_FOLDERS_FILE = "worktree-folders.json"
# The names that WSL gave to folders that passed the check: ``{WSL path: the folder that passed}``.
WSL_FOLDERS_FILE = "wsl-folders.json"
# Windows has two names for the same share.
_WSL_HOSTS = ("wsl$", "wsl.localhost")
# The same name as in ``scratchFolderRoot`` of the chat engine. Each chat without a project gets a folder in it.
_ENGINE_SCRATCH = "scratch"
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
# Windows names its system and app data folders in these variables, because they can be on any drive.
_WINDOWS_CLOSED_VARIABLES = (
    "SystemRoot",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "ProgramData",
    "APPDATA",
    "LOCALAPPDATA",
)
# The usual places, for a process that starts without the variables.
_WINDOWS_CLOSED_NAMES = ("Windows", "Program Files", "Program Files (x86)", "ProgramData")
_worktrees_lock = threading.Lock()
_wsl_lock = threading.Lock()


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


def _windows_parts(path: str | Path) -> tuple[str, ...]:
    """Split a Windows path into parts that compare without case.

    Args:
        path: An absolute path.

    Returns:
        The parts of the real path, with the drive first.
    """
    return PureWindowsPath(_canonical(path)).parts


def _windows_closed() -> list[tuple[str, ...]]:
    """List the Windows folders that hold the system, the programs and the data of the apps.

    Returns:
        The parts of each folder.
    """
    drive = os.environ.get("SYSTEMDRIVE") or "C:"
    named = [value for name in _WINDOWS_CLOSED_VARIABLES if (value := os.environ.get(name))]
    usual = [f"{drive}\\{name}" for name in _WINDOWS_CLOSED_NAMES]
    return [_windows_parts(folder) for folder in (*named, *usual, Path.home() / "AppData")]


def _windows_is_broad(path: str | Path) -> bool:
    """Tell whether a Windows folder is or holds the home folder, a system folder or a whole drive.

    Args:
        path: The folder's absolute path.

    Returns:
        True also for ``C:\\Users`` and for the profile folder of another user.
    """
    parts = _windows_parts(path)
    users = _windows_parts(f"{os.environ.get('SYSTEMDRIVE') or 'C:'}\\Users")
    kept = (_windows_parts(Path.home()), users, *_windows_closed())
    return len(parts) < 2 or parts[:-1] == users or any(folder[: len(parts)] == parts for folder in kept)


def _holds_app_data(path: str | Path) -> bool:
    """Tell whether a folder is in the part of the home folder that holds app data or hidden tool setup.

    Args:
        path: The folder's absolute path.

    Returns:
        True for ``~/Library``, each hidden folder in the home folder, and the folders below them. On Windows, also
        for ``AppData``, the system folders and the program folders.
    """
    if IS_WINDOWS:
        parts, home = _windows_parts(path), _windows_parts(Path.home())
        if any(parts[: len(folder)] == folder for folder in _windows_closed()):
            return True
        return len(parts) > len(home) and parts[: len(home)] == home and parts[len(home)].startswith(".")
    canonical, home = _canonical(path), _canonical(Path.home())
    if not canonical.startswith(home + "/"):
        return False
    top = canonical[len(home) + 1 :].split("/")[0]
    return top == "library" or top.startswith(".")


def is_broad_root(path: str | Path) -> bool:
    """Tell whether a folder is the home folder or a system root that the agent may not take.

    Args:
        path: The folder's absolute path.

    Returns:
        True for the home folder, ``/``, ``/Users``, ``/Volumes`` and the system folders. On Windows, see
        :func:`_windows_is_broad`.
    """
    if IS_WINDOWS:
        return _windows_is_broad(path)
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
        # Before ``resolve`` follows a link: Windows would send the user's login to the server that it leads to.
        check_links(path)
        resolved = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return "The path is not a folder."
    if not resolved.is_dir():
        return "The path is not a folder."
    if is_broad_root(resolved):
        return "The folder is too broad. Use the project folder inside it."
    # Windows gives the real path in the case on the disk, so there only another name is a move.
    moved = (
        PureWindowsPath(path) != PureWindowsPath(resolved) if IS_WINDOWS else str(resolved) != (path.rstrip("/") or "/")
    )
    if moved:
        return f"The path goes through a link or '..'. Ask for the real folder: {resolved}"
    # App data and hidden tool setup (keys, logins, shell files) are not project folders.
    if _holds_app_data(resolved):
        return "The folder holds app data or hidden setup. Use a project folder."
    return None


def _picked_entries(state_dir: str) -> list[str]:
    """Read the picked folders as the desktop app wrote them.

    Args:
        state_dir: The desktop app's local state folder.

    Returns:
        The entries. A missing or damaged list gives none.
    """
    try:
        entries = json.loads((Path(state_dir) / PICKED_FOLDERS_FILE).read_text(encoding="utf-8"))
    # A deeply nested list makes the parser raise RecursionError.
    except (OSError, ValueError, RecursionError):
        return []
    return [entry for entry in entries if isinstance(entry, str)] if isinstance(entries, list) else []


def _picked_roots(state_dir: str) -> list[Path]:
    """Read the picked folders, resolved.

    Args:
        state_dir: The desktop app's local state folder.

    Returns:
        The resolved absolute entries. A missing or damaged list gives none.
    """
    roots: list[Path] = []
    for entry in _picked_entries(state_dir):
        if not Path(entry).is_absolute():
            continue
        try:
            check_links(entry)
            roots.append(Path(entry).resolve())
        except (OSError, ValueError, RuntimeError):
            continue
    return [*roots, *_worktree_roots(state_dir, roots)]


def _folder_map(state_dir: str, name: str) -> dict[str, str]:
    """Read a file that gives each folder the folder that opens it.

    Args:
        state_dir: The desktop app's local state folder.
        name: The file's name.

    Returns:
        The folders. A missing or damaged file gives none.
    """
    try:
        data = json.loads((Path(state_dir) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {path: opener for path, opener in data.items() if isinstance(opener, str)}


def _write_folder_map(state_dir: str, name: str, entries: dict[str, str]) -> None:
    """Replace a file that :func:`_folder_map` reads. The caller holds the lock of the file.

    Args:
        state_dir: The desktop app's local state folder.
        name: The file's name.
        entries: The folders.
    """
    file = Path(state_dir) / name
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(entries), encoding="utf-8")
    replace_file(tmp, file)


def _worktree_roots(state_dir: str, picked: list[Path]) -> list[Path]:
    """List the worktrees whose project the user picked.

    Args:
        state_dir: The desktop app's local state folder.
        picked: The resolved picked folders.

    Returns:
        The worktrees. When the project leaves the picked list, its worktrees close too.
    """
    roots = []
    for path, project in _folder_map(state_dir, WORKTREE_FOLDERS_FILE).items():
        try:
            check_links(path)
            real, home = Path(path).resolve(), Path(project)
        except (OSError, ValueError, RuntimeError):
            continue
        # The file holds real paths, so a worktree that became a link leads somewhere else now.
        if str(real) == path and any(home.is_relative_to(root) for root in picked):
            roots.append(real)
    return roots


def _scratch_roots() -> list[Path]:
    """Give the chat engine's own folder for the chats that have no project.

    Returns:
        The folder, or nothing when there is no engine data folder, or when the folder is a link: a link could open
        any other folder.
    """
    if not settings.engine_data_dir or not Path(settings.engine_data_dir).is_absolute():
        return []
    try:
        check_links(settings.engine_data_dir)
        folder = Path(settings.engine_data_dir).resolve() / _ENGINE_SCRATCH
        check_links(folder)
        return [folder] if folder.resolve() == folder else []
    except (OSError, ValueError, RuntimeError):
        return []


def record_worktree(path: str | Path, project: str | Path, state_dir: str) -> None:
    """Open a project's worktree to the chats, for as long as the project itself is picked.

    Args:
        path: The worktree, which the caller checked against Git's list.
        project: The project folder.
        state_dir: The desktop app's local state folder.
    """
    with _worktrees_lock:
        known = _folder_map(state_dir, WORKTREE_FOLDERS_FILE)
        entries = {folder: home for folder, home in known.items() if Path(folder).is_dir()}
        entries[str(Path(path).resolve())] = str(Path(project).resolve())
        _write_folder_map(state_dir, WORKTREE_FOLDERS_FILE, entries)


def _wsl_key(path: str) -> str | None:
    """Give the one spelling of a folder in WSL that the checks compare.

    Args:
        path: The path as Windows names it.

    Returns:
        The path with one host name and no case in the name of the Linux system. ``None`` when the path is not in WSL
        or has a part that can lead somewhere else.
    """
    # Linux tells folders apart by case, so the rest of the path keeps its case.
    parts = path.replace("/", "\\").removesuffix("\\").split("\\")
    if len(parts) < 4 or parts[:2] != ["", ""] or parts[2].casefold() not in _WSL_HOSTS or "\0" in path:
        return None
    if any(part in {"", ".", ".."} for part in parts[3:]):
        return None
    return "\\".join(["", "", "wsl.localhost", parts[3].casefold(), *parts[4:]])


def is_picked_for_wsl(path: str, state_dir: str) -> bool:
    """Tell whether the engine in a Linux system may open a folder.

    A link in WSL can lead to any folder, and a look at it from here would start the Linux system. So a WSL folder
    passes only as the exact folder that the user picked, not as a folder below it.

    Args:
        path: A Windows folder, or a folder in WSL as Windows names it.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        True for a picked folder, and for the WSL name of a folder that is still picked.
    """
    key = _wsl_key(path)
    if key is None:
        return is_picked(path, state_dir)
    if not state_dir:
        return False
    if any(_wsl_key(entry) == key for entry in _picked_entries(state_dir)):
        return True
    opener = _folder_map(state_dir, WSL_FOLDERS_FILE).get(key)
    return opener is not None and is_picked(opener, state_dir)


def record_wsl_folder(path: str, opener: str, state_dir: str) -> None:
    """Keep the WSL name of a Windows folder, which the chat sends in place of the folder from then on.

    Args:
        path: The name that the engine gave.
        opener: The folder that passed :func:`is_picked_for_wsl`.
        state_dir: The desktop app's local state folder.
    """
    key = _wsl_key(path)
    # A WSL folder opens only itself, so its name needs no entry.
    if key is None or _wsl_key(opener) is not None:
        return
    with _wsl_lock:
        entries = _folder_map(state_dir, WSL_FOLDERS_FILE)
        entries.pop(key, None)
        entries[key] = opener
        _write_folder_map(state_dir, WSL_FOLDERS_FILE, dict(list(entries.items())[-MAX_PICKED_FOLDERS:]))


def is_picked(path: str | Path, state_dir: str) -> bool:
    """Tell whether a folder is a picked folder, the engine's scratch folder or below one, after both are resolved.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        True when the resolved path is one of these folders or inside one.
    """
    return picked_root(path, state_dir) is not None


def picked_root(path: str | Path, state_dir: str) -> Path | None:
    """Find the picked folder that allows a read of a folder.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        The outermost picked or scratch folder that is or holds the resolved path, or ``None``.
    """
    if not state_dir or not Path(path).is_absolute():
        return None
    try:
        check_links(path)
        resolved = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    roots = [root for root in (*_picked_roots(state_dir), *_scratch_roots()) if resolved.is_relative_to(root)]
    return min(roots, key=lambda root: len(root.parts), default=None)


def _wsl_is_picked(real: str, state_dir: str) -> bool:
    """Tell whether a real Linux path is a picked folder of the engine's Linux system or below one.

    Args:
        real: A path from :func:`wsl_engine.real_path`.
        state_dir: The desktop app's local state folder.

    Returns:
        True when an entry of the picked list is or holds the path.
    """
    key = _wsl_key(wsl_engine.windows_name(real))
    entries = filter(None, map(_wsl_key, _picked_entries(state_dir)))
    return key is not None and any(key == entry or key.startswith(f"{entry}\\") for entry in entries)


def engine_path(path: str, state_dir: str) -> str | None:
    """Check a path for the chat engine, where the engine runs, and give the path that it may open. Blocking.

    With the engine in WSL, a path is a Linux path. Only the Linux system can follow its links, so it gives the real
    path, and that path must be on the picked list. Skynet's own readers on Windows keep :func:`is_picked`.

    Args:
        path: The absolute path from the page.
        state_dir: The desktop app's local state folder; empty refuses every path.

    Returns:
        The path, with its links followed in WSL. ``None`` when the user did not pick it, and when WSL does not answer.
    """
    if not wsl_engine.is_on():
        return path if is_picked(path, state_dir) else None
    real = wsl_engine.real_path(path) if state_dir else None
    if real is None or _wsl_is_picked(real, state_dir):
        return real
    # A worktree of a picked project can be outside the project. The list comes from the repository that the folder
    # names, so an entry that an agent adds to the list of its project opens no other folder.
    main, *linked = wsl_engine.worktrees(real) or [""]
    inside = any(real == tree or real.startswith(f"{tree}/") for tree in linked)
    return real if inside and _wsl_is_picked(main, state_dir) else None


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
    replace_file(tmp, file)
    return resolved


def record_chosen(path: str, state_dir: str) -> Path:
    """Add a folder that the person chose in the folder list of a paired browser.

    That list shows a link under its own name, so a link is followed here. The folder that it leads to must pass
    :func:`folder_refusal`.

    Args:
        path: The folder's absolute path.
        state_dir: The desktop app's local state folder.

    Returns:
        The resolved folder that the list now holds.

    Raises:
        ValueError: As :func:`record_picked`.
        OSError: The folder is missing, or a link leads to a server.
        RuntimeError: The links go in a circle.
    """
    if not Path(path).is_absolute():
        raise ValueError("The path must be absolute, in the desktop app.")
    check_links(path)
    return record_picked(Path(path).resolve(strict=True), state_dir)
