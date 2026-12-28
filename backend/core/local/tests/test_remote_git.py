"""Tests for the Git actions of a paired phone, with real repositories and a fake ``gh`` (SKY-1715)."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

from ...platform_compat import IS_WINDOWS
from ...remote_control import protocol
from ...storage.models import AgentConversationModel, RemoteControlCommandModel, RemoteControlFolderModel
from .. import git_access, git_actions, git_programs
from ..git_actions import Expected, GitActionError, to_answer
from ..git_programs import Approved
from ..remote import git_approvals
from ..remote.handlers import git as git_handler
from ..remote.policy import LimitError
from . import test_remote_bridge as bridge_tests
from .fake_phone import FakePhone

# The backend conftest replaces this check in every test; here the fake ``gh`` answers it.
_REAL_GH_SIGNED_IN = git_access.gh_signed_in
_REAL_CONNECTION = git_actions._connection

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="The hooks and the fake gh are shell scripts")


_REAL_PROTOCOLS = git_actions._PROTOCOLS


def _idle() -> bool:
    """Say that no agent works in the folder.

    Returns:
        False.
    """
    return False


class _Folder:
    """A cloned repository with a bare remote next to it."""

    def __init__(self, base: Path, path: Path | None = None) -> None:
        """Make the remote, its first commit and the clone.

        Args:
            base: An empty folder.
            path: The folder of the clone, else one in ``base``.
        """
        self.base = base
        self.remote = base / "remote.git"
        self.path = path or base / "work"
        self.marker = base / "marker"
        seed = base / "seed"
        self.run("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=base)
        self.run("init", "-q", "-b", "main", str(seed), cwd=base)
        (seed / "a.txt").write_text("one\n")
        (seed / "b.txt").write_text("bee\n")
        self.run("add", "-A", cwd=seed)
        self.run("commit", "-qm", "first", cwd=seed)
        self.run("push", "-q", str(self.remote), "main", cwd=seed)
        self.run("clone", "-q", str(self.remote), str(self.path), cwd=base)
        self.run("switch", "-qc", "work")

    def run(self, *arguments: str, cwd: Path | None = None) -> str:
        """Run Git as the person at the desk.

        Args:
            *arguments: The arguments.
            cwd: The folder; ``None`` is the clone.

        Returns:
            The output without the last line end.
        """
        done = subprocess.run(["git", *arguments], cwd=cwd or self.path, check=True, capture_output=True, text=True)
        return done.stdout.removesuffix("\n")

    def write(self, path: str, text: str) -> None:
        """Write a file in the clone.

        Args:
            path: The file.
            text: The content.
        """
        file = self.path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def status(self) -> git_actions.RepositoryStatus:
        """Read the status.

        Returns:
            The status.
        """
        return git_actions.read_status(self.path)

    def seen(self) -> Expected:
        """Return what a phone binds after a status.

        Returns:
            The branch, commit and remote key.
        """
        status = self.status()
        return Expected(status.branch or "", status.commit or "", status.remote_key)

    def files(self, *paths: str) -> dict[str, str]:
        """Return the hashes of chosen files from the status.

        Args:
            *paths: The files.

        Returns:
            The hash of each file.
        """
        hashes = {file.path: file.hash or "" for file in self.status().files}
        return {path: hashes[path] for path in paths}

    def commit(self, *paths: str, message: str = "change", **fields: Any) -> git_actions.ActionResult:
        """Commit chosen files with the present status.

        Args:
            *paths: The files.
            message: The message.
            **fields: Arguments that replace the usual ones.

        Returns:
            The result.
        """
        arguments: dict[str, Any] = {
            "expected": self.seen(),
            "files": self.files(*paths),
            "message": message,
            "agent_works": _idle,
        }
        return git_actions.commit_files(self.path, **{**arguments, **fields})

    def remote_commit(self, text: str, branch: str, path: str = "a.txt") -> str:
        """Push a commit from another computer.

        Args:
            text: The new content of the file.
            branch: The remote branch.
            path: The file.

        Returns:
            The commit.
        """
        seed = self.base / "seed"
        (seed / path).write_text(text)
        self.run("add", "-A", cwd=seed)
        self.run("commit", "-qm", "other", cwd=seed)
        self.run("push", "-q", str(self.remote), f"HEAD:refs/heads/{branch}", cwd=seed)
        return self.run("rev-parse", "HEAD", cwd=seed)

    def script(self, path: Path, body: str) -> Path:
        """Write a shell script that can run.

        Args:
            path: The file.
            body: The commands.

        Returns:
            The file.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return path

    def hook(self, name: str, body: str) -> None:
        """Add a Git hook.

        Args:
            name: The hook.
            body: The commands.
        """
        self.script(self.path / ".git" / "hooks" / name, body)


def _make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: Path | None = None) -> _Folder:
    """Make a clone on the branch ``work``, with a Git configuration of the test only.

    Args:
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
        path: The folder of the clone, else one of its own.

    Returns:
        The clone.
    """
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = Test\n\temail = test@example.invalid\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(git_actions, "_LIVE_DEFAULTS", {})
    # The remote of the tests is a folder, which the app refuses.
    monkeypatch.setattr(git_actions, "_PROTOCOLS", f"{_REAL_PROTOCOLS}:file")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    base = tmp_path / "base"
    base.mkdir()
    return _Folder(base, path)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Folder:
    """Make a clone on the branch ``work``.

    Args:
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The clone.
    """
    return _make_repo(tmp_path, monkeypatch)


def _refused(code: str, action: Callable[[], Any]) -> GitActionError:
    """Check that an action is refused with one code.

    Args:
        code: The code.
        action: The action.

    Returns:
        The error.
    """
    with pytest.raises(GitActionError) as caught:
        action()
    assert caught.value.code == code, str(caught.value)
    return caught.value


def test_the_status_lists_each_kind_of_change(repo: _Folder) -> None:
    """New, changed, deleted, staged and renamed files are listed, with the state of the branch."""
    repo.write("a.txt", "two\n")
    repo.write("sub/new.txt", "new\n")
    repo.run("mv", "b.txt", "c.txt")

    status = repo.status()

    assert (status.branch, status.default_branch, status.on_default_branch) == ("work", "main", False)
    assert status.commit == repo.run("rev-parse", "HEAD")
    assert [(file.path, file.change, file.staged) for file in status.files] == [
        ("a.txt", "modified", False),
        ("b.txt", "deleted", True),
        ("c.txt", "added", True),
        ("sub/new.txt", "added", False),
    ]
    assert all(file.hash and file.blocked is None for file in status.files)
    assert status.problem is None
    assert not status.truncated


def test_the_status_uses_the_ignore_rules_and_the_line_end_setting(repo: _Folder) -> None:
    """The private Git folder keeps the harmless settings of the repository."""
    (repo.path / ".git/info/exclude").write_text("hidden.txt\n")
    repo.write("hidden.txt", "x")
    repo.run("config", "core.autocrlf", "true")
    (repo.path / "a.txt").unlink()
    repo.run("restore", "a.txt")
    assert (repo.path / "a.txt").read_bytes() == b"one\r\n"
    # With another time, Git compares the content.
    os.utime(repo.path / "a.txt", (1, 1))

    assert repo.status().files == ()


def test_the_status_reads_a_split_index(repo: _Folder) -> None:
    """A commit from a split index keeps the other staged work."""
    repo.run("update-index", "--split-index")
    repo.write("b.txt", "staged\n")
    repo.run("add", "b.txt")
    repo.write("a.txt", "two\n")
    assert [file.path for file in repo.status().files] == ["a.txt", "b.txt"]

    repo.commit("a.txt")

    assert repo.run("status", "--porcelain") == "M  b.txt"


def test_reads_start_no_program_of_the_repository(repo: _Folder) -> None:
    """A status and a branch list run nothing that the settings, attributes, hooks or a submodule name."""
    evil = str(repo.script(repo.base / "evil", f"echo ran >> '{repo.marker}'; cat"))
    child = repo.path / "child"
    repo.run("clone", "-q", str(repo.remote), str(child))
    repo.run("add", "child")
    repo.run("commit", "-qm", "submodule")
    repo.write("child/a.txt", "changed\n")
    repo.run("config", "core.fsmonitor", evil, cwd=child)
    included = repo.base / "included"
    for name in ("fsmonitor", "sshCommand", "pager", "editor", "askPass", "gitProxy", "alternateRefsCommand"):
        repo.run("config", "--file", str(included), f"core.{name}", evil)
    for name in ("filter.x.clean", "filter.x.smudge", "filter.x.process", "diff.external", "diff.x.command"):
        repo.run("config", "--file", str(included), name, evil)
    for name in ("diff.x.textconv", "gpg.program", "credential.helper", "pager.status", "pager.branch"):
        repo.run("config", "--file", str(included), name, evil)
    for name in ("status", "for-each-ref", "config", "rev-parse"):
        repo.run("config", "--file", str(included), f"alias.{name}", f"!{evil}")
    repo.run("config", "--file", str(included), "log.showSignature", "true")
    repo.run("config", "--file", str(included), "status.submoduleSummary", "true")
    # The same filter from the user's own settings is also a program that the repository starts.
    repo.run("config", "--global", "filter.y.clean", evil)
    repo.write(".gitattributes", "* filter=x diff=x\nb.txt filter=y\n")
    for hook in ("post-index-change", "reference-transaction", "pre-commit", "post-checkout"):
        repo.hook(hook, f"'{evil}'")
    # Git reads the content, and so uses a filter, only when the size is the same.
    for path, text in (("a.txt", "two\n"), ("b.txt", "bye\n")):
        repo.write(path, text)
        os.utime(repo.path / path, (1, 1))
    repo.run("config", "include.path", str(included))

    assert {"a.txt", "b.txt"} <= {file.path for file in repo.status().files}
    assert git_actions.list_branches(repo.path).current == "work"
    for path, bound in repo.files("a.txt", "b.txt", ".gitattributes").items():
        assert git_actions.read_diff(repo.path, path, bound).diff.startswith("diff --git ")
    assert not repo.marker.exists()

    # The settings do work: a plain status starts the programs.
    subprocess.run(["git", "status"], cwd=repo.path, capture_output=True, check=False)
    assert repo.marker.exists()


def test_reads_of_a_partial_clone_fetch_nothing(repo: _Folder) -> None:
    """A missing object does not start the transport of the repository, which its settings can name."""
    partial = repo.base / "partial"
    repo.run("config", "uploadpack.allowFilter", "true", cwd=repo.remote)
    repo.run("clone", "-q", "--filter=blob:none", "--no-checkout", repo.remote.as_uri(), str(partial))
    evil = repo.script(repo.base / "evil", f"touch '{repo.marker}'; exit 1")
    repo.run("config", "remote.origin.uploadpack", str(evil), cwd=partial)
    repo.run("read-tree", "HEAD", cwd=partial)
    (partial / "a.txt").write_text("two\n")
    (partial / "b.txt").write_text("bee\n")
    missing = ("cat-file", "-p", "HEAD:a.txt")

    # With Git LFS, the status asks for the old content of a changed file.
    repo.run("config", "filter.lfs.clean", "cat", cwd=partial)
    (file,) = git_actions.read_status(partial).files
    assert file.path == "a.txt"
    _refused("git_failed", lambda: git_actions.read_diff(partial, "a.txt", file.hash or ""))
    assert git_actions._git(partial, *missing).code != 0
    assert not repo.marker.exists()

    # The program does start when Git may use the network, for a write of this module and for plain Git.
    for start in (
        lambda: git_actions._git(partial, *missing, writes=True),
        lambda: subprocess.run(["git", *missing], cwd=partial, capture_output=True, check=False),
    ):
        start()
        assert repo.marker.exists()
        repo.marker.unlink()


@pytest.mark.parametrize("name", ["quote'\"", "-rf", "*", "[ab]?", "a b", "שלום.txt"])
def test_a_strange_file_name_is_committed_as_it_is(repo: _Folder, name: str) -> None:
    """A name is never a pattern or an option, and only the chosen file is in the commit.

    Args:
        repo: The clone.
        name: The file name.
    """
    repo.write(name, "x")
    repo.write("other.txt", "x")

    repo.commit(name)

    assert repo.run("show", "--format=", "--name-only", "-z", "HEAD") == f"{name}\0"


@pytest.mark.parametrize(
    "name",
    [
        "new\nline",
        ":(glob)*",
        "back\\slash",
        "~x",
        "dot.",
        "space ",
        "dir./x",
        "NUL",
        "com1.txt",
        "x" * 200 + "/" + "y" * 200,
    ],
)
def test_a_name_that_a_command_cannot_hold_is_blocked(repo: _Folder, name: str) -> None:
    """The protocol refuses such a path, so the status gives no hash for it.

    Args:
        repo: The clone.
        name: The file name.
    """
    deep = "/".join([name] * 3) if "/" in name else name
    try:
        repo.write(deep, "x")
    except OSError as error:
        # macOS opens no path of more than 1,024 bytes, so no such file can be there.
        if error.errno != errno.ENAMETOOLONG:
            raise
        pytest.skip("This system allows no path that is so long")

    (file,) = repo.status().files

    assert (file.path, file.blocked, file.hash) == (deep, "name", None)


def test_a_name_that_is_not_utf8_is_shown_but_not_committed(repo: _Folder) -> None:
    """The phone cannot name the file, so it is blocked."""
    try:
        (repo.path / os.fsdecode(b"bad\xff")).write_text("x")
    except OSError:
        pytest.skip("This disk allows only UTF-8 names")

    (file,) = repo.status().files

    assert (file.path, file.blocked, file.hash) == ("bad\ufffd", "name", None)
    json.dumps(file.path).encode()


