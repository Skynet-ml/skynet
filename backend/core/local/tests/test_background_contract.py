"""One contract for background work after the reply, over every chat provider."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import dspy
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import agent_history, generalist_agent
from core.api.routers import local_cli_usage as local_cli_usage_router
from core.api.tests.turn_ends import crash_app, quiet_background
from core.config import settings
from core.local import cli_accounts, cli_login_folders, cli_session, cli_sign_out, cli_update
from core.local.chat_providers import acp, acp_registry, antigravity, kept_clis, registry
from core.local.chat_providers.base import (
    ApprovalDecision,
    BackgroundEnded,
    ChatMode,
    ChatProvider,
    ProviderEvent,
    ProviderFactory,
    SessionConfig,
    ToolStarted,
)
from core.local.cli_catalog import CLI_PROVIDER_IDS, CliProvider
from core.local.tests import test_chat_provider_acp as acp_fakes
from core.local.tests import test_chat_provider_claude as claude_fakes
from core.local.tests import test_chat_provider_codex as codex_fakes
from core.local.tests import test_chat_provider_fx as fx_fakes
from core.local.tests import test_chat_provider_muse as muse_fakes
from core.local.tests import test_chat_provider_opencode_v2 as opencode_fakes
from core.local.tests import test_chat_provider_pi as pi_fakes
from core.local.tests import test_cli_login_folders as login_fakes
from core.sandbox.environment import ExecResult
from core.service_gateway.agents import cli_turn, command_groups
from core.service_gateway.agents.agent_program import SUBMIT_TOOL
from core.service_gateway.agents.chat_stop import TurnCause, TurnEnd
from core.service_gateway.agents.local_command_runner import LOST_APP_CLOSED, LOST_CONNECTION, STOPPED_BY_USER

fake_cli = claude_fakes.fake_cli
fake_codex = codex_fakes.fake_codex
fake_vms = login_fakes._fake_vms


@dataclass(frozen=True)
class _Cli:
    """What one chat provider does with open work, and how its fake CLI plays it."""

    # Whether the CLI stays up for its open work after the reply. Without it the work ends with the reply.
    keeps: bool
    # The fake CLI's program; Claude Code and Codex bring their own fixture.
    program: str = ""
    # The variable that names the fake's log, and the variables of a turn that ends its work and one that leaves it.
    log: str = ""
    ended: dict[str, str] = field(default_factory=dict)
    left: dict[str, str] = field(default_factory=dict)
    # The prompts of these two turns, for a fake that reads its scenario from the prompt.
    prompts: tuple[str, str] | None = None
    # The model of the turns.
    model: str = "default"
    # The calls that the second turn leaves open: a command, and a subagent where the CLI has them.
    calls: tuple[str, ...] = ("o1",)
    # Whether the user can stop the work of a kept CLI after the reply; ACP has no message for it.
    stops: bool = True


_ACP = _Cli(False, acp_fakes._FAKE_AGENT, "FAKE_LOG", prompts=("hello", "open-work"), calls=("c1", "o1"))
# Any agent of the ACP registry runs the same session class, so one stands for all of them.
_REGISTRY_AGENT = "acp:any-agent"
# Every chat provider. A new provider without an entry fails the first test.
CLIS = {
    "claude-code": _Cli(
        True,
        log="FAKE_LOG",
        ended={"FAKE_SCENARIO": "multi", "FAKE_TASK": "done", "FAKE_BG_ROW": "1"},
        left={"FAKE_SCENARIO": "multi", "FAKE_TASK": "open", "FAKE_BG_ROW": "1"},
        calls=("toolu_bg",),
    ),
    "codex-cli": _Cli(
        True,
        log="FAKE_CODEX_LOG",
        ended={"FAKE_CODEX_SCENARIO": "background_in_turn"},
        left={"FAKE_CODEX_SCENARIO": "background"},
        calls=("c1",),
    ),
    "antigravity": _Cli(True, acp_fakes._FAKE_AGENT, "FAKE_LOG", prompts=("hello", "open-tool"), stops=False),
    "kiro": _ACP,
    "copilot": _ACP,
    _REGISTRY_AGENT: _ACP,
    "opencode": _Cli(
        True,
        opencode_fakes._FAKE,
        "FAKE_OC_LOG",
        {"FAKE_OC_SCENARIO": "text"},
        {"FAKE_OC_SCENARIO": "shells"},
        model="opencode/big-pickle",
        calls=("call_p",),
    ),
    "pi": _Cli(
        True,
        pi_fakes._FAKE,
        "FAKE_PI_LOG",
        {"FAKE_PI_SCENARIO": "text"},
        {"FAKE_PI_SCENARIO": "opentool"},
        stops=False,
    ),
    "muse": _Cli(
        False,
        muse_fakes._FAKE,
        "FAKE_MUSE_LOG",
        {"FAKE_MUSE_SCENARIO": "text"},
        {"FAKE_MUSE_SCENARIO": "open"},
        calls=("t1", "s1", "s2"),
    ),
    "fx": _Cli(
        False,
        fx_fakes._FAKE,
        "FAKE_FX_LOG",
        {"FAKE_FX_SCENARIO": "text"},
        {"FAKE_FX_SCENARIO": "openwork"},
        calls=("s1", "o1"),
    ),
}
KEPT = tuple(name for name, cli in CLIS.items() if cli.keeps)


@pytest.fixture(autouse=True)
def _no_sign_in_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the sign-in routes from starting a CLI of this Mac.

    Args:
        monkeypatch: Replaces the probe.
    """
    monkeypatch.setattr(cli_session, "ready", lambda *_a, **_k: None)


