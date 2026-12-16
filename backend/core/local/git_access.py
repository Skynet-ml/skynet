"""Read GitHub repositories with the Mac's own git setup, in the Mac app (SKY-1249).

Claude Code and Codex use the machine's own git login in local mode, and the
Mac app does the same: the user picks ``gh`` (the GitHub CLI login), the git
credential helper the Mac already has, or the Mac's SSH key. Skynet runs only
the standard ``gh``, ``git`` and ``ssh`` commands. It never reads a credential
file, adds no Skynet token, and never lets a command ask for input.

The picked method is saved in ``<local state dir>/git-access.json``.

Every command runs with ``GIT_SSH_COMMAND`` set to batch-mode ``ssh``, so ssh
never asks for a passphrase. That setting replaces a ``core.sshCommand`` from
the user's git config. A wrapper there may not accept ssh options, so Skynet
does not add options to it.

The environment also turns off the askpass programs and the Git Credential
Manager window. It cannot turn off the macOS keychain dialog that asks to
allow ``git-credential-osxkeychain`` access to a saved password: that dialog
belongs to macOS, not to git.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal, get_args

from ..connectors.github_repo import RepoFetchError

GitMethod = Literal["gh", "credential_helper", "ssh"]
METHODS: tuple[GitMethod, ...] = get_args(GitMethod)
GIT_ACCESS_FILE = "git-access.json"
GITHUB_HTTPS = "https://github.com"
GITHUB_SSH = "git@github.com"
NO_ACCESS_ADVICE = (
    "Run `gh auth login`, or set up git credentials or an SSH key for github.com on this Mac, then try again."
)
_LABELS = {"gh": "the GitHub CLI (gh) login", "credential_helper": "the git credential helper", "ssh": "the SSH key"}
# The Mac app starts the backend with a short PATH, so Homebrew's folders are searched too.
_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
_CHECK_TIMEOUT_SECONDS = 15.0
_LOOKUP_TIMEOUT_SECONDS = 120.0
_SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=15"
# GIT_TERMINAL_PROMPT=0 does not stop an askpass program or the Git Credential Manager window.
_NO_ASKPASS = {"GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never"}
_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "GIT_SSH_COMMAND": _SSH_COMMAND, **_NO_ASKPASS}


def _gh_path() -> str | None:
    """Find the ``gh`` program.

    Returns:
        Its path, or ``None`` when the GitHub CLI is not installed.
    """
    return shutil.which("gh", path=os.pathsep.join([os.environ.get("PATH", ""), *_EXTRA_PATH]))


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
        subprocess.TimeoutExpired: When the command runs out of time.
    """
    return subprocess.run(
        argv,
        env={**os.environ, **_NO_PROMPT, **(environment or {})},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _works(argv: list[str], expect: str | None = None) -> bool:
    """Tell whether a check command succeeds.

    Args:
        argv: The check's command line.
        expect: Text that must be in the output; ``None`` asks for exit code 0.

    Returns:
        Whether the check passed in time.
    """
    try:
        result = _run(argv, _CHECK_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if expect is not None:
        return expect in f"{result.stdout}\n{result.stderr}"
    return result.returncode == 0


def _helper_configured() -> bool:
    """Tell whether git has a credential helper for github.com.

    Returns:
        Whether a helper is configured. The check does not ask the helper for a credential.
    """
    try:
        found = _run(["git", "config", "--get-urlmatch", "credential.helper", GITHUB_HTTPS], _CHECK_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return found.returncode == 0 and bool(found.stdout.strip())


def available_methods() -> dict[GitMethod, bool]:
    """Check which git access methods this Mac has now.

    The checks run at the same time, so the slowest one sets the wait.

    Returns:
        ``gh`` and ``ssh`` mapped to whether they reach github.com, and
        ``credential_helper`` mapped to whether a helper is configured for github.com.
    """
    gh = _gh_path()
    with ThreadPoolExecutor(max_workers=len(METHODS)) as pool:
        checks = {
            "gh": pool.submit(lambda: gh is not None and _works([gh, "auth", "status", "--hostname", "github.com"])),
            "credential_helper": pool.submit(_helper_configured),
            # GitHub ends every ssh login with exit code 1, so its greeting is the proof.
            "ssh": pool.submit(
                _works,
                ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", GITHUB_SSH],
                "successfully authenticated",
            ),
        }
        return {method: checks[method].result() for method in METHODS}


def saved_method(state_dir: str) -> GitMethod | None:
    """Read the method the user picked for this Mac.

    Args:
        state_dir: The desktop app's local state folder.

    Returns:
        The saved method, or ``None`` when none is saved or the file cannot be read.
    """
    if not state_dir:
        return None
    try:
        method = json.loads((Path(state_dir) / GIT_ACCESS_FILE).read_text(encoding="utf-8")).get("method")
    except (OSError, ValueError, AttributeError):
        return None
    return method if method in METHODS else None


def save_method(state_dir: str, method: GitMethod | None) -> None:
    """Save the picked method, or clear it with ``None``.

    Args:
        state_dir: The desktop app's local state folder; must not be empty.
        method: The picked method.

    Raises:
        OSError: When the file cannot be written; the old choice stays.
    """
    file = Path(state_dir) / GIT_ACCESS_FILE
    file.parent.mkdir(parents=True, exist_ok=True)
    # Write and rename, so a run never reads a half-written file.
    handle, name = tempfile.mkstemp(dir=file.parent, prefix=f"{file.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"method": method}))
        tmp.replace(file)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def remote_and_env(method: GitMethod, repository: str) -> tuple[str, dict[str, str]]:
    """Return the clone URL and git environment for a method.

    Args:
        method: The picked method.
        repository: ``owner/name`` on github.com.

    Returns:
        ``(remote, environment)``. The environment adds no token, and git may
        use only the method's own transport.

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
        gh = _gh_path()
        if gh is None:
            raise RepoFetchError(f"The GitHub CLI (gh) is not installed on this Mac. {NO_ACCESS_ADVICE}")
        key = f"credential.{GITHUB_HTTPS}.helper"
        # An empty helper entry first clears the helpers from the user's git config, as `gh auth setup-git` does.
        config += [(key, ""), (key, f"!{shlex.quote(gh)} auth git-credential")]
    # A submodule on the other transport would reach the SSH key or the HTTPS helper that
    # the user did not pick; git refuses that transport for the whole clone.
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
    environment["GIT_CONFIG_COUNT"] = str(len(config))
    for index, (key, value) in enumerate(config):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    remote = f"{GITHUB_SSH}:{repository}.git" if method == "ssh" else f"{GITHUB_HTTPS}/{repository}.git"
    _check_transport(method, remote, environment)
    return remote, environment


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
    if method == "ssh":
        moved, pick = url.startswith(("https://", "http://")), _LABELS["gh"]
    else:
        # An alias such as ``github:`` or ``git+ssh://`` also leaves HTTPS, so anything but HTTP(S) counts.
        moved, pick = not url.startswith(("https://", "http://")), _LABELS["ssh"]
    if found.returncode == 0 and moved:
        # The rewritten URL may hold a password or token, so the message does not show it.
        raise RepoFetchError(
            "This Mac's git config has a url.insteadOf rule that moves github.com to the other transport, "
            f"so {_LABELS[method]} cannot read the repository. Pick {pick} instead, or remove that rule."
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


def access_error(error: RepoFetchError, method: GitMethod) -> RepoFetchError:
    """Add the method and the sign-in advice to a git failure.

    Args:
        error: Why git failed.
        method: The method git used.

    Returns:
        The error a run's owner can act on.
    """
    return RepoFetchError(f"{error} This Mac's git used {_LABELS[method]}. {NO_ACCESS_ADVICE}")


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
    remote, environment = remote_and_env(method, repository)
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    try:
        result = _run(["git", "ls-remote", remote, ref], _LOOKUP_TIMEOUT_SECONDS, environment)
    except subprocess.TimeoutExpired as error:
        raise access_error(RepoFetchError("git ls-remote ran out of time."), method) from error
    except OSError as error:
        raise RepoFetchError("git is not installed on this Mac.") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise access_error(RepoFetchError(f"git ls-remote failed: {detail[-1] if detail else 'no output'}"), method)
    # ls-remote also lists refs that only end with the pattern, such as refs/remotes/origin/HEAD.
    commit = next(
        (
            parts[0]
            for line in result.stdout.splitlines()
            if len(parts := line.split("\t")) == 2 and parts[1].strip() == ref
        ),
        "",
    )
    if len(commit) != 40:
        if branch is None:
            raise RepoFetchError(f"{repository} has no default branch (the repository may be empty).")
        raise RepoFetchError(f"{repository} has no branch '{branch}'.")
    return commit
