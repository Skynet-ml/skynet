"""Tests for git on Windows: exact files, kept modes and links, a size limit that ends every process, no prompt.

Each test runs two times: on any system with the Windows branch switched on, and on real Windows.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from ...local import git_access, workspace
from ...platform_compat import IS_WINDOWS
from .. import github_publish, github_repo
from ..github_repo import RepoFetchError, RepoTooLargeError
from ..repo_drafts import DraftFileError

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
    config.write_text(
        "[core]\n\tautocrlf = true\n\tlongpaths = false\n\tsymlinks = true\n\tfileMode = true\n"
        "[user]\n\tname = t\n\temail = t@t\n",
        encoding="utf-8",
    )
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


def _checkout(folder: Path) -> Path:
    """Make a repository with a link and a submodule path in its index.

    Args:
        folder: Its place.

    Returns:
        The repository.
    """
    folder.mkdir()
    _git(folder, "init", "--quiet")
    (folder / "link").write_bytes(b"run.sh")
    blob = _git(folder, "hash-object", "-w", "link")
    _git(folder, "update-index", "-z", "--index-info", data=f"120000 {blob}\tlink\0".encode())
    return folder


@pytest.mark.parametrize(
    "path",
    [
        *(".git./config", ".git /config", "git~1/config", "sub/GIT~12/config", ".git::$INDEX_ALLOCATION/config"),
        *("D:/evil.txt", "notes.txt:stream", "sub./a", "NUL", "com1.txt"),
    ],
)
def test_a_draft_cannot_reach_another_file_by_a_second_name(tmp_path: Path, path: str) -> None:
    """Git runs programs that .git/config names, so a draft may not write there by any name."""
    checkout = _checkout(tmp_path / "repo")
    before = (checkout / ".git" / "config").read_bytes()
    with pytest.raises(DraftFileError, match="Windows can keep"):
        github_repo.write_drafts(checkout, {"good.md": "x", path: "x"}, (), dict(os.environ))
    assert (checkout / ".git" / "config").read_bytes() == before
    assert not (checkout / "good.md").exists()


@pytest.mark.parametrize("path", ["LINK", "Link", "SUB/a.txt"])
def test_a_draft_cannot_change_a_link_or_a_submodule_in_another_case(tmp_path: Path, path: str) -> None:
    """Windows finds the same file for each case of a name."""
    checkout = _checkout(tmp_path / "repo")
    with pytest.raises(DraftFileError, match="read-only or a link"):
        github_repo.write_drafts(checkout, {path: "x"}, ("sub",), dict(os.environ))
    assert (checkout / "link").read_bytes() == b"run.sh"


def test_a_usual_draft_is_written(tmp_path: Path) -> None:
    """Names with dots, spaces, a tilde or Hebrew letters stay allowed."""
    checkout = _checkout(tmp_path / "repo")
    paths = [".github/a b.yml", "git~x", "v1.2/קובץ.md", ".gitignore", "console.log"]
    assert sorted(github_repo.write_drafts(checkout, dict.fromkeys(paths, "x"), (), dict(os.environ))) == sorted(paths)


def test_other_systems_keep_every_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a Mac or Linux these names are only names."""
    monkeypatch.setattr(github_repo, "IS_WINDOWS", False)
    assert not github_repo.windows_alias(tmp_path, "git~1/a:b.")


def test_a_draft_cannot_use_the_short_name_of_a_folder(tmp_path: Path) -> None:
    """Windows can give a long name a second, short one, and only the disk knows it."""
    if os.name != "nt":
        pytest.skip("only a Windows disk has short names")
    checkout = _checkout(tmp_path / "repo")
    folder = checkout / "a long folder name"
    folder.mkdir()
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(folder), buffer, len(buffer))
    short = Path(buffer.value).name
    if short in ("", folder.name):
        pytest.skip("this disk makes no short names")
    with pytest.raises(DraftFileError, match="Windows can keep"):
        github_repo.write_drafts(checkout, {f"{short}/a.txt": "x"}, ("a long folder name",), dict(os.environ))


def test_the_zip_refuses_a_draft_on_a_link(tmp_path: Path, origin: tuple[Path, str]) -> None:
    """The zip has the same guard as the push."""
    with pytest.raises(RepoFetchError, match="link"):
        github_repo.patched_repo_zip(
            "acme/app",
            origin[1],
            "",
            None,
            tmp_path / "work",
            remote=str(origin[0]),
            drafts={"link": "/etc/passwd"},
        )