@pytest.fixture
async def ends() -> AsyncIterator[list[BackgroundEnded]]:
    """Collect the ends that come after a turn, and leave no kept CLI.

    Yields:
        The ends, in order.
    """
    yield []
    kept_clis.kill_all()
    kept_clis.sign_outs.clear()
    await asyncio.gather(*kept_clis.closing, return_exceptions=True)


async def _keep(provider_id: str, request: pytest.FixtureRequest, tmp_path: Path, ends: list[BackgroundEnded]) -> int:
    """Run one turn that leaves work open, so the provider's CLI stays up.

    Args:
        provider_id: The provider.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: Gets the ends after the turn.

    Returns:
        The kept CLI's process id.
    """
    if provider_id == "codex-cli":
        fake = request.getfixturevalue("fake_codex")
        await codex_fakes._keep(tmp_path, fake, ends, "background_session")
    elif provider_id == "antigravity":
        program = tmp_path / "fake-agy"
        program.write_text(f"#!{sys.executable}\n{acp_fakes._FAKE_AGENT}")
        program.chmod(0o755)
        session: Any = registry.PROVIDERS[provider_id].create()
        session._binary = str(program)
        env = {"FAKE_LOG": str(tmp_path / "log.jsonl")}
        config = acp_fakes._config(tmp_path, env=env, keep_alive=True, on_background_end=ends.extend)
        async for _event in session.run_turn(config, "open-tool"):
            pass
        await session.close()
    elif provider_id == "opencode":
        opencode_chat: Any = registry.PROVIDERS[provider_id].create()
        opencode_chat._binary = opencode_fakes._fake(tmp_path)
        config = opencode_fakes._config(tmp_path, "shells", keep_alive=True, on_background_end=ends.extend)
        await opencode_fakes._collect(opencode_chat, config)
        await opencode_chat.close()
    elif provider_id == "pi":
        program = tmp_path / "pi"
        program.write_text(f"#!{sys.executable}\n{pi_fakes._FAKE}")
        program.chmod(0o755)
        pi_chat: Any = registry.PROVIDERS[provider_id].create()
        pi_chat._binary = str(program)
        config = pi_fakes._config(tmp_path, "opentool", keep_alive=True, on_background_end=ends.extend)
        await pi_fakes._run(pi_chat, config)
        await pi_chat.close()
    else:
        request.getfixturevalue("fake_cli")
        session = claude_fakes.claude.PROVIDER.create()
        env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_BG_LONG": "1"}
        config = claude_fakes._kept_config(tmp_path, env=env, on_wake=lambda: None, on_background_end=ends.extend)
        await claude_fakes._collect(session, config)
        await session.close()
    [entry] = kept_clis.kept.values()
    assert entry.provider_id == provider_id
    assert entry.open_tasks
    return entry.proc.pid


class _AnyAgent:
    """A registry catalog whose one agent is already installed."""

    def __init__(self, program: Path) -> None:
        """Take the agent's program.

        Args:
            program: The fake agent.
        """
        self._program = program

    async def resolve(self, _agent_id: str) -> tuple[str, list[str], dict[str, str], str | None]:
        """Return the agent's command.

        Args:
            _agent_id: Unused.

        Returns:
            The program, with no arguments, environment or folder.
        """
        return str(self._program), [], {}, None


