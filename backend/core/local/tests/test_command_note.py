"""Test one rule on every CLI adapter: a tag beside a ``/`` command reaches the model, or the user sees it did not."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import dspy
import pytest

from core.local.chat_providers import acp, antigravity, claude, codex, fx, muse, opencode, pi, registry
from core.local.chat_providers.acp_registry import RegistryProviderFactory
from core.local.chat_providers.base import (
    COMMAND_NOTE_REFUSED,
    COMMAND_WITHOUT_HISTORY,
    ChatMode,
    ProviderEvent,
    SessionConfig,
    TurnCompleted,
)
from core.local.tests import (
    test_chat_provider_acp,
    test_chat_provider_claude,
    test_chat_provider_codex,
    test_chat_provider_fx,
    test_chat_provider_muse,
    test_chat_provider_opencode,
    test_chat_provider_pi,
)
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.agent_program import SUBMIT_TOOL

_NOTE = "The user tagged GPT: model codex-cli/gpt. Use the `subagent` tool. Earlier: !`touch a` $(touch b) $1."
_COMMAND = "/review the last commit"
_REGISTRY_AGENT = "acp:demo"
# The session id that the fake ACP agent knows.
_SESSION = "s1"
_HISTORY = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
# These read each text of a message that starts with a command as part of it.
_NO_CHANNEL = {"fx", "antigravity", "kiro", "copilot", _REGISTRY_AGENT}
Log = list[dict[str, Any]]


def _strings(value: Any) -> Iterator[str]:
    """Yield each text in a JSON value.

    Args:
        value: The value.

    Yields:
        The texts.
    """
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def _params(log: Log, method: str) -> list[Any]:
    """Return the parameters of each request with a method.

    Args:
        log: What the fake CLI received.
        method: The JSON-RPC method.

    Returns:
        The parameters.
    """
    return [entry.get("params") for entry in log if entry.get("method") == method]


def _claude_text(log: Log) -> list[Any]:
    """Return what the model of Claude Code reads: the added system prompt and the messages.

    Args:
        log: What the fake CLI received.

    Returns:
        The texts, the system prompt first.
    """
    argv = next(entry["value"] for entry in log if entry["kind"] == "argv")
    sent = [entry["value"] for entry in log if entry["kind"] == "stdin" and entry["value"].get("type") == "user"]
    return [argv[argv.index("--append-system-prompt") + 1], *sent]


def _codex_text(log: Log) -> list[Any]:
    """Return what the model of Codex reads: the thread's instructions, and the review or the turn.

    Codex gives the thread's developer instructions to the reviewer of ``/review`` too.

    Args:
        log: What the fake CLI received.

    Returns:
        The texts, the instructions first.
    """
    threads = _params(log, "thread/start") + _params(log, "thread/resume")
    return [
        *(params.get("developerInstructions") for params in threads),
        *_params(log, "review/start"),
        *_params(log, "turn/start"),
    ]


def _opencode_text(log: Log) -> list[Any]:
    """Return what the model of OpenCode reads: a command, and messages with their system text.

    Args:
        log: What the fake CLI received.

    Returns:
        The request bodies.
    """
    return [
        entry["body"]
        for entry in log
        if str(entry.get("path")).endswith(("/command", "/message", "/prompt_async")) and entry["body"]
    ]


def _pi_text(log: Log) -> list[Any]:
    """Return what the model of Pi reads: the added system prompt and the prompts.

    Args:
        log: What the fake CLI received.

    Returns:
        The texts, the system prompt first.
    """
    return [entry["system_prompt"] for entry in log if entry.get("system_prompt")] + [
        entry["message"] for entry in log if entry.get("type") == "prompt"
    ]


# Per adapter: the fake CLI, the variables that set its log and its scenario, its session class,
# and what its model reads. An ACP agent has no session class here, because its factory makes the session.
_ADAPTERS: dict[str, tuple[str, str, str, Any, Callable[[Log], list[Any]]]] = {
    "claude-code": (
        test_chat_provider_claude.FAKE_CLI,
        "FAKE_LOG",
        "FAKE_SCENARIO",
        claude.ClaudeCodeSession,
        _claude_text,
    ),
    "codex-cli": (
        test_chat_provider_codex._FAKE,
        "FAKE_CODEX_LOG",
        "FAKE_CODEX_SCENARIO",
        codex.CodexChatSession,
        _codex_text,
    ),
    "opencode": (
        test_chat_provider_opencode._FAKE,
        "FAKE_OC_LOG",
        "FAKE_OC_SCENARIO",
        opencode.OpenCodeSession,
        _opencode_text,
    ),
    "pi": (test_chat_provider_pi._FAKE, "FAKE_PI_LOG", "FAKE_PI_SCENARIO", pi.PiChatSession, _pi_text),
    "muse": (
        test_chat_provider_muse._FAKE,
        "FAKE_MUSE_LOG",
        "FAKE_MUSE_SCENARIO",
        muse.MuseChatSession,
        lambda log: _params(log, "turn/start"),
    ),
    "fx": (
        test_chat_provider_fx._FAKE,
        "FAKE_FX_LOG",
        "FAKE_FX_SCENARIO",
        fx.FxChatSession,
        lambda log: _params(log, "session/prompt"),
    ),
    **{
        name: (
            test_chat_provider_acp._FAKE_AGENT,
            "FAKE_LOG",
            "FAKE_SCENARIO",
            None,
            lambda log: _params(log, "session/prompt"),
        )
        for name in ("antigravity", "kiro", "copilot", _REGISTRY_AGENT)
    },
}


class _Session:
    """An adapter's session that starts the fake CLI, or one that cannot resume."""

    def __init__(self, session: Any, env: dict[str, str]) -> None:
        """Bind the adapter's session.

        Args:
            session: The session, or ``None`` for a resume that fails.
            env: The variables of the fake CLI.
        """
        self._session = session
        self._env = env

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Run the turn on the fake CLI.

        Args:
            config: The turn's config.
            prompt: The turn's text.

        Yields:
            The adapter's events.
        """
        if self._session is None:
            yield TurnCompleted(None, stop_reason="error", error="no such session", resume_failed=True)
            return
        async for event in self._session.run_turn(dataclasses.replace(config, env=self._env), prompt):
            yield event

    async def close(self) -> None:
        """End the fake CLI."""
        if self._session is not None:
            await self._session.close()


def _provider(provider_id: str, binary: Path) -> Any:
    """Return the adapter's factory.

    Args:
        provider_id: The adapter.
        binary: The fake CLI.

    Returns:
        The factory.
    """
    if provider_id != _REGISTRY_AGENT:
        return registry.PROVIDERS[provider_id]
    catalog: Any = SimpleNamespace(resolve=AsyncMock(return_value=(str(binary), [], {}, None)))
    return RegistryProviderFactory(catalog, {"id": "demo", "name": "Demo"})


def test_each_adapter_is_in_this_test() -> None:
    """A new adapter must follow the rule too, so it must join the table."""
    adapters = {name for name in registry.PROVIDERS if not name.startswith("acp:")}
    assert adapters | {_REGISTRY_AGENT} == set(_ADAPTERS)


@pytest.mark.parametrize("case", ["first turn", "resumed turn", "after a CLI change", "failed resume"])
@pytest.mark.parametrize("provider_id", list(_ADAPTERS))
async def test_a_tag_beside_a_command_reaches_the_main_model_or_the_user_sees_it(
    provider_id: str, case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note is never part of the command, because a CLI can run a command's text in a shell."""
    fake, log_name, scenario_name, session_class, read_text = _ADAPTERS[provider_id]
    script = tmp_path / "fake-cli"
    script.write_text(f"#!{sys.executable}\n{fake}")
    script.chmod(0o755)
    log = tmp_path / "log.jsonl"
    caps = {"loadSession": True, "sessionCapabilities": {"resume": {}}}
    env = {
        log_name: str(log),
        scenario_name: "text",
        "FAKE_CAPS": json.dumps(caps),
        # Pi and Muse refuse a command that they do not list.
        "FAKE_PI_COMMANDS": json.dumps([{"name": "review", "description": "Review", "source": "prompt"}]),
        "FAKE_MUSE_SKILLS": "review",
    }
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setattr(antigravity.settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda settings: None)
    # The fake agents of ACP and fx send no command list and no late model option here, so a wait gets no answer.
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 0.0)
    monkeypatch.setattr(acp, "_LATE_MODEL_OPTION_SECONDS", 0.0)
    monkeypatch.setattr(fx, "_COMMANDS_SECONDS", 0.0)
    monkeypatch.setattr(claude, "find_claude", lambda: str(script))
    claude_env = {"PATH": os.environ["PATH"], "FAKE_LOG": str(log), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    monkeypatch.setattr(claude, "claude_env", lambda: claude_env)
    provider = _provider(provider_id, script)
    fails = [case == "failed resume"]

    def create() -> _Session:
        """Make the next session of the turn.

        Returns:
            The session.
        """
        if fails.pop() if fails else False:
            return _Session(None, env)
        if session_class is None:
            session = provider.create()
            session._binary = str(script)
        else:
            session = session_class() if provider_id == "claude-code" else session_class(str(script))
        return _Session(session, env)

    factory = SimpleNamespace(
        provider_id=provider_id,
        label=provider.label,
        binary=provider.binary,
        capabilities=provider.capabilities,
        available=lambda: True,
        create=create,
    )
    monkeypatch.setattr(registry, "PROVIDERS", {provider_id: factory})
    work = tmp_path / "work"
    work.mkdir()
    state_file = tmp_path / "chat" / "session"
    state_file.parent.mkdir()
    if case in ("resumed turn", "failed resume"):
        cli_turn._write_resume_id(state_file, provider_id, work, _SESSION)
        # Claude Code resumes only a session whose transcript it finds.
        transcript = tmp_path / "cfg" / "projects" / "work" / f"{_SESSION}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("")
    shown: list[dict[str, Any]] = []
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
    program: Any = SimpleNamespace(tools={SUBMIT_TOOL: submit}, owed=None)

    await cli_turn.run_host_cli_turn(
        program,
        model=f"{provider_id}/{'opencode/big-pickle' if provider_id == 'opencode' else 'default'}",
        cwd=work,
        mode=ChatMode.FULL_ACCESS,
        system_prompt=f"rules\n\n{_NOTE}",
        history=[] if case == "first turn" else _HISTORY,
        fields={"user_message": _COMMAND},
        state_file=state_file,
        emit=shown.append,
        approve=AsyncMock(),
        command_note=_NOTE,
        keep_alive=False,
    )

    texts = list(_strings(read_text([json.loads(line) for line in log.read_text().splitlines()])))
    received = "\n".join(texts)
    replayed = case in ("after a CLI change", "failed resume")
    refused = provider_id in _NO_CHANNEL
    assert (_NOTE in received) == (not refused)
    notices = [event["data"]["message"] for event in shown if event["event"] == "provider_notice"]
    assert (COMMAND_NOTE_REFUSED.message in notices) == refused
    assert not [text for text in texts if _NOTE in text and _COMMAND.removeprefix("/review ") in text]
    assert "the last commit" in received
    # A command must be the whole message, so a new session gets the earlier messages with the next one.
    assert "<conversation>" not in received
    assert (COMMAND_WITHOUT_HISTORY.message in notices) == replayed
    stored = cli_turn.read_cli_file(state_file)
    assert stored is not None
    assert (stored.get("owes_history") is True) == replayed
