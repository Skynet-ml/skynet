"""Read GitHub repositories with the Mac's own git setup, in the Mac app (SKY-1249).

Claude Code and Codex use the machine's own git login in local mode, and the
Mac app does the same: it finds ``gh`` (the GitHub CLI login), the Mac's SSH
key, or the git credential helper the Mac already has. Skynet runs only
the standard ``gh``, ``git`` and ``ssh`` commands. It never reads a credential
file, adds no Skynet token, and never lets a command ask for input.

Every command runs with ``GIT_SSH_COMMAND`` set to batch-mode ``ssh``, so ssh
never asks for a passphrase. That setting replaces a ``core.sshCommand`` from
the user's git config. A wrapper there may not accept ssh options, so Skynet
does not add options to it.

The environment also turns off the askpass programs and the Git Credential
Manager window. It cannot turn off the macOS keychain dialog that asks to
allow ``git-credential-osxkeychain`` access to a saved password: that dialog
belongs to macOS, not to git.

The setup agent, the run's file view, the MCP draft check and the judge read
a repository's tree and files as Claude Code does: from a local git copy, not
the GitHub API. :func:`tree_entries`, :func:`file_at` and
:func:`read_text_file` keep one bare, shallow, blobless copy per repository
for the life of the backend, and fetch a file's content only when it is read.
They stream file content and archives and stop at the caller's byte cap, so
memory stays bounded. Git has no partial blob download: the first read of a
file still downloads that whole blob into the copy, and a checkout still
downloads the whole commit before it packs it.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal, cast, get_args

from ..config import settings
from ..connectors.github import BRANCH_LIMIT, PROVIDER, REPO_LIMIT, REPO_NAME, _matches, _repo_summary
from ..connectors.github_publish import HardeningSummary, PublishedChange, hardening_line
from ..connectors.github_repo import RepoFetchError, git_command, git_environment, remove_tree, run_program
from ..platform_compat import IS_WINDOWS, is_link, kill_tree, new_group_kwargs
from .clones import local_clone

GitMethod = Literal["gh", "credential_helper", "ssh"]
METHODS: tuple[GitMethod, ...] = get_args(GitMethod)
GITHUB_HTTPS = "https://github.com"
GITHUB_SSH = "git@github.com"
NO_ACCESS_ADVICE = (
    "Run gh auth login, or set up git credentials or an SSH key for github.com on this computer, then try again."
)
_LABELS = {"gh": "the GitHub CLI (gh) login", "credential_helper": "the git credential helper", "ssh": "the SSH key"}
# The Mac app starts the backend with a short PATH, so Homebrew's folders are searched too.
_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
_CHECK_TIMEOUT_SECONDS = 15.0
_LOOKUP_TIMEOUT_SECONDS = 120.0
_SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=15"
# GIT_TERMINAL_PROMPT=0 does not stop an askpass program or the Git Credential Manager window.
_NO_ASKPASS = {"GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never"}
_CLONE_GIT = f"git -c core.hooksPath={os.devnull} -c core.fsmonitor=false"
_CLONE_UPLOAD_PACK = f"{_CLONE_GIT} upload-pack"
_CLONE_RECEIVE_PACK = f"{_CLONE_GIT} -c receive.denyCurrentBranch=refuse -c receive.autogc=false receive-pack"
_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "GIT_SSH_COMMAND": _SSH_COMMAND, **_NO_ASKPASS}
_COMMIT = re.compile(r"[0-9a-f]{40}")
# A symlink's blob is its target path; the GitHub contents API does not serve it as a file either.
_SYMLINK_MODE = b"120000"
# Guards only the table below. Each copy has its own lock, held during its fetch,
# so a slow fetch of one repository never blocks reads of another (SKY-1262).
_COPIES_LOCK = threading.Lock()
# (method, repository, remote) -> the bare copy, the commits already fetched into it, and the copy's lock.
# The remote is in the key, so a local clone made after the first read gets its own copy (SKY-875).
_COPIES: dict[tuple[GitMethod, str, str], tuple[Path, set[str], threading.Lock]] = {}
_STREAM_CHUNK_BYTES = 64 * 1024


class RepoTooLargeError(RepoFetchError):
    """A checkout archive above the caller's size cap; a new try fails the same way."""


_COPIES_ROOT: list[Path] = []


def _gh_path() -> str | None:
    """Find the ``gh`` program.

    Returns:
        Its path, or ``None`` when the GitHub CLI is not installed.
    """
    if IS_WINDOWS:
        # ``which`` also looks in the current folder, and a gh.exe there is not the user's gh.
        gh = shutil.which("gh")
        return gh if gh is not None and Path(gh).is_absolute() else None
    return shutil.which("gh", path=os.pathsep.join([os.environ.get("PATH", ""), *_EXTRA_PATH]))


def _require_gh() -> str:
    """Find the ``gh`` program, or stop with the sign-in advice.

    Returns:
        Its path.

    Raises:
        RepoFetchError: When the GitHub CLI is not installed.
    """
    gh = _gh_path()
    if gh is None:
        raise RepoFetchError(f"The GitHub CLI (gh) is not installed on this computer. {NO_ACCESS_ADVICE}")
    return gh


