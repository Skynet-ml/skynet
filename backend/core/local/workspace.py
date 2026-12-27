"""Clone a GitHub repository into a folder on the Mac for local mode (SKY-873).

In local mode the disk is the truth. A setup chat clones its repository once
into ``<local state dir>/clones/<owner>/<name>``, and the user and the agent
change the files there. Skynet never pulls, fetches, merges, resets or pushes
the folder after the clone: the user decides if and how to push. A run only
adds its result branches to the clone (SKY-875, see :mod:`.clones`).

The clone uses the Mac's own git access (``git_access.method_for``), as every
other local GitHub read does. Its settings reach git only through the
environment, so no credential and no Skynet setting is written into the
folder. The exception is the ``gh`` method: the folder's git config names
``gh auth git-credential`` as its helper, so a push from the folder uses the
same ``gh`` login. That entry names a program, not a token. On Windows the
folder's git config also holds ``WINDOWS_GIT_SETTINGS``, so a later git
command of the user or the agent shows no change that nobody made.

A folder that is already there and is not a clone of this module is never
changed or deleted.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ..connectors.github import PROVIDER
from ..connectors.github_repo import (
    WINDOWS_GIT_SETTINGS,
    RepoFetchError,
    _uses_lfs,
    git_command,
    git_environment,
    remove_tree,
    run_program,
)
from ..platform_compat import IS_WINDOWS, is_link
from ..safe_paths import check_links
from . import git_access
from .clones import WorkspaceError, clone_folder, existing_clone

_CLONE_TIMEOUT_SECONDS = 600.0
# A virus scanner keeps new files open for a moment, and Windows moves no folder with an open file.
_RENAME_WAITS_SECONDS = (0.1, 0.4, 1.0, 2.0)
# What ``mkdtemp`` adds to the name of a scratch folder.
_SCRATCH_END = re.compile(r"[a-z0-9_]{8}")
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, threading.Lock] = {}


def _lock(folder: Path) -> threading.Lock:
    """Return the lock that lets one clone at a time run into a folder.

    Args:
        folder: The clone folder.

    Returns:
        The folder's lock.
    """
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(folder, threading.Lock())


def _git(argv: list[str], environment: dict[str, str], method: git_access.GitMethod) -> None:
    """Run one git command with the method's environment and no input.

    Args:
        argv: The git arguments, without ``git``.
        environment: The method's git environment.
        method: The method, for the sign-in advice.

    Raises:
        RepoFetchError: When git is missing, runs out of time, or fails.
    """
    try:
        result = run_program(
            [*git_command(), *argv],
            env=git_environment({**os.environ, **environment}),
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_CLONE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise git_access.access_error(RepoFetchError(f"git {argv[0]} ran out of time."), method) from error
    except OSError as error:
        raise RepoFetchError("git is not installed on this computer.") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        message = f"git {argv[0]} failed: {detail[-1] if detail else 'no output'}"
        raise git_access.access_error(RepoFetchError(message), method)


def _lfs_pull(target: Path, environment: dict[str, str], method: git_access.GitMethod, lfs_url: str) -> None:
    """Replace the clone's Git LFS pointer files with their content.

    The clone itself skips LFS, because a smudge would follow the repository's
    ``.lfsconfig`` to any host. This pull fetches only from the run's own
    repository endpoint, as the run checkout does (SKY-1250).

    Args:
        target: The new clone.
        environment: The method's git environment.
        method: The method, for the sign-in advice.
        lfs_url: The only LFS endpoint the pull may contact.

    Raises:
        RepoFetchError: When Git LFS is not installed or the pull fails.
    """
    if shutil.which("git-lfs") is None:
        place = "from https://git-lfs.com" if IS_WINDOWS else "on this computer (brew install git-lfs)"
        raise RepoFetchError(f"The repository uses Git LFS. Install it {place}, then try again.")
    pull = {key: value for key, value in environment.items() if key != "GIT_LFS_SKIP_SMUDGE"}
    # The filter goes into the clone's own config: without it, `lfs pull` skips the checkout, and the
    # user's later `git status` and `git commit` would treat each LFS file as a changed full file.
    # The method's environment points core.hooksPath at /dev/null, where git-lfs cannot write its hooks.
    # The user's own pushes from the clone need the standard LFS pre-push hook to upload LFS files.
    install = {key: value for key, value in pull.items() if not key.startswith("GIT_CONFIG_")}
    # A global core.hooksPath would send the LFS hooks to the user's shared hooks folder, or make the
    # install fail on a pre-push hook there. The clone's own hooks folder is the only place they belong.
    hooks = f"core.hooksPath={target / '.git' / 'hooks'}"
    _git(["-C", str(target), "-c", hooks, "lfs", "install", "--local"], install, method)
    # The installed filter also runs on the user's later checkouts, which read the checked-out
    # `.lfsconfig`. Git config wins over it, so this pin keeps every LFS transfer on the run's endpoint.
    for key in ("lfs.url", "lfs.pushurl"):
        _git(["-C", str(target), "config", "--local", key, lfs_url], install, method)
    _git(["-C", str(target), "-c", f"lfs.url={lfs_url}", "lfs", "pull"], pull, method)


def _move(target: Path, folder: Path) -> None:
    """Move the finished clone to its place, which may be an empty folder.

    Args:
        target: The clone.
        folder: Its place.

    Raises:
        OSError: When the place holds files, or the move fails.
    """
    if IS_WINDOWS:
        # Unix replaces an empty folder; Windows replaces none. This also fails for a folder with files.
        with contextlib.suppress(FileNotFoundError):
            folder.rmdir()
        for wait in _RENAME_WAITS_SECONDS:
            try:
                target.rename(folder)
                return
            except PermissionError:
                time.sleep(wait)
    target.rename(folder)


def _remove_half_clones(folder: Path) -> None:
    """Remove what an app that ended in the middle of a clone left next to the clone's place.

    Hold the lock of the folder: no other clone of the repository runs then.

    Args:
        folder: The clone's place.
    """
    prefix = f".{folder.name}.clone-"
    for entry in list(folder.parent.iterdir()):
        # A repository can have such a name too, and only its clone has a ".git" of its own.
        if (
            entry.name.startswith(prefix)
            and _SCRATCH_END.fullmatch(entry.name.removeprefix(prefix))
            and not is_link(entry)
            and not (entry / ".git").exists()
        ):
            remove_tree(entry)


def ensure_clone(state_dir: str, repository: str, branch: str | None = None) -> tuple[Path, bool]:
    """Clone a repository into its folder once, and return the folder.

    A second call finds the clone and runs no git command, so the user's
    edits, commits and branch stay as they are.

    Args:
        state_dir: The desktop app's local state folder.
        repository: ``owner/name`` on github.com.
        branch: The branch to check out; ``None`` checks out the default branch.
            A call that finds the clone ignores it.

    Returns:
        ``(folder, created)``: the clone folder, and whether this call cloned it.

    Raises:
        WorkspaceError: When the names are not valid, or a folder that is not a
            clone is already at the clone's place, or a link leads the place to a server.
        RepoFetchError: When this is not local mode, or git cannot clone the repository.
    """
    folder = clone_folder(state_dir, repository)
    if branch is not None and (not branch or branch.startswith("-")):
        raise WorkspaceError(f"'{branch}' is not a branch name.")
    with _lock(folder):
        if existing_clone(state_dir, repository) is not None:
            return folder, False
        try:
            check_links(folder)
        except OSError as exc:
            raise WorkspaceError(
                f"A link on the way to {folder} leads to another place. Skynet does not use it."
            ) from exc
        if is_link(folder) or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
            raise WorkspaceError(f"{folder} already holds files that are not a clone. Skynet does not change them.")
        method = git_access.method_for(PROVIDER)
        if method is None:
            raise RepoFetchError("Only the desktop app clones a repository into a local folder.")
        remote, environment = git_access.host_remote_and_env(method, repository)
        folder.parent.mkdir(parents=True, exist_ok=True)
        _remove_half_clones(folder)
        # Clone next to the folder and rename at the end, so a failed clone leaves nothing at the folder.
        scratch = Path(tempfile.mkdtemp(dir=folder.parent, prefix=f".{folder.name}.clone-"))
        try:
            target = scratch / folder.name
            picked = [f"--branch={branch}"] if branch is not None else []
            if IS_WINDOWS:
                picked += [f"--config={setting}" for setting in WINDOWS_GIT_SETTINGS]
            _git(["clone", "--quiet", *picked, "--", remote, str(target)], environment, method)
            if method == "gh":
                key = f"credential.{git_access.GITHUB_HTTPS}.helper"
                # The empty entry first clears the user's other helpers for github.com, as `gh auth setup-git` does.
                _git(["-C", str(target), "config", "--add", key, ""], environment, method)
                _git(["-C", str(target), "config", "--add", key, git_access.gh_helper()], environment, method)
            if _uses_lfs(target):
                _lfs_pull(target, environment, method, git_access.lfs_url(method, repository))
            # The rename replaces only an empty folder; a folder that got files meanwhile makes it fail.
            try:
                _move(target, folder)
            except OSError as error:
                if IS_WINDOWS and isinstance(error, PermissionError):
                    raise WorkspaceError(
                        f"Windows did not let Skynet put the clone at {folder}. Another program, such as a virus "
                        "scanner, can hold it. Try again."
                    ) from error
                raise WorkspaceError(f"{folder} got files during the clone. Skynet does not change them.") from error
        finally:
            remove_tree(scratch)
    return folder, True
