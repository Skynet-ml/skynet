"""Tests for the Mac's own git access: method detection, the saved choice, and the clone settings."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ...connectors.github_publish import HardeningSummary
from ...connectors.github_repo import RepoFetchError
from .. import git_access

_SHA = "b" * 40
# The real sign-in checks; the backend conftest replaces them in every test.
_REAL_CHECKS = {
    "available_methods": git_access.available_methods,
    "gh_signed_in": git_access.gh_signed_in,
    "ssh_signed_in": git_access.ssh_signed_in,
}


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own git config out of the real git commands; a test may set its own.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def real_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore the real sign-in checks for a test that fakes ``subprocess.run`` under them.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    for name, check in _REAL_CHECKS.items():
        monkeypatch.setattr(git_access, name, check)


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
    assert not any("credential" in value for value in environment.values())


@pytest.mark.parametrize("method", ["gh", "credential_helper", "ssh"])
def test_every_method_turns_off_the_askpass_programs(
    method: git_access.GitMethod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GIT_TERMINAL_PROMPT=0`` does not stop an askpass program or the Git Credential Manager window.

    So both askpass settings are empty and ``GCM_INTERACTIVE`` is ``never``.

    Args:
        method: The git access method.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")

    _, environment = git_access.remote_and_env(method, "acme/app")

    assert environment["GIT_ASKPASS"] == ""
    assert environment["SSH_ASKPASS"] == ""
    assert environment["GCM_INTERACTIVE"] == "never"


def test_the_gh_method_sets_the_gh_helper_for_github_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gh method replaces the github.com credential helpers with ``gh auth git-credential``.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")

    remote, environment = git_access.remote_and_env("gh", "acme/app")

    assert remote == "https://github.com/acme/app.git"
    assert environment["GIT_CONFIG_COUNT"] == str(len([k for k in environment if k.startswith("GIT_CONFIG_KEY_")]))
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
    assert not any("credential" in value for value in environment.values())
    assert environment["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("ssh", "ssh://git@github.com/acme/app.git"),
        ("gh", "https://github.com/acme/app.git/info/lfs"),
        ("credential_helper", "https://github.com/acme/app.git/info/lfs"),
    ],
)
def test_every_method_pins_lfs_to_the_runs_own_repository(method: git_access.GitMethod, expected: str) -> None:
    """The LFS endpoint uses the method's own transport and names only the run's repository on github.com.

    Args:
        method: The git access method.
        expected: The pinned LFS endpoint.
    """
    assert git_access.lfs_url(method, "acme/app") == expected


@pytest.mark.parametrize("method", ["gh", "credential_helper", "ssh"])
def test_the_host_environment_turns_off_hooks_and_pins_lfs_and_the_push_url(
    method: git_access.GitMethod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push or checkout on the Mac runs no user hook, uses only the run's LFS endpoint and pushes to the remote.

    Args:
        method: The git access method.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    remote, environment = git_access.host_remote_and_env(method, "acme/app")

    def configured(key: str) -> str:
        """Read one git config value with the host environment.

        Args:
            key: The config key.

        Returns:
            The value git uses.
        """
        found = subprocess.run(
            ["git", "config", "--get", key],
            env={**os.environ, **environment},
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return found.stdout.strip()

    assert remote == git_access.remote_and_env(method, "acme/app")[0]
    assert configured("core.hooksPath") == os.devnull
    assert configured("lfs.url") == git_access.lfs_url(method, "acme/app")
    assert configured("lfs.pushurl") == git_access.lfs_url(method, "acme/app")
    assert configured("remote.origin.pushurl") == remote


@pytest.mark.parametrize(
    ("method", "blocked", "url"),
    [
        ("gh", "ssh", "ssh://git@127.0.0.1:1/acme/lib.git"),
        ("credential_helper", "ssh", "git@127.0.0.1:acme/lib.git"),
        ("ssh", "https", "https://127.0.0.1:1/acme/lib.git"),
    ],
)
def test_git_uses_only_the_picked_methods_transport(
    method: git_access.GitMethod, blocked: str, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A submodule URL on the other transport fails, so it never reaches the SSH key or the HTTPS helper.

    Args:
        method: The git access method.
        blocked: The transport git must refuse.
        url: A URL on that transport.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    _, environment = git_access.remote_and_env(method, "acme/app")

    result = subprocess.run(
        ["git", "ls-remote", url],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode != 0
    assert f"transport '{blocked}' not allowed" in result.stderr


@pytest.mark.parametrize(
    ("method", "url", "expected"),
    [
        ("ssh", "https://github.com/acme/lib.git", "git@github.com:acme/lib.git"),
        ("gh", "git@github.com:acme/lib.git", "https://github.com/acme/lib.git"),
        ("credential_helper", "git@github.com:acme/lib.git", "https://github.com/acme/lib.git"),
        ("credential_helper", "ssh://git@github.com/acme/lib.git", "https://github.com/acme/lib.git"),
        ("ssh", "ssh://git@github.com/acme/lib.git", "ssh://git@github.com/acme/lib.git"),
        ("ssh", "https://gitlab.com/acme/lib.git", "https://gitlab.com/acme/lib.git"),
    ],
)
def test_a_github_url_on_the_other_transport_uses_the_picked_one(
    method: git_access.GitMethod, url: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git rewrites a github.com submodule URL to the picked transport, and leaves other hosts alone.

    Args:
        method: The git access method.
        url: The submodule URL.
        expected: The URL git uses.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    _, environment = git_access.remote_and_env(method, "acme/app")

    result = subprocess.run(
        ["git", "ls-remote", "--get-url", url],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )

    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    ("method", "rule", "pick"),
    [
        ("gh", '[url "git@github.com:"]\n\tinsteadOf = https://github.com/\n', "the SSH key"),
        ("credential_helper", '[url "ssh://git@github.com/"]\n\tinsteadOf = https://github.com/\n', "the SSH key"),
        ("credential_helper", '[url "github:"]\n\tinsteadOf = https://github.com/\n', "the SSH key"),
        (
            "ssh",
            '[url "https://someone:not-a-real-secret@github.com/"]\n\tinsteadOf = git@github.com:\n',
            "the GitHub CLI (gh) login",
        ),
        ("ssh", '[url "https://github.com/"]\n\tinsteadOf = git@github.com:\n', "the GitHub CLI (gh) login"),
    ],
)
def test_a_user_rule_that_moves_the_remote_to_the_other_transport_says_to_pick_another_method(
    method: git_access.GitMethod, rule: str, pick: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A global insteadOf rule that sends the run's remote to the other transport stops with clear advice.

    Args:
        method: The git access method.
        rule: The user's global git config.
        pick: The method the error tells the user to pick.
        tmp_path: The isolated home folder.
        monkeypatch: Pytest monkeypatch.
    """
    (tmp_path / ".gitconfig").write_text(rule, encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")

    with pytest.raises(RepoFetchError, match="insteadOf") as caught:
        git_access.remote_and_env(method, "acme/app")

    assert pick in str(caught.value)
    assert git_access.NO_ACCESS_ADVICE not in str(caught.value)
    # A rewritten URL may carry a password or token, so the message never shows it.
    assert "github.com/acme" not in str(caught.value)
    assert "not-a-real-secret" not in str(caught.value)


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
    assert sorted(path.name for path in tmp_path.iterdir()) == [git_access.GIT_ACCESS_FILE]


def test_a_failed_save_leaves_no_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A save that fails before the rename removes its temporary file and keeps the old choice.

    Args:
        tmp_path: The local state folder.
        monkeypatch: Pytest monkeypatch.
    """
    git_access.save_method(str(tmp_path), "ssh")

    def fail(self: Path, target: Path) -> Path:
        """Fail the rename the way a full disk would.

        Args:
            self: The temporary file.
            target: The saved file.

        Raises:
            OSError: Always.
        """
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "replace", fail)

    with pytest.raises(OSError):
        git_access.save_method(str(tmp_path), "gh")

    assert sorted(path.name for path in tmp_path.iterdir()) == [git_access.GIT_ACCESS_FILE]
    assert git_access.saved_method(str(tmp_path)) == "ssh"


@pytest.mark.usefixtures("real_checks")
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
    assert all(call["env"]["GIT_ASKPASS"] == call["env"]["SSH_ASKPASS"] == "" for call in fake.calls)
    assert all(call["env"]["GCM_INTERACTIVE"] == "never" for call in fake.calls)
    ssh_call = next(call for call in fake.calls if call["argv"][0] == "ssh")
    assert "BatchMode=yes" in ssh_call["argv"]
    assert all(call.get("stdin") == subprocess.DEVNULL for call in fake.calls)


@pytest.mark.usefixtures("real_checks")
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


@pytest.mark.usefixtures("real_checks")
def test_detection_without_gh_skips_the_gh_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no gh binary, the gh method is not available and gh never runs.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(0, stdout="osxkeychain\n"), "ssh": FileNotFoundError("ssh")})
    monkeypatch.setattr(git_access, "_gh_path", lambda: None)
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.available_methods() == {"gh": False, "credential_helper": True, "ssh": False}


@pytest.mark.usefixtures("real_checks")
def test_detection_runs_the_checks_at_the_same_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The three checks run in parallel, so the slowest check, not their sum, sets the wait.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    started = threading.Barrier(3, timeout=5)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Wait until all three checks have started, then succeed.

        Args:
            argv: The command line.
            **kwargs: The ``subprocess.run`` options.

        Returns:
            A result that every check reads as a success.
        """
        started.wait()
        return _done(0, stdout="osxkeychain\nsuccessfully authenticated")

    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", run)

    assert list(git_access.available_methods().items()) == [("gh", True), ("credential_helper", True), ("ssh", True)]


def test_resolve_commit_reads_the_branch_with_ls_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit lookup runs ``git ls-remote`` on the method's remote, with its environment.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(0, stdout=f"{_SHA}\trefs/heads/main\n")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.resolve_commit("ssh", "acme/app", "main") == _SHA
    # The first call is the transport check; the lookup comes after it.
    assert fake.calls[0]["argv"] == ["git", "ls-remote", "--get-url", "git@github.com:acme/app.git"]
    assert fake.calls[1]["argv"] == ["git", "ls-remote", "git@github.com:acme/app.git", "refs/heads/main"]
    assert "BatchMode=yes" in fake.calls[1]["env"]["GIT_SSH_COMMAND"]

    fake.answers["git"] = _done(0, stdout=f"{_SHA}\tHEAD\n")
    assert git_access.resolve_commit("ssh", "acme/app", None) == _SHA
    assert fake.calls[3]["argv"][-1] == "HEAD"


def test_resolve_commit_takes_only_the_exact_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """``git ls-remote`` also lists refs that only end with the asked ref; only the exact ref counts.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    other = "d" * 40
    fake = _FakeRun({"git": _done(0, stdout=f"{other}\trefs/heads/x/refs/heads/main\n{_SHA}\trefs/heads/main\n")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.resolve_commit("ssh", "acme/app", "main") == _SHA

    fake.answers["git"] = _done(0, stdout=f"{other}\trefs/remotes/origin/HEAD\n{_SHA}\tHEAD\n")
    assert git_access.resolve_commit("ssh", "acme/app", None) == _SHA

    fake.answers["git"] = _done(0, stdout=f"{other}\trefs/heads/x/refs/heads/main\n")
    with pytest.raises(RepoFetchError, match="has no branch 'main'"):
        git_access.resolve_commit("ssh", "acme/app", "main")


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

    with pytest.raises(RepoFetchError, match=r"^acme/app has no default branch \(the repository may be empty\)\.$"):
        git_access.resolve_commit("ssh", "acme/app", None)


def test_access_error_names_the_method_and_the_advice() -> None:
    """A failed clone keeps git's reason and adds the method and the advice."""
    error = git_access.access_error(RepoFetchError("git fetch failed: Repository not found."), "credential_helper")

    message = str(error)
    assert message.startswith("git fetch failed: Repository not found.")
    assert "git credential helper" in message
    assert "gh auth login" in message


def test_list_branches_reads_the_heads_and_the_default_with_ls_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The branch list comes from one ``git ls-remote --symref`` on the method's remote.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    listing = (
        f"ref: refs/heads/main\tHEAD\n{_SHA}\tHEAD\n{_SHA}\trefs/heads/feature/x\n"
        f"{_SHA}\trefs/heads/main\n{_SHA}\trefs/remotes/origin/HEAD\n"
    )
    fake = _FakeRun({"git": _done(0, stdout=listing)})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.list_branches("ssh", "acme/app") == {"default_branch": "main", "branches": ["feature/x", "main"]}
    assert fake.calls[-1]["argv"] == [
        "git",
        "ls-remote",
        "--symref",
        "git@github.com:acme/app.git",
        "HEAD",
        "refs/heads/*",
    ]
    assert fake.calls[-1]["stdin"] == subprocess.DEVNULL
    assert "BatchMode=yes" in fake.calls[-1]["env"]["GIT_SSH_COMMAND"]


