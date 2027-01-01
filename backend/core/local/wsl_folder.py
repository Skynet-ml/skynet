"""Copy a folder of the Linux system that runs the engine, so that a run on Windows can read it.

Windows can open such a folder by its own name for it, but it follows the links there in another way, and it shows
neither the execute bits nor names that differ only by case. So the Linux system itself lists the folder and packs the
files that a run reads, and Skynet reads a private copy. The copy has the same files and the same id as a folder on
this computer. Nothing writes to the folder in the Linux system.
"""

from __future__ import annotations

import atexit
import hashlib
import shlex
import shutil
import tarfile
import tempfile
import threading
import time
import weakref
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from ..config import settings
from . import wsl_engine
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

NOT_PICKED = (
    "Skynet reads only a folder that you picked in the app, in the Linux system that runs the chats. "
    "Pick the folder again. If you picked it, check that the Linux system starts."
)
_SILENT = "The Linux system did not give the files of the folder. Check that it starts, then try again."
_CHANGED = "The folder in the Linux system changed during the read, or one of its files cannot be read. Try again."
_TOO_LARGE = "The folder in the Linux system is too large for a run. Leave files out with a .gitignore file."
_LIST_SECONDS = 60.0
_FETCH_SECONDS = 600.0
_LIST_BYTES = 32 * 1024 * 1024
_TAR_BYTES = 1024 * 1024 * 1024
# Each page and each step of the setup agent asks for the folder, and each look at Linux takes time.
_FRESH_SECONDS = 10.0
_COPIES = 4
# A page that got the copy just before a newer one replaced it still reads it.
_GRACE_SECONDS = 30.0
_PREFIX = "wsl-folder-"
_OLD_SECONDS = 24 * 3600
# It follows the pack, with the exit code of ``tar``. A cut pack does not have it.
_DONE = b"\nskynet-tar-0\n"


@dataclass(eq=False)
class _Copy:
    """A copy that pages and agents read. Its files never change."""

    folder: Path
    version: str
    checked: float
    owners: weakref.WeakSet[object] = field(default_factory=weakref.WeakSet)


_lock = threading.Lock()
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
    if real is None or any(is_private_name(part) for part in real.split("/")[1:]):
        raise FolderTreeError(NOT_PICKED)
    return real


def _list(real: str) -> dict[str, list[str]]:
    """List a folder in the Linux system, without the folders that no run reads.

    Args:
        real: The real path.

    Returns:
        The paths below it: ``V`` the virtual environment markers, ``D`` the folders, ``F`` the regular files and
        ``X`` the executable ones.

    Raises:
        FolderTreeError: The Linux system did not answer, or the folder has too many files.
    """
    skipped = " -o ".join(f"-name {shlex.quote(name)}" for name in sorted(SKIPPED_DIRS))
    find = f"find . -type d \\( {skipped} \\) -prune -o"
    place = shlex.quote(real)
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
        raise FolderTreeError(_SILENT)
    found: dict[str, list[str]] = {}
    lines = answer.decode("utf-8", "surrogateescape").split("\0")
    for line in lines:
        # Each path starts with ``./``, so no file name can look like a mark.
        if line.startswith("./"):
            found[next(reversed(found))].append(line[2:])
        elif line in {"V", "D", "F", "X", "E"}:
            found[line] = []
    if "E" not in found:
        raise FolderTreeError(_TOO_LARGE)
    return found


