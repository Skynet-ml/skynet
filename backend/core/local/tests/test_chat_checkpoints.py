"""Tests for the file checkpoints of local chats, with real git in temporary folders only."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .. import chat_checkpoints as checkpoints
from ..chat_checkpoints import CheckpointError

CHAT = "chat/../שלום ~^:"


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own git settings out of the git commands.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(cwd: Path, *argv: str, stdin: str = "") -> str:
    """Run git in a folder and return its output.

    Args:
        cwd: The folder.
        *argv: The git arguments.
        stdin: The standard input.

    Returns:
        The standard output, without the last line end.
    """
    settings = ("user.name=t", "user.email=t@example.com", "protocol.file.allow=always")
    options = [part for setting in settings for part in ("-c", setting)]
    command = ["git", *options, *argv]
    result = subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True, input=stdin)
    return result.stdout.rstrip("\n")


def _repo(folder: Path, commit: bool = True) -> Path:
    """Make a repository, with one file in one commit.

    Args:
        folder: Where.
        commit: Whether to make the commit.

    Returns:
        The folder.
    """
    folder.mkdir(parents=True)
    _git(folder, "init", "-q")
    if commit:
        (folder / "file.txt").write_text("original\n")
        _git(folder, "add", ".")
        _git(folder, "commit", "-qm", "initial")
    return folder


def _state(root: Path) -> tuple[object, ...]:
    """Read all that a capture must not change.

    Args:
        root: The repository.

    Returns:
        HEAD, the branches, the index file and each file.
    """
    index = root / ".git" / "index"
    files = {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }
    return (
        (root / ".git" / "HEAD").read_text(),
        _git(root, "for-each-ref", "refs/heads"),
        index.read_bytes() if index.exists() else None,
        files,
    )


def _held(root: Path, turn: int = 0) -> set[str]:
    """List the files of a checkpoint.

    Args:
        root: The repository.
        turn: The turn.

    Returns:
        The paths.
    """
    ref = next(ref for ref in _refs(root) if ref.endswith(f"/turn/{turn}"))
    return set(filter(None, _git(root, "ls-tree", "-rz", "--name-only", ref).split("\0")))


def _refs(root: Path) -> list[str]:
    """List the checkpoint refs.

    Args:
        root: The repository.

    Returns:
        The names.
    """
    return _git(root, "for-each-ref", "--format=%(refname)", "refs/skynet").split()


async def test_capture_and_restore_round_trip(tmp_path: Path) -> None:
    """A restore brings back edits, deletions and untracked files, and removes new files.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    names = ["with space.txt", "new\nline.txt", "שלום.txt", "é:(top)*.txt", "-dash", "deep/er/x.txt"]
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    (root / "file.txt").write_text("staged\n")
    _git(root, "add", "file.txt")
    (root / "file.txt").write_text("edited\n")
    before = _state(root)

    assert await checkpoints.capture(root, CHAT, 0)

    assert _state(root) == before
    assert not list((root / ".git" / "objects").glob("tmp_*"))
    assert await checkpoints.has(root, CHAT, 0)
    assert not await checkpoints.has(root, CHAT, 1)
    for name in names:
        (root / name).unlink()
    (root / "file.txt").write_text("agent\n")
    (root / "added" / "דף").mkdir(parents=True)
    (root / "added" / "דף" / "a.txt").write_text("new")
    (root / "staged.txt").write_text("new")
    _git(root, "add", "staged.txt")
    _git(root, "commit", "-qm", "agent")
    head = _git(root, "rev-parse", "HEAD")
    assert await checkpoints.capture(root, CHAT, 1)
    changed = {*names, "file.txt", "added/דף/a.txt", "staged.txt"}
    assert set(await checkpoints.changed_paths(root, CHAT, 0, 1)) == changed

    await checkpoints.restore(root, CHAT, 0)

    assert _state(root)[3] == before[3]
    assert not (root / "added").exists()
    assert _git(root, "rev-parse", "HEAD") == head
    assert _git(root, "diff", "--cached", "--name-only") == ""

    await checkpoints.restore(root, CHAT, 1)
    assert (root / "added" / "דף" / "a.txt").read_text() == "new"
    assert not (root / "with space.txt").exists()


