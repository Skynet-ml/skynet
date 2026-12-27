"""Tests for the repository workspace of the setup chat (SKY-945) and the plain web chat (SKY-1403)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any, cast

import dspy
import pytest

from core.api.errors import DomainError
from core.config import settings
from core.connectors.github_repo import RepoFetchError
from core.service_gateway.agents import chat_repo, pi_react, repo_browser, workspace_tools
from core.service_gateway.agents import generalist as generalist_module
from core.service_gateway.agents.attachment_sandbox import REPO_CHECKOUT_PROMPT, SandboxCommandRunner, command_tools
from core.service_gateway.agents.chat_environment import RepositoryConfig
from core.service_gateway.agents.chat_network_request import ALLOW_HOST_PROMPT, ALLOW_HOST_TOOL
from core.service_gateway.agents.chat_pull_requests import FollowedPull
from core.service_gateway.agents.chat_repo import (
    CHAT_REPO_PROMPT,
    PULL_REQUEST_PROMPT,
    PULL_REQUEST_TOOL,
    REPOSITORY_MCP_CALL,
    REPOSITORY_MCP_TOOLS,
    chat_repo_prompt,
)
from core.service_gateway.agents.chat_repo_publish import FOLLOW_UP_PUSH_TOOL
from core.service_gateway.agents.chat_workspace import RepoChoice
from core.service_gateway.agents.feedback import FeedbackTarget
from core.service_gateway.agents.generalist import ApprovalRegistry, WizardState, _repo_checkout
from core.service_gateway.agents.local_command_runner import SessionTable
from core.service_gateway.agents.skills import Skill
from core.service_gateway.agents.subagents import SubagentCatalog, SubagentRouting, get_subagent_stops
from core.service_gateway.agents.todo_tools import TODO_WRITE_TOOL
from core.service_gateway.agents.web_skills import WEB_SKILLS_PROMPT

from .chat_repo_rig import RepoChat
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
        # Whether each command got the variables of the chat's environment.
        self.variables: list[bool] = []

    def set_repo(self, key: str | None, fetch: Any) -> None:
        """Record the chosen checkout.

        Args:
            key: The checkout's key, or None for no checkout.
            fetch: The archive download.
        """
        self.repos.append((key, fetch))

    def exec_command(self, *_args: Any, variables: bool = True, **_options: Any) -> str:
        """Answer every command.

        Args:
            variables: Whether it gets the variables.

        Returns:
            A fixed output.
        """
        self.variables.append(variables)
        return "ok"

    def write_stdin(self, *_args: Any) -> str:
        """Answer every input.

        Returns:
            A fixed output.
        """
        return "ok"


class _PlainRunner(SandboxCommandRunner):
    """A plain chat's runner that records the selected repository and opens no box."""

    def __init__(self) -> None:
        """Start with no choices."""
        super().__init__("chat-1", lambda _skip: (set(), []))
        self.repos: list[tuple[str | None, Any]] = []
        self.choices: list[RepoChoice | None] = []
        # Whether each command got the variables of the chat's environment.
        self.variables: list[bool] = []

    def exec_command(self, *_args: Any, variables: bool = True, **_options: Any) -> str:
        """Record a command.

        Args:
            variables: Whether it gets the variables.

        Returns:
            A fixed output.
        """
        self.variables.append(variables)
        return "ok"

    def set_repo(self, key: str | None, fetch: Any) -> None:
        """Record a setup checkout.

        Args:
            key: The checkout's key.
            fetch: The archive download.
        """
        self.repos.append((key, fetch))

    def set_workspace(self, choice: RepoChoice | None, extras: Iterable[RepoChoice] = ()) -> None:
        """Record the selected repository.

        Args:
            choice: The selection.
            extras: The added repositories.
        """
        self.choices.append(choice)


