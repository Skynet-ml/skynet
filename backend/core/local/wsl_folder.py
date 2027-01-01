"""Copy a folder of the Linux system that runs the engine, so that a run on Windows can read it.

Windows can open such a folder by its own name for it, but it follows the links there in another way, and it shows
neither the execute bits nor names that differ only by case. So the Linux system itself lists the folder and sends the
files that a run reads, and Skynet reads a private copy. The copy has the same files and the same id as a folder on
this computer. Nothing writes to the folder in the Linux system.
"""

from __future__ import annotations

import atexit
import hashlib
import shlex
import shutil
import tempfile
import threading
import time
import weakref
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from ..config import settings
from ..i18n_keys import I18nKey
from . import wsl_engine, wsl_files
from .folder_tree import (
    GITIGNORE,
    SKIPPED_DIRS,
    VENV_MARKER,
    FolderTreeError,
    folder_entries,
    is_private_name,
    kept_paths,
    set_executables,
)
from .picked_folders import engine_path
from .wsl_home import _BAD_NAME

# The code that the pages translate, and the text for an agent and for the log of a run.
NOT_PICKED = (
    I18nKey.LOCAL_FOLDER_NOT_PICKED,
    "Skynet reads only a folder that you picked in the app, in the Linux system that runs the chats. "
    "Pick the folder again.",
)
_SILENT = (
    I18nKey.LOCAL_WSL_SILENT,
    "The Linux system did not give the files of the folder. Check that it starts, then try again.",
)
_CHANGED = (
    I18nKey.LOCAL_WSL_FOLDER_CHANGED,
    "The folder in the Linux system changed during the read, or one of its files cannot be read. Try again.",
)
_TOO_LARGE = (
    I18nKey.LOCAL_WSL_FOLDER_TOO_LARGE,
    "The folder in the Linux system is too large for a run. Leave files out with a .gitignore file.",
)
_RULES_TOO_LARGE = (
    I18nKey.LOCAL_WSL_RULES_TOO_LARGE,
    "The .gitignore files in the folder of the Linux system are too large. Make them smaller than 1 MB in total.",
)
_SLOW = (
    I18nKey.LOCAL_WSL_FOLDER_SLOW,
    "Linux took too long to read the folder. Try again. If it happens again, leave large files out with a "
    ".gitignore file.",
)
_LIST_SECONDS = 60.0
_FETCH_SECONDS = 600.0
_LIST_BYTES = 32 * 1024 * 1024
_FETCH_BYTES = 1024 * 1024 * 1024
# The folders and files of a copy. Empty ones have no bytes, but each uses the disk and memory of Windows. The Linux
# kernel has about 100,000. At the limit, records of 1 KiB and blocks of 4 KiB add about 1 GiB to the bytes of the files.
_MOST_ENTRIES = 200_000
# All ``.gitignore`` files together, because their rules stay in memory.
_IGNORE_BYTES = 1024 * 1024
# Each page and each step of the setup agent asks for the folder, and each look at Linux takes time.
_FRESH_SECONDS = 10.0
_COPIES = 4
# A page that got the copy just before a newer one replaced it still reads it.
_GRACE_SECONDS = 30.0
_PREFIX = "wsl-folder-"
_OLD_SECONDS = 24 * 3600


class WslFolderError(FolderTreeError):
    """Explain why a run cannot read a folder of the Linux system.

    Attributes:
        code: The reason, as the pages know it.
        params: The names in the text of the reason.
    """

    def __init__(self, code: I18nKey, text: str, **params: str) -> None:
        """Keep the reason.

        Args:
            code: The reason, as the pages know it.
            text: The reason in English.
            **params: The names in the text of the reason.
        """
        super().__init__(text)
        self.code, self.params = code, params


@dataclass(eq=False)
class _Copy:
    """A copy that pages and agents read. Its files never change."""

    folder: Path
    version: str
    checked: float
    owners: weakref.WeakSet[object] = field(default_factory=weakref.WeakSet)


