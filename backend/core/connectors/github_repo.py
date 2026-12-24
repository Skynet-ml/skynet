"""Fetch a hosted repository at one commit and pack its tree for a sandboxed run.

Runs only in the trusted parent: sandboxes have no network, so the parent
clones with the user's GitHub or GitLab connection and ships the
tree in as text. The
token travels through git's environment config, never its argument list, so
it stays out of process listings and error messages.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..api.errors import DomainError
from ..config import settings
from ..local.folder_tree import FOLDER_ENTRIES_MAX
from .github import API_URL, PROVIDER, _headers, _repo_url, _split_repo, app_install_url, oauth_app
from .oauth import current_oauth_token
from .repo_drafts import MAX_ARCHIVE_BYTES, DraftFileError, write_to_checkout
from .transport import get_json, label
from .vault import ConnectorVault

GITHUB_HOST = "https://github.com"
# Clone origin and the basic-auth user name each host documents for a token over HTTPS.
GIT_HOSTS = {
    "github": (GITHUB_HOST, "x-access-token"),
    "gitlab": ("https://gitlab.com", "oauth2"),
}
# The commit picker shows only recent work; an older commit is rarely the start of a run.
COMMIT_LIMIT = 20
COMMIT_TITLE_MAX = 120
_GIT_TIMEOUT_SECONDS = 900.0
# A list of a commit's paths is small, and a person waits for it.
_LIST_TIMEOUT_SECONDS = 60.0
# Far above what FOLDER_ENTRIES_MAX normal paths need; a commit's own path lengths have no useful limit.
_MAX_LIST_BYTES = 32 * 1024 * 1024
_SUBMODULE_HOSTS = {"github": "github.com", "gitlab": "gitlab.com"}
# A GitLab project sits under up to 21 group levels (a group and 20 ancestors); GitHub
# paths are only owner/name.
_MAX_PATH_SEGMENTS = {"github": 2, "gitlab": 22}
# The API URL that names a repository's current path, and the field that holds the path.
_REPOSITORY_APIS = {
    "gitlab": ("https://gitlab.com/api/v4/projects/{}", "path_with_namespace"),
}
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")


class RepoFetchError(RuntimeError):
    """Explain, in words a run's owner can act on, why the repository could not be fetched."""


class RepoRateLimitError(RepoFetchError):
    """The host's rate limit stopped the lookup, so the repository itself may be readable."""


class RepoContentError(RepoFetchError):
    """Git read the repository, but its content cannot become a snapshot, so sign-in advice does not apply."""


class RepoSubmoduleError(RepoContentError):
    """A submodule is not a github.com repository of the run's owner, so a clone with the Mac's own git refuses it."""


def rate_limit_message(host: str, anonymous: bool) -> str:
    """Explain a spent rate limit, with the advice to connect only for a read without a token off the Mac.

    Args:
        host: The repository host's display name.
        anonymous: Whether the read ran without a token.

    Returns:
        The message for the run's owner.
    """
    message = f"{host}'s rate limit is reached. Try again later."
    # The Mac cannot connect a host (SKY-1265), so that advice would lead nowhere.
    return f"{message} Connect {host} to raise the limit." if anonymous and not settings.local_mode else message


@dataclass(frozen=True)
class RepoSnapshot:
    """A repository tree fetched at one commit, ready to ship into a sandbox."""

    commit: str
    archive: Path
    readonly_paths: tuple[str, ...]
    size_bytes: int


def mac_git_advice() -> str:
    """Tell a Mac user how to give this Mac's own git access to GitHub.

    Returns:
        The advice sentence.
    """
    return (
        "Run gh auth login, or set up git credentials or an SSH key for github.com on this Mac, then try again."
        " Or run a local folder, or run this repository on the web."
    )


def github_token(engine: Any, username: str) -> str:
    """Return a usable token from the user's GitHub connection.

    Args:
        engine: SQLAlchemy engine holding the connector vault.
        username: Owner of the connection.

    Returns:
        The bearer token, refreshed when an OAuth token went stale.

    Raises:
        RepoFetchError: When GitHub is not connected or the link expired, and
            always on the Mac (``local_mode``), which holds no GitHub token.
    """
    if settings.local_mode:
        # The Mac uses its own git, gh or SSH, like Claude Code and Codex, and never a hosted token (SKY-1239).
        raise RepoFetchError(f"This Mac has no git access to GitHub. {mac_git_advice()}")
    try:
        return current_oauth_token(oauth_app(), ConnectorVault(engine), username)
    except DomainError as error:
        raise RepoFetchError("Connect GitHub again: the connection is missing or has expired.") from error


