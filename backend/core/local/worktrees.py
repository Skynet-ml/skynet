"""Git worktrees for local chats: list, make, rename, set up, recreate and remove them.

Ported from T3 Code (``packages/shared/src/git.ts``, ``ThreadLaunchService.ts``, ``GitManager.ts``,
``GitVcsDriverCore.ts``, ``ProjectSetupScriptRunner.ts``, ``restoreMissingWorktree.ts``,
``worktreesDirectory.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.

Paths and branch names go to git as separate arguments, never through a shell. Only the setup
command runs in a shell: the user typed it in Skynet, and it never comes from a file in the
repository. The settings are in ``worktrees.json`` in the app's local state folder.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import unicodedata
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

from ..config import settings
from ..connectors.github_repo import RepoFetchError, git_command, git_environment, remove_tree, run_program
from ..platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from ..safe_paths import check_links, replace_file
from . import wsl_engine
from .chat_checkpoints import REPOSITORY_VARIABLES
from .cli_probe import cli_env
from .picked_folders import is_broad_root, record_worktree
from .terminal import default_shell

logger = logging.getLogger(__name__)

SETTINGS_FILE = "worktrees.json"
BRANCH_PREFIX = "skynet"
_TEMPORARY_BRANCH = re.compile(rf"{BRANCH_PREFIX}[-/][0-9a-f]{{8}}")
_READ_SECONDS = 30
_FETCH_SECONDS = 300
_REMOVE_SECONDS = 300
_RENAME_SECONDS = 10
_FOLDER_NAME_BYTES = 23
_BRANCH_LENGTH = 64
_TITLE_BRANCH_LENGTH = 40
# Nobody sees a question from the server, and the turn would wait for ever.
_NO_PROMPT = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=15",
    "GIT_ASKPASS": "",
    "SSH_ASKPASS": "",
    "GCM_INTERACTIVE": "never",
}
# Git writes these in a worktree's admin folder while a rebase, a merge or a bisect waits for the user.
_PAUSED = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "MERGE_AUTOSTASH",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "sequencer",
    "BISECT_LOG",
)
_BAD_REMOTE_BRANCH = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{")
# ``git worktree remove`` can leave these behind. They hold no user files.
_LEFTOVERS = frozenset({"node_modules", ".next"})
# These letters have no accent to drop, so Unicode does not fold them.
_LATIN = str.maketrans({"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i"})

_settings_lock = threading.Lock()
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}
_SETUPS: dict[str, subprocess.Popen[Any]] = {}


class WorktreeError(Exception):
    """A worktree that Skynet could not make, use or remove. ``code`` is the API's error code."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the code and the reason.

        Args:
            code: The error code, such as ``agent.worktree.missing``.
            message: The reason, for the user.
        """
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Worktree:
    """A linked worktree: its real folder, and its branch or ``None`` for a detached HEAD."""

    path: Path
    branch: str | None


@dataclass(frozen=True)
class Created:
    """A worktree that one attempt made, with what it must undo when the attempt fails later."""

    project: str
    path: str
    branch: str


def _failed(message: str) -> WorktreeError:
    """Build the error of a worktree that could not be made.

    Args:
        message: The reason.

    Returns:
        The error.
    """
    return WorktreeError("agent.worktree.create_failed", message)


@contextlib.contextmanager
def lock(folder: str | Path) -> Generator[None]:
    """Hold one folder, so two chats never make, reuse or remove the same worktree at one time.

    Args:
        folder: The project folder or the worktree.

    Yields:
        Nothing.
    """
    with _LOCKS_GUARD:
        held = _LOCKS.setdefault(os.path.realpath(folder), threading.RLock())
    with held:
        yield


def _environment() -> dict[str, str]:
    """Build git's environment: what a CLI gets, never the backend's own variables.

    Returns:
        The whole environment. The user's Git hooks run with it too.
    """
    env = {name: value for name, value in cli_env().items() if name not in REPOSITORY_VARIABLES}
    return git_environment({**env, **_NO_PROMPT})


def _run(
    folder: str | Path, *arguments: str, timeout: float | None = _READ_SECONDS
) -> subprocess.CompletedProcess[str]:
    """Run git in a folder.

    Args:
        folder: The folder.
        *arguments: The git arguments.
        timeout: The most seconds it may run; ``None`` for no limit.

    Returns:
        The ended command, whatever its exit code.

    Raises:
        WorktreeError: When git is missing or takes too long.
    """
    try:
        return run_program(
            [*git_command(), "-C", str(folder), *arguments],
            env=_environment(),
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise _failed(f"git {arguments[0]} ran out of time.") from error
    except RepoFetchError as error:
        raise _failed(str(error)) from error
    except OSError as error:
        raise _failed("git is not installed on this computer.") from error


def _detail(result: subprocess.CompletedProcess[str]) -> str:
    """Give the reason of a failed git command.

    Args:
        result: The command.

    Returns:
        The last line that git wrote.
    """
    lines = (result.stderr or result.stdout or "").strip().splitlines()
    return lines[-1] if lines else f"git ended with code {result.returncode}."


def _output(folder: str | Path, *arguments: str) -> str | None:
    """Read one git answer.

    Args:
        folder: The folder.
        *arguments: The git arguments.

    Returns:
        The output without its last line break, or ``None`` when git failed.
    """
    result = _run(folder, *arguments)
    return result.stdout.rstrip("\n") if result.returncode == 0 else None


def _commit(folder: str | Path, name: str) -> str | None:
    """Find the commit that a name stands for.

    Args:
        folder: The folder.
        name: A branch, a tag or a commit.

    Returns:
        The commit id, or ``None``.
    """
    # A name that starts with a dash is an option for git.
    if not name or name.startswith("-"):
        return None
    return _output(folder, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}") or None


def _has_ref(folder: str | Path, ref: str) -> bool:
    """Tell whether a full ref name exists.

    Args:
        folder: The folder.
        ref: The ref, such as ``refs/heads/main``.

    Returns:
        True when it is there.
    """
    return _run(folder, "show-ref", "--verify", "--quiet", "--", ref).returncode == 0


def is_repository(folder: str | Path) -> bool:
    """Tell whether a folder is in a Git working tree.

    Args:
        folder: The folder.

    Returns:
        True for a working tree; false also when git is not there.
    """
    try:
        return _output(folder, "rev-parse", "--is-inside-work-tree") == "true"
    except WorktreeError:
        return False


def _fold(text: str) -> str:
    """Drop the accents of Latin letters.

    Args:
        text: The text.

    Returns:
        The text in small letters; other alphabets stay.
    """
    plain = unicodedata.normalize("NFD", text.lower().translate(_LATIN))
    return "".join(letter for letter in plain if not "\u0300" <= letter <= "\u036f")


def branch_from_title(title: str) -> str | None:
    """Name a branch after a chat's first message, cut after a whole word.

    Args:
        title: The first line of the message.

    Returns:
        The name, or ``None`` when the text has no letters or has letters that the name would lose.
    """
    letters = [letter for letter in _fold(title) if letter.isalpha()]
    if not letters or not all("a" <= letter <= "z" for letter in letters):
        return None
    name = re.sub(r"['\"`‘’]", "", _fold(title).strip())
    name = re.sub(r"-+", "-", re.sub(r"[^a-z0-9_-]+", "-", name)).strip("_-")
    name = name[:_BRANCH_LENGTH].rstrip("_-")
    if len(name) > _TITLE_BRANCH_LENGTH:
        name = re.sub(r"-[^-]*$", "", name[: _TITLE_BRANCH_LENGTH + 1])[:_TITLE_BRANCH_LENGTH]
    return name or None


def is_temporary_branch(name: str) -> bool:
    """Tell whether a branch still has the first name that Skynet gave it.

    Args:
        name: The branch.

    Returns:
        True for ``skynet/<8 hex>`` and ``skynet-<8 hex>``.
    """
    return _TEMPORARY_BRANCH.fullmatch(name) is not None


def _free_name(taken: Iterable[str], base: str) -> str:
    """Add ``-2``, ``-3`` and so on until no branch has the name.

    Args:
        taken: The local branches.
        base: The name to start from.

    Returns:
        The free name. A name that holds nested branches is taken too.
    """
    names = {name.lower() for name in taken}
    parents = {"/".join(name.split("/")[:end]) for name in names for end in range(1, name.count("/") + 1)}
    candidate, suffix = base, 2
    while candidate in names or candidate in parents:
        candidate, suffix = f"{base}-{suffix}", suffix + 1
    return candidate


def _local_branches(folder: str | Path) -> list[str]:
    """List the local branches.

    Args:
        folder: The project folder.

    Returns:
        The short names.
    """
    names = _output(folder, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads")
    return names.splitlines() if names else []


def rename_branch(folder: str | Path, old: str, title: str) -> str:
    """Give a worktree's temporary branch a name from the first message.

    Args:
        folder: The worktree.
        old: The branch now.
        title: The first message.

    Returns:
        The branch's name after this; ``old`` when there is no better name or git refused.
    """
    wanted = branch_from_title(next((part for part in title.splitlines() if part.strip()), ""))
    if not is_temporary_branch(old) or wanted is None:
        return old
    try:
        # The user can have moved the worktree to another branch.
        if _output(folder, "symbolic-ref", "--short", "-q", "HEAD") != old:
            return old
        name = _free_name(_local_branches(folder), wanted)
        result = _run(folder, "branch", "-m", "--", old, name, timeout=_RENAME_SECONDS)
    except WorktreeError as error:
        logger.warning("The worktree keeps its branch %s: %s", old, error.message)
        return old
    if result.returncode:
        logger.warning("The worktree keeps its branch %s: %s", old, _detail(result))
        return old
    return name


def _state_dir() -> str:
    """Give the app's local state folder.

    Returns:
        The folder.

    Raises:
        WorktreeError: Outside the desktop app.
    """
    if not settings.local_mode or not settings.local_state_dir:
        raise _failed("Worktrees work only in the desktop app.")
    return settings.local_state_dir


def _load(state_dir: str) -> dict[str, Any]:
    """Read the settings file.

    Args:
        state_dir: The app's local state folder.

    Returns:
        ``{settings, projects, directories}``; a missing or damaged part is empty.
    """
    try:
        data = json.loads((Path(state_dir) / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    data = data if isinstance(data, dict) else {}
    general, projects, folders = data.get("settings"), data.get("projects"), data.get("directories")
    return {
        "settings": general if isinstance(general, dict) else {},
        "projects": projects if isinstance(projects, dict) else {},
        "directories": [item for item in folders if isinstance(item, str)] if isinstance(folders, list) else [],
    }


def _store(data: dict[str, Any], state_dir: str) -> None:
    """Replace the settings file in one step.

    Args:
        data: The whole file.
        state_dir: The app's local state folder.
    """
    file = Path(state_dir) / SETTINGS_FILE
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    replace_file(tmp, file)


def _mode(value: Any) -> str | None:
    """Keep only a known mode.

    Args:
        value: The stored value.

    Returns:
        ``local``, ``worktree`` or ``None``.
    """
    return value if value in ("local", "worktree") else None


def stored_modes(state_dir: str) -> tuple[str | None, dict[str, str]]:
    """Read where the user wants new chats to start, without the defaults.

    Args:
        state_dir: The app's local state folder.

    Returns:
        The general mode, or ``None`` when the user made no choice, and the mode of each project that has its own.
    """
    with _settings_lock:
        data = _load(state_dir)
    modes = {
        folder: _mode(project.get("default_env_mode"))
        for folder, project in data["projects"].items()
        if isinstance(project, dict)
    }
    return _mode(data["settings"].get("default_env_mode")), {folder: mode for folder, mode in modes.items() if mode}


def _directory_key() -> str:
    """Name the stored folder for new worktrees.

    Returns:
        The key. A folder of Windows and one of the Linux system that runs the engine never replace each other.
    """
    return "linux_worktrees_directory" if wsl_engine.is_on() else "worktrees_directory"


def _check_linux_directory(setting: str) -> None:
    """Check a folder for new worktrees in the Linux system that runs the engine, which makes them there.

    Args:
        setting: The user's setting; empty for the default folder.

    Raises:
        WorktreeError: ``agent.worktree.invalid`` for a relative or Windows path, the root or a home folder.
    """
    if not setting:
        return
    folder = wsl_engine.expand(setting)
    home = PurePosixPath(settings.engine_wsl_home)
    path = PurePosixPath(folder)
    if not wsl_engine.is_plain(folder) or ".." in path.parts or path == home or path in home.parents:
        raise WorktreeError(
            "agent.worktree.invalid",
            f'The worktree location "{setting}" must be an absolute folder of the Linux system, not its root '
            "or your home folder.",
        )


def read_settings() -> dict[str, Any]:
    """Read the general settings.

    Returns:
        ``{default_env_mode, start_from_origin, worktrees_directory}``.
    """
    stored = _load(_state_dir())["settings"]
    folder = stored.get(_directory_key())
    return {
        "default_env_mode": _mode(stored.get("default_env_mode")) or "local",
        "start_from_origin": stored.get("start_from_origin") is True,
        "worktrees_directory": folder if isinstance(folder, str) else "",
    }


def write_settings(default_env_mode: str, start_from_origin: bool, worktrees_directory: str) -> dict[str, Any]:
    """Store the general settings.

    Args:
        default_env_mode: ``local`` or ``worktree``, for new chats.
        start_from_origin: Whether a new worktree starts from the branch on the remote.
        worktrees_directory: The folder for new worktrees; empty for the default one.

    Returns:
        The stored settings.

    Raises:
        WorktreeError: ``agent.worktree.invalid`` for a folder that cannot hold worktrees.
    """
    state_dir = _state_dir()
    directory = worktrees_directory.strip()
    key = _directory_key()
    if wsl_engine.is_on():
        _check_linux_directory(directory)
    else:
        _directory(directory)
    with _settings_lock:
        data = _load(state_dir)
        old = data["settings"].get("worktrees_directory")
        # The worktrees in the old folder stay Skynet's, so the app can still remove them.
        if (
            key == "worktrees_directory"
            and isinstance(old, str)
            and old
            and old != directory
            and old not in data["directories"]
        ):
            data["directories"].append(old)
        data["settings"] = {
            **data["settings"],
            "default_env_mode": default_env_mode,
            "start_from_origin": start_from_origin,
            key: directory,
        }
        _store(data, state_dir)
    return read_settings()


def read_project(folder: str | PurePath) -> dict[str, Any]:
    """Read one project's settings.

    Args:
        folder: The project folder.

    Returns:
        ``{default_env_mode, setup_command}``; ``None`` is the general setting, or no command.
    """
    entry = _load(_state_dir())["projects"].get(wsl_engine.project_key(folder))
    entry = entry if isinstance(entry, dict) else {}
    command = entry.get("setup_command")
    return {
        "default_env_mode": _mode(entry.get("default_env_mode")),
        "setup_command": command if isinstance(command, str) and command else None,
    }


def write_project(folder: str | PurePath, default_env_mode: str | None, setup_command: str | None) -> dict[str, Any]:
    """Store one project's settings.

    Args:
        folder: The project folder.
        default_env_mode: The mode of its new chats; ``None`` for the general setting.
        setup_command: The command that the user typed; blank or ``None`` for no command.

    Returns:
        The stored settings.
    """
    state_dir = _state_dir()
    with _settings_lock:
        data = _load(state_dir)
        data["projects"][wsl_engine.project_key(folder)] = {
            "default_env_mode": default_env_mode,
            "setup_command": (setup_command or "").strip() or None,
        }
        _store(data, state_dir)
    return read_project(folder)


def _directory(setting: str) -> Path:
    """Find the folder for new worktrees.

    The default is outside the app's data folder, because a CLI's sandbox may not write there.

    Args:
        setting: The user's setting; empty for the default folder.

    Returns:
        The real folder.

    Raises:
        WorktreeError: ``agent.worktree.invalid`` for a relative path, a drive root or a home folder.
    """
    folder = Path(os.path.expanduser(setting)) if setting else Path.home() / ".skynet" / "worktrees"  # noqa: PTH111
    if not folder.is_absolute() or folder.parent == folder or is_broad_root(folder):
        raise WorktreeError(
            "agent.worktree.invalid",
            f'The worktree location "{setting}" must be an absolute folder on this computer, not a drive root '
            "or your home folder.",
        )
    return Path(os.path.realpath(folder))


def is_managed(path: str | Path) -> bool:
    """Tell whether a worktree is inside a folder where Skynet makes worktrees.

    Args:
        path: The worktree's absolute path.

    Returns:
        True when its real path is below the default folder, the user's folder or an earlier one.
    """
    if not Path(path).is_absolute():
        return False
    real = Path(os.path.realpath(path))
    data = _load(_state_dir())
    for setting in ("", data["settings"].get("worktrees_directory"), *data["directories"]):
        if not isinstance(setting, str):
            continue
        with contextlib.suppress(WorktreeError):
            root = _directory(setting)
            if real != root and real.is_relative_to(root):
                return True
    return False


def _listed(project: str | Path) -> list[dict[str, str]]:
    """Read ``git worktree list``.

    Args:
        project: The project folder.

    Returns:
        The lines of each entry as names and values; the first entry is the main checkout.
    """
    text = _output(project, "worktree", "list", "--porcelain") or ""
    entries = []
    for block in text.split("\n\n"):
        entry = {}
        for line in block.splitlines():
            name, _, value = line.partition(" ")
            entry[name] = value
        if "worktree" in entry:
            entries.append(entry)
    return entries


def _points_back(project: str | Path, path: Path) -> bool:
    """Tell whether a listed folder is really a worktree of this repository.

    An agent can write the list in the repository's ``.git`` folder. So the folder itself must
    name the repository too, else a changed entry could open any folder of the user's.

    Args:
        project: The project folder.
        path: The listed folder.

    Returns:
        True when both name the same repository.
    """
    if not (path / ".git").is_file():
        return False
    command = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    ours, theirs = _output(project, *command), _output(path, *command)
    return ours is not None and theirs is not None and os.path.realpath(ours) == os.path.realpath(theirs)


def reusable(project: str | Path) -> list[Worktree]:
    """List the worktrees of a project that a chat may use.

    Args:
        project: The project folder.

    Returns:
        The linked worktrees that are on the disk. The main checkout, a worktree that Git would
        prune and the project folder itself are not in the list.
    """
    own = Path(os.path.realpath(project))
    found = []
    for entry in _listed(project)[1:]:
        path = Path(os.path.realpath(entry["worktree"]))
        if "prunable" in entry or "bare" in entry or not path.is_dir() or own.is_relative_to(path):
            continue
        if is_broad_root(path) or not _points_back(project, path):
            continue
        branch = entry.get("branch", "").removeprefix("refs/heads/")
        found.append(Worktree(path, branch or None))
    return found


def find_reusable(project: str | Path, path: str) -> Worktree | None:
    """Check a worktree path from the client against Git's own list.

    Args:
        project: The project folder.
        path: The path that the client sent.

    Returns:
        The worktree, with its branch from Git, or ``None``.
    """
    if not Path(path).is_absolute():
        return None
    try:
        # Windows would send the user's login to the server that a link leads to.
        check_links(path)
        real = Path(path).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return next((worktree for worktree in reusable(project) if worktree.path == real), None)


def _remote_names(project: str | Path) -> list[str]:
    """List the remotes, with ``origin`` first.

    Args:
        project: The project folder.

    Returns:
        The names.
    """
    names = (_output(project, "remote") or "").splitlines()
    return sorted(names, key=lambda name: name != "origin")


def _remote_default(project: str | Path) -> tuple[str, str] | None:
    """Find the default branch of the project's first remote.

    Args:
        project: The project folder.

    Returns:
        The remote and the branch, or ``None``.
    """
    for remote in _remote_names(project)[:1]:
        prefix = f"refs/remotes/{remote}/"
        ref = _output(project, "symbolic-ref", "-q", f"{prefix}HEAD") or ""
        if ref.startswith(prefix):
            return remote, ref.removeprefix(prefix)
    return None


def options(project: str | Path) -> dict[str, Any]:
    """Describe the branches that a new worktree can start from, and the worktrees to reuse.

    Args:
        project: The project folder.

    Returns:
        ``{git, current_branch, default_base, branches}``.
    """
    if not is_repository(project):
        return {"git": False, "current_branch": None, "default_base": None, "branches": []}
    current = _output(project, "symbolic-ref", "--short", "-q", "HEAD") or None
    text = _output(
        project,
        "for-each-ref",
        "--sort=-committerdate",
        "--format=%(refname)%09%(symref)",
        "refs/heads",
        "refs/remotes",
    )
    refs = [line.split("\t") for line in (text or "").splitlines()]
    local = {ref.removeprefix("refs/heads/") for ref, _ in refs if ref.startswith("refs/heads/")}
    remotes = sorted(_remote_names(project), key=len, reverse=True)
    paths = {worktree.branch: str(worktree.path) for worktree in reusable(project)}
    default_base = None
    if default := _remote_default(project):
        default_base = default[1] if default[1] in local else "/".join(default)
    rows = []
    for ref, link in refs:
        remote_ref = ref.startswith("refs/remotes/")
        name = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
        if remote_ref:
            remote = next((item for item in remotes if name.startswith(f"{item}/")), None)
            # ``origin/HEAD`` is only a link, and a local branch stands for its remote copy too.
            if link or remote is None or name.removeprefix(f"{remote}/") in local:
                continue
        rows.append(
            {
                "name": name,
                "remote": remote_ref,
                "current": not remote_ref and name == current,
                "default": name == default_base,
                "worktree_path": None if remote_ref else paths.get(name),
            }
        )
    rows.sort(key=lambda row: (not row["current"], not row["default"]))
    return {"git": True, "current_branch": current, "default_base": default_base, "branches": rows}


def _base_remote(project: str | Path, base: str) -> tuple[str, str] | None:
    """Find the branch on a remote that a base branch follows.

    Args:
        project: The project folder.
        base: The base branch, such as ``main`` or ``origin/main``.

    Returns:
        The remote and the branch, or ``None`` when no known remote can have it.
    """
    remotes = _remote_names(project)
    remote, branch = "origin", base
    if _has_ref(project, f"refs/heads/{base}"):
        line = _output(
            project, "for-each-ref", "--format=%(upstream:remotename)%09%(upstream:remoteref)", f"refs/heads/{base}"
        )
        name, _, merge = (line or "").partition("\t")
        if name in remotes and merge.startswith("refs/heads/"):
            remote, branch = name, merge.removeprefix("refs/heads/")
    else:
        for name in sorted(remotes, key=len, reverse=True):
            if base.startswith(f"{name}/"):
                remote, branch = name, base.removeprefix(f"{name}/")
                break
    if remote not in remotes or not branch or branch == "HEAD" or branch.startswith("-"):
        return None
    return None if _BAD_REMOTE_BRANCH.search(branch) else (remote, branch)


def _fetch(project: str | Path, remote: str, branch: str) -> str | None:
    """Get the newest commit of a branch on a remote.

    Args:
        project: The project folder.
        remote: A remote of the project.
        branch: The branch there.

    Returns:
        The commit id, or ``None`` when the remote has no such branch. An old copy of a deleted
        branch is not used.

    Raises:
        WorktreeError: When the remote does not answer.
    """
    tracking = f"refs/remotes/{remote}/{branch}"
    refspec = f"+refs/heads/{branch}:{tracking}"
    result = _run(project, "fetch", "--quiet", "--no-tags", "--", remote, refspec, timeout=_FETCH_SECONDS)
    if result.returncode:
        if "couldn't find remote ref" in result.stderr.lower():
            return None
        raise _failed(f"Could not get {branch} from {remote}: {_detail(result)}")
    return _commit(project, tracking)


def _fallback_base(project: str | Path) -> str | None:
    """Find a commit to start from when the wanted branch is gone.

    Args:
        project: The project folder.

    Returns:
        The remote's default branch, else the current commit; ``None`` in a repository with no commit.
    """
    if default := _remote_default(project):
        try:
            commit = _fetch(project, *default)
        except WorktreeError:
            commit = _commit(project, f"refs/remotes/{default[0]}/{default[1]}")
        if commit:
            return commit
    return _commit(project, "HEAD")


def _start_commit(project: str | Path, base: str | None, from_origin: bool) -> str:
    """Choose the commit that a new worktree starts from.

    Args:
        project: The project folder.
        base: The branch that the user chose; ``None`` for the current one.
        from_origin: Whether to get the branch from its remote first.

    Returns:
        The commit id.

    Raises:
        WorktreeError: When there is no commit, or the remote does not answer.
    """
    wanted = base or _output(project, "symbolic-ref", "--short", "-q", "HEAD") or "HEAD"
    commit = None
    if from_origin and (source := _base_remote(project, wanted)):
        commit = _fetch(project, *source)
    commit = commit or _commit(project, f"refs/heads/{wanted}") or _commit(project, wanted) or _fallback_base(project)
    if commit is None:
        raise _failed("The project has no commit yet. Make a first commit, then try again.")
    return commit


def _check_tracked(project: str) -> None:
    """Refuse a folder that its repository does not hold, because the worktree would not have it.

    Args:
        project: The project folder.

    Raises:
        WorktreeError: For an untracked folder inside a repository.
    """
    inside = _output(project, "rev-parse", "--show-prefix")
    if inside and not _output(project, "rev-parse", "--verify", "--quiet", "HEAD:./"):
        root = _output(project, "rev-parse", "--show-toplevel")
        raise _failed(
            f'Cannot make a worktree from "{project}", because the Git repository at "{root}" does not track it. '
            "Open the repository's root as the project, or run git init in the project folder."
        )


def _new_folder(project: str, branch: str) -> Path:
    """Choose the folder of a new worktree.

    Args:
        project: The project folder.
        branch: The worktree's branch.

    Returns:
        A path that does not exist: ``<worktrees folder>/<project name>/<branch>-<hash>``.
    """
    common = _output(project, "rev-parse", "--path-format=absolute", "--git-common-dir") or project
    digest = hashlib.sha256(f"{common}\0{branch}".encode()).hexdigest()[:16]
    short = branch.replace("/", "-").encode()[:_FOLDER_NAME_BYTES].decode(errors="ignore")
    # A worktree that Skynet makes itself is on this system, also while the engine runs in WSL.
    setting = _load(_state_dir())["settings"].get("worktrees_directory")
    base = _directory(setting if isinstance(setting, str) else "") / Path(project).name / f"{short}-{digest}"
    folder, suffix = base, 2
    while os.path.lexists(folder):
        folder, suffix = base.with_name(f"{base.name}-{suffix}"), suffix + 1
    return folder


def _add_submodules(folder: str) -> None:
    """Fill the submodules of a new worktree; a failure only gets a log line, as in T3 Code.

    Args:
        folder: The worktree.
    """
    try:
        if not _output(folder, "ls-tree", "-z", "HEAD", "--", ":/.gitmodules"):
            return
        result = _run(folder, "submodule", "update", "--init", "--recursive", timeout=None)
        if result.returncode:
            logger.warning("The submodules of the worktree %s are not complete: %s", folder, _detail(result))
    except WorktreeError as error:
        logger.warning("The submodules of the worktree %s are not complete: %s", folder, error.message)


def create(project: str, base: str | None, from_origin: bool) -> Created:
    """Make a worktree with its own new branch.

    Args:
        project: The project folder.
        base: The branch to start from; ``None`` for the current one.
        from_origin: Whether to start from the branch on its remote.

    Returns:
        The new worktree.

    Raises:
        WorktreeError: ``agent.worktree.create_failed``. Nothing of this attempt is then left.
    """
    project = os.path.realpath(project)
    with lock(project):
        _check_tracked(project)
        commit = _start_commit(project, base, from_origin)
        # A branch with the name of the prefix blocks every branch below it.
        joiner = "-" if _has_ref(project, f"refs/heads/{BRANCH_PREFIX}") else "/"
        branch = _free_name(_local_branches(project), f"{BRANCH_PREFIX}{joiner}{secrets.token_hex(4)}")
        folder = _new_folder(project, branch)
        try:
            folder.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise _failed(f"Could not make the folder {folder.parent}: {error.strerror}") from error
        made = _run(project, "branch", "--no-track", "--", branch, commit)
        if made.returncode:
            raise _failed(_detail(made))
        created = Created(project, str(folder), branch)
        try:
            added = _run(project, "worktree", "add", "--", str(folder), branch, timeout=None)
            if added.returncode:
                raise _failed(_detail(added))
            _add_submodules(str(folder))
            record_worktree(folder, project, _state_dir())
        except OSError as error:
            discard(created)
            raise _failed(f"Could not save the worktree: {error.strerror}") from error
        except BaseException:
            discard(created)
            raise
        return created


def discard(created: Created) -> None:
    """Undo one attempt: remove only the worktree and the branch that it made.

    Args:
        created: The result of :func:`create`.
    """
    with contextlib.suppress(WorktreeError), lock(created.project):
        stop_setup(created.path)
        _run(created.project, "worktree", "remove", "--force", "--", created.path, timeout=_REMOVE_SECONDS)
        # Git can leave a folder that it did not finish. The path did not exist before this attempt.
        remove_tree(Path(created.path))
        _run(created.project, "worktree", "prune")
        _run(created.project, "branch", "-D", "--", created.branch)


def is_removed(path: str | Path) -> bool:
    """Tell whether a worktree's folder is gone, or holds only what a removal left behind.

    Args:
        path: The worktree.

    Returns:
        True when no user file is there.
    """
    folder = Path(path)
    if not os.path.lexists(folder):
        return True
    try:
        entries = list(folder.iterdir())
    except OSError:
        return False
    return all(entry.name in _LEFTOVERS and entry.is_dir() and not entry.is_symlink() for entry in entries)


def recreate(project: str, path: str, branch: str) -> None:
    """Check a removed worktree out again at its old place.

    Args:
        project: The project folder.
        path: The worktree.
        branch: Its branch. A deleted one starts again from its remote copy or the project's commit.

    Raises:
        WorktreeError: ``agent.worktree.missing`` for a folder that is not Skynet's or is not
            removed; ``agent.worktree.create_failed`` when git refuses.
    """
    with lock(project), lock(path):
        if not is_managed(path) or not is_removed(path):
            raise WorktreeError("agent.worktree.missing", f"The worktree folder {path} is gone.")
        folder = Path(path)
        for entry in list(folder.iterdir()) if folder.is_dir() else ():
            remove_tree(entry)
        _run(project, "worktree", "prune")
        problem = f"Could not make the worktree for branch '{branch}' at {path} again"
        new_branch = not _has_ref(project, f"refs/heads/{branch}")
        if new_branch:
            copies = [f"refs/remotes/{remote}/{branch}" for remote in _remote_names(project)]
            commit = next((found for ref in [*copies, "HEAD"] if (found := _commit(project, ref))), None)
            if commit is None:
                raise _failed(f"{problem}: the project has no commit to start it from.")
            made = _run(project, "branch", "--no-track", "--", branch, commit)
            if made.returncode:
                raise _failed(f"{problem}: {_detail(made)}")
        try:
            folder.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise _failed(f"{problem}: {error.strerror}") from error
        added = _run(project, "worktree", "add", "--", path, branch, timeout=None)
        if added.returncode:
            if new_branch:
                _run(project, "branch", "-D", "--", branch)
            raise _failed(f"{problem}: {_detail(added)}")
        _add_submodules(path)
        record_worktree(path, project, _state_dir())


def start_setup(project: str, folder: str) -> subprocess.Popen[Any] | None:
    """Start the project's setup command in a worktree, and do not wait for it, as T3 Code does.

    Args:
        project: The project folder, whose settings hold the command.
        folder: The worktree.

    Returns:
        The running command, or ``None`` when it did not start.
    """
    command = read_project(project)["setup_command"]
    if command is None:
        return None
    env = {**cli_env(), "SKYNET_PROJECT_ROOT": project, "SKYNET_WORKTREE_PATH": folder}
    shell = default_shell()
    if not IS_WINDOWS:
        argv = [shell, "-lc", command]
    elif Path(shell).name.lower() == "cmd.exe":
        argv = [shell, "/d", "/s", "/c", command]
    else:
        argv = [shell, "-NoLogo", "-Command", command]
    stop_setup(folder)
    try:
        # The output can hold a secret of the user's, so nothing keeps it.
        process = subprocess.Popen(
            argv,
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **new_group_kwargs(),
        )
    except OSError as error:
        logger.warning("The setup command of %s did not start: %s", folder, error)
        return None
    _SETUPS[folder] = process
    return process


def stop_setup(folder: str) -> None:
    """Stop the setup command of a worktree, and what it left in the background.

    Args:
        folder: The worktree.
    """
    process = _SETUPS.pop(folder, None)
    # An ended command can leave a server in its group. No ``poll`` first: it frees the process id, and then another
    # group can have it.
    if process is not None and process.returncode is None:
        kill_tree(process)


@atexit.register
def _stop_setups() -> None:
    """Stop every setup command when the app ends."""
    for folder in list(_SETUPS):
        stop_setup(folder)


def is_dirty(folder: str | Path) -> bool:
    """Tell whether a worktree holds work that a removal would lose.

    Args:
        folder: The worktree.

    Returns:
        True for uncommitted or untracked files, and for a rebase or merge that waits. Also true
        when git does not answer. False when the folder is gone.
    """
    if is_removed(folder):
        return False
    try:
        status = _output(folder, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none")
        admin = _output(folder, "rev-parse", "--path-format=absolute", "--git-dir")
    except WorktreeError:
        return True
    return status is None or bool(status) or admin is None or any((Path(admin) / name).exists() for name in _PAUSED)


def remove(project: str, path: str, *, force: bool) -> None:
    """Remove a worktree that Skynet made. Its branch stays, as in T3 Code.

    Args:
        project: The project folder.
        path: The worktree from Skynet's own record, never from the client.
        force: Whether the user agreed to lose uncommitted work.

    Raises:
        WorktreeError: ``agent.worktree.not_managed`` for a folder that is not Skynet's or not in
            Git's list, ``agent.worktree.dirty`` for uncommitted work without ``force``, and
            ``agent.worktree.remove_failed`` when git refuses.
    """
    with lock(project), lock(path):
        if not is_managed(path):
            raise WorktreeError("agent.worktree.not_managed", f"Skynet did not make the worktree {path}.")
        gone = not os.path.lexists(path)
        # The user can have removed the whole project: then nothing is left to remove.
        if gone and not Path(project).is_dir():
            return
        real = os.path.realpath(path)
        try:
            listed = any(os.path.realpath(entry["worktree"]) == real for entry in _listed(project)[1:])
            if not listed:
                if gone:
                    return
                raise WorktreeError("agent.worktree.not_managed", f"Git does not list {path} as a worktree.")
            if not force and is_dirty(path):
                raise WorktreeError("agent.worktree.dirty", f"The worktree {path} has uncommitted changes.")
            stop_setup(path)
            # Git needs the flag for a worktree with submodules, also a clean one.
            forced = force or bool(not gone and _output(path, "ls-files", "--", ":/.gitmodules"))
            flags = ["--force"] if forced else []
            result = _run(project, "worktree", "remove", *flags, "--", path, timeout=_REMOVE_SECONDS)
        except WorktreeError as error:
            if error.code != "agent.worktree.create_failed":
                raise
            raise WorktreeError("agent.worktree.remove_failed", error.message) from error
        if result.returncode:
            raise WorktreeError("agent.worktree.remove_failed", _detail(result))


def overlaps(folder: str | Path, others: Iterable[str | Path]) -> bool:
    """Tell whether another chat works inside this folder, or in a folder that holds it.

    Args:
        folder: The worktree.
        others: The folders of the other chats.

    Returns:
        True when a file restore could change the files of another chat.
    """
    own = Path(os.path.realpath(folder))
    reals = (Path(os.path.realpath(other)) for other in others)
    return any(own.is_relative_to(real) or real.is_relative_to(own) for real in reals)