class _Chat:
    """A stored chat that runs its turns on one real adapter with a fake CLI."""

    def __init__(self, provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: Path) -> None:
        """Put the adapter in the registry, with its sessions on the fake CLI.

        Args:
            provider_id: The provider.
            tmp_path: The chat's folder.
            monkeypatch: Replaces the registry's provider.
            program: The fake CLI.
        """
        self.cli = CLIS[provider_id]
        self.provider_id = provider_id
        self.tmp_path = tmp_path
        self.leaves = True
        # Holds the turn open after its first row, so a cut never comes after the CLI ended the turn.
        self.holds = False
        self.rows: dict[str, dict[str, Any]] = {}
        self.has_row = asyncio.Event()
        self.ends: list[Any] = []
        self.started: list[int] = []
        self.state_file = tmp_path / cli_turn.CLI_SESSION_FILE
        if provider_id == _REGISTRY_AGENT:
            catalog: Any = _AnyAgent(program)
            self.factory: ProviderFactory = acp_registry.RegistryProviderFactory(
                catalog, {"id": "any-agent", "name": "Any agent"}
            )
        else:
            self.factory = registry.PROVIDERS[provider_id]
        fake: Any = SimpleNamespace(
            provider_id=provider_id,
            label=self.factory.label,
            binary=self.factory.binary,
            capabilities=self.factory.capabilities,
            available=lambda: True,
            create=lambda: self._session(program),
        )
        monkeypatch.setitem(registry.PROVIDERS, provider_id, fake)
        monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: tmp_path)
        monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: None)
        monkeypatch.setattr(kept_clis, "remember", self.started.append)

    def _session(self, program: Path) -> ChatProvider:
        """Create a real session that starts the fake CLI with the turn's scenario.

        Args:
            program: The fake CLI.

        Returns:
            The session.
        """
        session: Any = self.factory.create()
        if self.provider_id != "claude-code":
            session._binary = str(program)
        run_turn = session.run_turn

        def scripted(config: SessionConfig, prompt: str) -> Any:
            """Run the turn of the fake's script.

            Args:
                config: The turn's config.
                prompt: The turn's prompt.

            Returns:
                The events.
            """
            script = self.cli.left if self.leaves else self.cli.ended
            env = {**config.env, **script, self.cli.log: str(self.tmp_path / "log.jsonl")}
            if self.cli.prompts:
                prompt = self.cli.prompts[self.leaves]
                config = replace(config, system_prompt="")
            events = run_turn(replace(config, env=env), prompt)
            return self._held(events) if self.holds else events

        session.run_turn = scripted
        return session

    async def _held(self, events: AsyncGenerator[ProviderEvent, None]) -> AsyncIterator[ProviderEvent]:
        """Pass the events on until the first call starts, then wait for the cut.

        Args:
            events: The turn's events.

        Yields:
            The events.
        """
        async with aclosing(events):
            async for event in events:
                yield event
                if isinstance(event, ToolStarted):
                    await asyncio.Event().wait()

    async def turn(self, *, leaves: bool = True) -> None:
        """Run one turn and store its rows as the chat does.

        Args:
            leaves: Whether the CLI leaves work open.
        """
        self.leaves = leaves

        async def approve(_pending: dict[str, Any]) -> tuple[bool, str]:
            """Allow an action.

            Args:
                _pending: Unused.

            Returns:
                The approval.
            """
            return True, ""

        def emit(event: dict[str, Any]) -> None:
            """Store the row state that an event carries.

            Args:
                event: The stream event.
            """
            data = event["data"]
            if event["event"] == "tool_start":
                self.rows[data["id"]] = {
                    "id": data["id"],
                    "tool": data["tool"],
                    "status": "running",
                    "payload": generalist_agent._card_start(data),
                }
                self.has_row.set()
            elif event["event"] == "tool_end":
                self.rows[data["id"]]["status"] = "done" if data["status"] == "ok" else "error"
                self.rows[data["id"]]["payload"] |= generalist_agent._card_end(data)
            elif event["event"] == "background_end":
                end = {"backgroundEnd": data["outcome"], "backgroundReason": data.get("backgroundReason")}
                self.rows[data["id"]]["payload"].update(end)

        submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
        program: Any = SimpleNamespace(tools={SUBMIT_TOOL: submit}, owed=None)
        await cli_turn.run_host_cli_turn(
            program,
            model=f"{self.provider_id}/{self.cli.model}",
            cwd=self.tmp_path,
            mode=ChatMode.AUTO,
            system_prompt="Be brief.",
            history=[],
            fields={"user_message": "hi"},
            state_file=self.state_file,
            conversation_id="c-1",
            owner="ada",
            emit=emit,
            approve=approve,
            turn_settings=cli_turn.CliTurnSettings(on_wake=lambda: None, on_background_end=self.ends.extend),
        )

    def states(self) -> dict[str, tuple[bool, str | None, str | None]]:
        """Read the rows as a reload of the chat shows them.

        Returns:
            For each call: whether it ran in the background, its end and the reason.
        """
        rows = [json.loads(json.dumps(row)) for row in self.rows.values()]
        for row in rows:
            for end in self.ends:
                # As ``end_background_call`` does: a call that left nothing running takes no end.
                if end.call_id == row["id"] and cli_turn.runs_in_background(row):
                    data = cli_turn.background_end_data(end)
                    row["payload"].update(backgroundEnd=end.outcome, backgroundReason=data.get("backgroundReason"))
        message: Any = SimpleNamespace(tool_calls=rows)
        agent_history._end_lost_background_calls("c-1", [message])
        payloads = {row["id"]: row["payload"] for row in message.tool_calls}
        return {
            call: (payload.get("background", False), payload.get("backgroundEnd"), payload.get("backgroundReason"))
            for call, payload in payloads.items()
        }