async def _drive(
    monkeypatch: pytest.MonkeyPatch,
    state: dict[str, Any],
    *,
    stored: bool = True,
    follow_up: FollowedPull | None = None,
    calls: Iterable[tuple[str, dict[str, Any]]] = (),
    command_variables: bool = True,
    **options: Any,
) -> _ScriptedLM:
    """Run one turn that only replies.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        state: The wizard state.
        stored: False for a turn with no stored chat of its own, as a guest's.
        follow_up: The pull request whose events started the turn.
        calls: The tools that the model calls first.
        command_variables: Whether the turn's commands get the saved variables.
        **options: Other arguments of the turn.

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
    lm = _ScriptedLM([*calls, ("submit", {"assistant_message": "I looked. Which test counts?"})])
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
        feedback_target=FeedbackTarget(cast(Any, None), "alice", "chat-1", None) if stored else None,
        github_token=lambda: "gh-token",
        follow_up=follow_up,
        command_variables=command_variables,
        **options,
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


_PULL = FollowedPull(
    id="pull-1",
    username="alice",
    conversation_id="chat-1",
    repository="acme/shop",
    ref="dev",
    commit="a" * 40,
    number=1,
    branch="skynet/fix",
    head_sha="b" * 40,
    seen=frozenset(),
    options={},
)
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
    assert "exec_command" not in _tools(lm)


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


def _tools(lm: _ScriptedLM) -> list[str]:
    """Return the names of the first request's tools.

    Args:
        lm: The LM that ran the turn.

    Returns:
        The tool names.
    """
    return [t["function"]["name"] for t in lm.requests[0]["tools"]]


_PLAIN = {"repo_provider": "github", "repository": "acme/shop", "repo_branch": "dev"}


@pytest.fixture
def plain_runner(monkeypatch: pytest.MonkeyPatch) -> _PlainRunner:
    """Give the plain chat a recording runner.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The runner.
    """
    runner = _PlainRunner()
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(chat_repo, "chat_runner", lambda *_args: runner)
    monkeypatch.setattr(chat_repo, "held_chat_runner", lambda _cid: runner)
    # These turns have no database; test_repo_programs.py reads the switches from a real one.
    monkeypatch.setattr(chat_repo, "_added_repos", lambda *_args: [])
    monkeypatch.setattr(generalist_module, "repository_config_of_chat", lambda *_args: RepositoryConfig())

    @asynccontextmanager
    async def no_github_tools(_binary: str, _token: str | None) -> AsyncGenerator[list[Any]]:
        """Stand in for the GitHub MCP server, which a test must not start.

        Yields:
            No tools.
        """
        yield []

    monkeypatch.setattr(generalist_module, "github_repo_tools", no_github_tools)
    return runner


@pytest.mark.asyncio
async def test_a_follow_up_turn_has_the_sandbox_and_the_one_push_only(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """Other people wrote the text of this turn, so no tool of it reaches a setting, a connector or a new branch."""
    lm = await _drive(monkeypatch, _PLAIN, follow_up=_PULL)
    allowed = {"exec_command", "write_stdin", "stop_command", FOLLOW_UP_PUSH_TOOL, TODO_WRITE_TOOL, "submit"}
    assert {"exec_command", "write_stdin", FOLLOW_UP_PUSH_TOOL} <= set(_tools(lm)) <= allowed
    assert FOLLOW_UP_PUSH_TOOL in _system(lm)
    assert PULL_REQUEST_TOOL not in _system(lm)
    assert "gh-token" not in _system(lm)
    assert ALLOW_HOST_PROMPT not in _system(lm)


@pytest.mark.asyncio
@pytest.mark.parametrize("followed", [True, False])
async def test_a_follow_up_turn_gets_no_skill_and_no_variable_in_a_skills_box(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, followed: bool
) -> None:
    """The text of other people must not pick a skill, and the box for skill files is the chat's own box."""
    skill = Skill(name="deploy", description="Deploy the shop", path=PurePosixPath("/s/deploy/SKILL.md"), body="Go.")
    monkeypatch.setattr(generalist_module, "choose_chat_repo", lambda *_args: None)
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: plain_runner)
    monkeypatch.setattr(generalist_module, "has_skill_files", lambda *_args: True)
    monkeypatch.setattr(generalist_module, "chat_skills", lambda *_args: [skill])
    monkeypatch.setattr(generalist_module, "chat_skill_loader", lambda *_args: lambda picked: picked)
    lm = await _drive(
        monkeypatch,
        _PLAIN,
        follow_up=_PULL if followed else None,
        calls=[("exec_command", {"cmd": "env"})],
        command_variables=not followed,
    )
    assert plain_runner.variables == [not followed]
    assert ("Deploy the shop" in _system(lm)) is not followed
    assert (WEB_SKILLS_PROMPT in _system(lm)) is not followed