# For the lists below only. A copy takes minutes, so each folder has a lock of its own for it.
_lock = threading.Lock()
_turns: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()
_copies: dict[str, _Copy] = {}
_homes: list[Path] = []
# Copies that a newer one replaced, which a reader can still use.
_retired: list[_Copy] = []


def checked(path: str) -> str:
    """Check that a run may read a folder of the Linux system.

    Args:
        path: The Linux path, or the name that Windows gives to it.

    Returns:
        The real path in the Linux system.

    Raises:
        FolderTreeError: The user did not pick the folder, or the Linux system does not answer.
    """
    linux = wsl_engine.linux_path(path)
    real = engine_path(linux, settings.local_state_dir) if linux else None
    if linux and real is None and wsl_engine._run("exit 0\n") is None:
        raise WslFolderError(*_SILENT)
    if real is None or any(is_private_name(part) for part in real.split("/")[1:]):
        raise WslFolderError(*NOT_PICKED)
    return real


def _no_answer(started: float, limit: float) -> WslFolderError:
    """Tell a Linux system that does not answer from a folder that takes too long.

    Args:
        started: When the read started.
        limit: How long it could take.

    Returns:
        The reason to raise.
    """
    late = time.monotonic() - started >= limit
    return WslFolderError(*(_SLOW if late and wsl_engine._run("exit 0\n") is not None else _SILENT))


def _list(real: str) -> dict[str, list[str]]:
    """List a folder in the Linux system, without the folders that no run reads.

    Args:
        real: The real path.

    Returns:
        The paths below it: ``V`` the virtual environment markers, ``D`` the folders, ``F`` the regular files and
        ``X`` the executable ones.

    Raises:
        FolderTreeError: The Linux system did not answer in time, or the folder has too many files.
    """
    skipped = " -o ".join(f"-name {shlex.quote(name)}" for name in sorted(SKIPPED_DIRS))
    find = f"find . -type d \\( {skipped} \\) -prune -o"
    place = shlex.quote(real)
    started = time.monotonic()
    answer = wsl_engine._run(
        # The folder itself must still be the checked one, and not a new link.
        f'cd -- {place} && [ "$(pwd -P)" = {place} ] || exit 1\n'
        "{\n"
        f"printf 'V\\0'; {find} -name {VENV_MARKER} -print0\n"
        f"printf 'D\\0'; {find} -type d -print0\n"
        f"printf 'F\\0'; {find} -type f -print0\n"
        f"printf 'X\\0'; {find} -type f \\( -perm -100 -o -perm -010 -o -perm -001 \\) -print0\n"
        "printf 'E\\0'\n"
        f"}} 2>/dev/null | head -c {_LIST_BYTES}\n",
        _LIST_SECONDS,
    )
    if answer is None:
        raise _no_answer(started, _LIST_SECONDS)
    found: dict[str, list[str]] = {}
    lines = answer.decode("utf-8", "surrogateescape").split("\0")
    for line in lines:
        # Each path starts with ``./``, so no file name can look like a mark.
        if line.startswith("./"):
            found[next(reversed(found))].append(line[2:])
        elif line in {"V", "D", "F", "X", "E"}:
            found[line] = []
    if "E" not in found:
        raise WslFolderError(*_TOO_LARGE)
    return found


def _can_copy(path: str) -> bool:
    """Tell whether Windows can write a path, and whether it keeps its meaning on the way.

    Args:
        path: The ``/``-joined path below the folder.

    Returns:
        False also for a name that is not UTF-8.
    """
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return not any(_BAD_NAME.search(part) for part in path.split("/"))


