"""Tests for what each engine turn carries: its account, its options, the account rule, and Skynet's own gate."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ... import cli_settings
from ...cli_accounts import AccountError
from .. import turns
from ..accounts import EngineAccount
from ..client import T3RefusedError
from .test_turns import CLAUDE, _chat

SECOND = EngineAccount("claude-code", "second", "claude_second")
CHOICE = {"account": SECOND.engine_id, "model": "opus", "options": {"contextWindow": "1m"}}
APPROVAL = {"id": "a1", "tool": "mcp__skynet-0123456789abcdef__submit_job", "arguments": {"name": "x"}}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Give the turns a fake engine that records each call.

    Args:
        monkeypatch: Pytest's patcher.

    Returns:
        The calls: group, method and arguments.
    """
    made: list[tuple[Any, ...]] = []

    async def call(group: str, method: str, *args: Any) -> Any:
        """Record a call and answer the reads."""
        made.append((group, method, *args))
        return {"threads.list": [_chat()]}.get(f"{group}.{method}")

    client = SimpleNamespace(call=call)
    ready = SimpleNamespace(client=lambda: client, status=lambda: {"state": "ready", "message": None})
    monkeypatch.setattr(turns, "get_engine", lambda: ready)
    monkeypatch.setattr(turns, "sync", AsyncMock(return_value=[CLAUDE, SECOND]))
    monkeypatch.setattr(turns, "open_worktree", AsyncMock())
    # The real one listens until the app stops, so the next app in this process would wait for it.
    monkeypatch.setattr(turns, "tool_server_for", AsyncMock(return_value=None))
    monkeypatch.setattr(turns.EngineRun, "start", AsyncMock())
    return made


@pytest.mark.parametrize("delivery", [None, "queue"])
async def test_a_turn_reaches_the_engine_with_its_account_and_options(
    calls: list[tuple[Any, ...]], delivery: str | None
) -> None:
    """A follow-up and a queued message change the chat to the picked account and options first."""
    await turns.open_turn(
        "user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello", model=CHOICE, delivery=delivery)
    )
    assert any(CHOICE in call[2:] or {"model": CHOICE} in call[2:] for call in calls), calls


async def test_a_new_chat_starts_with_the_account_and_options(calls: list[tuple[Any, ...]]) -> None:
    """The first message creates the chat with the picked account and options."""
    await turns.open_turn(
        "user", turns.EngineTurn(chat_id="new", message_id="m1", text="hello", model=CHOICE, folder="/project")
    )
    created = next(call[2] for call in calls if call[:2] == ("threads", "create"))
    assert created["model"] == CHOICE


@pytest.mark.parametrize(("setting", "expected"), [(None, True), (True, True), (False, False)])
async def test_the_account_rule_follows_the_setting_of_the_cli(
    calls: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, setting: bool | None, expected: bool
) -> None:
    """The setting of the picked CLI decides whether the engine may leave an account at its limit."""
    asked: list[str] = []

    def value_for(provider_id: str, key: str) -> bool | None:
        """Return the user's setting."""
        asked.append(provider_id)
        return setting

    start = AsyncMock()
    monkeypatch.setattr(turns.EngineRun, "start", start)
    monkeypatch.setattr(cli_settings, "value_for", value_for)
    await turns.open_turn("user", turns.EngineTurn(chat_id="c1", message_id="m1", text="hello", model=CHOICE))
    message = start.await_args_list[-1].args[-1]
    assert message["switchAccountAtLimit"] is expected
    assert set(asked) == {"claude-code"}


