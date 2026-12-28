"""Tests for the account that a host CLI turn, its spare and its subagents use.

A fake provider stands in for Claude Code or Codex and records each session config.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from core.config import settings
from core.exceptions import ServiceError
from core.i18n import t_locale
from core.local import cli_accounts
from core.local.chat_providers import claude, registry
from core.local.chat_providers.base import (
    ChatMode,
    ProviderEvent,
    ProviderModel,
    SessionConfig,
    TextDelta,
    TurnCompleted,
    UsageLimitReached,
)
from core.local.cli_accounts import FIRST
from core.local.tests.test_cli_accounts import pause
from core.models import ModelConfig
from core.service_gateway.agents import attachment_sandbox, chat_stop, cli_turn, generalist
from core.service_gateway.agents.cli_turn import CliTurnSettings
from core.service_gateway.agents.feedback import FeedbackTarget
from core.service_gateway.tests.test_cli_turn import _events, _FakeFactory, _FakeProvider, _never, _program

_OK = _events(TextDelta("ok"), TurnCompleted(resume_id="s-1", stop_reason="end_turn"))
_BOTH = pytest.mark.parametrize("provider", ["claude-code", "codex-cli"])
_HISTORY = [{"role": "user", "content": "earlier text"}]


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use an empty state folder, a Skynet Claude token for the first account only, and signed-in accounts.

    Claude in Chrome is off, so that a test does not depend on the browsers of the computer that runs it.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: "skynet-token")
    monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, _account: True)
    monkeypatch.setattr(cli_turn, "chrome_on", lambda: False)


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
    conversation_id: str | None = None,
    mode: ChatMode = ChatMode.SUPERVISED,
    **turn: Any,
) -> str:
    """Run one turn.

    Args:
        provider: The provider id.
        chat: The chat's folder, or ``None`` for a chat that is not stored.
        cwd: The turn's folder.
        events: Receives the emitted events, or ``None``.
        conversation_id: The stored chat, or ``None``.
        mode: The chat mode.
        **turn: The turn settings.

    Returns:
        The reply.
    """
    return await cli_turn.run_host_cli_turn(
        _program(),
        model=f"{provider}/m1",
        cwd=cwd,
        mode=mode,
        system_prompt="Be brief.",
        history=_HISTORY,
        fields={"wizard_state": "{}", "user_message": "hi"},
        state_file=chat / "cli-session.json" if chat else None,
        conversation_id=conversation_id,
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
    work = cli_accounts.add(provider).id
    await _send(provider, tmp_path / "a", tmp_path)
    await _send(provider, tmp_path / "b", tmp_path, account=work)
    first, added = _configs(factory)
    assert first.env == ({"CLAUDE_CODE_OAUTH_TOKEN": "skynet-token"} if provider == "claude-code" else {})
    assert added.env == cli_accounts.folder_env(provider, work)


async def test_a_turn_on_an_added_fx_account_keeps_off_the_shared_keychain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The turn gets the account's folder and the variable that keeps its sign-in there; the first account gets none."""
    factory = _install(monkeypatch, "fx")
    work = cli_accounts.add("fx").id
    await _send("fx", tmp_path / "a", tmp_path)
    await _send("fx", tmp_path / "b", tmp_path, account=work)
    folder = str(cli_accounts.folder("fx", work))
    assert [config.env for config in _configs(factory)] == [{}, {"FX_HOME": folder, "FX_DISABLE_KEYCHAIN": "1"}]


@_BOTH
async def test_a_switch_starts_a_new_session_with_the_chats_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """The next turn on the same account resumes; a switch does not, and gives the earlier text instead."""
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider).id
    chat = tmp_path / "chat"
    for account in (None, None, work, None):
        await _send(provider, chat, tmp_path, account=account)
    configs = _configs(factory)
    assert [config.resume_id for config in configs] == [None, "s-1", None, "s-1"]
    prompts = [prompt for session in factory.sessions for prompt in session.prompts]
    assert ["earlier text" in prompt for prompt in prompts] == [True, False, True, False]
    folder = cli_accounts.folder_env(provider, work)
    assert [folder.items() <= config.env.items() for config in configs] == [False, False, True, True]


