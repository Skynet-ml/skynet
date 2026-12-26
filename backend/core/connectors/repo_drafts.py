"""Write a repository run's draft files over its tree, in the trusted parent.

The setup agent and the user change repository files in the setup draft. The
run request carries them as ``target.repo.draft_files``. Every place that
rebuilds the run's tree from its pinned commit writes them over it, so the
run, the served version, the download and the published branch all start
from the same tree. The user's repository stays unchanged until a publish.
A Mac app run can also carry ``draft_deleted``: the folder files its setup
deleted, which the same places remove (SKY-997).
"""

from __future__ import annotations

import contextlib
import io
import os
import posixpath
import stat
import tarfile
import tempfile
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path

from ..models.blackbox import clean_draft_path, path_inside
from ..platform_compat import IS_WINDOWS
from ..safe_paths import (
    check_names,
    create_file,
    entry_mode,
    is_redirect,
    list_names,
    parent_of,
    remove_file,
    remove_folder,
    set_mode,
)

# Compressed tree ceiling: the tree crosses into each sandbox as base64 text.
# It lives here, not in ``github_repo``, as that module imports this one.
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024


class DraftFileError(ValueError):
    """A draft file cannot be written over the repository's tree."""


def clean_drafts(drafts: Mapping[str, str] | None) -> dict[str, str]:
    """Check every draft path again, as a stored payload can be older than the request rule.

    Args:
        drafts: Repository path to file text; ``None`` for none.

    Returns:
        The drafts under their clean paths.

    Raises:
        DraftFileError: When a path fails :func:`~core.models.blackbox.clean_draft_path`,
            or one draft file lies under another.
    """
    cleaned: dict[str, str] = {}
    for raw, text in (drafts or {}).items():
        try:
            cleaned[clean_draft_path(str(raw))] = str(text)
        except ValueError as error:
            raise DraftFileError(str(error)) from None
    for path in cleaned:
        if path_inside(path, [other for other in cleaned if other != path]):
            raise DraftFileError(f"{path} lies under another draft file, so it cannot be written.")
    return cleaned


def clean_deleted(deleted: Iterable[str], files: Mapping[str, str]) -> list[str]:
    """Check every deleted draft path again, as a stored payload can be older than the request rule.

    Args:
        deleted: The paths the draft deletes.
        files: The clean draft files.

    Returns:
        The clean paths, each once.

    Raises:
        DraftFileError: When a path fails :func:`~core.models.blackbox.clean_draft_path`,
            or a draft file has the same path.
    """
    cleaned: list[str] = []
    for raw in deleted:
        try:
            path = clean_draft_path(str(raw))
        except ValueError as error:
            raise DraftFileError(str(error)) from None
        # A nested pair is a file swapped with a folder; the deletes go first, so it is no conflict.
        if path in files:
            raise DraftFileError(f"{path} is both written and deleted, so it cannot be changed.")
        if path not in cleaned:
            cleaned.append(path)
    return cleaned


