"""Compare a local chat's folder with a commit, a branch or its own last turns, for the changes view.

The scopes come from T3 Code (``CheckpointDiffQuery.ts``, ``DiffPanel.tsx``), MIT License,
Copyright (c) 2026 T3 Tools Inc.

The files are read through the checkpoint module's Git settings: no hook, no pager and no
prompt runs, and nothing in the user's index or branches changes. The comparison itself is the
one of the web chats, :func:`chat_repo_changes._diff`, so both answers have the same shape.
"""

from __future__ import annotations

import codecs
import contextlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..service_gateway.agents.chat_repo_changes import (
    MAX_COMPARED_FILES,
    MAX_FILE_BYTES,
    MAX_SHOWN_FILES,
    Files,
    _diff,
)
from ..service_gateway.agents.chat_repo_publish import MAX_CHANGE_BYTES
from .chat_checkpoints import _GITLINK, CheckpointError, _git, _names, _open, _Repo, _required, _run, _saved, _scratch
from .chat_checkpoints import _stage_files as _stage
from .folder_tree import is_env_name

_MODES = {"100755": "exec", "120000": "symlink", _GITLINK: "submodule"}
_UTF16 = {codecs.BOM_UTF16_LE: "utf-16", codecs.BOM_UTF16_BE: "utf-16"}


class BranchError(Exception):
    """A branch that the folder does not have, or that Git could not switch to."""


def _resolved(repo: _Repo, name: str) -> str | None:
    """Find the commit of a name.

    Args:
        repo: The folder.
        name: A full ref name or ``HEAD``.

    Returns:
        The commit, or ``None`` when the repository has no such name.
    """
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", ok=(0, 1)).decode().strip() or None


def _branch_commit(repo: _Repo, branch: str) -> str:
    """Find the commit of a local branch, or else of a remote's one.

    Args:
        repo: The folder.
        branch: ``name`` or ``remote/name``.

    Returns:
        The commit.

    Raises:
        BranchError: When there is no such branch.
    """
    # A full ref name is never an option or an expression such as ``@{-1}``.
    if _run(repo.cwd, repo.env, ["check-ref-format", f"refs/heads/{branch}"]).returncode == 0:
        for space in ("heads", "remotes"):
            if commit := _resolved(repo, f"refs/{space}/{branch}"):
                return commit
    raise BranchError(branch)


def current_branch(repo: _Repo) -> str | None:
    """Name the branch of the folder.

    Args:
        repo: The folder.

    Returns:
        The branch, or ``None`` for a detached HEAD.
    """
    return _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", ok=(0, 1)).decode().strip() or None


def _blobs(repo: _Repo, ids: Iterable[str]) -> dict[str, bytes]:
    """Read objects within the limits of the view.

    Args:
        repo: The folder, with the object store that holds the ids.
        ids: The objects.

    Returns:
        The bytes of each object that is not too large.
    """
    names = sorted(set(ids))
    lines = _git(repo, "cat-file", "--batch-check", data="".join(f"{name}\n" for name in names).encode()).decode()
    wanted, total = [], 0
    for line in lines.splitlines():
        name, kind, *size = line.split(" ")
        if kind == "blob" and int(size[0]) <= MAX_FILE_BYTES and total + int(size[0]) <= MAX_CHANGE_BYTES:
            wanted.append(name)
            total += int(size[0])
    output = _git(repo, "cat-file", "--batch", data="".join(f"{name}\n" for name in wanted).encode())
    found, at = {}, 0
    for name in wanted:
        start = output.index(b"\n", at) + 1
        size_of = int(output[at : start - 1].split(b" ")[2])
        found[name] = output[start : start + size_of]
        at = start + size_of + 1
    return found


def _text(data: bytes) -> bytes:
    """Give a UTF-16 file as UTF-8, because git shows UTF-16 as binary.

    Args:
        data: The file.

    Returns:
        The same text in UTF-8, or the file itself.
    """
    encoding = _UTF16.get(data[:2])
    if encoding is None:
        return data
    with contextlib.suppress(UnicodeDecodeError):
        return data.decode(encoding).encode()
    return data