def _can_copy(path: str) -> bool:
    """Tell whether Windows can write a path, and whether it keeps its meaning in the list for ``tar``.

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


def _fetch(real: str, files: Collection[str], target: Path) -> str:
    """Copy files out of the Linux system.

    Args:
        real: The real path of their folder.
        files: Their paths below it.
        target: An existing empty folder of this computer.

    Returns:
        The hash of their names and bytes.

    Raises:
        FolderTreeError: The Linux system did not give exactly these files.
        OSError: This computer cannot write the copy.
    """
    version = hashlib.sha256()
    if not files:
        return version.hexdigest()
    place = shlex.quote(real)
    names = "".join(f"./{name}\n" for name in sorted(files))
    script = (
        f'cd -- {place} && [ "$(pwd -P)" = {place} ] || exit 1\n'
        # No name can end the list, because each one starts with ``./``.
        f"{{ COPYFILE_DISABLE=1 tar -cf - -T - 2>/dev/null; printf '\\nskynet-tar-%s\\n' \"$?\"; }} <<'END' "
        f"| head -c {_TAR_BYTES}\n{names}END\n"
    )
    wanted = set(files)
    with tempfile.TemporaryFile(dir=target.parent) as pack:
        if wsl_engine._run(script, _FETCH_SECONDS, pack) is None:
            raise FolderTreeError(_SILENT)
        size = pack.seek(0, 2)
        pack.seek(max(0, size - len(_DONE)))
        if pack.read() != _DONE:
            raise FolderTreeError(_TOO_LARGE if size >= _TAR_BYTES else _CHANGED)
        pack.seek(0)
        try:
            with tarfile.open(fileobj=pack, mode="r:", encoding="utf-8") as members:
                for member in members:
                    name = member.name.removeprefix("./")
                    # A second name of the same file comes as a link to the first one, which must be in the copy.
                    first = member.linkname.removeprefix("./") if member.islnk() else None
                    if name not in wanted or not (member.isreg() or (first in files and first not in wanted)):
                        raise FolderTreeError(_CHANGED)
                    wanted.remove(name)
                    place_here = target.joinpath(*name.split("/"))
                    place_here.parent.mkdir(parents=True, exist_ok=True)
                    body = (
                        members.extractfile(member) if first is None else target.joinpath(*first.split("/")).open("rb")
                    )
                    if body is None:
                        raise FolderTreeError(_CHANGED)
                    version.update(f"{name}\0".encode())
                    with body, place_here.open("xb") as copy:
                        digest = hashlib.sha256()
                        while chunk := body.read(1024 * 1024):
                            digest.update(chunk)
                            copy.write(chunk)
                    version.update(digest.digest())
        except (tarfile.TarError, UnicodeError):
            raise FolderTreeError(_CHANGED) from None
    if wanted:
        raise FolderTreeError(_CHANGED)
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
        target.mkdir()
        ignore_files = [name for name in found["F"] if name.rpartition("/")[2] == GITIGNORE and _can_copy(name)]
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=_PREFIX) as scratch:
            _fetch(real, ignore_files, Path(scratch))
            ignores = {name.rpartition("/")[0]: Path(scratch, *name.split("/")).read_bytes() for name in ignore_files}
        venvs = {name.rpartition("/")[0] for name in found["V"]}
        folders, files = kept_paths(found["D"], found["F"], venvs, ignores)
        kept = [*folders, *files]
        seen: dict[str, str] = {}
        for name in kept:
            if not _can_copy(name):
                shown = name.encode("utf-8", "replace").decode()
                raise FolderTreeError(f"Windows cannot use the name {shown!r}. Rename it, or leave it out of the run.")
            if other := seen.get(name.casefold()):
                raise FolderTreeError(f"Windows cannot tell {other!r} from {name!r}. Rename one of them.")
            seen[name.casefold()] = name
        # The rules of a kept folder count also when they leave their own file out.
        kept_folders = {"", *folders}
        rules = [f"{folder}/{GITIGNORE}".lstrip("/") for folder in ignores if folder in kept_folders]
        version = _fetch(real, {*files, *rules}, target)
        for folder in folders:
            target.joinpath(*folder.split("/")).mkdir(parents=True, exist_ok=True)
        # The same listing as for a folder of this computer decides what a run reads, so the copy must agree with it.
        if {str(entry["path"]) for entry in folder_entries(target, None)[0]} != set(kept):
            raise FolderTreeError(_CHANGED)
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
        home = Path(tempfile.mkdtemp(dir=state, prefix=_PREFIX))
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
        raise FolderTreeError(NOT_PICKED)
    with _lock:
        home = _home()
        _sweep()
        known = _copies.pop(key, None)
        if known and known.folder.is_dir() and time.monotonic() - known.checked < _FRESH_SECONDS:
            _copies[key] = known
            return known.folder
        target = Path(tempfile.mkdtemp(dir=home)) / (key.rpartition("/")[2] if _can_copy(key[1:]) else "folder")
        try:
            version = copy_to(path, target)
        except BaseException:
            shutil.rmtree(target.parent, ignore_errors=True)
            if known:
                _retire(known)
            raise
        if known and known.folder.is_dir() and known.version == version:
            _drop(_Copy(target, version, 0))
            known.checked = time.monotonic()
        else:
            if known:
                _retire(known)
            known = _Copy(target, version, time.monotonic())
        _copies[key] = known
        while len(_copies) > _COPIES:
            _retire(_copies.pop(next(iter(_copies))))
        return known.folder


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


def _sweep() -> None:
    """Remove each retired copy that no reader needs."""
    for copy in list(_retired):
        if not copy.owners and time.monotonic() - copy.checked >= _GRACE_SECONDS:
            _retired.remove(copy)
            _drop(copy)


def _drop(copy: _Copy) -> None:
    """Remove a copy of :func:`local_copy` and its private parent.

    Args:
        copy: The copy.
    """
    forget(copy.folder)
    shutil.rmtree(copy.folder.parent, ignore_errors=True)