def test_list_branches_keeps_the_default_when_the_cap_cuts_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A long list stops at the hosted picker's cap and still offers the default branch.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "BRANCH_LIMIT", 2)
    heads = "".join(f"{_SHA}\trefs/heads/{name}\n" for name in ("a", "b", "c", "zz"))
    fake = _FakeRun({"git": _done(0, stdout=f"ref: refs/heads/zz\tHEAD\n{heads}")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.list_branches("ssh", "acme/app") == {"default_branch": "zz", "branches": ["zz", "a", "b"]}


def test_list_branches_failure_gives_the_login_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused branch lookup names the method and tells the user how to sign in.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(128, stderr="ERROR: Repository not found.")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    with pytest.raises(RepoFetchError) as refused:
        git_access.list_branches("ssh", "acme/app")
    assert "Repository not found" in str(refused.value)
    assert "gh auth login" in str(refused.value)


def test_list_repositories_with_gh_reads_the_users_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gh method lists the account's repositories with ``gh api`` and filters them by the search words.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    repos = [
        {"full_name": "acme/personal-website", "private": True, "description": None, "default_branch": "main"},
        {"full_name": "acme/api", "private": False, "description": "The website backend", "language": "Python"},
        {"full_name": "acme/tools", "description": "Scripts"},
    ]
    fake = _FakeRun({"gh": _done(0, stdout=json.dumps(repos))})
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    found = git_access.list_repositories("gh", "website")

    assert [repo["full_name"] for repo in found] == ["acme/personal-website", "acme/api"]
    assert found[0] == {
        "full_name": "acme/personal-website",
        "private": True,
        "description": None,
        "language": None,
        "default_branch": "main",
        "pushed_at": None,
    }
    argv = fake.calls[0]["argv"]
    assert argv[:3] == ["/opt/homebrew/bin/gh", "api", "--hostname"]
    assert "user/repos" in argv
    assert fake.calls[0]["env"]["GH_PROMPT_DISABLED"] == "1"
    assert fake.calls[0]["stdin"] == subprocess.DEVNULL


def test_list_repositories_with_gh_failure_gives_the_login_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gh that is missing or signed out stops with the sign-in advice.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: None)
    with pytest.raises(RepoFetchError, match="gh auth login"):
        git_access.list_repositories("gh", "")

    fake = _FakeRun({"gh": _done(4, stderr="To get started with GitHub CLI, please run:  gh auth login")})
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", fake)
    with pytest.raises(RepoFetchError) as refused:
        git_access.list_repositories("gh", "")
    assert "GitHub CLI (gh) login" in str(refused.value)


