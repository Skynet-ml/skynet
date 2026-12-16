"""Clone a GitHub repository into a folder on the Mac for local mode (SKY-873).

In local mode the disk is the truth. A setup chat clones its repository once
into ``<local state dir>/clones/<owner>/<name>``, and the user and the agent
change the files there. Skynet never pulls, fetches, merges, resets or pushes
the folder after the clone: the user decides if and how to push.

The clone uses the Mac's own git access (``git_access.method_for``), as every
other local GitHub read does. Its settings reach git only through the
environment, so no credential and no Skynet setting is written into the
folder. The one exception is the ``gh`` method: the folder's git config names
``gh auth git-credential`` as its helper, so a push from the folder uses the
same ``gh`` login. That entry names a program, not a token.

A folder that is already there and is not a clone of this module is never
changed or deleted.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from ..connectors.github import PROVIDER, REPO_NAME
from ..connectors.github_repo import RepoFetchError, _uses_lfs
from . import git_access

CLONES_FOLDER = "clones"
_CLONE_TIMEOUT_SECONDS = 600.0
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, threading.Lock] = {}


class WorkspaceError(ValueError):
    """Explain why Skynet does not clone into a folder."""


def clone_folder(state_dir: str, repository: str) -> Path:
    """Return the folder that holds a repository's clone.

    GitHub names ignore case, and so does the Mac's disk, so the folder name is lower case.

    Args:
        state_dir: The desktop app's local state folder.
        repository: ``owner/name`` on github.com.

    Returns:
        ``<state_dir>/clones/<owner>/<name>``.

    Raises:
        WorkspaceError: When the state folder is empty or the repository name is not ``owner/name``.
    """
    if not state_dir:
        raise WorkspaceError("The Mac app gave no local state folder.")
    parts = repository.lower().split("/")
    # REPO_NAME accepts "." and "..", which would move the folder out of the clones folder.
    if not REPO_NAME.fullmatch(repository) or any(part in {".", ".."} for part in parts):
        raise WorkspaceError(f"'{repository}' is not a GitHub repository name (owner/name).")
    return Path(state_dir) / CLONES_FOLDER / parts[0] / parts[1]


def existing_clone(state_dir: str, repository: str) -> Path | None:
    """Return a repository's clone folder when it exists, without a git command.

    Args:
        state_dir: The desktop app's local state folder.
        repository: ``owner/name`` on github.com.

    Returns:
        The folder, or ``None`` when there is no clone.

    Raises:
        WorkspaceError: As :func:`clone_folder`.
    """
    folder = clone_folder(state_dir, repository)
    if folder.is_symlink() or not (folder / ".git").is_dir():
        return None
    return folder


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
        result = subprocess.run(
            ["git", *argv],
            env={**os.environ, **environment},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_CLONE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise git_access.access_error(RepoFetchError(f"git {argv[0]} ran out of time."), method) from error
    except OSError as error:
        raise RepoFetchError("git is not installed on this Mac.") from error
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
        raise RepoFetchError(
            "The repository uses Git LFS. Install it on this Mac (brew install git-lfs), then try again."
        )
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
            clone is already at the clone's place.
        RepoFetchError: When this is not local mode, or git cannot clone the repository.
    """
    folder = clone_folder(state_dir, repository)
    if branch is not None and (not branch or branch.startswith("-")):
        raise WorkspaceError(f"'{branch}' is not a branch name.")
    with _lock(folder):
        if existing_clone(state_dir, repository) is not None:
            return folder, False
        if folder.is_symlink() or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
            raise WorkspaceError(f"{folder} already holds files that are not a clone. Skynet does not change them.")
        method = git_access.method_for(PROVIDER)
        if method is None:
            raise RepoFetchError("Only the Mac app clones a repository into a local folder.")
        remote, environment = git_access.host_remote_and_env(method, repository)
        folder.parent.mkdir(parents=True, exist_ok=True)
        # Clone next to the folder and rename at the end, so a failed clone leaves nothing at the folder.
        scratch = Path(tempfile.mkdtemp(dir=folder.parent, prefix=f".{folder.name}.clone-"))
        try:
            target = scratch / folder.name
            picked = [f"--branch={branch}"] if branch is not None else []
            _git(["clone", "--quiet", *picked, "--", remote, str(target)], environment, method)
            if method == "gh":
                key = f"credential.{git_access.GITHUB_HTTPS}.helper"
                helper = f"!{shlex.quote(git_access._require_gh())} auth git-credential"
                # The empty entry first clears the user's other helpers for github.com, as `gh auth setup-git` does.
                _git(["-C", str(target), "config", "--add", key, ""], environment, method)
                _git(["-C", str(target), "config", "--add", key, helper], environment, method)
            if _uses_lfs(target):
                _lfs_pull(target, environment, method, git_access.lfs_url(method, repository))
            # The rename replaces only an empty folder; a folder that got files meanwhile makes it fail.
            try:
                target.rename(folder)
            except OSError as error:
                raise WorkspaceError(f"{folder} got files during the clone. Skynet does not change them.") from error
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    return folder, True
