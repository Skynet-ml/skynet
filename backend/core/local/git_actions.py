"""Do a small, fixed list of Git and pull request actions in one repository folder (SKY-1715).

The caller decides who may act and in which folder. This module takes a folder
path, does one action, and answers with a typed result or a
:class:`GitActionError`. :func:`to_answer` gives a result the field names of
the ``git`` commands in :mod:`core.remote_control.protocol`.

A folder can hold a hostile repository, so these rules hold for each action:

- **Reads start no program.** ``git status`` can start a file watcher, a clean
  filter, a hook, a fetch of a missing object, and Git in a submodule. A
  repository can name its filters as it wants, so a list of settings to turn off
  has a gap. The status runs against a private, empty Git folder that borrows
  only the index and the objects, plus a few harmless settings. The other reads
  use Git commands that read no file content, with hooks and transports off.
- **Writes are bound.** The caller sends the branch, the commit and the remote
  key that the person saw. A commit also names the hash of each file. The commit
  is built from the bytes that were compared, in an index of its own. So a later
  change on disk, or other staged work, cannot get into it.
- **One address.** A push or a pull goes to the address that was compared,
  through a remote with a random name that only this command knows. So settings
  such as ``remote.origin.mirror``, ``pushurl`` or ``receivepack`` have no effect.
- **Nothing is lost.** There is no force push, reset, branch delete, or change of
  a remote. The one setting that changes is the upstream of a branch that has none,
  at its first push. Git also may not overwrite ignored files.
- **No unknown program.** With :func:`guarded`, each write first compares the hooks
  and the programs of the settings with the ones that the person approved.
  :mod:`core.local.git_programs` says what this covers and what not. A switch and a
  pull bring other files. So they are refused when they change such a program, and
  their hook runs only after a new comparison.
- **Fixed texts.** An error has the text of its code and at most the path of a file.
  What Git, a hook or a server printed can hold a secret, so it goes nowhere.

Only the diff takes a pathspec, and Git reads it as a plain name, not as a pattern. Commit, push,
pull and switch run the hooks, filters and signing program of the user, as Git
does. Git cannot stop such a program from opening its own window. The macOS
keychain and a GPG pinentry are examples.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path
from typing import Any, Literal

from ..connectors.github import BRANCH_LIMIT
from ..connectors.github_repo import RepoFetchError, git_command, git_environment
from ..platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from ..remote_control.protocol import PROJECT_PATH
from ..safe_paths import check_name, entry_mode, is_redirect, list_names, open_below, parent_of
from . import git_access, git_programs
from .claude_code import search_path
from .cli_probe import cli_env
from .git_programs import Approved, Programs
from .remote.private_files import is_private_file

AgentCheck = Callable[[], bool]
Guard = Callable[[], AbstractContextManager[None]]

BlockedReason = Literal[
    "conflict",
    "link",
    "name",
    "nested_repository",
    "partly_staged",
    "private",
    "too_large",
    "unreadable",
]
CheckState = Literal["passed", "failed", "running", "skipped"]

MESSAGES = {
    "agent_working": "An agent works in this folder. Wait until it stops.",
    "bad_branch_name": "This branch name is not allowed.",
    "bad_message": "The text is empty or too long, or it has characters that are not allowed.",
    "branch_exists": "A branch with this name exists.",
    "branch_in_use": "This branch is open in another folder of the repository.",
    "branch_not_found": "This branch is not in the folder.",
    "conflicts": "The folder has files with conflicts. Solve them on your computer.",
    "default_branch": "This is the default branch. Make a new branch first.",
    "default_branch_unknown": "The default branch is not known, and this name is often the default. Make a new branch first.",
    "detached_head": "The folder is not on a branch. Switch to a branch on your computer.",
    "diverged": "The branch and the remote branch both have new commits. Merge them on your computer.",
    "drafts_not_supported": "This repository does not allow draft pull requests.",
    "file_changed": "A chosen file changed after the status.",
    "file_refused": "A chosen file cannot be committed from here.",
    "fork_not_supported": "Pull and push use two different repositories. Open the pull request on your computer.",
    "git_failed": "Git could not do this.",
    "git_missing": "Git is not installed on this computer.",
    "git_too_old": "Git on this computer is too old. Install Git 2.36 or later.",
    "github_cli_missing": "The GitHub CLI (gh) is not installed on this computer.",
    "hook_changed_files": "A Git hook changed the files to commit. Look at the files again.",
    "hook_failed": "A Git hook refused this or failed.",
    "hook_timeout": "A Git hook ran out of time.",
    "hooks_changed": "The Git hooks or programs of this folder are new or changed. Allow them on your computer.",
    "local_changes": "Files in the folder have changes that this would overwrite.",
    "merge_in_progress": "A merge, cherry-pick, revert or bisect is not finished. Finish it on your computer.",
    "no_connection": "The computer cannot reach the remote.",
    "no_identity": "Git does not know your name and email. Set them on your computer.",
    "no_remote": "This repository has no remote.",
    "no_remote_branch": "This branch is not on the remote.",
    "not_github": "The remote is not on github.com, so this works only on your computer.",
    "not_pushed": "The remote does not have this commit on this branch. Push first.",
    "not_repository": "This folder is not a Git repository.",
    "not_repository_root": "This folder is only a part of a repository. Allow its top folder.",
    "not_signed_in": "Sign in on your computer.",
    "nothing_to_commit": "The chosen files have no change to commit.",
    "private_file": "A chosen file is private, so a phone cannot see or commit it.",
    "pull_request_exists": "This branch has an open pull request.",
    "pull_request_failed": "GitHub did not accept the pull request.",
    "rebase_in_progress": "A rebase is not finished. Finish it on your computer.",
    "remote_moved": "The remote branch has commits that this folder does not have. Pull first.",
    "remote_refused": "The remote refused the push.",
    "repository_busy": "Another Git command works in this folder. Try again.",
    "same_branch": "A pull request needs two different branches.",
    "signing_failed": "Git could not sign the commit. Unlock your signing key on your computer.",
    "state_changed": "The branch, commit or remote changed after the status.",
    "timed_out": "Git ran out of time.",
    "too_large": "This is too large to do from here.",
    "unborn_branch": "The branch has no commit. Make the first commit on your computer.",
    "unsupported_remote": "Skynet does not support this kind of remote address.",
    "unsupported_repository": "Skynet does not support the Git folder of this repository.",
}
# After one of these, the caller sends a new status.
STALE_CODES = frozenset({"state_changed", "file_changed", "hook_changed_files"})
# The reasons that the phone knows. Each other code is its own reason, and the phone shows its message.
REASONS = {
    **dict.fromkeys(STALE_CODES, "changed"),
    "agent_working": "agent_works",
    "branch_exists": "branch_exists",
    "conflicts": "conflicts",
    "default_branch": "default_branch",
    "default_branch_unknown": "default_branch",
    "detached_head": "detached",
    "diverged": "not_fast_forward",
    "local_changes": "conflicts",
    "no_connection": "host_unreachable",
    "not_github": "not_on_github",
    "not_signed_in": "not_signed_in",
    "private_file": "private_file",
    "remote_moved": "rejected",
    "remote_refused": "push_refused",
}

MAX_STATUS_FILES = 500
MAX_COMMIT_FILES = 200
MAX_FILE_BYTES = 50 * 1024**2
# One status or commit reads at most this much file content.
MAX_TOTAL_BYTES = 200 * 1024**2
MAX_MESSAGE_CHARS = 20_000
MAX_TITLE_CHARS = 256
MAX_BODY_CHARS = 60_000
_MAX_OUTPUT_BYTES = 32 * 1024**2
_MAX_INFO_BYTES = 1024**2
_MAX_LFS_BYTES = 1024**3
_MAX_ADDRESS_CHARS = 600
_MAX_DIFF_BYTES = 256 * 1024
_MAX_SHOWN_CHARS = 4096
_MAX_CHECKS = 100
_READ_SECONDS = 60.0
_NETWORK_SECONDS = 180.0
# A commit must also work offline, so its question to the remote ends soon.
_ASK_SECONDS = 8.0
_DEFAULT_KEPT_SECONDS = 300.0
_HOOK_SECONDS = 300.0
_STOP_SECONDS = 2.0

# ``git hook run`` came with 2.36, and GIT_CONFIG_GLOBAL with 2.32.
_MIN_GIT = (2, 36)
# Extra names that a Git, SSH or GPG program needs. None holds a secret.
_KEPT_ENV = (
    "SSH_AUTH_SOCK",
    "GNUPGHOME",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_SSL_CAINFO",
    "PROGRAMFILES",
    "HOMEDRIVE",
    "HOMEPATH",
)
# These settings change how Git compares a file. None of them names a program.
_STATUS_SETTINGS = (
    "core.attributesfile",
    "core.autocrlf",
    "core.checkstat",
    "core.eol",
    "core.excludesfile",
    "core.filemode",
    "core.ignorecase",
    "core.precomposeunicode",
    "core.symlinks",
    "core.trustctime",
)
_NO_PROGRAMS = (
    ("core.fsmonitor", "false"),
    ("core.hooksPath", os.devnull),
    ("submodule.recurse", "false"),
    ("log.showSignature", "false"),
)
_WRITE_SETTINGS = (
    ("core.fsmonitor", "false"),
    ("submodule.recurse", "false"),
    ("user.useConfigOnly", "true"),
    ("gc.auto", "0"),
    ("maintenance.auto", "false"),
)
_PUSH_SETTINGS = (
    ("push.followTags", "false"),
    ("push.recurseSubmodules", "no"),
    ("push.gpgSign", "false"),
    # A server can merge or skip its checks for such an option. An empty value clears the user's list.
    ("push.pushOption", ""),
)
# By default Git overwrites an ignored file, such as ``.env``, without a word.
_SWITCH = ("--no-guess", "--no-recurse-submodules", "--no-overwrite-ignore", "--no-progress")
# ``ext::`` and ``git-remote-*`` helpers start any program, and ``git://`` proves no server. A push to a local folder
# starts the hooks of that repository, and the person approved only this one.
_PROTOCOLS = "https:http:ssh"
_BUSY = re.compile(r"index\.lock|\.lock': File exists|Another git process")
_AUTH = re.compile(
    r"could not read (?:Username|Password)|Authentication failed|Permission denied|terminal prompts disabled"
    r"|Invalid username or|Host key verification failed|returned error: 40[13]|Repository not found|HTTP Basic: Access",
    re.IGNORECASE,
)
_OFFLINE = re.compile(
    r"Could not resolve|Connection (?:timed out|refused|reset)|Failed to connect|Network is unreachable"
    r"|Operation timed out|No route to host",
    re.IGNORECASE,
)
_OVERWRITE = re.compile(r"would be overwritten|would lose untracked|not uptodate|local changes", re.IGNORECASE)
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?)")
# Git also takes a user after more than two slashes.
_USER_INFO = re.compile(r"(:/{2,})[^/\n]*@")
_TOKEN = re.compile(
    r"\b(?:gh[a-z]_|github_pat_|glpat-|sk-)[A-Za-z0-9_-]{8,}|(?<=[?&])[\w.-]+=[^\s&'\"]+"
    r"|(?<=authorization: )\S+(?: \S+)?",
    re.IGNORECASE,
)
_REMOTE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*")
_GITHUB = re.compile(
    r"(?:https://(?:[^/@]*@)?github\.com/|(?:ssh://)?git@github\.com[:/]|ssh://git@ssh\.github\.com:443/)"
    r"([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?/?",
    re.IGNORECASE,
)
_LFS_POINTER = re.compile(
    rb"version https://git-lfs\.github\.com/spec/v1\n(?:ext-.*\n)*oid sha256:([0-9a-f]{64})\nsize (\d+)\n"
)
_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# A remote address can hold a password, so its key is a keyed hash that nobody can guess from.
_KEY = secrets.token_bytes(32)
# Entered around the start of each command that can change something or run a program of the user.
_GUARD: ContextVar[Guard] = ContextVar("git_guard", default=nullcontext)
# What the person approved for this folder. Without it, the caller takes the programs as they are.
_APPROVED: ContextVar[Approved | None] = ContextVar("git_approved", default=None)
# When every read of the caller must be over, on the monotonic clock.
_DEADLINE: ContextVar[float] = ContextVar("git_deadline", default=math.inf)
# (folder, remote key) -> when the remote last answered, and its default branch.
_LIVE_DEFAULTS: dict[tuple[Path, str], tuple[float, str]] = {}


class GitActionError(RuntimeError):
    """An action that was refused or failed, with a stable code and the reason for the phone."""

    def __init__(self, code: str, detail: str = "") -> None:
        """Hold the code, its message and more text.

        Args:
            code: A key of :data:`MESSAGES`.
            detail: The path of the file, and why it is refused.
        """
        super().__init__(f"{MESSAGES[code]} {detail}".strip())
        self.code = code
        self.reason = REASONS.get(code, code)
        self.message = MESSAGES[code]
        self.detail = detail


@contextlib.contextmanager
def guarded(guard: Guard, approved: Approved | None = None) -> Generator[None]:
    """Ask the caller again before each step of the writes in this block.

    A commit or a push has many steps and can take minutes. The guard is entered
    only around the start of a step, so it can hold a lock: it does not wait for a hook or for the network.

    Args:
        guard: Gives a block. It raises to stop the write.
        approved: The programs that may run. Each other one gives ``hooks_changed``.

    Yields:
        Nothing.
    """
    token, approved_token = _GUARD.set(guard), _APPROVED.set(approved)
    try:
        yield
    finally:
        _GUARD.reset(token)
        _APPROVED.reset(approved_token)


@contextlib.contextmanager
def finished_by(end: float) -> Generator[None]:
    """Stop the reads in this block at one moment, however many commands they need.

    Args:
        end: The moment, on the monotonic clock. A read after it gives ``timed_out``.

    Yields:
        Nothing.
    """
    token = _DEADLINE.set(end)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def _check_deadline() -> None:
    """Refuse to go on after the moment of :func:`finished_by`.

    Raises:
        GitActionError: ``timed_out``.
    """
    if time.monotonic() > _DEADLINE.get():
        raise GitActionError("timed_out")


@dataclass(frozen=True)
class Expected:
    """What the person saw: a write is refused when one of these changed."""

    branch: str
    commit: str
    remote_key: str


@dataclass(frozen=True)
class ChangedFile:
    """One changed file. A file with ``blocked`` has no hash and cannot be committed."""

    path: str
    change: Literal["added", "modified", "deleted"]
    private: bool
    staged: bool
    size: int | None = None
    hash: str | None = None
    blocked: BlockedReason | None = None


@dataclass(frozen=True)
class RepositoryStatus:
    """The state of a folder. ``problem`` is the code that each write answers in this state.

    ``ahead`` and ``behind`` compare the branch with the branch of the same name on the remote, as of the
    last fetch or push. They are ``None`` when the remote does not have it.
    """

    branch: str | None
    commit: str | None
    remote_key: str
    remote_address: str | None
    on_github: bool
    default_branch: str | None
    on_default_branch: bool
    problem: str | None
    ahead: int | None
    behind: int | None
    files: tuple[ChangedFile, ...]
    truncated: bool


@dataclass(frozen=True)
class FileState:
    """One file on disk: its change, and its mode and blob id. ``content`` is ``None`` for a file that is not there.

    A file that Skynet does not open, such as a private file, has the reason in place of the blob id.
    """

    change: Literal["added", "modified", "deleted"]
    content: str | None
    # The mode and blob id in the present commit, if the file is there.
    committed: str | None = None
    # Each id that a commit can give this content. It is empty for a file that Skynet does not open.
    forms: tuple[str, ...] = ()


@dataclass(frozen=True)
class FolderState:
    """The commit of a repository, and the files that are different from it."""

    root: Path
    commit: str
    files: dict[str, FileState]
    # What is there but not in ``files``. A folder ends with a slash and stands for all that is in it.
    unlisted: frozenset[str] = frozenset()
    # What a sparse checkout keeps off the disk, written in the same way.
    sparse: frozenset[str] = frozenset()


@dataclass(frozen=True)
class FileDiff:
    """The unified diff of one file. ``cut`` says that the end is missing because it is too long."""

    diff: str = field(repr=False)
    cut: bool


@dataclass(frozen=True)
class Branch:
    """One local branch."""

    name: str
    commit: str


@dataclass(frozen=True)
class BranchList:
    """The local branches, newest first, and the names that the remote had at the last fetch."""

    current: str | None
    default_branch: str | None
    branches: tuple[Branch, ...]
    remote_branches: tuple[str, ...]
    truncated: bool


@dataclass(frozen=True)
class ActionResult:
    """The branch and commit after a write. ``changed`` is false when there was nothing to do.

    ``upstream`` is true when a first push gave the branch its upstream.
    """

    branch: str
    commit: str
    changed: bool = True
    upstream: bool | None = None


@dataclass(frozen=True)
class PullRequest:
    """An open or new pull request."""

    number: int
    url: str
    draft: bool


@dataclass(frozen=True)
class PullRequestCheck:
    """One check of a pull request."""

    name: str
    state: CheckState


@dataclass(frozen=True)
class PullRequestState:
    """The pull request of the present branch and its checks."""

    number: int
    url: str
    title: str
    state: str
    draft: bool
    base: str
    commit: str
    review: str
    mergeable: str
    checks: tuple[PullRequestCheck, ...]


@dataclass(frozen=True)
class _Done:
    """A finished Git command."""

    code: int
    out: bytes
    err: str
    hook_failed: bool = False

    @property
    def text(self) -> str:
        """Return the output without its last line end.

        Returns:
            The text; bytes that are not UTF-8 become surrogates.
        """
        return self.out.decode("utf-8", "surrogateescape").removesuffix("\n")


@dataclass(frozen=True)
class _Remote:
    """A remote's name and the addresses that Git really uses for it."""

    name: str
    urls: tuple[str, ...]