@pytest.fixture
def chat(
    provider_id: str,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ends: list[BackgroundEnded],
) -> _Chat:
    """Give a chat on the provider's fake CLI.

    Args:
        provider_id: The provider.
        request: Gives the fakes of Claude Code and Codex.
        tmp_path: The chat's folder.
        monkeypatch: Replaces the registry's provider.
        ends: Stops the kept CLIs after the test.

    Returns:
        The chat.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(agent_history, "local_workspace", lambda _chat: tmp_path)
    # ``_held`` ignores the interrupt, so each cut turn waits this long.
    monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.2)
    # The fake agent never offers a model, so each Kiro turn waits this long.
    monkeypatch.setattr(acp, "_LATE_MODEL_OPTION_SECONDS", 0.1)
    if provider_id == "claude-code":
        request.getfixturevalue("fake_cli")
        program = tmp_path / "claude"
    elif provider_id == "codex-cli":
        program = request.getfixturevalue("fake_codex")
    else:
        program = tmp_path / "fake-cli"
        program.write_text(f"#!{sys.executable}\n{CLIS[provider_id].program}")
        program.chmod(0o755)
    made = _Chat(provider_id, tmp_path, monkeypatch, program)
    made.ends = ends
    return made


def test_every_provider_has_an_entry() -> None:
    """A new adapter must say what it does with open work, and its capability must say the same."""
    fixed = {
        name: factory
        for name, factory in registry.PROVIDERS.items()
        if not isinstance(factory, acp_registry.RegistryProviderFactory)
    }
    assert set(fixed) == set(CLIS) - {_REGISTRY_AGENT}
    for name, factory in fixed.items():
        assert ("background_work" in factory.capabilities) is CLIS[name].keeps, name
    assert "background_work" not in acp_registry.RegistryChatProvider.capabilities


@pytest.mark.parametrize("provider_id", CLIS)
async def test_work_that_ends_in_the_turn_is_no_background_work(chat: _Chat) -> None:
    """Work that the CLI ends before its reply is a plain finished row, and nothing stays up for it.

    Args:
        chat: The chat.
    """
    await chat.turn(leaves=False)
    assert chat.rows
    assert {row["status"] for row in chat.rows.values()} <= {"done", "error"}
    assert {state[1:] for state in chat.states().values()} <= {(None, None), ("completed", None)}
    assert not kept_clis.open_background_calls()


@pytest.mark.parametrize("provider_id", CLIS)
async def test_open_work_goes_on_or_says_that_it_ended_with_the_reply(chat: _Chat) -> None:
    """A kept CLI runs on with its row open; any other CLI is gone, and its rows say why the work is lost.

    Args:
        chat: The chat.
    """
    await chat.turn()
    left = {call: state for call, state in chat.states().items() if state[0] and state[1] in (None, "lost")}
    assert chat.started, "the CLI is not in the crash record"
    if chat.cli.keeps:
        assert left == dict.fromkeys(chat.cli.calls, (True, None, None))
        assert kept_clis.open_background_calls() == set(chat.cli.calls)
        return
    assert left == dict.fromkeys(chat.cli.calls, (True, "lost", kept_clis.LOST_ENDS_WITH_REPLY))
    assert not kept_clis.kept
    for pid in chat.started:
        assert await claude_fakes._gone(pid)
    # No Stop acts on such a row.
    assert await cli_turn.stop_cli_background_call("c-1", chat.cli.calls[0]) is None


@pytest.mark.parametrize("provider_id", CLIS)
async def test_a_stored_row_says_whether_it_offers_a_stop(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a reload, work of a kept CLI has the Stop that it had live, and other open work has none.

    Args:
        chat: The chat.
        monkeypatch: Lets the fake Codex leave a subagent instead of a command.
    """
    if chat.provider_id == "codex-cli":
        monkeypatch.setitem(chat.cli.left, "FAKE_CODEX_SCENARIO", "background_agent")
    await chat.turn()
    left = [row["payload"] for row in chat.rows.values() if row["payload"].get("background")]
    assert left
    for payload in left:
        if not chat.cli.keeps:
            assert payload["backgroundEnd"]
        elif not chat.cli.stops:
            assert payload["stoppable"] is False
        elif payload["kind"] == "subagent":
            assert payload["stoppable"] is True
        else:
            assert payload.get("stoppable") is not False


@pytest.mark.parametrize("provider_id", KEPT)
async def test_the_end_after_the_reply_reaches_the_row(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real end of open work replaces the running state.

    Args:
        chat: The chat.
        monkeypatch: Lets the fake Claude Code end its task after the turn.
    """
    if chat.provider_id == "claude-code":
        monkeypatch.setitem(chat.cli.left, "FAKE_TASK", "late")
        monkeypatch.setitem(chat.cli.left, "FAKE_BG_ENDS", '[{"status": "completed"}]')
    await chat.turn()
    [call] = chat.cli.calls
    if chat.provider_id == "claude-code":
        # Claude Code tells its own model, so the end streams with the next turn.
        claude_fakes._save_session(chat.tmp_path)
        await codex_fakes._until(lambda: not kept_clis.running_background_calls("sess-1"))
        await chat.turn()
    else:
        codex_fakes._next(chat.tmp_path, "0")
        await codex_fakes._until(lambda: bool(chat.ends))
    assert chat.states()[call] == (True, "completed", None)


@pytest.mark.parametrize("provider_id", KEPT)
async def test_a_stop_after_the_reply_ends_the_row(chat: _Chat) -> None:
    """The Stop of one row ends that work as cancelled; work without a Stop goes on.

    Args:
        chat: The chat.
    """
    await chat.turn()
    [call] = chat.cli.calls
    assert await cli_turn.stop_cli_background_call("c-1", "nobody") is None
    if not chat.cli.stops:
        assert await cli_turn.stop_cli_background_call("c-1", call) is None
        assert chat.states()[call] == (True, None, None)
        return
    assert await cli_turn.stop_cli_background_call("c-1", call) == "cancelled"
    await codex_fakes._until(lambda: bool(chat.ends))
    assert chat.states()[call] == (True, "cancelled", None)


@pytest.mark.parametrize("how", ["death", "crash", "no record"])
@pytest.mark.parametrize("provider_id", KEPT)
async def test_open_work_is_lost_with_its_cli(chat: _Chat, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """A CLI that dies, or an app that starts again, leaves no row that seems to run.

    Args:
        chat: The chat.
        monkeypatch: Gives the app a folder for its crash record.
        how: What ends the CLI.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(chat.tmp_path / "state"))
    monkeypatch.setattr(command_groups, "_own_folder", None)
    await chat.turn()
    [call] = chat.cli.calls
    if how == "death":
        [entry] = kept_clis.kept.values()
        os.killpg(entry.proc.pid, signal.SIGKILL)
        await codex_fakes._until(lambda: bool(chat.ends))
    else:
        # A new process of the app holds no kept CLI, and nobody told the chat.
        kept_clis.kill_all()
        chat.ends.clear()
        if how == "crash":
            crash_app(*chat.started)
    assert chat.states()[call] == (True, "lost", LOST_APP_CLOSED if how == "crash" else kept_clis.LOST_CLI_CLOSED)