@pytest.mark.parametrize("rewind", [False, True])
async def test_a_switch_ends_the_old_cli_before_the_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rewind: bool
) -> None:
    """The old session ends once, with its reason, and the new turn starts after that."""
    steps: list[Any] = []

    async def script(config: SessionConfig, _provider: Any) -> Any:
        """Record the sessions that the turn gets.

        Args:
            config: The turn's config.
            _provider: Unused.

        Yields:
            The turn's end.
        """
        steps.append((config.resume_id, "turn"))
        yield TurnCompleted(resume_id="s-1", stop_reason="end_turn")

    monkeypatch.setattr(cli_turn, "end_session", lambda session, reason=None: steps.append((session, reason)))
    # The fake CLI declares no rollback.
    monkeypatch.setattr(cli_turn, "rollback_refused", lambda *_args: False)
    _install(monkeypatch, "claude-code", script)
    work = cli_accounts.add("claude-code").id
    for account in (None, None, work):
        await _send("claude-code", tmp_path / "chat", tmp_path, account=account, rewind=rewind and account == work)
    reason = "chat_rewound" if rewind else "settings_changed"
    assert steps == [(None, "turn"), ("s-1", "turn"), ("s-1", reason), (None, "turn")]


async def test_a_switch_whose_turn_fails_first_still_ends_the_old_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chat left the session, so no CLI of it stays up when the new account is not stored."""
    ended: list[tuple[str, str | None]] = []
    monkeypatch.setattr(cli_turn, "end_session", lambda session, reason=None: ended.append((session, reason)))
    _install(monkeypatch, "claude-code")
    work = cli_accounts.add("claude-code").id
    await _send("claude-code", tmp_path / "chat", tmp_path)

    def fail(*_args: Any) -> None:
        """Fail as a full disk does.

        Args:
            *_args: Unused.

        Raises:
            OSError: Always.
        """
        raise OSError("disk full")

    monkeypatch.setattr(cli_accounts, "remember", fail)
    with pytest.raises(OSError, match="disk full"):
        await _send("claude-code", tmp_path / "chat", tmp_path, account=work)
    assert ended == [("s-1", "settings_changed")]


async def test_a_new_default_does_not_move_a_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The first turn fixes the account of the chat."""
    factory = _install(monkeypatch, "codex-cli")
    work = cli_accounts.add("codex-cli").id
    await _send("codex-cli", tmp_path / "chat", tmp_path)
    cli_accounts.reorder("codex-cli", [work, FIRST])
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
    ids = [cli_accounts.add("claude-code").id for _ in range(2)]
    await asyncio.gather(*(_send("claude-code", tmp_path / row, tmp_path, account=row) for row in ids))
    used = {config.env["CLAUDE_CONFIG_DIR"] for config in _configs(factory)}
    assert used == {str(cli_accounts.folder("claude-code", row)) for row in ids}


