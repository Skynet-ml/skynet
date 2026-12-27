"""Tests for fetching a repository at one commit and packing its tree."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from ...api.errors import DomainError
from ...config import settings
from ...storage.models import Base
from .. import github, github_repo, oauth, transport
from ..github_repo import (
    GITHUB_HOST,
    RepoContentError,
    RepoFetchError,
    RepoRateLimitError,
    RepoSubmoduleError,
    RepoTooLargeError,
    clone_snapshot,
    commit_diff,
    commit_readable,
    commit_summary,
    fetch_snapshot,
    git_auth_env,
    github_token,
    list_commits,
    patched_repo_zip,
    resolve_commit,
)
from ..vault import ConnectorVault

_APP_LFS = "https://github.com/acme/app.git/info/lfs"
_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _git(cwd: Path, *arguments: str) -> str:
    """Run git in a fixture repository.

    Args:
        cwd: Repository root.
        *arguments: Arguments after ``git``.

    Returns:
        Standard output, stripped.
    """
    return subprocess.run([*_GIT, *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _repository(root: Path, files: dict[str, str]) -> tuple[Path, str]:
    """Create a committed repository that serves any commit by id.

    Args:
        root: Folder to create.
        files: Relative path to text.

    Returns:
        The repository and its head commit.
    """
    root.mkdir(parents=True)
    _git(root, "init", "--quiet")
    _git(root, "config", "uploadpack.allowAnySHA1InWant", "true")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


def test_fetch_packs_the_pinned_tree_with_submodules_and_marks_them_read_only(tmp_path: Path) -> None:
    """Fetch the exact commit, include submodule files, strip git metadata, and list the submodule."""
    library, _ = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    app, first = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    _git(app, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", f"file://{library}", "vendor/lib")
    _git(app, "commit", "--quiet", "-m", "submodule")
    pinned = _git(app, "rev-parse", "HEAD")
    (app / "src/app.py").write_text("x = 2\n")
    _git(app, "commit", "--quiet", "-am", "later")

    snapshot = fetch_snapshot("acme/app", pinned, None, tmp_path / "work", remote=f"file://{app}")

    assert snapshot.commit == pinned != first
    assert snapshot.readonly_paths == ("vendor/lib",)
    with tarfile.open(snapshot.archive) as packed:
        names = set(packed.getnames())
        assert packed.extractfile("src/app.py").read() == b"x = 1\n"
    assert "vendor/lib/lib.py" in names
    assert not any(".git" in Path(name).parts for name in names)
    assert not (tmp_path / "work" / "checkout").exists()


def _app_with_submodule(root: Path, url: str, library_commit: str) -> str:
    """Create an app whose ``.gitmodules`` points the submodule ``lib`` at ``url``.

    Args:
        root: Folder to create.
        url: The submodule URL, written as is.
        library_commit: The commit the gitlink pins.

    Returns:
        The app's head commit.
    """
    app, _ = _repository(
        root, {"main.py": "x = 1\n", ".gitmodules": f'[submodule "lib"]\n\tpath = lib\n\turl = {url}\n'}
    )
    _git(app, "update-index", "--add", "--cacheinfo", f"160000,{library_commit},lib")
    _git(app, "commit", "--quiet", "-m", "submodule")
    return _git(app, "rev-parse", "HEAD")


def _github_rewrites(app: Path, library: Path) -> dict[str, str]:
    """Map the github.com URLs of ``acme/app`` and ``acme/lib`` to the local fixture repositories.

    Args:
        app: The app repository.
        library: The library repository.

    Returns:
        A git environment that rewrites the URLs and allows the file protocol.
    """
    pairs = [
        (f"url.file://{app}.insteadOf", "https://github.com/acme/app.git"),
        (f"url.file://{app}.insteadOf", "ssh://git@github.com/acme/app.git"),
        (f"url.file://{library}.insteadOf", "https://github.com/acme/lib.git"),
        (f"url.file://{library}.insteadOf", "git@github.com:acme/lib.git"),
        (f"url.file://{library}.insteadOf", "https://github.com/ACME/lib.git"),
        (f"url.file://{library}.insteadOf", "ssh://git@github.com/acme/lib.git"),
    ]
    environment = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for index, (key, value) in enumerate(pairs):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    return environment


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/lib.git",
        "git@github.com:acme/lib.git",
        "ssh://git@github.com/acme/lib.git",
        "../lib.git",
        "https://github.com/ACME/lib.git",
    ],
)
def test_a_github_only_clone_accepts_a_github_submodule(tmp_path: Path, url: str) -> None:
    """Clone a submodule on github.com, in the HTTPS, SSH or relative form, when only github.com is allowed.

    Args:
        tmp_path: Scratch folder.
        url: The submodule URL.
    """
    library, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", url, library_commit)

    snapshot = clone_snapshot(
        pinned,
        tmp_path / "work",
        "https://github.com/acme/app.git",
        _github_rewrites(tmp_path / "app", library),
        lfs_url=_APP_LFS,
        allow_local_submodules=True,
        github_submodules_only=True,
    )

    assert snapshot.readonly_paths == ("lib",)
    with tarfile.open(snapshot.archive) as packed:
        library_file = packed.extractfile("lib/lib.py")
        assert library_file is not None
        assert library_file.read() == b"LIB = 1\n"


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/acme/lib.git",
        "https://acme-user@github.com/acme/lib.git",
        "https://evil.example?@github.com/acme/lib.git",
    ],
)
def test_a_github_only_clone_refuses_a_submodule_on_another_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """Refuse a submodule on another host, or with a user name, before git fetches anything for it.

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Sets a dead proxy, so a clone that the check misses reaches no real host.
        url: The submodule URL.
    """
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    library, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", url, library_commit)

    with pytest.raises(RepoSubmoduleError, match=rf"'lib' points at {re.escape(url)}.*github\.com"):
        clone_snapshot(
            pinned,
            tmp_path / "work",
            "https://github.com/acme/app.git",
            _github_rewrites(tmp_path / "app", library),
            lfs_url=_APP_LFS,
            allow_local_submodules=True,
            github_submodules_only=True,
        )


def test_a_github_only_clone_refuses_a_nested_submodule_on_another_host(tmp_path: Path) -> None:
    """Check every submodule level: a github.com submodule cannot bring in one from another host.

    Args:
        tmp_path: Scratch folder.
    """
    _, deep_commit = _repository(tmp_path / "deep", {"deep.py": "DEEP = 1\n"})
    library_commit = _app_with_submodule(tmp_path / "library", "https://gitlab.com/acme/deep.git", deep_commit)
    pinned = _app_with_submodule(tmp_path / "app", "https://github.com/acme/lib.git", library_commit)

    with pytest.raises(RepoSubmoduleError, match=r"'lib' points at https://gitlab\.com/acme/deep\.git"):
        clone_snapshot(
            pinned,
            tmp_path / "work",
            "https://github.com/acme/app.git",
            _github_rewrites(tmp_path / "app", tmp_path / "library"),
            lfs_url=_APP_LFS,
            allow_local_submodules=True,
            github_submodules_only=True,
        )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/acme/lib.git", "acme/lib"),
        ("https://github.com/acme/lib", "acme/lib"),
        ("git@github.com:acme/lib.git", "acme/lib"),
        ("../lib.git", "acme/lib"),
        ("../../other/lib", "other/lib"),
        ("./lib", None),
        ("../../../lib", None),
        ("../../../evil.com/y", None),
        ("../../../evil.com/y.git", None),
        ("../../../../evil.com/y", None),
        ("../../evil.com", None),
        ("./../lib.git", "acme/lib"),
        ("https://github.com/acme/lib/", "acme/lib"),
        ("git@github.com:acme/lib/", "acme/lib"),
        ("https://github.com/acme/lib//", None),
        ("git@github.com:acme/lib//", None),
        ("https://github.com/acme/..", None),
        ("https://github.com/../lib", None),
        ("../../x/..", None),
        ("./.", None),
        ("././.", None),
        ("../other/../lib", None),
        ("../../other/./lib", None),
        ("../lib/extra", None),
        ("..//lib", None),
        ("../..//lib", None),
        ("https://gitlab.com/acme/lib.git", None),
        ("https://github.com.example.com/acme/lib.git", None),
        ("https://github.com@example.com/acme/lib.git", None),
        ("https://acme-user@github.com/acme/lib.git", None),
        ("https://evil.example?@github.com/acme/lib.git", None),
        ("https://evil.example#@github.com/acme/lib.git", None),
        ("https://evil.example\\@github.com/acme/lib.git", None),
        ("ssh://git@github.com/acme/lib.git", "acme/lib"),
        ("ssh://git@github.com/acme/lib/", "acme/lib"),
        ("ssh://git@github.com:2222/acme/lib.git", None),
        ("ssh://git@github.com:22/acme/lib.git", None),
        ("ssh://evil@github.com/acme/lib.git", None),
        ("ssh://github.com/acme/lib.git", None),
        ("ssh://git@evil.com/acme/lib.git", None),
        ("ssh://git@github.com.evil.com/acme/lib.git", None),
        ("ssh://git@github.com/acme/lib/extra", None),
        ("http://github.com/acme/lib.git", None),
        ("file:///Users/me/private", None),
        ("/Users/me/private", None),
        ("https://github.com/acme/lib/extra", None),
        ("https://github.com/acme/../lib", None),
        ("https://github.com/acme/lib.git?x=1", None),
    ],
)
def test_github_submodule_accepts_only_github_com_repositories(url: str, expected: str | None) -> None:
    """Resolve a submodule URL to ``owner/name`` on github.com, or refuse it.

    Args:
        url: The submodule URL.
        expected: The repository, or ``None`` for a refusal.
    """
    assert github_repo._host_submodule(url, "acme/app") == expected


@pytest.mark.parametrize("remote", ["https://github.com/acme/app.git", "git@github.com:acme/app.git"])
def test_a_relative_submodule_cannot_climb_past_the_host(remote: str) -> None:
    """Refuse extra ``../`` parts, which git does not stop at the host, for an HTTPS or SSH parent.

    Args:
        remote: The superproject's clone URL.
    """
    parent = github_repo._host_submodule(remote, None)

    assert parent == "acme/app"
    assert github_repo._host_submodule("../../../evil.com/y", parent) is None
    assert github_repo._host_submodule("../../other/lib.git", parent) == "other/lib"


def test_a_github_only_clone_refuses_a_relative_submodule_that_leaves_github(tmp_path: Path) -> None:
    """Refuse ``../../../localhost/y``: git would resolve it to ``https://localhost/y``.

    Args:
        tmp_path: Scratch folder.
    """
    library, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", "../../../localhost/y", library_commit)

    with pytest.raises(RepoSubmoduleError, match=r"'lib' points at \.\./\.\./\.\./localhost/y"):
        clone_snapshot(
            pinned,
            tmp_path / "work",
            "https://github.com/acme/app.git",
            _github_rewrites(tmp_path / "app", library),
            lfs_url=_APP_LFS,
            allow_local_submodules=True,
            github_submodules_only=True,
        )


@pytest.mark.parametrize("url", ["https://github.com/other-owner/private", "../../other-owner/private"])
def test_a_github_only_clone_refuses_a_submodule_of_another_owner(tmp_path: Path, url: str) -> None:
    """Refuse a submodule of another github.com owner: the Mac's credentials may read that owner's private repositories.

    Args:
        tmp_path: Scratch folder.
        url: A submodule URL on github.com under another owner.
    """
    library, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", url, library_commit)

    with pytest.raises(
        RepoSubmoduleError, match=r"'lib' points at .*other-owner/private.*owner of the run's repository"
    ):
        clone_snapshot(
            pinned,
            tmp_path / "work",
            "https://github.com/acme/app.git",
            _github_rewrites(tmp_path / "app", library),
            lfs_url=_APP_LFS,
            allow_local_submodules=True,
            github_submodules_only=True,
        )
    assert not (tmp_path / "work" / "checkout" / "lib" / "lib.py").exists()


def test_lfs_detection_skips_a_gitattributes_that_is_not_a_regular_file(tmp_path: Path) -> None:
    """A symlinked or special ``.gitattributes`` is never read: it could point at a host file or block the read.

    Args:
        tmp_path: Scratch folder.
    """
    outside = tmp_path / "outside"
    outside.write_text("* filter=lfs diff=lfs merge=lfs -text\n")
    root = tmp_path / "checkout"
    (root / "pipe").mkdir(parents=True)
    (root / ".gitattributes").symlink_to(outside)
    os.mkfifo(root / "pipe" / ".gitattributes")

    assert github_repo._uses_lfs(root) is False


def test_a_relative_submodule_needs_a_github_superproject() -> None:
    """Refuse a relative submodule URL when the superproject itself is not on github.com."""
    assert github_repo._host_submodule("../lib.git", None) is None


@pytest.mark.parametrize("style", ["url", "path"])
def test_fetch_refuses_a_submodule_that_names_a_local_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, style: str
) -> None:
    """Refuse a submodule with a local path when the clone comes from a host (SKY-1250, CVE-2022-39253)."""
    library, _ = _repository(tmp_path / "library", {"secret.txt": "private\n"})
    app, _ = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    url = f"file://{library}" if style == "url" else str(library)
    _git(app, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", url, "vendor/lib")
    _git(app, "commit", "--quiet", "-m", "submodule")
    pinned = _git(app, "rev-parse", "HEAD")
    # Serve the host URL from the local fixture, so the clone takes the production (non-test) remote path.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.file://{app}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/app.git")

    with pytest.raises(RepoFetchError, match="clone 'vendor/lib'"):
        fetch_snapshot("acme/app", pinned, None, tmp_path / "work")


@pytest.mark.skipif(shutil.which("git-lfs") is None, reason="git-lfs is not installed, so the LFS pull cannot run.")
@pytest.mark.parametrize("form", ["lfs-url", "lfs-path", "origin-lfsurl"])
def test_fetch_ignores_a_repository_lfs_url_that_names_a_local_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """Never read LFS objects from a host store that ``.lfsconfig`` names (SKY-1250)."""
    secret = b"host secret\n"
    oid = hashlib.sha256(secret).hexdigest()
    store, _ = _repository(tmp_path / "store", {"readme.txt": "store\n"})
    objects = store / ".git" / "lfs" / "objects" / oid[:2] / oid[2:4]
    objects.mkdir(parents=True)
    (objects / oid).write_bytes(secret)
    config = {
        "lfs-url": f"[lfs]\n\turl = file://{store}\n",
        "lfs-path": f"[lfs]\n\turl = {store}\n",
        "origin-lfsurl": f'[remote "origin"]\n\tlfsurl = file://{store}\n',
    }[form]
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(secret)}\n"
    app, pinned = _repository(
        tmp_path / "app",
        {".gitattributes": "s.bin filter=lfs diff=lfs merge=lfs -text\n", ".lfsconfig": config, "s.bin": pointer},
    )
    # Serve the host URL from the local fixture, so the clone takes the production (non-test) remote path.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.file://{app}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/acme/app.git")

    # The forced lfs.url wins, and the insteadOf rewrite keeps it off the network.
    with pytest.raises(RepoFetchError, match=r"fetch some objects from 'file://.*/app/info/lfs'"):
        fetch_snapshot("acme/app", pinned, None, tmp_path / "work")


@pytest.mark.skipif(shutil.which("git-lfs") is None, reason="git-lfs is not installed, so the LFS pull cannot run.")
@pytest.mark.parametrize("pin", [_APP_LFS, "ssh://git@github.com/acme/app.git"])
@pytest.mark.parametrize(
    "config",
    [
        "[lfs]\n\turl = https://lfs.example.com/acme/x\n",
        "[lfs]\n\turl = ssh://git@lfs.example.com/acme/x.git\n",
        '[remote "origin"]\n\tlfsurl = ssh://git@lfs.example.com/acme/x.git\n',
    ],
)
def test_a_mac_git_clone_keeps_lfs_on_the_runs_own_repository(tmp_path: Path, pin: str, config: str) -> None:
    """A ``.lfsconfig`` on another host loses to the pinned endpoint of the run's repository (SKY-1249).

    The Mac's own git can sign in to any host, so LFS must never follow the repository's choice.

    Args:
        tmp_path: Scratch folder.
        pin: The HTTPS or SSH endpoint of ``acme/app`` on github.com.
        config: The hostile ``.lfsconfig``.
    """
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{'a' * 64}\nsize 7\n"
    app, pinned = _repository(
        tmp_path / "app",
        {".gitattributes": "s.bin filter=lfs diff=lfs merge=lfs -text\n", ".lfsconfig": config, "s.bin": pointer},
    )

    # The pin is rewritten to the local app, so a pull that obeyed it fails there and never on lfs.example.com.
    with pytest.raises(RepoFetchError, match=r"file://.*/app") as raised:
        clone_snapshot(
            pinned,
            tmp_path / "work",
            "https://github.com/acme/app.git",
            _github_rewrites(app, tmp_path / "none"),
            lfs_url=pin,
            allow_local_submodules=False,
            github_submodules_only=True,
        )
    assert "lfs.example.com" not in str(raised.value)
    assert ".lfsconfig" in str(raised.value)
    assert isinstance(raised.value, RepoContentError)


def test_fetch_failure_explains_without_leaking_the_token(tmp_path: Path) -> None:
    """Report a clone failure in plain words and never echo the credential."""
    with pytest.raises(RepoFetchError) as raised:
        fetch_snapshot("acme/app", "0" * 40, "ghp_supersecret", tmp_path / "work", remote=f"file://{tmp_path}/none")

    assert "ghp_supersecret" not in str(raised.value)


def test_auth_is_a_scoped_header_in_the_environment() -> None:
    """Send the token only to GitHub, through config the process list never shows."""
    environment = git_auth_env("ghp_supersecret")

    assert environment["GIT_CONFIG_KEY_0"] == f"http.{GITHUB_HOST}/.extraheader"
    header = environment["GIT_CONFIG_VALUE_0"].split(" ")[-1]
    assert base64.b64decode(header).decode() == "x-access-token:ghp_supersecret"
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_COUNT" not in git_auth_env(None)


class _RecordAuth(BaseHTTPRequestHandler):
    """Ask for a sign-in like GitHub, refuse every signed-in request, and record each credential."""

    seen: list[tuple[str, str | None]] = []
    # Path prefix to the prefix it redirects to.
    moved: dict[str, str] = {}

    def do_GET(self) -> None:
        """Record the path and the credential, then redirect, ask for a sign-in or refuse the request."""
        header = self.headers.get("Authorization")
        self.seen.append((self.path, base64.b64decode(header.split(" ")[-1]).decode() if header else None))
        old = next((old for old in self.moved if self.path.startswith(old)), None)
        if old is not None:
            self.send_response(301)
            self.send_header("Location", self.moved[old] + self.path.removeprefix(old))
            self.end_headers()
            return
        self.send_response(404 if header else 401)
        if not header:
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test output clean."""


