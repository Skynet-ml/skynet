"""Tests for the setup chat's repository checkout choice in the generalist agent (SKY-945)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, cast

import dspy
import pytest

from core.config import settings
from core.service_gateway.agents import generalist as generalist_module
from core.service_gateway.agents import pi_react, repo_browser, workspace_tools
from core.service_gateway.agents.attachment_sandbox import REPO_CHECKOUT_PROMPT
from core.service_gateway.agents.feedback import FeedbackTarget
from core.service_gateway.agents.generalist import ApprovalRegistry, WizardState, _repo_checkout
from core.service_gateway.agents.local_command_runner import SessionTable
from core.service_gateway.agents.subagents import get_subagent_stops

from .test_pi_react import _simulated_pi
from .test_workspace_tools import _FakeSession, _mcp_tool, _ScriptedLM


@pytest.fixture(autouse=True)
def _offline_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run turns on the in-process Pi stand-in and resolve every ref with no host call.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    monkeypatch.setattr(workspace_tools.repo_hosts, "resolve_commit", lambda *_args: "a" * 40)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"repository": "acme/shop", "repo_branch": "dev"}, ("acme/shop", "dev")),
        ({"repository": " acme/shop "}, ("acme/shop", "")),
        (
            {"repository": "acme/shop", "repo_branch": "dev", "workspace_base": "c0ffee", "ascent_toml": "x"},
            ("acme/shop", "c0ffee"),
        ),
        (
            {"repository": "acme/shop", "repo_branch": "dev", "workspace_files": {"a.py": "x"}, "workspace_base": "b"},
            ("acme/shop", "b"),
        ),
        (
            {"repository": "acme/shop", "repo_branch": "dev", "workspace_base": "c0ffee"},
            ("acme/shop", "dev"),
        ),
        ({"repository": "acme/shop", "repo_provider": "github"}, ("acme/shop", "")),
        ({"repository": "acme/shop", "repo_provider": "gitlab"}, None),
        ({"repository": "acme/shop", "repo_provider": "local"}, None),
        ({"repository": ""}, None),
        ({}, None),
    ],
)
def test_the_checkout_follows_the_read_tools_ref(state: dict[str, Any], expected: tuple[str, str] | None) -> None:
    """Check the ref choice: the branch, or the draft base while drafts exist, and only for GitHub."""
    assert _repo_checkout(state) == expected


class _Runner:
    """A command runner that records the checkout it gets and runs no command."""

    def __init__(self) -> None:
        """Start with no checkout calls."""
        self.repos: list[tuple[str | None, Any]] = []

    def set_repo(self, key: str | None, fetch: Any) -> None:
        """Record the chosen checkout.

        Args:
            key: The checkout's key, or None for no checkout.
            fetch: The archive download.
        """
        self.repos.append((key, fetch))

    def exec_command(self, *_args: Any) -> str:
        """Answer every command.

        Returns:
            A fixed output.
        """
        return "ok"

    def write_stdin(self, *_args: Any) -> str:
        """Answer every input.

        Returns:
            A fixed output.
        """
        return "ok"


async def _drive(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> _ScriptedLM:
    """Run one setup turn that only replies.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        state: The wizard state.

    Returns:
        The LM, with its recorded requests.
    """

    @asynccontextmanager
    async def fake_session(mcp_url: str, *, auth_header: str | None = None) -> AsyncIterator[_FakeSession]:
        """Yield the fake session in place of a Streamable-HTTP client.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _FakeSession(["update_wizard_state"])

    monkeypatch.setattr(generalist_module, "_mcp_session", fake_session)
    monkeypatch.setattr(dspy.Tool, "from_mcp_tool", staticmethod(_mcp_tool))
    lm = _ScriptedLM([("submit", {"assistant_message": "I looked. Which test counts?"})])
    reply = await generalist_module._drive_generalist_agent(
        mcp_url="http://unused/mcp/",
        wizard_state=WizardState(**state),
        chat_history=[],
        user_message="Look at the repository.",
        trust_mode="auto",
        registry=ApprovalRegistry(),
        emit=lambda _event: None,
        lm=lm,
        reply_language="English",
        feedback_target=FeedbackTarget(cast(Any, None), "alice", "chat-1", None),
        github_token=lambda: "gh-token",
    )
    assert reply == "I looked. Which test counts?"
    return lm


def _system(lm: _ScriptedLM) -> str:
    """Return the first request's system prompt.

    Args:
        lm: The LM that ran the turn.

    Returns:
        The system message text.
    """
    return next(m["content"] for m in lm.requests[0]["messages"] if m["role"] == "system")


_METRIC = {"wizard_screen": "metric", "job_name": "Faster tests", "task_objective": "Make tests faster"}