def _fetch(
    real: str, files: Collection[str], target: Path, most: int, too_large: tuple[I18nKey, str] = _TOO_LARGE
) -> str:
    """Copy files out of the Linux system.

    Args:
        real: The real path of their folder.
        files: Their paths below it.
        target: An existing empty folder of this computer.
        most: The most bytes of all files together.
        too_large: The reason to give above that.

    Returns:
        The hash of their names and bytes.

    Raises:
        FolderTreeError: The Linux system did not give exactly these files.
        OSError: This computer cannot write the copy.
    """
    version = hashlib.sha256()
    if not files:
        return version.hexdigest()
    names = sorted(files)
    started = time.monotonic()
    try:
        for found in wsl_files.read([f"{real}/{name}" for name in names], most, _FETCH_SECONDS, target.parent):
            if found.kind != "file":
                raise WslFolderError(*_CHANGED)
            name, digest = names[found.index], hashlib.sha256()
            place = target.joinpath(*name.split("/"))
            place.parent.mkdir(parents=True, exist_ok=True)
            with place.open("xb") as copy:
                for chunk in found.content:
                    digest.update(chunk)
                    copy.write(chunk)
            version.update(f"{name}\0".encode() + digest.digest())
    except wsl_files.SilentError:
        raise _no_answer(started, _FETCH_SECONDS) from None
    except wsl_files.TooLargeError:
        raise WslFolderError(*too_large) from None
    except wsl_files.ChangedError:
        raise WslFolderError(*_CHANGED) from None
    return version.hexdigest()


def copy_to(path: str, target: Path) -> str:
    """Copy the files that a run reads from a folder of the Linux system. Blocking.

    Args:
        path: The Linux path, or the name that Windows gives to it.
        target: The folder to create on this computer. :func:`forget` removes it.

    Returns:
        The version of the copy: equal for equal folders.

    Raises:
        FolderTreeError: The folder cannot be read, or Windows cannot hold an exact copy of it.
        OSError: This computer cannot write the copy.
    """
    real = checked(path)
    found = _list(real)
    try:
        ignore_files = [name for name in found["F"] if name.rpartition("/")[2] == GITIGNORE and _can_copy(name)]
        if len(ignore_files) > _MOST_ENTRIES:
            raise WslFolderError(*_TOO_LARGE)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=_PREFIX) as scratch:
            _fetch(real, ignore_files, Path(scratch), _IGNORE_BYTES, _RULES_TOO_LARGE)
            ignores = {name.rpartition("/")[0]: Path(scratch, *name.split("/")).read_bytes() for name in ignore_files}
        venvs = {name.rpartition("/")[0] for name in found["V"]}
        folders, files = kept_paths(found["D"], found["F"], venvs, ignores)
        kept = [*folders, *files]
        # The rules of a kept folder count also when they leave their own file out.
        kept_folders = {"", *folders}
        rules = [f"{folder}/{GITIGNORE}".lstrip("/") for folder in ignores if folder in kept_folders]
        if len({*kept, *rules}) > _MOST_ENTRIES:
            raise WslFolderError(*_TOO_LARGE)
        seen: dict[str, str] = {}
        for name in kept:
            if not _can_copy(name):
                shown = name.encode("utf-8", "replace").decode()
                raise WslFolderError(
                    I18nKey.LOCAL_WSL_NAME_REFUSED,
                    f"Windows cannot use the name {shown!r}. Rename it, or leave it out of the run.",
                    name=shown,
                )
            if other := seen.get(name.casefold()):
                raise WslFolderError(
                    I18nKey.LOCAL_WSL_NAMES_EQUAL,
                    f"Windows cannot tell {other!r} from {name!r}. Rename one of them.",
                    name=name,
                    other=other,
                )
            seen[name.casefold()] = name
        target.mkdir()
        version = _fetch(real, {*files, *rules}, target, _FETCH_BYTES)
        for folder in folders:
            target.joinpath(*folder.split("/")).mkdir(parents=True, exist_ok=True)
        # The same listing as for a folder of this computer decides what a run reads, so the copy must agree with it.
        if {str(entry["path"]) for entry in folder_entries(target, None)[0]} != set(kept):
            raise WslFolderError(*_CHANGED)
        programs = set(files).intersection(found["X"])
        set_executables(target, programs)
    except BaseException:
        forget(target)
        raise
    return hashlib.sha256("\0".join([version, *sorted(kept), "", *sorted(programs)]).encode()).hexdigest()