async def test_not_a_repository(tmp_path: Path) -> None:
    """A folder without a working tree has no checkpoints.

    Args:
        tmp_path: Pytest temporary folder.
    """
    bare = tmp_path / "bare"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare")
    (tmp_path / "plain").mkdir()
    for folder in (tmp_path / "plain", bare, tmp_path / "missing"):
        assert not await checkpoints.capture(folder, CHAT, 0)
        assert not await checkpoints.has(folder, CHAT, 0)
        await checkpoints.delete(folder, CHAT)
        with pytest.raises(CheckpointError, match="not in a Git repository"):
            await checkpoints.restore(folder, CHAT, 0)


async def test_no_commit_and_detached_head(tmp_path: Path) -> None:
    """A repository without a commit and a detached HEAD both work and stay so.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "unborn", commit=False)
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "קובץ.txt").write_text("one")
    assert await checkpoints.capture(root, CHAT, 1)
    (root / "קובץ.txt").write_text("two")
    (root / "b.txt").write_text("b")
    _git(root, "add", ".")
    await checkpoints.restore(root, CHAT, 1)
    assert (root / "קובץ.txt").read_text() == "one"
    assert not (root / "b.txt").exists()
    assert _git(root, "ls-files") == ""
    await checkpoints.restore(root, CHAT, 0)
    assert [path.name for path in root.iterdir()] == [".git"]

    detached = _repo(tmp_path / "detached")
    _git(detached, "checkout", "-q", "--detach")
    head = (detached / ".git" / "HEAD").read_text()
    assert await checkpoints.capture(detached, CHAT, 0)
    (detached / "file.txt").write_text("agent\n")
    await checkpoints.restore(detached, CHAT, 0)
    assert (detached / "file.txt").read_text() == "original\n"
    assert (detached / ".git" / "HEAD").read_text() == head


@pytest.mark.parametrize("staged_outside", [False, True])
async def test_subfolder_only(tmp_path: Path, staged_outside: bool) -> None:
    """A chat in a subfolder leaves the rest of the repository alone, with a conflict there too.

    Args:
        tmp_path: Pytest temporary folder.
        staged_outside: Whether the other file is staged, else it is in a merge conflict.
    """
    root = _repo(tmp_path / "repo")
    sub = root / "sub dir"
    sub.mkdir()
    (sub / "a.txt").write_text("a")
    if staged_outside:
        (root / "file.txt").write_text("user\n")
        _git(root, "add", "file.txt")
    else:
        blob = _git(root, "rev-parse", "HEAD:file.txt")
        entries = "".join(f"100644 {blob} {stage}\tfile.txt\n" for stage in (1, 2, 3))
        _git(root, "rm", "-q", "--cached", "file.txt")
        _git(root, "update-index", "--index-info", stdin=entries)
    status = _git(root, "status", "--porcelain", "--", "file.txt")
    assert await checkpoints.capture(sub, CHAT, 0)
    (sub / "a.txt").write_text("agent")
    (sub / "b.txt").write_text("agent")
    (root / "outside.txt").write_text("keep")
    assert await checkpoints.capture(sub, CHAT, 1)
    assert set(await checkpoints.changed_paths(sub, CHAT, 0, 1)) == {"a.txt", "b.txt"}

    await checkpoints.restore(sub, CHAT, 0)

    assert (sub / "a.txt").read_text() == "a"
    assert not (sub / "b.txt").exists()
    assert (root / "outside.txt").read_text() == "keep"
    assert _git(root, "status", "--porcelain", "--", "file.txt") == status


async def test_empty_subfolder(tmp_path: Path) -> None:
    """An empty folder has a checkpoint, and is still there after a restore.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    assert await checkpoints.capture(sub, CHAT, 0)
    (sub / "a.txt").write_text("agent")
    _git(sub, "add", "a.txt")
    await checkpoints.restore(sub, CHAT, 0)
    assert list(sub.iterdir()) == []