@pytest.mark.asyncio
async def test_a_turn_that_reads_a_quote_gets_no_variable_in_a_skills_box(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """The user's own turn keeps the skills, and its commands in their box get no saved variable."""
    skill = Skill(name="deploy", description="Deploy the shop", path=PurePosixPath("/s/deploy/SKILL.md"), body="Go.")
    monkeypatch.setattr(generalist_module, "choose_chat_repo", lambda *_args: None)
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: plain_runner)
    monkeypatch.setattr(generalist_module, "has_skill_files", lambda *_args: True)
    monkeypatch.setattr(generalist_module, "chat_skills", lambda *_args: [skill])
    monkeypatch.setattr(generalist_module, "chat_skill_loader", lambda *_args: lambda picked: picked)
    lm = await _drive(monkeypatch, _PLAIN, calls=[("exec_command", {"cmd": "env"})], command_variables=False)
    assert plain_runner.variables == [False]
    assert "Deploy the shop" in _system(lm)


@pytest.mark.asyncio
@pytest.mark.parametrize("variables", [True, False])
@pytest.mark.parametrize("state", [_PLAIN, {**_METRIC, "repository": "acme/shop"}], ids=["plain", "setup"])
async def test_the_commands_of_a_turn_get_variables_only_when_the_turn_allows_it(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, state: dict[str, Any], variables: bool
) -> None:
    """The turn makes its shell itself when the chat has no attached file."""
    setup_runner = _Runner()
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: setup_runner)
    await _drive(monkeypatch, state, calls=[("exec_command", {"cmd": "env"})], command_variables=variables)
    assert plain_runner.variables + setup_runner.variables == [variables]


@pytest.mark.asyncio
@pytest.mark.parametrize("variables", [True, False])
async def test_a_turn_passes_on_whether_its_commands_get_variables(
    monkeypatch: pytest.MonkeyPatch, variables: bool
) -> None:
    """The router decides it, so a lost value would give the variables to a turn that reads another person's text."""
    given: list[bool] = []

    async def drive(*, command_variables: bool, **_options: Any) -> str:
        """Keep the value that arrives.

        Args:
            command_variables: The value.
            **_options: The other arguments of the turn.

        Returns:
            The reply.
        """
        given.append(command_variables)
        return "ok"

    monkeypatch.setattr(generalist_module, "_drive_generalist_agent", drive)
    monkeypatch.setattr(generalist_module, "_build_generalist_lm", object)
    monkeypatch.setattr(generalist_module, "served_model_from", lambda _lm: None)
    async for _event in generalist_module.run_generalist_agent(
        wizard_state=WizardState(), chat_history=[], user_message="go", command_variables=variables
    ):
        pass
    assert given == [variables]