@pytest.mark.parametrize("unattended", [False, True])
@pytest.mark.parametrize("decided", [True, False])
async def test_a_backend_turn_asks_once(monkeypatch: pytest.MonkeyPatch, decided: bool, unattended: bool) -> None:
    """The engine's question is accepted only when Skynet's gate decides about the call."""
    decides = AsyncMock(return_value=decided)
    monkeypatch.setattr(turns, "get_chat_tools", lambda: SimpleNamespace(decides=decides))
    turn = turns.EngineTurn(chat_id="c1", message_id="m1", text="x", unattended=unattended)
    run = turns.EngineRun("user", turn, None)
    published: list[str] = []
    monkeypatch.setattr(run, "_publish", AsyncMock(side_effect=lambda event: published.append(event["event"])))
    client: Any = SimpleNamespace(call=AsyncMock())
    await run._frame(client, {"event": "pending_approval", "data": APPROVAL})
    answers = [call.args[3]["decision"] for call in client.call.await_args_list]
    assert decides.await_args_list[-1].args == ("c1", APPROVAL["tool"], APPROVAL["arguments"])
    if decided:
        assert (answers, published) == (["accept"], [])
    elif unattended:
        assert (answers, published) == (["decline"], ["tool_end"])
    else:
        assert (answers, published) == ([], ["pending_approval"])


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("claude-code/opus", {"contextWindow": "1m", "effort": "high"}),
        ("claude-code/haiku", {"effort": "high"}),
        ("codex-cli/gpt", None),
    ],
)
async def test_a_turn_that_skynet_starts_keeps_the_account_of_the_chat(
    calls: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, current: str, expected: dict[str, str] | None
) -> None:
    """A scheduled turn stays on the chat's account and options, unless it moves to another CLI."""
    default = {"account": "claudeAgent", "model": "opus", "options": {"effort": "high"}}

    async def engine_model(*_: Any, engine_id: str | None, **__: Any) -> dict[str, Any]:
        """Return the choice on the chat's account, or on the default one."""
        return {**default, "account": engine_id or default["account"]}

    monkeypatch.setattr(turns, "chat_summary", AsyncMock(return_value=_chat(status="idle", model=CHOICE)))
    monkeypatch.setattr(turns, "uses_engine", lambda pick: True)
    monkeypatch.setattr(turns, "engine_model", engine_model)
    monkeypatch.setattr(turns, "composer_choice", AsyncMock(return_value=(current, None)))
    opened = AsyncMock()
    monkeypatch.setattr(turns, "open_turn", opened)
    await turns.open_backend_turn("user", "go on", chat_id="c1", pick="claude-code/opus", effort="high")
    model = opened.await_args_list[-1].args[1].model
    assert model == (default if expected is None else {**default, "account": SECOND.engine_id, "options": expected})


def _select(option_id: str, *choices: str) -> dict[str, Any]:
    """Return an option with choices, as the engine lists it.

    Args:
        option_id: The option.
        *choices: The ids of its choices.

    Returns:
        The option.
    """
    return {"id": option_id, "type": "select", "choices": [{"id": choice} for choice in choices]}


CONTEXT = _select("contextWindow", "200k", "1m")
OPUS = [
    _select("effort", "high", "xhigh", "ultrathink") | {"role": "reasoning"},
    CONTEXT,
    {"id": "ultracode", "type": "boolean", "choices": []},
]
MODELS = [
    {"id": "opus", "options": OPUS},
    {"id": "haiku", "options": []},
    {"id": "listed[1m]", "options": [CONTEXT]},
    {"id": "gpt", "options": [_select("reasoningEffort", "high"), _select("serviceTier", "priority")]},
]