@dataclass
class _Repo:
    """A checked repository and its present state."""

    root: Path
    git_dir: Path = Path()
    common_dir: Path = Path()
    config: dict[str, list[str]] = field(default_factory=dict)
    branch: str | None = None
    commit: str | None = None
    problem: str | None = None
    pull: _Remote | None = None
    push: _Remote | None = None
    defaults: tuple[str, ...] = ()
    file_mode: bool = True
    # What this look saw: the names in a folder, and whether a path is there only in other letter case.
    names: dict[str, frozenset[str]] = field(default_factory=dict)
    recased: dict[str, bool] = field(default_factory=dict)

    @property
    def remote_key(self) -> str:
        """Return a key that changes when a remote name or a real address changes.

        Returns:
            A keyed hash; it is only valid in this process.
        """
        return hmac.new(_KEY, repr((self.pull, self.push)).encode("utf-8", "surrogateescape"), "sha256").hexdigest()


@dataclass
class _Change:
    """One entry of ``git status``, with the modes in HEAD and in the index."""

    path: str
    kind: Literal["added", "modified", "deleted"]
    staged: bool
    head_mode: str = "000000"
    head_id: str = ""
    index_mode: str = "000000"
    index_id: str = ""
    blocked: BlockedReason | None = None


def to_answer(value: Any) -> Any:
    """Turn a result into the fields of an answer.

    Args:
        value: A result of this module, or a part of it.

    Returns:
        The same as plain JSON values. A field with no value is left out.
    """
    if is_dataclass(value):
        pairs = {item.name: getattr(value, item.name) for item in fields(value)}
        return {name: to_answer(item) for name, item in pairs.items() if item is not None}
    return [to_answer(item) for item in value] if isinstance(value, tuple) else value


def _clean(address: str) -> str:
    """Take the password, tokens, the home folder and control characters out of a remote address.

    Args:
        address: The address.

    Returns:
        The address, short enough to show.
    """
    # First the hidden characters: without them, the rest can become an address.
    text = "".join(char for char in _ANSI.sub("", address) if unicodedata.category(char)[0] != "C")
    text = _TOKEN.sub("***", _USER_INFO.sub(r"\1", text))
    home = Path.home()
    for path in (Path(os.path.realpath(home)), home):
        if path == Path(path.anchor):
            continue
        for form in {str(path), path.as_posix()}:
            text = re.sub(rf"(?<![\w.-]){re.escape(form)}(?![\w.-])", "~", text, flags=re.IGNORECASE)
    return text.strip()[-_MAX_ADDRESS_CHARS:]