@pytest.mark.asyncio
async def test_a_subagent_has_the_same_shell_as_its_turn(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """A turn whose commands get no variable must not give them to its subagents."""
    given: list[Any] = []

    def subagent_tool(*, tools: list[Any], **_options: Any) -> dspy.Tool:
        """Keep the tools that a subagent would get.

        Args:
            tools: The tools.

        Returns:
            A stand-in for the tool.
        """
        given.extend(tools)
        return dspy.Tool(lambda: "", name="subagent")

    monkeypatch.setattr(generalist_module, "subagent_tool", subagent_tool)
    routing = SubagentRouting(SubagentCatalog(efforts={}, parent_model="m"), route=cast(Any, None))
    await _drive(monkeypatch, _PLAIN, subagents=routing, subagent_lm=lambda _model: None, command_variables=False)
    [shell] = [tool for tool in given if tool.name == "exec_command"]
    await shell.func._async_body(cmd="env")
    assert plain_runner.variables == [False]


@pytest.mark.asyncio
async def test_a_plain_web_chat_can_edit_its_repository(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """Check that the turn gets the shell, the copy at the branch's commit, the pull request tool and true notes."""
    lm = await _drive(monkeypatch, _PLAIN)
    [choice] = plain_runner.choices
    assert choice is not None
    assert (choice.repository, choice.ref, choice.state, choice.commit) == ("acme/shop", "dev", "ok", "a" * 40)
    assert plain_runner.repos == []
    assert {"exec_command", "write_stdin", PULL_REQUEST_TOOL, ALLOW_HOST_TOOL} <= set(_tools(lm))
    system = _system(lm)
    assert ALLOW_HOST_PROMPT in system
    assert CHAT_REPO_PROMPT in system
    assert PULL_REQUEST_PROMPT in system
    assert generalist_module._CHAT_REPO_CHANGES_SENTENCE in system
    assert generalist_module._NO_CHANGES_SENTENCE not in system
    assert REPO_CHECKOUT_PROMPT not in system


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config",
    [
        RepositoryConfig(),
        RepositoryConfig(instructions=False, skills=False),
        RepositoryConfig(hooks=True),
        RepositoryConfig(mcp_servers=True),
    ],
    ids=["defaults", "no texts", "hooks", "servers"],
)
async def test_the_users_switches_decide_the_tools_and_the_notes(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, config: RepositoryConfig
) -> None:
    """Check that a turn gets the MCP tools and the hooks only when the stored switch is on."""
    asked: list[tuple[Any, ...]] = []
    wrapped: list[Any] = []
    make_tools = generalist_module.command_tools

    def command_tools(runner: Any, around: Any = None, *, variables: bool = True) -> list[dspy.Tool]:
        """Record what the commands run inside.

        Args:
            runner: The runner.
            around: The hooks, or None.
            variables: Whether the commands get the variables.

        Returns:
            The tools.
        """
        wrapped.append(around)
        return make_tools(runner, around, variables=variables)

    monkeypatch.setattr(generalist_module, "command_tools", command_tools)
    monkeypatch.setattr(generalist_module, "repository_config_of_chat", lambda *args: asked.append(args) or config)
    lm = await _drive(monkeypatch, _PLAIN)
    assert asked == [(None, "alice", "chat-1")]
    assert ({REPOSITORY_MCP_TOOLS, REPOSITORY_MCP_CALL} <= set(_tools(lm))) is config.mcp_servers
    assert (wrapped[-1] is not None) is config.hooks
    assert _tools(lm).count("exec_command") == 1
    assert chat_repo_prompt(config) in _system(lm)
    assert (CHAT_REPO_PROMPT in _system(lm)) is (config == RepositoryConfig())


@pytest.mark.asyncio
@pytest.mark.parametrize("skills", [True, False])
async def test_the_skills_switch_decides_the_listed_repository_skills(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, skills: bool
) -> None:
    """Check that the turn reads the repository's skills only when the switch is on; account skills always stay."""
    choice = RepoChoice("acme/shop", "dev", "ok")
    listed: list[Any] = []
    monkeypatch.setattr(plain_runner, "selected_repo", lambda: choice)
    monkeypatch.setattr(generalist_module, "repository_config_of_chat", lambda *_args: RepositoryConfig(skills=skills))
    monkeypatch.setattr(generalist_module, "chat_skills", lambda *args: listed.append(args[3]) or [])
    await _drive(monkeypatch, _PLAIN)
    assert listed == [choice if skills else None]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"follow_up": _PULL}, {"command_variables": False}], ids=["follow-up", "quoted"])