async def test_a_turn_on_a_missing_or_paused_account_starts_no_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The turn fails with a reason and never moves to another account."""
    factory = _install(monkeypatch, "codex-cli")
    cli_accounts.remember("codex-cli", "0" * 32, tmp_path / "chat")
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", tmp_path / "chat", tmp_path)
    assert error.value.code == "agent.cli.account_removed"
    work = cli_accounts.add("codex-cli").id
    cli_accounts.keep_email("codex-cli", work, "work@example.com")
    pause("codex-cli", work)
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", tmp_path / "new", tmp_path, account=work)
    assert (error.value.code, error.value.params["name"]) == ("agent.cli.account_paused", "work@example.com")
    assert "@" not in str(error.value)
    assert factory.sessions == []


@pytest.mark.parametrize("off", ["first", "added", "neither"])
async def test_auto_follows_the_settings_of_the_chats_own_claude_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, off: str
) -> None:
    """``disableAutoMode`` of one account ends Auto there only: in the turn, its spare, the driver and the menu."""
    first_folder = tmp_path / "first"
    first_folder.mkdir()
    work = cli_accounts.add("claude-code").id
    folders = {"first": first_folder, "added": cli_accounts.folder("claude-code", work)}
    if off in folders:
        (folders[off] / "settings.json").write_text('{"disableAutoMode": "disable"}')
    monkeypatch.setattr(claude, "claude_env", lambda: {"CLAUDE_CONFIG_DIR": str(first_folder)})
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path / "managed")
    parked: list[ChatMode] = []
    driven: list[str] = []
    sessions = _FakeFactory(_OK)

    async def prewarm(config: SessionConfig) -> bool:
        """Record the spare's mode.

        Args:
            config: The spare's config.

        Returns:
            True.
        """
        parked.append(config.mode)
        return True

    async def models(_folder: dict[str, str] | None = None) -> list[ProviderModel]:
        """List one model.

        Args:
            _folder: Unused.

        Returns:
            The model.
        """
        return [ProviderModel("m1", "Model")]

    async def drive(**kwargs: Any) -> str:
        """Record the driver's chat mode.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The reply.
        """
        driven.append(kwargs["trust_mode"])
        return "ok"

    real = claude.PROVIDER
    for name, fake in {
        "available": lambda: True,
        "create": sessions.create,
        "prewarm": prewarm,
        "list_models": models,
        "list_account_models": models,
    }.items():
        monkeypatch.setattr(real, name, fake)
    monkeypatch.setattr(registry, "PROVIDERS", {"claude-code": real})
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)

    listed: list[bool] = []
    for account in (FIRST, work):
        turn = CliTurnSettings(account=account)
        await _send("claude-code", tmp_path / account, tmp_path, account=account, mode=ChatMode.AUTO)
        assert await cli_turn.prewarm_host_cli("claude-code/m1", ChatMode.AUTO, turn)
        async for _event in generalist.run_generalist_agent(
            wizard_state={},
            chat_history=[],
            user_message="hi",
            model_config=ModelConfig(name="claude-code/m1"),
            trust_mode="auto",
            cli_settings=turn,
            command_variables=True,
        ):
            pass
        rows, _ = await registry.host_cli_listing(None, account, "claude-code")
        listed.append("auto_review" in rows[0]["capabilities"])

    expected = [ChatMode.SUPERVISED if off == name else ChatMode.AUTO for name in ("first", "added")]
    assert [config.mode for config in _configs(sessions)] == expected
    assert parked == expected
    assert driven == [mode.value for mode in expected]
    assert listed == [mode is ChatMode.AUTO for mode in expected]


async def test_the_driver_reads_auto_from_the_account_that_the_chat_keeps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stored chat with no new pick uses its own account, and a removed account never runs Auto."""
    work = cli_accounts.add("claude-code").id
    monkeypatch.setattr(claude, "claude_env", lambda: {"CLAUDE_CONFIG_DIR": str(tmp_path / "first")})
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path / "managed")
    monkeypatch.setattr(registry, "PROVIDERS", {"claude-code": claude.PROVIDER})
    chat = tmp_path / "chat"
    cli_accounts.remember("claude-code", work, chat)

    def mode() -> ChatMode:
        """Return the mode of the chat's next turn.

        Returns:
            The mode.
        """
        return cli_turn.account_chat_mode("claude-code/m1", ChatMode.AUTO, None, chat)

    assert mode() is ChatMode.AUTO
    (cli_accounts.folder("claude-code", work) / "settings.json").write_text('{"disableAutoMode": "disable"}')
    assert mode() is ChatMode.SUPERVISED
    cli_accounts.remember("claude-code", "0" * 32, chat)
    assert mode() is ChatMode.SUPERVISED


