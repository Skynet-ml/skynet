"""Tests for the reader of GitHub's API through the Mac's own ``gh`` login; no test runs the real program."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from ...api.errors import DomainError
from ...connectors.github_repo import RepoFetchError
from ...connectors.transport import no_answer
from .. import github_reader
from ..github_reader import GH_READER

URL = "https://api.github.com/repos/acme/shop/pulls"


def _answer(monkeypatch: pytest.MonkeyPatch, code: int = 0, stdout: str = "", stderr: str = "") -> list[list[str]]:
    """Replace ``gh``.

    Args:
        monkeypatch: Replaces the program.
        code: Its exit code.
        stdout: Its output.
        stderr: Its error output.

    Returns:
        The commands that ran, filled as they run.
    """
    commands: list[list[str]] = []

    def run(argv: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        """Record a command.

        Args:
            argv: The command.

        Returns:
            The answer.
        """
        commands.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    monkeypatch.setattr(github_reader, "_require_gh", lambda: "/fake/gh")
    monkeypatch.setattr(github_reader, "_run", run)
    return commands


def test_a_read_is_always_a_get(monkeypatch: pytest.MonkeyPatch) -> None:
    """``gh`` sends a POST for a call with a field, unless the method is named."""
    commands = _answer(monkeypatch, stdout='[{"id": 1}]')
    assert GH_READER.json(URL, {"per_page": 100, "page": 2}) == [{"id": 1}]
    head = ["/fake/gh", "api", "--hostname", "github.com", "--method", "GET", "repos/acme/shop/pulls"]
    assert commands == [[*head, "-f", "per_page=100", "-f", "page=2"]]


def test_a_file_comes_back_as_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A log is no JSON document."""
    _answer(monkeypatch, stdout="FAILED one\n")
    assert GH_READER.file(URL) == (b"FAILED one\n", False)


@pytest.mark.parametrize(
    ("code", "stderr", "passing"),
    [
        (1, "gh: Not Found (HTTP 404)", False),
        (4, "To get started with GitHub CLI, please run: gh auth login", False),
        (1, "gh: API rate limit exceeded for user (HTTP 403)", True),
        (1, "gh: Too many (HTTP 429)", True),
        (1, "gh: Server Error (HTTP 502)", True),
        (1, "error connecting to api.github.com", True),
    ],
)
def test_only_a_real_refusal_ends_a_watch(
    monkeypatch: pytest.MonkeyPatch, code: int, stderr: str, passing: bool
) -> None:
    """A limit, a server error and a dead network end by themselves."""
    _answer(monkeypatch, code, stderr=stderr)
    with pytest.raises(DomainError) as caught:
        GH_READER.json(URL, None)
    assert no_answer(caught.value) is passing


def test_a_missing_gh_is_a_refusal_and_a_slow_one_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user must install or sign in to ``gh``, but must do nothing about a slow answer."""
    _answer(monkeypatch)

    def slow(argv: list[str], timeout: float) -> Any:
        """Run out of time.

        Args:
            argv: The command.
            timeout: The limit.
        """
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(github_reader, "_run", slow)
    with pytest.raises(DomainError) as caught:
        GH_READER.json(URL, None)
    assert no_answer(caught.value)

    def missing() -> str:
        """Find no program."""
        raise RepoFetchError("gh is missing")

    monkeypatch.setattr(github_reader, "_require_gh", missing)
    with pytest.raises(DomainError) as caught:
        GH_READER.json(URL, None)
    assert not no_answer(caught.value)
