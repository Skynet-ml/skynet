"""Tests of a subagent's own Git worktree."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ...config import settings
from ...local import worktrees
from ..agents.helper_worktrees import helper_worktree, make_helper_worktree, worktree_note


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a repository with one commit, and keep the worktrees under the test's folder.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Sets the state folder.

    Returns:
        The repository.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", tmp_path / "state")
    # The default folder is in the real home folder.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.txt").write_text("a", encoding="utf-8")
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "one"],
    ):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)
    return folder


def test_a_subagent_keeps_its_own_worktree(repo: Path, tmp_path: Path) -> None:
    """The worktree is apart from the chat's folder, a follow-up finds it, and a removed one comes back.

    Args:
        repo: The chat's folder.
        tmp_path: The test's folder.
    """
    kept = tmp_path / "helper"
    assert helper_worktree(repo, kept) is None
    made = make_helper_worktree(repo, kept)
    assert tmp_path in Path(made.path).parents
    (Path(made.path) / "a.txt").write_text("changed", encoding="utf-8")
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a"
    found = helper_worktree(repo, kept)
    assert found is not None
    assert (found.path, found.branch) == (made.path, made.branch)
    assert all(text in worktree_note(found) for text in (made.path, made.branch))
    shutil.rmtree(made.path)
    helper_worktree(repo, kept)
    assert (Path(made.path) / "a.txt").exists()


def test_a_broken_record_never_means_the_chats_folder(repo: Path, tmp_path: Path) -> None:
    """A subagent whose record cannot be read does not run in the chat's folder.

    Args:
        repo: The chat's folder.
        tmp_path: The test's folder.
    """
    (tmp_path / "worktree.json").write_text("{", encoding="utf-8")
    with pytest.raises(worktrees.WorktreeError):
        helper_worktree(repo, tmp_path)


def test_a_plain_folder_gets_no_worktree(tmp_path: Path) -> None:
    """A folder with no repository is refused.

    Args:
        tmp_path: The folder.
    """
    with pytest.raises(worktrees.WorktreeError):
        make_helper_worktree(tmp_path, tmp_path / "helper")
