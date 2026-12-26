"""Tests for git on Windows: exact files, kept modes and links, a size limit that ends every process, no prompt.

Each test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

import os
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from ...local import git_access, workspace
from ...platform_compat import IS_WINDOWS
from .. import github_publish, github_repo
from ..github_repo import RepoFetchError, RepoTooLargeError

_GIT = [
    *("git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"),
    *("-c", "core.autocrlf=false", "-c", "core.longpaths=true", "-c", "core.protectNTFS=false"),
]
# 300 characters, and each part is short enough for every disk.
_LONG_NAME = "/".join([*["תיקייה" * 8] * 6, "קובץ.txt"])
_SCRIPT = b"#!/bin/sh\necho one\necho two\n"
_FILES = {
    "run.sh": ("100755", _SCRIPT),
    "link": ("120000", b"run.sh"),
    "crlf.txt": ("100644", b"one\r\ntwo\r\n"),
    _LONG_NAME: ("100644", "שלום\n".encode()),
}


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("simulated", marks=pytest.mark.skipif(IS_WINDOWS, reason="the real case covers Windows")),
    ],
    autouse=True,
)
def windows(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the Windows branch, with the settings that the Git for Windows installer writes for the user.

    Args:
        request: The case.
        tmp_path: Holds the user's git config.
        monkeypatch: Pytest monkeypatch.
    """
    config = tmp_path / "user.gitconfig"
    config.write_text("[core]\n\tautocrlf = true\n[user]\n\tname = t\n\temail = t@t\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    if request.param == "simulated":
        for module in (github_repo, git_access, workspace):
            monkeypatch.setattr(module, "IS_WINDOWS", True)


def _git(cwd: Path, *arguments: str, data: bytes | None = None) -> str:
    """Run the fixture's own git.

    Args:
        cwd: Repository root.
        *arguments: Arguments after ``git``.
        data: Standard input.

    Returns:
        Standard output, stripped.
    """
    done = subprocess.run([*_GIT, *arguments], cwd=cwd, input=data, check=True, capture_output=True)
    return done.stdout.decode("utf-8").strip()


@pytest.fixture
def origin(tmp_path: Path) -> tuple[Path, str]:
    """Create a bare repository with a script, a link, a CRLF file and a long Hebrew name.

    The files go straight into git, so the fixture needs no disk that holds links or modes.

    Args:
        tmp_path: Pytest temporary folder.

    Returns:
        The repository and its commit.
    """
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--quiet", "-b", "main")
    rows = [
        f"{mode} {_git(seed, 'hash-object', '-w', '--stdin', data=data)}\t{name}\0"
        for name, (mode, data) in _FILES.items()
    ]
    _git(seed, "update-index", "-z", "--index-info", data="".join(rows).encode())
    _git(seed, "commit", "--quiet", "-m", "init")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "--quiet", "--bare", str(seed), str(bare))
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    return bare, _git(bare, "rev-parse", "main")


def _modes(repository: Path, revision: str) -> dict[str, str]:
    """Read the mode of each file in a commit.

    Args:
        repository: The repository.
        revision: The commit or branch.

    Returns:
        The mode for each path.
    """
    rows = _git(repository, "ls-tree", "-r", "-z", revision).split("\0")
    return {row.split("\t", 1)[1]: row.split(" ", 1)[0] for row in rows if row}


def _patch(repository: Path, commit: str, name: str, old: bytes, new: bytes) -> str:
    """Make the patch that changes one file, without a checkout.

    Args:
        repository: The bare repository.
        commit: The commit to change.
        name: The file.
        old: The text to replace.
        new: The new text.

    Returns:
        The patch.
    """
    mode, data = _FILES[name]
    blob = _git(repository, "hash-object", "-w", "--stdin", data=data.replace(old, new))
    rows = _git(repository, "ls-tree", "-z", commit)
    before = _git(repository, "rev-parse", f"{commit}:{name}")
    tree = _git(repository, "mktree", "-z", data=rows.replace(f"{mode} blob {before}", f"{mode} blob {blob}").encode())
    done = subprocess.run([*_GIT, "diff", "--binary", commit, tree], cwd=repository, check=True, capture_output=True)
    return done.stdout.decode("utf-8")