async def test_a_turn_gives_the_driver_the_chats_folder_for_auto(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chat's account has no Auto and the default has it, so the turn of that chat asks first."""
    work = cli_accounts.add("claude-code").id
    (cli_accounts.folder("claude-code", work) / "settings.json").write_text('{"disableAutoMode": "disable"}')
    monkeypatch.setattr(claude, "claude_env", lambda: {"CLAUDE_CONFIG_DIR": str(tmp_path / "first")})
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path / "managed")
    monkeypatch.setattr(registry, "PROVIDERS", {"claude-code": claude.PROVIDER})
    cli_accounts.remember("claude-code", work, attachment_sandbox.local_workspace("on-work"))
    driven: list[str] = []

    async def drive(**kwargs: Any) -> str:
        """Record the driver's chat mode.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The reply.
        """
        driven.append(kwargs["trust_mode"])
        return "ok"

    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    for chat in ("on-work", "other"):
        async for _event in generalist.run_generalist_agent(
            wizard_state={},
            chat_history=[],
            user_message="hi",
            model_config=ModelConfig(name="claude-code/m1"),
            trust_mode="auto",
            feedback_target=FeedbackTarget(create_engine("sqlite://"), "alice", chat, None),
            command_variables=True,
        ):
            pass
    assert driven == [ChatMode.SUPERVISED.value, ChatMode.AUTO.value]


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
    work = cli_accounts.add(provider).id
    for account in (None, work):
        assert await cli_turn.prewarm_host_cli(f"{provider}/m1", ChatMode.SUPERVISED, CliTurnSettings(account=account))
        await _send(provider, tmp_path / str(account), tmp_path, account=account)
    assert [config.env for config in parked] == [config.env for config in _configs(factory)]
    pause(provider, work)
    settings_paused = CliTurnSettings(account=work)
    assert not await cli_turn.prewarm_host_cli(f"{provider}/m1", ChatMode.SUPERVISED, settings_paused)


async def test_a_limit_offers_the_other_accounts_once_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two limit events give one offer, without the paused and limited accounts; the turn stays on its account."""
    limited = _events(
        UsageLimitReached(4102444800.0),
        UsageLimitReached(None),
        TurnCompleted(resume_id="s-1", stop_reason="end_turn"),
    )
    factory = _install(monkeypatch, "claude-code", limited)
    work = cli_accounts.add("claude-code").id
    cli_accounts.keep_email("claude-code", work, "work@example.com")
    pause("claude-code", cli_accounts.add("claude-code").id)
    cli_accounts.mark_limited("claude-code", cli_accounts.add("claude-code").id, None)
    events: list[dict[str, Any]] = []
    await _send("claude-code", tmp_path / "chat", tmp_path, events=events)
    [offer] = [event["data"] for event in events if event["event"] == "provider_notice"]
    assert offer["kind"] == "account_limit"
    assert offer["limit"].pop("id")
    assert offer["limit"] == {
        "provider": "claude-code",
        "account": {"id": FIRST},
        "others": [{"id": work}],
        "resets_at": 4102444800.0,
    }
    assert len(factory.sessions) == 1
    assert cli_accounts.recorded("claude-code", tmp_path / "chat") == FIRST
    # The next new chat goes to the account that can work.
    assert cli_accounts.choose("claude-code", None, tmp_path / "new").id == work


@pytest.mark.parametrize("provider", ["pi", "opencode"])
async def test_a_limit_of_an_added_pi_or_opencode_account_offers_the_first_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """The turn runs on the account's own folder, and its limit offers the other account."""
    factory = _install(
        monkeypatch, provider, _events(UsageLimitReached(4102444800.0), TurnCompleted("s-1", "end_turn"))
    )
    work = cli_accounts.add(provider).id
    events: list[dict[str, Any]] = []
    await _send(provider, tmp_path / "chat", tmp_path, events=events, account=work)
    assert _configs(factory)[0].env == cli_accounts.folder_env(provider, work)
    [offer] = [event["data"]["limit"] for event in events if event["event"] == "provider_notice"]
    assert (offer["account"], offer["others"]) == ({"id": work}, [{"id": FIRST}])
    assert cli_accounts.find(provider, work).limited
    assert not cli_accounts.find(provider, FIRST).limited


@pytest.mark.parametrize("later_first", [False, True])
@pytest.mark.parametrize("others", [0, 1])
async def test_each_limit_of_a_turn_is_saved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, others: int, later_first: bool
) -> None:
    """The 5-hour and the 7-day limit can come in one turn; the later reset counts, with one offer at most.

    Args:
        monkeypatch: The patcher.
        tmp_path: A temp folder.
        others: The number of other accounts.
        later_first: Whether the event of the later reset comes first.
    """
    soon, late = time.time() + 18_000, time.time() + 600_000
    resets = (late, soon) if later_first else (soon, late)
    limits = [UsageLimitReached(at) for at in resets]
    _install(monkeypatch, "claude-code", _events(*limits, TurnCompleted("s-1", "end_turn")))
    for _ in range(others):
        cli_accounts.add("claude-code")
    events: list[dict[str, Any]] = []
    await _send("claude-code", tmp_path / "chat", tmp_path, events=events)
    assert len([event for event in events if event["event"] == "provider_notice"]) == others
    assert cli_accounts.find("claude-code", FIRST).limited_until == late


