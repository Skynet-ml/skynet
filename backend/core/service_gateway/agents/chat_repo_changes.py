"""Compare a plain web chat's saved repository copy with a commit, for the changes view (SKY-1409).

The backend reads the files that ``chat_workspace`` saved after the last
command, so the view needs no sandbox and works while the agent writes. The
base is the commit where the copy left its branch. Commits that the agent made
in the sandbox and edits with no commit look the same here: both are files.

The saved files and their names are untrusted. Git compares them under numbers
in place of names, with none of the repository's own rules, and each text is
written with :func:`chat_repo_publish._visible`.
"""

from __future__ import annotations

import io
import re
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...connectors.github_publish import merge_base
from ...connectors.github_repo import RepoFetchError, commit_files, commit_readable, git_turn, github_token
from ...storage.tree_store import encode_blob
from ..optimization.blackbox.repo_tree import MAX_PATCH_BYTES
from .chat_repo_publish import (
    MAX_CHANGE_BYTES,
    ChangeRefusedError,
    _base_contents,
    _base_files,
    _check_path,
    _edited_files,
    _git,
    _ignored,
    _saved_contents,
    _visible,
    _write,
)
from .chat_workspace import (
    REPO_FOLDER,
    SavedFile,
    SavedWorkspace,
    WorkspaceError,
    WorkspaceStore,
    workspace_store,
)
from .repo_browser import checkout_fetcher

MAX_SHOWN_FILES = 50
MAX_FILE_BYTES = 1024 * 1024
MAX_FILE_LINES = 400
# One line of a generated file can hold the whole file.
MAX_LINE_CHARS = 2_000
# A change with more files than this is counted, and git compares only the first ones.
MAX_COMPARED_FILES = 2_000