def _serve_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str) -> ThreadingHTTPServer:
    """Point ``provider``'s clone origin at a :class:`_RecordAuth` server, with a user credential helper set.

    Args:
        tmp_path: Scratch folder for the user's home.
        monkeypatch: Sets the home, the git config and the host.
        provider: The repository host to point at the server.

    Returns:
        The running server; the caller shuts it down.
    """
    # A dead proxy stops any request that misses the local server from reaching a real host.
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    _RecordAuth.seen = []
    _RecordAuth.moved = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordAuth)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{server.server_address[1]}"
    real, user = github_repo.GIT_HOSTS[provider]
    monkeypatch.setitem(github_repo.GIT_HOSTS, provider, (local, user))
    home = tmp_path / "home"
    home.mkdir()
    # The user's git config also sends every URL that Skynet leaves unchanged to the local server.
    (home / ".gitconfig").write_text(
        '[credential]\n\thelper = "!f() { echo username=u; echo password=helper-secret; }; f"\n'
        f'[url "{local}/"]\n\tinsteadOf = {real}/\n'
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return server


@pytest.mark.parametrize(
    ("written", "canonical", "token", "fetched", "credential"),
    [
        ("acme/lib", "acme/lib", "ghp_token", "acme/lib", "x-access-token:ghp_token"),
        ("Acme/lib", "acme/lib", "ghp_token", "acme/lib", "x-access-token:ghp_token"),
        ("victim/private", None, "ghp_token", "victim/private", None),
        ("victim/private", None, None, "victim/private", None),
        ("acme/moved", "victim/moved", "ghp_token", "acme/moved", None),
    ],
)
def test_fetch_signs_in_only_to_the_run_owners_submodules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    written: str,
    canonical: str | None,
    token: str | None,
    fetched: str,
    credential: str | None,
) -> None:
    """A submodule outside the run owner's repositories clones with no credential at all (SKY-1252).

    The user's own credential helper must not sign it in either, and a repository that
    moved away from the owner (GitHub redirects its old path) counts as another owner's.

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Points github.com at a local server, fakes the API, and sets a credential helper.
        written: ``owner/name`` in the submodule's github.com URL.
        canonical: ``full_name`` the GitHub API reports, or ``None`` when it does not show the repository.
        token: The run's GitHub token.
        fetched: ``owner/name`` git must fetch.
        credential: The only ``user:password`` git may send, or ``None``.
    """
    server = _serve_git(tmp_path, monkeypatch, "github")
    asked: list[str] = []

    def lookup(url: str, **_kwargs: Any) -> dict[str, str]:
        """Answer the repository lookup with ``canonical``.

        Args:
            url: The API URL.
            **_kwargs: Provider and headers.

        Returns:
            The repository, or an empty body when the API does not show it.
        """
        asked.append(url)
        return {"full_name": canonical} if canonical else {}

    monkeypatch.setattr(github_repo, "get_json", lookup)
    _, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", f"https://github.com/{written}.git", library_commit)

    try:
        with pytest.raises(RepoFetchError, match="'lib'") as raised:
            fetch_snapshot("acme/app", pinned, token, tmp_path / "work", remote=f"file://{tmp_path}/app")
    finally:
        server.shutdown()
        server.server_close()

    assert _RecordAuth.seen
    assert all(path.startswith(f"/{fetched}.git/") for path, _ in _RecordAuth.seen)
    assert {sent for _, sent in _RecordAuth.seen} - {None} == ({credential} if credential else set())
    assert "helper-secret" not in str(raised.value)
    if credential is None:
        assert isinstance(raised.value, RepoSubmoduleError)
        assert "without your sign-in" in str(raised.value)
    else:
        assert asked == [f"{github.API_URL}/repos/{written.split('/')[0]}/lib"]