async def test_a_turn_with_the_text_of_other_people_and_hooks_gets_no_variable(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, options: dict[str, Any]
) -> None:
    """Check that the hooks do not give the commands of such a turn the saved variables back."""
    monkeypatch.setattr(generalist_module, "repository_config_of_chat", lambda *_args: RepositoryConfig(hooks=True))
    monkeypatch.setattr(
        generalist_module.RepositoryPrograms, "around_command", lambda _self, _cmd, _workdir, run: run()
    )
    options = {"command_variables": False, **options}
    await _drive(monkeypatch, _PLAIN, calls=[("exec_command", {"cmd": "env"})], **options)
    assert plain_runner.variables == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "stored"),
    [
        ({}, True),
        ({"repo_provider": "gitlab", "repository": "acme/shop"}, True),
        (_PLAIN, False),
        ({**_METRIC, "repository": "acme/shop"}, True),
    ],
    ids=["no repository", "gitlab", "guest", "setup chat"],
)
async def test_other_web_chats_get_no_repository_copy_to_edit(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner, state: dict[str, Any], stored: bool
) -> None:
    """Check that a chat with no GitHub repository, a guest and the setup chat get no pull request tool."""
    setup_runner = _Runner()
    monkeypatch.setattr(generalist_module, "chat_runner", lambda *_args: setup_runner)
    lm = await _drive(monkeypatch, state, stored=stored)
    assert not any(plain_runner.choices)
    assert not {PULL_REQUEST_TOOL, ALLOW_HOST_TOOL} & set(_tools(lm))
    assert CHAT_REPO_PROMPT not in _system(lm)
    assert ALLOW_HOST_PROMPT not in _system(lm)
    assert ("exec_command" in _tools(lm)) is ("wizard_screen" in state)