def test_the_users_clone_shows_only_the_line_that_changed(
    tmp_path: Path, origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's own git, with ``autocrlf=true``, sees a clean clone and then a one-line diff."""
    monkeypatch.setattr(git_access, "method_for", lambda _provider: "credential_helper")
    monkeypatch.setattr(
        git_access, "host_remote_and_env", lambda _method, _repository: (str(origin[0]), {"GIT_TERMINAL_PROMPT": "0"})
    )
    folder, created = workspace.ensure_clone(str(tmp_path / "state"), "acme/app")
    assert created

    def seen(*arguments: str) -> str:
        """Run git as the user does, with no Skynet setting.

        Args:
            *arguments: Arguments after ``git``.

        Returns:
            Standard output.
        """
        done = subprocess.run(["git", *arguments], cwd=folder, check=True, capture_output=True)
        return done.stdout.decode("utf-8")

    assert seen("status", "--porcelain") == ""
    assert (folder / "crlf.txt").read_bytes() == b"one\r\ntwo\r\n"
    assert (folder / "run.sh").read_bytes() == _SCRIPT
    (folder / "run.sh").write_bytes(_SCRIPT.replace(b"two", b"three"))
    assert seen("diff", "--numstat") == "1\t1\trun.sh\n"
    assert "old mode" not in seen("diff")


def test_a_clone_fills_an_empty_folder_and_never_one_with_files(
    tmp_path: Path, origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows moves no folder onto another one, so an empty folder goes first and a full one stays."""
    monkeypatch.setattr(git_access, "method_for", lambda _provider: "credential_helper")
    monkeypatch.setattr(git_access, "host_remote_and_env", lambda _method, _repository: (str(origin[0]), {}))
    empty = workspace.clone_folder(str(tmp_path / "state"), "acme/app")
    empty.mkdir(parents=True)
    assert workspace.ensure_clone(str(tmp_path / "state"), "acme/app") == (empty, True)

    target, full = tmp_path / "target", tmp_path / "full"
    target.mkdir()
    full.mkdir()
    (full / "mine").write_text("x", encoding="utf-8")
    with pytest.raises(OSError):
        workspace._move(target, full)
    assert (full / "mine").read_text(encoding="utf-8") == "x"


def test_publish_keeps_the_script_mode_and_the_link(tmp_path: Path, origin: tuple[Path, str]) -> None:
    """A push of an edited script and a new draft changes no mode, and the new file is 100644."""
    bare, commit = origin
    patch = _patch(bare, commit, "run.sh", b"two", b"three")
    github_publish.push_version(
        "acme/app", commit, patch, "best", "Best", None, remote=str(bare), drafts={"notes.md": "hi\n"}
    )
    assert _modes(bare, "best") == {**{name: mode for name, (mode, _) in _FILES.items()}, "notes.md": "100644"}
    assert _git(bare, "diff", "--numstat", commit, "best", "--", "run.sh") == "1\t1\trun.sh"
    assert _git(bare, "cat-file", "blob", "best:crlf.txt") == "one\r\ntwo"
    assert _git(bare, "cat-file", "blob", "best:link") == "run.sh"


def test_publish_keeps_the_line_ends_of_a_crlf_file(origin: tuple[Path, str]) -> None:
    """A patch to a CRLF file applies, and the file keeps CRLF."""
    bare, commit = origin
    patch = _patch(bare, commit, "crlf.txt", b"two", b"three")
    github_publish.push_version("acme/app", commit, patch, "best", "Best", None, remote=str(bare))
    done = subprocess.run([*_GIT, "cat-file", "blob", "best:crlf.txt"], cwd=bare, check=True, capture_output=True)
    assert done.stdout == b"one\r\nthree\r\n"


def test_a_draft_cannot_change_a_link(origin: tuple[Path, str]) -> None:
    """On Windows a link looks like a file, so the index must say that it is a link."""
    bare, commit = origin
    with pytest.raises(Exception, match="link"):
        github_publish.push_version(
            "acme/app", commit, "", "best", "Best", None, remote=str(bare), drafts={"link": "/etc/passwd"}
        )
    assert "best" not in _git(bare, "branch", "--list")


def test_a_snapshot_holds_the_long_hebrew_name_the_mode_and_the_link(tmp_path: Path, origin: tuple[Path, str]) -> None:
    """The packed tree is the same as on a Mac."""
    bare, commit = origin
    snapshot = github_repo.clone_snapshot(
        commit, tmp_path / "work", str(bare), github_repo.git_auth_env(None), lfs_url=None
    )
    with tarfile.open(snapshot.archive) as tree:
        members = {member.name.removeprefix("./"): member for member in tree if not member.isdir()}
        assert set(members) == set(_FILES)
        assert members["link"].issym()
        assert members["link"].linkname == "run.sh"
        assert members["run.sh"].mode & 0o111
        assert not members["crlf.txt"].mode & 0o111
        for name in ("run.sh", "crlf.txt", _LONG_NAME):
            file = tree.extractfile(members[name])
            assert file is not None
            assert file.read() == _FILES[name][1]


def test_the_zip_has_the_change_and_the_script_mode(tmp_path: Path, origin: tuple[Path, str]) -> None:
    """The zip of a version takes modes from git, not from the disk."""
    bare, commit = origin
    patch = _patch(bare, commit, "run.sh", b"two", b"three")
    packed = github_repo.patched_repo_zip("acme/app", commit, patch, None, tmp_path / "work", remote=str(bare))
    with zipfile.ZipFile(packed) as tree:
        script = next(info for info in tree.infolist() if info.filename.endswith("run.sh"))
        assert (script.external_attr >> 16) & 0o111
        assert tree.read(script) == _SCRIPT.replace(b"two", b"three")
        assert any(info.filename.endswith(_LONG_NAME) for info in tree.infolist())


def test_git_over_the_size_limit_stops_with_every_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The error is the same as on a Mac, and nothing writes after it."""
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "--quiet")
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 2_000_000)
    loop = "!i=0; while :; do head -c 300000 /dev/zero > big$i; i=$((i+1)); sleep 0.05; done"
    with pytest.raises(RepoTooLargeError, match="more memory or disk"):
        github_repo.limited_git(["-c", f"alias.grow={loop}", "grow"], folder, dict(os.environ), seconds=60)
    size = github_repo._folder_bytes(folder)
    time.sleep(1)
    assert github_repo._folder_bytes(folder) == size