async def test_a_limit_of_one_model_moves_only_its_chat_and_never_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chat gets an offer, new chats stay, and the second account at the same limit offers no way back."""
    reached = UsageLimitReached(time.time() + 600_000, "seven_day_opus")
    _install(monkeypatch, "claude-code", _events(reached, TurnCompleted("s-1", "end_turn")))
    work = cli_accounts.add("claude-code").id
    offers = []
    for account in (FIRST, work):
        events: list[dict[str, Any]] = []
        await _send("claude-code", tmp_path / "chat", tmp_path, events=events, account=account)
        offers.append([event["data"]["limit"]["others"] for event in events if event["event"] == "provider_notice"])
    assert offers == [[[{"id": work}]], []]
    assert cli_accounts.choose("claude-code", None, tmp_path / "new").id == FIRST
    assert [row.limited for row in cli_accounts.accounts("claude-code")] == [False, False]


@pytest.mark.parametrize("subagent", [False, True], ids=["one_account", "subagent"])
async def test_a_limit_with_nothing_to_choose_makes_no_offer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, subagent: bool
) -> None:
    """One account has nothing to offer, and a subagent only marks its account as limited."""
    _install(monkeypatch, "codex-cli", _events(UsageLimitReached(), TurnCompleted("s-1", "end_turn")))
    if subagent:
        cli_accounts.add("codex-cli")
    events: list[dict[str, Any]] = []
    await _send("codex-cli", None if subagent else tmp_path / "chat", tmp_path, events=events, subagent=subagent)
    assert not [event for event in events if event["event"] == "provider_notice"]
    assert cli_accounts.find("codex-cli", FIRST).limited


async def test_a_subagent_uses_the_account_of_its_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A subagent has no session file; it reads the chat's account and refuses a paused one."""
    factory = _install(monkeypatch, "codex-cli")
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    cli_accounts.remember("codex-cli", work, chat)
    await _send("codex-cli", None, tmp_path, account_chat=chat, subagent=True)
    assert _configs(factory)[0].env == cli_accounts.folder_env("codex-cli", work)
    pause("codex-cli", work)
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", None, tmp_path, account_chat=chat, subagent=True)
    assert error.value.code == "agent.cli.account_paused_unknown"


async def test_a_subagent_never_takes_the_default_for_a_pick_that_is_not_known(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The composer sends an empty pick for a moved chat whose account it could not read."""
    factory = _install(monkeypatch, "codex-cli")
    cli_accounts.add("codex-cli")
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", None, tmp_path, account="", account_chat=tmp_path / "chat", subagent=True)
    assert error.value.code == "agent.cli.account_choice_unreadable"
    assert factory.sessions == []


@_BOTH
async def test_a_helper_with_its_own_session_follows_the_chats_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """A helper resumes its session on the chat's account; after a switch it starts a new one with its history."""
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider).id
    chat = tmp_path / "chat"
    helper = cli_turn.helper_session_file(chat / "cli-session.json", "h1", 0)
    restarts: list[int] = []
    stored: list[str] = []
    cli_accounts.remember(provider, FIRST, chat)
    for task, account in enumerate((FIRST, FIRST, work, work)):
        cli_accounts.remember(provider, account, chat)
        await cli_turn.run_host_cli_turn(
            _program(),
            model=f"{provider}/m1",
            cwd=tmp_path,
            mode=ChatMode.SUPERVISED,
            system_prompt="Be brief.",
            history=_HISTORY,
            fields={"wizard_state": "{}", "user_message": "hi"},
            state_file=helper,
            emit=lambda _event: None,
            approve=_never,
            turn_settings=CliTurnSettings(account_chat=chat, subagent=True),
            keep_alive=False,
            keep_session=True,
            on_restart=lambda task=task: restarts.append(task),
        )
        stored.append(json.loads(helper.read_text(encoding="utf-8"))["account"])
    configs = _configs(factory)
    folder = cli_accounts.folder_env(provider, work)
    assert [folder.items() <= config.env.items() for config in configs] == [False, False, True, True]
    assert [config.resume_id for config in configs] == [None, "s-1", None, "s-1"]
    assert restarts == [0, 2]
    assert stored == ["default", "default", work, work]
    # Only the user sets an account, and only in the chat's own folder.
    assert not (helper.parent / "cli-accounts.json").exists()