def gh_installed() -> bool:
    """Tell whether the GitHub CLI is on this computer.

    Returns:
        Whether ``gh`` is found.
    """
    return _gh_path() is not None


def gh_credentials() -> list[tuple[str, str]]:
    """Give the git settings that sign in to github.com only with ``gh``.

    Returns:
        The settings, in order.

    Raises:
        RepoFetchError: When the GitHub CLI is not installed.
    """
    key = f"credential.{GITHUB_HTTPS}.helper"
    # An empty helper entry first clears the helpers from the user's git config, as `gh auth setup-git` does.
    return [(key, ""), (key, gh_helper())]


def gh_helper() -> str:
    """Give the git credential helper that signs in with ``gh``; it names a program and holds no token.

    Returns:
        The helper, for the ``sh`` that git runs it with.

    Raises:
        RepoFetchError: When the GitHub CLI is not installed.
    """
    gh = _require_gh()
    if IS_WINDOWS:
        gh = gh.replace("\\", "/")
    return f"!{shlex.quote(gh)} auth git-credential"


def _run(
    argv: list[str], timeout: float, environment: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one command with no input and a time limit.

    Args:
        argv: The command line.
        timeout: Seconds before the command is stopped.
        environment: Extra environment; the no-prompt settings are always added.

    Returns:
        The finished command.

    Raises:
        OSError: When the program cannot start.
        RepoFetchError: When Windows has no git.
        subprocess.TimeoutExpired: When the command runs out of time.
    """
    return run_program(
        [*git_command(), *argv[1:]] if argv[0] == "git" else argv,
        env=git_environment({**os.environ, **_NO_PROMPT, **(environment or {})}),
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _works(argv: list[str], expect: str | None = None, seconds: float = _CHECK_TIMEOUT_SECONDS) -> bool:
    """Tell whether a check command succeeds.

    Args:
        argv: The check's command line.
        expect: Text that must be in the output; ``None`` asks for exit code 0.
        seconds: The time limit.

    Returns:
        Whether the check passed in time.
    """
    try:
        result = _run(argv, seconds)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if expect is not None:
        return expect in f"{result.stdout}\n{result.stderr}"
    return result.returncode == 0


def gh_signed_in(seconds: float = _CHECK_TIMEOUT_SECONDS) -> bool:
    """Check that the GitHub CLI is installed and signed in to github.com.

    Args:
        seconds: The time limit. Without an answer in time, it counts as signed out.

    Returns:
        Whether ``gh auth status`` passes.
    """
    gh = _gh_path()
    return gh is not None and _works([gh, "auth", "status", "--hostname", "github.com"], seconds=seconds)


def ssh_signed_in() -> bool:
    """Check that github.com accepts this Mac's SSH key.

    Returns:
        Whether the SSH login greets the user.
    """
    # GitHub ends every ssh login with exit code 1, so its greeting is the proof.
    return _works(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", GITHUB_SSH], "successfully authenticated"
    )


# A sign-in the user adds or removes takes effect within this time.
_DETECTED_TTL_SECONDS = 60.0
_DETECTED: list[Any] = []


def detected_method() -> GitMethod:
    """Pick the Mac's own GitHub access, as Claude Code and Codex do (SKY-1265).

    A proven sign-in wins: the ``gh`` login, then an SSH key that github.com
    accepts. Else plain HTTPS git, which uses the system credential helper
    and still reads a public repository with no credentials. The answer is
    kept for a short time, because each check starts programs.

    Returns:
        The method to use.
    """
    now = time.monotonic()
    if _DETECTED and now - _DETECTED[0] < _DETECTED_TTL_SECONDS:
        return _DETECTED[1]
    # Each check runs only when the one before it fails, so a gh login answers without the SSH wait.
    method: GitMethod = "gh" if gh_signed_in() else "ssh" if ssh_signed_in() else "credential_helper"
    _DETECTED[:] = [now, method]
    return method


def method_for(provider: str) -> GitMethod | None:
    """Return the Mac's own git access method for a repository host (SKY-1249).

    Runs, the judge, the MCP checks, the run's file view and the setup agent
    all use this one answer, so they read a repository the same way (SKY-1272).
    The detection starts programs and may wait on github.com, so an async
    caller runs this in a thread.

    Args:
        provider: The repository host.

    Returns:
        On the Mac, for a GitHub repository, the sign-in that
        :func:`detected_method` finds. ``None`` outside the Mac and for
        other hosts, which keeps the token path.
    """
    if not settings.local_mode or provider != PROVIDER:
        return None
    return detected_method()


def remote_and_env(method: GitMethod, repository: str) -> tuple[str, dict[str, str]]:
    """Return the clone URL and git environment for a method.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.

    Returns:
        ``(remote, environment)``. The remote is the Mac app's local clone
        when one exists, else github.com. The environment adds no token, and
        git may use only the method's own transport.

    Raises:
        RepoFetchError: When the method is ``gh`` and the GitHub CLI is not installed, or
            the user's git config moves the remote to the other transport.
    """
    environment = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_SSH_COMMAND": _SSH_COMMAND,
        **_NO_ASKPASS,
    }
    config: list[tuple[str, str]] = []
    if method == "gh":
        config += gh_credentials()
    # A submodule on the other transport would reach the SSH key or the HTTPS helper that
    # Skynet did not pick; git refuses that transport for the whole clone.
    config.append(("protocol.https.allow" if method == "ssh" else "protocol.ssh.allow", "never"))
    # A github.com submodule on the other transport moves to the picked one, so it uses the
    # same sign-in; the host and owner checks run on the URL as written.
    if method == "ssh":
        config.append((f"url.{GITHUB_SSH}:.insteadOf", f"{GITHUB_HTTPS}/"))
    else:
        config += [
            (f"url.{GITHUB_HTTPS}/.insteadOf", f"{GITHUB_SSH}:"),
            (f"url.{GITHUB_HTTPS}/.insteadOf", f"ssh://{GITHUB_SSH}/"),
        ]
    # Once the Mac app cloned the repository (SKY-873), the disk is the truth: branch lists, pins,
    # reads, run checkouts and result branches all use the clone, also its commits that are not pushed (SKY-875).
    clone = local_clone(repository)
    if clone is not None:
        _check_clone(clone)
        # Git's local transport runs upload-pack and receive-pack inside the clone with the clone's own
        # config, and clears this environment for them. The run's push must not start the clone's
        # hooks or fsmonitor on the host, write its checked-out files, or start a gc there. Every push
        # goes through a workdir remote named "origin"; git rejects a remote name that is a path.
        # Reads by the clone's path run the plain upload-pack, which starts no hook.
        config += [
            ("remote.origin.uploadpack", _CLONE_UPLOAD_PACK),
            ("remote.origin.receivepack", _CLONE_RECEIVE_PACK),
        ]
    environment["GIT_CONFIG_COUNT"] = str(len(config))
    for index, (key, value) in enumerate(config):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    if clone is not None:
        return str(clone), environment
    remote = f"{GITHUB_SSH}:{repository}.git" if method == "ssh" else f"{GITHUB_HTTPS}/{repository}.git"
    _check_transport(method, remote, environment)
    return remote, environment


def _check_clone(clone: Path) -> None:
    """Refuse a clone whose git folder reads objects or refs from another repository on disk.

    Args:
        clone: The Mac app's clone folder.

    Raises:
        RepoFetchError: When ``.git``, ``.git/objects`` or ``.git/objects/info`` is a symlink or not a
            folder, or when the clone has an alternates file or a common-dir link.
    """
    git_dir = clone / ".git"
    # A symlink in any of these folders would move the alternates check below to another folder than
    # the one git reads. A missing objects/info folder holds no alternates file, so git reads none.
    for folder, required in ((git_dir, True), (git_dir / "objects", True), (git_dir / "objects/info", False)):
        if is_link(folder) or ((required or folder.exists()) and not folder.is_dir()):
            raise RepoFetchError(
                f"The local clone at {clone} has a .git folder that is a link or not a folder ({folder.name}). "
                "Skynet does not run from it. Clone the repository again."
            )
    for link in ("objects/info/alternates", "commondir"):
        if is_link(git_dir / link) or (git_dir / link).exists():
            raise RepoFetchError(
                f"The local clone at {clone} reads git objects from another folder (.git/{link}). "
                "Skynet does not run from it. Remove that file, or clone the repository again."
            )


def _check_transport(method: GitMethod, remote: str, environment: dict[str, str]) -> None:
    """Stop when the user's git config moves the remote to the other transport.

    A longer ``url.<base>.insteadOf`` prefix in the user's git config wins over
    Skynet's rule, and the protocol block then refuses the rewritten URL.

    Args:
        method: The picked method.
        remote: The run's clone URL.
        environment: The method's git environment.

    Raises:
        RepoFetchError: When git would use the other transport for the remote.
    """
    try:
        found = _run(["git", "ls-remote", "--get-url", remote], _CHECK_TIMEOUT_SECONDS, environment)
    except (OSError, subprocess.TimeoutExpired):
        # The real git command fails later with its own error.
        return
    url = found.stdout.strip()
    https = url.startswith(("https://", "http://"))
    # An alias such as ``github:`` or ``git+ssh://`` also leaves HTTPS, so anything but HTTP(S) counts.
    moved = https if method == "ssh" else not https
    if found.returncode == 0 and moved:
        # The rewritten URL may hold a password or token, so the message does not show it.
        raise RepoFetchError(
            "This computer's git config has a url.insteadOf rule that moves github.com to the other transport, "
            f"so {_LABELS[method]} cannot read the repository. Remove that rule."
        )


def lfs_url(method: GitMethod, repository: str) -> str:
    """Return the only Git LFS endpoint a clone with this method may contact.

    A repository's ``.lfsconfig`` could send the Mac's SSH key or credential
    helper to any host, so the clone pins this endpoint on the command line.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.

    Returns:
        The SSH endpoint for ``ssh``, else the HTTPS endpoint, of the run's own repository.
    """
    if method == "ssh":
        return f"ssh://{GITHUB_SSH}/{repository}.git"
    return f"{GITHUB_HTTPS}/{repository}.git/info/lfs"


def host_remote_and_env(method: GitMethod, repository: str) -> tuple[str, dict[str, str]]:
    """Return the remote and git environment for a push or a checkout on the Mac host (SKY-1259).

    The checked-out tree comes from a candidate, so the user's global hooks and
    the tree's ``.lfsconfig`` must not run or pick a host. An explicit push URL
    also stops the user's ``pushInsteadOf`` rules, which git applies only
    without one.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.

    Returns:
        ``(remote, environment)`` as :func:`remote_and_env` gives them, with the
        hooks off and the LFS endpoints and the ``origin`` push URL pinned.

    Raises:
        RepoFetchError: As :func:`remote_and_env`.
    """
    remote, environment = remote_and_env(method, repository)
    lfs = lfs_url(method, repository)
    extra = [("core.hooksPath", os.devnull), ("lfs.url", lfs), ("lfs.pushurl", lfs), ("remote.origin.pushurl", remote)]
    count = int(environment["GIT_CONFIG_COUNT"])
    for index, (key, value) in enumerate(extra, start=count):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    environment["GIT_CONFIG_COUNT"] = str(count + len(extra))
    return remote, environment


def access_error(error: RepoFetchError, method: GitMethod) -> RepoFetchError:
    """Add the method and the sign-in advice to a git failure.

    Args:
        error: Why git failed.
        method: The method git used.

    Returns:
        The error a run's owner can act on. A failure that already has the
        advice comes back as it is, so the advice shows once (SKY-1262).
    """
    if NO_ACCESS_ADVICE in str(error):
        return error
    return RepoFetchError(f"{error} This computer's git used {_LABELS[method]}. {NO_ACCESS_ADVICE}")


def _lookup(argv: list[str], method: GitMethod, environment: dict[str, str] | None = None) -> str:
    """Run one read command against GitHub and return its output.

    Args:
        argv: The command line; its first two words name the command in errors.
        method: The method the command uses, for the sign-in advice.
        environment: The method's git environment, if any.

    Returns:
        The command's standard output.

    Raises:
        RepoFetchError: When the program is missing, runs out of time, or fails.
    """
    program = Path(argv[0]).stem
    command = f"{program} {argv[1]}"
    try:
        result = _run(argv, _LOOKUP_TIMEOUT_SECONDS, environment)
    except subprocess.TimeoutExpired as error:
        raise access_error(RepoFetchError(f"{command} ran out of time."), method) from error
    except OSError as error:
        raise RepoFetchError(f"{program} is not installed on this computer.") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise access_error(RepoFetchError(f"{command} failed: {detail[-1] if detail else 'no output'}"), method)
    return result.stdout


def _ls_remote(method: GitMethod, repository: str, *patterns: str, symref: bool = False) -> list[tuple[str, str]]:
    """List a repository's refs with ``git ls-remote`` and the method's remote.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        *patterns: The refs to list.
        symref: Also report the branch that ``HEAD`` points to.

    Returns:
        ``(value, ref)`` pairs; a symref line gives ``("ref: refs/heads/<name>", "HEAD")``.

    Raises:
        RepoFetchError: When git cannot read the repository.
    """
    remote, environment = remote_and_env(method, repository)
    argv = ["git", "ls-remote", *(["--symref"] if symref else []), remote, *patterns]
    lines = _lookup(argv, method, environment).splitlines()
    return [(parts[0], parts[1].strip()) for line in lines if len(parts := line.split("\t")) == 2]


def _default_branch(refs: list[tuple[str, str]]) -> str | None:
    """Read the default branch from a ``--symref`` listing.

    Args:
        refs: The listing from :func:`_ls_remote`.

    Returns:
        The branch ``HEAD`` points to, or ``None`` for an empty repository.
    """
    prefix = "ref: refs/heads/"
    return next((value.removeprefix(prefix) for value, ref in refs if ref == "HEAD" and value.startswith(prefix)), None)


def resolve_commit(method: GitMethod, repository: str, branch: str | None) -> str:
    """Pin a branch, or the default branch, to its current commit with ``git ls-remote``.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        branch: Branch to pin; ``None`` picks the default branch.

    Returns:
        The 40-character commit id.

    Raises:
        RepoFetchError: When git cannot read the repository, or the branch does not exist.
    """
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    # ls-remote also lists refs that only end with the pattern, such as refs/remotes/origin/HEAD.
    commit = next((value for value, name in _ls_remote(method, repository, ref) if name == ref), "")
    if len(commit) != 40:
        if branch is None:
            raise RepoFetchError(f"{repository} has no default branch (the repository may be empty).")
        raise RepoFetchError(f"{repository} has no branch '{branch}'.")
    return commit


def pin(method: GitMethod, repository: str, ref: str | None) -> str:
    """Return ``ref`` when it is a commit id, else the commit its branch is at now.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        ref: A commit id, a branch, or empty for the default branch.

    Returns:
        The 40-character commit id.

    Raises:
        RepoFetchError: As :func:`resolve_commit`.
    """
    ref = (ref or "").strip()
    return ref if _COMMIT.fullmatch(ref) else resolve_commit(method, repository, ref or None)


def _git_bytes(arguments: list[str], folder: Path, environment: dict[str, str]) -> bytes:
    """Run one git command in a bare copy and return its raw output.

    Args:
        arguments: Arguments after ``git``.
        folder: The bare copy.
        environment: The method's git environment.

    Returns:
        Standard output, as bytes.

    Raises:
        RepoFetchError: When git is missing, runs out of time, or fails.
    """
    # Paths are file names, never patterns, so a ``*`` in a name matches only that name.
    argv = [*git_command(), "--literal-pathspecs", "-C", str(folder), *arguments]
    try:
        result = run_program(
            argv,
            env=git_environment({**os.environ, **_NO_PROMPT, **environment}),
            stdin=subprocess.DEVNULL,
            timeout=_LOOKUP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise RepoFetchError(f"git {arguments[0]} ran out of time.") from error
    except OSError as error:
        raise RepoFetchError("git is not installed on this computer.") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip().splitlines()
        raise RepoFetchError(f"git {arguments[0]} failed: {detail[-1] if detail else 'no output'}")
    return result.stdout


def _git_capped(arguments: list[str], folder: Path, environment: dict[str, str], limit: int) -> tuple[bytes, bool]:
    """Run one git command in a bare copy and read at most ``limit`` bytes of its output.

    The output is read in chunks. When it goes past ``limit``, git is stopped,
    so a large blob or archive never sits whole in memory.

    Args:
        arguments: Arguments after ``git``.
        folder: The bare copy.
        environment: The method's git environment.
        limit: The most output bytes to keep.

    Returns:
        The first ``limit`` bytes at most, and True when the output was longer.

    Raises:
        RepoFetchError: When git is missing, runs out of time, or fails.
    """
    argv = [*git_command(), "--literal-pathspecs", "-C", str(folder), *arguments]
    timed_out = threading.Event()
    chunks: list[bytes] = []
    total = 0
    # A file, not a pipe, takes stderr, so git never blocks on a full stderr pipe.
    with tempfile.TemporaryFile() as errors:
        try:
            process = cast(
                "subprocess.Popen[bytes]",
                subprocess.Popen(
                    argv,
                    env=git_environment({**os.environ, **_NO_PROMPT, **environment}),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    # A lazy blob read makes git start a fetch that shares its output.
                    # Only a kill of the whole group ends that read (SKY-1262).
                    **new_group_kwargs(),
                ),
            )
        except OSError as error:
            raise RepoFetchError("git is not installed on this computer.") from error
        timer = threading.Timer(_LOOKUP_TIMEOUT_SECONDS, lambda: (timed_out.set(), kill_tree(process)))
        timer.start()
        finished = False
        try:
            assert process.stdout is not None
            while total <= limit and (chunk := process.stdout.read(min(_STREAM_CHUNK_BYTES, limit + 1 - total))):
                chunks.append(chunk)
                total += len(chunk)
            finished = total <= limit
        finally:
            timer.cancel()
            if not finished:
                kill_tree(process)
            if process.stdout is not None:
                process.stdout.close()
            returncode = process.wait()
        if total > limit:
            return b"".join(chunks)[:limit], True
        if timed_out.is_set():
            raise RepoFetchError(f"git {arguments[0]} ran out of time.")
        if returncode != 0:
            errors.seek(0)
            detail = errors.read().decode("utf-8", errors="replace").strip().splitlines()
            raise RepoFetchError(f"git {arguments[0]} failed: {detail[-1] if detail else 'no output'}")
    return b"".join(chunks), False


def _copies_root() -> Path:
    """Return the private folder that holds the bare copies, made once per backend process.

    Returns:
        The folder; it is removed when the backend exits.
    """
    if not _COPIES_ROOT:
        root = Path(tempfile.mkdtemp(prefix="skynet-mac-git-"))
        atexit.register(remove_tree, root)
        _COPIES_ROOT.append(root)
    return _COPIES_ROOT[0]


def _copy(method: GitMethod, repository: str, commit: str) -> tuple[Path, dict[str, str]]:
    """Return a bare copy that holds ``commit``'s trees, fetching them once with the method.

    The copy is shallow and blobless, so a tree check downloads no file
    content. A later read of one file makes git fetch only that blob, from
    the same remote, with the same environment.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        commit: A 40-character commit id.

    Returns:
        The copy and the method's git environment.

    Raises:
        RepoFetchError: When git cannot fetch the commit, with the method and the sign-in advice,
            or when the copy's folder cannot be prepared.
    """
    remote, environment = remote_and_env(method, repository)
    with _COPIES_LOCK:
        found = _COPIES.get((method, repository, remote))
        if found is None:
            folder = Path(tempfile.mkdtemp(prefix="copy-", dir=_copies_root()))
            found = _COPIES[(method, repository, remote)] = (folder, set(), threading.Lock())
    folder, fetched, lock = found
    with lock:
        # The copy is ready only after both steps; a failure in either sets it up again next time.
        if not (folder / ".skynet-ready").exists():
            remove_tree(folder)
            try:
                folder.mkdir()
            except OSError as error:
                raise RepoFetchError(
                    f"This computer cannot prepare a local copy of {repository}: {error.strerror}."
                ) from error
            _git_bytes(["init", "--quiet", "--bare"], folder, environment)
            _git_bytes(["remote", "add", "origin", remote], folder, environment)
            (folder / ".skynet-ready").touch()
        if commit not in fetched:
            fetch = ["fetch", "--quiet", "--no-tags", "--depth", "1", "--filter=blob:none", "origin", commit]
            try:
                _git_bytes(fetch, folder, environment)
            except RepoFetchError as error:
                raise access_error(error, method) from error
            fetched.add(commit)
    return folder, environment


def tree_entries(method: GitMethod, repository: str, ref: str | None) -> dict[str, Any]:
    """List every file and folder of a repository at a ref, as :func:`~..connectors.github.tree_entries` does.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        ref: A commit id, a branch, or empty for the default branch.

    Returns:
        ``{"entries": [{"path", "type": "file" | "dir"}], "truncated": False}``.
        A submodule is left out, as in GitHub's listing. No entry has a
        ``size``: it would make git fetch every file.

    Raises:
        RepoFetchError: When git cannot read the repository or the ref.
    """
    commit = pin(method, repository, ref)
    folder, environment = _copy(method, repository, commit)
    listed = _git_bytes(["ls-tree", "-r", "-t", "-z", commit], folder, environment)
    kinds = {b"blob": "file", b"tree": "dir"}
    entries = []
    for record in listed.split(b"\0"):
        meta, _, path = record.partition(b"\t")
        kind = kinds.get(meta.split(b" ")[1]) if meta.count(b" ") == 2 else None
        if kind is not None and path:
            entries.append({"path": path.decode("utf-8", errors="replace"), "type": kind})
    return {"entries": entries, "truncated": False}


def _blob_bytes(
    method: GitMethod, folder: Path, environment: dict[str, str], blob: str, limit: int
) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes of a blob, which git may first download from the remote.

    Args:
        method: The picked method, for the sign-in advice.
        folder: The bare copy.
        environment: The method's git environment.
        blob: The blob id.
        limit: The most bytes to keep.

    Returns:
        The bytes, and True when the blob is longer than ``limit``.

    Raises:
        RepoFetchError: When git cannot download or read the blob, with the method and the sign-in advice.
    """
    try:
        return _git_capped(["cat-file", "blob", blob], folder, environment, limit)
    except RepoFetchError as error:
        raise access_error(error, method) from error


def _blob(method: GitMethod, repository: str, commit: str, path: str) -> tuple[Path, dict[str, str], str | None]:
    """Find the blob of a regular file at a commit.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        commit: A 40-character commit id.
        path: File path inside the repository.

    Returns:
        The bare copy, the git environment, and the blob id, or ``None`` when
        the path is absent or is a folder, a symlink or a submodule.

    Raises:
        RepoFetchError: When git cannot read the repository.
    """
    folder, environment = _copy(method, repository, commit)
    listed = _git_bytes(["ls-tree", "-z", commit, "--", path.strip("/")], folder, environment)
    parts = listed.split(b"\0", 1)[0].partition(b"\t")[0].split(b" ")
    if len(parts) != 3 or parts[1] != b"blob" or parts[0] == _SYMLINK_MODE:
        return folder, environment, None
    return folder, environment, parts[2].decode()


def file_at(method: GitMethod, repository: str, commit: str, path: str, max_bytes: int) -> dict[str, Any]:
    """Read one file at a commit as raw bytes, as :func:`~..connectors.github.file_at` does.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        commit: A 40-character commit id.
        path: File path inside the repository.
        max_bytes: Files larger than this are reported but not read.

    Returns:
        ``{"content": bytes | None, "size": int | None, "missing": bool, "too_large": bool}``.

    Raises:
        RepoFetchError: When git cannot read the repository or the file.
    """
    folder, environment, blob = _blob(method, repository, commit, path)
    if blob is None:
        return {"content": None, "size": None, "missing": True, "too_large": False}
    content, too_large = _blob_bytes(method, folder, environment, blob, max_bytes)
    if too_large:
        size = int(_git_bytes(["cat-file", "-s", blob], folder, environment))
        return {"content": None, "size": size, "missing": False, "too_large": True}
    return {"content": content, "size": len(content), "missing": False, "too_large": False}


def read_text_file(method: GitMethod, repository: str, commit: str, path: str, max_bytes: int) -> tuple[str, bool]:
    """Read one file at a commit as text, up to a byte cap, as :func:`~..connectors.github.read_text_file` does.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        commit: A 40-character commit id.
        path: File path inside the repository.
        max_bytes: Stop reading after this many bytes.

    Returns:
        ``(text, truncated)``; undecodable bytes are replaced.

    Raises:
        RepoFetchError: When the file is not a regular file at the commit, or git cannot read it.
    """
    folder, environment, blob = _blob(method, repository, commit, path)
    if blob is None:
        raise RepoFetchError(f"No file named {path!r} at commit {commit}.")
    content, truncated = _blob_bytes(method, folder, environment, blob, max_bytes)
    return content.decode("utf-8", errors="replace"), truncated


def checkout_archive(method: GitMethod, repository: str, commit: str, max_bytes: int) -> bytes:
    """Make a gzip tar archive of one commit's files under ``repo/``, as GitHub's tarball has them.

    The full shallow fetch goes into its own bare folder, which is removed
    after the archive is made. Submodules and Git LFS content stay out, as in
    GitHub's tarball.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.
        commit: A 40-character commit id.
        max_bytes: The largest archive allowed.

    Returns:
        The archive's bytes.

    Raises:
        RepoFetchError: When git cannot fetch the commit.
        RepoTooLargeError: When the archive is larger than ``max_bytes``.
    """
    remote, environment = remote_and_env(method, repository)
    folder = Path(tempfile.mkdtemp(prefix="skynet-mac-checkout-"))
    try:
        _git_bytes(["init", "--quiet", "--bare"], folder, environment)
        try:
            _git_bytes(["fetch", "--quiet", "--no-tags", "--depth", "1", remote, commit], folder, environment)
        except RepoFetchError as error:
            raise access_error(error, method) from error
        data, too_large = _git_capped(
            ["archive", "--format=tar.gz", "--prefix=repo/", commit], folder, environment, max_bytes
        )
    finally:
        remove_tree(folder)
    if too_large:
        raise RepoTooLargeError(f"{repository} is larger than {max_bytes // 1024**2} MB compressed.")
    return data


def list_branches(method: GitMethod, repository: str) -> dict[str, Any]:
    """List a repository's branches for the picker with one ``git ls-remote``, as Claude Code does.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.

    Returns:
        ``{"default_branch": str | None, "branches": [name, ...]}``: up to
        ``BRANCH_LIMIT`` names, plus the default branch when the cap cut it,
        the same as the hosted picker.

    Raises:
        RepoFetchError: When git cannot read the repository.
    """
    refs = _ls_remote(method, repository, "HEAD", "refs/heads/*", symref=True)
    default = _default_branch(refs)
    branches = [ref.removeprefix("refs/heads/") for value, ref in refs if ref.startswith("refs/heads/")][:BRANCH_LIMIT]
    if default and default not in branches:
        branches.insert(0, default)
    return {"default_branch": default, "branches": branches}


def list_repositories(method: GitMethod, search: str) -> list[dict[str, Any]]:
    """List the repositories the picker offers, with the hosted picker's search rules.

    Only ``gh`` can list an account's repositories; git and ssh read one
    repository at a time. So every method offers a typed ``owner/name`` that
    the Mac's git can read, and ``gh`` adds the account's list from ``gh api``.

    Args:
        method: The picked method.
        search: Case-insensitive words, or ``owner/name``.

    Returns:
        Repository summaries, most recently pushed first.

    Raises:
        RepoFetchError: When ``gh`` is missing, signed out, or fails.
    """
    needle = search.strip()
    repos: list[dict[str, Any]] = []
    if method == "gh":
        argv = [_require_gh(), "api", "--hostname", "github.com", "--method", "GET", "user/repos"]
        fields = {"per_page": REPO_LIMIT, "sort": "pushed", "affiliation": "owner,collaborator,organization_member"}
        for key, value in fields.items():
            argv += ["-f", f"{key}={value}"]
        try:
            body = json.loads(_lookup(argv, "gh"))
        except ValueError as error:
            raise access_error(RepoFetchError("gh api returned no repository list."), "gh") from error
        # A search of only punctuation has no words; it must match nothing, not everything.
        words = [word for word in re.split(r"[\W_]+", needle.lower()) if word] or ([needle.lower()] if needle else [])
        repos = [
            _repo_summary(repo)
            for repo in (body if isinstance(body, list) else [])
            if isinstance(repo, dict) and isinstance(repo.get("full_name"), str) and _matches(repo, words)
        ]
    if REPO_NAME.match(needle) and not any(repo["full_name"].lower() == needle.lower() for repo in repos):
        try:
            default = _default_branch(_ls_remote(method, needle, "HEAD", symref=True))
        except RepoFetchError:
            # git words a missing and a refused repository the same, so the picker leaves both out, as the hosted one does.
            return repos
        # ls-remote cannot tell whether the repository is private, so the picker shows that as unknown.
        repos.insert(0, {**_repo_summary({"full_name": needle, "default_branch": default}), "private": None})
    return repos


class PullRequestExistsError(RepoFetchError):
    """The branch has an open pull request already (SKY-1715)."""


def _own_pull_requests(argv: list[str], repository: str) -> list[dict[str, Any]]:
    """Run ``gh pr list`` and keep the pull requests from the repository's own branches.

    Args:
        argv: The command line. It asks for ``isCrossRepository`` and ``headRepositoryOwner``.
        repository: ``owner/name`` on github.com.

    Returns:
        The pull requests, newest first.

    Raises:
        RepoFetchError: When ``gh`` fails or prints no list.
    """
    try:
        found_ones = json.loads(_lookup(argv, "gh"))
    except ValueError as error:
        raise access_error(RepoFetchError("gh pr list returned no pull request list."), "gh") from error
    # ``--head`` matches the branch name only, so a fork's pull request from a same-named branch is listed too.
    owner = repository.split("/", 1)[0].lower()
    return [
        found
        for found in found_ones
        if not found.get("isCrossRepository", True)
        and str((found.get("headRepositoryOwner") or {}).get("login", "")).lower() == owner
    ]


def find_pull_request(repository: str, head: str) -> dict[str, Any] | None:
    """Read the pull request of a branch, with its state and checks, with the computer's ``gh`` login (SKY-1715).

    Args:
        repository: ``owner/name`` on github.com.
        head: The branch.

    Returns:
        What ``gh`` prints for the open pull request, else for the newest one, or ``None`` when there is none.

    Raises:
        RepoFetchError: When ``gh`` is missing, signed out, or fails.
    """
    fields = (
        "number,url,title,state,isDraft,baseRefName,headRefOid,reviewDecision,mergeable,statusCheckRollup,"
        "isCrossRepository,headRepositoryOwner"
    )
    argv = [_require_gh(), "pr", "list", "--repo", f"github.com/{repository}", "--head", head]
    found = _own_pull_requests([*argv, "--state", "all", "--json", fields], repository)
    return next((pull for pull in found if pull.get("state") == "OPEN"), found[0] if found else None)


def open_pull_request(
    repository: str,
    *,
    head: str,
    base_branch: str | None,
    title: str,
    body: str,
    hardening: HardeningSummary | None = None,
    draft: bool | None = None,
    reuse: bool = True,
) -> PublishedChange:
    """Open a draft pull request with the Mac's ``gh`` login, or a regular one where drafts are refused (SKY-1259).

    The same rules as the hosted :func:`~..connectors.github_publish.open_pull_request`:
    an open pull request for ``head`` (into ``base_branch`` when it is set) is
    returned, and none is opened; a fork's pull request from a branch with the
    same name does not count. ``gh`` reads its own login, so no token
    passes through Skynet.

    Args:
        repository: ``owner/name`` on github.com.
        head: The pushed branch.
        base_branch: Branch to merge into; ``None`` lets GitHub pick the default branch.
        title: Pull request title.
        body: Pull request description.
        hardening: The run's finished hardening job; ``None`` keeps the body as given.
        draft: ``True`` opens only a draft and ``False`` only a regular one; ``None`` tries a draft first.
        reuse: Whether an open pull request is the result. Else it is an error.

    Returns:
        The opened or found pull request.

    Raises:
        RepoFetchError: When ``gh`` is missing, signed out, or GitHub refuses the request.
        PullRequestExistsError: When one is open and ``reuse`` is false.
    """
    gh = _require_gh()
    target = ["--repo", f"github.com/{repository}", "--head", head, *(["--base", base_branch] if base_branch else [])]
    fields = "url,number,isDraft,isCrossRepository,headRepositoryOwner"
    open_ones = _own_pull_requests([gh, "pr", "list", *target, "--state", "open", "--json", fields], repository)
    if open_ones and not reuse:
        raise PullRequestExistsError("The branch has an open pull request.")
    if open_ones:
        found = open_ones[0]
        return PublishedChange(branch=head, url=found["url"], number=int(found["number"]), draft=bool(found["isDraft"]))
    if hardening is not None:
        body = f"{body}\n\n{hardening_line(hardening)}" if body else hardening_line(hardening)
    create = [gh, "pr", "create", *target, "--title", title, "--body", body]
    fallback = draft is None
    draft = draft is not False
    try:
        created = _lookup([*create, "--draft"] if draft else create, "gh")
    except RepoFetchError as error:
        # Private repositories on free plans refuse drafts.
        if not fallback or "draft" not in str(error).lower():
            raise
        draft = False
        created = _lookup(create, "gh")
    url = created.strip().splitlines()[-1].strip() if created.strip() else ""
    number = url.rstrip("/").rsplit("/", 1)[-1]
    if not number.isdigit():
        raise access_error(RepoFetchError("gh pr create did not report the pull request."), "gh")
    return PublishedChange(branch=head, url=url, number=int(number), draft=draft)