def forget(target: Path) -> None:
    """Remove a copy from this computer.

    Args:
        target: The folder of the copy.
    """
    set_executables(target, None)
    shutil.rmtree(target, ignore_errors=True)


def _home() -> Path:
    """Give the folder of this process for its copies.

    Returns:
        A private folder that goes away with the process.

    Raises:
        OSError: This computer cannot create it.
    """
    if not _homes or not _homes[0].is_dir():
        state = Path(settings.local_state_dir)
        for old in state.glob(f"{_PREFIX}*"):
            # A process that ended by force left it. A younger one can be in use by another process.
            if time.time() - old.lstat().st_mtime > _OLD_SECONDS:
                shutil.rmtree(old, ignore_errors=True)
        home = wsl_files.long_path(Path(tempfile.mkdtemp(dir=state, prefix=_PREFIX)))
        atexit.register(shutil.rmtree, home, ignore_errors=True)
        _homes[:] = [home]
        _copies.clear()
        _retired.clear()
    return _homes[0]


def local_copy(path: str) -> Path:
    """Give a copy of a folder of the Linux system that pages and agents can read. Blocking.

    Args:
        path: The Linux path, or the name that Windows gives to it.

    Returns:
        The copy. It stays the same while the folder does not change.

    Raises:
        FolderTreeError: See :func:`copy_to`.
        OSError: This computer cannot write the copy.
    """
    key = wsl_engine.linux_path(path)
    if key is None or not settings.local_state_dir:
        raise WslFolderError(*NOT_PICKED)
    with _lock:
        turn = _turns.setdefault(key, threading.Lock())
    with turn:
        with _lock:
            home, old = _home(), _sweep()
            known = _copies.pop(key, None)
            if known:
                # Its readers can still hold it while the folder is read again.
                _copies[key] = known
        for copy in old:
            _drop(copy)
        if known and known.folder.is_dir() and time.monotonic() - known.checked < _FRESH_SECONDS:
            return known.folder
        target = Path(tempfile.mkdtemp(dir=home)) / (key.rpartition("/")[2] if _can_copy(key[1:]) else "folder")
        try:
            version = copy_to(path, target)
        except BaseException:
            shutil.rmtree(target.parent, ignore_errors=True)
            with _lock:
                if known := _copies.pop(key, None):
                    _retire(known)
            raise
        fresh = _Copy(target, version, time.monotonic())
        with _lock:
            # Another folder can have taken its place during the read.
            known = _copies.pop(key, None)
            is_same = known is not None and known.folder.is_dir() and known.version == version
            if known and is_same:
                known.checked = fresh.checked
            elif known:
                _retire(known)
            _copies[key] = current = known if known and is_same else fresh
            while len(_copies) > _COPIES:
                _retire(_copies.pop(next(iter(_copies))))
        if is_same:
            _drop(fresh)
        return current.folder


def hold(folder: Path, owner: object) -> None:
    """Keep a copy of :func:`local_copy` for as long as its reader exists.

    Args:
        folder: The copy.
        owner: The reader, for example the browser of an agent's turn.
    """
    with _lock:
        for copy in (*_copies.values(), *_retired):
            if copy.folder == folder:
                copy.owners.add(owner)


def _retire(copy: _Copy) -> None:
    """Mark a copy for removal when no reader needs it.

    Args:
        copy: The copy, out of :data:`_copies`.
    """
    copy.checked = time.monotonic()
    _retired.append(copy)


def _sweep() -> list[_Copy]:
    """Take out each retired copy that no reader needs.

    Returns:
        The copies to remove from the disk, which can take long.
    """
    old = [one for one in _retired if not one.owners and time.monotonic() - one.checked >= _GRACE_SECONDS]
    _retired[:] = [one for one in _retired if one not in old]
    return old


def _drop(copy: _Copy) -> None:
    """Remove a copy of :func:`local_copy` and its private parent.

    Args:
        copy: The copy.
    """
    forget(copy.folder)
    shutil.rmtree(copy.folder.parent, ignore_errors=True)