def resolve_commit(token: str | None, repository: str, branch: str | None) -> str:
    """Pin a branch, or the default branch, to its current commit.

    Args:
        token: GitHub token with read access to the repository; ``None``
            calls anonymously, which reaches public repositories only.
        repository: ``owner/name``.
        branch: Branch to pin; ``None`` picks the repository's default branch.

    Returns:
        The 40-character commit id.

    Raises:
        RepoRateLimitError: When GitHub's rate limit stops the lookup.
        RepoFetchError: When GitHub refuses the lookup; a 404 for a GitHub
            App user token carries the App install URL.
    """
    headers = _headers(token)
    try:
        if branch is None:
            branch = str(
                get_json(f"{API_URL}/repos/{repository}", provider=PROVIDER, headers=headers)["default_branch"]
            )
        url = f"{API_URL}/repos/{repository}/commits/{quote(branch, safe='')}"
        return str(get_json(url, provider=PROVIDER, headers=headers)["sha"])
    except DomainError as error:
        if error.code == "connectors.rate_limited":
            raise RepoRateLimitError(rate_limit_message("GitHub", not token)) from error
        message = f"GitHub could not find {repository} at '{branch or 'its default branch'}'."
        install_url = app_install_url()
        # An App user token (``ghu_``) sees only the repositories the App is installed on,
        # so a 404 often means a missing install; other tokens see every repository they may read.
        if token and token.startswith("ghu_") and install_url and error.code == "connectors.not_found":
            message = f"{message} If the repository exists, install the Skynet GitHub App on it: {install_url}"
        raise RepoFetchError(message) from error


def commit_summary(sha: Any, message: Any, date: Any) -> dict[str, Any] | None:
    """Shape one commit for the commit picker.

    Args:
        sha: The commit id from the host.
        message: The full commit message.
        date: The commit time as an ISO 8601 string.

    Returns:
        ``{"sha", "title", "date"}`` with the message's first line, or
        ``None`` when the host sent no usable id.
    """
    if not isinstance(sha, str) or not sha:
        return None
    title = message.strip().split("\n", 1)[0].strip() if isinstance(message, str) else ""
    return {"sha": sha, "title": title[:COMMIT_TITLE_MAX], "date": date if isinstance(date, str) else None}


def list_commits(token: str | None, repository: str, branch: str) -> list[dict[str, Any]]:
    """List the newest commits of a GitHub branch, newest first.

    Args:
        token: GitHub token with read access to the repository.
        repository: ``owner/name``.
        branch: Branch name; empty for the default branch.

    Returns:
        Up to :data:`COMMIT_LIMIT` summaries, see :func:`commit_summary`.
    """
    owner, name = _split_repo(repository)
    params: dict[str, Any] = {"per_page": COMMIT_LIMIT}
    if branch.strip():
        params["sha"] = branch.strip()
    body = get_json(f"{_repo_url(owner, name)}/commits", provider=PROVIDER, headers=_headers(token), params=params)
    commits = []
    for item in body if isinstance(body, list) else []:
        detail = item.get("commit") if isinstance(item, dict) else None
        detail = detail if isinstance(detail, dict) else {}
        committer = detail.get("committer") if isinstance(detail.get("committer"), dict) else {}
        summary = commit_summary(
            item.get("sha") if isinstance(item, dict) else None, detail.get("message"), committer.get("date")
        )
        if summary:
            commits.append(summary)
    return commits[:COMMIT_LIMIT]


def git_host(provider: str) -> tuple[str, str]:
    """Look up the clone origin and git user name of a repository host.

    Args:
        provider: ``github`` or ``gitlab``.

    Returns:
        ``(origin, user)``.

    Raises:
        RepoFetchError: When the provider is not a repository host.
    """
    try:
        return GIT_HOSTS[provider]
    except KeyError as error:
        raise RepoFetchError(f"'{provider}' is not a supported repository host.") from error


def git_auth_env(token: str | None, host: str = GITHUB_HOST, user: str = "x-access-token") -> dict[str, str]:
    """Build the environment that authenticates git and Git LFS against ``host``.

    Args:
        token: Host token; ``None`` for a public or local remote.
        host: Origin the header is scoped to, so other remotes never see it.
        user: Basic-auth user name the host expects with a token.

    Returns:
        Environment entries to add to every git command.
    """
    environment = {"GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    if token:
        basic = base64.b64encode(f"{user}:{token}".encode()).decode()
        environment.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"http.{host}/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
            }
        )
    return environment


def _git(arguments: list[str], cwd: Path, environment: dict[str, str], timeout: float = _GIT_TIMEOUT_SECONDS) -> str:
    """Run one git command and return its output.

    Args:
        arguments: Arguments after ``git``.
        cwd: Working directory.
        environment: Extra environment, the auth header included.
        timeout: The most seconds git may run.

    Returns:
        Standard output.

    Raises:
        RepoFetchError: When git fails; the message never carries the token.
    """
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            env={**os.environ, **environment},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RepoFetchError(f"git {arguments[0]} ran out of time.") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RepoFetchError(f"git {arguments[0]} failed: {detail[-1] if detail else 'no output'}")
    return result.stdout