def apply_to_archive(
    archive: Path,
    drafts: Mapping[str, str] | None,
    readonly_paths: Iterable[str] = (),
    max_bytes: int = MAX_ARCHIVE_BYTES,
    deleted: Iterable[str] = (),
) -> None:
    """Write the draft files over a packed tree, and remove the deleted ones, in place.

    A draft replaces the text of an existing regular file and keeps its mode,
    or adds a new file. It never follows a link: a draft whose path, or a
    folder above it, is a link or a file in the tree is refused. A deleted
    path that the tree does not hold is no error. The deletes apply first, so
    a draft can replace a deleted file with a folder, or a folder that the
    deletes empty with a file.

    Args:
        archive: The ``tree.tgz`` that :func:`~.github_repo.fetch_snapshot` packed.
        drafts: Repository path to file text; ``None`` or empty leaves the archive as it is.
        readonly_paths: Submodule and Git LFS paths, which a draft cannot change.
        max_bytes: The compressed size the patched tree must stay within.
        deleted: The paths the draft deletes.

    Raises:
        DraftFileError: When a draft path is invalid, read-only, or meets a
            link, a folder or a file where it needs the other kind, when a
            deleted path is read-only or not a regular file, or the patched
            tree is larger than ``max_bytes``.
    """
    files = clean_drafts(drafts)
    gone = clean_deleted(deleted, files)
    if not files and not gone:
        return
    readonly = tuple(readonly_paths)
    with tarfile.open(archive) as source:
        members = {posixpath.normpath(member.name): member for member in source.getmembers()}
    for path in gone:
        existing = members.get(path)
        if _is_readonly(path, readonly) or (existing is not None and not existing.isreg()):
            raise DraftFileError(f"{path} is read-only, a link or a folder in the repository, so it cannot be deleted.")
    kept = _kept_members(members, gone)
    # The packed tree need not list a folder on its own, so its files name it.
    folders = {"/".join(name.split("/")[:depth]) for name in kept for depth in range(1, name.count("/") + 1)}
    for path in files:
        if _is_readonly(path, readonly):
            raise DraftFileError(f"{path} is read-only in this repository, so the run cannot change it.")
        parts = path.split("/")
        for depth in range(1, len(parts)):
            parent = kept.get("/".join(parts[:depth]))
            if parent is not None and not parent.isdir():
                raise DraftFileError(f"{path} lies under a link or a file in the repository, so it cannot be written.")
        existing = kept.get(path)
        if path in folders or (existing is not None and not existing.isreg()):
            raise DraftFileError(f"{path} is a link or a folder in the repository, so it cannot be written.")
    with tempfile.NamedTemporaryFile(dir=archive.parent, suffix=".tgz", delete=False) as handle:
        patched = Path(handle.name)
    try:
        with tarfile.open(archive) as source, tarfile.open(patched, "w:gz") as target:
            for member in source:
                name = posixpath.normpath(member.name)
                if name in files or name not in kept:
                    continue
                target.addfile(member, source.extractfile(member) if member.isreg() else None)
            for path, text in files.items():
                body = text.encode("utf-8")
                existing = kept.get(path)
                member = tarfile.TarInfo(path)
                member.mode = existing.mode if existing is not None else 0o644
                member.mtime = existing.mtime if existing is not None else 0
                member.size = len(body)
                target.addfile(member, io.BytesIO(body))
        # The fetch checked the size before the drafts; they can push the tree over it.
        if patched.stat().st_size > max_bytes:
            raise DraftFileError(
                f"The repository with the draft files is larger than {max_bytes // (1024 * 1024)} MB compressed."
            )
        patched.replace(archive)
    except BaseException:
        patched.unlink(missing_ok=True)
        raise


def _kept_members(members: Mapping[str, tarfile.TarInfo], gone: Iterable[str]) -> dict[str, tarfile.TarInfo]:
    """Leave out the deleted members, and the folder members that the deletes empty.

    Args:
        members: The packed tree's members by clean name.
        gone: The deleted paths.

    Returns:
        The members that stay. A folder that was empty before the deletes stays.
    """
    gone = set(gone)
    kept = {name: member for name, member in members.items() if name not in gone}
    emptied = {posixpath.dirname(path) for path in gone} - {""}
    while emptied:
        name = emptied.pop()
        member = kept.get(name)
        if member is not None and member.isdir() and not any(other.startswith(f"{name}/") for other in kept):
            del kept[name]
            if parent := posixpath.dirname(name):
                emptied.add(parent)
    return kept


def _is_readonly(path: str, readonly: Iterable[str]) -> bool:
    """Tell whether a draft path is in a read-only path.

    Args:
        path: The draft path.
        readonly: The read-only paths.

    Returns:
        The answer. On Windows two paths that differ only in letter case are one path.
    """
    if IS_WINDOWS:
        return path_inside(path.casefold(), [other.casefold() for other in readonly])
    return path_inside(path, readonly)