@pytest.fixture
def listed(calls: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> Any:
    """Give the fake engine a list of models.

    Args:
        calls: The fake engine.
        monkeypatch: Pytest's patcher.

    Returns:
        The engine's client.
    """
    lists = [{"account": account.engine_id, "models": MODELS} for account in (CLAUDE, SECOND)]
    client: Any = SimpleNamespace(call=AsyncMock(return_value=lists))
    monkeypatch.setattr(turns, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    monkeypatch.setattr(turns.cli_accounts, "choose", lambda *_: SimpleNamespace(id="first"))
    monkeypatch.setattr(turns, "engine_account", lambda *_: CLAUDE.engine_id)
    return client


@pytest.mark.parametrize(
    ("model", "effort", "picks", "expected"),
    [
        pytest.param("opus[1m]", None, {}, ("opus", {"contextWindow": "1m"}), id="the suffix becomes the option"),
        pytest.param(
            "opus[1m]",
            "ultrathink",
            {},
            ("opus", {"effort": "ultrathink", "contextWindow": "1m"}),
            id="the suffix and the effort",
        ),
        pytest.param(
            "opus[1m]", None, {"contextWindow": "200k"}, ("opus", {"contextWindow": "200k"}), id="an own context wins"
        ),
        pytest.param("listed[1m]", None, {}, ("listed[1m]", None), id="a listed long model stays"),
        pytest.param("haiku[1m]", "high", {}, ("haiku", None), id="a model without the options"),
        pytest.param("gone[1m]", "high", {}, ("gone[1m]", None), id="an unknown model"),
        pytest.param("opus", "ultracode", {}, ("opus", {"effort": "xhigh", "ultracode": True}), id="ultracode"),
        pytest.param("haiku", "ultracode", {}, ("haiku", None), id="ultracode without the switch"),
        pytest.param("opus", "max", {"contextWindow": "5m", "x": True}, ("opus", None), id="unknown values"),
        pytest.param(
            "gpt",
            "high",
            {"service_tier": "priority"},
            ("gpt", {"reasoningEffort": "high", "serviceTier": "priority"}),
            id="the speed of Codex",
        ),
    ],
)
async def test_a_saved_pick_becomes_the_choice_of_the_browser(
    listed: Any, model: str, effort: str | None, picks: dict[str, Any], expected: tuple[str, dict[str, Any] | None]
) -> None:
    """The backend follows the rule of the browser's ``engineModelChoice``."""
    choice = await turns.engine_model(listed, f"claude-code/{model}", effort, options=picks)
    assert (choice["model"], choice.get("options")) == expected


@pytest.mark.parametrize(
    ("own", "options", "expected"),
    [
        ({"contextWindow": "200k"}, None, {"contextWindow": "200k", "effort": "high"}),
        ({"effort": "xhigh"}, None, {"contextWindow": "1m", "effort": "high"}),
        ({}, {"contextWindow": "200k"}, {"contextWindow": "200k", "effort": "high"}),
    ],
)
async def test_an_older_long_pick_keeps_the_context_that_the_user_chose(
    listed: Any,
    monkeypatch: pytest.MonkeyPatch,
    own: dict[str, str],
    options: dict[str, str] | None,
    expected: dict[str, str],
) -> None:
    """A pick with the suffix names the chat's own model, so the chat's account and context stay."""
    chat = _chat(status="idle", model={"account": SECOND.engine_id, "model": "opus", "options": own})
    monkeypatch.setattr(turns, "chat_summary", AsyncMock(return_value=chat))
    monkeypatch.setattr(turns, "engine_started", AsyncMock())
    monkeypatch.setattr(turns, "uses_engine", lambda pick: True)
    opened = AsyncMock()
    monkeypatch.setattr(turns, "open_turn", opened)
    await turns.open_backend_turn(
        "user", "go on", chat_id="c1", pick="claude-code/opus[1m]", effort="high", options=options
    )
    model = opened.await_args_list[-1].args[1].model
    assert model == {"account": SECOND.engine_id, "model": "opus", "options": expected}


ADDED = EngineAccount("claude-code", "a" * 32, f"claudeAgent-{'a' * 32}")
FAST = {"id": "fastMode", "type": "boolean", "choices": []}
TIERS = [{"id": "default", "label": "Standard"}, {"id": "t1", "label": "Fast"}]
# How each part of Skynet starts a turn, and whether the engine has the chat that it continues.
CUT: dict[str, Any] = {"chat_id": "c1", "account_id": ADDED.account_id, "fast": True}
IN_CHAT: dict[str, Any] = {"chat_id": "c1"}
NEW_CHAT: dict[str, Any] = {"chat_id": None, "home_id": "c1"}
PATHS = [
    pytest.param(CUT, False, id="a cut turn"),
    pytest.param(IN_CHAT, True, id="a pull request or a schedule in its chat"),
    pytest.param(NEW_CHAT, True, id="a schedule with a new chat"),
]


@pytest.fixture
def world(calls: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Give the turns an engine with one chat on an added account in fast mode.

    Args:
        calls: The recorded calls.
        monkeypatch: Pytest's patcher.

    Returns:
        ``chats``, ``accounts``, ``calls``, the ``message`` mock and the ``asked`` picks of an account.
    """
    own = {"account": ADDED.engine_id, "model": "opus", "options": {"fastMode": True}}
    data = SimpleNamespace(
        chats=[_chat(status="idle", model=own)], accounts=[CLAUDE, ADDED], calls=calls, message=AsyncMock(), asked=[]
    )
    rows = [{"id": "opus", "options": [*OPUS, FAST]}, {"id": "haiku", "options": []}]

    async def call(group: str, method: str, *args: Any) -> Any:
        """Record a call and answer the reads."""
        calls.append((group, method, *args))
        lists = [{"account": account.engine_id, "models": rows} for account in data.accounts]
        return {"threads.list": data.chats, "models.listClis": lists}.get(f"{group}.{method}")

    def choose(provider_id: str, requested: str | None, folder: Path | None) -> SimpleNamespace:
        """Find an account by Skynet's rule: a missing one is an error."""
        data.asked.append(requested)
        found = [each for each in data.accounts if each.account_id == (requested or CLAUDE.account_id)]
        if not found:
            raise AccountError("removed")
        return SimpleNamespace(id=found[0].account_id)

    client = SimpleNamespace(call=call)
    monkeypatch.setattr(turns, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    monkeypatch.setattr(turns, "engine_started", AsyncMock())
    monkeypatch.setattr(turns, "sync", AsyncMock(side_effect=lambda client: data.accounts))
    monkeypatch.setattr(turns, "uses_engine", lambda pick: True)
    monkeypatch.setattr(turns.cli_accounts, "choose", choose)
    monkeypatch.setattr(turns.EngineRun, "start", data.message)
    return data


@pytest.mark.parametrize("setting", [True, False])
@pytest.mark.parametrize(("start", "known"), PATHS)
async def test_a_continued_turn_keeps_its_account_and_fast_mode(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, start: dict[str, Any], known: bool, setting: bool
) -> None:
    """The engine gets the account and the speed of the turn before, and the user's rule for a limit."""
    monkeypatch.setattr(cli_settings, "value_for", lambda provider_id, key: setting)
    if not known:
        world.chats.clear()
    opened = AsyncMock(side_effect=turns.open_turn)
    monkeypatch.setattr(turns, "open_turn", opened)
    await turns.open_backend_turn("user", "go on", pick="claude-code/opus", effort="high", **start)
    model = opened.await_args_list[-1].args[1].model
    assert model == {"account": ADDED.engine_id, "model": "opus", "options": {"effort": "high", "fastMode": True}}
    assert world.message.await_args_list[-1].args[-1]["switchAccountAtLimit"] is setting


@pytest.mark.parametrize(("start", "known"), PATHS)
async def test_a_removed_account_stops_the_continued_turn(
    world: SimpleNamespace, start: dict[str, Any], known: bool
) -> None:
    """The turn never moves to the default account, because the user chooses who pays."""
    world.accounts.remove(ADDED)
    if not known:
        world.chats.clear()
    with pytest.raises(T3RefusedError, match="removed"):
        await turns.open_backend_turn("user", "go on", pick="claude-code/opus", **start)
    world.message.assert_not_awaited()
    assert {call[:2] for call in world.calls} <= {("threads", "list"), ("models", "listClis")}


async def test_a_pick_of_another_cli_leaves_a_removed_account(world: SimpleNamespace) -> None:
    """A chat whose account is gone can still move to another CLI."""
    own = {"account": ADDED.engine_id, "model": "opus"}
    assert turns.kept_account(own, None, "codex-cli/gpt") is None
    assert turns.kept_account(own, "claude-code/opus", "codex-cli/gpt") is None
    assert turns.kept_account({}, None, "claude-code/opus") is None


async def test_a_cut_plan_turn_stays_a_plan(world: SimpleNamespace) -> None:
    """The continued turn may not change files when the user asked for a plan."""
    world.chats.clear()
    await turns.open_backend_turn("user", "go on", pick="claude-code/opus", interaction_mode="plan", **CUT)
    created = next(call[2] for call in world.calls if call[:2] == ("threads", "create"))
    assert (created["interactionMode"], created["model"]["account"]) == ("plan", ADDED.engine_id)


@pytest.mark.parametrize(
    ("option", "picks", "expected"),
    [
        (FAST, {}, True),
        (FAST, {"fastMode": False}, False),
        (_select("serviceTier", "default", "priority"), {}, "priority"),
        (_select("serviceTier", "default", "fast"), {}, "fast"),
        ({"id": "serviceTier", "type": "select", "choices": TIERS}, {}, "t1"),
        (_select("serviceTier", "default", "priority"), {"service_tier": "default"}, "default"),
        (_select("serviceTier", "default"), {}, None),
        (CONTEXT, {}, None),
    ],
)
async def test_fast_mode_becomes_the_speed_of_the_model(
    option: dict[str, Any], picks: dict[str, Any], expected: Any
) -> None:
    """Each CLI names its speed in its own way, and the user's own speed wins."""
    lists = [{"account": ADDED.engine_id, "models": [{"id": "m", "options": [option]}]}]
    client: Any = SimpleNamespace(call=AsyncMock(return_value=lists))
    choice = await turns.engine_model(client, "claude-code/m", engine_id=ADDED.engine_id, options=picks, fast=True)
    assert choice.get("options", {}).get(option["id"]) == expected