def _compare(repo: _Repo, before: str, after: str, ignore_space: bool) -> dict[str, Any]:
    """Compare two trees of the folder.

    Args:
        repo: The folder, with the object store that holds both trees.
        before: The first tree or commit.
        after: The second one.
        ignore_space: Leave out changes that only touch white space.

    Returns:
        The totals and the first files, as :func:`chat_repo_changes.read_changes` gives them.
    """
    raw = _git(
        repo, "diff-tree", "-r", "--raw", "--no-renames", "--no-ext-diff", "--relative", "-z", before, after, "--", "."
    )
    old: Files = {}
    new: Files = {}
    fields = _names(raw)
    for status, path in zip(fields[::2], fields[1::2], strict=True):
        if len(old.keys() | new.keys()) >= MAX_COMPARED_FILES:
            break
        old_mode, new_mode, old_id, new_id, _ = status.removeprefix(":").split(" ")
        for side, mode, name in ((old, old_mode, old_id), (new, new_mode, new_id)):
            if mode != "000000":
                side[path] = (name, _MODES.get(mode, "file"))
    # A submodule has no file here, only the commit that it points at.
    data = _blobs(repo, (name for side in (old, new) for name, mode in side.values() if mode != "submodule"))
    contents: list[dict[str, bytes]] = []
    for side in (old, new):
        texts = {path: _text(data[name]) for path, (name, _) in side.items() if name in data}
        texts |= {
            path: f"Subproject commit {name}\n".encode() for path, (name, mode) in side.items() if mode == "submodule"
        }
        contents.append(texts)
    files = _diff(old, new, *contents, ignore_space=ignore_space)
    for file in files:
        # The app never shows what a ``.env`` file holds, because it can hold secrets.
        if any(is_env_name(part) for name in (file["path"], file["old_path"] or "") for part in name.split("/")):
            file.update(note="private", cut=False, hunks=[])
    return {
        "file_count": len(files) + max(0, len(fields) // 2 - MAX_COMPARED_FILES),
        "added": sum(file["added"] or 0 for file in files),
        "removed": sum(file["removed"] or 0 for file in files),
        "uncounted": sum(file["added"] is None for file in files) + max(0, len(fields) // 2 - MAX_COMPARED_FILES),
        "files": files[:MAX_SHOWN_FILES],
    }


def _turns(saved: Iterable[int]) -> list[int]:
    """List the turns that have a checkpoint before and after them.

    Args:
        saved: The turns that have a checkpoint.

    Returns:
        The turns, oldest first.
    """
    known = set(saved)
    return sorted(turn for turn in known if turn - 1 in known)


def read_local_changes(
    folder: Path, chat_id: str, against: str = "", turn: int | None = None, ignore_space: bool = False
) -> dict[str, Any] | None:
    """Compare a chat's folder with a commit, or one turn with the turn before it.

    Args:
        folder: The folder where the chat works.
        chat_id: The chat.
        against: A branch; the base is the commit where the folder left it. Empty for the last commit.
        turn: One turn of the chat, in place of the files as they are now.
        ignore_space: Leave out changes that only touch white space.

    Returns:
        The totals, the first files, the branch, the commit of the base and the turns that can be shown. ``None`` for a
        folder in no Git repository.

    Raises:
        BranchError: When there is no such branch, or it shares no commit with the folder.
        CheckpointError: When git could not compare the files, or the turn has no checkpoints.
    """
    repo = _open(folder)
    if repo is None:
        return None
    saved = _saved(repo, chat_id)
    shown = {"branch": current_branch(repo), "turns": _turns(saved)}
    if turn is not None:
        if turn not in shown["turns"]:
            raise CheckpointError(f"Turn {turn} has no checkpoints.")
        return {**shown, "commit": saved[turn - 1], **_compare(repo, saved[turn - 1], saved[turn], ignore_space)}
    base = _resolved(repo, "HEAD")
    if against:
        other = _branch_commit(repo, against)
        base = _git(repo, "merge-base", base or other, other, ok=(0, 1)).decode().strip()
        if not base:
            raise BranchError(against)
    with _scratch(repo) as (_, scratch):
        _stage(repo, scratch)
        after = _git(scratch, "write-tree").decode().strip()
        # A repository with no commit yet compares with an empty folder.
        before = base or _git(scratch, "mktree").decode().strip()
        return {**shown, "commit": base, **_compare(scratch, before, after, ignore_space)}


def checkout_root(folder: Path) -> Path | None:
    """Find the checkout that a folder is in: a switch of its branch changes all of that checkout.

    Args:
        folder: The folder.

    Returns:
        The top folder of the working tree, or ``None`` outside a repository.
    """
    repo = _open(folder)
    if repo is None:
        return None
    return Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").removesuffix(b"\n"))).resolve()


def switch_branch(folder: Path, branch: str, create: bool) -> str | None:
    """Switch the folder's checkout to a local branch, or to a new one at the current commit.

    Git itself refuses a switch that would lose an edit, and a branch that another worktree has open.

    Args:
        folder: The folder.
        branch: The branch.
        create: Make the branch.

    Returns:
        The branch that is open now.

    Raises:
        BranchError: With Git's reason when it refuses.
        CheckpointError: When git does not run.
    """
    repo = _required(folder)
    # Git reads a name with a dash at the start as an option.
    if branch.startswith("-") or (not create and _resolved(repo, f"refs/heads/{branch}") is None):
        raise BranchError(f"'{branch}' is not the name of a branch here.")
    arguments = ["switch", "--no-track", "-c", branch] if create else ["switch", "--no-guess", branch]
    try:
        _git(repo, *arguments)
    except CheckpointError as error:
        raise BranchError(str(error).removeprefix("git switch failed: ")) from error
    return current_branch(repo)