def _app_with_submodules(root: Path, gitmodules: str, gitlinks: list[str], library_commit: str) -> str:
    """Create an app with a hand-written ``.gitmodules`` and a gitlink at each path.

    Args:
        root: Folder to create.
        gitmodules: The ``.gitmodules`` text, written as is.
        gitlinks: Paths to add as gitlinks.
        library_commit: The commit every gitlink pins.

    Returns:
        The app's head commit.
    """
    app, _ = _repository(root, {"main.py": "x = 1\n", ".gitmodules": gitmodules})
    for path in gitlinks:
        _git(app, "update-index", "--add", "--cacheinfo", f"160000,{library_commit},{path}")
    _git(app, "commit", "--quiet", "-m", "submodules")
    return _git(app, "rev-parse", "HEAD")


@pytest.mark.parametrize("provider", ["github", "gitlab"])
@pytest.mark.parametrize(
    ("gitmodules", "gitlinks"),
    [
        (
            '[submodule "a"]\n\tpath = lib\n\turl = {origin}/acme/lib.git\n'
            '[submodule "b"]\n\tpath = lib\n\turl = {origin}/victim/private.git\n',
            ["lib"],
        ),
        (
            '[submodule "a"]\n\tpath = l*\n\turl = {origin}/acme/lib.git\n'
            '[submodule "b"]\n\tpath = lzevil\n\turl = {origin}/victim/private.git\n',
            ["l*", "lzevil"],
        ),
    ],
    ids=["same-path", "pathspec"],
)
def test_fetch_never_signs_in_to_another_owners_submodule_through_a_checked_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, gitmodules: str, gitlinks: list[str]
) -> None:
    """A checked entry of the run owner cannot carry the token to another owner's submodule (SKY-1252).

    Two names can share one path, and git picks one of them. A path like ``l*`` is a
    pathspec that also matches ``lzevil`` unless git reads it literally.

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Points the host at a local server and fakes the host API.
        provider: The repository host.
        gitmodules: The ``.gitmodules`` text, with ``{origin}`` for the host.
        gitlinks: The gitlink paths.
    """
    origin = github_repo.GIT_HOSTS[provider][0]
    server = _serve_git(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(
        github_repo, "get_json", lambda _url, **_kwargs: {"full_name": "acme/lib", "path_with_namespace": "acme/lib"}
    )
    _, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodules(tmp_path / "app", gitmodules.format(origin=origin), gitlinks, library_commit)

    try:
        with pytest.raises(RepoFetchError):
            fetch_snapshot(
                "acme/app", pinned, "tok", tmp_path / "work", remote=f"file://{tmp_path}/app", provider=provider
            )
    finally:
        server.shutdown()
        server.server_close()

    assert not any(sent and not path.startswith("/acme/lib.git/") for path, sent in _RecordAuth.seen)


@pytest.mark.parametrize(
    ("provider", "repository", "written", "canonical", "fetched", "lookup", "credential"),
    [
        (
            "gitlab",
            "group/sub/app",
            "group/other/lib",
            "group/other/lib",
            "group/other/lib",
            "https://gitlab.com/api/v4/projects/group%2Fother%2Flib",
            "oauth2:tok",
        ),
        (
            "gitlab",
            "group/sub/app",
            "Group/lib",
            "group/lib",
            "group/lib",
            "https://gitlab.com/api/v4/projects/Group%2Flib",
            "oauth2:tok",
        ),
        ("gitlab", "group/sub/app", "group/lib", "victim/lib", "group/lib", None, None),
        ("gitlab", "group/sub/app", "group/lib", None, "group/lib", None, None),
        ("gitlab", "group/sub/app", "victim/lib", "victim/lib", "victim/lib", None, None),
        ("gitlab", "group/sub/app", "groupie/lib", "groupie/lib", "groupie/lib", None, None),
    ],
)
def test_fetch_signs_in_only_to_the_run_owners_submodules_on_gitlab(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    repository: str,
    written: str,
    canonical: str | None,
    fetched: str,
    lookup: str | None,
    credential: str | None,
) -> None:
    """GitLab sends the token only to a repository the host API places under the run's owner (SKY-1256).

    GitLab serves a moved project at its old path with no redirect, so the server here
    answers every path, and only the API names the owner (``canonical``).

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Points the host at a local server, fakes the API, and sets a credential helper.
        provider: The repository host.
        repository: The run's repository path.
        written: Repository path in the submodule's URL.
        canonical: The path the host API reports, or ``None`` when it does not show the repository.
        fetched: Repository path git must fetch.
        lookup: The API URL of the signed-in lookup, or ``None`` when git must clone anonymously.
        credential: The only ``user:password`` git may send, or ``None``.
    """
    origin = github_repo.GIT_HOSTS[provider][0]
    server = _serve_git(tmp_path, monkeypatch, provider)
    asked: list[str] = []

    def answer(url: str, **_kwargs: Any) -> dict[str, str]:
        """Answer the repository lookup with ``canonical``.

        Args:
            url: The API URL.
            **_kwargs: Provider and headers.

        Returns:
            The repository, or an empty body when the API does not show it.
        """
        asked.append(url)
        return {"path_with_namespace": canonical} if canonical else {}

    monkeypatch.setattr(github_repo, "get_json", answer)
    _, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", f"{origin}/{written}.git", library_commit)

    try:
        with pytest.raises(RepoFetchError, match="'lib'") as raised:
            fetch_snapshot(
                repository, pinned, "tok", tmp_path / "work", remote=f"file://{tmp_path}/app", provider=provider
            )
    finally:
        server.shutdown()
        server.server_close()

    assert _RecordAuth.seen
    assert all(path.startswith(f"/{fetched}.git/") for path, _ in _RecordAuth.seen)
    assert {sent for _, sent in _RecordAuth.seen} - {None} == ({credential} if credential else set())
    if credential is None:
        assert isinstance(raised.value, RepoSubmoduleError)
        assert "without your sign-in" in str(raised.value)
    else:
        assert asked == [lookup]


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_a_signed_in_submodule_clone_follows_no_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """A redirect from the owner's confirmed repository cannot carry the token to another path (SKY-1256).

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Points the host at a local server and fakes the host API.
        provider: The repository host.
    """
    origin = github_repo.GIT_HOSTS[provider][0]
    server = _serve_git(tmp_path, monkeypatch, provider)
    _RecordAuth.moved = {"/acme/lib.git/": "/victim/lib.git/"}
    monkeypatch.setattr(
        github_repo, "get_json", lambda _url, **_kwargs: {"full_name": "acme/lib", "path_with_namespace": "acme/lib"}
    )
    _, library_commit = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    pinned = _app_with_submodule(tmp_path / "app", f"{origin}/acme/lib.git", library_commit)

    try:
        with pytest.raises(RepoFetchError):
            fetch_snapshot(
                "acme/app", pinned, "tok", tmp_path / "work", remote=f"file://{tmp_path}/app", provider=provider
            )
    finally:
        server.shutdown()
        server.server_close()

    assert any(path.startswith("/acme/lib.git/") and sent for path, sent in _RecordAuth.seen)
    assert not any(sent for path, sent in _RecordAuth.seen if not path.startswith("/acme/lib.git/"))


def test_patched_zip_holds_the_whole_tree_with_the_patch_applied(tmp_path: Path) -> None:
    """Apply the version's patch to the pinned commit and zip every file under the repository's name."""
    app, pinned = _repository(tmp_path / "app", {"src/app.py": "x = 1\n", "README.md": "hi\n"})
    patch = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

    archive = patched_repo_zip("acme/app", pinned, patch, None, tmp_path / "work", remote=f"file://{app}")

    with zipfile.ZipFile(archive) as packed:
        assert sorted(packed.namelist()) == ["app/README.md", "app/src/app.py"]
        assert packed.read("app/src/app.py") == b"x = 2\n"
    assert not (tmp_path / "work" / "checkout").exists()


def test_patched_zip_refuses_a_patch_that_does_not_apply(tmp_path: Path) -> None:
    """Raise rather than zip a tree the version never produced."""
    app, pinned = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    patch = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-y = 9\n+x = 2\n"

    with pytest.raises(RepoFetchError):
        patched_repo_zip("acme/app", pinned, patch, None, tmp_path / "work", remote=f"file://{app}")


def test_commit_diff_returns_the_change_from_the_base(tmp_path: Path) -> None:
    """Diff a later commit against the pinned base, so the judge scores the same change as a patch (SKY-696)."""
    app, base = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    (app / "src/app.py").write_text("x = 2\n")
    _git(app, "commit", "--quiet", "-am", "candidate")
    candidate = _git(app, "rev-parse", "HEAD")

    diff = commit_diff("acme/app", base, candidate, None, tmp_path / "work", remote=f"file://{app}")

    assert "-x = 1" in diff
    assert "+x = 2" in diff
    assert diff.startswith("diff --git a/src/app.py b/src/app.py")
    assert not (tmp_path / "work" / "diff").exists()


def _apply_commit_diff(tmp_path: Path, base_bytes: bytes, commit_bytes: bytes) -> tuple[str, bytes]:
    """Diff a commit that changes one file's exact bytes, then apply the diff at the base.

    Args:
        tmp_path: Test folder.
        base_bytes: The file at the base.
        commit_bytes: The file at the candidate commit.

    Returns:
        The diff, and the file's bytes after the diff is applied at the base.
    """
    app, _ = _repository(tmp_path / "app", {"README.md": "hi\n"})
    raw = ["-c", "core.autocrlf=false"]
    (app / "a.txt").write_bytes(base_bytes)
    _git(app, *raw, "add", "a.txt")
    _git(app, *raw, "commit", "--quiet", "-m", "base")
    base = _git(app, "rev-parse", "HEAD")
    (app / "a.txt").write_bytes(commit_bytes)
    _git(app, *raw, "commit", "--quiet", "-am", "candidate")
    candidate = _git(app, "rev-parse", "HEAD")

    diff = commit_diff("acme/app", base, candidate, None, tmp_path / "work", remote=f"file://{app}")

    _git(app, *raw, "checkout", "--quiet", base)
    (tmp_path / "candidate.patch").write_bytes(diff.encode("utf-8"))
    _git(app, *raw, "apply", "--binary", str(tmp_path / "candidate.patch"))
    return diff, (app / "a.txt").read_bytes()


def test_commit_diff_keeps_crlf_so_it_applies_at_the_base(tmp_path: Path) -> None:
    """Keep each CRLF of a changed line, so the diff matches the CRLF file at the base."""
    diff, applied = _apply_commit_diff(tmp_path, b"one\r\ntwo\r\nthree\r\n", b"one\r\nTWO\r\nthree\r\n")

    assert "-two\r\n+TWO\r\n" in diff
    assert applied == b"one\r\nTWO\r\nthree\r\n"


def test_commit_diff_keeps_crlf_of_added_lines(tmp_path: Path) -> None:
    """Give the commit's exact bytes when only added lines carry CR, where a lost CR would still apply."""
    _, applied = _apply_commit_diff(tmp_path, b"one\ntwo\n", b"one\ntwo\r\nadded\r\n")

    assert applied == b"one\ntwo\r\nadded\r\n"


def test_commit_diff_keeps_a_lone_cr_inside_a_line(tmp_path: Path) -> None:
    """Keep a CR inside a line, which text mode would turn into a line break."""
    _, applied = _apply_commit_diff(tmp_path, b"a\rb\n", b"a\rB\n")

    assert applied == b"a\rB\n"


def test_commit_diff_refuses_a_commit_that_does_not_descend_from_the_base(tmp_path: Path) -> None:
    """Refuse a candidate on another line of history, because its diff would undo the base."""
    app, base = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    _git(app, "checkout", "--quiet", "--orphan", "other")
    (app / "src/app.py").write_text("y = 1\n")
    _git(app, "add", "--all")
    _git(app, "commit", "--quiet", "-m", "other")
    stranger = _git(app, "rev-parse", "HEAD")

    with pytest.raises(RepoFetchError, match="does not descend"):
        commit_diff("acme/app", base, stranger, None, tmp_path / "work", remote=f"file://{app}")


def test_list_commits_reads_the_branch_and_trims_titles(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub commits keep the first message line and the committer date."""
    sha = "d" * 40
    body = [{"sha": sha, "commit": {"message": "Add cases\n\nbody", "committer": {"date": "2026-11-03T09:00:00Z"}}}]
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Record the request and return one page of commits."""
        seen.append(request)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))
    assert list_commits("tok", "acme/app", "dev") == [
        {"sha": sha, "title": "Add cases", "date": "2026-11-03T09:00:00Z"}
    ]
    assert seen[0].url.path == "/repos/acme/app/commits"
    assert seen[0].url.params["sha"] == "dev"