async def test_ignored_files_stay(tmp_path: Path) -> None:
    """A file that Git ignored at the checkpoint stays, also when the agent staged or un-ignored it.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    (root / ".gitignore").write_text(".env\nforced.txt\n")
    for folder in (root, sub):
        (folder / ".env").write_text("secret")
    (root / "forced.txt").write_text("forced")
    _git(root, "add", "-f", "forced.txt")
    for folder in (root, sub):
        assert await checkpoints.capture(folder, CHAT if folder == root else "sub", 0)
    assert _held(root) == {".gitignore", "file.txt", "forced.txt"}

    (root / "forced.txt").write_text("agent")
    (root / ".gitignore").write_text("hidden.txt\n")
    (root / "new").mkdir()
    (root / "new" / ".gitignore").write_text("also.txt\n")
    for name in ("hidden.txt", "new/also.txt"):
        (root / name).write_text("agent")
    _git(root, "add", "-A")
    assert await checkpoints.capture(root, CHAT, 1)
    assert ".env" in await checkpoints.changed_paths(root, CHAT, 0, 1)

    await checkpoints.restore(sub, "sub", 0)
    await checkpoints.restore(root, CHAT, 0, [".env"])
    assert (sub / ".env").read_text() == (root / ".env").read_text() == "secret"
    await checkpoints.restore(root, CHAT, 0)
    assert (sub / ".env").read_text() == (root / ".env").read_text() == "secret"
    assert (root / "forced.txt").read_text() == "forced"
    assert not (root / "hidden.txt").exists()
    assert not (root / "new").exists()


async def test_ignored_folder(tmp_path: Path) -> None:
    """A chat folder that Git ignores has no checkpoint, and says so.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / ".gitignore").write_text("build/\n")
    (root / "build").mkdir()
    (root / "build" / "a.txt").write_text("a")
    with pytest.raises(CheckpointError, match="ignores this folder"):
        await checkpoints.capture(root / "build", CHAT, 0)
    assert _refs(root) == []