async def test_a_helper_with_its_own_session_refuses_a_damaged_choice_of_the_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The helper's own folder has no choice, so the chat's unreadable one must stop it, not the default."""
    factory = _install(monkeypatch, "claude-code")
    cli_accounts.add("claude-code")
    chat = tmp_path / "chat"
    content = _damage(chat / "cli-accounts.json")
    with pytest.raises(ServiceError) as error:
        await _send("claude-code", chat / "helpers" / "h1", tmp_path, account_chat=chat, subagent=True)
    assert error.value.code == "agent.cli.account_choice_unreadable"
    assert factory.sessions == []
    assert (chat / "cli-accounts.json").read_bytes() == content


def _damage(path: Path) -> bytes:
    """Break a JSON file in the way a full disk does.

    Args:
        path: The file; its folder is made when it is missing.

    Returns:
        The file's new content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"codex-cli": ')
    return path.read_bytes()


@_BOTH
@pytest.mark.parametrize(
    ("damaged", "code"),
    [
        ("state/cli-accounts/accounts.json", "agent.cli.accounts_unreadable"),
        ("chat/cli-accounts.json", "agent.cli.account_choice_unreadable"),
        ("chat/cli-session.json", "agent.cli.account_choice_unreadable"),
    ],
)
async def test_a_damaged_file_starts_no_cli_and_stays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, damaged: str, code: str
) -> None:
    """Skynet cannot know who pays, so it names the file problem and changes nothing."""
    factory = _install(monkeypatch, provider)
    cli_accounts.add(provider)
    content = _damage(tmp_path / damaged)
    with pytest.raises(ServiceError) as error:
        await _send(provider, tmp_path / "chat", tmp_path)
    assert error.value.code == code
    assert factory.sessions == []
    assert (tmp_path / damaged).read_bytes() == content


@pytest.mark.parametrize("name", ["cli-accounts.json", "cli-session.json"])
async def test_a_pick_repairs_a_chat_with_a_damaged_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """The pick starts a new session, the damaged file stays under a new name, and the other CLI still asks."""
    factory = _install(monkeypatch, "codex-cli")
    work = cli_accounts.add("codex-cli").id
    chat = tmp_path / "chat"
    content = _damage(chat / name)
    await _send("codex-cli", chat, tmp_path, account=work)
    [config] = _configs(factory)
    assert (config.resume_id, config.env) == (None, cli_accounts.folder_env("codex-cli", work))
    [kept] = chat.glob("*.damaged-*.json")
    assert kept.read_bytes() == content
    assert cli_accounts.recorded("codex-cli", chat) == work
    with pytest.raises(cli_accounts.AccountError, match="chat_unreadable"):
        cli_accounts.choose("claude-code", None, chat)


@_BOTH
@pytest.mark.parametrize(
    ("fault", "code"), [("folder", "agent.cli.account_removed"), ("login", "agent.cli.account_signed_out_unknown")]
)
async def test_a_refused_switch_leaves_the_chat_as_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, fault: str, code: str
) -> None:
    """The session and the choice change only after the target account is known to work."""
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider).id
    chat = tmp_path / "chat"
    await _send(provider, chat, tmp_path)
    before = {path.name: path.read_bytes() for path in chat.iterdir()}
    if fault == "folder":
        cli_accounts.folder(provider, work).rmdir()
    else:
        monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, account: account != work)
    with pytest.raises(ServiceError) as error:
        await _send(provider, chat, tmp_path, account=work)
    assert error.value.code == code
    if fault == "login":
        # The account has no known email, so its text has no place for a name.
        label = registry.PROVIDERS[provider].label
        assert error.value.params == {"cli": label, "provider": provider, "account": work}
    assert {path.name: path.read_bytes() for path in chat.iterdir()} == before
    await _send(provider, chat, tmp_path)
    assert [config.resume_id for config in _configs(factory)] == [None, "s-1"]