def _environment(settings: tuple[tuple[str, str], ...], extra: Mapping[str, str], *, writes: bool) -> dict[str, str]:
    """Build the whole environment of a Git command.

    A hook runs with it, so it has no key of the backend. Each ``GIT_*`` name
    that could move Git to another folder or start a program is left out.

    Args:
        settings: Git settings that win over each file.
        extra: More variables.
        writes: Whether hooks may run and Git may use the network.

    Returns:
        The environment.
    """
    environment = {**cli_env(), **{name: os.environ[name] for name in _KEPT_ENV if name in os.environ}}
    # A part of PATH that is not a full path would find a program in the repository.
    parts = [part for part in search_path().split(os.pathsep) if Path(part).is_absolute()]
    environment = {name: value for name, value in environment.items() if name.upper() != "PATH"}
    environment["PATH"] = os.pathsep.join(parts)
    # The code reads Git's English texts, and a hook keeps its own character set.
    if locale := environment.pop("LC_ALL", ""):
        environment["LC_CTYPE"] = locale
    environment |= {"LC_MESSAGES": "C", "LANGUAGE": "", **git_access._NO_PROMPT, "GIT_EDITOR": ":"}
    if writes:
        environment["GIT_ALLOW_PROTOCOL"] = _PROTOCOLS
    else:
        # A read of a missing object would start a fetch, and older Git does not know GIT_NO_LAZY_FETCH.
        environment |= {"GIT_ALLOW_PROTOCOL": "none", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
    if IS_WINDOWS:
        settings = (*settings, ("core.longpaths", "true"))
    environment["GIT_CONFIG_COUNT"] = str(len(settings))
    for index, (key, value) in enumerate(settings):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    return git_environment({**environment, **extra})


def _stop(process: subprocess.Popen[Any]) -> None:
    """End Git and its children, and let Git remove its lock files first.

    Args:
        process: The process.
    """
    if not IS_WINDOWS:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(_STOP_SECONDS)
    kill_tree(process)
    process.wait()


def _git(
    root: Path,
    *arguments: str,
    writes: bool = False,
    plain: bool = False,
    settings: tuple[tuple[str, str], ...] = (),
    extra: Mapping[str, str] | None = None,
    data: bytes = b"",
    seconds: float = _READ_SECONDS,
    cut_at: int | None = None,
) -> _Done:
    """Run one Git command in the repository, with a time limit and an output limit.

    Args:
        root: The repository folder.
        *arguments: The arguments after ``git``.
        writes: Whether hooks, filters and the network are allowed.
        plain: Leave the settings as the user has them. Only for a command that starts no program.
        settings: More Git settings.
        extra: More environment variables.
        data: The input.
        seconds: The time limit.
        cut_at: Keep only this much output and stop Git there; ``None`` refuses too much output.

    Returns:
        The finished command, also when it failed.

    Raises:
        GitActionError: When Git is missing, runs out of time, or prints too much, or a program is not approved.
    """
    _check_deadline()
    if writes:
        _check_programs(root)
    try:
        # The other parts are settings for Skynet's own copies; they would change the line ends of the user's files.
        program = git_command()[0]
    except RepoFetchError as error:
        raise GitActionError("git_missing") from error
    usual = () if plain else _WRITE_SETTINGS if writes else _NO_PROGRAMS
    # Files, not pipes: a program that a hook leaves behind keeps a pipe open and would stop this read.
    with (
        tempfile.TemporaryFile() as source,
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        _trace() if writes else nullcontext() as trace,
    ):
        # Git tells there which hook runs. Its error text can come from the hook or from the server.
        traced = {"GIT_TRACE2_EVENT": str(trace)} if trace else {}
        environment = _environment((*usual, *settings), {**traced, **(extra or {})}, writes=writes)
        source.write(data)
        source.seek(0)
        try:
            with _GUARD.get()() if writes else nullcontext():
                process = subprocess.Popen(
                    [program, "--no-pager", *arguments],
                    cwd=root,
                    env=environment,
                    stdin=source,
                    stdout=out,
                    stderr=err,
                    **new_group_kwargs(),
                )
        except FileNotFoundError as error:
            raise GitActionError("git_missing" if root.is_dir() else "not_repository") from error
        except (OSError, ValueError) as error:
            raise GitActionError("git_failed") from error
        end = min(time.monotonic() + seconds, _DEADLINE.get())
        try:
            while True:
                try:
                    code = process.wait(0.25)
                    break
                except subprocess.TimeoutExpired:
                    code = None
                if time.monotonic() > end:
                    raise GitActionError("hook_timeout" if trace and _hooks(trace)[0] else "timed_out")
                if cut_at is not None and os.fstat(out.fileno()).st_size > cut_at:
                    code = 0
                    break
                if max(os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size) > _MAX_OUTPUT_BYTES:
                    raise GitActionError("too_large")
        finally:
            if process.returncode is None:
                _stop(process)
        if cut_at is None and os.fstat(out.fileno()).st_size > _MAX_OUTPUT_BYTES:
            raise GitActionError("too_large")
        out.seek(0)
        err.seek(max(0, os.fstat(err.fileno()).st_size - 64 * 1024))
        failed = code != 0 and trace is not None and _hooks(trace)[1]
        return _Done(code, out.read(cut_at), err.read().decode("utf-8", "replace"), failed)


@contextlib.contextmanager
def _trace() -> Generator[Path]:
    """Make a file for the events of one Git command.

    Yields:
        The path of the empty file.
    """
    handle, name = tempfile.mkstemp(prefix="skynet-git-")
    os.close(handle)
    try:
        yield Path(name)
    finally:
        # A program that a hook left behind can keep it open on Windows.
        with contextlib.suppress(OSError):
            Path(name).unlink()


def _hooks(trace: Path) -> tuple[bool, bool]:
    """Read what the hooks of a Git command did.

    Args:
        trace: The events of the command, one JSON object in each line.

    Returns:
        Whether a hook runs now, and whether one failed.
    """
    running, failed, first = set(), False, None
    for line in trace.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
            name, session, child = event["event"], event["sid"], event.get("child_id")
        except (KeyError, TypeError, ValueError):
            continue
        # A Git command in a hook writes to the same file, with a longer session name.
        first = first or session
        if session != first:
            continue
        if name == "child_start" and event.get("child_class") == "hook":
            running.add(child)
        elif name == "child_exit" and child in running:
            running.discard(child)
            failed = failed or event.get("code") != 0
    return bool(running), failed


def _read_settings(root: Path) -> list[tuple[str, str, str]]:
    """Read the settings as the user has them.

    Args:
        root: The repository folder.

    Returns:
        The scope, name and value of each one, in the order of Git.

    Raises:
        GitActionError: ``hooks_changed`` when Git cannot read them.
    """
    listed = _git(root, "config", "--list", "-z", "--show-scope", plain=True)
    parts = listed.out.decode("utf-8", "surrogateescape").split("\0")[:-1]
    if listed.code != 0 or len(parts) % 2:
        raise GitActionError("hooks_changed")
    return [(scope, *entry.partition("\n")[::2]) for scope, entry in zip(parts[::2], parts[1::2], strict=True)]


def _refuse_new_programs(root: Path, commit: str, new: str) -> None:
    """Stop a switch or a pull that replaces a program which the same step can start.

    Args:
        root: The repository folder.
        commit: The present commit.
        new: The commit whose files come.

    Raises:
        GitActionError: ``hooks_changed``. The person does this step at the computer.
    """
    if _APPROVED.get() is None:
        return
    options = ("-r", "-z", "--raw", "--no-renames", "--ignore-submodules=none")
    parts = _must(_git(root, "diff-tree", *options, commit, new)).out.decode("utf-8", "surrogateescape").split("\0")
    # Each entry starts with ":" and the two modes, and 120000 is a link.
    changed = [(path, "120000" in info[1:].split(" ")[:2]) for info, path in zip(parts[::2], parts[1::2], strict=False)]
    if git_programs.replaces_program(root, _read_settings(root), changed):
        raise GitActionError("hooks_changed")


def read_programs(folder: str | os.PathLike[str]) -> Programs:
    """Read which programs Git can start in a folder. It starts none of them.

    Args:
        folder: The top folder of a repository, or a folder without one.

    Returns:
        The programs, for the yes of the person.

    Raises:
        GitActionError: ``hooks_changed`` when nobody can tell which programs are there.
    """
    root = Path(os.path.realpath(folder))
    settings = _read_settings(root)
    dot_git = root / ".git"
    usual: Path | None = None
    if os.path.lexists(dot_git):
        # The common folder, because a linked worktree uses the hooks of its main repository.
        common = _git(root, "rev-parse", "--git-common-dir", plain=True)
        if common.code != 0:
            raise GitActionError("hooks_changed")
        usual = root / common.text / "hooks"
    try:
        own_values = set(git_access.gh_credentials()) if git_access.gh_installed() else set()
        return git_programs.read(root, settings, usual, own_values)
    except (git_programs.UnreadableError, RepoFetchError) as error:
        raise GitActionError("hooks_changed") from error


def _check_programs(root: Path) -> None:
    """Stop a command when a program that it can start is not the approved one.

    Args:
        root: The repository folder.

    Raises:
        GitActionError: ``hooks_changed``.
    """
    approved = _APPROVED.get()
    if approved is not None and not approved.allows(read_programs(root)):
        raise GitActionError("hooks_changed")


def _failure(done: _Done, code: str = "git_failed") -> GitActionError:
    """Turn a failed command into an error with a stable code.

    Args:
        done: The failed command.
        code: The code when the text matches no known cause.

    Returns:
        The error.
    """
    if done.hook_failed:
        code = "hook_failed"
    elif _BUSY.search(done.err):
        code = "repository_busy"
    elif "would be overwritten" in done.err:
        code = "local_changes"
    return GitActionError(code)


def _network_failure(done: _Done) -> GitActionError:
    """Turn a failed push, fetch or ``ls-remote`` into an error with a stable code.

    Args:
        done: The failed command.

    Returns:
        The error.
    """
    if done.hook_failed:
        return _failure(done)
    if re.search(r"transport '.*' not allowed|Unable to find remote helper", done.err):
        return GitActionError("unsupported_remote")
    if _AUTH.search(done.err):
        return GitActionError("not_signed_in")
    if _OFFLINE.search(done.err):
        return GitActionError("no_connection")
    return _failure(done)


def _must(done: _Done) -> _Done:
    """Return a command that worked.

    Args:
        done: The finished command.

    Returns:
        The same command.

    Raises:
        GitActionError: When it failed.
    """
    if done.code != 0:
        raise _failure(done)
    return done


def _same(first: Path, second: Path) -> bool:
    """Tell whether two paths are one folder or file.

    Args:
        first: One path.
        second: The other path.

    Returns:
        False also when one of them is missing.
    """
    try:
        return first.samefile(second)
    except (OSError, ValueError):
        return False


def _locate(folder: str | os.PathLike[str]) -> _Repo:
    """Find the Git folder, and refuse one that is not the folder's own.

    A ``.git`` file or link can point at the repository of another folder, and
    a write would then go there. A linked worktree is allowed, because its main
    repository names this folder too.

    Args:
        folder: The top folder of the repository.

    Returns:
        The repository, with its folders only.

    Raises:
        GitActionError: When the folder is not the top of a supported repository.
    """
    root = Path(os.path.realpath(folder))
    if not root.is_dir():
        raise GitActionError("not_repository")
    version = re.search(r"(\d+)\.(\d+)", _git(root, "version").text)
    if version is None or (int(version[1]), int(version[2])) < _MIN_GIT:
        raise GitActionError("git_too_old")
    dot_git = root / ".git"
    if not os.path.lexists(dot_git):
        inside = _git(root, "rev-parse", "--is-inside-work-tree").text == "true"
        raise GitActionError("not_repository_root" if inside else "not_repository")
    found = [
        _git(root, "rev-parse", *question)
        for question in (["--absolute-git-dir"], ["--git-common-dir"], ["--show-toplevel"])
    ]
    if any(done.code != 0 for done in found):
        raise GitActionError("unsupported_repository" if "ownership" in found[0].err else "not_repository")
    git_dir, common_dir, top = (Path(os.path.realpath(root / done.text)) for done in found)
    if dot_git.is_dir():
        own = _same(git_dir, dot_git) and _same(common_dir, dot_git)
    else:
        try:
            back = git_dir / (git_dir / "gitdir").read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            back = Path()
        own = _same(back, dot_git) and _same(git_dir.parent, common_dir / "worktrees")
    parts = [dot_git, git_dir / "HEAD", git_dir / "index"]
    parts += [common_dir / name for name in ("refs", "refs/heads", "objects", "packed-refs")]
    if not own or not _same(top, root) or any(is_redirect(part) for part in parts):
        raise GitActionError("unsupported_repository")
    return _Repo(root=root, git_dir=git_dir, common_dir=common_dir)


def _remote(repo: _Repo, names: tuple[str, ...], *, push: bool) -> _Remote | None:
    """Pick a remote as Git does and read its real addresses.

    Args:
        repo: The repository, with its settings.
        names: The settings that can name the remote; the first one that is set wins.
        push: Whether to read the push addresses.

    Returns:
        The remote, with ``insteadOf`` and ``pushurl`` applied, or ``None`` when there is none.
    """
    known = [
        key.removeprefix("remote.").removesuffix(".url")
        for key in repo.config
        if key.startswith("remote.") and key.endswith(".url")
    ]
    name = next((repo.config[key][-1] for key in names if key in repo.config), None)
    if name is None:
        name = known[0] if len(known) == 1 else "origin"
    if name not in known or not _REMOTE_NAME.fullmatch(name):
        return None
    done = _git(repo.root, "remote", "get-url", *(["--push"] if push else []), "--all", name)
    return _Remote(name, tuple(done.text.splitlines())) if done.code == 0 and done.text else None


def _progress(git_dir: Path) -> str | None:
    """Tell which unfinished Git work is in a repository.

    Args:
        git_dir: The Git folder of the working folder.

    Returns:
        An error code, or ``None``.
    """
    if any(os.path.lexists(git_dir / name) for name in ("rebase-merge", "rebase-apply")):
        return "rebase_in_progress"
    names = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "sequencer")
    return "merge_in_progress" if any(os.path.lexists(git_dir / name) for name in names) else None