async def test_nested_repositories_stay(tmp_path: Path) -> None:
    """Untracked repositories inside the folder keep their files.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    _repo(root / "scratch" / "empty [repo]", commit=False)
    (root / "scratch" / "empty [repo]" / "private.txt").write_text("private")
    _repo(root / "committed")
    (root / "untracked.txt").write_text("new")
    assert await checkpoints.capture(root, CHAT, 0)
    assert _held(root) == {"committed", "file.txt", "untracked.txt"}
    _repo(root / "later")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "scratch" / "empty [repo]" / "private.txt").read_text() == "private"
    assert (root / "committed" / "file.txt").exists()
    assert (root / "later" / "file.txt").exists()


async def test_submodules(tmp_path: Path) -> None:
    """Edits in submodules, also nested ones, have checkpoints, and their HEAD stays.

    Args:
        tmp_path: Pytest temporary folder.
    """
    nested, library = _repo(tmp_path / "nested"), _repo(tmp_path / "library")
    _git(library, "submodule", "--quiet", "add", str(nested), "nested")
    _git(library, "commit", "-qm", "nested")
    root = _repo(tmp_path / "root")
    _git(root, "submodule", "--quiet", "add", str(library), "library")
    _git(root, "commit", "-qm", "library")
    _git(root, "submodule", "--quiet", "update", "--init", "--recursive")
    files = ["file.txt", "library/file.txt", "library/nested/file.txt"]
    (root / files[1]).write_text("captured\n")
    head = _git(root / "library", "rev-parse", "HEAD")
    assert await checkpoints.capture(root, CHAT, 0)
    for name in files:
        (root / name).write_text("agent\n")
        (root / f"{name}.added").write_text("agent\n")
    assert await checkpoints.capture(root, CHAT, 1)
    assert set(await checkpoints.changed_paths(root, CHAT, 0, 1)) >= {*files, *(f"{name}.added" for name in files)}

    await checkpoints.restore(root, CHAT, 0, [files[2], f"{files[2]}.added"])
    assert [(root / name).read_text() for name in files] == ["agent\n", "agent\n", "original\n"]
    assert not (root / f"{files[2]}.added").exists()

    await checkpoints.restore(root, CHAT, 0)
    assert [(root / name).read_text() for name in files] == ["original\n", "captured\n", "original\n"]
    assert not any((root / f"{name}.added").exists() for name in files)
    assert _git(root / "library", "rev-parse", "HEAD") == head

    await checkpoints.copy(root, CHAT, "fork", 0)
    await checkpoints.delete(root, CHAT)
    folders = [root, root / "library", root / "library" / "nested"]
    assert [len(_refs(folder)) for folder in folders] == [1, 1, 1]
    await checkpoints.delete(root, "fork")
    assert [_refs(folder) for folder in folders] == [[], [], []]


async def test_restore_some_paths(tmp_path: Path) -> None:
    """Only the named files change: a write, a deletion of a new file, and a file that came back.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / "gone[1].txt").write_text("gone")
    (root / "other.txt").write_text("other")
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "gone[1].txt").unlink()
    for name in ("file.txt", "other.txt", "dir/new.txt", "dir/new2.txt", "gone1.txt"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("agent")
    _git(root, "add", "-A")

    await checkpoints.restore(root, CHAT, 0, ["file.txt", "gone[1].txt", "dir/new.txt", "never.txt"])

    assert (root / "file.txt").read_text() == "original\n"
    assert (root / "gone[1].txt").read_text() == "gone"
    assert not (root / "dir" / "new.txt").exists()
    assert {(root / name).read_text() for name in ("other.txt", "dir/new2.txt", "gone1.txt")} == {"agent"}
    assert set(_git(root, "diff", "--cached", "--name-only").split()) == {"other.txt", "dir/new2.txt", "gone1.txt"}
    await checkpoints.restore(root, CHAT, 0, [])
    assert (root / "other.txt").read_text() == "agent"


async def test_restore_refuses_bad_paths(tmp_path: Path) -> None:
    """A path outside the folder, in Git's data or behind a link changes nothing.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("keep")
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "link").symlink_to(outside)
    (root / "dir").mkdir()
    (root / "file.txt").write_text("agent")
    bad = ["../outside/a.txt", str(outside / "a.txt"), ".git/config", "x/.GIT/config", "link/a.txt", "dir", "", "."]
    for name in bad:
        with pytest.raises(CheckpointError):
            await checkpoints.restore(root, CHAT, 0, ["file.txt", name])
    assert (root / "file.txt").read_text() == "agent"
    assert (outside / "a.txt").read_text() == "keep"
    await checkpoints.restore(root, CHAT, 0)
    assert not (root / "link").is_symlink()
    assert (outside / "a.txt").read_text() == "keep"


async def test_links_modes_and_replaced_folders(tmp_path: Path) -> None:
    """Links, the executable bit, and a file that became a folder come back.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / "run.sh").write_text("#!/bin/sh\n")
    (root / "run.sh").chmod(0o755)
    (root / "link").symlink_to("missing target")
    (root / "folder").mkdir()
    (root / "folder" / "a.txt").write_text("a")
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "run.sh").chmod(0o644)
    (root / "link").unlink()
    (root / "link").mkdir()
    (root / "link" / "x").write_text("agent")
    (root / "folder" / "a.txt").unlink()
    (root / "folder").rmdir()
    (root / "folder").symlink_to(tmp_path)
    (root / "broken").symlink_to("nowhere")
    await checkpoints.restore(root, CHAT, 0)
    assert os.access(root / "run.sh", os.X_OK)
    assert str((root / "link").readlink()) == "missing target"
    assert (root / "folder" / "a.txt").read_text() == "a"
    assert not (root / "folder").is_symlink()
    assert not (root / "broken").is_symlink()


async def test_case_only_rename(tmp_path: Path) -> None:
    """A new name that differs only in case never costs the saved file.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / "Parts").mkdir()
    (root / "Parts" / "Card.txt").write_text("card")
    (root / "Utils.txt").write_text("utils")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "names")
    for paths in (None, ["Utils.txt", "utils.txt", "Parts/Card.txt", "parts/Card.txt"]):
        assert await checkpoints.capture(root, CHAT, 0)
        _git(root, "mv", "Parts", "moving")
        _git(root, "mv", "moving", "parts")
        _git(root, "mv", "Utils.txt", "moving")
        _git(root, "mv", "moving", "utils.txt")
        await checkpoints.restore(root, CHAT, 0, paths)
        assert (root / "Utils.txt").read_text() == "utils"
        assert (root / "Parts" / "Card.txt").read_text() == "card"
        assert _git(root, "status", "--porcelain") == ""


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
async def test_flags_do_not_hide_edits(tmp_path: Path, flag: str) -> None:
    """An edit of a file that the user told Git to overlook is saved and comes back.

    Args:
        tmp_path: Pytest temporary folder.
        flag: The index flag.
    """
    root = _repo(tmp_path / "repo")
    _git(root, "update-index", flag, "file.txt")
    (root / "file.txt").write_text("local\n")
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "file.txt").write_text("agent\n")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "file.txt").read_text() == "local\n"


async def test_sparse_checkout(tmp_path: Path) -> None:
    """Files that a sparse checkout leaves out are no deletions, and stay out.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    for name in ("in/a.txt", "out/b.txt"):
        (root / name).parent.mkdir()
        (root / name).write_text("original")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "folders")
    _git(root, "sparse-checkout", "set", "--cone", "--sparse-index", "in")
    (root / "in" / "a.txt").write_text("user")
    assert await checkpoints.capture(root, CHAT, 0)
    assert _held(root) == {"file.txt", "in/a.txt", "out/b.txt"}
    (root / "in" / "a.txt").write_text("agent")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "in" / "a.txt").read_text() == "user"
    assert not (root / "out").exists()
    assert _git(root, "status", "--porcelain") == " M in/a.txt"