def test_a_clone_over_the_size_limit_stops_and_no_git_stays(
    tmp_path: Path, origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetch of a repository that is too large ends, and its git process ended too."""
    started: list[subprocess.Popen[Any]] = []

    class _Popen(subprocess.Popen):  # type: ignore[type-arg]
        """Keep each process."""

        def __init__(self, *arguments: Any, **options: Any) -> None:
            """Start the process.

            Args:
                *arguments: The command.
                **options: The options.
            """
            super().__init__(*arguments, **options)
            started.append(self)

    monkeypatch.setattr(github_repo.subprocess, "Popen", _Popen)
    monkeypatch.setattr(github_repo, "_LIMITED_GIT_FILE_BYTES", 100)
    with pytest.raises(RepoTooLargeError, match="more memory or disk"):
        github_repo.commit_files("acme/app", origin[1], None, remote=origin[0].as_uri())
    assert started
    assert all(process.poll() is not None for process in started)


def test_a_command_over_its_time_stops_with_every_child(tmp_path: Path) -> None:
    """The git program on Windows is a wrapper, so the time limit must end its children."""
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "--quiet")
    loop = "!while :; do echo x >> ticks; sleep 0.05; done"
    with pytest.raises(subprocess.TimeoutExpired):
        github_repo.run_program(
            [*github_repo.git_command(), "-c", f"alias.tick={loop}", "tick"],
            cwd=folder,
            env=github_repo.git_environment(os.environ),
            timeout=2,
        )
    size = (folder / "ticks").stat().st_size
    time.sleep(1)
    assert (folder / "ticks").stat().st_size == size


def test_the_token_is_in_no_process_argument(origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Every program of a push gets the token through the environment only."""
    commands: list[str] = []
    signed: list[bool] = []
    real = subprocess.Popen.__init__

    def record(self: Any, args: Any, *rest: Any, **options: Any) -> None:
        """Keep the command line, then start the process.

        Args:
            self: The process.
            args: The command.
            *rest: Other arguments.
            **options: The options.
        """
        commands.append(args if isinstance(args, str) else " ".join(map(str, args)))
        signed.append("GIT_CONFIG_VALUE_0" in (options.get("env") or {}))
        real(self, args, *rest, **options)

    bare, commit = origin
    patch = _patch(bare, commit, "run.sh", b"two", b"three")
    header = github_repo.git_auth_env("example-token")["GIT_CONFIG_VALUE_0"].rsplit(" ", 1)[1]
    monkeypatch.setattr(subprocess.Popen, "__init__", record)
    github_publish.push_version("acme/app", commit, patch, "best", "Best", "example-token", remote=str(bare))
    assert any(signed)
    assert not [command for command in commands if "example-token" in command or header in command]


def test_the_gh_helper_answers_git_and_nothing_asks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git's own ``sh`` finds ``gh`` in a folder with a space, and a helper with no answer opens no prompt."""
    folder = tmp_path / "GitHub CLI"
    folder.mkdir()
    gh = folder / "gh"
    gh.write_bytes(b'#!/bin/sh\n[ "$1 $2 $3" = "auth git-credential get" ] && echo username=u && echo password=p\n')
    gh.chmod(0o755)
    monkeypatch.setattr(git_access, "_require_gh", lambda: str(gh))

    def fill(helper: str) -> subprocess.CompletedProcess[Any]:
        """Ask git for a login through one helper.

        Args:
            helper: The credential helper.

        Returns:
            The finished command.
        """
        return github_repo.run_program(
            [
                *github_repo.git_command(),
                "-c",
                "credential.helper=",
                "-c",
                f"credential.helper={helper}",
                "credential",
                "fill",
            ],
            env=github_repo.git_environment({**os.environ, **git_access._NO_PROMPT}),
            input=b"protocol=https\nhost=github.com\n\n",
            timeout=30,
        )

    assert b"password=p" in fill(git_access.gh_helper()).stdout
    silent = fill("!true")
    assert silent.returncode != 0
    assert b"password=" not in silent.stdout


@pytest.mark.parametrize("found", [None, "git.exe"])
def test_no_git_gives_a_clear_message(monkeypatch: pytest.MonkeyPatch, found: str | None) -> None:
    """A missing git, or a git.exe of the current folder, starts nothing."""
    monkeypatch.setattr(github_repo.shutil, "which", lambda _name: found)
    with pytest.raises(RepoFetchError, match="Install Git for Windows"):
        github_repo.git_command()


def test_a_folder_with_read_only_files_goes_away(tmp_path: Path) -> None:
    """Git makes its objects read-only, and Windows deletes no read-only file."""
    folder = tmp_path / "repo"
    (folder / "objects").mkdir(parents=True)
    (folder / "objects" / "pack").write_bytes(b"x")
    (folder / "objects" / "pack").chmod(0o444)
    github_repo.remove_tree(folder)
    assert not folder.exists()


def test_a_lookup_error_names_the_git_command(tmp_path: Path) -> None:
    """The message shows ``git ls-remote``, not the program's path or a setting."""
    with pytest.raises(RepoFetchError, match="git ls-remote") as raised:
        git_access._lookup(["git", "ls-remote", str(tmp_path / "none")], "credential_helper", {})
    assert "core." not in str(raised.value)