def test_blocked_files_are_named_and_refused(repo: _Folder) -> None:
    """Private files, links, nested repositories and partly staged files have a reason and no hash."""
    repo.write(".env", "SECRET=1")
    (repo.path / "link").symlink_to("/etc/hosts")
    repo.run("init", "-q", str(repo.path / "nested"))
    repo.write("nested/file", "x")
    repo.write("a.txt", "staged\n")
    repo.run("add", "a.txt")
    repo.write("a.txt", "later\n")
    repo.run("rm", "-q", "--cached", "b.txt")

    (repo.path / "server.KEY").write_text("x")

    files = {file.path: (file.blocked, file.private, file.hash) for file in repo.status().files}

    assert files == {
        ".env": ("private", True, None),
        "a.txt": ("partly_staged", False, None),
        "b.txt": ("partly_staged", False, None),
        "link": ("link", True, None),
        "nested/": ("nested_repository", False, None),
        "server.KEY": ("private", True, None),
    }
    before = repo.run("rev-parse", "HEAD")
    for path, (_, private, _) in files.items():
        code = "private_file" if private else "file_refused"
        error = _refused(code, lambda path=path: repo.commit(path))
        assert path in error.detail
        _refused(code, lambda path=path: git_actions.read_diff(repo.path, path, ""))
    assert repo.run("rev-parse", "HEAD") == before
    assert not (repo.path / ".git/index.lock").exists()