def test_commit_readable_asks_with_the_users_own_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the small endpoint and the token, and that a refusal, an outage and no network all give False."""
    asked: list[tuple[str, str]] = []
    answers = iter([200, 404, 403, 500, None])

    def answer(request: httpx.Request) -> httpx.Response:
        """Give the next status.

        Returns:
            The response.

        Raises:
            httpx.ConnectError: When there is no status.
        """
        asked.append((str(request.url), request.headers["authorization"]))
        status = next(answers)
        if status is None:
            raise httpx.ConnectError("no network")
        return httpx.Response(status, json={"sha": "a" * 40})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))
    assert [commit_readable("gho_x", "acme/app", "a" * 40) for _ in range(5)] == [True, False, False, False, False]
    assert set(asked) == {(f"https://api.github.com/repos/acme/app/git/commits/{'a' * 40}", "Bearer gho_x")}


def test_resolve_commit_without_a_token_calls_anonymously(monkeypatch: pytest.MonkeyPatch) -> None:
    """A public repository pins its default branch with no Authorization header (SKY-568)."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Record the request and answer the repository and commit lookups."""
        seen.append(request)
        if request.url.path == "/repos/acme/app":
            return httpx.Response(200, json={"default_branch": "main"})
        return httpx.Response(200, json={"sha": "e" * 40})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))

    assert resolve_commit(None, "acme/app", None) == "e" * 40
    assert [request.url.path for request in seen] == ["/repos/acme/app", "/repos/acme/app/commits/main"]
    assert all("authorization" not in request.headers for request in seen)


