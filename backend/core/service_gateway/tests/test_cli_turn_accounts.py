"""Tests for the account that a host CLI turn, its spare and its subagents use.

A fake provider stands in for Claude Code or Codex and records each session config.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.exceptions import ServiceError
from core.local import cli_accounts
from core.local.chat_providers import registry
from core.local.chat_providers.base import (
    ChatMode,
    SessionConfig,
    TextDelta,
    TurnCompleted,
    UsageLimitReached,
)
from core.local.cli_accounts import FIRST
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.cli_turn import CliTurnSettings
from core.service_gateway.tests.test_cli_turn import _events, _FakeFactory, _never, _program

_OK = _events(TextDelta("ok"), TurnCompleted(resume_id="s-1", stop_reason="end_turn"))
_BOTH = pytest.mark.parametrize("provider", ["claude-code", "codex-cli"])
_HISTORY = [{"role": "user", "content": "earlier text"}]


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use an empty state folder, and a Skynet Claude token that only the first account may get.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: "skynet-token")


def _install(monkeypatch: pytest.MonkeyPatch, provider: str, script: Any = _OK) -> _FakeFactory:
    """Register a fake provider under the id of a real CLI.

    Args:
        monkeypatch: Replaces the registry's providers.
        provider: The provider id.
        script: The turn's events.

    Returns:
        The factory.
    """
    factory = _FakeFactory(script)
    monkeypatch.setattr(factory, "provider_id", provider)
    monkeypatch.setattr(factory, "binary", cli_accounts.VENDORS[provider].binary)
    monkeypatch.setattr(registry, "PROVIDERS", {provider: factory})
    return factory


async def _send(
    provider: str,
    chat: Path | None,
    cwd: Path,
    *,
    events: list[dict[str, Any]] | None = None,
    **turn: Any,
) -> str:
    """Run one turn.

    Args:
        provider: The provider id.
        chat: The chat's folder, or ``None`` for a chat that is not stored.
        cwd: The turn's folder.
        events: Receives the emitted events, or ``None``.
        **turn: The turn settings.

    Returns:
        The reply.
    """
    return await cli_turn.run_host_cli_turn(
        _program(),
        model=f"{provider}/m1",
        cwd=cwd,
        mode=ChatMode.SUPERVISED,
        system_prompt="Be brief.",
        history=_HISTORY,
        fields={"wizard_state": "{}", "user_message": "hi"},
        state_file=chat / "cli-session.json" if chat else None,
        emit=(events if events is not None else []).append,
        approve=_never,
        turn_settings=CliTurnSettings(**turn),
    )


def _configs(factory: _FakeFactory) -> list[SessionConfig]:
    """Return the config of each turn.

    Args:
        factory: The fake provider.

    Returns:
        The configs in order.
    """
    return [config for session in factory.sessions for config in session.configs]


@_BOTH
async def test_only_the_first_account_gets_skynets_claude_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """An added account's turn gets its folder and no token; the first account's turn gets no folder."""
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider, "Work").id
    await _send(provider, tmp_path / "a", tmp_path)
    await _send(provider, tmp_path / "b", tmp_path, account=work)
    first, added = _configs(factory)
    assert first.env == ({"CLAUDE_CODE_OAUTH_TOKEN": "skynet-token"} if provider == "claude-code" else {})
    assert added.env == cli_accounts.folder_env(provider, work)


@_BOTH
async def test_a_switch_starts_a_new_session_with_the_chats_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """The next turn on the same account resumes; a switch does not, and gives the earlier text instead."""
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider, "Work").id
    chat = tmp_path / "chat"
    for account in (None, None, work, None):
        await _send(provider, chat, tmp_path, account=account)
    configs = _configs(factory)
    assert [config.resume_id for config in configs] == [None, "s-1", None, "s-1"]
    prompts = [prompt for session in factory.sessions for prompt in session.prompts]
    assert ["earlier text" in prompt for prompt in prompts] == [True, False, True, False]
    folder = cli_accounts.folder_env(provider, work)
    assert [folder.items() <= config.env.items() for config in configs] == [False, False, True, True]


async def test_a_new_default_does_not_move_a_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The first turn fixes the account of the chat."""
    factory = _install(monkeypatch, "codex-cli")
    work = cli_accounts.add("codex-cli", "Work").id
    await _send("codex-cli", tmp_path / "chat", tmp_path)
    cli_accounts.update("codex-cli", work, default=True)
    await _send("codex-cli", tmp_path / "chat", tmp_path)
    await _send("codex-cli", tmp_path / "new", tmp_path)
    assert [config.env for config in _configs(factory)] == [{}, {}, cli_accounts.folder_env("codex-cli", work)]