async def test_split_index_stays_usable(tmp_path: Path) -> None:
    """The scratch index does not delete the shared part of the user's split index.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    _git(root, "config", "core.splitIndex", "true")
    _git(root, "config", "splitIndex.sharedIndexExpire", "now")
    _git(root, "update-index", "--split-index")
    (root / "new.txt").write_text("new")
    assert await checkpoints.capture(root, CHAT, 0)
    assert _held(root) == {"file.txt", "new.txt"}
    assert _git(root, "ls-files") == "file.txt"


async def test_capture_during_a_merge_conflict(tmp_path: Path) -> None:
    """A conflict in the folder is saved as it is on the disk, and stays a conflict.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    _git(root, "checkout", "-qb", "other")
    (root / "file.txt").write_text("other\n")
    _git(root, "commit", "-qam", "other")
    _git(root, "checkout", "-q", "-")
    (root / "file.txt").write_text("mine\n")
    _git(root, "commit", "-qam", "mine")
    with pytest.raises(subprocess.CalledProcessError):
        _git(root, "merge", "other")
    text = (root / "file.txt").read_text()
    before = _state(root)
    assert await checkpoints.capture(root, CHAT, 0)
    assert _state(root) == before
    (root / "file.txt").write_text("agent\n")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "file.txt").read_text() == text