def test_list_repositories_without_gh_offers_only_a_typed_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """git cannot list an account, so the other methods offer an ``owner/name`` the Mac's git can read.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeRun({"git": _done(0, stdout=f"ref: refs/heads/trunk\tHEAD\n{_SHA}\tHEAD\n")})
    monkeypatch.setattr(git_access.subprocess, "run", fake)

    assert git_access.list_repositories("ssh", "") == []
    assert fake.calls == []
    assert git_access.list_repositories("ssh", " acme/app ") == [
        {
            "full_name": "acme/app",
            "private": None,
            "description": None,
            "language": None,
            "default_branch": "trunk",
            "pushed_at": None,
        }
    ]
    assert fake.calls[-1]["argv"] == ["git", "ls-remote", "--symref", "git@github.com:acme/app.git", "HEAD"]

    fake.answers["git"] = _done(128, stderr="ERROR: Repository not found.")
    assert git_access.list_repositories("ssh", "acme/gone") == []


class _FakeGh:
    """Stand in for ``subprocess.run`` and answer ``gh pr list`` and ``gh pr create`` in turn."""

    def __init__(self, listed: list[dict[str, Any]], creates: list[subprocess.CompletedProcess[str]]) -> None:
        """Hold the open pull requests and the answers to each create.

        Args:
            listed: What ``gh pr list`` prints, as JSON.
            creates: The answer to each ``gh pr create``, in order.
        """
        self.listed = listed
        self.creates = creates
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Record one call and answer it.

        Args:
            argv: The command line.
            **kwargs: The ``subprocess.run`` options.

        Returns:
            The answer.
        """
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
        self.calls.append(argv)
        if argv[1:3] == ["pr", "list"]:
            return _done(0, stdout=json.dumps(self.listed))
        assert argv[1:3] == ["pr", "create"]
        return self.creates.pop(0)