@pytest.mark.asyncio
async def test_the_mac_app_makes_no_repository_sandbox(
    monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """Check that a Mac app chat on a GitHub repository keeps its behavior."""
    monkeypatch.setattr(settings, "local_mode", True)
    lm = await _drive(monkeypatch, _PLAIN)
    assert plain_runner.repos == plain_runner.choices == []
    assert not {PULL_REQUEST_TOOL, ALLOW_HOST_TOOL} & set(_tools(lm))


def test_a_subagent_gets_no_pull_request_tool_or_note() -> None:
    """Check that only the chat's own turn can ask for the pull request."""
    assert {PULL_REQUEST_TOOL, ALLOW_HOST_TOOL} <= generalist_module.SUBAGENT_EXCLUDED_TOOLS
    assert PULL_REQUEST_TOOL not in CHAT_REPO_PROMPT


def _host(monkeypatch: pytest.MonkeyPatch, answers: dict[str | None, str | None]) -> None:
    """Answer each branch lookup.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        answers: The commit, an error code or None for an outage, by branch.
    """

    def resolve(_provider: str, _token: str | None, _repository: str, ref: str | None) -> str:
        """Give the branch's answer.

        Returns:
            The commit.

        Raises:
            RepoFetchError: For an error code or an outage.
        """
        answer = answers[ref]
        if answer is None:
            raise RepoFetchError("down")
        if answer.startswith("connectors."):
            raise RepoFetchError("no") from DomainError(answer, status=404)
        return answer

    monkeypatch.setattr(chat_repo.repo_hosts, "resolve_commit", resolve)


@pytest.mark.parametrize(
    ("answers", "state", "reason"),
    [
        ({"dev": None}, "outage", "Skynet could not read acme/shop on GitHub now"),
        ({"dev": "connectors.not_found", None: "c" * 40}, "gone", "has no branch dev now"),
        ({"dev": "connectors.not_found", None: "connectors.not_found"}, "refused", "cannot read acme/shop now"),
        ({"dev": "connectors.rejected", None: "connectors.rejected"}, "refused", "cannot read acme/shop now"),
        ({"dev": "connectors.not_found", None: None}, "outage", "Skynet could not read acme/shop on GitHub now"),
    ],
    ids=["outage", "branch gone", "no access", "revoked", "outage at the second look"],
)
def test_only_a_definite_refusal_takes_the_access_away(
    monkeypatch: pytest.MonkeyPatch,
    plain_runner: _PlainRunner,
    answers: dict[str | None, str | None],
    state: str,
    reason: str,
) -> None:
    """Check that an outage or a deleted branch never counts as a lost access, and that only a lost one does."""
    _host(monkeypatch, answers)
    chat_repo.choose_chat_repo(lambda: "gh-token", None, "alice", "chat-1", ("acme/shop", "dev"))
    [choice] = plain_runner.choices
    assert choice is not None
    assert (choice.state, choice.commit) == (state, "")
    assert reason in choice.problem
    # Only a deleted branch leaves a way to download the commit of the saved edits.
    assert (choice.fetch is not None) is (state == "gone")


def test_a_vault_failure_is_an_outage(plain_runner: _PlainRunner) -> None:
    """Check that a failed token read does not count as a lost access."""

    def token() -> str:
        """Fail like a closed vault.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("vault")

    chat_repo.choose_chat_repo(token, None, "alice", "chat-1", ("acme/shop", "dev"))
    [choice] = plain_runner.choices
    assert choice is not None
    assert choice.state == "outage"


async def _switch(
    monkeypatch: pytest.MonkeyPatch,
    chat: RepoChat,
    calls: list[tuple[str, dict[str, Any]]],
    state: dict[str, Any] = _PLAIN,
) -> list[dict[str, Any]]:
    """Run one plain web chat turn that makes the given calls.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        chat: The chat's runner, boxes and remote.
        calls: The model's tool calls before its reply.
        state: The repository that the turn starts with; acme/shop at dev by default.

    Returns:
        The turn's events.
    """

    @asynccontextmanager
    async def fake_session(_mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_FakeSession]:
        """Yield the fake session in place of a Streamable-HTTP client.

        Args:
            auth_header: Ignored.
        """
        yield _FakeSession(["update_wizard_state"])

    monkeypatch.setattr(chat_repo, "chat_runner", lambda *_args: chat.runner)
    monkeypatch.setattr(chat_repo, "held_chat_runner", lambda _cid: chat.runner)
    monkeypatch.setattr(generalist_module, "_mcp_session", fake_session)
    monkeypatch.setattr(dspy.Tool, "from_mcp_tool", staticmethod(_mcp_tool))
    events: list[dict[str, Any]] = []
    await generalist_module._drive_generalist_agent(
        mcp_url="http://unused/mcp/",
        wizard_state=WizardState(**state),
        chat_history=[],
        user_message="Go to the other repository and fix the app.",
        trust_mode="auto",
        registry=ApprovalRegistry(),
        emit=events.append,
        lm=_ScriptedLM([*calls, ("submit", {"assistant_message": "Done."})]),
        reply_language="English",
        feedback_target=FeedbackTarget(cast(Any, None), "alice", "chat-1", None),
        github_token=lambda: "gh-token",
        change_environment=lambda raw: {"workspace": raw},
        # A chat with attached files has the shell also with no repository.
        file_tools=command_tools(chat.runner, variables=True),
        command_variables=True,
    )
    return events


def _ended(events: list[dict[str, Any]], tool: str) -> dict[str, Any]:
    """Find how the one call of a tool ended.

    Args:
        events: The turn's events.
        tool: The tool's name.

    Returns:
        The data of its end event.
    """
    [data] = [e["data"] for e in events if e["event"] == "tool_end" and e["data"]["tool"] == tool]
    return data


_EDIT = ("exec_command", {"cmd": "echo fixed >> repo/app.py"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        {"kind": "repository", "target": "acme/other", "branch": "main"},
        {"kind": "repository", "target": "acme/shop", "branch": "main"},
        {"kind": "none"},
    ],
    ids=["repository", "branch", "none"],
)
@pytest.mark.parametrize(
    "call",
    [
        _EDIT,
        ("write_stdin", {"session_id": 1, "chars": "y"}),
        (PULL_REQUEST_TOOL, {"title": "Fix", "body": ""}),
        (REPOSITORY_MCP_TOOLS, {}),
        (REPOSITORY_MCP_CALL, {"server": "good", "tool": "echo"}),
    ],
    ids=lambda call: call[0],
)
async def test_nothing_works_in_the_old_repository_after_a_change_of_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plain_runner: _PlainRunner,
    target: dict[str, str],
    call: tuple[str, dict[str, Any]],
) -> None:
    """The turn's sandbox still holds the first repository, so its commands and pull request wait for the next turn."""
    chat = RepoChat(tmp_path, monkeypatch)
    config = RepositoryConfig(mcp_servers=True)
    monkeypatch.setattr(generalist_module, "repository_config_of_chat", lambda *_args: config)
    events = await _switch(monkeypatch, chat, [("set_environment", target), call])
    ended = _ended(events, call[0])
    assert ended["status"] == "error"
    assert "next message" in ended["result"]["error"]
    assert chat.boxes == []
    assert not any(event["event"] == "pending_approval" for event in events)


@pytest.mark.asyncio
async def test_the_chats_files_keep_working_after_the_first_choice_of_a_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """The turn began with no repository, so no command can work in a wrong one (WC-d-3)."""
    chat = RepoChat(tmp_path, monkeypatch)
    choice = {"kind": "repository", "target": "acme/shop", "branch": "dev"}
    count = ("exec_command", {"cmd": "echo a > data.csv; wc -l data.csv; ls repo"})
    events = await _switch(monkeypatch, chat, [("set_environment", choice), count], state={})
    assert "next message" in _ended(events, "set_environment")["result"]["note"]
    ended = _ended(events, "exec_command")
    assert ended["status"] == "ok"
    assert "1 data.csv" in ended["result"]
    assert "app.py" not in ended["result"]


@pytest.mark.asyncio
@pytest.mark.parametrize("moves", [True, False])
async def test_a_command_whose_card_waited_does_not_run_in_the_old_repository(moves: bool) -> None:
    """The user can approve a command after another call of the turn changed the repository (WC-d-4)."""
    ran: list[str] = []

    async def exec_command(cmd: str) -> str:
        """Record the command.

        Args:
            cmd: The command.

        Returns:
            A fixed output.
        """
        ran.append(cmd)
        return "ok"

    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = generalist_module._TurnAuthoringFlag()
    flag.fixed_checkout = True
    flag.checkout = ("acme/shop", "dev")
    tool = generalist_module._wrap_tool_with_approval(
        dspy.Tool(exec_command, name="exec_command"),
        trust_mode="supervised",
        registry=registry,
        emit=events.append,
        outer_loop=asyncio.get_running_loop(),
        wizard_state=WizardState(**_PLAIN),
        authoring_flag=flag,
    )
    call = asyncio.create_task(cast(Any, tool.func)._async_body(cmd="make"))
    while not any(event["event"] == "pending_approval" for event in events):
        assert not call.done()
        await asyncio.sleep(0.01)
    if moves:
        flag.wizard_patch.update({"repository": "acme/other", "repo_branch": "main"})
    [card] = [event["data"] for event in events if event["event"] == "pending_approval"]
    assert registry.resolve(card["id"], True)
    result = await call
    assert ran == ([] if moves else ["make"])
    assert ("next message" in str(result)) == moves
    assert _ended(events, "exec_command")["status"] == ("error" if moves else "ok")


@pytest.mark.asyncio
async def test_a_choice_of_the_same_repository_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_runner: _PlainRunner
) -> None:
    """The sandbox already holds this branch, so the command runs."""
    chat = RepoChat(tmp_path, monkeypatch)
    monkeypatch.setattr(workspace_tools.repo_hosts, "resolve_commit", lambda *_args: chat.commit)
    same = {"kind": "repository", "target": "acme/shop", "branch": "dev"}
    events = await _switch(monkeypatch, chat, [("set_environment", same), _EDIT])
    assert _ended(events, "exec_command")["status"] == "ok"
    assert len(chat.boxes) == 1