def test_line_ends_stay_when_the_repository_marks_text(tmp_path: Path) -> None:
    """A file that .gitattributes calls text gets the line ends of the system, unless git is told otherwise."""
    config = Path(os.environ["GIT_CONFIG_GLOBAL"])
    config.write_text("[core]\n\teol = crlf\n", encoding="utf-8")
    checkout = _checkout(tmp_path / "repo")
    rows = [
        f"100644 {_git(checkout, 'hash-object', '-w', '--stdin', data=data)}\t{name}\0"
        for name, data in ((".gitattributes", b"* text\n"), ("a.txt", b"one\ntwo\n"))
    ]
    _git(checkout, "update-index", "-z", "--index-info", data="".join(rows).encode())
    github_repo._git(["checkout-index", "--all", "--force"], checkout, {})
    assert (checkout / "a.txt").read_bytes() == b"one\ntwo\n"


def test_an_error_in_another_code_page_keeps_its_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git for Windows can write a system error that is not UTF-8."""
    folder = _checkout(tmp_path / "repo")
    say = "alias.say=!printf 'fatal: no \\351 server\\n' >&2; exit 1"
    with pytest.raises(RepoFetchError, match=r"fatal: no . server"):
        github_repo._git(["-c", say, "say"], folder, {})
    with pytest.raises(RepoFetchError, match=r"fatal: no . server"):
        workspace._git(["-c", say, "say"], {}, "credential_helper")
    done = git_access._run(["git", "-c", say, "say"], 30)
    assert done.stderr.startswith("fatal: no ")


def test_a_name_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    """A name with a replaced letter would lose its mode without an error."""
    folder = _checkout(tmp_path / "repo")
    with pytest.raises(RepoFetchError, match="not UTF-8"):
        github_repo._git(["-c", "alias.say=!printf 'a\\351'", "say"], folder, {})


def test_no_look_at_the_folder_stays_after_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller deletes the folder next, so the size check must be over."""
    folder = _checkout(tmp_path / "repo")
    real, watchers = github_repo._folder_bytes, []

    def slow(path: Path) -> int:
        """Look slowly from the size check's own thread.

        Args:
            path: The folder.

        Returns:
            Its size.
        """
        if threading.current_thread() is not threading.main_thread():
            watchers.append(threading.current_thread())
            time.sleep(1)
        return real(path)

    monkeypatch.setattr(github_repo, "_folder_bytes", slow)
    github_repo.limited_git(["-c", "alias.nap=!sleep 0.5", "nap"], folder, dict(os.environ), seconds=60)
    assert watchers
    assert not watchers[0].is_alive()