@pytest.mark.parametrize("provider_id", KEPT)
async def test_a_kept_cli_that_the_app_quit_ends_is_lost_with_the_app(chat: _Chat) -> None:
    """The quit ends the kept CLI itself, so it knows the cause.

    Args:
        chat: The chat.
    """
    await chat.turn()
    [call] = chat.cli.calls
    kept_clis.quit_all()
    await codex_fakes._until(lambda: bool(chat.ends))
    assert chat.states()[call] == (True, "lost", LOST_APP_CLOSED)


@pytest.mark.parametrize(
    ("cause", "reasons"),
    [
        ("app_closed", {LOST_APP_CLOSED}),
        ("connection_lost", {LOST_CONNECTION}),
        ("stopped", {STOPPED_BY_USER, kept_clis.LOST_CLI_CLOSED}),
    ],
)
@pytest.mark.parametrize("provider_id", CLIS)
async def test_work_of_a_cut_turn_says_what_cut_it(chat: _Chat, cause: TurnCause, reasons: set[str]) -> None:
    """Only an app close names the app, for every CLI: a client that left or a user's Stop never does.

    Args:
        chat: The chat.
        cause: What cuts the turn.
        reasons: The reasons that the row may give.
    """
    chat.holds = True
    turn = asyncio.create_task(chat.turn())
    await asyncio.wait_for(chat.has_row.wait(), 30)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    [(call, row)] = chat.rows.items()
    ends = generalist_agent._TurnEnds(create_engine("sqlite://"), "c-1", TurnEnd(cause=cause))
    ends.record(chat.ends)
    held = {end["data"]["id"]: end["data"] for end in ends.held()}
    generalist_agent._end_cut_call(row, cause, 1, held)
    end = held.get(call, row["payload"])
    assert row["status"] != "running"
    # A stopped subagent has a flag of its own and no reason.
    assert (STOPPED_BY_USER if end.get("stopped") else end["backgroundReason"]) in reasons


@pytest.mark.parametrize(
    ("status", "cause", "known", "expected"),
    [
        ("done", "stopped", False, ("done", "lost", kept_clis.LOST_CLI_CLOSED)),
        ("done", "failed", False, ("done", "lost", kept_clis.LOST_CLI_CLOSED)),
        ("done", "connection_lost", False, ("done", "lost", LOST_CONNECTION)),
        ("done", "app_closed", False, ("done", "lost", LOST_APP_CLOSED)),
        # Its end waits for the reply, or its CLI stays.
        ("done", "app_closed", True, ("done", None, None)),
        ("running", "stopped", False, ("done", "cancelled", STOPPED_BY_USER)),
        ("running", "connection_lost", False, ("done", "lost", LOST_CONNECTION)),
        ("running", "app_closed", False, ("done", "lost", LOST_APP_CLOSED)),
        ("running", "failed", False, ("error", None, None)),
        ("error", "app_closed", False, ("error", None, None)),
    ],
)
def test_a_cut_call_keeps_a_known_end(
    status: str, cause: TurnCause, known: bool, expected: tuple[str, str | None, str | None]
) -> None:
    """Only open work with no known end is lost, and only an app close blames the app.

    Args:
        status: The call's state at the cut.
        cause: What cuts the turn.
        known: Whether the end is known, or still to come from a CLI that stays.
        expected: The stored status, end and reason.
    """
    payload = {"kind": "command", **({} if status == "running" else {"background": True})}
    call: dict[str, Any] = {"id": "c", "tool": "Bash", "status": status, "payload": payload}
    generalist_agent._end_cut_call(call, cause, 1, {"c"} if known else ())
    stored = call["payload"]
    assert (call["status"], stored.get("backgroundEnd"), stored.get("backgroundReason")) == expected


@pytest.mark.parametrize(
    ("cause", "reported", "expected"),
    [
        ("app_closed", kept_clis.LOST_CLI_CLOSED, LOST_APP_CLOSED),
        ("connection_lost", kept_clis.LOST_CLI_CLOSED, LOST_CONNECTION),
        ("connection_lost", kept_clis.LOST_SIGNED_OUT, kept_clis.LOST_SIGNED_OUT),
        ("stopped", kept_clis.LOST_CLI_CLOSED, kept_clis.LOST_CLI_CLOSED),
        (None, kept_clis.LOST_CLI_CLOSED, kept_clis.LOST_CLI_CLOSED),
    ],
)
def test_an_end_that_the_cli_reports_in_a_cut_turn_names_the_cut(
    cause: TurnCause | None, reported: str, expected: str
) -> None:
    """A CLI that closes with its turn knows only that it closed. The turn knows why.

    Args:
        cause: What cut the turn, or None while it runs.
        reported: The reason that the CLI gives.
        expected: The reason that the row stores.
    """
    ends = generalist_agent._TurnEnds(create_engine("sqlite://"), "c-1", TurnEnd(cause=cause))
    ends.record([BackgroundEnded("c", "lost", reported)])
    assert [end["data"]["backgroundReason"] for end in ends.held()] == [expected]