def _list_tree(root: Path) -> bytes:
    """List every path of the fetched commit, within fixed limits of entries, bytes and time.

    A few KB of trees that name each other many times list as gigabytes, or keep git
    busy for hours with no output.

    Args:
        root: The repository, with the commit at ``FETCH_HEAD``.

    Returns:
        The NUL-separated rows of ``git ls-tree``. Bytes, because a path can hold any
        byte; the tar reader decodes its names in the same way.

    Raises:
        RepoFetchError: When a limit is passed, or git fails.
    """
    listing = bytearray()
    entries = 0
    expired = threading.Event()
    with subprocess.Popen(
        ["git", "ls-tree", "-r", "-z", "--full-tree", "FETCH_HEAD"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:

        def expire() -> None:
            """Stop git, which also ends the read below."""
            expired.set()
            process.kill()

        timer = threading.Timer(_LIST_TIMEOUT_SECONDS, expire)
        timer.start()
        try:
            while process.stdout is not None and (chunk := process.stdout.read(64 * 1024)):
                entries += chunk.count(b"\0")
                listing += chunk
                if entries > FOLDER_ENTRIES_MAX or len(listing) > _MAX_LIST_BYTES:
                    raise RepoFetchError("The repository has too many files for this check.")
            process.wait()
        finally:
            timer.cancel()
            process.kill()
    if expired.is_set():
        raise RepoFetchError("git ls-tree ran out of time.")
    if process.returncode != 0:
        raise RepoFetchError("git ls-tree failed.")
    return bytes(listing)


def commit_files(
    repository: str, commit: str, token: str | None, *, remote: str | None = None
) -> dict[str, tuple[str, str]]:
    """List what a GitHub commit holds, without its file contents.

    Args:
        repository: ``owner/name``.
        commit: The commit id.
        token: GitHub token; ``None`` for a public or local remote.
        remote: Fetch URL override, used by tests with a local repository.

    Returns:
        Each file, link and submodule: its git mode and its git object id.

    Raises:
        RepoFetchError: When the commit cannot be read, or lists too many files.
    """
    environment = git_auth_env(token)
    with tempfile.TemporaryDirectory(prefix="app-commit-") as folder:
        root = Path(folder)
        _git(["init", "--quiet", "--bare"], root, environment)
        _git(["remote", "add", "origin", remote or f"{GITHUB_HOST}/{repository}.git"], root, environment)
        fetch = ["fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", commit]
        _git(fetch, root, environment, _LIST_TIMEOUT_SECONDS)
        listing = _list_tree(root)
    files: dict[str, tuple[str, str]] = {}
    for row in listing.decode("utf-8", "surrogateescape").split("\0"):
        if row:
            meta, path = row.split("\t", 1)
            mode, _, object_id = meta.split(" ")
            files[path] = (mode, object_id)
    return files


def _uses_lfs(root: Path) -> bool:
    """Report whether any ``.gitattributes`` in the tree routes files through Git LFS.

    Args:
        root: Checkout root.

    Returns:
        Whether LFS content has to be fetched.
    """
    for attributes in root.rglob(".gitattributes"):
        if ".git" in attributes.relative_to(root).parts[:-1]:
            continue
        # A symlink could read a host file, and a FIFO would block the read; git ignores both too.
        if attributes.is_symlink() or not attributes.is_file():
            continue
        if "filter=lfs" in attributes.read_text(encoding="utf-8", errors="replace"):
            return True
    return False


def _names_lfs_server(root: Path, environment: dict[str, str]) -> bool:
    """Report whether the checkout's ``.lfsconfig`` sets its own LFS server.

    Args:
        root: Checkout root.
        environment: Git environment.

    Returns:
        Whether ``.lfsconfig`` is a regular file that sets ``lfs.url`` or a remote's ``lfsurl``.
    """
    config = root / ".lfsconfig"
    if config.is_symlink() or not config.is_file():
        return False
    try:
        _git(["config", "--file", ".lfsconfig", "--get-regexp", r"^(lfs\.url|remote\..*\.lfsurl)$"], root, environment)
    except RepoFetchError:
        return False
    return True


def _readonly_paths(root: Path, environment: dict[str, str], lfs: bool) -> tuple[str, ...]:
    """List the submodules and Git LFS files an agent may not change.

    Args:
        root: Checkout root with submodules initialized.
        environment: Git environment.
        lfs: Whether the repository uses Git LFS.

    Returns:
        Repository-relative paths, sorted.
    """
    submodules = _git(
        ["submodule", "foreach", "--recursive", "--quiet", 'echo "$displaypath"'], root, environment
    ).splitlines()
    lfs_files = _git(["lfs", "ls-files", "--name-only"], root, environment).splitlines() if lfs else []
    return tuple(sorted({path.strip() for path in [*submodules, *lfs_files] if path.strip()}))


def _without_git(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Drop git metadata so the tree ships as plain files.

    Args:
        member: Entry about to be archived.

    Returns:
        The entry, or ``None`` for ``.git`` folders and submodule ``.git`` files.
    """
    if ".git" in Path(member.name).parts:
        return None
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    return member


def fetch_snapshot(
    repository: str,
    commit: str,
    token: str | None,
    workdir: Path,
    *,
    remote: str | None = None,
    provider: str = "github",
) -> RepoSnapshot:
    """Clone ``repository`` at ``commit`` with submodules and LFS content, then pack the tree.

    Args:
        repository: ``owner/name``.
        commit: The pinned 40-character commit id.
        token: Host token; ``None`` for a public or local remote.
        workdir: Empty parent-owned folder the clone and archive go in.
        remote: Clone URL override, used by tests with a local repository.
        provider: Repository host, see :data:`GIT_HOSTS`.

    Returns:
        The packed snapshot.

    Raises:
        RepoFetchError: When the clone fails, LFS content cannot be fetched,
            or the packed tree is larger than the limit.
    """
    origin, user = git_host(provider)
    # A hostile repository can name a local path as a submodule and copy a host
    # repository into the snapshot (CVE-2022-39253, SKY-1250). Only a local test remote may.
    local = remote is not None and remote.startswith("file://")
    return clone_snapshot(
        commit,
        workdir,
        remote or f"{origin}/{repository}.git",
        git_auth_env(token, origin, user),
        allow_local_submodules=local,
        lfs_url=None if local else f"{origin}/{repository}.git/info/lfs",
        token_owner=repository.split("/")[0],
        api_token=token,
        provider=provider,
    )


def clone_snapshot(
    commit: str,
    workdir: Path,
    remote: str,
    environment: dict[str, str],
    *,
    lfs_url: str | None,
    allow_local_submodules: bool = False,
    github_submodules_only: bool = False,
    github_repository: str | None = None,
    token_owner: str | None = None,
    api_token: str | None = None,
    provider: str = "github",
) -> RepoSnapshot:
    """Clone ``remote`` at ``commit`` with a ready git environment, then pack the tree.

    The Mac's own git access (SKY-1249) calls this with its own environment
    instead of a token one.

    Args:
        commit: The pinned 40-character commit id.
        workdir: Empty parent-owned folder the clone and archive go in.
        remote: The clone URL.
        environment: The git environment for every git command.
        lfs_url: The only Git LFS endpoint the clone may contact, or ``None``
            to let the repository's ``.lfsconfig`` choose. Only a local test
            remote passes ``None``.
        allow_local_submodules: Whether a submodule may point at a path on this
            machine. The Mac's own git passes ``False``: with the user's own
            credentials, a hostile repository could copy another repository from
            the Mac into the run.
        github_submodules_only: Whether every submodule must be a repository
            on github.com. The Mac's own git passes ``True``: its credentials
            reach every host and every repository the user can read, not only
            the one repository a token scopes.
        github_repository: ``owner/name`` on github.com of ``remote``, or
            ``None`` to read it from ``remote``. The Mac app's local clone
            (SKY-875) names no owner; its submodules then resolve against
            and come from this github.com repository.
        token_owner: The owner or top-level group on ``provider``
            whose repositories alone may use the credentials of ``environment``.
            Every other submodule clones with no credential at all. ``None``
            clones every submodule with ``environment``.
        api_token: Host token for the repository lookup of ``token_owner``'s submodules.
        provider: The host of ``remote`` and of ``token_owner``.

    Returns:
        The packed snapshot.

    Raises:
        RepoSubmoduleError: When ``github_submodules_only`` is set and a
            submodule points anywhere else, or when ``token_owner`` is set and
            a submodule outside that owner's repositories cannot be read without a credential.
        RepoFetchError: When the clone fails, LFS content cannot be fetched,
            or the packed tree is larger than the limit.
    """
    # A checkout that smudges LFS files would follow the repository's .lfsconfig; only the
    # pinned ``lfs pull`` below may fetch LFS content.
    environment = {**environment, "GIT_LFS_SKIP_SMUDGE": "1"}
    checkout = workdir / "checkout"
    checkout.mkdir(parents=True)
    _git(["init", "--quiet"], checkout, environment)
    _git(["remote", "add", "origin", remote], checkout, environment)
    _git(["fetch", "--quiet", "--depth", "1", "origin", commit], checkout, environment)
    _git(["-c", "advice.detachedHead=false", "checkout", "--quiet", "FETCH_HEAD"], checkout, environment)
    file_protocol = "always" if allow_local_submodules else "never"
    if github_submodules_only:
        if github_repository is not None and _host_submodule(remote, None) is None:
            # The local clone holds no submodule repositories, and git resolves a relative submodule URL
            # against origin; so origin names the github.com repository that the owner checks use.
            _git(["remote", "set-url", "origin", f"{GITHUB_HOST}/{github_repository}.git"], checkout, environment)
        repository = github_repository or _host_submodule(remote, None)
        owner = None if repository is None else repository.split("/")[0]
        # Each submodule's remote is also "origin", and the Mac clone's upload-pack override would reach
        # github.com over ssh, which refuses it (SKY-875). It belongs only to the reads from the clone.
        submodules = _without_config(environment, {"remote.origin.uploadpack", "remote.origin.receivepack"})
        _update_github_submodules(checkout, repository, owner, submodules, file_protocol)
    elif token_owner is not None:
        anonymous = _anonymous_env(workdir / "no-credentials")
        repository = _host_submodule(remote, None, provider)
        _update_owner_submodules(
            checkout, repository, token_owner, api_token, environment, anonymous, file_protocol, provider
        )
    else:
        _git(
            ["-c", f"protocol.file.allow={file_protocol}", "submodule", "update", "--init", "--recursive"],
            checkout,
            environment,
        )
    lfs = _uses_lfs(checkout)
    if lfs:
        if shutil.which("git-lfs") is None:
            raise RepoContentError("The repository uses Git LFS, which this server cannot fetch.")
        # A repository's .lfsconfig can point LFS at any store or host; a command-line
        # lfs.url wins over it (SKY-1250).
        pin = [] if lfs_url is None else ["-c", f"lfs.url={lfs_url}"]
        try:
            _git([*pin, "lfs", "pull"], checkout, environment)
        except RepoFetchError as error:
            if lfs_url is None or not _names_lfs_server(checkout, environment):
                raise
            raise RepoContentError(
                f"{error} The repository's .lfsconfig names another LFS server. Skynet ignores it "
                f"and fetches LFS files only from {lfs_url}, so put the LFS files there."
            ) from error
    readonly = _readonly_paths(checkout, environment, lfs)
    archive = workdir / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for entry in sorted(checkout.iterdir()):
            packed.add(entry, arcname=entry.name, filter=_without_git)
    shutil.rmtree(checkout, ignore_errors=True)
    size = archive.stat().st_size
    if size > MAX_ARCHIVE_BYTES:
        archive.unlink()
        raise RepoContentError(f"The repository is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB compressed.")
    return RepoSnapshot(commit=commit, archive=archive, readonly_paths=readonly, size_bytes=size)


def _host_submodule(url: str, parent: str | None, provider: str = "github") -> str | None:
    """Resolve a submodule URL to a repository path on ``provider``'s host.

    Args:
        url: The URL from ``.gitmodules``.
        parent: Path of the repository that holds the submodule, or ``None``
            when it is not on that host.
        provider: The repository host, see :data:`_SUBMODULE_HOSTS`.

    Returns:
        The path, like ``owner/name``, or ``None`` when the URL can point anywhere else.
    """
    if url.startswith(("./", "../")):
        if parent is None:
            return None
        # git resolves a relative URL against the parent's URL as if it were a folder, and
        # does not stop at the host: one ``../`` more than the parent has segments removes
        # the host. So only 1 up to that many leading ``../`` keep the URL on the host.
        segments = parent.split("/")
        parts = url.split("/")
        while parts and parts[0] == ".":
            parts.pop(0)
        climb = 0
        while parts and parts[0] == "..":
            parts.pop(0)
            climb += 1
        if not 1 <= climb <= len(segments):
            return None
        path = "/".join([*segments[: len(segments) - climb], *parts])
    else:
        host = re.escape(_SUBMODULE_HOSTS[provider])
        prefix = re.match(rf"https://{host}/|git@{host}:|ssh://git@{host}/", url)
        if prefix is None:
            return None
        # git drops one trailing slash from a URL, not more.
        path = url[prefix.end() :].removesuffix("/")
    parts = path.removesuffix(".git").split("/")
    if not 2 <= len(parts) <= _MAX_PATH_SEGMENTS[provider] or not all(
        _PATH_SEGMENT.fullmatch(part) and part not in {".", ".."} for part in parts
    ):
        return None
    return "/".join(parts)


def _gitmodules(root: Path, environment: dict[str, str]) -> dict[str, dict[str, str]]:
    """Read the ``url`` and ``path`` of each submodule in ``.gitmodules``.

    Args:
        root: The checkout that holds ``.gitmodules``.
        environment: Git environment.

    Returns:
        Submodule name to its ``url`` and ``path`` fields.
    """
    entries: dict[str, dict[str, str]] = {}
    # --null keeps a value with a line break from posing as a second entry.
    for record in _git(["config", "--file", ".gitmodules", "--null", "--list"], root, environment).split("\0"):
        key, _, value = record.partition("\n")
        name, _, field = key.removeprefix("submodule.").rpartition(".")
        if key.startswith("submodule.") and field in {"url", "path"}:
            entries.setdefault(name, {})[field] = value
    return entries


def _anonymous_env(home: Path) -> dict[str, str]:
    """Build a git environment that holds no credential of the user or of Skynet.

    Args:
        home: An empty folder to create and use as ``HOME``, so no ``.netrc`` or user git config is read.

    Returns:
        The environment: no auth header, no credential helper, no askpass and no SSH.
    """
    home.mkdir(parents=True, exist_ok=True)
    return {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        # An empty GIT_ASKPASS also stops git from trying SSH_ASKPASS.
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        # SSH would sign in with the machine's SSH agent or keys.
        "GIT_CONFIG_KEY_1": "protocol.ssh.allow",
        "GIT_CONFIG_VALUE_1": "never",
    }


def _owner_repository(token: str | None, repository: str, owner: str, provider: str) -> str | None:
    """Return the repository's current path when the host API says ``owner`` holds it.

    A host serves a moved repository at its old path: GitHub with a redirect that git
    follows with the auth header, GitLab with no redirect at all. So the path as written
    does not prove the owner.

    Args:
        token: Host token, or ``None`` for an anonymous lookup.
        repository: The path as the submodule URL writes it.
        owner: The run's owner or top-level group on the host.
        provider: The repository host.

    Returns:
        The current path, or ``None`` when the lookup fails or another owner holds it.
    """
    if provider == "github":
        url, field, headers = _repo_url(*repository.split("/")), "full_name", _headers(token)
    else:
        template, field = _REPOSITORY_APIS[provider]
        url = template.format(quote(repository, safe=""))
        headers = {"Accept": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    try:
        body = get_json(url, provider=provider, headers=headers)
    except DomainError:
        return None
    name = body.get(field) if isinstance(body, dict) else None
    host = _SUBMODULE_HOSTS[provider]
    current = _host_submodule(f"https://{host}/{name}", None, provider) if isinstance(name, str) else None
    if current is None or current.split("/")[0].lower() != owner.lower():
        return None
    return current


def _update_owner_submodules(
    root: Path,
    repository: str | None,
    owner: str,
    token: str | None,
    environment: dict[str, str],
    anonymous: dict[str, str],
    file_protocol: str,
    provider: str,
) -> None:
    """Check out the submodules level by level, with credentials only for the run owner's repositories.

    A submodule on the host clones from its HTTPS URL there, so an SSH form of the URL
    cannot carry the credentials elsewhere (SKY-1252, SKY-1256). A host serves a moved
    repository at its old path, so a signed-in clone uses the current path that the host
    API names, see :func:`_owner_repository`, and follows no redirect.

    Args:
        root: The checkout that holds the submodules.
        repository: Path of that checkout on the host, or ``None``.
        owner: The run's owner or top-level group on the host.
        token: Host token for the repository lookup.
        environment: Git environment with the run's credentials.
        anonymous: Git environment with no credential, see :func:`_anonymous_env`.
        file_protocol: The ``protocol.file.allow`` value.
        provider: The repository host.

    Raises:
        RepoSubmoduleError: When a submodule outside the owner's repositories cannot be read without a
            credential, or when two submodules share one path.
    """
    if not (root / ".gitmodules").is_file():
        return
    origin = git_host(provider)[0]
    gitlinks = {
        line.partition("\t")[2]
        for line in _git(["ls-files", "--stage", "-z"], root, environment).split("\0")
        if line.startswith("160000 ")
    }
    entries = _gitmodules(root, environment)
    paths = [entry.get("path", name).strip("/") for name, entry in entries.items()]
    # git maps a path to one of the names that share it, maybe not the one checked here.
    shared = next((path for path in paths if paths.count(path) > 1), None)
    if shared is not None:
        raise RepoSubmoduleError(
            f"The submodule path '{shared}' appears more than once in .gitmodules. Give each submodule its own path."
        )
    resolved: dict[str, str | None] = {}
    for name, entry in entries.items():
        path, url = entry.get("path", name).strip("/"), entry.get("url", "")
        if path not in gitlinks:
            continue
        submodule = _host_submodule(url, repository, provider)
        current = None
        if submodule is not None and submodule.split("/")[0].lower() == owner.lower():
            current = _owner_repository(token, submodule, owner, provider)
        signed_in = current is not None
        # A path like ``l*`` is a pathspec that also matches other submodules unless read literally.
        _git(["--literal-pathspecs", "submodule", "init", "--", path], root, environment)
        if current or submodule:
            _git(["config", f"submodule.{name}.url", f"{origin}/{current or submodule}.git"], root, environment)
        try:
            no_redirect = ["-c", "http.followRedirects=false"] if signed_in else []
            _git(
                [
                    "-c",
                    f"protocol.file.allow={file_protocol}",
                    *no_redirect,
                    "--literal-pathspecs",
                    "submodule",
                    "update",
                    "--",
                    path,
                ],
                root,
                environment if signed_in else anonymous,
            )
        except RepoFetchError as error:
            if signed_in:
                raise
            raise RepoSubmoduleError(
                f"The submodule '{path}' points at {url}. {label(provider)} does not confirm it as a repository "
                f"of {owner}, so Skynet fetches it without your sign-in, and it cannot be read that way. "
                f"Make it public, or move it to {owner}. ({error})"
            ) from error
        resolved[path] = current or submodule
    for path, submodule in resolved.items():
        _update_owner_submodules(root / path, submodule, owner, token, environment, anonymous, file_protocol, provider)


def _without_config(environment: dict[str, str], keys: set[str]) -> dict[str, str]:
    """Return the git environment without the ``GIT_CONFIG_*`` entries for these keys.

    Args:
        environment: Git environment with ``GIT_CONFIG_COUNT`` entries, or none.
        keys: The config keys to drop.

    Returns:
        A new environment with the other entries renumbered.
    """
    count = int(environment.get("GIT_CONFIG_COUNT", "0"))
    pairs = [
        (environment[f"GIT_CONFIG_KEY_{index}"], environment[f"GIT_CONFIG_VALUE_{index}"]) for index in range(count)
    ]
    kept = [(key, value) for key, value in pairs if key not in keys]
    numbered = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
    result = {name: value for name, value in environment.items() if not name.startswith(numbered)}
    if kept:
        result["GIT_CONFIG_COUNT"] = str(len(kept))
    for index, (key, value) in enumerate(kept):
        result[f"GIT_CONFIG_KEY_{index}"] = key
        result[f"GIT_CONFIG_VALUE_{index}"] = value
    return result


def _update_github_submodules(
    root: Path, repository: str | None, owner: str | None, environment: dict[str, str], file_protocol: str
) -> None:
    """Check out the submodules level by level, and refuse any outside the run owner's github.com repositories.

    Args:
        root: The checkout that holds the submodules.
        repository: ``owner/name`` of that checkout on github.com, or ``None``.
        owner: The github.com owner of the run's repository, or ``None``.
        environment: Git environment.
        file_protocol: The ``protocol.file.allow`` value.

    Raises:
        RepoSubmoduleError: When a submodule points anywhere but a github.com
            repository of ``owner``.
    """
    if not (root / ".gitmodules").is_file():
        return
    entries = _gitmodules(root, environment)
    resolved = {}
    for name, entry in entries.items():
        url = entry.get("url", "")
        submodule = _host_submodule(url, repository)
        if submodule is None:
            raise RepoSubmoduleError(
                f"The submodule '{entry.get('path', name)}' points at {url}. "
                "A run that uses this Mac's git fetches submodules only from github.com."
            )
        # The Mac's credentials can read every repository the user can; a submodule of
        # another owner could copy a private repository into the run (SKY-1249).
        if owner is None or submodule.split("/")[0].lower() != owner.lower():
            raise RepoSubmoduleError(
                f"The submodule '{entry.get('path', name)}' points at {url}. "
                "A run that uses this Mac's git fetches submodules only from the github.com "
                "owner of the run's repository."
            )
        resolved[entry.get("path", name).strip("/")] = submodule
    _git(["-c", f"protocol.file.allow={file_protocol}", "submodule", "update", "--init"], root, environment)
    # Recurse only into the paths git checked out: a .gitmodules path with no gitlink can name any folder.
    checked_out = _git(["submodule", "foreach", "--quiet", 'echo "$sm_path"'], root, environment).splitlines()
    for path in checked_out:
        if path.strip("/") not in resolved:
            raise RepoSubmoduleError(f"The submodule '{path}' has no URL that this Mac's git can check.")
        _update_github_submodules(root / path, resolved[path.strip("/")], owner, environment, file_protocol)


def commit_diff(
    repository: str,
    base: str,
    commit: str,
    token: str | None,
    workdir: Path,
    *,
    remote: str | None = None,
    provider: str = "github",
    git_env: Mapping[str, str] | None = None,
) -> str:
    """Fetch ``base`` and ``commit`` and return the binary diff between them.

    Args:
        repository: ``owner/name``.
        base: The pinned commit the diff starts from.
        commit: A commit that descends from ``base``.
        token: Host token; ``None`` for a public or local remote.
        workdir: Empty parent-owned folder the fetch goes in.
        remote: Clone URL override, used by tests with a local repository,
            and the Mac's own git access with ``git_env``.
        provider: Repository host, see :data:`GIT_HOSTS`.
        git_env: The git environment of the Mac's own git access, used instead
            of ``token``; ``None`` uses ``token``.

    Returns:
        The output of ``git diff --binary base commit``, with every byte kept.

    Raises:
        RepoFetchError: When a commit cannot be fetched, or ``commit`` does not
            descend from ``base``.
        UnicodeDecodeError: When the diff changes a text file that is not UTF-8.
    """
    origin, user = git_host(provider)
    environment = dict(git_env) if git_env is not None else git_auth_env(token, origin, user)
    checkout = workdir / "diff"
    checkout.mkdir(parents=True)
    try:
        _git(["init", "--quiet"], checkout, environment)
        _git(["remote", "add", "origin", remote or f"{origin}/{repository}.git"], checkout, environment)
        _git(["fetch", "--quiet", "origin", base, commit], checkout, environment)
        try:
            _git(["merge-base", "--is-ancestor", base, commit], checkout, environment)
        except RepoFetchError:
            raise RepoFetchError(f"Commit {commit} does not descend from the pinned base {base}.") from None
        # Text mode would turn each CR into LF; the file keeps the commit's exact bytes.
        # The pinned options stop server git config from changing the patch text.
        patch = checkout / ".git" / "candidate.patch"
        _git(
            [
                "diff",
                "--binary",
                "--no-renames",
                "--no-color",
                "--no-ext-diff",
                "--no-textconv",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                f"--output={patch}",
                base,
                commit,
            ],
            checkout,
            environment,
        )
        return patch.read_bytes().decode("utf-8")
    finally:
        shutil.rmtree(checkout, ignore_errors=True)


def patched_repo_zip(
    repository: str,
    commit: str,
    patch: str,
    token: str | None,
    workdir: Path,
    *,
    remote: str | None = None,
    provider: str = "github",
    drafts: Mapping[str, str] | None = None,
    readonly_paths: Iterable[str] = (),
    git_env: Mapping[str, str] | None = None,
) -> Path:
    """Clone ``repository`` at ``commit``, write the draft files, apply ``patch`` and zip the resulting tree.

    Submodules and Git LFS content are left out: the zip is the files a run's
    versions can change, not a working checkout.

    Args:
        repository: ``owner/name``.
        commit: The pinned commit id.
        patch: A unified diff against ``commit``; empty for the commit as is.
        token: Host token; ``None`` for a public or local remote.
        workdir: Empty folder the clone and zip go in.
        remote: Clone URL override, used by tests with a local repository.
        provider: Repository host, see :data:`GIT_HOSTS`.
        drafts: The run's ``draft_files``, which the patch was made against; ``None`` for none.
        readonly_paths: The run's submodule and Git LFS paths, which a draft cannot change.
        git_env: The git environment of the Mac's own git access, used instead
            of ``token`` (SKY-1259); ``None`` uses ``token``.

    Returns:
        The zip, its entries under one ``<name>/`` folder.

    Raises:
        RepoFetchError: When the clone fails, a draft file cannot be written,
            the patch does not apply, or the zip is larger than the limit.
    """
    origin, user = git_host(provider)
    environment = dict(git_env) if git_env is not None else git_auth_env(token, origin, user)
    checkout = workdir / "checkout"
    checkout.mkdir(parents=True)
    _git(["init", "--quiet"], checkout, environment)
    _git(["remote", "add", "origin", remote or f"{origin}/{repository}.git"], checkout, environment)
    _git(["fetch", "--quiet", "--depth", "1", "origin", commit], checkout, environment)
    _git(["-c", "advice.detachedHead=false", "checkout", "--quiet", "FETCH_HEAD"], checkout, environment)
    try:
        write_to_checkout(checkout, drafts, readonly_paths)
    except DraftFileError as error:
        raise RepoFetchError(f"A draft file of the run cannot be written: {error}") from None
    if patch.strip():
        patch_file = workdir / "version.patch"
        patch_file.write_text(patch if patch.endswith("\n") else patch + "\n", encoding="utf-8")
        _git(["apply", "--whitespace=nowarn", str(patch_file)], checkout, environment)
    folder = repository.rsplit("/", 1)[-1]
    archive = workdir / f"{folder}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as packed:
        for path in sorted(checkout.rglob("*")):
            relative = path.relative_to(checkout)
            if ".git" in relative.parts or path.is_symlink() or not path.is_file():
                continue
            packed.write(path, f"{folder}/{relative.as_posix()}")
    shutil.rmtree(checkout, ignore_errors=True)
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        archive.unlink()
        raise RepoFetchError(f"The repository is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB compressed.")
    return archive