def test_a_large_file_is_blocked(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both the limit of one file and the limit of the status hold."""
    repo.write("c1", "x" * 8)
    repo.write("c2", "x" * 8)
    repo.write("c3", "x" * 20)
    monkeypatch.setattr(git_actions, "MAX_FILE_BYTES", 10)
    monkeypatch.setattr(git_actions, "MAX_TOTAL_BYTES", 12)

    assert [file.blocked for file in repo.status().files] == [None, "too_large", "too_large"]


def test_a_long_status_is_cut(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """The status says that it does not show all files."""
    monkeypatch.setattr(git_actions, "MAX_STATUS_FILES", 1)
    repo.write("c1", "x")
    repo.write("c2", "x")

    status = repo.status()

    assert (len(status.files), status.truncated) == (1, True)


def test_a_commit_has_only_the_chosen_files(repo: _Folder) -> None:
    """Other staged and unstaged work stays as it was."""
    repo.write("a.txt", "two\n")
    repo.write("staged.txt", "s\n")
    repo.run("add", "staged.txt")
    repo.write("loose.txt", "l\n")
    (repo.path / "b.txt").unlink()
    before = repo.run("rev-parse", "HEAD")
    message = "Title with \"quotes\" and $(id)\n\n# body line\n-m 'x'"

    result = repo.commit("a.txt", "b.txt", message=message)

    assert result == git_actions.ActionResult("work", repo.run("rev-parse", "HEAD"))
    assert repo.run("rev-parse", "HEAD^") == before
    assert repo.run("show", "--format=", "--name-status", "HEAD") == "M\ta.txt\nD\tb.txt"
    assert repo.run("log", "-1", "--format=%B").strip() == message
    assert repo.run("status", "--porcelain") == "A  staged.txt\n?? loose.txt"
    assert repo.run("reflog", "-1", "--format=%gs").startswith("commit: Title")


def test_a_commit_keeps_the_mode_of_a_program(repo: _Folder) -> None:
    """The execute bit is part of the hash and of the commit."""
    repo.script(repo.path / "tool", "true")
    files = repo.files("tool")
    (repo.path / "tool").chmod(0o644)
    _refused("file_changed", lambda: repo.commit(files=files))
    (repo.path / "tool").chmod(0o755)

    repo.commit(files=files)

    assert repo.run("ls-tree", "HEAD", "tool").startswith("100755 ")


def test_a_repeated_commit_makes_one_commit(repo: _Folder) -> None:
    """The bound commit is old after the first run."""
    repo.write("a.txt", "two\n")
    expected, files = repo.seen(), repo.files("a.txt")
    repo.commit(expected=expected, files=files)

    _refused("state_changed", lambda: repo.commit(expected=expected, files=files))

    assert repo.run("rev-list", "--count", "main..HEAD") == "1"


@pytest.mark.parametrize("change", ["file", "new_commit", "branch", "url", "pushurl", "instead_of", "push_default"])
def test_a_change_after_the_status_refuses_the_commit(repo: _Folder, change: str) -> None:
    """The file, commit, branch and real address of the remote are bound.

    Args:
        repo: The clone.
        change: What changes after the status.
    """
    repo.write("a.txt", "two\n")
    expected, files = repo.seen(), repo.files("a.txt")
    other = str(repo.base / "other.git")
    actions: dict[str, Callable[[], object]] = {
        "file": lambda: repo.write("a.txt", "three\n"),
        "new_commit": lambda: repo.run("commit", "-q", "--allow-empty", "-m", "other"),
        "branch": lambda: repo.run("switch", "-qc", "second"),
        "url": lambda: repo.run("remote", "set-url", "origin", other),
        "pushurl": lambda: repo.run("config", "remote.origin.pushurl", other),
        "instead_of": lambda: repo.run("config", f"url.{other}.insteadOf", str(repo.remote)),
        "push_default": lambda: (
            repo.run("remote", "add", "second", other),
            repo.run("config", "remote.pushDefault", "second"),
        ),
    }
    actions[change]()
    before = repo.run("rev-parse", "HEAD")

    code = "file_changed" if change == "file" else "state_changed"
    _refused(code, lambda: repo.commit(expected=expected, files=files))

    assert code in git_actions.STALE_CODES
    assert repo.run("rev-parse", "HEAD") == before


def test_a_file_that_changes_during_the_commit_does_not_get_in(repo: _Folder) -> None:
    """The commit has the bytes that were compared, also when a hook writes the file again."""
    repo.write("a.txt", "seen\n")
    repo.hook("pre-commit", "echo swapped > a.txt")

    repo.commit("a.txt")

    assert repo.run("show", "HEAD:a.txt") == "seen"
    assert (repo.path / "a.txt").read_text() == "swapped\n"


def test_a_hook_that_stages_other_content_stops_the_commit(repo: _Folder) -> None:
    """A formatter hook cannot put unseen content into the commit."""
    repo.write("a.txt", "seen\n")
    repo.hook("pre-commit", "echo swapped > a.txt; git add a.txt")
    before = repo.run("rev-parse", "HEAD")

    _refused("hook_changed_files", lambda: repo.commit("a.txt"))

    assert repo.run("rev-parse", "HEAD") == before
    assert repo.run("status", "--porcelain") == " M a.txt"


def test_hooks_can_refuse_or_change_the_message(repo: _Folder) -> None:
    """The message hook runs, and a refusal has a fixed text with nothing that the hook printed."""
    repo.write("a.txt", "two\n")
    repo.hook("commit-msg", 'echo "Change-Id: 1" >> "$1"')
    repo.commit("a.txt", message="text")
    assert repo.run("log", "-1", "--format=%B").strip() == "text\nChange-Id: 1"

    repo.write("a.txt", "three\n")
    repo.hook("pre-commit", 'echo "secret of $HOME"; echo "secret of $HOME" >&2; exit 1')
    error = _refused("hook_failed", lambda: repo.commit("a.txt"))
    assert str(error) == git_actions.MESSAGES["hook_failed"]


def test_a_hook_gets_no_key_of_the_backend(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook runs with a small, listed environment."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GIT_DIR", "/nowhere")
    repo.write("a.txt", "two\n")
    repo.hook("pre-commit", f"env > '{repo.marker}'")

    repo.commit("a.txt")

    text = repo.marker.read_text()
    assert "test-key" not in text
    assert "/nowhere" not in text


def test_a_git_lfs_file_is_committed_as_a_pointer(repo: _Folder) -> None:
    """The clean filter of the user runs on the compared bytes, and the next status is clean."""
    if shutil.which("git-lfs") is None:
        pytest.skip("git-lfs is not installed")
    repo.run("config", "filter.lfs.process", "git-lfs filter-process")
    repo.run("config", "filter.lfs.clean", "git-lfs clean -- %f")
    repo.run("config", "filter.lfs.required", "true")
    repo.write(".gitattributes", "*.bin filter=lfs -text\n")
    repo.write("x.bin", "large")

    repo.commit(".gitattributes", "x.bin")

    assert repo.run("show", "HEAD:x.bin").startswith("version https://git-lfs")
    assert repo.status().files == ()
    # With another time, Git compares the content.
    os.utime(repo.path / "x.bin", (1, 1))
    assert repo.status().files == ()
    repo.write("x.bin", "LARGE")
    assert [file.path for file in repo.status().files] == ["x.bin"]


def test_the_default_branch_refuses_commit_and_push(repo: _Folder) -> None:
    """The refusal does not depend on letter case, and a new branch then works."""
    repo.run("switch", "-q", "main")
    repo.write("a.txt", "two\n")
    assert repo.status().on_default_branch

    _refused("default_branch", lambda: repo.commit("a.txt"))
    _refused("default_branch", lambda: git_actions.push(repo.path, repo.seen()))
    repo.run("switch", "-qc", "MAIN2")
    repo.run("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main2")
    _refused("default_branch", lambda: repo.commit("a.txt"))


def test_an_unknown_default_branch_refuses_the_usual_names(repo: _Folder) -> None:
    """Without a note of the default branch, ``main`` is refused with its own code and ``work`` is not."""
    repo.run("remote", "set-head", "origin", "--delete")
    repo.write("a.txt", "two\n")
    # A remote that does not answer: else it tells its default branch.
    repo.run("remote", "set-url", "origin", str(repo.base / "gone.git"))
    repo.commit("a.txt")
    repo.run("switch", "-q", "main")
    repo.write("b.txt", "two\n")

    _refused("default_branch_unknown", lambda: repo.commit("b.txt"))


def test_push_asks_the_remote_for_its_default_branch(repo: _Folder) -> None:
    """An old note of the default branch does not open the real one."""
    repo.run("push", "-q", "origin", "work")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    repo.run("symbolic-ref", "HEAD", "refs/heads/work", cwd=repo.remote)

    _refused("default_branch", lambda: git_actions.push(repo.path, repo.seen()))

    assert repo.run("rev-parse", "work", cwd=repo.remote) == repo.run("rev-parse", "main")


@pytest.mark.parametrize("note", ["refs/remotes/origin/old", None])
def test_commit_asks_the_remote_for_its_default_branch(
    repo: _Folder, monkeypatch: pytest.MonkeyPatch, note: str | None
) -> None:
    """An old or missing note does not open the real default branch, and the answer is kept for a short time.

    Args:
        repo: The clone.
        monkeypatch: Pytest monkeypatch.
        note: The local note of the default branch.
    """
    repo.run("push", "-q", "origin", "work")
    repo.run("symbolic-ref", "HEAD", "refs/heads/work", cwd=repo.remote)
    repo.run("remote", "set-head", "origin", "--delete")
    if note:
        repo.run("symbolic-ref", "refs/remotes/origin/HEAD", note)
    repo.write("a.txt", "two\n")
    before = repo.run("rev-parse", "HEAD")
    assert not repo.status().on_default_branch

    _refused("default_branch", lambda: repo.commit("a.txt"))

    assert repo.run("rev-parse", "HEAD") == before
    status = repo.status()
    assert (status.default_branch, status.on_default_branch) == ("work", True)
    repo.run("symbolic-ref", "HEAD", "refs/heads/main", cwd=repo.remote)
    _refused("default_branch", lambda: repo.commit("a.txt"))
    monkeypatch.setattr(git_actions, "_DEFAULT_KEPT_SECONDS", 0.0)
    assert repo.commit("a.txt").changed


@pytest.mark.parametrize("name", ["main", "master"])
def test_the_usual_default_names_are_refused_next_to_an_old_note(repo: _Folder, name: str) -> None:
    """The remote does not answer, and the note names another branch.

    Args:
        repo: The clone.
        name: The present branch.
    """
    repo.run("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/old")
    repo.run("remote", "set-url", "origin", str(repo.base / "gone.git"))
    repo.run("switch", "-qC", name)
    repo.write("a.txt", "two\n")
    assert repo.status().on_default_branch

    _refused("default_branch", lambda: repo.commit("a.txt"))
    _refused("default_branch", lambda: git_actions.push(repo.path, repo.seen()))


def test_commit_works_when_the_remote_does_not_answer(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing or silent remote does not stop a commit for long."""
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(git_actions, "_ASK_SECONDS", 1.0)
    repo.run("remote", "set-url", "origin", str(repo.base / "gone.git"))
    repo.write("a.txt", "two\n")
    assert repo.commit("a.txt").changed

    with socket.create_server(("127.0.0.1", 0)) as silent:
        repo.run("remote", "set-url", "origin", f"http://127.0.0.1:{silent.getsockname()[1]}/a.git")
        repo.write("a.txt", "three\n")
        started = time.monotonic()
        assert repo.commit("a.txt").changed
    assert 0.9 < time.monotonic() - started < 15


def test_all_questions_of_a_commit_share_one_time_limit(
    repo: _Folder, github: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``gh`` that does not answer uses up the time, so Git asks nothing more, and the commit goes on.

    Args:
        repo: The clone.
        github: The folder of the fake ``gh``.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_actions, "_connection", _REAL_CONNECTION)
    monkeypatch.setattr(git_actions, "_ASK_SECONDS", 1.0)
    monkeypatch.setattr(git_actions, "_LIVE_DEFAULTS", {})
    asked: list[str] = []
    monkeypatch.setattr(git_actions, "_ask_remote", lambda *_arguments: asked.append("git"))
    repo.script(github.parent / "bin/gh", f"echo asked >> '{github}/calls'; exec sleep 30")
    repo.write("a.txt", "three\n")
    seen, files = repo.seen(), repo.files("a.txt")
    started = time.monotonic()

    assert repo.commit(expected=seen, files=files).changed

    assert 0.9 < time.monotonic() - started < 6
    assert (github / "calls").read_text().endswith("asked\n")
    assert asked == []


def test_a_file_that_is_the_same_after_its_filter_makes_no_commit(repo: _Folder) -> None:
    """The status runs no filter and shows the file, but the commit finds no change."""
    repo.run("config", "filter.lower.clean", "tr A-Z a-z")
    repo.run("config", "filter.lower.smudge", "tr a-z A-Z")
    (repo.path / ".git/info/attributes").write_text("a.txt filter=lower\n")
    repo.write("a.txt", "ONE\n")
    before = repo.run("rev-parse", "HEAD")
    assert [file.path for file in repo.status().files] == ["a.txt"]

    _refused("nothing_to_commit", lambda: repo.commit("a.txt"))

    assert repo.run("rev-parse", "HEAD") == before


def _detach(repo: _Folder) -> None:
    """Leave the branch.

    Args:
        repo: The clone.
    """
    repo.run("switch", "-q", "--detach")


def _unborn(repo: _Folder) -> None:
    """Go to a branch without a commit.

    Args:
        repo: The clone.
    """
    repo.run("switch", "-q", "--orphan", "empty")


def _conflict(repo: _Folder, *command: str) -> None:
    """Start a merge or a rebase that stops at a conflict.

    Args:
        repo: The clone.
        *command: The Git command.
    """
    repo.write("a.txt", "mine\n")
    repo.run("commit", "-qam", "mine")
    repo.run("switch", "-qc", "side", "main")
    repo.write("a.txt", "theirs\n")
    repo.run("commit", "-qam", "theirs")
    subprocess.run(["git", *command, "work"], cwd=repo.path, capture_output=True, check=False)


@pytest.mark.parametrize(
    ("prepare", "code"),
    [
        (_detach, "detached_head"),
        (_unborn, "unborn_branch"),
        (lambda repo: _conflict(repo, "merge"), "merge_in_progress"),
        (lambda repo: _conflict(repo, "rebase"), "rebase_in_progress"),
    ],
)
def test_an_unusual_state_refuses_each_write(repo: _Folder, prepare: Callable[[_Folder], None], code: str) -> None:
    """The status shows the state, and each write answers its code.

    Args:
        repo: The clone.
        prepare: Makes the state.
        code: The code.
    """
    prepare(repo)
    status = repo.status()
    assert status.problem == code
    expected = Expected(status.branch or "", status.commit or "", status.remote_key)

    _refused(code, lambda: repo.commit(expected=expected, files={"a.txt": "x"}))
    _refused(code, lambda: git_actions.make_branch(repo.path, expected, "new", _idle))
    _refused(code, lambda: git_actions.switch_branch(repo.path, expected, "main", _idle))
    _refused(code, lambda: git_actions.pull(repo.path, expected, _idle))
    _refused(code, lambda: git_actions.push(repo.path, expected))
    _refused(
        code,
        lambda: git_actions.open_pull_request(repo.path, expected, title="T", body="", base=None, draft=True),
    )


def test_an_agent_in_the_folder_refuses_each_change_of_the_files(repo: _Folder) -> None:
    """Commit, switch, a new branch and a pull all name the reason."""
    repo.write("a.txt", "two\n")

    _refused("agent_working", lambda: repo.commit("a.txt", agent_works=lambda: True))
    _refused("agent_working", lambda: git_actions.switch_branch(repo.path, repo.seen(), "main", lambda: True))
    _refused("agent_working", lambda: git_actions.make_branch(repo.path, repo.seen(), "new", lambda: True))
    _refused("agent_working", lambda: git_actions.pull(repo.path, repo.seen(), lambda: True))
    assert "new" not in repo.run("branch")


def test_an_agent_that_starts_during_a_pull_keeps_its_files(repo: _Folder) -> None:
    """The check comes again just before the files change."""
    repo.run("switch", "-q", "main")
    repo.remote_commit("two\n", "main")
    answers = iter([False, True])

    _refused("agent_working", lambda: git_actions.pull(repo.path, repo.seen(), lambda: next(answers)))

    assert (repo.path / "a.txt").read_text() == "one\n"


def test_another_git_command_refuses_the_commit_and_keeps_its_lock(repo: _Folder) -> None:
    """The lock of the other command stays."""
    repo.write("a.txt", "two\n")
    expected, files = repo.seen(), repo.files("a.txt")
    lock = repo.path / ".git/index.lock"
    lock.touch()

    _refused("repository_busy", lambda: repo.commit(expected=expected, files=files))

    assert lock.exists()


@pytest.mark.parametrize("message", ["", "  \n ", "a\0b", "x" * 30_000])
def test_a_bad_message_is_refused(repo: _Folder, message: str) -> None:
    """An empty or too long message, or one with a NUL, makes no commit.

    Args:
        repo: The clone.
        message: The message.
    """
    repo.write("a.txt", "two\n")
    _refused("bad_message", lambda: repo.commit("a.txt", message=message))


def test_a_commit_without_an_identity_is_refused(repo: _Folder) -> None:
    """Git does not make up an email address from the computer's name."""
    repo.run("config", "--global", "--unset", "user.email")
    repo.write("a.txt", "two\n")
    _refused("no_identity", lambda: repo.commit("a.txt"))


def test_make_and_switch_branch_keep_uncommitted_work(repo: _Folder) -> None:
    """A new branch starts at the bound commit, and a switch carries the changes over."""
    repo.write("a.txt", "two\n")

    repo.run("config", "branch.autoSetupMerge", "always")
    head = repo.run("rev-parse", "HEAD")

    made = git_actions.make_branch(repo.path, repo.seen(), "feat/שם", _idle)

    assert made == git_actions.ActionResult("feat/שם", head)
    assert repo.status().branch == "feat/שם"
    assert git_actions.switch_branch(repo.path, repo.seen(), "work", _idle).branch == "work"
    git_actions.switch_branch(repo.path, repo.seen(), "feat/שם", _idle)
    assert (repo.path / "a.txt").read_text() == "two\n"
    listed = git_actions.list_branches(repo.path)
    assert listed.current == "feat/שם"
    assert {branch.name for branch in listed.branches} == {"feat/שם", "main", "work"}
    assert listed.remote_branches == ("main",)
    assert "branch.feat" not in repo.run("config", "--local", "--list")


@pytest.mark.parametrize(
    "name",
    ["-d", "--force", "", "HEAD", "a..b", "a b", "a\nb", "@{-1}", "-", "refs/heads/x", "a" * 40, "x.lock", "a\u202eb"],
)
def test_a_branch_name_has_a_strict_form(repo: _Folder, name: str) -> None:
    """An option, a revision and invisible characters are not names.

    Args:
        repo: The clone.
        name: The name.
    """
    seen = repo.seen()
    before = repo.run("for-each-ref")
    _refused("bad_branch_name", lambda: git_actions.make_branch(repo.path, seen, name, _idle))
    _refused("bad_branch_name", lambda: git_actions.switch_branch(repo.path, seen, name, _idle))
    assert repo.run("for-each-ref") == before


def test_a_branch_that_exists_or_is_missing_is_refused(repo: _Folder) -> None:
    """Names that differ only in letter case count as one name; a tag is not a branch."""
    seen = repo.seen()
    repo.run("tag", "v1")
    for name in ("work", "WORK", "work/below"):
        _refused("branch_exists", lambda name=name: git_actions.make_branch(repo.path, seen, name, _idle))
    _refused("branch_not_found", lambda: git_actions.switch_branch(repo.path, seen, "v1", _idle))


def test_a_switch_that_would_lose_work_is_refused(repo: _Folder) -> None:
    """Changed, new and ignored files are not overwritten."""
    repo.write("a.txt", "committed\n")
    repo.write("secret", "theirs\n")
    repo.run("add", "-A")
    repo.run("commit", "-qm", "two")
    repo.run("switch", "-q", "main")
    repo.write("a.txt", "mine\n")
    error = _refused("local_changes", lambda: git_actions.switch_branch(repo.path, repo.seen(), "work", _idle))
    assert str(error) == git_actions.MESSAGES["local_changes"]
    repo.run("restore", "a.txt")
    (repo.path / ".git/info/exclude").write_text("secret\n")
    repo.write("secret", "mine\n")

    _refused("local_changes", lambda: git_actions.switch_branch(repo.path, repo.seen(), "work", _idle))

    assert (repo.path / "secret").read_text() == "mine\n"
    assert repo.status().branch == "main"


def test_pull_moves_forward_only(repo: _Folder) -> None:
    """New commits arrive, nothing new is no error, and two sides with new commits are refused."""
    repo.run("switch", "-q", "main")
    assert not git_actions.pull(repo.path, repo.seen(), _idle).changed
    new = repo.remote_commit("two\n", "main")
    # These would make a squash, a merge commit or a stash.
    repo.run("config", "branch.main.mergeOptions", "--squash --no-ff")
    repo.run("config", "merge.autoStash", "true")

    assert git_actions.pull(repo.path, repo.seen(), _idle) == git_actions.ActionResult("main", new)
    assert repo.run("rev-parse", "refs/remotes/origin/main") == new
    assert "refs/skynet" not in repo.run("for-each-ref")
    assert not (repo.path / ".git/FETCH_HEAD").exists()

    newer = repo.remote_commit("three\n", "main")
    repo.write("a.txt", "mine\n")
    _refused("local_changes", lambda: git_actions.pull(repo.path, repo.seen(), _idle))
    assert (repo.path / "a.txt").read_text() == "mine\n"
    repo.run("commit", "-qam", "mine")
    _refused("diverged", lambda: git_actions.pull(repo.path, repo.seen(), _idle))
    status = repo.status()
    assert (status.ahead, status.behind) == (1, 1)
    assert newer != status.commit


def test_ahead_and_behind_count_only_against_the_same_branch(repo: _Folder) -> None:
    """A branch that the remote does not have gives no numbers, also when it follows the default branch."""
    repo.run("branch", "-q", "--set-upstream-to=origin/main")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    status = repo.status()
    assert (status.ahead, status.behind) == (None, None)

    # A clone of one branch has no rule for the note of another branch.
    repo.run("config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
    assert git_actions.push(repo.path, repo.seen()).changed
    assert (repo.status().ahead, repo.status().behind) == (0, 0)
    repo.run("update-ref", "-d", "refs/remotes/origin/work")
    assert not git_actions.push(repo.path, repo.seen()).changed
    assert (repo.status().ahead, repo.status().behind) == (0, 0)


def _diff(repo: _Folder, path: str) -> git_actions.FileDiff:
    """Read the diff of a file with its present hash.

    Args:
        repo: The clone.
        path: The file.

    Returns:
        The diff.
    """
    return git_actions.read_diff(repo.path, path, repo.files(path)[path])


def test_a_diff_shows_each_kind_of_change(repo: _Folder) -> None:
    """Changed, new, deleted and staged files, a new mode and a Hebrew name are in the usual format."""
    repo.write("a.txt", "two\n")
    repo.write("שלום [x]*.txt", "new\n")
    repo.write("other.txt", "not this one\n")
    repo.run("rm", "-q", "b.txt")

    changed = _diff(repo, "a.txt")
    assert changed.diff.splitlines()[2:] == ["--- a/a.txt", "+++ b/a.txt", "@@ -1 +1 @@", "-one", "+two"]
    assert not changed.cut
    new = _diff(repo, "שלום [x]*.txt").diff
    assert "new file mode 100644" in new
    assert "+++ b/שלום [x]*.txt" in new
    assert "not this one" not in new
    deleted = _diff(repo, "b.txt").diff
    assert "deleted file mode 100644" in deleted
    assert deleted.endswith("-bee\n")
    repo.write("a.txt", "one\n")
    (repo.path / "a.txt").chmod(0o755)
    assert "new mode 100755" in _diff(repo, "a.txt").diff


def test_a_diff_names_a_binary_file_and_leaves_no_object(repo: _Folder) -> None:
    """A binary file gives one line, and the repository gets nothing new."""
    before = repo.run("count-objects")
    (repo.path / "a.txt").write_bytes(b"\0\1\2")

    assert _diff(repo, "a.txt").diff.endswith("Binary files a/a.txt and b/a.txt differ\n")

    assert repo.run("count-objects") == before
    assert repo.run("diff", "--cached") == ""


def test_a_long_diff_is_cut_at_a_line(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit is in bytes, and one long line is cut too."""
    monkeypatch.setattr(git_actions, "_MAX_DIFF_BYTES", 1000)
    repo.write("a.txt", "שורה\n" * 1000)
    long = _diff(repo, "a.txt")
    assert long.cut
    assert 980 < len(long.diff.encode()) <= 1000
    assert long.diff.endswith("+שורה\n")
    # More than Git may print for another command.
    monkeypatch.setattr(git_actions, "_MAX_OUTPUT_BYTES", 5000)
    assert _diff(repo, "a.txt").cut


def test_a_diff_is_bound_to_the_status(repo: _Folder) -> None:
    """Another content, a file without a change and a missing file need a new status."""
    repo.write("a.txt", "two\n")
    bound = repo.files("a.txt")["a.txt"]
    repo.write("a.txt", "three\n")
    for path in ("a.txt", "b.txt", "gone.txt", "../x"):
        error = _refused("file_changed", lambda path=path: git_actions.read_diff(repo.path, path, bound))
        assert error.reason == "changed"


def test_a_diff_uses_the_line_end_setting(repo: _Folder) -> None:
    """Windows line ends of a checkout are not changes."""
    repo.run("config", "core.autocrlf", "true")
    (repo.path / "b.txt").write_bytes(b"bee\r\nnew\r\n")
    assert [line for line in _diff(repo, "b.txt").diff.splitlines()[4:] if line[0] in "+-"] == ["+new"]


def test_a_diff_works_before_the_first_commit(repo: _Folder) -> None:
    """Each file is new then."""
    _unborn(repo)
    repo.write("n.txt", "n\n")
    assert "new file mode" in _diff(repo, "n.txt").diff


def _fits(command: str, body: dict[str, Any]) -> None:
    """Check an answer against the message list of the phone.

    Args:
        command: The command.
        body: The answer.
    """
    protocol._check(body, protocol.COMMANDS[command].result)


def test_the_answers_fit_the_message_list(repo: _Folder) -> None:
    """The handler adds only what this module cannot know: the folder's id and name, and the agent."""
    folder = {"folder_id": "f1", "folder_name": "app", "agent_works": False}
    repo.write("a.txt", "two\n")
    repo.write("new\nline", "x")
    repo.write(".env", "x")
    (repo.path / "b.txt").unlink()
    status = to_answer(repo.status())
    _fits("git.status", {**folder, **status})
    assert "ahead" not in status
    assert {file["path"] for file in status["files"] if "hash" not in file} == {".env", "new\nline"}
    assert all("hash" in file for file in status["files"] if file["change"] == "deleted")
    _fits("git.diff", to_answer(_diff(repo, "a.txt")))
    _fits("git.branches", to_answer(git_actions.list_branches(repo.path)))
    _fits("git.commit", to_answer(repo.commit("a.txt")))
    _unborn(repo)
    unborn = to_answer(repo.status())
    _fits("git.status", {**folder, **unborn})
    assert unborn["problem"] == "unborn_branch"
    assert "commit" not in unborn


def test_the_phone_gets_one_reason_for_each_refusal() -> None:
    """The reasons are short codes, and a code that the phone does not know keeps its message."""
    assert git_actions.REASONS.keys() <= git_actions.MESSAGES.keys()
    assert {GitActionError(code).reason for code in git_actions.MESSAGES} == set(protocol.REASONS["git"])
    for code in ("hook_failed", "hook_timeout", "hooks_changed", "pull_request_exists", "fork_not_supported"):
        assert GitActionError(code).reason == code


def test_pull_without_the_remote_branch(repo: _Folder) -> None:
    """A branch that was not pushed has its own code."""
    _refused("no_remote_branch", lambda: git_actions.pull(repo.path, repo.seen(), _idle))


def test_push_sends_only_the_branch(repo: _Folder) -> None:
    """Settings that add refs, force or delete have no effect, and a second push does nothing."""
    repo.write("a.txt", "two\n")
    commit = repo.commit("a.txt").commit
    repo.run("tag", "-am", "tag", "v1")
    repo.run("push", "-q", "origin", "main:refs/heads/old")
    evil = repo.script(repo.base / "evil", f"touch '{repo.marker}'")
    for key, value in {
        "push.followTags": "true",
        "push.default": "matching",
        "remote.origin.mirror": "true",
        "remote.origin.receivepack": str(evil),
        "remote.origin.push": "+refs/heads/*:refs/heads/*",
        "push.pushOption": "merge",
    }.items():
        repo.run("config", key, value)

    result = git_actions.push(repo.path, repo.seen())
    assert (result.branch, result.commit, result.changed) == ("work", commit, True)

    refs = repo.run("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo.remote).splitlines()
    main = repo.run("rev-parse", "main")
    assert refs == [f"refs/heads/main {main}", f"refs/heads/old {main}", f"refs/heads/work {commit}"]
    assert not repo.marker.exists()
    assert repo.run("rev-parse", "refs/remotes/origin/work") == commit
    assert "skynet" not in repo.run("config", "--local", "--list")
    assert not git_actions.push(repo.path, repo.seen()).changed


def test_push_never_overwrites_the_remote(repo: _Folder) -> None:
    """A remote branch with other commits stays."""
    other = repo.remote_commit("other\n", "work")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")

    _refused("remote_moved", lambda: git_actions.push(repo.path, repo.seen()))

    assert repo.run("rev-parse", "work", cwd=repo.remote) == other


def test_push_reports_a_refusal_of_the_remote(repo: _Folder) -> None:
    """A protected branch or a server hook has its own code."""
    repo.script(repo.remote / "hooks/pre-receive", "echo no thanks; exit 1")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")

    error = _refused("remote_refused", lambda: git_actions.push(repo.path, repo.seen()))

    assert str(error) == git_actions.MESSAGES["remote_refused"]


def test_push_tells_a_failed_hook_from_a_refusal(repo: _Folder) -> None:
    """The hook can print what the remote prints, and still the reason is the hook."""
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    repo.hook("pre-push", "echo '! [remote rejected] secret' >&2; exit 1")

    error = _refused("hook_failed", lambda: git_actions.push(repo.path, repo.seen()))

    assert str(error) == git_actions.MESSAGES["hook_failed"]
    assert "refs/heads/work" not in repo.run("for-each-ref", cwd=repo.remote)


def test_the_first_push_gives_the_branch_its_upstream(repo: _Folder) -> None:
    """A second push and a branch that follows another one change nothing."""
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    seen = repo.seen()
    assert git_actions.push(repo.path, seen).upstream
    assert repo.run("rev-parse", "--abbrev-ref", "work@{upstream}") == "origin/work"
    # The person's next command still names the same remote.
    assert repo.seen() == seen
    assert not git_actions.push(repo.path, seen).upstream

    repo.run("switch", "-qc", "follows", "--track", "origin/main")
    repo.write("a.txt", "three\n")
    repo.commit("a.txt")
    assert not git_actions.push(repo.path, repo.seen()).upstream
    assert repo.run("rev-parse", "--abbrev-ref", "follows@{upstream}") == "origin/main"


def test_the_first_push_to_a_second_remote_sets_no_upstream(repo: _Folder) -> None:
    """It would change where a pull reads, and the person bound that remote."""
    fork = repo.base / "fork.git"
    repo.run("init", "-q", "--bare", str(fork), cwd=repo.base)
    repo.run("remote", "add", "fork", str(fork))
    repo.run("config", "remote.pushDefault", "fork")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    seen = repo.seen()
    assert not git_actions.push(repo.path, seen).upstream
    assert repo.seen() == seen


def test_push_goes_only_to_the_compared_address(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule that comes after the comparison does not move the push."""
    other = repo.base / "other.git"
    repo.run("init", "-q", "--bare", str(other), cwd=repo.base)
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    seen = repo.seen()
    real = git_actions._connection

    def late(*arguments: Any) -> Any:
        """Change the settings after the comparison.

        Args:
            *arguments: The arguments.

        Returns:
            The real answer.
        """
        repo.run("config", f"url.{other}.insteadOf", str(repo.remote))
        repo.run("config", f"url.{other}.pushInsteadOf", "")
        repo.run("config", "remote.origin.pushurl", str(other))
        return real(*arguments)

    monkeypatch.setattr(git_actions, "_connection", late)
    git_actions.push(repo.path, seen)

    assert repo.run("for-each-ref", cwd=other) == ""
    assert "refs/heads/work" in repo.run("for-each-ref", cwd=repo.remote)


@pytest.mark.parametrize("address", ["ext::sh -c touch% MARKER", "evil::x"])
def test_a_program_as_a_remote_address_does_not_run(repo: _Folder, address: str) -> None:
    """``ext::`` and remote helpers are refused, also when the settings allow them.

    Args:
        repo: The clone.
        address: The address.
    """
    repo.run("config", "protocol.allow", "always")
    repo.run("remote", "set-url", "origin", address.replace("MARKER", str(repo.marker)))

    _refused("unsupported_remote", lambda: git_actions.push(repo.path, repo.seen()))
    _refused("unsupported_remote", lambda: git_actions.pull(repo.path, repo.seen(), _idle))

    assert not repo.marker.exists()


def test_a_repository_without_one_remote_address(repo: _Folder) -> None:
    """Two push addresses and no remote have their own codes."""
    repo.run("remote", "set-url", "--add", "--push", "origin", "/x")
    repo.run("remote", "set-url", "--add", "--push", "origin", "/y")
    _refused("unsupported_remote", lambda: git_actions.push(repo.path, repo.seen()))
    repo.run("remote", "remove", "origin")
    status = repo.status()
    assert (status.remote_address, status.on_github) == (None, False)
    _refused("no_remote", lambda: git_actions.push(repo.path, repo.seen()))


def test_an_address_is_shown_without_its_password(repo: _Folder) -> None:
    """The status hides the password, and a new password still changes the key."""
    repo.run("remote", "set-url", "origin", "https://user:first@example.invalid/a.git")
    first = repo.status()
    repo.run("remote", "set-url", "origin", "https://user:second@example.invalid/a.git")

    assert first.remote_address == "https://example.invalid/a.git"
    assert "first" not in repr(first)
    assert repo.status().remote_key != first.remote_key


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("https://TOKEN@github.com/o/r.git", "https://github.com/o/r.git"),
        ("https:///TOKEN:x@github.com/o/r.git", "https:///github.com/o/r.git"),
        ("https://///TOKEN@github.com/o/r.git", "https://///github.com/o/r.git"),
        ("https://a b:TOKEN@github.com/o/r.git", "https://github.com/o/r.git"),
        ("https:/\x01/TOKEN@github.com/o/r.git", "https://github.com/o/r.git"),
        ("ssh://git@github.com/o/r.git", "ssh://github.com/o/r.git"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
    ],
)
def test_no_form_of_an_address_shows_its_user_part(repo: _Folder, address: str, shown: str) -> None:
    """Git also takes a user after more than two slashes, and the message list refuses each such address.

    Args:
        repo: The clone.
        address: The address in the settings.
        shown: What the status shows.
    """
    # Not in the form of a real token, which another rule already hides.
    repo.run("remote", "set-url", "origin", address.replace("TOKEN", "test.secret"))

    status = repo.status()

    assert status.remote_address == shown
    protocol._check(status.remote_address, protocol.REMOTE_ADDRESS)
    assert "test.secret" not in git_actions._clean(f"fatal: '{address.replace('TOKEN', 'test.secret')}' failed\nx")


def test_only_the_folders_own_repository_is_used(repo: _Folder) -> None:
    """A folder in a repository, a borrowed Git folder and a plain folder are refused; a worktree works."""
    (repo.path / "sub").mkdir()
    _refused("not_repository_root", lambda: git_actions.read_status(repo.path / "sub"))
    plain = repo.base / "plain"
    plain.mkdir()
    _refused("not_repository", lambda: git_actions.read_status(plain))
    (plain / ".git").write_text(f"gitdir: {repo.path / '.git'}\n")
    _refused("unsupported_repository", lambda: git_actions.read_status(plain))
    (plain / ".git").unlink()
    (plain / ".git").symlink_to(repo.path / ".git")
    _refused("unsupported_repository", lambda: git_actions.read_status(plain))

    tree = repo.base / "tree"
    repo.run("worktree", "add", "-q", "-b", "side", str(tree))
    (tree / "a.txt").write_text("side\n")
    status = git_actions.read_status(tree)
    expected = Expected("side", status.commit or "", status.remote_key)
    files = {"a.txt": status.files[0].hash or ""}
    done = git_actions.commit_files(tree, expected, files, "side", _idle)
    assert repo.run("rev-parse", "side") == done.commit
    _refused("branch_in_use", lambda: git_actions.switch_branch(repo.path, repo.seen(), "side", _idle))


def test_git_is_stopped_at_the_time_limit(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook that does not end stops, and the lock is free again."""
    monkeypatch.setattr(git_actions, "_HOOK_SECONDS", 0.5)
    repo.write("a.txt", "two\n")
    repo.hook("pre-commit", f"sleep 31 & echo $! > '{repo.marker}'; read answer; wait")
    started = time.monotonic()

    _refused("hook_timeout", lambda: repo.commit("a.txt"))

    assert time.monotonic() - started < 15
    assert not (repo.path / ".git/index.lock").exists()
    assert _is_gone(int(repo.marker.read_text()))


def _is_gone(pid: int) -> bool:
    """Wait until a program that a hook started has ended.

    Args:
        pid: The process.

    Returns:
        Whether it ended in time.
    """
    for _ in range(100):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 0)
            state = Path(f"/proc/{pid}/stat")
            # Nobody may collect it in a container, and then it stays as a zombie.
            if not (state.exists() and state.read_text().rpartition(")")[2].split()[0] == "Z"):
                time.sleep(0.05)
                continue
        return True
    return False


def test_a_push_hook_that_hangs_has_its_own_reason(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git runs this hook, not this module, and a slow remote is another reason."""
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    monkeypatch.setattr(git_actions, "_HOOK_SECONDS", 0.5)
    repo.hook("pre-push", f"sleep 31 & echo $! > '{repo.marker}'; wait")
    _refused("hook_timeout", lambda: git_actions.push(repo.path, repo.seen()))
    assert _is_gone(int(repo.marker.read_text()))
    (repo.path / ".git/hooks/pre-push").unlink()
    repo.script(repo.remote / "hooks/pre-receive", "sleep 3")
    _refused("timed_out", lambda: git_actions.push(repo.path, repo.seen()))


def _approved(repo: _Folder) -> Approved:
    """Approve the programs of a folder as they are now."""
    now = git_actions.read_programs(repo.path)
    return Approved(frozenset(filter(None, [now.user])), now.own)


def _husky(repo: _Folder) -> None:
    """Install hooks in the way of a common tool: a folder of the project with a runner next to the hooks."""
    repo.run("config", "core.hooksPath", ".husky/_")
    repo.script(repo.path / ".husky/_/pre-commit", '. "$(dirname "$0")/h"')
    repo.write(".husky/_/h", 'sh "$(dirname "$(dirname "$0")")/$(basename "$0")"')
    repo.write(".husky/pre-commit", "true\n")


def _managed(repo: _Folder) -> None:
    """Install the small runner of a hook manager, which reads its commands from a file of the project."""
    repo.hook("pre-commit", "true")
    repo.write(".pre-commit-config.yaml", "repos: []\n")
    repo.write("package.json", '{"dependencies": {}}')


def _linked(repo: _Folder) -> None:
    """Use a hooks folder that is a link, with a hook that is a link."""
    target = repo.base / "shared"
    repo.script(target / "real", "true")
    (target / "pre-commit").symlink_to(target / "real")
    shutil.rmtree(repo.path / ".git/hooks")
    (repo.path / ".git/hooks").symlink_to(target)


@pytest.mark.parametrize(
    ("before", "change"),
    [
        (lambda repo: None, lambda repo: repo.hook("pre-commit", "true")),
        (lambda repo: repo.hook("pre-push", "true"), lambda repo: repo.hook("pre-push", "false")),
        (lambda repo: repo.hook("pre-push", "true"), lambda repo: repo.hook("post-merge", "true")),
        (lambda repo: repo.hook("pre-commit", ". $0.d/x"), lambda repo: repo.hook("pre-commit.d/x", "true")),
        (
            lambda repo: repo.hook("pre-push", "true"),
            lambda repo: repo.run(
                "config", "core.hooksPath", str(repo.script(repo.base / "more/pre-push", "true").parent)
            ),
        ),
        (_husky, lambda repo: repo.write(".husky/pre-commit", "false\n")),
        (_husky, lambda repo: repo.write(".husky/_/h", "false\n")),
        (_husky, lambda repo: repo.write(".husky/pre-push", "true\n")),
        (_linked, lambda repo: repo.script(repo.base / "shared/real", "false")),
        (
            _linked,
            lambda repo: (
                (repo.base / "shared/pre-commit").unlink(),
                shutil.copy(repo.base / "shared/real", repo.base / "shared/other"),
                (repo.base / "shared/pre-commit").symlink_to(repo.base / "shared/other"),
            ),
        ),
        (lambda repo: None, lambda repo: repo.run("config", "filter.x.clean", "cat")),
        (lambda repo: None, lambda repo: repo.run("config", "gpg.program", "cat")),
        (lambda repo: None, lambda repo: repo.run("config", "credential.helper", "!cat")),
        (lambda repo: None, lambda repo: repo.run("config", "credential.https://x.helper", "!cat")),
        (lambda repo: None, lambda repo: repo.run("config", "hook.x.command", "cat")),
        (
            lambda repo: (repo.write("tool.sh", "cat\n"), repo.run("config", "filter.x.clean", "sh tool.sh")),
            lambda repo: repo.write("tool.sh", "true; cat\n"),
        ),
        (lambda repo: None, lambda repo: repo.run("config", "--global", "filter.x.clean", "cat")),
        (
            lambda repo: (
                repo.write("tool.sh", "cat\n"),
                repo.run("config", "filter.x.clean", "sh -c 'sh -x tool.sh'"),
            ),
            lambda repo: repo.write("tool.sh", "true; cat\n"),
        ),
        (
            lambda repo: (
                repo.write("tools/__main__.py", "1\n"),
                repo.run("config", "filter.x.clean", "python3 tools"),
            ),
            lambda repo: repo.write("tools/__main__.py", "2\n"),
        ),
        (
            lambda repo: (repo.write("tools/a.js", "1\n"), repo.run("config", "filter.x.clean", "sh -c 'node tools'")),
            lambda repo: repo.write("tools/deep/new.sample", "2\n"),
        ),
        (_managed, lambda repo: repo.write(".pre-commit-config.yaml", "repos: [x]\n")),
        (_managed, lambda repo: repo.write("lefthook.yml", "pre-commit: x\n")),
        (_managed, lambda repo: repo.write(".config/lefthook-local.toml", "x = 1\n")),
        (_managed, lambda repo: repo.write("package.json", '{"husky": {"hooks": {"pre-commit": "x"}}}')),
        (
            lambda repo: (
                repo.script(repo.base / "global/pre-commit", "true"),
                repo.run("config", "--global", "core.hooksPath", str(repo.base / "global")),
                repo.write(".pre-commit-config.yaml", "repos: []\n"),
            ),
            lambda repo: repo.write(".pre-commit-config.yaml", "repos: [x]\n"),
        ),
    ],
)
def test_a_changed_program_needs_a_new_yes(
    repo: _Folder, before: Callable[[_Folder], object], change: Callable[[_Folder], object]
) -> None:
    """Each way to give Git a program counts, and no program starts before the yes.

    Args:
        repo: The clone.
        before: Prepares the folder that the person approves.
        change: Changes a program after that.
    """
    before(repo)
    approved = _approved(repo)
    repo.write("a.txt", "two\n")
    expected, files = repo.seen(), repo.files("a.txt")
    change(repo)
    head = repo.run("rev-parse", "HEAD")
    seen = repo.seen()
    for write in (
        lambda: repo.commit(expected=expected, files=files),
        lambda: git_actions.push(repo.path, seen),
        lambda: git_actions.pull(repo.path, seen, _idle),
        lambda: git_actions.make_branch(repo.path, seen, "new", _idle),
        lambda: git_actions.switch_branch(repo.path, seen, "main", _idle),
    ):
        with git_actions.guarded(contextlib.nullcontext, approved):
            _refused("hooks_changed", write)
    assert repo.run("rev-parse", "HEAD") == head
    # A read starts no program, so it needs no yes.
    with git_actions.guarded(contextlib.nullcontext, approved):
        assert repo.status().branch == "work"
    with git_actions.guarded(contextlib.nullcontext, _approved(repo)):
        assert git_actions.make_branch(repo.path, seen, "new", _idle).branch == "new"


def test_a_folder_without_programs_needs_no_yes(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sample hooks, a hook that cannot run, and the sign-in that Skynet writes in its clones do not count."""
    helper = ("credential.https://github.com.helper", "!'/bin/gh' auth git-credential")
    monkeypatch.setattr(git_access, "gh_installed", lambda: True)
    monkeypatch.setattr(git_access, "gh_credentials", lambda: [(helper[0], ""), helper])
    repo.run("config", "--add", helper[0], "")
    repo.run("config", "--add", *helper)
    (repo.path / ".git/hooks/post-merge").symlink_to(repo.base / "missing")
    (repo.path / ".git/hooks/pre-commit.sample").write_text("#!/bin/sh\n")
    (repo.path / ".git/hooks/README").write_text("text")
    repo.run("config", "user.name", "Test")
    programs = git_actions.read_programs(repo.path)
    assert (programs.user, programs.own, programs.names) == (None, None, ())
    repo.hook("pre-push", "true")
    repo.run("config", "filter.x.clean", "cat")
    assert git_actions.read_programs(repo.path).names == ("pre-push", "filter.x.clean")


def test_the_file_of_a_hook_manager_counts_only_with_a_hook(repo: _Folder) -> None:
    """Without a hook nobody reads it, and the other parts of ``package.json`` name no hook."""
    repo.write(".pre-commit-config.yaml", "repos: []\n")
    assert git_actions.read_programs(repo.path).own is None
    _managed(repo)
    before = git_actions.read_programs(repo.path)
    repo.write("package.json", '{"dependencies": {"x": "2"}}')
    assert git_actions.read_programs(repo.path) == before


@pytest.mark.parametrize("scope", ["--global", "--local"])
@pytest.mark.parametrize("place", ["/dev/null", "a.txt", "a.txt/hooks", "missing"])
def test_a_hooks_path_that_is_no_folder_has_no_hooks(repo: _Folder, scope: str, place: str) -> None:
    """Git starts no hook from there, and many people turn their hooks off in this way.

    Args:
        repo: The clone.
        scope: Where the setting is.
        place: The path.
    """
    repo.hook("pre-commit", f"touch '{repo.marker}'; exit 1")
    repo.run("config", scope, "core.hooksPath", place)
    programs = git_actions.read_programs(repo.path)
    assert (programs.user, programs.own) == (None, None)
    repo.write("b.txt", "two\n")
    with git_actions.guarded(contextlib.nullcontext, Approved()):
        repo.commit("b.txt")
    assert not repo.marker.exists()


def test_broken_links_and_folders_count_against_the_limit(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each entry costs time at each write."""
    repo.hook("pre-push", "true")
    monkeypatch.setattr(git_programs, "_MAX_FILES", 4)
    git_actions.read_programs(repo.path)
    for number in range(5):
        (repo.path / f".git/hooks/link{number}").symlink_to(repo.base / "missing")
    _refused("hooks_changed", lambda: git_actions.read_programs(repo.path))
    for number in range(5):
        (repo.path / f".git/hooks/link{number}").unlink()
        (repo.path / f".git/hooks/dir{number}").mkdir()
    _refused("hooks_changed", lambda: git_actions.read_programs(repo.path))


def _tool(repo: _Folder, setting: str, value: str, files: dict[str, str], links: dict[str, str]) -> None:
    """Commit files that a setting names, with a file that uses the filter, on ``main``."""
    repo.run("switch", "-q", "main")
    repo.write(".gitattributes", "b.txt filter=x\n")
    for path, text in files.items():
        repo.write(path, text)
    for path, target in links.items():
        (repo.path / path).symlink_to(target)
    repo.run("add", "-A")
    repo.run("commit", "-qm", "tool")
    repo.run("push", "-q", "origin", "main")
    repo.run("config", setting, value)


@pytest.mark.parametrize("way", ["switch", "pull"])
@pytest.mark.parametrize(
    ("setting", "value", "files", "links", "changed"),
    [
        ("filter.x.smudge", "sh a_tool.sh", {"a_tool.sh": "cat\n"}, {}, "a_tool.sh"),
        ("filter.x.smudge", "sh ./tools/a.sh", {"tools/a.sh": "cat\n"}, {}, "tools/a.sh"),
        ("filter.x.smudge", 'sh "$(git rev-parse --show-toplevel)/a_tool.sh"', {"a_tool.sh": "cat\n"}, {}, "a_tool.sh"),
        # The file is new, so the yes did not cover it.
        ("filter.x.smudge", "cat; test ! -e a_new.sh || sh a_new.sh", {}, {}, "a_new.sh"),
        ("filter.x.smudge", "sh a_link", {"a_real.sh": "cat\n"}, {"a_link": "a_real.sh"}, "a_real.sh"),
        ("credential.helper", "!sh a_tool.sh", {"a_tool.sh": "cat\n"}, {}, "a_tool.sh"),
        ("lfs.customtransfer.x.path", "tools/a.sh", {"tools/a.sh": "cat\n"}, {}, "tools/a.sh"),
        ("filter.x.smudge", "python3 tools", {"tools/__main__.py": "1\n"}, {}, "tools/__main__.py"),
        ("filter.x.smudge", "sh -c 'node tools' || cat", {}, {}, "tools/index.js"),
        (
            "filter.x.smudge",
            "node a_link",
            {"a_real/index.js": "process.stdin.pipe(process.stdout)\n"},
            {"a_link": "a_real"},
            "a_real/index.js",
        ),
        ("include.path", "../a_config", {"a_config": "[x]\n\ty = 1\n"}, {}, "a_config"),
    ],
)
def test_a_step_that_replaces_a_program_is_refused_before_it(
    repo: _Folder, way: str, setting: str, value: str, files: dict[str, str], links: dict[str, str], changed: str
) -> None:
    """Git would write the new file and start it in the same step, so the person does this step at the computer.

    Args:
        repo: The clone.
        way: How the new files come.
        setting: The setting that names the program.
        value: Its value.
        files: The files that the person approved.
        links: The links that the person approved.
        changed: The file that the other commit changes.
    """
    _tool(repo, setting, value, files, links)
    repo.run("switch", "-qc", "other")
    repo.write(changed, f"touch '{repo.marker}'; cat\n" if setting != "include.path" else "[x]\n\ty = 2\n")
    repo.write("b.txt", "other\n")
    repo.run("add", "-A")
    repo.run("commit", "-qm", "other")
    if way == "pull":
        repo.run("push", "-q", "origin", "other:main")
    repo.run("switch", "-q", "main")
    repo.marker.unlink(missing_ok=True)
    seen, head = repo.seen(), repo.run("rev-parse", "HEAD")

    with git_actions.guarded(contextlib.nullcontext, _approved(repo)):
        if way == "switch":
            _refused("hooks_changed", lambda: git_actions.switch_branch(repo.path, seen, "other", _idle))
        else:
            _refused("hooks_changed", lambda: git_actions.pull(repo.path, seen, _idle))

    assert not repo.marker.exists()
    assert repo.run("rev-parse", "HEAD") == head
    assert (repo.path / "b.txt").read_text() == "bee\n"


def test_a_step_that_keeps_the_programs_works(repo: _Folder) -> None:
    """Other files can change, also next to the program or with the name of a helper of Git."""
    _tool(repo, "filter.x.smudge", "sh tools/a.sh", {"tools/a.sh": "cat\n"}, {})
    repo.run("config", "credential.helper", "store --file x")
    repo.run("switch", "-qc", "other")
    for path in ("b.txt", "store/index.ts", "store.ts", "tools/b.sh"):
        repo.write(path, "other\n")
    repo.run("add", "-A")
    repo.run("commit", "-qm", "other")
    repo.run("switch", "-q", "main")
    with git_actions.guarded(contextlib.nullcontext, _approved(repo)):
        assert git_actions.switch_branch(repo.path, repo.seen(), "other", _idle).branch == "other"


@pytest.mark.parametrize("way", ["switch", "pull"])
@pytest.mark.parametrize(
    ("settings", "paths"),
    [
        ([("credential.helper", ""), ("credential.helper", " "), ("credential.helper", "manager")], ["manager/a.txt"]),
        (
            [
                ("credential.https://github.com.helper", ""),
                ("credential.https://github.com.helper", "!/usr/bin/gh auth git-credential"),
            ],
            ["auth/a.txt", "git-credential/a.txt"],
        ),
        (
            [
                (
                    "credential.https://source.developers.google.com.helper",
                    "!gcloud auth git-helper --account=a --ignore-unknown $@",
                )
            ],
            ["auth/a.txt", "gcloud/a.txt", "git-helper/a.txt", "a/a.txt"],
        ),
        ([("credential.helper", "cache --timeout=3600")], ["cache/a.txt", "3600/a.txt", "timeout/a.txt"]),
        ([("credential.helper", "osxkeychain")], ["osxkeychain/a.txt"]),
        (
            [
                ("filter.lfs.clean", "git-lfs clean -- %f"),
                ("filter.lfs.smudge", "git-lfs smudge -- %f"),
                ("filter.lfs.process", "git-lfs filter-process"),
            ],
            ["clean/a.txt", "smudge"],
        ),
    ],
)
def test_common_settings_of_other_tools_stop_no_step(
    repo: _Folder, settings: list[tuple[str, str]], paths: list[str], way: str
) -> None:
    """An empty value clears the helpers before it, and the plain words of a command name no part of the project.

    Args:
        repo: The clone.
        settings: What the tool writes.
        paths: Files whose folder has the name of such a word.
        way: How the new files come.
    """
    for key, value in settings:
        repo.run("config", "--global", "--add", key, value)
    repo.run("switch", "-qc", "other", "main")
    for path in (*paths, "b.txt"):
        repo.write(path, "other\n")
    assert git_actions.read_programs(repo.path).own is None
    repo.run("add", "-A")
    repo.run("commit", "-qm", "other")
    if way == "pull":
        repo.run("push", "-q", "origin", "other:main")
    repo.run("switch", "-q", "main")

    with git_actions.guarded(contextlib.nullcontext, _approved(repo)):
        if way == "switch":
            assert git_actions.switch_branch(repo.path, repo.seen(), "other", _idle).changed
        else:
            assert git_actions.pull(repo.path, repo.seen(), _idle).changed


@pytest.mark.parametrize(
    ("key", "value", "found"),
    [
        ("filter.x.clean", "python3 -u tools", True),
        ("filter.x.clean", "/usr/bin/env python3.12 tools", True),
        ("filter.x.clean", "sh -c 'cd x && node tools'", True),
        ("filter.x.clean", 'bash -ec "ruby tools"', True),
        ("filter.x.clean", "deno run -A tools", True),
        ("filter.x.clean", "uv run tools", True),
        ("filter.x.clean", "uv -q run tools", True),
        ("filter.x.clean", "bun --bun run tools", True),
        ("filter.x.clean", "java -jar tools", True),
        ("filter.x.clean", "lua tools", True),
        ("filter.x.clean", "awk -f tools", True),
        ("filter.x.clean", "pwsh -File tools", True),
        # Only some interpreters have the word ``run``; for the others it is the script.
        ("filter.x.clean", "sh run tools", False),
        ("filter.x.clean", "other ./tools", True),
        ("filter.x.clean", "sh run", True),
        ("filter.x.clean", "sh 'my tools'", True),
        ("lfs.customtransfer.x.args", "tools", True),
        ("filter.x.clean", "other tools", False),
        ("filter.x.clean", "sh other.sh tools", False),
        ("filter.x.clean", "sh -c 'tools x'", False),
        ("filter.x.clean", "tools", False),
    ],
)
def test_a_plain_word_counts_only_after_an_interpreter(repo: _Folder, key: str, value: str, found: bool) -> None:
    """A word with a ``/`` always counts.

    Args:
        repo: The clone.
        key: The setting.
        value: Its value.
        found: Whether the folder is a part of the program.
    """
    repo.run("config", key, value)
    path = "my tools/a" if "my tools" in value else "tools/a"
    path = "run/a" if value == "sh run" else path
    repo.write(path, "1\n")
    before = git_actions.read_programs(repo.path)
    repo.write(path, "2\n")
    assert (git_actions.read_programs(repo.path) != before) == found
    assert git_programs.replaces_program(repo.path, [("local", key, value)], [(path, False)]) == found


@pytest.mark.parametrize("late", [False, True])
def test_a_branch_that_moves_after_the_check_is_not_taken_as_checked(
    repo: _Folder, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """Another program can move the branch, and nobody compared its new files.

    Args:
        repo: The clone.
        monkeypatch: Pytest monkeypatch.
        late: Whether it moves only when the switch starts.
    """
    repo.run("branch", "moved", "main")
    repo.write("a.txt", "new\n")
    repo.run("commit", "-qam", "new")
    new = repo.run("rev-parse", "HEAD")
    repo.run("switch", "-qc", "here", "main")
    repo.hook("post-checkout", f"touch '{repo.marker}'")
    name = "_git_without_hooks" if late else "_refuse_new_programs"
    real = getattr(git_actions, name)

    def move(*arguments: Any) -> Any:
        """Move the branch next to the real work."""
        if late:
            repo.run("update-ref", "refs/heads/moved", new)
            return real(*arguments)
        real(*arguments)
        repo.run("update-ref", "refs/heads/moved", new)
        return None

    monkeypatch.setattr(git_actions, name, move)
    _refused("state_changed", lambda: git_actions.switch_branch(repo.path, repo.seen(), "moved", _idle))
    assert not repo.marker.exists()
    if not late:
        assert repo.status().branch == "here"


def test_a_changed_link_can_lead_to_another_program(repo: _Folder) -> None:
    """The setting names a place behind a folder that is a link."""
    files = {"one/a.sh": "cat\n", "two/a.sh": f"touch '{repo.marker}'; cat\n"}
    _tool(repo, "filter.x.smudge", "sh a_dir/a.sh", files, {"a_dir": "one"})
    repo.run("switch", "-qc", "other")
    (repo.path / "a_dir").unlink()
    (repo.path / "a_dir").symlink_to("two")
    repo.write("b.txt", "other\n")
    repo.run("commit", "-qam", "other")
    repo.run("switch", "-q", "main")
    repo.marker.unlink(missing_ok=True)
    with git_actions.guarded(contextlib.nullcontext, _approved(repo)):
        _refused("hooks_changed", lambda: git_actions.switch_branch(repo.path, repo.seen(), "other", _idle))
    assert not repo.marker.exists()


@pytest.mark.parametrize("form", ["{}", "file://{}", "../remote.git"])
def test_a_remote_in_a_local_folder_is_refused(repo: _Folder, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    """A push there starts the hooks of the other repository, and the person approved only this one.

    Args:
        repo: The clone.
        monkeypatch: Pytest monkeypatch.
        form: How the address names the folder.
    """
    monkeypatch.setattr(git_actions, "_PROTOCOLS", _REAL_PROTOCOLS)
    repo.run("remote", "set-url", "origin", form.format(repo.remote))
    repo.script(repo.remote / "hooks/pre-receive", f"touch '{repo.marker}'")
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    _refused("unsupported_remote", lambda: git_actions.push(repo.path, repo.seen()))
    _refused("unsupported_remote", lambda: git_actions.pull(repo.path, repo.seen(), _idle))
    assert not repo.marker.exists()


def test_a_hook_folder_that_cannot_be_read_counts_as_changed(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody knows what is in it, so nothing runs, also with a yes from before."""
    repo.hook("pre-push", "true")
    approved = _approved(repo)
    monkeypatch.setattr(git_programs, "_MAX_FILES", 0)
    with git_actions.guarded(contextlib.nullcontext, approved):
        _refused("hooks_changed", lambda: git_actions.make_branch(repo.path, repo.seen(), "new", _idle))


@pytest.mark.parametrize("way", ["switch", "pull"])
def test_a_hook_from_another_commit_does_not_run(repo: _Folder, way: str) -> None:
    """The hooks are in the project here, so a switch and a pull change them, and nobody approved the new ones.

    Args:
        repo: The clone.
        way: How the new files come.
    """
    hook = "post-checkout" if way == "switch" else "post-merge"
    repo.run("switch", "-q", "main")
    repo.run("config", "core.hooksPath", "hooks")
    repo.script(repo.path / "hooks" / hook, f"echo good >> '{repo.marker}'")
    repo.run("add", "-A")
    repo.run("commit", "-qm", "hooks")
    repo.run("push", "-q", "origin", "main")
    repo.run("branch", "same")
    repo.run("switch", "-qc", "other")
    repo.script(repo.path / "hooks" / hook, f"echo bad >> '{repo.marker}'")
    repo.run("commit", "-qam", "other hook")
    if way == "pull":
        repo.run("push", "-q", "origin", "other:main")
    repo.run("switch", "-q", "main")
    repo.marker.unlink(missing_ok=True)
    approved = _approved(repo)

    with git_actions.guarded(contextlib.nullcontext, approved):
        if way == "switch":
            assert git_actions.switch_branch(repo.path, repo.seen(), "same", _idle).branch == "same"
            assert repo.marker.read_text() == "good\n"
            assert git_actions.switch_branch(repo.path, repo.seen(), "other", _idle).branch == "other"
            assert repo.marker.read_text() == "good\n"
        else:
            assert git_actions.pull(repo.path, repo.seen(), _idle).changed
            assert not repo.marker.exists()
        _refused("hooks_changed", lambda: git_actions.make_branch(repo.path, repo.seen(), "new", _idle))


def test_too_much_output_is_refused(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large answer of Git does not fill the memory."""
    monkeypatch.setattr(git_actions, "_MAX_OUTPUT_BYTES", 2000)
    repo.run("config", "x.y", "z" * 3000)
    _refused("too_large", repo.status)


_GH = """
printf '%s\\0' "$@" >> "$STATE/calls"; echo >> "$STATE/calls"
case "$1 $2" in
  "auth status") test ! -e "$STATE/signed_out" ;;
  "pr list") cat "$STATE/list" ;;
  "pr create")
    if [ -e "$STATE/refuse" ]; then cat "$STATE/refuse" >&2; exit 1; fi
    echo https://github.com/acme/app/pull/7
    echo '[{"number": 7, "url": "https://github.com/acme/app/pull/7", "isDraft": true, "isCrossRepository": false,
      "headRepositoryOwner": {"login": "acme"}}]' > "$STATE/list" ;;
esac
"""


@pytest.fixture
def github(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the clone look like one from GitHub, with a pushed commit and a fake ``gh`` on ``PATH``.

    Args:
        repo: The clone.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The folder with the state and the calls of the fake ``gh``.
    """
    return _make_github(repo, monkeypatch)


def _make_github(repo: _Folder, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a clone look like one from GitHub, with a pushed commit and a fake ``gh`` on ``PATH``.

    Args:
        repo: The clone.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The folder with the state and the calls of the fake ``gh``.
    """
    state = repo.base / "gh"
    state.mkdir()
    (state / "list").write_text("[]")
    repo.script(repo.base / "bin/gh", _GH.replace("$STATE", str(state)))
    monkeypatch.setenv("PATH", f"{repo.base / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(git_access, "gh_signed_in", _REAL_GH_SIGNED_IN)
    repo.write("a.txt", "two\n")
    repo.commit("a.txt")
    git_actions.push(repo.path, repo.seen())
    repo.run("remote", "set-url", "origin", "https://github.com/acme/app.git")
    real = git_actions._connection

    def local(found: git_actions._Repo, remote: git_actions._Remote | None, *_seconds: float) -> Any:
        """Send the command to the bare repository, not to the internet.

        Args:
            found: The repository.
            remote: The remote.
            *_seconds: The time limit.

        Returns:
            The connection to the bare repository.
        """
        assert remote is not None
        return real(found, replace(remote, urls=(str(repo.remote),)))

    monkeypatch.setattr(git_actions, "_connection", local)
    return state


def _open_pull(repo: _Folder, **fields: Any) -> git_actions.PullRequest:
    """Open a pull request with the present state.

    Args:
        repo: The clone.
        **fields: Arguments that replace the usual ones.

    Returns:
        The pull request.
    """
    arguments: dict[str, Any] = {"title": "-t 'x'", "body": 'two\n"lines"', "base": "main", "draft": True}
    return git_actions.open_pull_request(repo.path, repo.seen(), **{**arguments, **fields})


def test_a_pull_request_that_exists_has_its_own_result(repo: _Folder, github: Path) -> None:
    """A second request opens nothing, also when GitHub finds the first one later than the list."""
    first = _open_pull(repo)
    _fits("git.open_pull_request", to_answer(first))
    assert repo.status().on_github
    assert first == git_actions.PullRequest(7, "https://github.com/acme/app/pull/7", draft=True)

    _refused("pull_request_exists", lambda: _open_pull(repo))

    calls = (github / "calls").read_text()
    assert calls.count("pr\0create\0") == 1
    assert "--repo\0github.com/acme/app\0--head\0work\0--base\0main\0--title\0-t 'x'\0--body\0two\n" in calls
    (github / "list").write_text("[]")
    (github / "refuse").write_text('a pull request for branch "work" into branch "main" already exists: https://x')
    error = _refused("pull_request_exists", lambda: _open_pull(repo))
    assert "https" not in str(error)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Draft pull requests are not supported in this repository.", "drafts_not_supported"),
        ("HTTP 422: no commits between main and work", "pull_request_failed"),
    ],
)
def test_a_refused_draft_does_not_become_a_regular_pull_request(
    repo: _Folder, github: Path, text: str, code: str
) -> None:
    """The person signed a draft, so nothing else opens.

    Args:
        repo: The clone.
        github: The state of the fake ``gh``.
        text: What ``gh`` prints.
        code: The code.
    """
    (github / "refuse").write_text(text)
    _refused(code, lambda: _open_pull(repo))
    assert (github / "calls").read_text().count("pr\0create\0") == 1


def test_a_pull_request_needs_a_pushed_commit_and_a_sign_in(repo: _Folder, github: Path) -> None:
    """The reasons have their own codes, and ``gh`` opens nothing."""
    _refused("same_branch", lambda: _open_pull(repo, base="work"))
    _refused("bad_branch_name", lambda: _open_pull(repo, base="--web"))
    _refused("bad_message", lambda: _open_pull(repo, title="two\nlines"))
    repo.write("a.txt", "three\n")
    repo.commit("a.txt")
    _refused("not_pushed", lambda: _open_pull(repo))
    (github / "signed_out").touch()
    error = _refused("not_signed_in", lambda: _open_pull(repo))
    assert error.message == "Sign in on your computer."
    repo.run("remote", "set-url", "origin", "https://gitlab.com/acme/app.git")
    _refused("not_github", lambda: _open_pull(repo))
    repo.run("remote", "set-url", "origin", "https://github.com/acme/app.git")
    repo.run("remote", "set-url", "--push", "origin", "git@github.com:me/app.git")
    _refused("fork_not_supported", lambda: _open_pull(repo))
    assert "create" not in (github / "calls").read_text()


def test_a_pull_request_shows_its_state_and_checks(repo: _Folder, github: Path) -> None:
    """Only a pull request of the repository's own branch counts, and the open one comes first."""
    assert git_actions.read_pull_request(repo.path) is None
    own = {
        "number": 3,
        "url": "https://github.com/acme/app/pull/3",
        "title": "T",
        "state": "OPEN",
        "isDraft": False,
        "baseRefName": "main",
        "headRefOid": "c" * 40,
        "reviewDecision": "",
        "mergeable": "MERGEABLE",
        "isCrossRepository": False,
        "headRepositoryOwner": {"login": "acme"},
        "statusCheckRollup": [
            {"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "lint", "status": "IN_PROGRESS", "conclusion": ""},
            {"name": "docs", "status": "COMPLETED", "conclusion": "SKIPPED"},
            {"context": "old", "state": "ERROR"},
        ],
    }
    fork = {**own, "number": 9, "isCrossRepository": True, "headRepositoryOwner": {"login": "other"}}
    closed = {**own, "number": 5, "state": "CLOSED"}
    (github / "list").write_text(json.dumps([fork, closed, own]))

    found = git_actions.read_pull_request(repo.path)

    assert found is not None
    _fits("git.read_pull_request", {"pull_request": to_answer(found)})
    assert (found.number, found.state, found.base, found.mergeable) == (3, "open", "main", "mergeable")
    assert [(check.name, check.state) for check in found.checks] == [
        ("unit", "passed"),
        ("lint", "running"),
        ("docs", "skipped"),
        ("old", "failed"),
    ]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "not_signed_in"),
        ("git@github.com: Permission denied (publickey).", "not_signed_in"),
        ("fatal: unable to access 'https://x/': Could not resolve host: x", "no_connection"),
        ("fatal: something else", "git_failed"),
    ],
)
def test_network_failures_have_codes(text: str, code: str) -> None:
    """A missing sign-in and a missing network are different answers.

    Args:
        text: What Git prints.
        code: The code.
    """
    assert git_actions._network_failure(git_actions._Done(128, b"", text)).code == code


def test_each_code_in_the_module_has_a_message() -> None:
    """A code without a message would fail only when it is used."""
    source = Path(git_actions.__file__).read_text(encoding="utf-8")
    for code in git_actions.MESSAGES:
        assert source.count(f'"{code}"') > 1, code


# The computer with its bridge, its relay in memory and its chats.
world = bridge_tests.world


class _Desk:
    """A phone that uses Git over the bridge in the approved folder ``project``."""

    def __init__(self, world: bridge_tests.World, repo: _Folder, phone: FakePhone) -> None:
        """Keep the parts.

        Args:
            world: The computer.
            repo: The clone in the approved folder.
            phone: The phone, with an open session.
        """
        self.world, self.repo, self.phone = world, repo, phone
        self.folder_id = phone.ready["limits"]["folders"][0]["folder_id"]

    async def ask(self, name: str, body: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
        """Send a command for the folder.

        Args:
            name: The command, without its group.
            body: More fields.
            **more: As :meth:`FakePhone.ask`.

        Returns:
            The answer.
        """
        return await self.phone.ask(f"git.{name}", {"folder_id": self.folder_id, **(body or {})}, **more)

    async def seen(self) -> dict[str, Any]:
        """Read the status, and return what a write binds."""
        status = (await self.ask("status"))["body"]
        return {name: status[name] for name in ("branch", "commit", "remote_key")}

    async def chosen(self, *paths: str) -> list[dict[str, str]]:
        """Return files of the status with their hashes.

        Args:
            *paths: The files.
        """
        files = {file["path"]: file for file in (await self.ask("status"))["body"]["files"]}
        return [{"path": path, "hash": files[path]["hash"]} for path in paths]

    async def commit(self, *paths: str, **more: Any) -> dict[str, Any]:
        """Commit files.

        Args:
            *paths: The files.
            **more: As :meth:`FakePhone.ask`.

        Returns:
            The answer.
        """
        body = {**await self.seen(), "files": await self.chosen(*paths), "message": "from the phone"}
        return await self.ask("commit", body, **more)

    async def allow_hooks(self) -> None:
        """Say yes to the present hooks: turn Git for phones off and on."""
        await self.world.change(git=False)
        await self.world.change(git=True)

    def row(self, name: str) -> RemoteControlCommandModel:
        """Return the last row of the log for a command.

        Args:
            name: The command, without its group.
        """
        rows = [row for row in self.world.rows(RemoteControlCommandModel) if row.command == f"git.{name}"]
        return max(rows, key=lambda row: row.received_at)


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let ``world`` take the real handler for Git. A fixture asks for this before ``world``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    stub = bridge_tests.stub_module
    monkeypatch.setattr(bridge_tests, "stub_module", lambda name: git_handler if name == "git" else stub(name))


@pytest.fixture
async def desk(built: None, world: bridge_tests.World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    """Turn Git on for phones, and connect one.

    Args:
        built: The handler is in place.
        world: The computer.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The phone with its folder.
    """
    repo = await asyncio.to_thread(_make_repo, tmp_path, monkeypatch, world.project)
    await world.change(git=True)
    return _Desk(world, repo, await world.phone())


async def test_git_is_off_until_the_person_allows_it(desk: _Desk) -> None:
    """With the switch off, each command is refused and the folder stays as it is."""
    seen = await desk.seen()
    await desk.world.change(git=False)
    for name, body in {
        "status": {},
        "branches": {},
        "diff": {"path": "a.txt", "hash": "0" * 64},
        "make_branch": {**seen, "name": "new"},
        "switch": {**seen, "name": "main"},
        "commit": {**seen, "files": [{"path": "a.txt", "hash": "0" * 64}], "message": "m"},
        "pull": seen,
        "push": seen,
        "open_pull_request": {**seen, "title": "t", "body": "", "draft": True},
        "read_pull_request": {},
    }.items():
        answer = await desk.ask(name, body)
        assert (name, answer["code"], answer["body"]) == (name, "not_allowed", {})
    assert "new" not in desk.repo.run("branch")


async def test_the_phone_gets_the_status_without_a_path(desk: _Desk) -> None:
    """The answer has the ids and names of the frame, and a folder that is not approved is refused."""
    desk.repo.write("a.txt", "two\n")
    status = (await desk.ask("status"))["body"]
    assert (status["folder_id"], status["folder_name"], status["agent_works"]) == (desk.folder_id, "project", False)
    assert status["folder_path"] == ""
    assert [file["path"] for file in status["files"]] == ["a.txt"]
    status.pop("remote_address")
    assert str(desk.world.project) not in json.dumps(status)
    diff = await desk.ask("diff", (await desk.chosen("a.txt"))[0])
    assert "+two" in diff["body"]["diff"]
    assert {branch["name"] for branch in (await desk.ask("branches"))["body"]["branches"]} == {"main", "work"}
    assert (await desk.ask("status", {"folder_id": "other"}))["code"] == "not_allowed"
    assert desk.row("diff").detail == {"folder": str(desk.repo.path)}


async def test_the_phone_makes_a_branch_commits_and_pushes(desk: _Desk) -> None:
    """Each write is in the log with the folder, the branch and the commit, and without the message."""
    desk.repo.write("a.txt", "two\n")
    made = await desk.ask("make_branch", {**await desk.seen(), "name": "phone"})
    assert (made["code"], made["body"]["branch"]) == ("ok", "phone")
    done = await desk.commit("a.txt")
    commit = desk.repo.run("rev-parse", "HEAD")
    assert (done["code"], done["body"]) == ("ok", {"branch": "phone", "commit": commit, "changed": True})
    assert (await desk.ask("push", await desk.seen()))["code"] == "ok"
    assert desk.repo.run("rev-parse", "phone", cwd=desk.repo.remote) == commit
    assert (await desk.ask("switch", {**await desk.seen(), "name": "main"}))["code"] == "ok"
    assert (await desk.ask("pull", await desk.seen()))["body"]["changed"] is False
    for name in ("commit", "push"):
        row = desk.row(name)
        more = {"upstream": "set"} if name == "push" else {}
        assert row.detail == {"folder": str(desk.repo.path), "branch": "phone", "commit": commit, **more}
        assert (row.phone_id, row.result) == (desk.phone.id, "ok")
    assert "from the phone" not in str([vars(row) for row in desk.world.rows(RemoteControlCommandModel)])


async def test_a_late_command_gets_the_new_status(desk: _Desk) -> None:
    """The refusal ``changed`` has it, and the other refusals have their reason and a text."""
    desk.repo.write("a.txt", "two\n")
    desk.repo.write(".env", "x")
    seen, files = await desk.seen(), await desk.chosen("a.txt")
    desk.repo.write("a.txt", "three\n")
    late = await desk.ask("commit", {**seen, "files": files, "message": "m"})
    assert (late["code"], late["reason"]) == ("failed", "changed")
    assert late["body"]["status"]["files"][1]["hash"] != files[0]["hash"]
    assert late["body"]["status"]["folder_id"] == desk.folder_id

    private = [{"path": ".env", "hash": files[0]["hash"]}]
    refused = await desk.ask("commit", {**seen, "files": private, "message": "m"})
    assert (refused["reason"], refused["body"]) == ("private_file", {})
    assert ".env" in refused["message"]
    desk.repo.run("switch", "-q", "main")
    assert (await desk.commit("a.txt"))["reason"] == "default_branch"
    assert desk.row("commit").reason == "default_branch"


async def test_a_repeated_command_id_makes_one_commit_and_one_pull_request(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second answer comes from the log.

    Args:
        desk: The phone with its folder.
        monkeypatch: Pytest monkeypatch.
    """
    desk.repo.write("a.txt", "new\n")
    body = {**await desk.seen(), "files": await desk.chosen("a.txt"), "message": "one"}
    first = await desk.ask("commit", body, command_id=b"a" * 16)
    again = await desk.ask("commit", body, command_id=b"a" * 16)
    assert (first["code"], again["code"], again["repeated"]) == ("ok", "ok", True)
    assert desk.repo.run("rev-list", "--count", "main..HEAD") == "1"

    state = await asyncio.to_thread(_make_github, desk.repo, monkeypatch)
    request = {**await desk.seen(), "title": "T", "body": "B", "base": "main", "draft": True}
    opened = await desk.ask("open_pull_request", request, command_id=b"b" * 16)
    assert opened["body"] == {"number": 7, "url": "https://github.com/acme/app/pull/7", "draft": True}
    # Without the log, a second one would open.
    (state / "list").write_text("[]")
    assert (await desk.ask("open_pull_request", request, command_id=b"b" * 16))["code"] == "ok"
    assert (state / "calls").read_text().count("pr\0create\0") == 1
    assert (desk.row("open_pull_request").detail or {})["pull_request"].endswith("/pull/7")
    assert (await desk.ask("read_pull_request"))["body"] == {}


async def test_an_agent_in_the_folder_closes_commit_and_switch(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn of any chat in the folder counts, also of a chat that the phone cannot see, and so does later work.

    Args:
        desk: The phone with its folder.
        monkeypatch: Pytest monkeypatch.
    """
    desk.repo.write("a.txt", "two\n")
    for chat, works in ((bridge_tests.OUTSIDE, False), (bridge_tests.TAKEN, True)):
        release = asyncio.Event()
        desk.world.script = bridge_tests.holding(release)
        window = desk.world.desk(chat)
        await desk.world.turn(chat)
        assert (chat, (await desk.ask("status"))["body"]["agent_works"]) == (chat, works)
        if works:
            assert (await desk.commit("a.txt"))["reason"] == "agent_works"
            assert (await desk.ask("pull", await desk.seen()))["reason"] == "agent_works"
            for name in ("switch", "make_branch"):
                answer = await desk.ask(name, {**await desk.seen(), "name": "main" if name == "switch" else "new"})
                assert answer["reason"] == "agent_works"
        release.set()
        await window.task
        await bridge_tests.until(lambda: not bridge_tests.live_turns.all_running())
    # The heartbeat of the ended turn can count for a moment.
    async with asyncio.timeout(10):
        while (await desk.ask("status"))["body"]["agent_works"]:  # noqa: ASYNC110 - no event tells its end
            await asyncio.sleep(0.05)

    monkeypatch.setitem(git_handler.kept_clis.kept, "session", object())
    monkeypatch.setattr(git_handler, "running_cli_calls", lambda chat: {"call"} if chat == bridge_tests.CHAT else set())
    assert (await desk.commit("a.txt"))["reason"] == "agent_works"
    assert desk.repo.run("rev-list", "--count", "main..HEAD") == "0"


async def test_a_queued_message_that_starts_stops_a_commit_that_runs(desk: _Desk) -> None:
    """The person lets the queue go on while a hook runs. The branch does not move under the agent."""
    release = asyncio.Event()
    desk.world.script = bridge_tests.holding(release)
    named = {"client_turn_id": "1", "text": "one"}
    sent = await desk.phone.ask("chats.send", named, chat=bridge_tests.CHAT)
    await bridge_tests.put(desk.phone, "two")
    await desk.phone.ask("chats.stop", chat=bridge_tests.CHAT, turn=sent["body"]["turn_id"])
    await bridge_tests.until(lambda: bridge_tests.queue_of(desk.world).held)
    async with asyncio.timeout(10):
        while (await desk.ask("status"))["body"]["agent_works"]:  # noqa: ASYNC110 - no event tells its end
            await asyncio.sleep(0.05)
    started, go = desk.repo.base / "started", desk.repo.base / "go"
    desk.repo.hook("pre-commit", f"touch '{started}'; while [ ! -e '{go}' ]; do sleep 0.05; done")
    await desk.allow_hooks()
    desk.repo.write("a.txt", "two\n")
    before = desk.repo.run("rev-parse", "HEAD")
    asked = asyncio.create_task(desk.commit("a.txt"))
    await bridge_tests.until(started.exists)
    try:
        # The task of the commit reads the answers now.
        desk.phone.command("chats.resume_queue", chat=bridge_tests.CHAT)
        await desk.world.turn()
    finally:
        go.touch()

    assert (await asked)["reason"] == "agent_works"

    assert desk.repo.run("rev-parse", "HEAD") == before
    assert desk.repo.run("status", "--porcelain") == " M a.txt"
    release.set()


async def test_a_stopped_agent_that_still_works_counts(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stream of the turn is over, but its CLI ignores the stop.

    Args:
        desk: The phone with its folder.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr("core.async_tasks.CANCEL_WAIT_SECONDS", 0.05)
    done = asyncio.Event()

    async def stubborn(*_given: Any) -> Any:
        """Work on after the stop."""
        yield bridge_tests.TextDelta("working")
        while not done.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await done.wait()

    desk.world.script = stubborn
    window = desk.world.desk()
    turn = await desk.world.turn()
    await bridge_tests.until(lambda: "working" in window.text)
    desk.repo.write("a.txt", "two\n")
    turn.stop()
    try:
        await window.task
        # Only the turn list of phone control knows it now.
        assert not turn.over.is_set()
        monkeypatch.setattr(git_handler.chat_turns, "may_run", lambda _row: False)
        assert (await desk.commit("a.txt"))["reason"] == "agent_works"
    finally:
        done.set()
    await bridge_tests.until(turn.over.is_set)
    assert (await desk.commit("a.txt"))["code"] == "ok"


async def test_the_repository_of_a_chat_below_the_approved_folder(desk: _Desk, tmp_path: Path) -> None:
    """With a chat id, the phone reaches the repository of this chat, and nothing above the approved folder."""
    parent = tmp_path / "many"
    inner = parent / "app" / "src"
    desk.repo.run("clone", "-q", str(desk.repo.remote), str(parent / "app"))
    inner.mkdir()
    with Session(desk.world.engine) as session, session.begin():
        row = session.get_one(AgentConversationModel, bridge_tests.OUTSIDE)
        row.repo_path = str(inner)
        session.add(
            RemoteControlFolderModel(id="many", username=bridge_tests.USER, path=str(parent.resolve()), kind="folder")
        )
    await bridge_tests.on_thread(desk.world.bridge.limits_changed)

    many = {"folder_id": "many"}
    assert (await desk.ask("status", many))["reason"] == "not_repository"
    status = await desk.ask("status", many, chat=bridge_tests.OUTSIDE)
    assert (status["body"]["folder_name"], status["body"]["folder_id"]) == ("app", "many")
    # The file panel reads from the approved folder, and the paths of the status start in the repository.
    assert status["body"]["folder_path"] == "app"
    wrong = {**many, "branch": status["body"]["branch"], "commit": "0" * 40, "remote_key": status["body"]["remote_key"]}
    late = await desk.ask("make_branch", {**wrong, "name": "fix/late"}, chat=bridge_tests.OUTSIDE)
    assert (late["reason"], late["body"]["status"]["folder_path"]) == ("changed", "app")
    # The chat works in another approved folder than the command names.
    assert (await desk.ask("status", many, chat=bridge_tests.CHAT))["code"] == "not_allowed"
    shutil.rmtree(parent / "app" / ".git")
    desk.repo.run("init", "-q", str(tmp_path / "many" / ".."))
    assert (await desk.ask("status", many, chat=bridge_tests.OUTSIDE))["reason"] == "not_repository_root"


async def test_new_hooks_need_a_new_yes_at_the_computer(desk: _Desk) -> None:
    """The yes to the Git switch covers the hooks of that moment, and only the desk can give the next one."""
    desk.repo.write("a.txt", "two\n")
    desk.repo.hook("pre-commit", f"touch '{desk.repo.marker}'")
    refused = await desk.commit("a.txt")
    assert (refused["code"], refused["reason"], refused["body"]) == ("failed", "hooks_changed", {})
    assert not desk.repo.marker.exists()
    assert (await desk.ask("status"))["code"] == "ok"

    # Phone control off and on again is no yes to the hooks, and a restart of the app is none either.
    await desk.world.change(enabled=False)
    await desk.world.change(enabled=True)
    handler = desk.world.bridge.handlers["git"]
    fresh = git_handler.Handler(handler.services)
    await bridge_tests.on_thread(fresh.limits_changed, desk.world.bridge._limits)
    await desk.phone.connect()
    assert (await desk.commit("a.txt"))["reason"] == "hooks_changed"

    await desk.allow_hooks()
    assert (await desk.commit("a.txt"))["code"] == "ok"
    assert desk.repo.marker.exists()


async def test_a_folder_that_the_person_adds_brings_its_hooks(desk: _Desk, tmp_path: Path) -> None:
    """The yes to a folder covers its own repository and the repositories of the chats in it, and nothing else."""
    many = tmp_path / "many"
    for name in ("app", "unknown"):
        desk.repo.run("clone", "-q", str(desk.repo.remote), str(many / name))
        desk.repo.script(many / name / ".git/hooks/pre-push", "true")
    _set_chat_folder(desk, many / "app")
    with Session(desk.world.engine) as session, session.begin():
        path = str(await asyncio.to_thread(many.resolve))
        session.add(RemoteControlFolderModel(id="many", username=bridge_tests.USER, path=path, kind="folder"))
    await bridge_tests.on_thread(desk.world.bridge.limits_changed)

    def make(name: str) -> dict[str, Any]:
        """Build the body for a new branch.

        Args:
            name: The folder of the clone.
        """
        seen = git_actions.read_status(many / name)
        return {
            "folder_id": "many",
            "branch": seen.branch,
            "commit": seen.commit,
            "remote_key": seen.remote_key,
            "name": "new",
        }

    known = await desk.ask("make_branch", make("app"), chat=bridge_tests.OUTSIDE)
    assert (known["code"], known["reason"]) == ("ok", "")
    _set_chat_folder(desk, many / "unknown")
    unknown = await desk.ask("make_branch", make("unknown"), chat=bridge_tests.OUTSIDE)
    assert unknown["reason"] == "hooks_changed"
    programs = await asyncio.to_thread(git_actions.read_programs, many / "unknown")
    git_approvals.approve(desk.world.engine, bridge_tests.USER, str(many / "unknown"), programs.own or "")
    assert (await desk.ask("make_branch", make("unknown"), chat=bridge_tests.OUTSIDE))["code"] == "ok"


async def test_no_text_of_git_reaches_the_phone_or_the_log(desk: _Desk, caplog: pytest.LogCaptureFixture) -> None:
    """A hook and a server print a secret, and an address has one.

    Args:
        desk: The phone with its folder.
        caplog: The log.
    """
    caplog.set_level(0)
    marker = bridge_tests.MARKER
    desk.repo.script(desk.repo.remote / "hooks/pre-receive", f"echo {marker}; exit 1")
    refused = await desk.ask("push", await desk.seen())
    assert (refused["reason"], refused["message"]) == ("push_refused", git_actions.MESSAGES["remote_refused"])
    desk.repo.run("remote", "set-url", "origin", f"/{marker}")
    lost = await desk.ask("push", await desk.seen())
    assert lost["code"] == "failed"
    desk.repo.hook("pre-commit", f"echo {marker} >&2; exit 1")
    await desk.allow_hooks()
    desk.repo.write("a.txt", "two\n")
    failed = await desk.commit("a.txt")
    assert (failed["reason"], failed["message"]) == ("hook_failed", git_actions.MESSAGES["hook_failed"])
    # A repeat gets the fixed message too, but the path of a file stays out of the log.
    assert desk.row("commit").message == failed["message"]
    chosen = {**await desk.seen(), "files": await desk.chosen("a.txt"), "message": "x"}
    desk.repo.write("a.txt", "three\n")
    late = await desk.ask("commit", chosen)
    assert late["message"].endswith("a.txt")
    assert (desk.row("commit").reason, desk.row("commit").message) == ("changed", None)
    assert marker not in str([refused, lost, failed])
    assert marker not in caplog.text
    assert marker not in str([vars(row) for row in desk.world.rows(RemoteControlCommandModel)])


def _set_chat_folder(desk: _Desk, folder: Path) -> Any:
    """Let a chat work in a folder, and make the part of a command that names it.

    Args:
        desk: The phone with its folder.
        folder: The folder of the chat.

    Returns:
        The context of a command for the chat, with no approved folder yet.
    """
    with Session(desk.world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, bridge_tests.OUTSIDE).repo_path = str(folder)
    return SimpleNamespace(folder=None, command=SimpleNamespace(chat_id=bridge_tests.OUTSIDE))


def _make_home(tmp_path: Path) -> Path:
    """Make a home folder that is a repository, with an approved folder ``Code`` in it.

    Args:
        tmp_path: Pytest temporary folder.

    Returns:
        The real path of the home folder.
    """
    home = tmp_path.resolve() / "home"
    for folder in (".git", "Code/notes", "Code/app/.git", "Code/app/src"):
        (home / folder).mkdir(parents=True)
    return home


async def test_letter_case_leads_to_no_repository_above_the_approved_folder(
    desk: _Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a Mac disk, ``Code`` and ``code`` are one folder, and ``realpath`` keeps the letters of the chat.

    Args:
        desk: The phone with its folder.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    home = _make_home(tmp_path)
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def ignore_case(path: Any, *arguments: Any, real: Any = real, **named: Any) -> os.stat_result:
            """Look up a path as a disk does that ignores the letter case of ``Code``.

            Args:
                path: The path, or a descriptor.
                *arguments: Other arguments.
                real: The function of the system.
                **named: Other named arguments.

            Returns:
                The entry of the disk.
            """
            is_path = not isinstance(path, int)
            return real(os.fspath(path).replace("/code", "/Code") if is_path else path, *arguments, **named)

        monkeypatch.setattr(os, name, ignore_case)
    handler = desk.world.bridge.handlers["git"]
    assert isinstance(handler, git_handler.Handler)
    for below, found in (("notes", "notes"), ("app/src", "app"), ("app", "app"), ("", "")):
        context = _set_chat_folder(desk, home / "code" / below)
        context.folder = str(home / "Code")
        repository = handler._repository(context)
        assert (below, repository) == (below, home / "code" / found)
        git_handler._check_place(repository, context.folder)
    for outside in (home, home.parent, home / "other"):
        with pytest.raises(LimitError):
            git_handler._check_place(outside, str(home / "Code"))


async def test_a_search_that_never_meets_the_approved_folder_is_refused(
    desk: _Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder can move between the check and the search. Then nothing is found, also when a repository is near.

    Args:
        desk: The phone with its folder.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    outside = tmp_path / "outside" / "app"
    (outside / ".git").mkdir(parents=True)
    context = _set_chat_folder(desk, outside)
    context.folder = str(desk.world.project.resolve())
    monkeypatch.setattr(git_handler, "_holds", lambda _root, _folder: True)
    handler = desk.world.bridge.handlers["git"]
    assert isinstance(handler, git_handler.Handler)
    with pytest.raises(LimitError):
        handler._repository(context)


async def test_an_agent_behind_a_link_works_in_the_folder(desk: _Desk, tmp_path: Path) -> None:
    """The folder of the chat holds the repository, and its path has a link."""
    link = tmp_path / "link"
    link.symlink_to(desk.world.project.parent)
    _set_chat_folder(desk, link)
    release = asyncio.Event()
    desk.world.script = bridge_tests.holding(release)
    window = desk.world.desk(bridge_tests.OUTSIDE)
    await desk.world.turn(bridge_tests.OUTSIDE)
    assert (await desk.ask("status"))["body"]["agent_works"]
    release.set()
    await window.task


async def test_a_limit_that_goes_off_stops_a_commit_that_runs(desk: _Desk) -> None:
    """After the route returned, a hook that still runs cannot lead to a commit."""
    started, go = desk.repo.base / "started", desk.repo.base / "go"
    desk.repo.hook("pre-commit", f"touch '{started}'; while [ ! -e '{go}' ]; do sleep 0.05; done")
    await desk.allow_hooks()
    desk.repo.write("a.txt", "two\n")
    before = desk.repo.run("rev-parse", "HEAD")
    asked = asyncio.create_task(desk.commit("a.txt"))
    await bridge_tests.until(started.exists)
    await desk.world.change(git=False)
    go.touch()

    assert (await asked)["code"] == "not_allowed"

    lock = desk.repo.path / ".git/index.lock"
    await bridge_tests.until(lambda: not lock.exists())
    assert desk.repo.run("rev-parse", "HEAD") == before
    assert desk.repo.run("status", "--porcelain") == " M a.txt"


async def test_a_folder_that_becomes_a_link_is_refused(desk: _Desk, tmp_path: Path) -> None:
    """An agent cannot lead the phone to a repository outside after the check of the limits."""
    real = git_actions.read_status

    def swapped(folder: Path) -> git_actions.RepositoryStatus:
        """Replace the folder just before the read.

        Args:
            folder: The folder.
        """
        moved = tmp_path / "moved"
        folder.rename(moved)
        folder.symlink_to(moved)
        return real(folder)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(git_actions, "read_status", swapped)
        answer = await desk.ask("status")
    assert (answer["code"], answer["body"]) == ("not_allowed", {})