def _name_on_disk(folder: int, name: str) -> str:
    """Find how the disk spells a file that exists, so a draft of ``Foo.py`` does not rename the user's ``foo.py``.

    Args:
        folder: The open folder.
        name: A name that opens the file. The disk can ignore letter case and the Unicode form.

    Returns:
        The name in the folder list, or ``name`` when no single entry is spelled almost the same.
    """
    names = list_names(folder)
    if name in names:
        return name

    def fold(text: str) -> str:
        """Fold letter case and the Unicode form of a name.

        Args:
            text: The name.

        Returns:
            The form to compare.
        """
        return unicodedata.normalize("NFC", unicodedata.normalize("NFD", text).casefold())

    same = [other for other in names if fold(other) == fold(name)]
    return same[0] if len(same) == 1 else name


def write_to_checkout(
    checkout: Path,
    drafts: Mapping[str, str] | None,
    readonly_paths: Iterable[str] = (),
    deleted: Iterable[str] = (),
) -> list[str]:
    """Write the draft files into a git checkout of the pinned commit, and remove the deleted ones.

    Args:
        checkout: The working tree.
        drafts: Repository path to file text; ``None`` or empty writes nothing.
        readonly_paths: Submodule and Git LFS paths, which a draft cannot change.
        deleted: The paths the draft deletes; a missing one is no error.

    Returns:
        The clean paths written, for ``git add``.

    Raises:
        DraftFileError: When a draft path is invalid or read-only, or a path or
            a folder above it is a link, or a file stands where a folder must be,
            or a deleted path is read-only or not a regular file, or the disk refuses the write. The deletes
            apply first, so a draft can take the path of a deleted file or of a
            folder that the deletes empty.
    """
    files = clean_drafts(drafts)
    gone = clean_deleted(deleted, files)
    readonly = tuple(readonly_paths)
    for path in (*gone, *files):
        try:
            check_names(checkout, path)
        except OSError as exc:
            raise DraftFileError(f"{path} goes through a link, or is not a name that Windows can keep.") from exc
    for path in gone:
        parts = path.split("/")
        target = checkout.joinpath(*parts)
        linked = any(is_redirect(checkout.joinpath(*parts[:depth])) for depth in range(1, len(parts) + 1))
        if _is_readonly(path, readonly) or linked or target.is_dir():
            raise DraftFileError(f"{path} is read-only, a link or a folder in the repository, so it cannot be deleted.")
    for path in gone:
        # A file above the path means the path is missing too.
        with contextlib.suppress(FileNotFoundError, NotADirectoryError), parent_of(checkout, path) as (folder, name):
            remove_file(folder, name)
        # Git keeps no empty folder, so a folder the deletes empty goes, and a draft file can take its path.
        parent = path
        while parent := posixpath.dirname(parent):
            try:
                with parent_of(checkout, parent) as (folder, name):
                    remove_folder(folder, name)
            except OSError:
                break
    for path in files:
        if _is_readonly(path, readonly):
            raise DraftFileError(f"{path} is read-only in this repository, so the run cannot change it.")
        parts = path.split("/")
        for depth in range(1, len(parts)):
            parent = checkout.joinpath(*parts[:depth])
            if is_redirect(parent) or (parent.exists() and not parent.is_dir()):
                raise DraftFileError(f"{path} lies under a link or a file in the repository, so it cannot be written.")
        target = checkout.joinpath(*parts)
        if is_redirect(target) or target.is_dir():
            raise DraftFileError(f"{path} is a link or a folder in the repository, so it cannot be written.")
    for path, text in files.items():
        try:
            with parent_of(checkout, path, create=True) as (folder, name):
                mode = None
                with contextlib.suppress(FileNotFoundError):
                    mode = stat.S_IMODE(entry_mode(folder, name))
                    name = _name_on_disk(folder, name)
                    remove_file(folder, name)
                with os.fdopen(create_file(folder, name, 0o666), "wb") as file:
                    file.write(text.encode("utf-8"))
                    if mode is not None:
                        set_mode(file.fileno(), mode)
        except OSError as exc:
            raise DraftFileError(f"{path} cannot be written in the repository.") from exc
    return list(files)


__all__ = [
    "MAX_ARCHIVE_BYTES",
    "DraftFileError",
    "apply_to_archive",
    "clean_deleted",
    "clean_drafts",
    "write_to_checkout",
]