@_BOTH
@pytest.mark.parametrize("answer", [False, True, None, cli_accounts.AccountError("not_installed")])
async def test_a_failed_turn_names_the_signed_out_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, answer: bool | cli_accounts.AccountError | None
) -> None:
    """Only a clear "signed out" replaces the CLI's own text, which would tell the user a wrong command."""
    failed = _events(TurnCompleted(resume_id=None, stop_reason="error", error="Please run /login"))
    _install(monkeypatch, provider, failed)
    work = cli_accounts.add(provider).id
    cli_accounts.keep_email(provider, work, "work@example.com")
    cli_accounts.remember(provider, work, tmp_path / "chat")

    def status(_provider: str, _account: str) -> bool | None:
        """Answer as the vendor's status command.

        Args:
            _provider: Unused.
            _account: Unused.

        Returns:
            The answer.
        """
        if isinstance(answer, cli_accounts.AccountError):
            raise answer
        return answer

    monkeypatch.setattr(cli_accounts, "signed_in", status)
    with pytest.raises(ServiceError) as error:
        await _send(provider, tmp_path / "chat", tmp_path)
    if answer is False:
        assert (error.value.code, error.value.params["name"]) == ("agent.cli.account_signed_out", "work@example.com")
        # Only the params, for the local UI, name the account: the text can reach the chat and the logs.
        assert "@" not in str(error.value)
        assert {"provider": provider, "account": work}.items() <= error.value.params.items()
    else:
        assert "Please run /login" in str(error.value)
        assert error.value.code is None


@_BOTH
@pytest.mark.parametrize("added", [False, True])
@pytest.mark.parametrize("signed_out", [False, True])
async def test_a_typed_sign_out_names_the_account_and_runs_no_status_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, added: bool, signed_out: bool
) -> None:
    """The CLI's own typed answer is enough. The first account keeps the CLI's text, and no account name."""
    asked: list[str] = []
    failed = _events(TurnCompleted(None, "error", "no login", signed_out=signed_out))
    _install(monkeypatch, provider, failed)
    account = cli_accounts.add(provider).id if added else FIRST
    cli_accounts.keep_email(provider, account, "work@example.com" if added else "")
    cli_accounts.remember(provider, account, tmp_path / "chat")
    monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, asks: asked.append(asks) or True)
    with pytest.raises(ServiceError) as error:
        await _send(provider, tmp_path / "chat", tmp_path)
    ids = {"provider": provider, "account": account}
    if not signed_out:
        assert error.value.code is None
    elif added:
        label = registry.PROVIDERS[provider].label
        assert (error.value.code, error.value.params) == (
            "agent.cli.account_signed_out",
            {"cli": label, "name": "work@example.com", **ids},
        )
    else:
        assert (error.value.code, error.value.params) == ("agent.cli.account_signed_out", ids)
        assert str(error.value).endswith("could not answer: no login")
    # Without the typed answer an added account keeps its one status command.
    assert asked == ([account] if added and not signed_out else [])


async def test_a_limit_with_an_unreadable_list_makes_no_offer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The turn ends as usual; there is no account to name."""

    async def script(_config: SessionConfig, _provider: Any) -> Any:
        """Reach the limit after the list breaks.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The limit and the turn's end.
        """
        _damage(tmp_path / "state/cli-accounts/accounts.json")
        yield UsageLimitReached()
        yield TurnCompleted("s-1", "end_turn")

    _install(monkeypatch, "codex-cli", script)
    cli_accounts.add("codex-cli")
    events: list[dict[str, Any]] = []
    await _send("codex-cli", tmp_path / "chat", tmp_path, events=events)
    assert not [event for event in events if event["event"] == "provider_notice"]


async def test_a_paused_account_with_no_email_has_its_own_text(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The text for a known email must not show an empty name, or "Unknown" in its place."""
    _install(monkeypatch, "codex-cli")
    cli_accounts.reorder("codex-cli", [cli_accounts.add("codex-cli").id, FIRST])
    pause("codex-cli", FIRST)
    with pytest.raises(ServiceError) as error:
        await _send("codex-cli", tmp_path / "chat", tmp_path, account=FIRST)
    assert error.value.code == "agent.cli.account_paused_unknown"
    assert set(error.value.params) == {"cli"}