def test_commit_summary_drops_a_commit_without_an_id() -> None:
    """A commit with no id is skipped, and a long title is cut."""
    assert commit_summary(None, "msg", None) is None
    assert len(commit_summary("e" * 40, "x" * 500, None)["title"]) == 120


@pytest.mark.parametrize(
    ("status", "headers", "code"),
    [
        (403, {"X-RateLimit-Remaining": "0"}, "connectors.rate_limited"),
        (429, {}, "connectors.rate_limited"),
        (403, {}, "connectors.rejected"),
        (403, {"X-RateLimit-Remaining": "12"}, "connectors.rejected"),
    ],
)
def test_a_spent_rate_limit_is_not_a_refusal(status: int, headers: dict[str, str], code: str) -> None:
    """A 429, or a 403 with no calls left, reports the rate limit; any other 403 stays a refusal (SKY-568)."""
    with pytest.raises(DomainError) as raised:
        transport.raise_for_status(httpx.Response(status, headers=headers), "github")

    assert raised.value.code == code


def test_resolve_commit_reports_the_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A spent rate limit says so, not that the repository is missing; the caller adds the advice to connect."""

    def answer(request: httpx.Request) -> httpx.Response:
        """Answer like GitHub after the anonymous quota is spent."""
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}, json={"message": "API rate limit exceeded"})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))

    with pytest.raises(RepoRateLimitError) as anonymous:
        resolve_commit(None, "acme/app", None)
    with pytest.raises(RepoRateLimitError) as linked:
        resolve_commit("gh-token", "acme/app", None)

    assert str(anonymous.value) == "GitHub's rate limit is reached. Try again later."
    assert str(linked.value) == "GitHub's rate limit is reached. Try again later."


@pytest.fixture
def github_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure the Skynet GitHub App next to a classic OAuth app."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "classic-id")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("classic-secret"))
    monkeypatch.setattr(settings, "github_app_slug", "skynet-ml")
    monkeypatch.setattr(settings, "github_app_client_id", "app-id")
    monkeypatch.setattr(settings, "github_app_client_secret", SecretStr("app-secret"))


@pytest.fixture
def no_github_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the Skynet GitHub App unconfigured, with only the classic OAuth app."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "classic-id")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("classic-secret"))
    for name in ("github_app_slug", "github_app_client_id", "github_app_client_secret"):
        monkeypatch.setattr(settings, name, None)


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> ConnectorVault:
    """Build a real connector vault on in-memory SQLite, used by ``github_token``.

    Args:
        monkeypatch: The test's patcher.

    Returns:
        The vault.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    store = ConnectorVault(engine)
    monkeypatch.setattr(github_repo, "ConnectorVault", lambda _engine: store)
    return store


