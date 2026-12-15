"""Tests for the Mac's own git access: method detection, the saved choice, and the clone settings."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from ...connectors.github_repo import RepoFetchError
from .. import git_access

_SHA = "b" * 40


class _FakeRun:
    """Stand in for ``subprocess.run`` and answer each command from a table."""

    def __init__(self, answers: dict[str, subprocess.CompletedProcess[str] | Exception]) -> None:
        """Hold the answer for each program name.

        Args:
            answers: Program name (``gh``, ``git``, ``ssh``) to its result, or an error to raise.
        """
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Record one call and give the table's answer for its program.

        Args:
            argv: The command line.
            **kwargs: The ``subprocess.run`` options.

        Returns:
            The table's result.

        Raises:
            Exception: The table's error for the program.
        """
        self.calls.append({"argv": argv, **kwargs})
        answer = self.answers[Path(argv[0]).name]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _done(code: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    """Build a finished command result.

    Args:
        code: Exit code.
        stdout: Standard output.
        stderr: Standard error.

    Returns:
        The result.
    """
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_the_ssh_method_clones_over_ssh_and_never_prompts() -> None:
    """The ssh method uses the SSH remote, batch-mode ssh and no Skynet header."""
    remote, environment = git_access.remote_and_env("ssh", "acme/app")

    assert remote == "git@github.com:acme/app.git"
    assert "BatchMode=yes" in environment["GIT_SSH_COMMAND"]
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_COUNT" not in environment


def test_the_gh_method_sets_the_gh_helper_for_github_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gh method replaces the github.com credential helpers with ``gh auth git-credential``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")

    remote, environment = git_access.remote_and_env("gh", "acme/app")

    assert remote == "https://github.com/acme/app.git"
    assert environment["GIT_CONFIG_COUNT"] == "2"
    assert environment["GIT_CONFIG_KEY_0"] == environment["GIT_CONFIG_KEY_1"] == "credential.https://github.com.helper"
    # The empty entry clears the helpers from the user's git config for github.com first.
    assert environment["GIT_CONFIG_VALUE_0"] == ""
    assert environment["GIT_CONFIG_VALUE_1"] == "!/opt/homebrew/bin/gh auth git-credential"
    assert not any("extraheader" in value for value in environment.values())


def test_the_gh_method_without_gh_gives_the_login_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no ``gh`` on the Mac, the gh method stops with the advice.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: None)

    with pytest.raises(RepoFetchError, match="gh auth login"):
        git_access.remote_and_env("gh", "acme/app")


def test_the_credential_helper_method_keeps_the_users_git_config() -> None:
    """The credential_helper method adds no git config, so the Mac's own helper answers."""
    remote, environment = git_access.remote_and_env("credential_helper", "acme/app")

    assert remote == "https://github.com/acme/app.git"
    assert "GIT_CONFIG_COUNT" not in environment
    assert environment["GIT_TERMINAL_PROMPT"] == "0"


def test_the_choice_is_saved_cleared_and_ignored_when_unreadable(tmp_path: Path) -> None:
    """The saved method survives a reread, ``None`` clears it, and a bad file reads as no choice.

    Args:
        tmp_path: The local state folder.
    """
    assert git_access.saved_method(str(tmp_path)) is None
    git_access.save_method(str(tmp_path), "ssh")
    assert git_access.saved_method(str(tmp_path)) == "ssh"
    git_access.save_method(str(tmp_path), None)
    assert git_access.saved_method(str(tmp_path)) is None
    (tmp_path / git_access.GIT_ACCESS_FILE).write_text('{"method": "token"}', encoding="utf-8")
    assert git_access.saved_method(str(tmp_path)) is None
    (tmp_path / git_access.GIT_ACCESS_FILE).write_text("not json", encoding="utf-8")
    assert git_access.saved_method(str(tmp_path)) is None
    assert git_access.saved_method("") is None


def test_detection_reports_each_method_without_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each check runs with a time limit and no prompt, and reads the standard command's answer.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun(
        {
            "gh": _done(0),
            "git": _done(0, stdout="osxkeychain\n"),
            "ssh": _done(
                1, stderr="Hi alice! You've successfully authenticated, but GitHub does not provide shell access."
            ),
        }
    )
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.available_methods() == {"gh": True, "credential_helper": True, "ssh": True}
    assert all(call["timeout"] for call in fake.calls)
    assert all(call["env"]["GIT_TERMINAL_PROMPT"] == "0" for call in fake.calls)
    ssh_call = next(call for call in fake.calls if call["argv"][0] == "ssh")
    assert "BatchMode=yes" in ssh_call["argv"]
    assert all(call.get("stdin") == subprocess.DEVNULL for call in fake.calls)


def test_detection_reports_missing_and_stuck_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out gh, no helper and a stuck ssh all read as not available.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun(
        {
            "gh": _done(1, stderr="You are not logged into any GitHub hosts."),
            "git": _done(1),
            "ssh": subprocess.TimeoutExpired("ssh", 10),
        }
    )
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.available_methods() == {"gh": False, "credential_helper": False, "ssh": False}


def test_detection_without_gh_skips_the_gh_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no gh binary, the gh method is not available and gh never runs.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(0, stdout="osxkeychain\n"), "ssh": FileNotFoundError("ssh")})
    monkeypatch.setattr(git_access, "_gh_path", lambda: None)
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.available_methods() == {"gh": False, "credential_helper": True, "ssh": False}


def test_resolve_commit_reads_the_branch_with_ls_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit lookup runs ``git ls-remote`` on the method's remote, with its environment.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(0, stdout=f"{_SHA}\trefs/heads/main\n")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.resolve_commit("ssh", "acme/app", "main") == _SHA
    assert fake.calls[0]["argv"] == ["git", "ls-remote", "git@github.com:acme/app.git", "refs/heads/main"]
    assert "BatchMode=yes" in fake.calls[0]["env"]["GIT_SSH_COMMAND"]

    fake.answers["git"] = _done(0, stdout=f"{_SHA}\tHEAD\n")
    assert git_access.resolve_commit("ssh", "acme/app", None) == _SHA
    assert fake.calls[1]["argv"][-1] == "HEAD"


def test_resolve_commit_failures_give_the_login_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused lookup and a missing branch both stop with a clear message.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(128, stderr="git@github.com: Permission denied (publickey).")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    with pytest.raises(RepoFetchError) as refused:
        git_access.resolve_commit("ssh", "acme/app", "main")
    assert "Permission denied (publickey)" in str(refused.value)
    assert "gh auth login" in str(refused.value)

    fake.answers["git"] = _done(0, stdout="")
    with pytest.raises(RepoFetchError, match="has no branch 'gone'"):
        git_access.resolve_commit("ssh", "acme/app", "gone")


def test_access_error_names_the_method_and_the_advice() -> None:
    """A failed clone keeps git's reason and adds the method and the advice."""
    error = git_access.access_error(RepoFetchError("git fetch failed: Repository not found."), "credential_helper")

    message = str(error)
    assert message.startswith("git fetch failed: Repository not found.")
    assert "git credential helper" in message
    assert "gh auth login" in message