@pytest.mark.parametrize(
    ("change", "reason"), [("provider", "settings_changed"), ("folder", "settings_changed"), ("none", "next_message")]
)
@pytest.mark.parametrize("provider_id", KEPT)
async def test_a_turn_on_another_process_ends_the_kept_cli_first(chat: _Chat, change: str, reason: str) -> None:
    """A chat that goes to another CLI or folder never comes back to the kept one, so its work ends with a reason.

    Args:
        chat: The chat.
        change: What the next turn changes.
        reason: The reason in the row; Claude Code takes the next message itself.
    """
    await chat.turn()
    [entry] = kept_clis.kept.values()
    other = "codex-cli" if chat.provider_id == "pi" else "pi"
    model = f"{other if change == 'provider' else chat.provider_id}/default"
    cwd = chat.tmp_path / "other" if change == "folder" else chat.tmp_path
    await cli_turn.end_replaced_cli(chat.state_file, model, cwd, False)
    if change == "none" and entry.takes_turns:
        assert list(kept_clis.kept.values()) == [entry]
        assert not chat.ends
        return
    assert not kept_clis.kept
    assert [(end.outcome, end.reason) for end in chat.ends] == [("lost", reason)]
    assert await claude_fakes._gone(entry.proc.pid)


def test_every_cli_with_a_sign_out_names_its_provider() -> None:
    """A CLI that the sign-out route takes has a provider, and each kept CLI has a sign-out that ends it."""
    assert set(CLI_PROVIDER_IDS) == set(get_args(CliProvider))
    # Pi and OpenCode sign out through ``cli_sign_out``.
    assert set(KEPT) <= {*CLI_PROVIDER_IDS.values(), *cli_sign_out._OWN_ACCOUNTS}
    assert set(CLI_PROVIDER_IDS.values()) <= set(registry.PROVIDERS)


