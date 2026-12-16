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
import re
import shlex
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, get_args

from ..connectors.github import BRANCH_LIMIT, REPO_LIMIT, REPO_NAME, _matches, _repo_summary
from ..connectors.github_publish import HardeningSummary, PublishedChange, hardening_line
from ..connectors.github_repo import RepoFetchError

GitMethod = Literal["gh", "credential_helper", "ssh"]
METHODS: tuple[GitMethod, ...] = get_args(GitMethod)
GIT_ACCESS_FILE = "git-access.json"
GITHUB_HTTPS = "https://github.com"
GITHUB_SSH = "git@github.com"
NO_ACCESS_ADVICE = (
    "Run gh auth login, or set up git credentials or an SSH key for github.com on this Mac, then try again."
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


def _require_gh() -> str:
    """Find the ``gh`` program, or stop with the sign-in advice.

    Returns:
        Its path.

    Raises:
        RepoFetchError: When the GitHub CLI is not installed.
    """
    gh = _gh_path()
    if gh is None:
        raise RepoFetchError(f"The GitHub CLI (gh) is not installed on this Mac. {NO_ACCESS_ADVICE}")
    return gh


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


def gh_signed_in() -> bool:
    """Check that the GitHub CLI is installed and signed in to github.com.

    Returns:
        Whether ``gh auth status`` passes.
    """
    gh = _gh_path()
    return gh is not None and _works([gh, "auth", "status", "--hostname", "github.com"])


def ssh_signed_in() -> bool:
    """Check that github.com accepts this Mac's SSH key.

    Returns:
        Whether the SSH login greets the user.
    """
    # GitHub ends every ssh login with exit code 1, so its greeting is the proof.
    return _works(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", GITHUB_SSH], "successfully authenticated"
    )


def available_methods() -> dict[GitMethod, bool]:
    """Check which git access methods this Mac has now.

    The checks run at the same time, so the slowest one sets the wait.

    Returns:
        ``gh`` and ``ssh`` mapped to whether they reach github.com, and
        ``credential_helper`` mapped to whether a helper is configured for github.com.
    """
    with ThreadPoolExecutor(max_workers=len(METHODS)) as pool:
        checks = {
            "gh": pool.submit(gh_signed_in),
            "credential_helper": pool.submit(_helper_configured),
            "ssh": pool.submit(ssh_signed_in),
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
        gh = _require_gh()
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
        The error a run's owner can act on.
    """
    return RepoFetchError(f"{error} This Mac's git used {_LABELS[method]}. {NO_ACCESS_ADVICE}")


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
    program = Path(argv[0]).name
    command = f"{program} {argv[1]}"
    try:
        result = _run(argv, _LOOKUP_TIMEOUT_SECONDS, environment)
    except subprocess.TimeoutExpired as error:
        raise access_error(RepoFetchError(f"{command} ran out of time."), method) from error
    except OSError as error:
        raise RepoFetchError(f"{program} is not installed on this Mac.") from error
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


def open_pull_request(
    repository: str,
    *,
    head: str,
    base_branch: str | None,
    title: str,
    body: str,
    hardening: HardeningSummary | None = None,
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

    Returns:
        The opened or found pull request.

    Raises:
        RepoFetchError: When ``gh`` is missing, signed out, or GitHub refuses the request.
    """
    gh = _require_gh()
    target = ["--repo", f"github.com/{repository}", "--head", head, *(["--base", base_branch] if base_branch else [])]
    fields = "url,number,isDraft,isCrossRepository,headRepositoryOwner"
    listed = _lookup([gh, "pr", "list", *target, "--state", "open", "--json", fields], "gh")
    try:
        found_ones = json.loads(listed)
    except ValueError as error:
        raise access_error(RepoFetchError("gh pr list returned no pull request list."), "gh") from error
    # ``--head`` matches the branch name only, so a fork's pull request from a same-named branch is listed too.
    owner = repository.split("/", 1)[0].lower()
    open_ones = [
        found
        for found in found_ones
        if not found.get("isCrossRepository", True)
        and str((found.get("headRepositoryOwner") or {}).get("login", "")).lower() == owner
    ]
    if open_ones:
        found = open_ones[0]
        return PublishedChange(branch=head, url=found["url"], number=int(found["number"]), draft=bool(found["isDraft"]))
    if hardening is not None:
        body = f"{body}\n\n{hardening_line(hardening)}" if body else hardening_line(hardening)
    create = [gh, "pr", "create", *target, "--title", title, "--body", body]
    draft = True
    try:
        created = _lookup([*create, "--draft"], "gh")
    except RepoFetchError as error:
        # Private repositories on free plans refuse drafts.
        if "draft" not in str(error).lower():
            raise
        draft = False
        created = _lookup(create, "gh")
    url = created.strip().splitlines()[-1].strip() if created.strip() else ""
    number = url.rstrip("/").rsplit("/", 1)[-1]
    if not number.isdigit():
        raise access_error(RepoFetchError("gh pr create did not report the pull request."), "gh")
    return PublishedChange(branch=head, url=url, number=int(number), draft=draft)