def _open(folder: str | os.PathLike[str]) -> _Repo:
    """Check a repository and read its present branch, commit, remotes and default branch.

    Args:
        folder: The top folder of the repository.

    Returns:
        The repository.

    Raises:
        GitActionError: When the folder is not the top of a supported repository.
    """
    repo = _locate(folder)
    root = repo.root
    for entry in _must(_git(root, "config", "--list", "-z")).out.decode("utf-8", "surrogateescape").split("\0"):
        key, has_value, value = entry.partition("\n")
        if key:
            repo.config.setdefault(key, []).append(value if has_value else "true")
    repo.file_mode = _git(root, "config", "--type=bool", "--get", "core.filemode").text != "false"
    head = _git(root, "symbolic-ref", "-q", "HEAD")
    if head.code == 0 and head.text.startswith("refs/heads/"):
        repo.branch = head.text.removeprefix("refs/heads/")
    commit = _git(root, "rev-parse", "-q", "--verify", "HEAD^{commit}")
    if commit.code == 0 and _OBJECT_ID.fullmatch(commit.text):
        repo.commit = commit.text
    repo.problem = _progress(repo.git_dir)
    if repo.problem is None and repo.branch is None:
        repo.problem = "detached_head"
    if repo.problem is None and repo.commit is None:
        repo.problem = "unborn_branch"
    own = f"branch.{repo.branch}."
    repo.pull = _remote(repo, (f"{own}remote",), push=False)
    repo.push = _remote(repo, (f"{own}pushremote", "remote.pushdefault", f"{own}remote"), push=True)
    # The remote knows better than the note, so its answer comes first.
    if _default_is_fresh(repo):
        repo.defaults = (_LIVE_DEFAULTS[(root, repo.remote_key)][1],)
    for name in dict.fromkeys(remote.name for remote in (repo.push, repo.pull) if remote):
        default = _git(root, "symbolic-ref", "-q", f"refs/remotes/{name}/HEAD")
        if default.code == 0 and default.text.startswith(f"refs/remotes/{name}/"):
            repo.defaults += (default.text.removeprefix(f"refs/remotes/{name}/"),)
    return repo


def _default_is_fresh(repo: _Repo) -> bool:
    """Tell whether the remote gave its default branch a short time ago.

    Args:
        repo: The repository, with its remotes.

    Returns:
        False also when the folder or a remote address is another one.
    """
    kept = _LIVE_DEFAULTS.get((repo.root, repo.remote_key))
    return kept is not None and time.monotonic() - kept[0] < _DEFAULT_KEPT_SECONDS


def _fold(name: str) -> str:
    """Return one form for names that a disk without letter case reads as one file.

    Args:
        name: A branch name.

    Returns:
        The form to compare.
    """
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _default_problem(repo: _Repo, branch: str) -> str | None:
    """Tell why a branch counts as the default branch.

    Args:
        repo: The repository.
        branch: The branch.

    Returns:
        ``default_branch``, ``default_branch_unknown`` for a usual default name when no default is known, or ``None``.
    """
    # A clone keeps its old note after the remote renames the default branch, so the usual names always count.
    if _fold(branch) not in {"main", "master", *map(_fold, repo.defaults)}:
        return None
    return "default_branch" if repo.defaults else "default_branch_unknown"


def _refuse_default(repo: _Repo, branch: str) -> None:
    """Stop a write to the default branch.

    Args:
        repo: The repository.
        branch: The branch.

    Raises:
        GitActionError: When the branch is, or can be, the default branch.
    """
    if problem := _default_problem(repo, branch):
        raise GitActionError(problem)


def _check(repo: _Repo, expected: Expected) -> tuple[str, str]:
    """Stop a write when the repository is not as the person saw it.

    Args:
        repo: The repository.
        expected: What the person saw.

    Returns:
        The present branch and commit.

    Raises:
        GitActionError: When the state does not allow a write, or it changed.
    """
    if repo.problem is not None:
        raise GitActionError(repo.problem)
    if repo.branch is None or repo.commit is None:
        raise GitActionError("detached_head")
    same_key = hmac.compare_digest(repo.remote_key.encode(), expected.remote_key.encode("utf-8", "replace"))
    if (repo.branch, repo.commit) != (expected.branch, expected.commit) or not same_key:
        raise GitActionError("state_changed")
    _check_branch_name(repo.root, repo.branch)
    return repo.branch, repo.commit


def _check_branch_name(root: Path, name: str) -> None:
    """Refuse a branch name that Git or a person can read as something else.

    Args:
        root: The repository folder.
        name: The name, without ``refs/heads/``.

    Raises:
        GitActionError: For an option, an object id, a full ref, ``HEAD``, invisible characters, and each name that
            Git refuses.
    """
    refused = (
        not name
        or len(name) > 200
        or name.startswith(("-", "refs/"))
        or _fold(name) == "head"
        or re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", name)
        or any(unicodedata.category(char)[0] == "C" for char in name)
    )
    # Not ``--branch``, which turns ``@{-1}`` into another branch.
    if refused or _git(root, "check-ref-format", f"refs/heads/{name}").code != 0:
        raise GitActionError("bad_branch_name")


def _refs(repo: _Repo, prefix: str) -> list[Branch]:
    """List the refs below a prefix, newest commit first.

    Args:
        repo: The repository.
        prefix: The prefix, with ``/`` at its end.

    Returns:
        The refs without the prefix. A name that is not UTF-8, and a second name for another ref, are left out.
    """
    shown = "--format=%(if)%(symref)%(then)%(else)%(objectname) %(refname)%(end)"
    done = _git(repo.root, "for-each-ref", "--sort=-committerdate", shown, prefix)
    found = []
    for line in filter(None, _must(done).out.split(b"\n")):
        with contextlib.suppress(UnicodeDecodeError):
            commit, _, name = line.decode("utf-8").partition(" ")
            found.append(Branch(name.removeprefix(prefix), commit))
    return found