def _save(vault: ConnectorVault, access: str, refresh: str, expires_in: timedelta) -> None:
    """Store a GitHub App user token pair for Alice.

    Args:
        vault: The vault.
        access: Access token.
        refresh: Refresh token.
        expires_in: Time until the access token expires; negative for an expired one.
    """
    vault.save(
        "alice",
        "github",
        access_token=access,
        auth_method="oauth",
        account_label="alice",
        refresh_token=refresh,
        expires_at=datetime.now(UTC) + expires_in,
    )


def _status(vault: ConnectorVault) -> str:
    """Read the status of Alice's GitHub link.

    Args:
        vault: The vault.

    Returns:
        The stored status.
    """
    view = vault.get("alice", "github")
    assert view is not None
    return view.status


@pytest.mark.usefixtures("github_app")
def test_oauth_start_uses_the_github_app_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the three App settings set, the GitHub sign-in uses the App client id and sends no scope."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))

    app = github.oauth_app()
    query = parse_qs(urlsplit(oauth.build_authorize_url(app, "alice", "https://api.test/cb")).query)

    assert (app.client_id, app.client_secret) == ("app-id", "app-secret")
    assert query["client_id"] == ["app-id"]
    assert "scope" not in query


@pytest.mark.usefixtures("no_github_app")
def test_oauth_start_keeps_the_classic_oauth_app_without_the_github_app() -> None:
    """With the App settings unset, the classic OAuth app and its scopes still drive the sign-in."""
    app = github.oauth_app()

    assert (app.client_id, app.client_secret, app.scopes) == ("classic-id", "classic-secret", github.SCOPES)
    assert github.app_install_url() is None