async def test_two_chats_run_on_two_accounts_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Two turns that overlap each get their own account."""
    both = asyncio.Barrier(2)

    async def script(_config: SessionConfig, _provider: Any) -> Any:
        """Wait until the other turn runs too.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The turn's end.
        """
        await asyncio.wait_for(both.wait(), 10)
        yield TurnCompleted(resume_id="s-1", stop_reason="end_turn")

    factory = _install(monkeypatch, "claude-code", script)
    ids = [cli_accounts.add("claude-code", name).id for name in ("Work", "Team")]
    await asyncio.gather(*(_send("claude-code", tmp_path / row, tmp_path, account=row) for row in ids))
    used = {config.env["CLAUDE_CONFIG_DIR"] for config in _configs(factory)}
    assert used == {str(cli_accounts.folder("claude-code", row)) for row in ids}


async def test_a_running_turn_blocks_the_removal_of_its_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The folder of a running CLI is not taken away."""
    reasons: list[str] = []

    async def script(config: SessionConfig, _provider: Any) -> Any:
        """Try to remove the account while its turn runs.

        Args:
            config: The turn's config.
            _provider: Unused.

        Yields:
            The turn's end.
        """
        with pytest.raises(cli_accounts.AccountError) as error:
            await cli_accounts.remove("codex-cli", Path(config.env["CODEX_HOME"]).name)
        reasons.append(error.value.reason)
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    _install(monkeypatch, "codex-cli", script)
    work = cli_accounts.add("codex-cli", "Work").id
    await _send("codex-cli", tmp_path / "chat", tmp_path, account=work)
    assert reasons == ["in_use"]


async def test_a_turn_on_a_missing_or_paused_account_starts_no_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The turn fails with a reason and never moves to another account."""
    factory = _install(monkeypatch, "codex-cli")
    cli_accounts.remember("codex-cli", "0" * 32, tmp_path / "chat")
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", tmp_path / "chat", tmp_path)
    assert error.value.code == "agent.cli.account_removed"
    work = cli_accounts.add("codex-cli", "Work").id
    cli_accounts.update("codex-cli", work, paused=True)
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", tmp_path / "new", tmp_path, account=work)
    assert (error.value.code, error.value.params["name"]) == ("agent.cli.account_paused", "Work")
    assert factory.sessions == []


@_BOTH
async def test_a_spare_starts_on_the_drafts_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """A prewarmed CLI has the environment of the turn that takes it."""
    factory = _install(monkeypatch, provider)
    parked: list[SessionConfig] = []

    async def prewarm(config: SessionConfig) -> bool:
        """Record the spare's config.

        Args:
            config: The config.

        Returns:
            True.
        """
        parked.append(config)
        return True

    monkeypatch.setattr(factory, "prewarm", prewarm, raising=False)
    work = cli_accounts.add(provider, "Work").id
    for account in (None, work):
        assert await cli_turn.prewarm_host_cli(f"{provider}/m1", ChatMode.SUPERVISED, CliTurnSettings(account=account))
        await _send(provider, tmp_path / str(account), tmp_path, account=account)
    assert [config.env for config in parked] == [config.env for config in _configs(factory)]
    cli_accounts.update(provider, work, paused=True)
    settings_paused = CliTurnSettings(account=work)
    assert not await cli_turn.prewarm_host_cli(f"{provider}/m1", ChatMode.SUPERVISED, settings_paused)


async def test_a_limit_offers_the_other_accounts_once_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two limit events give one offer, without the paused account; the chat stays on its account."""
    limited = _events(
        UsageLimitReached(4102444800.0),
        UsageLimitReached(None),
        TurnCompleted(resume_id="s-1", stop_reason="end_turn"),
    )
    factory = _install(monkeypatch, "claude-code", limited)
    work = cli_accounts.add("claude-code", "Work").id
    cli_accounts.update("claude-code", cli_accounts.add("claude-code", "Old").id, paused=True)
    events: list[dict[str, Any]] = []
    await _send("claude-code", tmp_path / "chat", tmp_path, events=events)
    [offer] = [event["data"] for event in events if event["event"] == "provider_notice"]
    assert offer["kind"] == "account_limit"
    assert offer["limit"] == {
        "provider": "claude-code",
        "account": {"id": FIRST, "name": ""},
        "others": [{"id": work, "name": "Work"}],
        "resets_at": 4102444800.0,
    }
    assert len(factory.sessions) == 1
    assert cli_accounts.recorded("claude-code", tmp_path / "chat") == FIRST


@pytest.mark.parametrize("subagent", [False, True], ids=["one_account", "subagent"])
async def test_a_limit_with_nothing_to_choose_makes_no_offer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, subagent: bool
) -> None:
    """One account has nothing to offer, and a subagent cannot ask the user."""
    _install(monkeypatch, "codex-cli", _events(UsageLimitReached(), TurnCompleted("s-1", "end_turn")))
    if subagent:
        cli_accounts.add("codex-cli", "Work")
    events: list[dict[str, Any]] = []
    await _send("codex-cli", None if subagent else tmp_path / "chat", tmp_path, events=events, subagent=subagent)
    assert not [event for event in events if event["event"] == "provider_notice"]


async def test_a_subagent_uses_the_account_of_its_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A subagent has no session file; it reads the chat's account and refuses a paused one."""
    factory = _install(monkeypatch, "codex-cli")
    work = cli_accounts.add("codex-cli", "Work").id
    chat = tmp_path / "chat"
    cli_accounts.remember("codex-cli", work, chat)
    await _send("codex-cli", None, tmp_path, account_chat=chat, subagent=True)
    assert _configs(factory)[0].env == cli_accounts.folder_env("codex-cli", work)
    cli_accounts.update("codex-cli", work, paused=True)
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", None, tmp_path, account_chat=chat, subagent=True)
    assert error.value.code == "agent.cli.account_paused"