def _status_folder(repo: _Repo, folder: Path) -> dict[str, str]:
    """Make the private Git folder of a status, and return the variables that use it.

    Args:
        repo: The repository.
        folder: A new, empty folder.

    Returns:
        The environment variables.
    """
    for name in ("objects", "refs", "info"):
        (folder / name).mkdir()
    sha256 = repo.commit is not None and len(repo.commit) == 64
    extension = "[extensions]\n\tobjectformat = sha256\n" if sha256 else ""
    (folder / "config").write_text(f"[core]\n\trepositoryformatversion = {int(sha256)}\n{extension}", encoding="utf-8")
    (folder / "HEAD").write_text(f"{repo.commit or 'ref: refs/heads/none'}\n", encoding="utf-8")
    for name in ("exclude", "attributes"):
        with contextlib.suppress(OSError), open_below(repo.common_dir, f"info/{name}") as source:
            (folder / "info" / name).write_bytes(source.read(_MAX_INFO_BYTES))
    # A split index has a second file, and Git looks for it in the Git folder.
    for shared in repo.git_dir.glob("sharedindex.*"):
        with contextlib.suppress(OSError):
            shutil.copyfile(shared, folder / shared.name, follow_symlinks=False)
    return {
        "GIT_DIR": str(folder),
        "GIT_WORK_TREE": str(repo.root),
        "GIT_INDEX_FILE": str(repo.git_dir / "index"),
        "GIT_OBJECT_DIRECTORY": str(repo.common_dir / "objects"),
        # A filter of the user, such as Git LFS, is also a program that a repository can start.
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def _status_settings(repo: _Repo) -> tuple[tuple[str, str], ...]:
    """Return the harmless settings of the repository and the user that change how Git compares a file.

    Args:
        repo: The repository.

    Returns:
        The settings.
    """
    return tuple((key, repo.config[key][-1]) for key in _STATUS_SETTINGS if key in repo.config)


def _changes(repo: _Repo, ignored: set[str] | None = None) -> dict[str, _Change]:
    """Read the changed files with a command that starts no other program.

    Args:
        repo: The repository.
        ignored: Gets the ignored files and folders, if the caller needs them.

    Returns:
        The changes by path, sorted.
    """
    options = ("--porcelain=v2", "-z", "--untracked-files=all", "--no-renames", "--ignore-submodules=dirty")
    if ignored is not None:
        options = (*options, "--ignored=matching")
    with tempfile.TemporaryDirectory(prefix="skynet-git-") as folder:
        extra = _status_folder(repo, Path(folder))
        done = _must(_git(repo.root, "status", *options, settings=_status_settings(repo), extra=extra))
        changes = _read_changes(done)
        if ignored is not None:
            entries = done.out.decode("utf-8", "surrogateescape").split("\0")
            ignored.update(entry[2:] for entry in entries if entry.startswith("! "))
        if any(key.startswith("filter.lfs.") for key in repo.config):
            for path in _unchanged_lfs(repo, changes, extra):
                del changes[path]
    return dict(sorted(changes.items()))


def _read_changes(done: _Done) -> dict[str, _Change]:
    """Read the output of ``git status --porcelain=v2 -z``.

    Args:
        done: The finished command.

    Returns:
        The changes by path.
    """
    changes: dict[str, _Change] = {}
    for entry in filter(None, done.out.decode("utf-8", "surrogateescape").split("\0")):
        change = _change(entry)
        if change is None:
            continue
        # ``git rm --cached`` gives a deleted and a new entry for one file.
        if first := changes.get(change.path):
            change.blocked = "partly_staged"
            change.head_mode, change.head_id = first.head_mode, first.head_id
        changes[change.path] = change
    return changes


def _unchanged_lfs(repo: _Repo, changes: Mapping[str, _Change], extra: Mapping[str, str]) -> list[str]:
    """Find Git LFS files that only look changed because the status runs no filter.

    Git compares the content of a file that is as new as the index. After each
    switch, that is true for many files, and without the filter a large file
    is never equal to its pointer. So this compares it with the pointer.

    Args:
        repo: The repository.
        changes: The changes by path.
        extra: The variables of the private Git folder. It has no remote, so a missing object is only missing.

    Returns:
        The paths whose content is the content that the pointer in the index names.
    """
    candidates = {
        path: change.index_id
        for path, change in changes.items()
        if change.kind == "modified" and not change.staged and change.blocked is None
    }
    ids = list(dict.fromkeys(candidates.values()))
    sizes = _must(_git(repo.root, "cat-file", "--batch-check", extra=extra, data="\n".join(ids).encode())).text
    small = [line.split(" ")[0] for line in sizes.splitlines() if re.fullmatch(r"\w+ blob \d{1,3}", line)]
    blobs = _must(_git(repo.root, "cat-file", "--batch", extra=extra, data="\n".join(small).encode())).out
    pointers: dict[str, tuple[str, int]] = {}
    for blob in small:
        header, _, blobs = blobs.partition(b"\n")
        size = int(header.split()[-1])
        if match := _LFS_POINTER.fullmatch(blobs[:size]):
            pointers[blob] = (match[1].decode(), int(match[2]))
        blobs = blobs[size + 1 :]
    unchanged = []
    budget = _MAX_LFS_BYTES
    for path, blob in candidates.items():
        oid, size = pointers.get(blob, ("", -1))
        with contextlib.suppress(OSError, ValueError), open_below(repo.root, path) as source:
            if os.fstat(source.fileno()).st_size != size or size > budget:
                continue
            budget -= size
            if hashlib.file_digest(source, "sha256").hexdigest() == oid:
                unchanged.append(path)
    return unchanged


def _change(entry: str) -> _Change | None:
    """Read one entry of ``git status --porcelain=v2 -z``.

    Args:
        entry: The entry.

    Returns:
        The change, or ``None`` for a header.
    """
    kind = entry[:2]
    if kind == "? ":
        path = entry[2:]
        return _Change(path, "added", staged=False, blocked="nested_repository" if path.endswith("/") else None)
    if kind == "u ":
        return _Change(entry.split(" ", 10)[10], "modified", staged=True, blocked="conflict")
    if kind != "1 ":
        return None
    _, state, _, head_mode, index_mode, file_mode, head_id, index_id, path = entry.split(" ", 8)
    change = _Change(path, "modified", state[0] != ".", head_mode, head_id, index_mode, index_id)
    if file_mode == "000000":
        change.kind = "deleted"
    elif head_mode == "000000":
        change.kind = "added"
    modes = {head_mode, index_mode, file_mode}
    if "160000" in modes:
        change.blocked = "nested_repository"
    elif "120000" in modes:
        change.blocked = "link"
    elif state[0] != "." and state[1] != ".":
        change.blocked = "partly_staged"
    return change


def _fingerprint(mode: str, data: bytes) -> str:
    """Hash a file's mode and content.

    Args:
        mode: The Git mode.
        data: The content.

    Returns:
        The hash.
    """
    return hashlib.sha256(f"{mode}\0".encode() + data).hexdigest()


def _shown(text: str) -> str:
    """Make a name from Git fit an answer.

    Args:
        text: The name; bytes that are not UTF-8 are surrogates.

    Returns:
        The name as UTF-8 text, not longer than an answer allows.
    """
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")[:_MAX_SHOWN_CHARS]


def _inspect(repo: _Repo, change: _Change, budget: int, *, any_name: bool = False) -> tuple[ChangedFile, str, bytes]:
    """Read one changed file once, so the hash and the content are of the same bytes.

    Args:
        repo: The repository.
        change: The change.
        budget: The most bytes to read.
        any_name: Also read a file with a name that a phone cannot open. The caller may not pass its content on.

    Returns:
        The file to show, its Git mode and its content.
    """
    path = _shown(change.path)
    blocked: BlockedReason | None = change.blocked
    mode, data = "000000", b""
    private = is_private_file(repo.root, change.path.rstrip("/"))
    named = len(path) <= PROJECT_PATH["maxLength"] and re.fullmatch(PROJECT_PATH["pattern"], path.rstrip("/"))
    if not any_name and (path != change.path or not named):
        blocked = "name"
    elif blocked != "link" and is_redirect(repo.root / change.path):
        blocked = "link"
    elif blocked != "link" and private:
        blocked = "private"
    elif blocked is None and change.kind == "deleted":
        blocked = "unreadable" if os.path.lexists(repo.root / change.path) else None
    elif blocked is None:
        limit = min(MAX_FILE_BYTES, budget)
        try:
            with open_below(repo.root, change.path) as source:
                info = os.fstat(source.fileno())
                data = source.read(limit + 1) if info.st_size <= limit else b""
        except (OSError, ValueError):
            blocked = "unreadable"
        else:
            blocked = "too_large" if max(info.st_size, len(data)) > limit else None
            mode = "100755" if info.st_mode & 0o100 else "100644"
            if not repo.file_mode:
                mode = change.index_mode if change.index_mode in ("100644", "100755") else "100644"
    shown = ChangedFile(
        path=path,
        change=change.kind,
        private=private,
        staged=change.staged,
        size=None if blocked else len(data),
        hash=None if blocked else _fingerprint(mode, data),
        blocked=blocked,
    )
    return shown, mode, data


def _upstream(repo: _Repo) -> str:
    """Return the remote branch that a pull reads.

    Args:
        repo: The repository, on a branch.

    Returns:
        The branch that the settings name, else the branch with the same name.
    """
    merge = repo.config.get(f"branch.{repo.branch}.merge", [""])[-1]
    return merge.removeprefix("refs/heads/") if merge.startswith("refs/heads/") else str(repo.branch)


def read_status(folder: str | os.PathLike[str]) -> RepositoryStatus:
    """Read the state of a repository and its changed files. It starts no program but Git.

    Args:
        folder: The top folder of the repository.

    Returns:
        The status, with at most ``MAX_STATUS_FILES`` files.

    Raises:
        GitActionError: When the folder is not the top of a supported repository.
    """
    repo = _open(folder)
    changes = list(_changes(repo).values())
    files = []
    budget = MAX_TOTAL_BYTES
    for change in changes[:MAX_STATUS_FILES]:
        shown, _, data = _inspect(repo, change, budget)
        budget -= len(data)
        files.append(shown)
    ahead = behind = None
    remote = repo.push or repo.pull
    if repo.commit and repo.branch and remote:
        tracking = f"refs/remotes/{remote.name}/{repo.branch}"
        counts = _git(repo.root, "rev-list", "--left-right", "--count", f"{repo.commit}...{tracking}", "--")
        if counts.code == 0:
            ahead, behind = map(int, counts.text.split())
    urls = _urls(repo)
    return RepositoryStatus(
        branch=_shown(repo.branch) if repo.branch else None,
        commit=repo.commit,
        remote_key=repo.remote_key,
        # Only the first address: a remote with more than one takes no push from here.
        remote_address=(_clean(remote.urls[0]) or None) if remote else None,
        on_github=bool(urls) and all(_GITHUB.fullmatch(url) for url in urls),
        default_branch=_shown(repo.defaults[0]) if repo.defaults else None,
        on_default_branch=repo.branch is not None and _default_problem(repo, repo.branch) is not None,
        problem=repo.problem,
        ahead=ahead,
        behind=behind,
        files=tuple(files),
        truncated=len(changes) > MAX_STATUS_FILES,
    )


def _blob(repo: _Repo, mode: str, data: bytes) -> str:
    """Name a content as a commit names it, without a write to the object store.

    Args:
        repo: The repository.
        mode: The Git mode.
        data: The content.

    Returns:
        The mode and the blob id.
    """
    blob = hashlib.new("sha256" if repo.commit and len(repo.commit) == 64 else "sha1", usedforsecurity=False)
    blob.update(b"blob %d\0" % len(data) + data)
    return f"{mode} {blob.hexdigest()}"


def _unopened(repo: _Repo, path: str, shown: ChangedFile) -> str:
    """Tell apart two states of a file that Skynet does not open.

    Args:
        repo: The repository.
        path: Its path.
        shown: The file, with the reason.

    Returns:
        The reason and the time of the last change. An unreadable file also has the time of its status, which no
        program can set back. For a private file it is only the reason, so nobody learns when it changed.
    """
    with contextlib.suppress(OSError):
        if not shown.private:
            info = os.lstat(repo.root / path)
            status = f" {info.st_ctime_ns}" if shown.blocked == "unreadable" else ""
            return f"{shown.blocked} {info.st_mtime_ns}{status}"
    return str(shown.blocked)


def _is_recased(repo: _Repo, path: str) -> bool:
    """Tell whether a path is there only in other letter case, on a disk that ignores letter case.

    Args:
        repo: The repository.
        path: A path that the disk finds.

    Returns:
        False when the index has the path: then Git finds the file by this name too, and sees no rename.
    """
    # Git tests the disk in the same way.
    if not os.path.lexists(repo.root / ".GIT"):
        return False
    parts = path.split("/")
    for end in range(1, len(parts) + 1):
        prefix = "/".join(parts[:end])
        if prefix not in repo.recased:
            above = "/".join(parts[: end - 1])
            if above not in repo.names:
                with parent_of(repo.root, prefix) as (folder, _):
                    repo.names[above] = frozenset(unicodedata.normalize("NFC", name) for name in list_names(folder))
            repo.recased[prefix] = (
                unicodedata.normalize("NFC", parts[end - 1]) not in repo.names[above]
                and not _must(_git(repo.root, "--literal-pathspecs", "ls-files", "-z", "--", prefix)).out
            )
        if repo.recased[prefix]:
            return True
    return False


def _on_disk(repo: _Repo, change: _Change) -> bool:
    """Tell whether a path is there, without a step through a link.

    Args:
        repo: The repository.
        change: The change. Only a nested repository can be a folder.

    Returns:
        True also when the system does not let Skynet look.
    """
    try:
        with parent_of(repo.root, change.path.rstrip("/")) as (folder, name):
            if change.blocked == "nested_repository":
                return True
            if stat.S_ISDIR(entry_mode(folder, name)):
                return False
        return not _is_recased(repo, change.path)
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _file_state(repo: _Repo, change: _Change, budget: int) -> tuple[FileState, int]:
    """Read what one file holds on disk.

    Args:
        repo: The repository.
        change: The change.
        budget: The most bytes to read.

    Returns:
        The state, and the number of bytes that were read.

    Raises:
        GitActionError: ``too_large`` when the budget is too small for the file.
    """
    _check_deadline()
    committed = None if change.head_mode == "000000" else f"{change.head_mode} {change.head_id}"
    if not _on_disk(repo, change):
        return FileState(change.kind, None, committed), 0
    # A file that is only out of the index is still there to read.
    kind = "added" if change.kind == "deleted" else change.kind
    mode = change.head_mode if change.index_mode == "000000" else change.index_mode
    # The disk tells whether it is a link now. Git also says so for a file that took the place of a link.
    if change.blocked == "link":
        change = replace(change, blocked=None)
    # Only hashes leave this function, so the rule for the names that a phone can open does not count here.
    shown, mode, data = _inspect(repo, replace(change, kind=kind, index_mode=mode), budget, any_name=True)
    if shown.blocked == "too_large" and budget < MAX_FILE_BYTES:
        raise GitActionError("too_large")
    if shown.blocked:
        return FileState(change.kind, _unopened(repo, change.path, shown), committed), 0
    forms = [data]
    if b"\r\n" in data:
        forms.append(data.replace(b"\r\n", b"\n"))
    if any(key.startswith("filter.lfs.") for key in repo.config):
        oid = hashlib.sha256(data).hexdigest()
        forms.append(f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(data)}\n".encode())
    ids = tuple(_blob(repo, mode, form) for form in forms)
    return FileState(change.kind, ids[0], committed, ids), len(data)


def _use_commit(repo: _Repo, changes: Mapping[str, _Change]) -> None:
    """Correct what the present commit holds where ``git status`` does not say it.

    In a conflict, Git can move the content of another path to a file, so the sides of the conflict do not tell it.
    A deleted file that was only announced with ``git add -N`` looks like a file of the commit.

    Args:
        repo: The repository, with a commit.
        changes: The changes by path. This changes them.
    """
    unsure = {
        path: change
        for path, change in changes.items()
        if change.blocked == "conflict" or (change.kind == "deleted" and not change.staged)
    }
    if not unsure:
        return
    command = ("--literal-pathspecs", "ls-tree", "-z", str(repo.commit), "--", *unsure)
    committed = {}
    for entry in _must(_git(repo.root, *command)).out.decode("utf-8", "surrogateescape").split("\0")[:-1]:
        about, _, path = entry.partition("\t")
        mode, kind, blob = about.split(" ")
        if kind == "blob" or (kind == "commit" and unsure[path].blocked != "conflict"):
            committed[path] = (mode, blob)
    for path, change in unsure.items():
        change.head_mode, change.head_id = committed.get(path, ("000000", ""))


def _sparse_paths(repo: _Repo) -> frozenset[str]:
    """List what a sparse checkout keeps off the disk.

    Args:
        repo: The repository.

    Returns:
        The files, and with a slash at the end the folders. It is empty without a sparse checkout.
    """
    if _git(repo.root, "config", "--type=bool", "--get", "core.sparseCheckout").text != "true":
        return frozenset()
    # An index that is too large to read whole must not stop the comparison.
    done = _must(_git(repo.root, "ls-files", "-t", "-z", "--sparse", cut_at=_MAX_OUTPUT_BYTES))
    entries = done.out.decode("utf-8", "surrogateescape").split("\0")[:-1]
    return frozenset(entry[2:] for entry in entries if entry.startswith("S "))


def read_state(folder: str | os.PathLike[str]) -> FolderState:
    """Read what each changed file holds, to compare it with a later state. It writes nothing.

    Args:
        folder: The top folder of the repository.

    Returns:
        The state.

    Raises:
        GitActionError: When the folder is not the top of a supported repository with a commit, or has too many
            changes to read them all.
    """
    repo = _open(folder)
    if repo.commit is None:
        raise GitActionError("unborn_branch")
    unlisted: set[str] = set()
    changes = _changes(repo, unlisted)
    if len(changes) > MAX_STATUS_FILES:
        raise GitActionError("too_large")
    _use_commit(repo, changes)
    files = {}
    budget = MAX_TOTAL_BYTES
    for path, change in changes.items():
        if change.blocked == "conflict":
            # A conflict does not tell that the file on disk is different: Git can leave the user's file as it is.
            change.kind = "added"
        if change.blocked in ("partly_staged", "conflict"):
            # Only a commit from the phone has a problem with these. Their content is as readable as any other.
            change.blocked = None
        files[path], size = _file_state(repo, change, budget)
        if (files[path].content or "").startswith("too_large"):
            raise GitActionError("too_large")
        budget -= size
    unlisted.update(path for path in files if path.endswith("/"))
    return FolderState(repo.root, repo.commit, files, frozenset(unlisted), _sparse_paths(repo))


def read_files(root: Path, known: Mapping[str, str | None]) -> dict[str, FileState]:
    """Read files that ``git status`` does not list, in the same way as :func:`read_state`. It writes nothing.

    Args:
        root: The top folder of the repository, from :func:`read_state`.
        known: The paths, each with its earlier content: the mode and blob id, or the reason.

    Returns:
        The state of each path.

    Raises:
        GitActionError: When there are too many files, or too much to read.
    """
    if len(known) > MAX_STATUS_FILES:
        raise GitActionError("too_large")
    files = {}
    if known:
        repo = _open(root)
        budget = MAX_TOTAL_BYTES
        for path, content in known.items():
            mode = (content or "").split(" ")[0]
            nested = mode in ("160000", "nested_repository")
            # Without file modes in the repository, the earlier mode is the only one that is known.
            change = _Change(path, "added", False, index_mode=mode, blocked="nested_repository" if nested else None)
            files[path], size = _file_state(repo, change, budget)
            budget -= size
    return files


def read_commit_changes(root: Path, old: str, new: str) -> dict[str, tuple[str | None, str | None]]:
    """Compare the files of two commits without their content.

    Args:
        root: The top folder of the repository, from :func:`read_state`.
        old: The first commit.
        new: The second commit.

    Returns:
        For each different path, its mode and blob id in both commits; ``None`` where it does not exist.

    Raises:
        GitActionError: When Git cannot read one of the commits.
    """
    options = ("-r", "-z", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "--no-textconv")
    parts = _must(_git(root, "diff-tree", *options, old, new)).out.decode("utf-8", "surrogateescape").split("\0")
    found = {}
    for entry, path in zip(parts[::2], parts[1::2], strict=False):
        old_mode, new_mode, old_id, new_id, _ = entry.removeprefix(":").split(" ")
        found[path] = (
            None if old_mode == "000000" else f"{old_mode} {old_id}",
            None if new_mode == "000000" else f"{new_mode} {new_id}",
        )
    return found


def read_diff(folder: str | os.PathLike[str], path: str, bound: str) -> FileDiff:
    """Compare one changed file with the present commit. It starts no program but Git.

    The new side is the content that was compared with the hash. Git gets it as an
    object in a private folder, so a later change on disk cannot get into the diff. A binary file gives
    the line ``Binary files ... differ``.

    Args:
        folder: The top folder of the repository.
        path: The file, from the status.
        bound: Its hash, from the status.

    Returns:
        The diff, at most 256 KB.

    Raises:
        GitActionError: When the file changed after the status, or a phone may not see it.
    """
    repo = _open(folder)
    change = _changes(repo).get(path)
    if change is None:
        raise GitActionError("file_changed")
    shown, mode, data = _inspect(repo, change, MAX_TOTAL_BYTES)
    _refuse_blocked(shown)
    if shown.hash != bound:
        raise GitActionError("file_changed", shown.path)
    settings = (*_status_settings(repo), ("core.quotePath", "false"), ("core.bigFileThreshold", str(MAX_FILE_BYTES)))
    with tempfile.TemporaryDirectory(prefix="skynet-git-") as private:
        extra = _status_folder(repo, Path(private))
        objects = Path(private) / "objects"
        (objects / "info").mkdir()
        (objects / "info" / "alternates").write_bytes(os.fsencode(extra["GIT_OBJECT_DIRECTORY"]) + b"\n")
        extra |= {"GIT_OBJECT_DIRECTORY": str(objects), "GIT_INDEX_FILE": str(Path(private) / "index")}
        base = repo.commit or _must(_git(repo.root, "mktree", extra=extra)).text
        if change.kind != "deleted":
            store = ("hash-object", "-w", "--stdin", f"--path={path}")
            blob = _must(_git(repo.root, *store, data=data, settings=settings, extra=extra)).text
            entry = f"{mode} {blob}\t{path}\0".encode()
            _must(_git(repo.root, "update-index", "-z", "--index-info", data=entry, extra=extra))
        options = ("--cached", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--submodule=short")
        command = ("--literal-pathspecs", "diff", *options, "--src-prefix=a/", "--dst-prefix=b/", base, "--", path)
        done = _git(repo.root, *command, settings=settings, extra=extra, cut_at=_MAX_DIFF_BYTES + 1)
    found = _must(done).out
    cut = len(found) > _MAX_DIFF_BYTES
    if cut:
        # A half line would look like a change of the file.
        end = found.rfind(b"\n", 0, _MAX_DIFF_BYTES)
        found = found[: end + 1 if end >= 0 else _MAX_DIFF_BYTES]
    return FileDiff(found.decode("utf-8", "replace"), cut)


def list_branches(folder: str | os.PathLike[str]) -> BranchList:
    """List the branches of a repository. It starts no program but Git and uses no network.

    Args:
        folder: The top folder of the repository.

    Returns:
        At most ``BRANCH_LIMIT`` local names and as many remote names.

    Raises:
        GitActionError: When the folder is not the top of a supported repository.
    """
    repo = _open(folder)
    local = _refs(repo, "refs/heads/")
    remote = _refs(repo, f"refs/remotes/{repo.pull.name}/") if repo.pull else []
    names = [branch.name for branch in remote]
    return BranchList(
        current=_shown(repo.branch) if repo.branch else None,
        default_branch=_shown(repo.defaults[0]) if repo.defaults else None,
        branches=tuple(local[:BRANCH_LIMIT]),
        remote_branches=tuple(names[:BRANCH_LIMIT]),
        truncated=max(len(local), len(names)) > BRANCH_LIMIT,
    )


def make_branch(folder: str | os.PathLike[str], expected: Expected, name: str, agent_works: AgentCheck) -> ActionResult:
    """Make a branch at the present commit and switch to it. All uncommitted work stays.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.
        name: The new branch.
        agent_works: Tells whether an agent works in the folder now.

    Returns:
        The new branch and its commit.

    Raises:
        GitActionError: When the name is not allowed or exists, an agent works, or the repository changed.
    """
    repo = _open(folder)
    _, commit = _check(repo, expected)
    _check_branch_name(repo.root, name)
    try:
        for part in name.split("/"):
            check_name(part)
    except OSError as error:
        raise GitActionError("bad_branch_name") from error
    # Two names that differ only in letter case are one file on a Mac or on Windows.
    if _fold(name) in {_fold(branch.name) for branch in _refs(repo, "refs/heads/")}:
        raise GitActionError("branch_exists")
    if agent_works():
        raise GitActionError("agent_working")
    done = _git_without_hooks(repo, "switch", *_SWITCH, "--no-track", "-c", name, commit)
    after = _open(folder)
    if (after.branch, after.commit) != (name, commit):
        # Git also refuses ``a/b`` next to a branch ``a``.
        taken = "already exists" in done.err or "cannot lock ref" in done.err
        raise _failure(done, "branch_exists" if taken else "git_failed")
    _late_hook(repo, "post-checkout", commit, commit, "1")
    return ActionResult(name, commit)


def switch_branch(
    folder: str | os.PathLike[str], expected: Expected, name: str, agent_works: AgentCheck
) -> ActionResult:
    """Switch to a local branch, and keep all uncommitted work.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.
        name: The branch.
        agent_works: Tells whether an agent works in the folder now.

    Returns:
        The branch and its commit.

    Raises:
        GitActionError: When the switch would overwrite a file, an agent works, or the repository changed.
    """
    repo = _open(folder)
    branch, commit = _check(repo, expected)
    _check_branch_name(repo.root, name)
    if name == branch:
        return ActionResult(branch, commit, changed=False)
    target = next((found.commit for found in _refs(repo, "refs/heads/") if found.name == name), None)
    if target is None:
        raise GitActionError("branch_not_found")
    _refuse_new_programs(repo.root, commit, target)
    if agent_works():
        raise GitActionError("agent_working")
    # Git takes only the name here, and another program can move the branch.
    if _git(repo.root, "rev-parse", "-q", "--verify", f"refs/heads/{name}").text != target:
        raise GitActionError("state_changed")
    done = _git_without_hooks(repo, "switch", *_SWITCH, "--", name)
    after = _open(folder)
    if after.branch != name or after.commit is None:
        in_use = "already checked out" in done.err or "already used by worktree" in done.err
        raise _failure(done, "branch_in_use" if in_use else "git_failed")
    if after.commit != target:
        raise GitActionError("state_changed")
    _late_hook(repo, "post-checkout", commit, after.commit, "1")
    return ActionResult(name, after.commit)


@contextlib.contextmanager
def _index_lock(repo: _Repo) -> Generator[Callable[[bytes], Callable[[], None]]]:
    """Hold the lock that Git takes for each write to the index.

    So no other Git command stages a file or switches the branch during a commit.

    Args:
        repo: The repository.

    Yields:
        A function that writes the next index to the lock file. It returns the function that puts it in place.

    Raises:
        GitActionError: When another Git command holds the lock.
    """
    index = repo.git_dir / "index"
    lock = repo.git_dir / "index.lock"
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
    except FileExistsError as error:
        raise GitActionError("repository_busy") from error
    except OSError as error:
        raise GitActionError("git_failed") from error
    held = True

    def put() -> None:
        """Move the lock file over the index, as Git does.

        Raises:
            OSError: When Windows keeps the index open for too long.
        """
        nonlocal held
        for wait in (0.05, 0.1, 0.2, 0.4, None):
            try:
                lock.replace(index)
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)
            else:
                # From now on, a lock file with this name belongs to another Git command.
                held = False
                return

    def write(data: bytes) -> Callable[[], None]:
        """Write the next index.

        Args:
            data: The index.

        Returns:
            The function that puts it in place.
        """
        with contextlib.suppress(OSError):
            shutil.copymode(index, lock)
        lock.write_bytes(data)
        return put

    try:
        yield write
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


def _git_without_hooks(repo: _Repo, *arguments: str) -> _Done:
    """Run a command that brings other files, and start no hook.

    The hooks can be files of the project. Git would start the new ones, which nobody approved.

    Args:
        repo: The repository.
        *arguments: The arguments after ``git``.

    Returns:
        The finished command.
    """
    names = {key.removeprefix("hook.").rpartition(".")[0] for key in repo.config if key.startswith("hook.")}
    off = (("core.hooksPath", os.devnull), *((f"hook.{name}.enabled", "false") for name in sorted(names) if name))
    return _git(repo.root, *arguments, writes=True, settings=off, seconds=_HOOK_SECONDS)


def _late_hook(repo: _Repo, name: str, *arguments: str) -> None:
    """Run the hook that comes after a finished step, if it is approved. Its failure changes nothing.

    Args:
        repo: The repository.
        name: The hook.
        *arguments: The hook's arguments.
    """
    # The step is done, so the answer must have its result, also when the guard refuses the hook.
    with contextlib.suppress(Exception):
        _hook(repo, name, repo.git_dir / "index", *arguments)


def _hook(repo: _Repo, name: str, index: Path, *arguments: str) -> None:
    """Run one Git hook of the user, if it is there.

    Args:
        repo: The repository.
        name: The hook.
        index: The index of the commit.
        *arguments: The hook's arguments.

    Raises:
        GitActionError: When the hook refuses the commit, or runs out of time.
    """
    extra = {"GIT_INDEX_FILE": str(index)}
    command = ("hook", "run", "--ignore-missing", name, "--", *arguments)
    done = _git(repo.root, *command, writes=True, extra=extra, seconds=_HOOK_SECONDS)
    if done.code != 0:
        raise GitActionError("hook_failed")


def _text(value: str, most: int, *, lines: bool) -> str:
    """Check a text that the person wrote.

    Args:
        value: The text.
        most: The most characters.
        lines: Whether it may have more than one line.

    Returns:
        The text with plain line ends and no space around it.

    Raises:
        GitActionError: When it is too long or has control characters.
    """
    text = value.replace("\r\n", "\n").strip()
    allowed = "\n\t" if lines else ""
    if len(text) > most or any(unicodedata.category(char) in ("Cc", "Cs") and char not in allowed for char in text):
        raise GitActionError("bad_message")
    return text


def commit_files(
    folder: str | os.PathLike[str],
    expected: Expected,
    files: Mapping[str, str],
    message: str,
    agent_works: AgentCheck,
) -> ActionResult:
    """Commit the chosen files, and leave all other work as it is.

    The commit is built next to the user's index, from bytes that were read
    once and compared with the bound hashes. The branch moves only if it is
    still at the bound commit.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.
        files: The path of each chosen file and its hash from the status.
        message: The commit message.
        agent_works: Tells whether an agent works in the folder now.

    Returns:
        The branch and the new commit.

    Raises:
        GitActionError: When the commit is refused. Then the branch and the index are as before.
    """
    message = _text(message, MAX_MESSAGE_CHARS, lines=True)
    if not message:
        raise GitActionError("bad_message")
    if not files:
        raise GitActionError("nothing_to_commit")
    if len(files) > MAX_COMMIT_FILES:
        raise GitActionError("too_large")
    before = _open(folder)
    branch, _ = _check(before, expected)
    _refuse_default(before, branch)
    if not _default_is_fresh(before):
        end = time.monotonic() + _ASK_SECONDS
        try:
            connection = _connection(before, before.push or before.pull, _ASK_SECONDS)
            # The check of the sign-in and the question share the time.
            if (left := end - time.monotonic()) > 0:
                _ask_remote(before, *connection, branch, left)
        except GitActionError as error:
            # Without an answer, the note of the folder and the usual names decide.
            if error.code == "default_branch":
                raise
    with (
        _index_lock(before) as write_index,
        tempfile.TemporaryDirectory(prefix="skynet-git-") as private,
    ):
        repo = _open(folder)
        branch, commit = _check(repo, expected)
        _refuse_default(repo, branch)
        if agent_works():
            raise GitActionError("agent_working")
        entries = _chosen_entries(repo, files)
        index, next_index = Path(private) / "index", Path(private) / "next"
        tree = _build_tree(repo, commit, entries, index)
        _hook(repo, "pre-commit", index)
        if _write_tree(repo, index) != tree:
            raise GitActionError("hook_changed_files")
        new = _write_commit(repo, commit, tree, message, index)
        try:
            shutil.copyfile(repo.git_dir / "index", next_index)
            extra, unsplit = {"GIT_INDEX_FILE": str(next_index)}, (("core.splitIndex", "false"),)
            stage = ("update-index", "-z", "--index-info")
            _must(_git(repo.root, *stage, data=entries, extra=extra, settings=unsplit))
            # Without the new file times, the next status would compare the content of each file again.
            _git(repo.root, "update-index", "-q", "--refresh", writes=True, extra=extra, settings=unsplit)
            put_index = write_index(next_index.read_bytes())
        except OSError as error:
            raise GitActionError("git_failed") from error
        if agent_works():
            raise GitActionError("agent_working")
        ref = f"refs/heads/{branch}"
        if _git(repo.root, "symbolic-ref", "-q", "HEAD").text != ref:
            raise GitActionError("state_changed")
        reflog = f"commit: {message.splitlines()[0]}"
        moved = _git(repo.root, "update-ref", "-m", reflog, ref, new, commit, writes=True, seconds=_HOOK_SECONDS)
        if moved.code != 0 and _git(repo.root, "rev-parse", "-q", "--verify", ref).text != new:
            raise _failure(moved, "state_changed")
        # The commit is made. If Windows keeps the index open, the files only show as staged changes.
        with contextlib.suppress(OSError):
            put_index()
    _late_hook(repo, "post-commit")
    return ActionResult(branch, new)


def _chosen_entries(repo: _Repo, files: Mapping[str, str]) -> bytes:
    """Compare each chosen file with its bound hash, and store the compared bytes in Git.

    Args:
        repo: The repository.
        files: The path of each file and its hash.

    Returns:
        The index entries for ``git update-index --index-info``, deleted files first.

    Raises:
        GitActionError: When a file changed or cannot be committed.
    """
    changes = _changes(repo)
    if any(change.blocked == "conflict" for change in changes.values()):
        raise GitActionError("conflicts")
    deleted, added = [], []
    budget = MAX_TOTAL_BYTES
    for path, bound in files.items():
        change = changes.get(path)
        if change is None:
            # A private or strange name that is not in the status stays out of the answer.
            raise GitActionError("file_changed")
        shown, mode, data = _inspect(repo, change, budget)
        budget -= len(data)
        _refuse_blocked(shown)
        if shown.hash != bound:
            raise GitActionError("file_changed", shown.path)
        if change.kind == "deleted":
            deleted.append(f"0 {'0' * len(repo.commit or '')}\t{path}\0")
            continue
        # The filters of the user, such as Git LFS, run here, on these bytes.
        stored = _git(
            repo.root, "hash-object", "-w", "--stdin", f"--path={path}", writes=True, data=data, seconds=_HOOK_SECONDS
        )
        added.append(f"{mode} {_must(stored).text}\t{path}\0")
    return "".join([*deleted, *added]).encode("utf-8", "surrogateescape")


def _refuse_blocked(file: ChangedFile) -> None:
    """Stop an action on a file that the phone cannot see or commit.

    Args:
        file: The file.

    Raises:
        GitActionError: ``private_file`` or ``file_refused``.
    """
    if file.private:
        raise GitActionError("private_file", file.path)
    if file.blocked is not None:
        raise GitActionError("file_refused", f"{file.path}: {file.blocked}")


def _build_tree(repo: _Repo, commit: str, entries: bytes, index: Path) -> str:
    """Build the tree of the new commit in an index of its own.

    Args:
        repo: The repository.
        commit: The present commit.
        entries: The index entries of the chosen files.
        index: The path of the new index.

    Returns:
        The tree id.

    Raises:
        GitActionError: When the files do not fit, or the tree is the same as before.
    """
    extra = {"GIT_INDEX_FILE": str(index)}
    _must(_git(repo.root, "read-tree", commit, extra=extra))
    _must(_git(repo.root, "update-index", "-z", "--index-info", extra=extra, data=entries))
    tree = _write_tree(repo, index)
    if tree == _must(_git(repo.root, "rev-parse", f"{commit}^{{tree}}")).text:
        raise GitActionError("nothing_to_commit")
    return tree


def _write_tree(repo: _Repo, index: Path) -> str:
    """Store the tree of an index.

    Args:
        repo: The repository.
        index: The index.

    Returns:
        The tree id.
    """
    # In a partial clone, Git would fetch each file that is not on the computer without ``--missing-ok``.
    done = _git(repo.root, "write-tree", "--missing-ok", extra={"GIT_INDEX_FILE": str(index)})
    return _must(done).text


def _write_commit(repo: _Repo, parent: str, tree: str, message: str, index: Path) -> str:
    """Run the message hooks and store the commit object; no branch moves.

    Args:
        repo: The repository.
        parent: The present commit.
        tree: The tree.
        message: The commit message.
        index: The index of the commit, for the hooks.

    Returns:
        The new commit id.

    Raises:
        GitActionError: When a hook refuses the message, or the user's identity or signing key is missing.
    """
    file = index.with_name("COMMIT_EDITMSG")
    file.write_text(f"{message}\n", encoding="utf-8", newline="\n")
    _hook(repo, "prepare-commit-msg", index, str(file), "message")
    _hook(repo, "commit-msg", index, str(file))
    with file.open("rb") as source:
        final = source.read(MAX_MESSAGE_CHARS * 8)
    final = _must(_git(repo.root, "stripspace", data=final)).out
    if not final.strip():
        raise GitActionError("bad_message")
    sign = _git(repo.root, "config", "--type=bool", "--get", "commit.gpgsign").text == "true"
    command = ("commit-tree", *(["-S"] if sign else []), tree, "-p", parent)
    done = _git(repo.root, *command, writes=True, data=final)
    if done.code != 0:
        no_identity = re.search(r"tell me who you are|user\.useConfigOnly|empty ident|no email was given", done.err)
        raise _failure(done, "no_identity" if no_identity else "signing_failed" if sign else "git_failed")
    return done.text


def _connection(
    repo: _Repo, remote: _Remote | None, seconds: float = git_access._CHECK_TIMEOUT_SECONDS
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Make a remote for one command that has only the compared address.

    Args:
        repo: The repository.
        remote: The remote.
        seconds: The time limit for the check of the ``gh`` sign-in.

    Returns:
        The random name of the remote, and the settings that define it.

    Raises:
        GitActionError: When there is no remote, or it has more than one address.
    """
    if remote is None:
        raise GitActionError("no_remote")
    if len(remote.urls) != 1:
        raise GitActionError("unsupported_remote")
    url = remote.urls[0]
    name = f"skynet-{secrets.token_hex(16)}"
    # Git applies ``insteadOf`` rules one time. Only this command knows the random address, so a rule of the
    # repository cannot send the real address to another place.
    settings = [
        (f"remote.{name}.url", f"{name}:"),
        # The status needs a note of the pushed branch, and a clone of one branch has no rule for others. No other
        # rule of the user counts, because one can write to local branches.
        (f"remote.{name}.fetch", f"+refs/heads/*:refs/remotes/{remote.name}/*"),
        (f"url.{url}.insteadOf", f"{name}:"),
        (f"url.{url}.pushInsteadOf", f"{name}:"),
    ]
    if re.match(r"https://(?:[^/@]*@)?github\.com/", url, re.IGNORECASE) and git_access.gh_signed_in(seconds):
        settings += git_access.gh_credentials()
    return name, tuple(settings)


def _ask_remote(
    repo: _Repo, name: str, settings: tuple[tuple[str, str], ...], branch: str, seconds: float = _NETWORK_SECONDS
) -> str | None:
    """Ask the remote for the commit of a branch, and stop when the branch is the remote's default branch.

    The default branch is kept for a short time, for the next status and commit.

    Args:
        repo: The repository.
        name: The remote's name from :func:`_connection`.
        settings: Its settings.
        branch: The branch.
        seconds: The time limit.

    Returns:
        The commit, or ``None`` when the remote does not have the branch.

    Raises:
        GitActionError: When the remote does not answer, or the branch is its default branch.
    """
    ref = f"refs/heads/{branch}"
    question = ("ls-remote", "--symref", name, "HEAD", ref)
    done = _git(repo.root, *question, writes=True, settings=settings, seconds=seconds)
    if done.code != 0:
        raise _network_failure(done)
    commit = None
    for line in done.text.splitlines():
        value, _, found = line.partition("\t")
        if found == "HEAD" and value.startswith("ref: refs/heads/"):
            default = value.removeprefix("ref: refs/heads/")
            _LIVE_DEFAULTS[(repo.root, repo.remote_key)] = (time.monotonic(), default)
            repo.defaults = (default, *repo.defaults)
        elif found == ref:
            commit = value
    _refuse_default(repo, branch)
    return commit


def pull(folder: str | os.PathLike[str], expected: Expected, agent_works: AgentCheck) -> ActionResult:
    """Get the new commits of the remote branch, only when no merge is necessary.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.
        agent_works: Tells whether an agent works in the folder now.

    Returns:
        The branch and its commit.

    Raises:
        GitActionError: When both sides have new commits, an agent works, a file would be overwritten, or the remote
            does not answer.
    """
    repo = _open(folder)
    branch, commit = _check(repo, expected)
    if agent_works():
        raise GitActionError("agent_working")
    root = repo.root
    upstream = _upstream(repo)
    _check_branch_name(root, upstream)
    name, settings = _connection(repo, repo.pull)
    # A ref of this command only: FETCH_HEAD belongs to the user, and another fetch can change it.
    ref = f"refs/skynet/{name}"
    options = ("--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", "--no-prune", "--no-progress")
    fetch = ("fetch", *options, name, f"refs/heads/{upstream}:{ref}")
    done = _git(root, *fetch, writes=True, settings=settings, seconds=_NETWORK_SECONDS)
    found = _git(root, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    if found.code == 0:
        # No write for the guard: this ref belongs to this call and must go in each case.
        _git(root, "update-ref", "-d", ref)
    if done.code != 0 or found.code != 0:
        if "couldn't find remote ref" in done.err:
            raise GitActionError("no_remote_branch")
        raise _network_failure(done)
    new = found.text
    if _git(root, "merge-base", "--is-ancestor", new, commit).code == 0:
        return ActionResult(branch, commit, changed=False)
    if _git(root, "merge-base", "--is-ancestor", commit, new).code != 0:
        raise GitActionError("diverged")
    _check(_open(folder), expected)
    _refuse_new_programs(root, commit, new)
    # The fetch can take minutes.
    if agent_works():
        raise GitActionError("agent_working")
    # These win over ``branch.<name>.mergeOptions`` and ``merge.autoStash``.
    options = ("--ff-only", "--no-squash", "--commit", "--no-autostash", "--no-overwrite-ignore", "--no-stat")
    done = _git_without_hooks(repo, "merge", *options, new)
    after = _open(folder)
    if (after.branch, after.commit) != (branch, new):
        raise _failure(done, "local_changes" if _OVERWRITE.search(done.err) else "git_failed")
    _late_hook(repo, "post-merge", "0")
    return ActionResult(branch, new)


def _set_upstream(repo: _Repo, branch: str) -> bool | None:
    """Give a pushed branch its upstream, as a first push at the desk does.

    Args:
        repo: The repository.
        branch: The pushed branch.

    Returns:
        True when it has a new upstream. ``None`` when it had one, or when a pull reads another remote.
    """
    if repo.push is None or repo.pull is None or repo.push.name != repo.pull.name:
        return None
    if f"branch.{branch}.merge" in repo.config:
        return None
    pairs = ((f"branch.{branch}.remote", repo.push.name), (f"branch.{branch}.merge", f"refs/heads/{branch}"))
    # The push is done, so the answer must say so, also when the guard refuses this step.
    with contextlib.suppress(Exception):
        for key, value in pairs:
            _must(_git(repo.root, "config", "--local", key, value, writes=True))
        return True
    return None


def push(folder: str | os.PathLike[str], expected: Expected) -> ActionResult:
    """Push the bound commit to the branch with the same name on the remote, never with force.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.

    Returns:
        The branch and the pushed commit.

    Raises:
        GitActionError: When the branch is the default branch, or the remote refuses the push.
    """
    repo = _open(folder)
    branch, commit = _check(repo, expected)
    _refuse_default(repo, branch)
    name, settings = _connection(repo, repo.push)
    present = _ask_remote(repo, name, settings, branch)
    if present == commit and repo.push is not None:
        _git(repo.root, "update-ref", f"refs/remotes/{repo.push.name}/{branch}", commit, writes=True)
        return ActionResult(branch, commit, changed=False, upstream=_set_upstream(repo, branch))
    options = ("--porcelain", "--no-force", "--no-follow-tags", "--recurse-submodules=no", "--no-signed")
    command = ("push", *options, "--no-progress", name, f"{commit}:refs/heads/{branch}")
    done = _git(repo.root, *command, writes=True, settings=(*_PUSH_SETTINGS, *settings), seconds=_HOOK_SECONDS)
    if done.code != 0:
        if done.hook_failed:
            raise GitActionError("hook_failed")
        # The refusals are in the output, and the failures of the network in the errors.
        if "[remote rejected]" in done.text:
            raise GitActionError("remote_refused")
        if "[rejected]" in done.text:
            raise GitActionError("remote_moved")
        raise _network_failure(done)
    return ActionResult(branch, commit, upstream=_set_upstream(repo, branch))


def _urls(repo: _Repo) -> tuple[str, ...]:
    """Return the addresses of push and pull.

    Args:
        repo: The repository.

    Returns:
        All addresses, or none when there is no remote.
    """
    return (*repo.push.urls, *repo.pull.urls) if repo.push and repo.pull else ()


def _github_repository(repo: _Repo) -> str:
    """Return the GitHub repository of the remotes, for a pull request.

    Args:
        repo: The repository.

    Returns:
        ``owner/name``.

    Raises:
        GitActionError: When a remote is missing or not on github.com, pull and push use two repositories, or ``gh``
            has no sign-in.
    """
    found = [_GITHUB.fullmatch(url) for url in _urls(repo)]
    if not found:
        raise GitActionError("no_remote")
    names = [match[1] for match in found if match]
    if len(names) != len(found):
        raise GitActionError("not_github")
    if len({name.lower() for name in names}) != 1:
        raise GitActionError("fork_not_supported")
    if not git_access.gh_installed():
        raise GitActionError("github_cli_missing")
    if not git_access.gh_signed_in():
        raise GitActionError("not_signed_in")
    return names[0]


def _github_failure(error: RepoFetchError) -> GitActionError:
    """Turn a failed ``gh`` command into an error with a stable code.

    Args:
        error: The failure.

    Returns:
        The error.
    """
    text = str(error).replace(git_access.NO_ACCESS_ADVICE, "")
    if "draft pull requests are not supported" in text.lower():
        return GitActionError("drafts_not_supported")
    if _OFFLINE.search(text) or "error connecting to" in text:
        return GitActionError("no_connection")
    if isinstance(error, git_access.PullRequestExistsError) or "already exists" in text:
        return GitActionError("pull_request_exists")
    return GitActionError("pull_request_failed")


def open_pull_request(
    folder: str | os.PathLike[str],
    expected: Expected,
    *,
    title: str,
    body: str,
    base: str | None,
    draft: bool,
) -> PullRequest:
    """Open a pull request for the present branch.

    Args:
        folder: The top folder of the repository.
        expected: What the person saw.
        title: The title, one line.
        body: The text.
        base: The branch to merge into; ``None`` lets GitHub take the default branch.
        draft: Whether it is a draft. A repository without drafts refuses it, and no regular one opens.

    Returns:
        The pull request.

    Raises:
        GitActionError: When the commit is not on GitHub, the branch has an open pull request, or GitHub refuses it.
    """
    title = _text(title, MAX_TITLE_CHARS, lines=False)
    body = _text(body, MAX_BODY_CHARS, lines=True)
    if not title:
        raise GitActionError("bad_message")
    repo = _open(folder)
    branch, commit = _check(repo, expected)
    _refuse_default(repo, branch)
    if base is not None:
        _check_branch_name(repo.root, base)
        if base == branch:
            raise GitActionError("same_branch")
    repository = _github_repository(repo)
    if _ask_remote(repo, *_connection(repo, repo.push), branch) != commit:
        raise GitActionError("not_pushed")
    # The guard cannot stay open while ``gh`` waits for the network.
    with _GUARD.get()():
        pass
    try:
        opened = git_access.open_pull_request(
            repository, head=branch, base_branch=base, title=title, body=body, draft=draft, reuse=False
        )
    except RepoFetchError as error:
        raise _github_failure(error) from error
    return PullRequest(opened.number, opened.url, opened.draft)


def read_pull_request(folder: str | os.PathLike[str]) -> PullRequestState | None:
    """Read the pull request of the present branch and its checks.

    Args:
        folder: The top folder of the repository.

    Returns:
        The open pull request, else the newest one, or ``None`` when there is none.

    Raises:
        GitActionError: When the remote is not on github.com, or GitHub does not answer.
    """
    repo = _open(folder)
    if repo.branch is None:
        raise GitActionError(repo.problem or "detached_head")
    _check_branch_name(repo.root, repo.branch)
    repository = _github_repository(repo)
    try:
        found = git_access.find_pull_request(repository, repo.branch)
    except RepoFetchError as error:
        raise _github_failure(error) from error
    if found is None:
        return None
    try:
        return PullRequestState(
            number=int(found["number"]),
            url=str(found["url"]),
            title=str(found["title"]),
            state=str(found["state"]).lower(),
            draft=bool(found["isDraft"]),
            base=str(found["baseRefName"]),
            commit=str(found["headRefOid"]),
            review=str(found.get("reviewDecision") or "").lower(),
            mergeable=str(found.get("mergeable") or "").lower(),
            checks=tuple(_check_state(check) for check in (found.get("statusCheckRollup") or [])[:_MAX_CHECKS]),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise GitActionError("pull_request_failed") from error


def _check_state(check: dict[str, Any]) -> PullRequestCheck:
    """Read one check, which is a check run or an old commit status.

    Args:
        check: The entry that ``gh`` prints.

    Returns:
        The check.
    """
    result = str(check.get("conclusion") or check.get("state") or "").upper()
    states: dict[str, CheckState] = {"SUCCESS": "passed", "NEUTRAL": "skipped", "SKIPPED": "skipped"}
    waits = result in ("", "PENDING", "EXPECTED")
    return PullRequestCheck(
        name=str(check.get("name") or check.get("context") or ""),
        state="running" if waits else states.get(result, "failed"),
    )