def _listed(number: int, *, cross: bool, owner: str) -> dict[str, Any]:
    """Build one open pull request as ``gh pr list`` prints it.

    Args:
        number: The pull request number.
        cross: Whether its branch is in another repository.
        owner: The owner of the branch's repository.

    Returns:
        The pull request.
    """
    return {
        "url": f"https://github.com/acme/app/pull/{number}",
        "number": number,
        "isDraft": False,
        "isCrossRepository": cross,
        "headRepositoryOwner": {"login": owner},
    }


def _open_pull(monkeypatch: pytest.MonkeyPatch, fake: _FakeGh, **fields: Any) -> Any:
    """Open a pull request with the gh method and a fake ``gh``.

    Args:
        monkeypatch: Pytest monkeypatch.
        fake: The fake ``gh``.
        **fields: Fields that replace the defaults.

    Returns:
        The change.
    """
    monkeypatch.setattr(git_access, "_gh_path", lambda: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(git_access.subprocess, "run", fake)
    arguments: dict[str, Any] = {"head": "skynet/x", "base_branch": "main", "title": "T", "body": "B"}
    return git_access.open_pull_request("acme/app", **{**arguments, **fields})


def test_open_pull_request_with_gh_opens_a_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no open pull request for the branch, ``gh pr create --draft`` opens one on github.com.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeGh([], [_done(0, stdout="https://github.com/acme/app/pull/7\n")])

    change = _open_pull(monkeypatch, fake)

    assert (change.url, change.number, change.branch, change.draft) == (
        "https://github.com/acme/app/pull/7",
        7,
        "skynet/x",
        True,
    )
    listing, create = fake.calls
    assert listing[listing.index("--repo") + 1] == "github.com/acme/app"
    assert listing[listing.index("--head") + 1] == "skynet/x"
    assert listing[listing.index("--base") + 1] == "main"
    assert create[create.index("--repo") + 1] == "github.com/acme/app"
    assert create[create.index("--base") + 1] == "main"
    assert create[create.index("--body") + 1] == "B"
    assert "--draft" in create


def test_open_pull_request_with_gh_returns_the_open_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """An open pull request for the same branch is returned, and none is opened.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeGh([_listed(3, cross=False, owner="Acme")], [])

    change = _open_pull(monkeypatch, fake, base_branch=None)

    assert (change.number, change.draft) == (3, False)
    assert len(fake.calls) == 1
    assert "--base" not in fake.calls[0]


def test_open_pull_request_with_gh_ignores_a_forks_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fork's open pull request with the same branch name is not the run's, so a new one opens.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeGh(
        [_listed(4, cross=True, owner="someone"), _listed(5, cross=False, owner="someone")],
        [_done(0, stdout="https://github.com/acme/app/pull/7\n")],
    )

    change = _open_pull(monkeypatch, fake)

    assert change.number == 7
    listing = fake.calls[0]
    assert {"isCrossRepository", "headRepositoryOwner"} <= set(listing[listing.index("--json") + 1].split(","))


def test_open_pull_request_with_gh_retries_without_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository that refuses drafts gets a regular pull request, with the hardening line in the body.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    refused = _done(1, stderr="pull request create failed: Draft pull requests are not supported in this repository.")
    fake = _FakeGh([], [refused, _done(0, stdout="https://github.com/acme/app/pull/8\n")])

    change = _open_pull(monkeypatch, fake, hardening=HardeningSummary(attacks=2, exploits_fixed=1))

    assert (change.number, change.draft) == (8, False)
    first, second = fake.calls[1:]
    assert "--draft" in first
    assert "--draft" not in second
    assert second[second.index("--body") + 1] == "B\n\nMetric survived 2 attacks, 1 exploit fixed"


def test_open_pull_request_with_gh_failure_gives_the_login_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another refusal is not retried and names the gh login.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    fake = _FakeGh([], [_done(1, stderr="HTTP 403: Resource not accessible")])

    with pytest.raises(RepoFetchError) as refused:
        _open_pull(monkeypatch, fake)

    assert len(fake.calls) == 2
    assert "gh auth login" in str(refused.value)


@pytest.fixture
def mac_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Make a local repository that stands in for GitHub, served over ``file://`` with no credential.

    Args:
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The commit and the second commit's branch name.
    """
    source = tmp_path / "source"
    source.mkdir()

    def git(*arguments: str) -> str:
        """Run git in the source repository.

        Args:
            *arguments: Arguments after ``git``.

        Returns:
            The output.
        """
        return subprocess.run(["git", "-C", str(source), *arguments], check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main")
    git("config", "uploadpack.allowFilter", "true")
    git("config", "uploadpack.allowAnySHA1InWant", "true")
    (source / "src").mkdir()
    (source / "src" / "app.py").write_text("print('hi')\n")
    (source / "src" / "a*b.txt").write_text("star\n")
    (source / "README.md").write_text("read me\n")
    (source / "link").symlink_to("src/app.py")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
    commit = git("rev-parse", "HEAD").strip()
    environment = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always"}
    monkeypatch.setattr(git_access, "remote_and_env", lambda method, repository: (source.as_uri(), environment))
    monkeypatch.setattr(git_access, "_COPIES", {})
    copies = tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(git_access, "_COPIES_ROOT", [copies])
    return commit, "main"


def test_method_for_is_only_the_mac_apps_github_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Return the saved method only in local mode and only for GitHub."""
    git_access.save_method(str(tmp_path), "ssh")
    monkeypatch.setattr(git_access.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(git_access.settings, "local_mode", False)
    assert git_access.method_for("github") is None
    monkeypatch.setattr(git_access.settings, "local_mode", True)
    assert git_access.method_for("github") == "ssh"
    assert git_access.method_for("gitlab") is None


@pytest.mark.parametrize(
    ("gh", "ssh", "method", "checks"),
    [
        (True, True, "gh", ["gh"]),
        (False, True, "ssh", ["gh", "ssh"]),
        (False, False, "credential_helper", ["gh", "ssh"]),
    ],
)
def test_a_mac_with_no_saved_git_method_uses_its_own_sign_in(
    gh: bool,
    ssh: bool,
    method: git_access.GitMethod,
    checks: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no saved method, the Mac uses its own gh login, else SSH, else plain git, as Claude Code does (SKY-1272).

    A passed check stops the search, so a gh login does not wait for the SSH check.

    Args:
        gh: Whether gh is signed in.
        ssh: Whether github.com accepts the SSH key.
        method: The method the Mac must use.
        checks: The checks that must run, in order.
        tmp_path: An empty local state folder.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(git_access.settings, "local_mode", True)
    monkeypatch.setattr(git_access.settings, "local_state_dir", str(tmp_path))
    ran: list[str] = []

    def check(name: str, result: bool) -> Callable[[], bool]:
        """Build a fake sign-in check that records its run.

        Args:
            name: The check's name.
            result: What the check finds.

        Returns:
            The fake check.
        """

        def run() -> bool:
            """Record the run and return the result.

            Returns:
                The fake result.
            """
            ran.append(name)
            return result

        return run

    monkeypatch.setattr(git_access, "gh_signed_in", check("gh", gh))
    monkeypatch.setattr(git_access, "ssh_signed_in", check("ssh", ssh))

    assert git_access.method_for("github") == method
    assert git_access.method_for("github") == method
    assert ran == checks
    assert git_access.method_for("gitlab") is None
    git_access.save_method(str(tmp_path), "ssh")
    assert git_access.method_for("github") == "ssh"
    monkeypatch.setattr(git_access.settings, "local_mode", False)
    assert git_access.method_for("github") is None


def test_tree_entries_lists_files_and_folders_without_file_content(mac_repo: tuple[str, str]) -> None:
    """List the tree from a blobless copy, and fetch it only once per commit."""
    commit, _ = mac_repo
    tree = git_access.tree_entries("ssh", "acme/app", commit)
    assert tree == {
        "entries": [
            {"path": "README.md", "type": "file"},
            {"path": "link", "type": "file"},
            {"path": "src", "type": "dir"},
            {"path": "src/a*b.txt", "type": "file"},
            {"path": "src/app.py", "type": "file"},
        ],
        "truncated": False,
    }
    folder = git_access._COPIES[("ssh", "acme/app")][0]
    missing = subprocess.run(
        ["git", "-C", str(folder), "rev-list", "--objects", "--missing=print", commit],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert missing.count("\n?") >= 3
    assert git_access.tree_entries("ssh", "acme/app", commit) == tree


def test_file_at_reads_a_file_and_flags_missing_links_folders_and_large_files(mac_repo: tuple[str, str]) -> None:
    """Read file bytes like the GitHub reader, and treat a link or a folder as missing."""
    commit, _ = mac_repo
    assert git_access.file_at("ssh", "acme/app", commit, "src/app.py", 100) == {
        "content": b"print('hi')\n",
        "size": 12,
        "missing": False,
        "too_large": False,
    }
    assert git_access.file_at("ssh", "acme/app", commit, "src/a*b.txt", 100)["content"] == b"star\n"
    for path in ("link", "src", "nope.py", "src/*.py"):
        assert git_access.file_at("ssh", "acme/app", commit, path, 100)["missing"], path
    assert git_access.file_at("ssh", "acme/app", commit, "src/app.py", 4) == {
        "content": None,
        "size": 12,
        "missing": False,
        "too_large": True,
    }


def test_read_text_file_cuts_at_the_limit_and_refuses_a_missing_file(mac_repo: tuple[str, str]) -> None:
    """Return text and the cut flag, and raise for a path that is not a file."""
    commit, _ = mac_repo
    assert git_access.read_text_file("ssh", "acme/app", commit, "README.md", 100) == ("read me\n", False)
    assert git_access.read_text_file("ssh", "acme/app", commit, "README.md", 4) == ("read", True)
    with pytest.raises(RepoFetchError, match="No file"):
        git_access.read_text_file("ssh", "acme/app", commit, "nope.py", 100)


def test_a_failed_fetch_gives_the_login_advice(mac_repo: tuple[str, str]) -> None:
    """Name the method and the sign-in advice when git cannot fetch the commit."""
    with pytest.raises(RepoFetchError, match=git_access.NO_ACCESS_ADVICE[:20]):
        git_access.tree_entries("ssh", "acme/app", "c" * 40)


def test_pin_keeps_a_commit_and_resolves_a_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a commit id as it is, and pin a branch with ``ls-remote``."""
    monkeypatch.setattr(git_access, "resolve_commit", lambda method, repository, branch: f"{branch}:{_SHA}")
    assert git_access.pin("ssh", "acme/app", _SHA) == _SHA
    assert git_access.pin("ssh", "acme/app", "dev") == f"dev:{_SHA}"
    assert git_access.pin("ssh", "acme/app", "") == f"None:{_SHA}"


def test_checkout_archive_packs_the_commit_under_repo(mac_repo: tuple[str, str]) -> None:
    """Pack the commit's files under ``repo/``, and refuse an archive above the limit."""
    commit, _ = mac_repo
    data = git_access.checkout_archive("ssh", "acme/app", commit, 10**6)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        assert "repo/src/app.py" in archive.getnames()
    with pytest.raises(git_access.RepoTooLargeError, match="larger than"):
        git_access.checkout_archive("ssh", "acme/app", commit, 10)


def test_file_content_and_archives_stream_and_stop_at_the_cap(
    mac_repo: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never take a whole blob or archive into memory: stream git's output and stop at the cap (SKY-1262)."""
    commit, _ = mac_repo
    whole = git_access._git_bytes

    def no_whole_reads(arguments: list[str], folder: Path, environment: dict[str, str]) -> bytes:
        """Fail on a command whose output is file content.

        Args:
            arguments: Arguments after ``git``.
            folder: The bare copy.
            environment: The git environment.

        Returns:
            The output of other commands.
        """
        assert arguments[:2] != ["cat-file", "blob"], arguments
        assert arguments[0] != "archive", arguments
        return whole(arguments, folder, environment)

    monkeypatch.setattr(git_access, "_git_bytes", no_whole_reads)
    assert git_access.file_at("ssh", "acme/app", commit, "src/app.py", 4)["size"] == 12
    assert git_access.file_at("ssh", "acme/app", commit, "src/app.py", 100)["content"] == b"print('hi')\n"
    assert git_access.read_text_file("ssh", "acme/app", commit, "README.md", 4) == ("read", True)
    with pytest.raises(git_access.RepoTooLargeError):
        git_access.checkout_archive("ssh", "acme/app", commit, 10)


def test_a_failed_file_download_gives_the_login_advice(mac_repo: tuple[str, str], tmp_path: Path) -> None:
    """Name the method and the sign-in advice when git's lazy file download fails (SKY-1262)."""
    commit, _ = mac_repo
    git_access.tree_entries("ssh", "acme/app", commit)
    (tmp_path / "source").rename(tmp_path / "gone")
    for read in (git_access.file_at, git_access.read_text_file):
        with pytest.raises(RepoFetchError, match="This Mac's git used the SSH key"):
            read("ssh", "acme/app", commit, "README.md", 100)


def test_access_error_adds_the_advice_once() -> None:
    """Keep one copy of the sign-in advice when a failure already has it (SKY-1262)."""
    once = git_access.access_error(RepoFetchError(f"gh is missing. {git_access.NO_ACCESS_ADVICE}"), "gh")
    assert str(once).count(git_access.NO_ACCESS_ADVICE) == 1
    twice = git_access.access_error(git_access.access_error(RepoFetchError("git failed."), "ssh"), "ssh")
    assert str(twice).count(git_access.NO_ACCESS_ADVICE) == 1


def test_one_repositorys_fetch_does_not_block_another_repository(
    mac_repo: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hold no shared lock during a network fetch, so a cached repository stays readable (SKY-1262)."""
    commit, _ = mac_repo
    git_access.tree_entries("ssh", "acme/app", commit)
    whole = git_access._git_bytes
    started, release = threading.Event(), threading.Event()

    def slow_fetch(arguments: list[str], folder: Path, environment: dict[str, str]) -> bytes:
        """Hold a fetch of the other repository until the test releases it.

        Args:
            arguments: Arguments after ``git``.
            folder: The bare copy.
            environment: The git environment.

        Returns:
            Git's output.
        """
        if arguments[0] == "fetch" and threading.current_thread().name == "slow":
            started.set()
            release.wait(10)
        return whole(arguments, folder, environment)

    monkeypatch.setattr(git_access, "_git_bytes", slow_fetch)
    slow = threading.Thread(target=git_access.tree_entries, args=("ssh", "acme/other", commit), name="slow")
    slow.start()
    try:
        assert started.wait(10)
        done: list[dict[str, Any]] = []
        reader = threading.Thread(target=lambda: done.append(git_access.tree_entries("ssh", "acme/app", commit)))
        reader.start()
        reader.join(5)
        assert done, "a cached repository waited for another repository's fetch"
    finally:
        release.set()
        slow.join(10)


def test_a_timeout_ends_git_and_the_programs_it_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop git's whole process group on a timeout, so a child that holds the output cannot hang the read (SKY-1262)."""
    monkeypatch.setattr(git_access, "_LOOKUP_TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    with pytest.raises(RepoFetchError, match="ran out of time"):
        git_access._git_capped(["-c", "alias.slow=!sleep 30", "slow"], tmp_path, {}, 100)
    assert time.monotonic() - started < 10


def test_a_failed_read_still_stops_and_reaps_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop and wait for git when reading its output fails (SKY-1262)."""
    real_popen = subprocess.Popen
    started: list[Any] = []

    class _BrokenOutput:
        """Output that fails on the first read."""

        def read(self, size: int) -> bytes:
            """Fail as a broken pipe does.

            Args:
                size: The bytes asked for.

            Raises:
                OSError: Always.
            """
            raise OSError("broken")

        def close(self) -> None:
            """Do nothing."""

    def popen(*args: Any, **kwargs: Any) -> Any:
        """Start git, and give the caller output that fails.

        Args:
            *args: Popen arguments.
            **kwargs: Popen keywords.

        Returns:
            The process.
        """
        process: Any = real_popen(*args, **kwargs)
        started.append(process)
        assert process.stdout is not None
        process.stdout.close()
        process.stdout = _BrokenOutput()
        return process

    monkeypatch.setattr(git_access.subprocess, "Popen", popen)
    with pytest.raises(OSError, match="broken"):
        git_access._git_capped(["-c", "alias.slow=!sleep 30", "slow"], tmp_path, {}, 100)
    assert started[0].returncode is not None


def test_a_failed_copy_setup_is_tried_again(mac_repo: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy whose setup failed is set up again on the next read, not kept broken (SKY-1262)."""
    commit, _ = mac_repo
    whole = git_access._git_bytes
    failures = ["remote"]

    def fail_once(arguments: list[str], folder: Path, environment: dict[str, str]) -> bytes:
        """Fail the first ``remote add``.

        Args:
            arguments: Arguments after ``git``.
            folder: The bare copy.
            environment: The git environment.

        Returns:
            Git's output.

        Raises:
            RepoFetchError: On the first ``remote add``.
        """
        if arguments[0] in failures:
            failures.remove(arguments[0])
            raise RepoFetchError("git remote failed: disk full")
        return whole(arguments, folder, environment)

    monkeypatch.setattr(git_access, "_git_bytes", fail_once)
    with pytest.raises(RepoFetchError, match="disk full"):
        git_access.tree_entries("ssh", "acme/app", commit)
    assert git_access.tree_entries("ssh", "acme/app", commit)["entries"]


def test_a_failed_copy_reset_is_a_fetch_error(mac_repo: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy folder that cannot be reset gives a RepoFetchError, which callers show, not a crash (SKY-1262)."""
    commit, _ = mac_repo

    def stuck(folder: Path, ignore_errors: bool = False) -> None:
        """Leave the folder in place, as a failed delete does.

        Args:
            folder: The folder.
            ignore_errors: Ignored.
        """

    monkeypatch.setattr(git_access.shutil, "rmtree", stuck)
    with pytest.raises(RepoFetchError, match="cannot prepare"):
        git_access.tree_entries("ssh", "acme/app", commit)