@pytest.mark.usefixtures("github_app")
def test_an_expired_app_token_refreshes_with_its_refresh_token(
    monkeypatch: pytest.MonkeyPatch, vault: ConnectorVault
) -> None:
    """An expired App user token is refreshed with the App client, and the new pair is stored."""
    _save(vault, "ghu_old", "ghr_old", -timedelta(minutes=1))
    sent: list[dict[str, str]] = []

    def answer(url: str, *, data: dict[str, str], **_kwargs: Any) -> httpx.Response:
        """Record the grant and answer like GitHub's token endpoint."""
        sent.append(data)
        body = {"access_token": "ghu_new", "refresh_token": "ghr_new", "expires_in": 28800, "scope": ""}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(oauth.httpx, "post", answer)

    assert github_token(object(), "alice") == "ghu_new"
    assert sent == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "ghr_old",
            "client_id": "app-id",
            "client_secret": "app-secret",
        }
    ]
    stored = vault.resolve("alice", "github")
    assert stored is not None
    assert (stored.access_token, stored.refresh_token) == ("ghu_new", "ghr_new")
    assert stored.expires_at is not None
    assert stored.expires_at > datetime.now(UTC)
    assert _status(vault) == "connected"


@pytest.mark.usefixtures("github_app")
def test_a_refused_refresh_token_marks_github_for_reconnect(
    monkeypatch: pytest.MonkeyPatch, vault: ConnectorVault
) -> None:
    """GitHub's ``bad_refresh_token`` answer marks the connector invalid and asks the user to reconnect."""
    _save(vault, "ghu_old", "ghr_old", -timedelta(minutes=1))

    def refuse(*_args: Any, **_kwargs: Any) -> httpx.Response:
        """Answer like GitHub for a spent or revoked refresh token."""
        return httpx.Response(200, json={"error": "bad_refresh_token"})

    monkeypatch.setattr(oauth.httpx, "post", refuse)

    with pytest.raises(RepoFetchError, match=r"^Reconnect GitHub: "):
        github_token(object(), "alice")
    assert _status(vault) == "invalid"
    kept = vault.resolve("alice", "github")
    assert kept is not None
    assert kept.access_token == "ghu_old"


@pytest.mark.usefixtures("github_app")
def test_a_refresh_race_loser_uses_the_winners_pair_without_a_refresh(
    monkeypatch: pytest.MonkeyPatch, vault: ConnectorVault
) -> None:
    """A caller that read the expired pair before a parallel refresh saved re-checks under the lock.

    It uses the stored new pair and never sends the spent single-use refresh token.
    """
    _save(vault, "ghu_old", "ghr_old", -timedelta(minutes=1))
    stale = vault.resolve("alice", "github")
    # The winner refreshes and commits after this caller's first read, before it takes the lock.
    _save(vault, "ghu_winner", "ghr_winner", timedelta(hours=8))
    reads = iter([stale])
    real_resolve = vault.resolve
    monkeypatch.setattr(vault, "resolve", lambda *args: next(reads, None) or real_resolve(*args))

    def never(*_args: Any, **_kwargs: Any) -> httpx.Response:
        """Fail the test if the spent refresh token is sent."""
        raise AssertionError("the spent refresh token was sent")

    monkeypatch.setattr(oauth.httpx, "post", never)

    assert github_token(object(), "alice") == "ghu_winner"
    assert _status(vault) == "connected"
    stored = real_resolve("alice", "github")
    assert stored is not None
    assert stored.refresh_token == "ghr_winner"


def _not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer every GitHub API call with a 404.

    Args:
        monkeypatch: The test's patcher.
    """
    monkeypatch.setattr(
        transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404, json={})))
    )


@pytest.mark.usefixtures("github_app")
def test_a_repository_outside_the_installation_links_to_the_app_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 404 with an App user token says where to install the App; a PAT or classic token keeps the plain message."""
    _not_found(monkeypatch)

    with pytest.raises(RepoFetchError) as app_token:
        resolve_commit("ghu_token", "acme/app", "main")
    for other in ("gho_token", "github_pat_token", "ghp_token"):
        with pytest.raises(RepoFetchError) as raised:
            resolve_commit(other, "acme/app", "main")
        assert str(raised.value) == "GitHub could not find acme/app at 'main'."

    assert "https://github.com/apps/skynet-ml/installations/new" in str(app_token.value)


@pytest.mark.usefixtures("no_github_app")
def test_a_missing_repository_has_no_install_link_without_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the App, a 404 keeps the plain message."""
    _not_found(monkeypatch)

    with pytest.raises(RepoFetchError) as raised:
        resolve_commit("gho_token", "acme/app", "main")

    assert str(raised.value) == "GitHub could not find acme/app at 'main'."


def test_patched_zip_with_the_macs_git_environment_uses_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A zip with the Mac's own git method runs every git call with that environment and no token header."""
    app, pinned = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    git = github_repo._git
    environments: list[dict[str, str]] = []

    def recording_git(arguments: list[str], cwd: Path, environment: dict[str, str]) -> str:
        """Record the environment, then run git.

        Args:
            arguments: The git arguments.
            cwd: The working folder.
            environment: The git environment.

        Returns:
            The git output.
        """
        environments.append(environment)
        return git(arguments, cwd, environment)

    monkeypatch.setattr(github_repo, "_git", recording_git)
    mac_env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "skynet.method", "GIT_CONFIG_VALUE_0": "gh"}

    archive = patched_repo_zip("acme/app", pinned, "", None, tmp_path / "work", remote=f"file://{app}", git_env=mac_env)

    assert archive.exists()
    assert environments
    assert all(environment.items() >= mac_env.items() for environment in environments)


def test_the_mac_never_reads_a_github_token_from_the_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """On the Mac, ``github_token`` refuses with the ``gh auth login`` advice and reads no vault (SKY-1239).

    Args:
        monkeypatch: Pytest fixture used to set local mode and watch the vault.
    """

    def read(*_: Any) -> str:
        """Fail the test when the vault is read.

        Args:
            *_: Ignored arguments.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("The Mac must not read a git token from the vault.")

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(github_repo, "current_oauth_token", read)

    with pytest.raises(RepoFetchError) as raised:
        github_repo.github_token(None, "alice")

    assert "gh auth login" in str(raised.value)
    assert "github.com" in str(raised.value)


def _nested_commit(root: Path, leaf: list[str], width: int, depth: int) -> tuple[Path, str]:
    """Commit a tree whose folders all name the same subtree, so a tiny repository lists as a huge one.

    Args:
        root: Folder to create.
        leaf: The files of the deepest folder; empty for an empty folder.
        width: How many times each folder names the one below it.
        depth: The number of folder levels.

    Returns:
        The repository and the commit.
    """
    repository, _ = _repository(root, {"seed": "x"})
    blob = _git(repository, "rev-parse", "HEAD:seed")

    def tree(rows: list[str]) -> str:
        """Store one tree.

        Args:
            rows: Its entries, as ``git ls-tree`` prints them.

        Returns:
            Its object id.
        """
        made = subprocess.run(
            [*_GIT, "mktree"], cwd=repository, input="".join(rows), check=True, capture_output=True, text=True
        )
        return made.stdout.strip()

    node = tree([f"100644 blob {blob}\t{name}\n" for name in leaf])
    for _ in range(depth):
        node = tree([f"040000 tree {node}\td{index}\n" for index in range(width)])
    return repository, _git(repository, "commit-tree", node, "-m", "nested")


@pytest.mark.parametrize(
    ("limit", "value"), [("FOLDER_ENTRIES_MAX", 999), ("_MAX_LIST_BYTES", 60_000)], ids=["entries", "bytes"]
)
def test_a_listing_that_grows_past_a_limit_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    """A tree that repeats lists 1000 files here; one more level each time gives gigabytes from a few KB."""
    repository, commit = _nested_commit(tmp_path / "bomb", ["f"], 10, 3)
    assert len(github_repo.commit_files("acme/app", commit, None, remote=repository.as_uri())) == 1000
    monkeypatch.setattr(github_repo, limit, value, raising=False)
    with pytest.raises(RepoFetchError, match="too many files"):
        github_repo.commit_files("acme/app", commit, None, remote=repository.as_uri())


def test_a_listing_without_output_stops_in_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git prints nothing for empty folders, so only the clock can stop a walk through 2**28 of them."""
    repository, commit = _nested_commit(tmp_path / "bomb", [], 2, 28)
    monkeypatch.setattr(github_repo, "_LIST_TIMEOUT_SECONDS", 3.0)
    with pytest.raises(RepoFetchError, match="ran out of time"):
        github_repo.commit_files("acme/app", commit, None, remote=repository.as_uri())