@pytest.mark.parametrize("cli", get_args(CliProvider))
@pytest.mark.parametrize("provider_id", KEPT)
async def test_a_sign_out_ends_the_kept_cli_of_that_provider_only(
    provider_id: str,
    cli: CliProvider,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    ends: list[BackgroundEnded],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sign-out route ends the CLI and its commands, and the chat hears why its work is lost.

    Args:
        provider_id: The provider whose CLI is kept.
        cli: The CLI that the user signs out.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: The ends after the turn.
        monkeypatch: Replaces the vendor's sign-out.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "sign_out_cli", lambda *_a: {"status": "signed_out"})
    pid = await _keep(provider_id, request, tmp_path, ends)
    calls = kept_clis.open_background_calls()
    app = FastAPI()
    app.include_router(local_cli_usage_router.create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/local/cli-usage/{cli}/logout")
    assert response.json() == {"status": "signed_out"}
    if CLI_PROVIDER_IDS[cli] != provider_id:
        assert kept_clis.open_background_calls() == calls
        assert not ends
        return
    assert not kept_clis.kept
    await codex_fakes._until(lambda: bool(ends))
    title = {"codex-cli": "npm run dev", "antigravity": "ls"}.get(provider_id, "")
    assert ends == [BackgroundEnded(call, "lost", kept_clis.LOST_SIGNED_OUT, title=title) for call in calls]
    pids = [pid]
    if provider_id == "codex-cli":
        pids += [entry["child"] for entry in codex_fakes._log(tmp_path) if "child" in entry]
        assert len(pids) == 2
    for each in pids:
        assert await claude_fakes._gone(each)


@pytest.mark.parametrize(
    "result", [ExecResult(exit_code=0), ExecResult(exit_code=1), ExecResult(exit_code=0, timed_out=True)]
)
@pytest.mark.parametrize("cli", get_args(CliProvider))
@pytest.mark.parametrize("provider_id", KEPT)
async def test_only_a_sign_in_that_works_ends_the_kept_cli_of_that_provider(
    provider_id: str,
    cli: CliProvider,
    result: ExecResult,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    ends: list[BackgroundEnded],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sign-in route ends the kept CLI on the API loop when the vendor's sign-in works, and only then.

    Args:
        provider_id: The provider whose CLI is kept.
        cli: The CLI that the user signs in.
        result: How the vendor's sign-in command ends in the fake helper VM.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: The ends after the turn.
        monkeypatch: Sets the Mac app's settings.
    """
    pid = await _keep(provider_id, request, tmp_path, ends)
    calls = kept_clis.open_background_calls()
    mac = login_fakes._settings(tmp_path)
    login_fakes._install(mac, cli)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "settings", mac)
    login_fakes.FakeEnvironment.script = lambda *_a: result
    stops: list[tuple[str, bool]] = []
    api_loop = asyncio.get_running_loop()
    stop_provider = kept_clis.stop_provider

    async def record_stop(stopped: str, account: str = "") -> None:
        """Record the provider and whether the stop runs on the API loop, then stop it."""
        stops.append((stopped, asyncio.get_running_loop() is api_loop))
        await stop_provider(stopped, account)

    monkeypatch.setattr(kept_clis, "stop_provider", record_stop)
    app = FastAPI()
    app.include_router(local_cli_usage_router.create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post(f"/local/cli-usage/{cli}/login")).status_code == 200
    await codex_fakes._until(cli_login_folders._logins[cli]["task"].done)
    # The stop was scheduled before the sign-in task ended, so it starts within these turns of the loop.
    await asyncio.sleep(0.05)
    assert stops == ([(CLI_PROVIDER_IDS[cli], True)] if result.ok else [])
    if not result.ok or CLI_PROVIDER_IDS[cli] != provider_id:
        assert kept_clis.open_background_calls() == calls
        assert not ends
        return
    assert not kept_clis.kept
    await codex_fakes._until(lambda: bool(ends))
    assert [(end.call_id, end.outcome, end.reason) for end in ends] == [
        (call, "lost", kept_clis.LOST_SIGNED_OUT) for call in calls
    ]
    assert await claude_fakes._gone(pid)


@pytest.mark.parametrize("updated", ["claude-code", "codex-cli", "opencode"])
@pytest.mark.parametrize("provider_id", KEPT)
async def test_an_update_retires_the_kept_cli_of_that_provider_only(
    provider_id: str,
    updated: str,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    ends: list[BackgroundEnded],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An update waits for the open work of its own CLI, then no later message runs on the old binary.

    Args:
        provider_id: The provider whose CLI is kept.
        updated: The provider that updates.
        request: Gives the provider's fake CLI.
        tmp_path: The test's folder.
        ends: The ends after the turn.
        monkeypatch: Replaces the updater.
    """
    pid = await _keep(provider_id, request, tmp_path, ends)
    [entry] = kept_clis.kept.values()
    versions = iter(["1.0.0", "1.1.0"])

    async def run_command(*_args: Any) -> tuple[int, str]:
        """End as an updater that worked."""
        return 0, ""

    monkeypatch.setattr(cli_update, "_jobs", {})
    monkeypatch.setattr(cli_update, "find_cli", lambda _binary: "cli")
    monkeypatch.setattr(
        cli_update, "_plan", lambda *_a: SimpleNamespace(argv=["update"], source="npm", source_key="cli")
    )
    monkeypatch.setattr(cli_update, "_installed_version", lambda *_a: next(versions))
    monkeypatch.setattr(cli_update, "_cached_latest", lambda *_a: None)
    monkeypatch.setattr(cli_update, "_run_command", run_command)
    if updated == provider_id:
        assert (await cli_update.start_update(updated))["status"] == "busy"
        # The watcher of Codex ends an idle CLI by itself; without it only the update can end the CLI.
        assert entry.watcher is not None
        entry.watcher.cancel()
        # A task that names no call counts too, and so does a turn that the CLI began by itself.
        entry.task_calls.clear()
        assert (await cli_update.start_update(updated))["status"] == "busy"
        entry.open_tasks.clear()
        entry.woke = True
        assert (await cli_update.start_update(updated))["status"] == "busy"
        entry.woke = False
        assert list(kept_clis.kept.values()) == [entry]
    key = entry.key
    assert (await cli_update.start_update(updated))["status"] == "running"
    await asyncio.gather(*cli_update._tasks)
    assert cli_update.read_update(updated)["status"] == "updated"
    assert not ends
    if updated == provider_id:
        assert not kept_clis.kept
        assert await claude_fakes._gone(pid)
    else:
        assert entry.key == key
        assert list(kept_clis.kept.values()) == [entry]
        assert entry.proc.returncode is None


@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("provider_id", CLIS)
async def test_the_end_of_a_turn_leaves_no_lost_task(chat: _Chat, cut: bool, caplog: pytest.LogCaptureFixture) -> None:
    """A turn with open work ends, or the user cuts it, and the adapter owns every task it started.

    Args:
        chat: The chat.
        cut: Whether the turn is cancelled after its first row.
        caplog: Records the logs.
    """
    async with quiet_background(caplog):
        before = asyncio.all_tasks()
        chat.holds = cut
        turn = asyncio.create_task(chat.turn())
        if cut:
            await asyncio.wait_for(chat.has_row.wait(), 30)
            turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        assert turn.cancelled() is cut
        if cut or not chat.cli.keeps:
            # The wait for the exit, which removes the crash record, is the only task that may outlive the turn.
            assert asyncio.all_tasks() - before - kept_clis._exits == set()
            assert not kept_clis.kept
            for pid in chat.started:
                assert await claude_fakes._gone(pid)


@pytest.mark.parametrize("how", ["death", "delete", "signed_out", "time_limit", "next_turn"])
@pytest.mark.parametrize("provider_id", KEPT)
async def test_the_end_of_a_kept_cli_leaves_no_lost_task(
    chat: _Chat, how: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Each way to end a kept CLI ends its tasks too, with no false error in the log.

    Args:
        chat: The chat.
        how: What ends the CLI.
        caplog: Records the logs.
    """
    async with quiet_background(caplog):
        await chat.turn()
        [(session_id, entry)] = kept_clis.kept.items()
        if how == "death":
            os.killpg(entry.proc.pid, signal.SIGKILL)
        elif how == "delete":
            kept_clis.end_session(session_id)
        elif how == "signed_out":
            await kept_clis.stop_provider(chat.provider_id)
        elif how == "time_limit":
            kept_clis.lose(session_id, entry, kept_clis.LOST_TIME_LIMIT)
        else:
            await kept_clis.end_before_turn(session_id, resumes=False)
        await codex_fakes._until(lambda: not kept_clis.kept)
        assert await claude_fakes._gone(entry.proc.pid)
        del entry


async def test_a_failed_stop_after_a_sign_in_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """The sign-in goes on without waiting for the stop, so the log is the only place for its failure.

    Args:
        monkeypatch: Makes the sign-in work and the stop fail.
        caplog: Records the logs.
        tmp_path: Holds the state folder.
    """

    async def fail(_provider_id: str) -> None:
        """Fail as a stop.

        Args:
            _provider_id: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("the stop failed")

    def sign_in(_cli: str, _settings: Any, *, on_signed_in: Callable[[], None]) -> dict[str, str]:
        """Sign in at once.

        Args:
            _cli: Unused.
            _settings: Unused.
            on_signed_in: Called after the sign-in.

        Returns:
            The state.
        """
        on_signed_in()
        return {"status": "ok"}

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    cli_accounts.add("codex-cli")
    cli_accounts.mark_limited("codex-cli", cli_accounts.FIRST, None)
    monkeypatch.setattr(kept_clis, "stop_provider", fail)
    monkeypatch.setattr(local_cli_usage_router, "start_cli_login", sign_in)
    app = FastAPI()
    app.include_router(local_cli_usage_router.create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    async with (
        quiet_background(caplog) as errors,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.post("/local/cli-usage/codex/login")).status_code == 200
        # The new sign-in can be another subscription, so the old limit goes.
        assert not cli_accounts.find("codex-cli", cli_accounts.FIRST).limited
        errors.append("A task that nobody waits for any more failed")


async def _agy_that_asks_late(tmp_path: Path, **config: Any) -> SessionConfig:
    """Keep an agy whose background command asks for a permission when the test's file exists.

    Args:
        tmp_path: The test's folder.
        **config: More fields of the turn's config.

    Returns:
        The config of the turn that left the command open.
    """
    program = tmp_path / "fake-agy"
    program.write_text(f"#!{sys.executable}\n{acp_fakes._FAKE_AGENT}")
    program.chmod(0o755)
    session = antigravity.AntigravityChatProvider(str(program))
    env = {"FAKE_LOG": str(tmp_path / "log.jsonl")}
    kept = acp_fakes._config(tmp_path, env=env, keep_alive=True, **config)
    await acp_fakes._turn(session, kept, "open-tool-ask")
    await session.close()
    assert "s1" in kept_clis.kept
    return kept


async def test_a_question_of_agys_background_work_reaches_the_user(tmp_path: Path, ends: list[BackgroundEnded]) -> None:
    """The question starts a wake turn that shows it, takes the answer and keeps agy for the open command."""
    woken = asyncio.Event()
    kept = await _agy_that_asks_late(tmp_path, on_wake=woken.set, on_background_end=ends.extend)
    (tmp_path / "log.jsonl.next").touch()
    await asyncio.wait_for(woken.wait(), 10)
    answers = [entry for entry in acp_fakes._log(tmp_path) if entry.get("id") == "perm-1"]
    assert answers == []
    session = antigravity.AntigravityChatProvider("not-started")
    wake = replace(kept, wake=True, resume_id="s1")
    events = await asyncio.wait_for(acp_fakes._turn(session, wake, "", ApprovalDecision.ACCEPT), 10)
    assert "s1" not in kept_clis.kept
    await session.close()
    assert [type(event).__name__ for event in events] == [
        "ApprovalRequested",
        "TextDelta",
        "UsageUpdated",
        "TurnCompleted",
    ]
    assert events[1].text == "chose once"
    assert events[-1].resume_id == "s1"
    assert kept_clis.kept["s1"].open_tasks == {"o1"}
    assert ends == []


async def test_a_question_of_agys_background_work_is_declined_with_nobody_to_ask(
    tmp_path: Path, ends: list[BackgroundEnded]
) -> None:
    """A run with no wake turn cannot show the question, and agy must not wait for ever."""
    await _agy_that_asks_late(tmp_path, on_background_end=ends.extend)
    (tmp_path / "log.jsonl.next").touch()
    async with asyncio.timeout(10):
        # The log is another process's, which sets no asyncio event.
        while not (  # noqa: ASYNC110
            answers := [entry for entry in acp_fakes._log(tmp_path) if entry.get("id") == "perm-1"]
        ):
            await asyncio.sleep(0.02)
    assert answers[0]["result"] == {"outcome": {"outcome": "selected", "optionId": "no"}}


async def test_a_wake_turn_of_an_agy_that_is_gone_starts_nothing(tmp_path: Path) -> None:
    """A late wake turn must not start another agy with an empty message."""
    session = antigravity.AntigravityChatProvider("not-started")
    config = acp_fakes._config(tmp_path, wake=True, resume_id="s1")
    [event] = await acp_fakes._turn(session, config, "")
    assert event.resume_failed
    assert event.stop_reason == "error"


async def test_a_wake_turn_ends_when_agy_dies(tmp_path: Path, ends: list[BackgroundEnded]) -> None:
    """The user's open question ends with an error, not with a wait."""
    woken = asyncio.Event()
    kept = await _agy_that_asks_late(tmp_path, on_wake=woken.set, on_background_end=ends.extend)
    (tmp_path / "log.jsonl.next").touch()
    await asyncio.wait_for(woken.wait(), 10)
    kept_clis.kept["s1"].proc.kill()
    session = antigravity.AntigravityChatProvider("not-started")
    turn = acp_fakes._turn(session, replace(kept, wake=True, resume_id="s1"), "")
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert events[-1].stop_reason == "error"
    assert "s1" not in kept_clis.kept