async def test_no_hook_or_monitor_runs(tmp_path: Path) -> None:
    """No hook, configured hook, file monitor or signing program of the user runs.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    log = tmp_path / "ran"
    script = tmp_path / "script.sh"
    script.write_text(f"#!/bin/sh\necho ran >> '{log}'\n")
    script.chmod(0o755)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("reference-transaction", "post-index-change", "post-checkout", "pre-commit", "post-commit"):
        (hooks / name).symlink_to(script)
    settings = {
        "core.hooksPath": str(hooks),
        "core.fsmonitor": str(script),
        "diff.external": str(script),
        "gpg.program": str(script),
        "commit.gpgSign": "true",
        "hook.my hook.x.event": "reference-transaction",
        "hook.my hook.x.command": str(script),
    }
    for name, value in settings.items():
        _git(root, "config", name, value)
    log.unlink(missing_ok=True)
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "file.txt").write_text("agent")
    assert await checkpoints.capture(root, CHAT, 1)
    assert await checkpoints.changed_paths(root, CHAT, 0, 1) == ["file.txt"]
    await checkpoints.copy(root, CHAT, "fork", 1)
    await checkpoints.restore(root, CHAT, 0)
    await checkpoints.delete(root, CHAT)
    assert not log.exists()


async def test_inherited_git_variables_do_not_redirect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that a Git hook started still works on the chat's folder.

    Args:
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    root, other = _repo(tmp_path / "repo"), _repo(tmp_path / "other")
    with monkeypatch.context() as patch:
        patch.setenv("GIT_DIR", str(other / ".git"))
        patch.setenv("GIT_WORK_TREE", str(other))
        patch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
        assert await checkpoints.capture(root, CHAT, 0)
    assert len(_refs(root)) == 1
    assert _refs(other) == []


async def test_failed_filter_saves_nothing(tmp_path: Path) -> None:
    """A required clean filter that rejects a file fails the capture and leaves no trace.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / ".gitattributes").write_text("file.txt filter=reject\n")
    _git(root, "config", "filter.reject.clean", "false")
    _git(root, "config", "filter.reject.required", "true")
    (root / "file.txt").write_text("edited\n")
    before = _state(root)
    with pytest.raises(CheckpointError, match="git add failed"):
        await checkpoints.capture(root, CHAT, 0)
    assert _state(root) == before
    assert _refs(root) == []
    assert not list((root / ".git" / "objects").glob("tmp_*"))


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="this user can read every file")
async def test_unreadable_files_stay(tmp_path: Path) -> None:
    """Files that nobody may read do not stop a capture, and a restore does not delete them.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / "secret.txt").write_text("secret")
    (root / "secret.txt").chmod(0)
    (root / "new.txt").write_text("new")
    assert await checkpoints.capture(root, CHAT, 0)
    assert _held(root) == {"file.txt", "new.txt"}
    (root / "new.txt").write_text("agent")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "new.txt").read_text() == "new"
    (root / "secret.txt").chmod(0o600)
    assert (root / "secret.txt").read_text() == "secret"


async def test_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the first checkpoint of a chat may add any amount of data; a refused one leaves no objects.

    Args:
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    root = _repo(tmp_path / "repo")
    monkeypatch.setattr(checkpoints, "MAX_NEW_BYTES", 5000)
    (root / "a.bin").write_bytes(os.urandom(9000))
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "file.txt").write_text("small")
    assert await checkpoints.capture(root, CHAT, 1)
    objects = _git(root, "count-objects")
    (root / "b.bin").write_bytes(os.urandom(9000))
    with pytest.raises(CheckpointError, match="new data"):
        await checkpoints.capture(root, CHAT, 2)
    assert not await checkpoints.has(root, CHAT, 2)
    assert _git(root, "count-objects") == objects


async def test_packed_objects_are_kept(tmp_path: Path) -> None:
    """A large file, which git writes as a pack, reaches the repository.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    _git(root, "config", "core.bigFileThreshold", "1k")
    data = os.urandom(5000)
    (root / "big.bin").write_bytes(data)
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "big.bin").unlink()
    _git(root, "fsck", "--strict")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "big.bin").read_bytes() == data


async def test_locked_index_and_missing_checkpoint_change_nothing(tmp_path: Path) -> None:
    """A restore that cannot start leaves the files and the staged changes.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    lock = root / ".git" / "index.lock"
    lock.touch()
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "new.txt").write_text("agent")
    before = _state(root)
    for paths in (None, ["new.txt"]):
        with pytest.raises(CheckpointError, match="locked"):
            await checkpoints.restore(root, CHAT, 0, paths)
    lock.unlink()
    for call in (checkpoints.restore(root, CHAT, 7), checkpoints.changed_paths(root, CHAT, 0, 7)):
        with pytest.raises(CheckpointError, match="no checkpoint for turn 7"):
            await call
    assert _state(root) == before


async def test_failed_restore_raises_and_can_run_again(tmp_path: Path) -> None:
    """A restore that stops in the middle says so, keeps every file, and works after the cause is gone.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    (root / ".gitattributes").write_text("*.x filter=f\n")
    (root / "a.x").write_text("a")
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "a.x").write_text("agent")
    (root / "new.txt").write_text("agent")
    head = _git(root, "rev-parse", "HEAD")
    refs = _refs(root)
    _git(root, "config", "filter.f.clean", "cat")
    _git(root, "config", "filter.f.smudge", "false")
    _git(root, "config", "filter.f.required", "true")
    with pytest.raises(CheckpointError, match="git restore failed"):
        await checkpoints.restore(root, CHAT, 0)
    assert (root / "new.txt").exists()
    # The same filter also stops the way back, so the snapshot stays until a restore works.
    assert len(_refs(root)) == len(refs) + 1
    assert _git(root, "rev-parse", "HEAD") == head
    _git(root, "config", "--unset", "filter.f.required")
    _git(root, "config", "--unset", "filter.f.smudge")
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "a.x").read_text() == "a"
    assert not (root / "new.txt").exists()
    assert _refs(root) == refs