@pytest.mark.parametrize("key", ["agent.cli.account_paused", "agent.cli.account_signed_out"])
def test_every_language_has_its_own_text_for_an_account_with_no_email(key: str) -> None:
    """A language without the text would show the English or Hebrew one.

    Args:
        key: The code of the text for a known email.
    """
    locales = [
        "ar",
        "de",
        "en",
        "es",
        "fa",
        "fr",
        "he",
        "hi",
        "it",
        "ja",
        "ko",
        "pt",
        "ru",
        "tr",
        "uk",
        "yue",
        "zh-Hans",
    ]
    texts = {t_locale(locale, f"{key}_unknown", cli="Codex") for locale in locales}
    assert len(texts) == len(locales)
    assert all("Codex" in text and "{" not in text for text in texts)


@_BOTH
async def test_a_turn_that_raises_names_the_signed_out_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """A CLI that breaks because its account is signed out gives that reason."""

    async def broken(*_: Any) -> Any:
        """Fail before the first event."""
        raise RuntimeError("cli died")
        yield

    _install(monkeypatch, provider, broken)
    work = cli_accounts.add(provider).id
    cli_accounts.keep_email(provider, work, "work@example.com")
    monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, _account: False)
    with pytest.raises(ServiceError) as error:
        await _send(provider, tmp_path / "chat", tmp_path, account=work)
    assert (error.value.code, error.value.params["name"]) == ("agent.cli.account_signed_out", "work@example.com")


@_BOTH
async def test_a_delete_stops_a_chat_on_an_added_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    """The one stop of a deleted chat ends the turn and its helper, or the kept CLI, of an added account.

    The folder with the chat's account goes and stays gone, and another chat on the account stays as it is.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    ended: list[str] = []
    monkeypatch.setattr(cli_turn, "end_session", ended.append)
    factory = _install(monkeypatch, provider)
    work = cli_accounts.add(provider).id
    chat, other = (attachment_sandbox.local_workspace(name) for name in ("deleted-chat", "other-chat"))
    for folder in (chat, other):
        await _send(provider, folder, tmp_path, conversation_id=folder.name, account=work)
    assert cli_accounts.recorded(provider, chat) == work
    started, interrupted = asyncio.Semaphore(0), asyncio.Event()

    async def script(_config: SessionConfig, _session: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Run until the interrupt."""
        started.release()
        await interrupted.wait()
        yield TurnCompleted(resume_id="s-1", stop_reason="interrupted")

    async def interrupt(_session: _FakeProvider) -> None:
        """Let the script end."""
        interrupted.set()

    monkeypatch.setattr(_FakeProvider, "interrupt", interrupt)
    factory.script = script
    turns = [
        asyncio.create_task(_send(provider, chat, tmp_path, conversation_id=chat.name)),
        asyncio.create_task(
            _send(provider, None, tmp_path, conversation_id=chat.name, account_chat=chat, subagent=True)
        ),
    ]
    for _ in turns:
        await asyncio.wait_for(started.acquire(), 5)
    folder_env = cli_accounts.folder_env(provider, work)
    assert [config.env for config in _configs(factory)] == [folder_env] * 4
    await asyncio.to_thread(chat_stop.stop_deleted_chat, chat.name)
    for turn in turns:
        with pytest.raises(cli_turn.TurnInterruptedError):
            await asyncio.wait_for(turn, 5)
    # A turn that starts late must not make the folder again with its account choice.
    shutil.rmtree(chat, ignore_errors=True)
    with pytest.raises(cli_turn.TurnInterruptedError):
        await _send(provider, chat, tmp_path, conversation_id=chat.name, account=work)
    assert not chat.exists()
    assert cli_accounts.recorded(provider, other) == work
    # The other chat has no running turn, only the CLI that its turn kept.
    ended.clear()
    await asyncio.to_thread(chat_stop.stop_deleted_chat, other.name)
    assert ended == ["s-1"]