@pytest.mark.asyncio
async def test_a_github_repository_gives_the_chat_its_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a repository chat gets the checkout at the branch's commit, and a moved branch gets a new key."""
    runner = _Runner()
    opened: list[tuple[Any, ...]] = []
    fetches: list[tuple[Any, ...]] = []

    def chat_runner(*args: Any) -> _Runner:
        """Record the runner request and give the fake runner.

        Returns:
            The fake runner.
        """
        opened.append(args)
        return runner

    def checkout_fetcher(token: Callable[[], str | None], repository: str, ref: str) -> str:
        """Record the download that the runner gets.

        Args:
            token: The GitHub token source.
            repository: The repository.
            ref: The ref.

        Returns:
            A stand-in for the download.
        """
        fetches.append((token(), repository, ref))
        return "fetch"

    monkeypatch.setattr(generalist_module, "chat_runner", chat_runner)
    monkeypatch.setattr(generalist_module, "checkout_fetcher", checkout_fetcher)
    monkeypatch.setattr(generalist_module, "held_chat_runner", lambda _cid: pytest.fail("held runner asked"))
    heads = iter(["1" * 40, "1" * 40, "2" * 40])
    asked: list[tuple[Any, ...]] = []

    def resolve_commit(*args: Any) -> str:
        """Record the pin and give the branch's commit for this turn.

        Returns:
            The branch's commit; it moves before the third turn.
        """
        asked.append(args)
        return next(heads)

    monkeypatch.setattr(workspace_tools.repo_hosts, "resolve_commit", resolve_commit)
    state = {**_METRIC, "repository": "acme/shop", "repo_branch": "dev"}

    lms = [await _drive(monkeypatch, state) for _ in range(3)]

    assert opened == [(None, "alice", "chat-1")] * 3
    assert asked == [("github", "gh-token", "acme/shop", "dev")] * 3
    assert [key for key, _fetch in runner.repos] == [f"acme/shop@{'1' * 40}"] * 2 + [f"acme/shop@{'2' * 40}"]
    assert fetches == [("gh-token", "acme/shop", "1" * 40)] * 2 + [("gh-token", "acme/shop", "2" * 40)]
    assert "exec_command" in [t["function"]["name"] for t in lms[0].requests[0]["tools"]]
    assert REPO_CHECKOUT_PROMPT in _system(lms[0])


def test_a_commit_ref_is_not_pinned_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a commit ref is its own pin, and that a failed pin keeps the ref so the download reports it."""
    monkeypatch.setattr(workspace_tools.repo_hosts, "resolve_commit", lambda *_args: pytest.fail("pinned"))
    assert repo_browser.checkout_commit(lambda: "t", "acme/shop", "c" * 40) == "c" * 40

    def refuse(*_args: Any) -> str:
        """Fail like a host error.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("down")

    monkeypatch.setattr(workspace_tools.repo_hosts, "resolve_commit", refuse)
    assert repo_browser.checkout_commit(None, "acme/shop", "dev") == "dev"


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"repository": "acme/shop", "repo_provider": "gitlab"}])
async def test_no_github_repository_removes_an_old_checkout(monkeypatch: pytest.MonkeyPatch, extra: dict) -> None:
    """Check that a chat with no GitHub repository clears the held runner's checkout and gets no prompt for it."""
    runner = _Runner()
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: pytest.fail("runner made"))
    monkeypatch.setattr(generalist_module, "held_chat_runner", lambda cid: runner if cid == "chat-1" else None)

    lm = await _drive(monkeypatch, {**_METRIC, **extra})

    assert runner.repos == [(None, None)]
    assert REPO_CHECKOUT_PROMPT not in _system(lm)
    assert "exec_command" not in [t["function"]["name"] for t in lm.requests[0]["tools"]]


@pytest.mark.asyncio
async def test_no_repository_and_no_runner_makes_no_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a chat with no repository and no open runner does not make one."""
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: pytest.fail("runner made"))
    monkeypatch.setattr(generalist_module, "held_chat_runner", lambda _cid: None)

    lm = await _drive(monkeypatch, _METRIC)

    assert REPO_CHECKOUT_PROMPT not in _system(lm)


@pytest.mark.asyncio
async def test_a_web_turn_lets_its_commands_take_a_stop_from_another_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a web turn binds its command table to the stops that other workers stored for its owner."""
    table = SessionTable()
    asked: list[tuple[str, str]] = []

    def take(call_id: str, owner: str) -> bool:
        """Record the look-up.

        Args:
            call_id: The call that started the command.
            owner: The turn's owner.

        Returns:
            True, as for a stored stop.
        """
        asked.append((call_id, owner))
        return True

    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(get_subagent_stops(), "see_stored_stop", take)
    monkeypatch.setattr(get_subagent_stops(), "take_stored_stop", take)
    monkeypatch.setattr(generalist_module, "command_tables", lambda _cid: [table])
    monkeypatch.setattr(generalist_module, "held_chat_runner", lambda _cid: None)

    await _drive(monkeypatch, _METRIC)

    assert table.stop_asked is not None
    assert table.stop_taken is not None
    assert table.stop_asked("call-1") is True
    assert table.stop_taken("call-1") is True
    assert asked == [("call-1", "alice")] * 2