_HUNK = re.compile(rb"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

Files = dict[str, tuple[str, str]]


def _archive_contents(archive: bytes, paths: set[str]) -> dict[str, bytes]:
    """Read files and link targets of a checkout archive, within the limits of the view.

    Args:
        archive: The gzip tar archive.
        paths: The files to read.

    Returns:
        The bytes of each file that is not too large.
    """
    contents: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if member.name not in paths:
                continue
            if member.issym():
                contents[member.name] = member.linkname.encode("utf-8", "surrogateescape")
            elif member.isfile() and member.size <= MAX_FILE_BYTES and total + member.size <= MAX_CHANGE_BYTES:
                source = tar.extractfile(member)
                contents[member.name] = source.read() if source else b""
                total += member.size
    return contents


def _overlay_contents(store: WorkspaceStore, saved: SavedWorkspace, files: Mapping[str, SavedFile]) -> dict[str, bytes]:
    """Read saved files and link targets, within the limits of the view.

    Args:
        store: The chat's store.
        saved: The saved workspace.
        files: The files to read.

    Returns:
        The bytes of each file that is not too large.

    Raises:
        WorkspaceError: When a newer save replaced a file.
    """
    sizes = store.sizes(saved.id, {item.object_id for item in files.values()})
    wanted: dict[str, str] = {}
    total = 0
    for path, item in sorted(files.items()):
        if item.object_id not in sizes:
            raise WorkspaceError("A newer save replaced the files.")
        if sizes[item.object_id] <= MAX_FILE_BYTES and total + sizes[item.object_id] <= MAX_CHANGE_BYTES:
            wanted[path] = item.object_id
            total += sizes[item.object_id]
    header = len(encode_blob(b""))
    contents = {object_id: data[header:] for object_id, data in store.objects(saved.id, set(wanted.values()))}
    return {path: contents[object_id] for path, object_id in wanted.items()}


def _ignored_new(
    store: WorkspaceStore,
    saved: SavedWorkspace,
    archive: bytes,
    base: Files,
    overlay: Mapping[str, SavedFile],
    files: Files,
) -> set[str]:
    """Pick the new files that the edited copy's ``.gitignore`` files leave out.

    Args:
        store: The chat's store.
        saved: The saved workspace.
        archive: The archive of its commit.
        base: The files of that commit.
        overlay: The saved files.
        files: The files of the edited copy.

    Returns:
        The ignored paths.
    """
    rules = set()
    for path, (_, mode) in files.items():
        if path.rsplit("/", 1)[-1] == ".gitignore" and mode != "symlink":
            try:
                _check_path(path)
            except ChangeRefusedError:
                continue
            rules.add(path)
    kept = {path for path in rules if files[path] == base.get(path)}
    edited = {path: overlay[path] for path in rules - kept}
    contents = _base_contents(archive, kept) | _saved_contents(store, saved.id, edited)
    return _ignored(contents, set(files) - set(base))


def _hunks(patch: bytes) -> dict[int, tuple[list[dict[str, Any]], bool]]:
    """Read the changed parts of each file from git's patch.

    Args:
        patch: The patch of numbered files. It can stop early.

    Returns:
        For each number, the parts with their first line numbers, and whether some lines are left out.
    """
    parts: dict[int, tuple[list[dict[str, Any]], bool]] = {}
    number, count, short = -1, 0, False
    hunks: list[dict[str, Any]] = []
    # Git puts a sign before each line of a file, so a file cannot write a header.
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            number, hunks, count, short = int(line.rsplit(b"/", 1)[1]), [], 0, False
            parts[number] = (hunks, False)
        elif match := _HUNK.match(line):
            if count < MAX_FILE_LINES:
                hunks.append({"old_start": int(match[1]), "new_start": int(match[2]), "lines": []})
        elif hunks and line[:1] in (b" ", b"+", b"-"):
            if count >= MAX_FILE_LINES:
                short = True
            else:
                text = _visible(line[1:].removesuffix(b"\r").decode("utf-8", "replace"))
                short = short or len(text) > MAX_LINE_CHARS
                hunks[-1]["lines"].append(line[:1].decode() + text[:MAX_LINE_CHARS])
                count += 1
            parts[number] = (hunks, short)
    if len(patch) > MAX_PATCH_BYTES and number >= 0:
        parts[number] = (hunks, True)
    return parts


def _diff(
    before: Files,
    after: Files,
    old: Mapping[str, bytes],
    new: Mapping[str, bytes],
    *,
    ignore_space: bool = False,
) -> list[dict[str, Any]]:
    """Compare two sets of files, and find the renames.

    Args:
        before: The changed files of the base, with their ids and modes.
        after: The changed files of the edited copy.
        old: The bytes of the base files that are not too large.
        new: The bytes of the edited files that are not too large.
        ignore_space: Leave out changes that only touch white space.

    Returns:
        One entry for each changed file, in the order of the paths.
    """
    paths = sorted(set(before) | set(after))
    unread = {
        number
        for number, path in enumerate(paths)
        if (path in before and path not in old) or (path in after and path not in new)
    }
    with tempfile.TemporaryDirectory(prefix="skynet-chat-changes-") as folder:
        root = Path(folder)
        for side, files, contents in (("a", before, old), ("b", after, new)):
            (root / side).mkdir()
            # The id stands for a file that is too large, so git still finds its rename.
            data = {
                f"{side}/{number:06d}": files[path][0].encode() if number in unread else contents[path]
                for number, path in enumerate(paths)
                if path in files
            }
            _write(root, data, {name for name in data if files[paths[int(name[2:])]][1] == "exec"})
        # A higher number of possible pairs would take minutes; then git finds only exact renames.
        command = ("diff", "--no-index", "--no-ext-diff", "--no-textconv", "--no-color", "-M", "-l400")
        if ignore_space:
            command = (*command, "--ignore-all-space")
        summary = _git(root, *command, "--raw", "--numstat", "-z", "a", "b", accept=(0, 1))
        patch = _git(root, *command, "--unified=3", "a", "b", accept=(0, 1), cut=True)
    hunks = _hunks(patch)
    stopped = len(patch) > MAX_PATCH_BYTES
    fields = summary.decode().split("\0")
    renamed: dict[int, int] = {}
    counts: dict[int, tuple[str, str]] = {}
    at = 0
    while at < len(fields) and fields[at]:
        if fields[at].startswith(":"):
            # The raw part names one path, or two for a rename.
            if fields[at].rsplit(" ", 1)[1].startswith(("R", "C")):
                renamed[int(fields[at + 2][2:])] = int(fields[at + 1][2:])
                at += 1
            at += 2
            continue
        added, removed, name = fields[at].split("\t")
        if not name:
            name = fields[at + 2]
            # A new or deleted file also names two, and one of them is /dev/null.
            if name == "/dev/null":
                name = fields[at + 1]
            at += 2
        counts[int(name[2:])] = (added, removed)
        at += 1
    entries = []
    moved = set(renamed.values())
    for number, path in enumerate(paths):
        if number in moved and path not in after:
            continue
        source = paths[renamed[number]] if number in renamed else path
        was, now = before.get(source), after.get(path)
        added, removed = counts.get(number, ("0", "0"))
        binary = added == "-"
        hidden = number in unread or renamed.get(number) in unread
        shown, short = hunks.get(number, ([], stopped))
        modes = {item[1] for item in (was, now) if item}
        # Git has no line of such a file to show, so the file is not a change here.
        if ignore_space and was and now and source == path and len(modes) == 1 and not (shown or binary or hidden):
            continue
        entries.append(
            {
                "path": _visible(path),
                "old_path": _visible(source) if source != path else None,
                "change": "renamed" if source != path else "added" if not was else "removed" if not now else "edited",
                "added": None if hidden else 0 if binary else int(added),
                "removed": None if hidden else 0 if binary else int(removed),
                "note": "too_large"
                if hidden
                else "binary"
                if binary
                else "link"
                if "symlink" in modes
                else "mode"
                if len(modes) > 1 and not shown
                else None,
                "cut": short and not hidden and not binary,
                "hunks": [] if hidden else shown,
            }
        )
    return entries


def _read(
    store: WorkspaceStore, username: str, token: str, saved: SavedWorkspace, against: str, ignore_space: bool
) -> tuple[str, int, list[dict[str, Any]]]:
    """Download the commits and compare the saved files with them.

    Args:
        store: The chat's store.
        username: The chat's owner.
        token: The owner's GitHub token.
        saved: The saved workspace.
        against: Another branch, or empty.
        ignore_space: Leave out changes that only touch white space.

    Returns:
        The commit of the base, the number of changed files, and the compared ones.

    Raises:
        WorkspaceError: When a newer save replaced a file.
        RepoFetchError: When GitHub did not give the names of the files of the two commits.
    """
    base_commit = merge_base(token, saved.repository, against, saved.commit) if against else saved.commit
    archive = checkout_fetcher(lambda: token, saved.repository, saved.commit, links=True)()
    own = _base_files(archive)
    overlay, files = _edited_files(store, saved, own)
    base_archive, base = archive, own
    if base_commit != saved.commit:
        base_archive = checkout_fetcher(lambda: token, saved.repository, base_commit, links=True)()
        base = _base_files(base_archive)
    with git_turn(username):
        for path in _ignored_new(store, saved, archive, own, overlay, files):
            del files[path]
        changed = sorted(path for path in set(base) | set(files) if base.get(path) != files.get(path))
        if base_commit != saved.commit:
            # GitHub writes the commit's own id into "export-subst" files, so two archives can differ in a file that
            # both commits hold alike.
            theirs = commit_files(saved.repository, base_commit, token)
            ours = commit_files(saved.repository, saved.commit, token)
            changed = [
                path
                for path in changed
                if path in overlay or files.get(path) != own.get(path) or theirs.get(path) != ours.get(path)
            ]
        compared = set(changed[:MAX_COMPARED_FILES])
        before = {path: base[path] for path in compared if path in base}
        after = {path: files[path] for path in compared if path in files}
        old = _archive_contents(base_archive, set(before))
        new = _archive_contents(archive, set(after) - set(overlay))
        new |= _overlay_contents(store, saved, {path: overlay[path] for path in after if path in overlay})
        entries = _diff(before, after, old, new, ignore_space=ignore_space)
    return base_commit, len(entries) + len(changed) - len(compared), entries


def load_saved(engine: Any, username: str, conversation_id: str, repository: str, ref: str) -> SavedWorkspace | None:
    """Read the saved state of a chat's repository copy.

    Args:
        engine: The SQLAlchemy engine.
        username: The chat's owner.
        conversation_id: The chat.
        repository: ``owner/name``.
        ref: The branch that the chat selects; empty for the default branch.

    Returns:
        The state, or None when there is none.
    """
    store = workspace_store(engine, username, conversation_id)
    return store.load(repository, ref) if store else None


def may_still_read(engine: Any, username: str, saved: SavedWorkspace) -> bool:
    """Check that the owner's GitHub connection can read the base commit now.

    Args:
        engine: The SQLAlchemy engine.
        username: The chat's owner.
        saved: The saved workspace.

    Returns:
        False for any failure. Only :func:`read_changes` finds its cause.
    """
    try:
        token = github_token(engine, username)
    except RepoFetchError:
        return False
    return commit_readable(token, saved.repository, saved.commit)


def read_changes(
    engine: Any,
    username: str,
    conversation_id: str,
    repository: str,
    ref: str,
    against: str = "",
    ignore_space: bool = False,
) -> dict[str, Any]:
    """Compare the chat's saved copy of a repository with the point where it left a branch.

    Args:
        engine: The SQLAlchemy engine.
        username: The chat's owner.
        conversation_id: The chat.
        repository: ``owner/name``.
        ref: The branch that the chat selects; empty for the default branch.
        against: Another branch to compare with, or empty for the chat's own one.
        ignore_space: Leave out changes that only touch white space.

    Returns:
        The totals, the first files with their changed lines, and the commit of the base. ``saved`` is the state that
        was compared, or None when nothing was downloaded.

    Raises:
        RepoFetchError: When GitHub is not connected, or another view of the user takes too long.
        RepoCheckoutError: When GitHub did not give the files.
        RepoPublishError: When GitHub cannot compare the other branch.
        ChangeRefusedError: When git could not compare the files.
    """
    result: dict[str, Any] = {
        "commit": None,
        "file_count": 0,
        "added": 0,
        "removed": 0,
        "uncounted": 0,
        "files": [],
        "saved": None,
    }
    store = workspace_store(engine, username, conversation_id)
    # One view of a user at a time holds the archives in memory. A pull request does not wait for it.
    with git_turn(f"changes view of {username}"):
        for last in (False, True):
            saved = store.load(repository, ref) if store else None
            if store is None or saved is None or not saved.commit:
                return result
            prefix = f"{REPO_FOLDER}/"
            edited = any(path == REPO_FOLDER or path.startswith(prefix) for path in saved.deleted) or any(
                path.startswith(prefix) for path in store.tree(saved)[0]
            )
            if not edited and not against:
                return result | {"commit": saved.commit}
            try:
                commit, count, entries = _read(
                    store, username, github_token(engine, username), saved, against, ignore_space
                )
                break
            except WorkspaceError as error:
                if last:
                    raise ChangeRefusedError("The agent saved new files during the comparison. Try again.") from error
    return {
        "commit": commit,
        "file_count": count,
        "added": sum(entry["added"] or 0 for entry in entries),
        "removed": sum(entry["removed"] or 0 for entry in entries),
        "uncounted": count - sum(entry["added"] is not None for entry in entries),
        "files": entries[:MAX_SHOWN_FILES],
        "saved": saved,
    }


__all__ = ["MAX_FILE_BYTES", "MAX_FILE_LINES", "MAX_SHOWN_FILES", "load_saved", "may_still_read", "read_changes"]