async def test_failed_restore_puts_the_folder_back(tmp_path: Path) -> None:
    """A failed restore keeps the user's edits and staging, also the ones after an earlier failed restore.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    locked = root / "locked"
    locked.mkdir()
    assert await checkpoints.capture(root, CHAT, 0)
    (root / "file.txt").write_text("agent")
    _git(root, "add", "file.txt")
    (locked / "new.txt").write_text("agent")
    refs = _refs(root)
    for edit in ("one", "two"):
        (root / "mine.txt").write_text(edit)
        before = _state(root)
        locked.chmod(0o555)
        try:
            with pytest.raises(CheckpointError, match="Could not delete"):
                await checkpoints.restore(root, CHAT, 0)
        finally:
            locked.chmod(0o755)
        assert _state(root) == before
        assert _refs(root) == refs
    await checkpoints.restore(root, CHAT, 0)
    assert (root / "file.txt").read_text() == "original\n"
    assert not (root / "mine.txt").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the time when a file was made")
@pytest.mark.parametrize("rule", ["", ".gitignore", "added.txt"])
@pytest.mark.parametrize("staged", [True, False])
async def test_files_that_the_turn_stopped_ignoring_stay(tmp_path: Path, rule: str, staged: bool) -> None:
    """A new rule file of the turn neither exposes the user's ignored files nor hides the turn's own.

    Args:
        tmp_path: Pytest temporary folder.
        rule: What the turn's rule file also ignores.
        staged: Whether the turn staged its files.
    """
    root = _repo(tmp_path / "repo")
    app = root / "app"
    app.mkdir()
    (root / ".gitignore").write_text("*.local\n.gitignore\n" if rule == "added.txt" else "*.local\n")
    (app / "deleted.local").write_text("committed")
    _git(root, "add", "-Af")
    _git(root, "commit", "-qm", "rules")
    (app / "overrides.local").write_text("mine")
    _git(root, "rm", "-q", "app/deleted.local")
    assert await checkpoints.capture(root, CHAT, 0)
    await asyncio.sleep(2)
    app.mkdir(exist_ok=True)
    (app / ".gitignore").write_text(f"!.gitignore\n!*.local\n{rule}\n")
    (app / "added.txt").write_text("agent")
    (app / "deleted.local").write_text("agent")
    if staged:
        _git(root, "add", "-A")
    await checkpoints.restore(root, CHAT, 0)
    # Git does not list a rule file that ignores itself, so that one can stay.
    assert {path.name for path in app.iterdir()} - {".gitignore"} == {"overrides.local"}
    assert _git(root, "diff", "--cached", "--name-only") == ""


async def test_copy_and_delete(tmp_path: Path) -> None:
    """A fork gets the earlier turns, a rewind drops the later ones, and chats stay apart.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    for turn in (0, 1, 2, 10):
        (root / "file.txt").write_text(str(turn))
        assert await checkpoints.capture(root, CHAT, turn)
    for _ in range(2):
        await checkpoints.copy(root, CHAT, "fork", 2)
    await checkpoints.delete(root, CHAT, after_turn=1)
    assert [await checkpoints.has(root, CHAT, turn) for turn in (0, 1, 2, 10)] == [True, True, False, False]
    assert [await checkpoints.has(root, "fork", turn) for turn in (0, 1, 2, 10)] == [True, True, True, False]
    await checkpoints.delete(root, CHAT)
    await checkpoints.delete(root, CHAT)
    assert len(_refs(root)) == 3
    assert all("שלום" not in ref and ".." not in ref for ref in _refs(root))
    await checkpoints.restore(root, "fork", 1)
    assert (root / "file.txt").read_text() == "1"


async def test_linked_worktree(tmp_path: Path) -> None:
    """A chat in its own worktree has checkpoints that leave the main checkout alone.

    Args:
        tmp_path: Pytest temporary folder.
    """
    root = _repo(tmp_path / "repo")
    tree = tmp_path / "tree"
    _git(root, "worktree", "add", "-q", str(tree))
    before = _state(root)
    assert await checkpoints.capture(tree, CHAT, 0)
    (tree / "file.txt").write_text("agent")
    (tree / "new.txt").write_text("agent")
    await checkpoints.restore(tree, CHAT, 0)
    assert (tree / "file.txt").read_text() == "original\n"
    assert not (tree / "new.txt").exists()
    assert _state(root) == before