def test_a_failed_listing_is_not_an_empty_one(tmp_path: Path) -> None:
    """An object that is no commit gives an error, not a commit without files."""
    repository, _ = _repository(tmp_path / "app", {"a": "x"})
    blob = _git(repository, "rev-parse", "HEAD:a")
    with pytest.raises(RepoFetchError, match="ls-tree failed"):
        github_repo.commit_files("acme/app", blob, None, remote=repository.as_uri())


def test_git_that_writes_too_large_a_file_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process that writes the pack is a child of git fetch, so the limit must reach it."""
    names = {f"{hashlib.sha256(str(index).encode()).hexdigest()}/f": "x" for index in range(400)}
    repository, commit = _repository(tmp_path / "app", names)
    # Tests in another process use the common folder at the same time.
    own = tmp_path / "temporary"
    own.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(own))
    assert len(github_repo.commit_files("acme/app", commit, None, remote=repository.as_uri())) == 400

    monkeypatch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 8 * 1024)
    with pytest.raises(RepoTooLargeError, match="more memory or disk"):
        github_repo.commit_files("acme/app", commit, None, remote=repository.as_uri())
    assert not list(own.iterdir())


@pytest.mark.skipif(sys.platform != "linux", reason="Only Linux enforces an address space limit.")
def test_git_that_needs_too_much_memory_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tree of 94 MB is a small pack, and both git and a git that it starts hold all of it."""
    repository, _ = _repository(tmp_path / "app", {"a": "x"})
    rows = "".join(f"160000 commit {'1' * 40}\t{'n' * 200}{index:07d}\n" for index in range(400_000))
    made = subprocess.run(
        [*_GIT, "mktree", "--missing"], cwd=repository, input=rows, check=True, capture_output=True, text=True
    )
    tree = made.stdout.strip()
    pack = subprocess.run(
        [*_GIT, "pack-objects", "--stdout"],
        cwd=repository,
        input=f"{tree}\n".encode(),
        check=True,
        capture_output=True,
    )
    (tmp_path / "tree.pack").write_bytes(pack.stdout)
    assert len(pack.stdout) < 10 * 1024 * 1024
    commands = [["ls-tree", tree], ["-c", f"alias.child=!git index-pack '{tmp_path / 'tree.pack'}'", "child"]]
    for command in reversed(commands):
        github_repo.limited_git(command, repository, dict(os.environ), limit=200 * 1024 * 1024)

    monkeypatch.setattr(github_repo, "_LIMITED_GIT_MEMORY_BYTES", 64 * 1024 * 1024)
    for command in commands:
        with pytest.raises(RepoTooLargeError, match="more memory or disk"):
            github_repo.limited_git(command, repository, dict(os.environ), limit=200 * 1024 * 1024)


def test_only_a_few_limited_git_processes_run_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full set of slots gives a clear error that is not permanent, and an ended command frees its slot."""
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_SLOTS", slots)
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_WAIT_SECONDS", 0.05)
    with slots, pytest.raises(RepoFetchError, match="busy with other repositories") as raised:
        github_repo.limited_git(["version"], tmp_path, dict(os.environ))
    assert not isinstance(raised.value, RepoTooLargeError)

    with pytest.raises(RepoFetchError, match="git rev-parse failed"):
        github_repo.limited_git(["rev-parse", "HEAD"], tmp_path, {**os.environ, "GIT_DIR": str(tmp_path / "none")})
    assert github_repo.limited_git(["version"], tmp_path, dict(os.environ)).startswith(b"git version")


def test_one_user_never_holds_every_git_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second chat of one user waits without a slot, and the git command of another user runs."""
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_WAIT_SECONDS", 0.2)
    marks = [tmp_path / "one", tmp_path / "two"]

    def slow(mark: Path) -> None:
        """Run a long command for the first user.

        Args:
            mark: The file that shows that it runs.
        """
        with contextlib.suppress(RepoFetchError), github_repo.git_turn("alice"):
            alias = f"alias.wait=!touch '{mark}'; sleep 3"
            github_repo.limited_git(["-c", alias, "wait"], tmp_path, dict(os.environ))

    threads = [threading.Thread(target=slow, args=(mark,)) for mark in marks]
    for thread in threads:
        thread.start()
    ends = time.monotonic() + 10
    while not any(mark.exists() for mark in marks) and time.monotonic() < ends:
        time.sleep(0.02)
    with github_repo.git_turn("bob"):
        assert github_repo.limited_git(["version"], tmp_path, dict(os.environ)).startswith(b"git version")
    with pytest.raises(RepoFetchError, match="another chat"), github_repo.git_turn("alice"):
        pass
    for thread in threads:
        thread.join()
    assert sum(mark.exists() for mark in marks) == 1
    with github_repo.git_turn("alice"):
        pass


def test_git_does_not_run_without_its_time_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git whose timer cannot start is stopped at once, because nothing would end it later."""
    monkeypatch.setattr(threading.Timer, "start", _no_thread)
    begin = time.monotonic()
    with pytest.raises(RepoFetchError, match="Try again"):
        github_repo.limited_git(["-c", "alias.wait=!sleep 5", "wait"], tmp_path, dict(os.environ))
    assert time.monotonic() - begin < 4


def _no_thread(_timer: threading.Timer) -> None:
    """Fail as a process at its thread limit does.

    Args:
        _timer: The timer.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("can't start new thread")


def test_a_stopped_git_leaves_no_child(tmp_path: Path) -> None:
    """The time limit ends the processes that git started too."""
    late = tmp_path / "late"
    alias = f"alias.wait=!(sleep 2; touch '{late}') & wait"
    with pytest.raises(RepoFetchError, match="ran out of time"):
        github_repo.limited_git(["-c", alias, "wait"], tmp_path, dict(os.environ), seconds=0.5)
    time.sleep(2)
    assert not late.exists()