def test_a_held_clone_is_not_called_a_folder_with_files(
    tmp_path: Path, origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A virus scanner that holds the clone gives its own message."""

    def held(_target: Path, _folder: Path) -> None:
        """Refuse the move as Windows does.

        Args:
            _target: The clone.
            _folder: Its place.
        """
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(git_access, "method_for", lambda _provider: "credential_helper")
    monkeypatch.setattr(git_access, "host_remote_and_env", lambda _method, _repository: (str(origin[0]), {}))
    monkeypatch.setattr(workspace, "_move", held)
    with pytest.raises(workspace.WorkspaceError, match="Another program"):
        workspace.ensure_clone(str(tmp_path / "state"), "acme/app")


def test_git_never_starts_the_users_password_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A password program from the user's environment would open a window."""
    program = tmp_path / "ask"
    program.write_bytes(b'#!/bin/sh\necho asked >> "$ASK_MARK"\necho x\n')
    program.chmod(0o755)
    mark = tmp_path / "mark"
    environment = {
        **os.environ,
        "ASK_MARK": mark.as_posix(),
        "GIT_ASKPASS": program.as_posix(),
        "SSH_ASKPASS": program.as_posix(),
        "GIT_TERMINAL_PROMPT": "0",
    }
    complete = github_repo.git_environment(environment)
    assert complete["GCM_INTERACTIVE"] == "never"
    done = github_repo.run_program(
        [*github_repo.git_command(), "-c", "credential.helper=", "credential", "fill"],
        env=complete,
        input=b"protocol=https\nhost=example.invalid\n\n",
        timeout=30,
    )
    assert done.returncode != 0
    assert not mark.exists()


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


def test_the_zip_has_the_change_and_the_script_mode(
    tmp_path: Path, origin: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The zip of a version takes modes from git, not from the disk."""

    class _Entry(zipfile.ZipInfo):
        """An entry that says it comes from Windows, as Python makes it there."""

        def __init__(self, *arguments: Any, **options: Any) -> None:
            """Make the entry.

            Args:
                *arguments: Its name and time.
                **options: The same by name.
            """
            super().__init__(*arguments, **options)
            self.create_system = 0

    monkeypatch.setattr(github_repo.zipfile, "ZipInfo", _Entry)
    bare, commit = origin
    patch = _patch(bare, commit, "run.sh", b"two", b"three")
    packed = github_repo.patched_repo_zip("acme/app", commit, patch, None, tmp_path / "work", remote=str(bare))
    with zipfile.ZipFile(packed) as tree:
        script = next(info for info in tree.infolist() if info.filename.endswith("run.sh"))
        assert (script.external_attr >> 16) & 0o111
        assert script.create_system == 3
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


@pytest.mark.parametrize(
    ("path", "extended"),
    [
        (r"C:\a\tree\.", r"\\?\C:\a\tree"),
        (r"C:\a\.\b\..\tree", r"\\?\C:\a\tree"),
        ("C:/a//tree/", r"\\?\C:\a\tree"),
        (r"\\?\C:\a\tree", r"\\?\C:\a\tree"),
        (r"\\server\share\a\..\tree", r"\\?\UNC\server\share\tree"),
    ],
)
def test_the_extended_path_has_no_part_that_windows_does_not_resolve(path: str, extended: str) -> None:
    """Windows takes this form as it is, so a "." or a "/" in it is an error."""
    assert github_repo.extended_path(path) == extended


def test_two_drafts_with_one_name_in_two_cases_are_refused(tmp_path: Path) -> None:
    """The second one would replace the first one without an error."""
    checkout = _checkout(tmp_path / "repo")
    with pytest.raises(DraftFileError, match="only in case"):
        github_repo.write_drafts(checkout, {"A.md": "x", "a.md": "y"}, (), dict(os.environ))
    assert not (checkout / "A.md").exists()


def test_a_link_to_a_name_that_is_not_utf8_gives_a_clear_error(tmp_path: Path) -> None:
    """The caller shows a fetch error to the user, and no other one."""
    checkout = _checkout(tmp_path / "repo")
    (checkout / "link").write_bytes(b"caf\xe9")
    member = tarfile.TarInfo("link")
    with pytest.raises(RepoFetchError, match="not UTF-8"):
        github_repo._indexed_member(checkout, {"link": "120000"})(member)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_the_zip_is_the_same_as_on_a_mac_when_the_commit_holds_crlf_in_a_text_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: bytes
) -> None:
    """A version's patch has LF, the patch of a commit has CRLF, and both make the zip of a Mac."""
    bare = _checkout(tmp_path / "origin")
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    files = {
        ".gitattributes": ("100644", b"* text=auto\n"),
        "a.txt": ("100644", b"one\r\ntwo\r\n"),
        "other.txt": ("100644", b"x\r\n"),
        "run.sh": ("100755", _SCRIPT),
    }
    rows = [
        f"{mode} {_git(bare, 'hash-object', '-w', '--no-filters', '--stdin', data=data)}\t{name}\0"
        for name, (mode, data) in files.items()
    ]
    _git(bare, "update-index", "-z", "--index-info", data="".join(rows).encode())
    _git(bare, "commit", "--quiet", "-m", "init")
    patch = (
        b"diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n one\n-two\n+three\n".replace(
            b"one\n-two\n+three\n", b"one" + ending + b"-two" + ending + b"+three" + ending
        ).decode()
        + "diff --git a/new.sh b/new.sh\nnew file mode 100755\n--- /dev/null\n+++ b/new.sh\n@@ -0,0 +1 @@\n+x\n"
    )

    def packed(name: str) -> dict[str, tuple[bytes, bool]]:
        """Make the zip.

        Args:
            name: Folder for the work.

        Returns:
            The bytes of each file, and whether it is a script.
        """
        archive = github_repo.patched_repo_zip(
            "acme/app", _git(bare, "rev-parse", "HEAD"), patch, None, tmp_path / name, remote=str(bare)
        )
        with zipfile.ZipFile(archive) as tree:
            return {
                info.filename: (tree.read(info), bool((info.external_attr >> 16) & 0o100)) for info in tree.infolist()
            }

    found = packed("windows")
    assert found["app/a.txt"] == (b"one" + ending + b"three" + ending, False)
    assert found["app/other.txt"] == (b"x\r\n", False)
    assert found["app/run.sh"] == (_SCRIPT, True)
    assert found["app/new.sh"] == (b"x\n", True)
    if not IS_WINDOWS:
        monkeypatch.setattr(github_repo, "IS_WINDOWS", False)
        # The user's own autocrlf setting of this test is not a setting of the Mac.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        assert packed("mac") == found
