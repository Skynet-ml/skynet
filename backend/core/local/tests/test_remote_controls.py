"""Tests for the model, the modes, the plan and the session approvals that a paired phone sets (SKY-1728)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ...api.routers import generalist_agent as agent_mod
from ...api.routers.agent_history import ConversationMessage
from ...api.routers.generalist_agent import GeneralistAgentRequest
from ...remote_control.protocol import approval_hash
from ...service_gateway.agents import cli_turn, generalist
from ...service_gateway.agents.approval_choices import post_approval_choice
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.generalist import ApprovalRegistry, approval_key
from ...storage.models import RemoteControlCommandModel
from ..chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    ChatMode,
    ChatProvider,
    ProposedPlan,
    TextDelta,
    TurnCompleted,
)
from ..remote import requests
from ..remote.capabilities import Model
from ..remote.handlers import controls as controls_module
from ..remote.handlers import new_chat, session_controls
from ..remote.handlers.session_controls import (
    ChatSettings,
    ControlRefusedError,
    ModelChoice,
    OpenPlan,
    SessionControls,
    WaitingApproval,
    open_plan,
    session_reach,
)
from ..remote.turns import live_turns
from . import test_remote_bridge
from .test_remote_bridge import (
    CHAT,
    World,
    answer_ids,
    asks,
    desk_answers,
    finish_turn,
    holding,
    put,
    queue_of,
    replace_part,
    until,
    waiting_approval,
)

world = test_remote_bridge.world
_OWNER = "alice@example.com"
_CODEX = ModelChoice("codex-cli/gpt", efforts=("low", "high"), fast=True, plan=True)
_CLAUDE = ModelChoice("claude-code/opus", efforts=("high",), plan=True)
_PLAIN = ModelChoice("pi/default", modes=(ChatMode.FULL_ACCESS,))
_STRICT = ModelChoice("kiro/auto", modes=(ChatMode.SUPERVISED, ChatMode.FULL_ACCESS))
_MODELS = (_CODEX, _CLAUDE, _PLAIN, _STRICT)


@dataclass(frozen=True)
class _Limits:
    """The limits of a computer. The defaults are the ones of a new computer."""

    highest_mode: str = "supervised"
    full_access: bool = False
    session_approvals: bool = False


_WIDEST = _Limits("full_access", True, True)


@pytest.fixture
def controls(tmp_path: Path) -> SessionControls:
    """Build the controls of a computer with no stored settings.

    Args:
        tmp_path: The local state folder.

    Returns:
        The controls.
    """
    return SessionControls(tmp_path / "controls.json")


def _code(call: Callable[[], object]) -> str:
    """Return the code of a refused command.

    Args:
        call: The command.

    Returns:
        The code.
    """
    with pytest.raises(ControlRefusedError) as refused:
        call()
    return refused.value.code


def _desk(**fields: Any) -> GeneralistAgentRequest:
    """Build a message of the desktop window.

    Args:
        **fields: The fields that differ from a Codex message in supervised mode.

    Returns:
        The message.
    """
    return GeneralistAgentRequest.model_validate({"user_message": "go", "model": _CODEX.value, **fields})


# --- the limit ---


@pytest.mark.parametrize("limit", ["supervised", "auto_accept_edits", "auto", "full_access"])
@pytest.mark.parametrize(
    ("name", "mode"),
    [
        ("supervised", "supervised"),
        ("auto_accept_edits", "auto_accept_edits"),
        ("auto", "auto"),
        ("full_access", "full_access"),
        ("ask", "supervised"),
        ("auto_safe", "auto"),
        ("yolo", "full_access"),
    ],
)
def test_each_mode_follows_the_limit(controls: SessionControls, limit: str, name: str, mode: str) -> None:
    """A mode up to the limit is set, a wider one is refused, also under its old name.

    Args:
        controls: The controls.
        limit: The highest mode.
        name: The name in the command.
        mode: The mode that it means.
    """
    controls.desk_message("chat", _desk())
    limits = _Limits(limit, full_access=limit == "full_access")
    if list(ChatMode).index(ChatMode(mode)) <= list(ChatMode).index(ChatMode(limit)):
        assert controls.change("chat", {"mode": name}, models=_MODELS, limits=limits).mode == mode
        return
    expected = "full_access_off" if mode == "full_access" else "mode_above_limit"
    assert _code(lambda: controls.change("chat", {"mode": name}, models=_MODELS, limits=limits)) == expected
    assert controls.settings("chat").mode == "supervised"


def test_an_old_name_of_the_limit_is_read(controls: SessionControls) -> None:
    """A limit under an old name counts as its mode, and an unknown one as the strictest.

    Args:
        controls: The controls.
    """
    old, unknown = _Limits("auto_safe"), _Limits("everything")
    assert controls.change("chat", {"mode": "auto"}, models=(), limits=old).mode == "auto"
    assert _code(lambda: controls.change("chat", {"mode": "auto"}, models=(), limits=unknown)) == "mode_above_limit"


def test_full_access_needs_its_own_switch(controls: SessionControls) -> None:
    """The highest mode alone does not open full access, and neither does the switch alone.

    Args:
        controls: The controls.
    """
    no_switch, only_switch = _Limits("full_access", full_access=False), _Limits("auto", full_access=True)
    fields = {"mode": "full_access"}
    assert _code(lambda: controls.change("chat", fields, models=(), limits=no_switch)) == "full_access_off"
    assert _code(lambda: controls.change("chat", fields, models=(), limits=only_switch)) == "mode_above_limit"
    assert controls.change("chat", fields, models=(), limits=_WIDEST).mode == "full_access"


def test_a_mode_above_a_lower_limit_can_go_down(controls: SessionControls) -> None:
    """After the limit went down, the phone can lower the mode and change the rest, but not start a plan.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk(trust_mode="full_access"))
    assert controls.change("chat", {"effort": "high"}, models=_MODELS, limits=_Limits()).mode == "full_access"
    assert controls.change("chat", {"mode": "supervised"}, models=_MODELS, limits=_Limits()).mode == "supervised"


# --- the settings ---


def test_a_running_turn_keeps_its_settings(controls: SessionControls) -> None:
    """A change is in the next request, and the request of the running turn does not change.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk())
    running = GeneralistAgentRequest(user_message="first", **controls.settings("chat").request_fields())
    fields = {"model": _CLAUDE.value, "effort": "high", "mode": "auto", "plan": True}
    controls.change("chat", fields, models=_MODELS, limits=_WIDEST)
    following = GeneralistAgentRequest(user_message="next", **controls.settings("chat").request_fields())
    assert (running.model, running.trust_mode, running.interaction_mode) == (_CODEX.value, "supervised", "default")
    assert (following.model, following.trust_mode, following.interaction_mode) == (_CLAUDE.value, "auto", "plan")
    assert following.reasoning_effort == "high"


def test_settings_stay_after_a_restart(controls: SessionControls, tmp_path: Path) -> None:
    """The settings of each chat are in the file, and a damaged file means supervised.

    Args:
        controls: The controls.
        tmp_path: The local state folder.
    """
    controls.desk_message("other", _desk(trust_mode="yolo"))
    controls.change("chat", {"model": _CODEX.value, "fast": True, "mode": "auto"}, models=_MODELS, limits=_WIDEST)
    again = SessionControls(tmp_path / "controls.json")
    kept = again.settings("chat")
    assert replace(kept, phone_change=0) == ChatSettings(_CODEX.value, None, True, ChatMode.AUTO, False, 1)
    assert kept.phone_change > 0
    assert again.settings("other").mode is ChatMode.FULL_ACCESS
    (tmp_path / "controls.json").write_text('{"chat": {"mode": "everything"}}')
    assert SessionControls(tmp_path / "controls.json").settings("chat") == ChatSettings()


def test_the_newest_change_wins(controls: SessionControls) -> None:
    """The desk and the phone change the same settings, and only a real change gives a new version.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk(trust_mode="auto"))
    lowered = controls.change("chat", {"mode": "supervised"}, models=_MODELS, limits=_Limits())
    repeated = controls.change("chat", {"mode": "ask"}, models=_MODELS, limits=_Limits())
    assert (lowered.version, repeated) == (2, lowered)
    controls.desk_message("chat", _desk(trust_mode="auto_accept_edits", seen_phone_change=lowered.phone_change))
    assert (controls.settings("chat").mode, controls.settings("chat").version) == ("auto_accept_edits", 3)


def test_a_window_that_did_not_see_a_phone_change_does_not_undo_it(controls: SessionControls) -> None:
    """A message with old values keeps the model of the phone, and its turn runs with it too.

    Args:
        controls: The controls.
    """
    old = _desk(trust_mode="auto", fast_mode=True, cli_account="codex-2")
    controls.desk_message("chat", old)
    controls.change("chat", {"model": _CLAUDE.value, "effort": "high"}, models=_MODELS, limits=_WIDEST)
    changed = controls.settings("chat")
    turn = controls.desk_request("chat", old)
    assert (turn.model, turn.reasoning_effort, turn.fast_mode) == (_CLAUDE.value, "high", changed.fast)
    assert (turn.user_message, turn.cli_account) == ("go", changed.account)
    controls.desk_message("chat", old)
    assert controls.settings("chat") == changed


def test_an_unseen_model_of_the_same_provider_runs_on_the_account_of_the_window(controls: SessionControls) -> None:
    """The person has a newer account pick at the desk, and the phone changed only the model of the same CLI.

    Args:
        controls: The controls.
    """
    small = ModelChoice("codex-cli/small", efforts=("low",))
    controls.desk_message("chat", _desk(cli_account="personal"))
    controls.change("chat", {"model": small.value}, models=(*_MODELS, small), limits=_WIDEST)
    message = _desk(cli_account="work")
    turn = controls.desk_request("chat", message)
    assert (turn.model, turn.cli_account) == (small.value, "work")
    controls.desk_message("chat", message)
    assert controls.settings("chat").account == "work"


@pytest.mark.parametrize(
    ("phone", "desk", "expected"),
    [
        ({"mode": "supervised"}, {"trust_mode": "full_access"}, ("supervised", "default")),
        ({"plan": True}, {"trust_mode": "auto"}, ("auto", "plan")),
        # The phone gave more, but the person at the desk sent a stricter value and never saw that.
        ({"mode": "full_access"}, {"trust_mode": "supervised"}, ("supervised", "default")),
        ({"mode": "supervised"}, {"trust_mode": "auto", "interaction_mode": "plan"}, ("supervised", "plan")),
    ],
)
def test_an_old_message_of_the_desk_never_widens_the_access(
    controls: SessionControls, phone: dict[str, Any], desk: dict[str, Any], expected: tuple[str, str]
) -> None:
    """Of an unseen change and an old message the stricter value counts, for the turn and for the next one.

    Args:
        controls: The controls.
        phone: The change of the phone.
        desk: The access fields of the desk message.
        expected: The permission mode and the interaction mode of the turn.
    """
    controls.desk_message("chat", _desk(trust_mode="auto"))
    controls.change("chat", phone, models=_MODELS, limits=_WIDEST)
    turn = controls.desk_request("chat", _desk(**desk))
    assert (turn.trust_mode, turn.interaction_mode) == expected
    controls.desk_message("chat", _desk(**desk))
    following = controls.settings("chat").request_fields()
    assert (following["trust_mode"], following["interaction_mode"]) == expected


def test_a_change_at_the_desk_after_the_phone_wins(controls: SessionControls) -> None:
    """A window that shows the change of the phone sends real values, also when they are the old ones again.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk(trust_mode="auto"))
    lowered = controls.change("chat", {"mode": "supervised"}, models=_MODELS, limits=_WIDEST)
    back = _desk(trust_mode="auto", seen_phone_change=lowered.phone_change)
    assert controls.desk_request("chat", back) == back
    controls.desk_message("chat", back)
    assert controls.settings("chat").mode == "auto"
    again = controls.change("chat", {"mode": "supervised"}, models=_MODELS, limits=_WIDEST)
    assert again.phone_change > lowered.phone_change
    controls.desk_message("chat", back)
    assert controls.settings("chat").mode == "supervised"


def test_a_change_after_phone_control_was_off_is_new_for_the_window(controls: SessionControls) -> None:
    """The mark of a change is never used again, also when all settings were forgotten between.

    Args:
        controls: The controls.
    """
    first = controls.change("chat", {"mode": "auto"}, models=_MODELS, limits=_WIDEST)
    controls.forget()
    controls.change("chat", {"mode": "auto_accept_edits"}, models=_MODELS, limits=_WIDEST)
    stale = _desk(trust_mode="full_access", seen_phone_change=first.phone_change)
    assert controls.desk_request("chat", stale).trust_mode == "auto_accept_edits"


def test_the_window_reads_only_the_chats_that_a_phone_changed(controls: SessionControls) -> None:
    """The window gets the settings of such a chat, with the mark that its next message sends back.

    Args:
        controls: The controls.
    """
    controls.desk_message("desk", _desk())
    controls.desk_message("chat", _desk(trust_mode="auto"))
    assert controls.phone_settings() == {}
    changed = controls.change("chat", {"mode": "supervised", "plan": True}, models=_MODELS, limits=_WIDEST)
    assert controls.phone_settings() == {
        "chat": {
            "change": changed.phone_change,
            "model": _CODEX.value,
            "effort": None,
            "fast": False,
            "ultrafast": False,
            "mode": "supervised",
            "plan": True,
        }
    }


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({}, "invalid"),
        ({"mode": "root"}, "invalid"),
        ({"mode": ["auto"]}, "invalid"),
        ({"mode": None}, "invalid"),
        ({"fast": "yes"}, "invalid"),
        ({"plan": 1}, "invalid"),
        ({"effort": 3}, "invalid"),
        ({"version": 9}, "invalid"),
        ({"model": "unknown/model"}, "model_not_found"),
        ({"model": None}, "model_not_found"),
        ({"effort": "max"}, "effort_not_supported"),
        ({"model": _CLAUDE.value, "fast": True}, "fast_not_supported"),
        ({"model": _PLAIN.value}, "mode_not_supported"),
        ({"model": _STRICT.value, "mode": "auto"}, "mode_not_supported"),
        ({"model": _STRICT.value, "plan": True}, "plan_not_supported"),
    ],
)
def test_a_wrong_change_is_refused(controls: SessionControls, fields: dict[str, Any], code: str) -> None:
    """A refused change stores nothing.

    Args:
        controls: The controls.
        fields: The change.
        code: The code for the phone.
    """
    controls.desk_message("chat", _desk())
    before = controls.settings("chat")
    assert _code(lambda: controls.change("chat", fields, models=_MODELS, limits=_WIDEST)) == code
    assert controls.settings("chat") == before


def test_a_new_model_drops_only_what_is_safe(controls: SessionControls) -> None:
    """Effort and fast answers can go and the mode can get stricter, but plan mode does not end by itself.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk(reasoning_effort="low", fast_mode=True, trust_mode="auto"))
    changed = controls.change("chat", {"model": _STRICT.value}, models=_MODELS, limits=_WIDEST)
    assert (changed.effort, changed.fast, changed.mode) == (None, False, "supervised")
    controls.desk_message("plans", _desk(interaction_mode="plan"))
    change = {"model": _STRICT.value}
    assert _code(lambda: controls.change("plans", change, models=_MODELS, limits=_WIDEST)) == "plan_not_supported"


def test_an_unknown_model_still_gets_a_stricter_mode(controls: SessionControls) -> None:
    """A chat on a model that is gone can go down and turn things off, but it can turn nothing on.

    Args:
        controls: The controls.
    """
    controls.desk_message("chat", _desk(model="gone", trust_mode="auto", fast_mode=True))
    changed = controls.change("chat", {"mode": "supervised", "fast": False}, models=(), limits=_Limits())
    assert (changed.mode, changed.fast) == ("supervised", False)
    for wider in ({"plan": True}, {"mode": "auto"}, {"mode": "yolo"}):
        assert _code(lambda wider=wider: controls.change("chat", wider, models=(), limits=_WIDEST)) == "model_not_found"


def test_a_full_disk_refuses_the_phone_but_not_the_desk(
    controls: SessionControls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone hears that nothing was stored, and a message at the desk still counts.

    Args:
        controls: The controls.
        monkeypatch: Makes each write fail.
    """

    def full(*_args: object) -> None:
        """Fail as a full disk."""
        raise OSError

    controls.desk_message("chat", _desk(trust_mode="auto"))
    monkeypatch.setattr(session_controls, "_write", full)
    assert _code(lambda: controls.change("chat", {"plan": True}, models=_MODELS, limits=_WIDEST)) == "not_saved"
    assert not controls.settings("chat").plan
    controls.desk_message("chat", _desk())
    assert controls.settings("chat").mode == "supervised"


# --- the plan ---


def _message(role: str = "assistant", **fields: Any) -> ConversationMessage:
    """Build a stored message.

    Args:
        role: Who wrote it.
        **fields: Its other fields.

    Returns:
        The message.
    """
    return ConversationMessage.model_validate(
        {"role": role, "content": "", "created_at": datetime.now(UTC), "id": 7, **fields}
    )


class _Chat:
    """A chat whose turns store their text, as the turn route does."""

    def __init__(self) -> None:
        """Start with a plan that waits."""
        self.messages = [_message("user"), _message(plan="# Plan\n1. Do it", proposed_plan=True)]
        self.started: list[tuple[str, ChatSettings]] = []

    def plan(self) -> OpenPlan | None:
        """Read the plan that waits now.

        Returns:
            The plan.
        """
        return open_plan(self.messages, running=False)

    async def start(self, text: str, settings: ChatSettings) -> None:
        """Start a turn.

        Args:
            text: The message.
            settings: The settings of the turn.
        """
        await asyncio.sleep(0)
        self.started.append((text, settings))
        self.messages.append(_message("user", content=text, id=8))


def _approve(controls: SessionControls, chat: _Chat, plan_id: str, mode: str = "auto", limits: _Limits = _WIDEST):
    """Approve a plan.

    Args:
        controls: The controls.
        chat: The chat.
        plan_id: The plan that the person read.
        mode: The mode for the work.
        limits: The limits of the computer.

    Returns:
        The awaitable command.
    """
    return controls.approve_plan(
        "chat", plan_id, mode, models=_MODELS, limits=limits, read_plan=chat.plan, start=chat.start
    )


def _revise(controls: SessionControls, chat: _Chat, plan_id: str, text: str, limits: _Limits = _WIDEST):
    """Send feedback about a plan.

    Args:
        controls: The controls.
        chat: The chat.
        plan_id: The plan that the person read.
        text: The feedback.
        limits: The limits of the computer.

    Returns:
        The awaitable command.
    """
    return controls.revise_plan(
        "chat", plan_id, text, models=_MODELS, limits=limits, read_plan=chat.plan, start=chat.start
    )


def _await_code(command: Awaitable[object]) -> str:
    """Run a command that the computer refuses.

    Args:
        command: The command.

    Returns:
        The code.
    """

    async def run() -> None:
        """Wait for the command."""
        await command

    return _code(lambda: asyncio.run(run()))


@pytest.fixture
def chat(controls: SessionControls) -> _Chat:
    """Build a chat in plan mode with a plan that waits.

    Args:
        controls: The controls.

    Returns:
        The chat.
    """
    controls.desk_message("chat", _desk(interaction_mode="plan"))
    return _Chat()


def test_approve_starts_the_plan_in_the_picked_mode(controls: SessionControls, chat: _Chat) -> None:
    """The computer sends its own copy of the plan, outside plan mode, and the chat keeps the mode.

    Args:
        controls: The controls.
        chat: The chat.
    """
    plan = chat.plan()
    assert plan is not None
    asyncio.run(_approve(controls, chat, plan.id, "auto"))
    [(text, settings)] = chat.started
    assert text == "PLEASE IMPLEMENT THIS PLAN:\n# Plan\n1. Do it"
    assert (settings.mode, settings.plan) == ("auto", False)
    assert controls.settings("chat") == settings


def test_feedback_keeps_plan_mode(controls: SessionControls, chat: _Chat) -> None:
    """The text goes out as it is, also when the desk left plan mode, and an empty one is refused.

    Args:
        controls: The controls.
        chat: The chat.
    """
    controls.desk_message("chat", _desk())
    plan = chat.plan()
    assert plan is not None
    assert _await_code(_revise(controls, chat, plan.id, " \n")) == "invalid"
    asyncio.run(_revise(controls, chat, plan.id, "Use less code."))
    assert [(text, settings.plan) for text, settings in chat.started] == [("Use less code.", True)]


def test_an_answer_for_an_old_plan_is_refused(controls: SessionControls, chat: _Chat) -> None:
    """A plan is old after another message, after a new plan, and while a turn runs.

    Args:
        controls: The controls.
        chat: The chat.
    """
    plan = chat.plan()
    assert plan is not None
    assert open_plan(chat.messages, running=True) is None
    chat.messages.append(_message(plan="# Plan\n1. Do more", proposed_plan=True, id=9))
    for command in (_approve, _revise):
        assert _await_code(command(controls, chat, plan.id, "auto")) == "old_plan"
    chat.messages.append(_message("user", id=10))
    newer = open_plan(chat.messages[:-1], running=False)
    assert newer is not None
    assert newer.id != plan.id
    assert _await_code(_approve(controls, chat, newer.id)) == "old_plan"
    assert chat.started == []
    assert controls.settings("chat").plan


def test_a_todo_plan_is_not_a_proposed_plan() -> None:
    """Only the plan of a plan-mode turn waits for an answer."""
    assert open_plan([], running=False) is None
    assert open_plan([_message(plan="1. Read the files")], running=False) is None
    assert open_plan([_message(plan=" ", proposed_plan=True)], running=False) is None


def test_the_plan_follows_the_limit(controls: SessionControls, chat: _Chat) -> None:
    """A mode above the limit starts nothing, also the mode that the chat already has.

    Args:
        controls: The controls.
        chat: The chat.
    """
    plan = chat.plan()
    assert plan is not None
    for mode, code in (("auto_safe", "mode_above_limit"), ("yolo", "full_access_off"), ("root", "invalid")):
        assert _await_code(_approve(controls, chat, plan.id, mode, _Limits())) == code
    controls.desk_message("chat", _desk(interaction_mode="plan", trust_mode="auto"))
    assert _await_code(_revise(controls, chat, plan.id, "Less.", _Limits())) == "mode_above_limit"
    assert chat.started == []


def test_two_answers_at_one_time_start_one_turn(controls: SessionControls, chat: _Chat) -> None:
    """The second phone hears that the plan already has an answer, during the start and after it.

    Args:
        controls: The controls.
        chat: The chat.
    """
    plan = chat.plan()
    assert plan is not None

    async def both() -> list[object]:
        """Send two answers together.

        Returns:
            The two results.
        """
        answers = (_approve(controls, chat, plan.id), _revise(controls, chat, plan.id, "No."))
        return await asyncio.gather(*answers, return_exceptions=True)

    first, second = asyncio.run(both())
    assert isinstance(first, ChatSettings)
    assert isinstance(second, ControlRefusedError)
    assert second.code == "busy"
    assert _await_code(_approve(controls, chat, plan.id)) == "old_plan"
    assert len(chat.started) == 1


def test_a_plan_that_does_not_start_changes_nothing(controls: SessionControls, chat: _Chat) -> None:
    """The chat stays in plan mode, but a change that came during the start stays too.

    Args:
        controls: The controls.
        chat: The chat.
    """
    plan = chat.plan()
    assert plan is not None
    models: dict[str, Any] = {"models": _MODELS, "limits": _WIDEST}

    async def fail(_text: str, _settings: ChatSettings) -> None:
        """Fail before the turn starts."""
        raise RuntimeError

    async def change_and_fail(_text: str, _settings: ChatSettings) -> None:
        """Fail after another phone made the mode stricter."""
        controls.change("chat", {"mode": "supervised"}, **models)
        raise RuntimeError

    before = controls.settings("chat")
    with pytest.raises(RuntimeError):
        asyncio.run(controls.approve_plan("chat", plan.id, "auto", read_plan=chat.plan, start=fail, **models))
    after = controls.settings("chat")
    assert replace(after, version=before.version, phone_change=before.phone_change) == before
    assert after.version > before.version
    assert after.phone_change > 0, "a window that saw the settings of the start reads the old ones again"
    with pytest.raises(RuntimeError):
        asyncio.run(
            controls.approve_plan("chat", plan.id, "auto", read_plan=chat.plan, start=change_and_fail, **models)
        )
    assert controls.settings("chat").mode == "supervised"
    asyncio.run(_approve(controls, chat, plan.id))
    assert len(chat.started) == 1


# --- allow for this session ---


class _Cli:
    """A CLI that asks for approvals and keeps the answers."""

    def __init__(self, provider_id: str) -> None:
        """Start with no answer.

        Args:
            provider_id: The provider's id.
        """
        self.provider_id = provider_id
        self.decisions: list[ApprovalDecision] = []

    async def respond(self, _request_id: str, decision: ApprovalDecision) -> None:
        """Keep an answer.

        Args:
            _request_id: The request.
            decision: The answer.
        """
        self.decisions.append(decision)


class _Desk:
    """The approval path of the turns of one chat, with the real registry and the real card."""

    def __init__(self, provider_id: str, session: str = "cli-session.json") -> None:
        """Start a CLI for the chat.

        Args:
            provider_id: The provider's id.
            session: The session file in the chat's folder.
        """
        self.cli = _Cli(provider_id)
        self.registry = ApprovalRegistry()
        self.cards: list[dict[str, Any]] = []
        self.notices: list[str] = []
        key = json.dumps([str(local_workspace("chat") / session), "/work", "supervised"])
        self.allowed = cli_turn._SESSION_ALLOWED.setdefault(key, set())
        self.ended = cli_turn._SESSION_ENDED.setdefault(json.loads(key)[0], {})

    async def ask(self, answer: Callable[[dict[str, Any]], object], detail: str = "make test", **fields: Any) -> None:
        """Let the CLI ask for one command and answer its card.

        Args:
            answer: Answers the card. It does not run when an earlier answer covers the command.
            detail: The command.
            **fields: More fields of the request.
        """

        def emit(event: dict[str, Any]) -> None:
            """Take an event of the turn.

            Args:
                event: The event.
            """
            if event["event"] == "pending_approval":
                self.cards.append(event["data"])
                asyncio.get_running_loop().call_soon(answer, event["data"])
            if event["event"] == "provider_notice":
                self.notices.append(event["data"]["kind"])

        async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
            """Show the card and wait.

            Args:
                pending: The card.

            Returns:
                The answer.
            """
            return await generalist._ask_native_approval(self.registry, emit, _OWNER, pending)

        fields.setdefault("session_narrow", True)
        event = ApprovalRequested("r1", "command", "", detail, {"command": detail}, **fields)
        provider = cast(ChatProvider, self.cli)
        await cli_turn._answer(provider, event, set(), approve, set(), self.allowed, {}, self.ended, emit)

    def resolve(
        self, card: dict[str, Any], approved: bool = True, scope: Any = "conversation", *, phone: bool = False
    ) -> bool:
        """Answer a card as the bridge does: with ``resolve``, which stores nothing.

        Args:
            card: The card.
            approved: The answer.
            scope: The scope.
            phone: Whether a phone answers.

        Returns:
            Whether the card waited.
        """
        post_approval_choice(_OWNER, card["id"], scope, None, narrow=phone)
        return self.registry.resolve(approval_key(card["id"], _OWNER), approved)


@pytest.fixture(autouse=True)
def _no_allowances(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test an empty memory of session approvals.

    Args:
        monkeypatch: Swaps the memory of both modules.
    """
    memory: dict[str, set[str]] = {}
    monkeypatch.setattr(cli_turn, "_SESSION_ALLOWED", memory)
    monkeypatch.setattr(session_controls, "_SESSION_ALLOWED", memory)
    monkeypatch.setattr(cli_turn, "_SESSION_ENDED", {})


def _from_phone(controls: SessionControls, desk: _Desk, limits: _Limits = _WIDEST) -> Callable[[dict[str, Any]], None]:
    """Build a phone that allows a card for the session, and denies it when the computer refuses that.

    Args:
        controls: The controls.
        desk: The chat.
        limits: The limits of the computer.

    Returns:
        The function that answers a card.
    """

    def answer(card: dict[str, Any]) -> None:
        """Answer one card.

        Args:
            card: The card.
        """
        request = WaitingApproval(card, ChatMode.SUPERVISED)
        try:
            controls.approve_for_session("chat", request, limits=limits, resolve=lambda: desk.resolve(card, phone=True))
        except ControlRefusedError as refused:
            card["refused"] = refused.code
            desk.resolve(card, approved=False, scope="once")

    return answer


def test_allow_for_this_session_is_refused_when_it_is_off(controls: SessionControls) -> None:
    """With the switch off, the CLI gets no session answer and nothing is remembered.

    Args:
        controls: The controls.
    """
    desk = _Desk("codex-cli")
    asyncio.run(desk.ask(_from_phone(controls, desk, replace(_WIDEST, session_approvals=False))))
    assert desk.cards[0]["refused"] == "session_off"
    assert desk.cli.decisions == [ApprovalDecision.DECLINE]
    assert desk.allowed == set()


def test_allow_for_this_session_ends_with_the_turn_in_skynet(controls: SessionControls) -> None:
    """The same command asks again after the turn. What the desk allowed stays, and other chats too.

    Args:
        controls: The controls.
    """
    desk = _Desk("claude-code")
    helper = _Desk("claude-code", "helpers/h1/cli-session.json")
    phone = _from_phone(controls, desk)

    async def turns() -> None:
        """Run two turns of the chat."""
        await desk.ask(desk.resolve, "ls")
        await desk.ask(phone)
        await desk.ask(phone)
        assert len(desk.cards) == 2
        await helper.ask(_from_phone(controls, helper), "make lint")
        controls.turn_ended("other")
        assert len(desk.allowed) == 2
        controls.turn_ended("chat")
        await desk.ask(phone, "ls")
        assert len(desk.cards) == 2
        await desk.ask(phone)

    asyncio.run(turns())
    assert len(desk.cards) == 3
    assert helper.allowed == set()
    assert set(desk.cli.decisions) == {ApprovalDecision.ACCEPT_FOR_SESSION}


def test_the_chat_says_once_that_an_allowance_ended(controls: SessionControls) -> None:
    """The first repeated question after the end has a notice, and only for an action that was allowed.

    Args:
        controls: The controls.
    """
    desk = _Desk("claude-code")
    phone = _from_phone(controls, desk)

    def once(card: dict[str, Any]) -> None:
        """Allow a card one time.

        Args:
            card: The card.
        """
        desk.resolve(card, scope="once")

    async def turns() -> None:
        """Allow a command, end the turn, and ask again."""
        await desk.ask(phone)
        controls.turn_ended("chat")
        assert desk.notices == []
        await desk.ask(once, "ls")
        assert desk.notices == []
        await desk.ask(once)
        await desk.ask(once)
        assert desk.notices == ["approval_ended"]
        # A new allowance can end again.
        await desk.ask(phone)
        controls.turn_ended("chat")
        await desk.ask(once)

    asyncio.run(turns())
    assert desk.notices == ["approval_ended"] * 2


def test_a_refused_allowance_ends_with_no_notice(controls: SessionControls) -> None:
    """An answer that the computer refused allowed nothing, so nothing ended.

    Args:
        controls: The controls.
    """
    desk = _Desk("codex-cli")
    refused = _from_phone(controls, desk, replace(_WIDEST, session_approvals=False))
    asyncio.run(desk.ask(refused))
    controls.turn_ended("chat")
    asyncio.run(desk.ask(refused))
    assert desk.notices == []


@pytest.mark.parametrize(("folder", "mode"), [("/work", "auto"), ("/other", "supervised")])
def test_a_new_mode_or_folder_ends_the_allowances(folder: str, mode: str) -> None:
    """The next turn knows what the chat allowed in the other mode or folder.

    Args:
        folder: The folder of the next turn.
        mode: The mode of the next turn.
    """
    state_file = local_workspace("chat") / "cli-session.json"
    first, _ = cli_turn._session_allowances(state_file, Path("/work"), "supervised")
    first.add("key")
    assert cli_turn._session_allowances(state_file, Path("/work"), "supervised") == ({"key"}, {})
    assert cli_turn._session_allowances(state_file, Path(folder), mode) == (set(), {"key": False})
    assert cli_turn._session_allowances(state_file.with_name("x.json"), Path(folder), mode) == (set(), {})


@pytest.mark.parametrize(
    ("provider_id", "reach"),
    [
        ("claude-code", "kind"),
        ("codex-cli", "kind"),
        ("muse", "kind"),
        ("opencode", "action"),
        ("pi", "action"),
        ("copilot", None),
        ("antigravity", None),
        ("kiro", None),
        ("fx", None),
        ("acp:any", None),
    ],
)
def test_only_a_cli_that_ends_it_offers_it(controls: SessionControls, provider_id: str, reach: str | None) -> None:
    """A CLI whose answer can stay after the session gets none, also when its card offers one.

    Args:
        controls: The controls.
        provider_id: The CLI.
        reach: What one answer allows there.
    """
    desk = _Desk(provider_id)
    asyncio.run(desk.ask(_from_phone(controls, desk)))
    [card] = desk.cards
    assert session_reach(WaitingApproval(card, ChatMode.SUPERVISED)) == reach
    assert card.get("refused") == (None if reach else "not_offered")


def test_a_request_that_the_answer_does_not_cover_offers_no_session(controls: SessionControls) -> None:
    """A phone gets no session for it, and its earlier answer for the same words does not hold. The desk's does.

    Args:
        controls: The controls.
    """
    desk = _Desk("claude-code")
    phone = _from_phone(controls, desk)

    async def ask() -> None:
        """Ask the same thing with an answer that covers it, and one that also changes the mode."""
        await desk.ask(phone)
        await desk.ask(phone, session_narrow=False)
        await desk.ask(phone)
        await desk.ask(desk.resolve, session_narrow=False)
        await desk.ask(phone, session_narrow=False)

    asyncio.run(ask())
    assert [card.get("refused") for card in desk.cards] == [None, "not_offered", None]
    session = ApprovalDecision.ACCEPT_FOR_SESSION
    assert desk.cli.decisions == [session, ApprovalDecision.DECLINE, session, session, session]


def test_a_card_without_its_cli_offers_no_session() -> None:
    """The CLI of the chat is no replacement, because a helper can run on another one."""
    card = {"id": "c1", "native": True, "session_scope": True, "options": ["accept_for_session"], "kind": "command"}
    assert session_reach(WaitingApproval(card, ChatMode.SUPERVISED)) is None
    assert session_reach(WaitingApproval({**card, "x_session_cli": "codex-cli"}, ChatMode.SUPERVISED)) == "kind"


def test_a_request_must_offer_the_session(controls: SessionControls) -> None:
    """A request with no session answer, and one of Skynet's own tools, are refused.

    Args:
        controls: The controls.
    """
    desk = _Desk("codex-cli")
    phone = _from_phone(controls, desk)

    async def ask() -> None:
        """Ask in the ways that offer no session."""
        await desk.ask(phone, session_scope=False)
        await desk.ask(phone, options=(ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE))

    asyncio.run(ask())
    assert [card["refused"] for card in desk.cards] == ["not_offered", "not_offered"]
    own = {"id": "c1", "tool": "exec_command", "chat_rule": True, "x_session_cli": "codex-cli"}
    assert session_reach(WaitingApproval(own, ChatMode.SUPERVISED)) is None


def test_a_late_session_approval_is_refused(controls: SessionControls) -> None:
    """Nothing waits, or the request changed: the phone hears it and nothing is allowed.

    Args:
        controls: The controls.
    """
    card = {"id": "c1", "native": True, "session_scope": True, "options": ["accept_for_session"], "kind": "command"}
    card["x_session_cli"] = "codex-cli"
    request = WaitingApproval(card, ChatMode.SUPERVISED)

    def approve(waiting: WaitingApproval | None, limits: _Limits = _WIDEST) -> str:
        """Approve a request that no longer waits.

        Args:
            waiting: The request.
            limits: The limits of the computer.

        Returns:
            The code.
        """
        return _code(lambda: controls.approve_for_session("chat", waiting, limits=limits, resolve=lambda: False))

    assert approve(None) == approve(request) == "not_waiting"
    wide = replace(request, mode=ChatMode.AUTO)
    assert approve(wide, _Limits(session_approvals=True)) == "mode_above_limit"


_PLAN = "# Clean the build"


async def _plans(_config: Any, _provider: Any) -> Any:
    """Propose a plan and end, as a turn in plan mode does."""
    yield TextDelta("Here is the plan.")
    yield ProposedPlan(_PLAN)
    yield TurnCompleted(resume_id="s", stop_reason="end_turn")


def _row(name: str) -> Model:
    """Describe a model of the fake CLI.

    Args:
        name: The end of the value. It is also the id for the phone.

    Returns:
        The model.
    """
    modes = tuple(mode.value for mode in ChatMode)
    return Model(name, f"fake/{name}", name, "cli_plan", ("low", "high"), None, True, modes, True, cli_id="fake")


@pytest.fixture
def real_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    """Build the bridge of the test with the real controls, and with the new chats, which know the models.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    stub, real = test_remote_bridge.stub_module, {"controls": controls_module, "new_chat": new_chat}
    monkeypatch.setattr(test_remote_bridge, "stub_module", lambda name: real.get(name) or stub(name))
    monkeypatch.setitem(requests._SESSION_REACH, "fake", "kind")


@pytest.fixture
def computer(real_groups: None, world: World) -> World:
    """Give the computer of the bridge tests two models of the fake CLI.

    Args:
        real_groups: The real handlers.
        world: The computer.

    Returns:
        The computer.
    """
    handler = world.bridge.handlers["controls"]
    assert isinstance(handler, controls_module.Handler)
    rows = {name: _row(name) for name in ("m1", "m2")}
    handler.read_choices = lambda _limits: cast(Any, type("Choices", (), {"models": rows}))
    first = handler.settings
    replace_part(handler, "settings", lambda chat: controls_module.Handler.settings(handler, chat) or first(chat))
    return world


async def _idle() -> None:
    """Wait for the end of the turn."""
    await until(lambda: not live_turns.running(CHAT))


async def _plan_of(computer: World, phone: Any) -> dict[str, Any]:
    """Let the desk ask for a plan, and read it on the phone.

    Args:
        computer: The computer.
        phone: The phone.

    Returns:
        The field ``plan``.
    """
    computer.script = _plans
    await computer.desk(interaction_mode="plan").task
    await _idle()
    computer.script = finish_turn
    return (await phone.ask("controls.read", chat=CHAT))["body"]["plan"]


async def test_the_phone_changes_what_the_next_turn_runs_with(computer: World) -> None:
    """Each command reaches the next turn, the answer of ``controls.read`` and the snapshot of the chat."""
    await computer.change(max_mode="auto")
    phone = await computer.phone()
    await computer.desk(reasoning_effort="high").task
    await _idle()
    for command, body in (
        ("controls.model", {"model": "m2", "effort": "low"}),
        ("controls.fast", {"fast": True}),
        ("controls.permission_mode", {"permission_mode": "auto"}),
        ("controls.plan_mode", {"plan_mode": True}),
    ):
        assert (await phone.ask(command, body, chat=CHAT))["code"] == "ok", command
    read = (await phone.ask("controls.read", chat=CHAT))["body"]
    assert [row["model"] for row in read["models"]] == ["m1", "m2"]
    shown = {"permission_mode": "auto", "plan_mode": True, "fast": True, "model": "m2", "effort": "low"}
    assert {name: read[name] for name in shown} == shown
    snapshot = (await phone.ask("chats.open", chat=CHAT))["body"]
    assert (snapshot["permission_mode"], snapshot["plan_mode"], snapshot["effort"]) == ("auto", True, "low")
    assert (await phone.ask("chats.send", {"text": "go", "client_turn_id": "phone-1"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(computer.calls) == 2)
    await _idle()
    call = computer.calls[-1]
    assert (call["trust_mode"], call["cli_settings"].effort, call["cli_settings"].fast_mode) == ("auto", "low", True)
    log = [row.detail for row in computer.rows(RemoteControlCommandModel) if row.command == "controls.permission_mode"]
    assert log == [{"mode": "auto"}]


async def test_the_desk_decides_again_with_its_next_message(computer: World) -> None:
    """The newest real change of the desk and the phone wins, and nothing stays after phone control went off."""
    phone = await computer.phone()
    assert (await phone.ask("controls.effort", {"effort": "low"}, chat=CHAT))["code"] == "ok"
    await computer.desk(reasoning_effort="high", mode="auto").task
    await _idle()
    assert (await phone.ask("controls.read", chat=CHAT))["body"]["effort"] == "low", "the window sent an old value"
    call, message = computer.calls[-1], computer.messages()[0]
    assert (call["trust_mode"], call["cli_settings"].effort) == ("supervised", "low")
    assert (message.router_metadata or {})["turn_settings"]["effort"] == "low"
    _, state = await desk_answers(computer.app, "/local/remote-control", method="GET")
    shown = state["chat_settings"][CHAT]
    assert (shown["effort"], shown["mode"]) == ("low", "supervised")
    await computer.desk(reasoning_effort="high", seen_phone_change=shown["change"]).task
    await _idle()
    assert (await phone.ask("controls.read", chat=CHAT))["body"]["effort"] == "high"
    assert (await phone.ask("controls.effort", {}, chat=CHAT))["code"] == "ok"
    assert "effort" not in (await phone.ask("controls.read", chat=CHAT))["body"], "no effort is the default"
    handler = cast(controls_module.Handler, computer.bridge.handlers["controls"])
    assert handler.controls.kept(CHAT) is not None
    await computer.change(enabled=False)
    assert handler.controls.kept(CHAT) is None
    _, state = await desk_answers(computer.app, "/local/remote-control", method="GET")
    assert state["chat_settings"] == {}


@pytest.mark.parametrize(
    ("limits", "mode", "reason"),
    [
        ({}, "auto", "mode_above_limit"),
        ({}, "full_access", "full_access_off"),
        ({"max_mode": "auto"}, "full_access", "full_access_off"),
    ],
)
async def test_a_mode_above_the_limit_says_why(computer: World, limits: Any, mode: str, reason: str) -> None:
    """The computer refuses the mode, and changes nothing."""
    await computer.change(**limits)
    phone = await computer.phone()
    answer = await phone.ask("controls.permission_mode", {"permission_mode": mode}, chat=CHAT)
    assert (answer["code"], answer["reason"]) == ("not_allowed", reason)
    assert (await phone.ask("controls.read", chat=CHAT))["body"]["permission_mode"] == "supervised"


async def test_an_unknown_model_or_another_account_is_refused(computer: World) -> None:
    """A phone picks only a model of the list, and cannot change the account."""
    phone = await computer.phone()
    for body in ({"model": "m9"}, {"model": "m2", "account_id": "a"}):
        assert (await phone.ask("controls.model", body, chat=CHAT))["reason"] == "model_not_found"


async def test_a_change_reaches_no_running_turn_and_no_queued_message(computer: World) -> None:
    """A wider mode does not widen the turn that runs, or a message that waits since before the change."""
    await computer.change(max_mode="auto")
    phone = await computer.phone()
    release = asyncio.Event()
    computer.script = holding(release)
    window = computer.desk(mode="supervised")
    await until(lambda: "working" in window.text)
    await put(phone, "two")
    assert (await phone.ask("controls.permission_mode", {"permission_mode": "auto"}, chat=CHAT))["code"] == "ok"
    assert (await computer.turn()).settings.mode == ChatMode.SUPERVISED
    assert queue_of(computer).messages[0].settings.mode == ChatMode.SUPERVISED
    computer.script = finish_turn
    release.set()
    await until(lambda: len(computer.calls) == 2)
    await _idle()
    assert computer.calls[-1]["trust_mode"] == "supervised"
    assert (await phone.ask("controls.read", chat=CHAT))["body"]["permission_mode"] == "auto"


async def test_a_phone_approves_a_plan_one_time(computer: World) -> None:
    """The work starts in the picked mode with no plan mode, and the plan is then old for each phone."""
    await computer.change(max_mode="auto_accept_edits")
    phone = await computer.phone()
    plan = await _plan_of(computer, phone)
    assert (plan["text"], plan["complete"]) == (_PLAN, True)
    assert (await phone.ask("chats.open", chat=CHAT))["body"]["plan"] == plan
    ids = {"chat": CHAT, "turn": plan["turn_id"]}
    body = {"plan_id": plan["plan_id"], "decision": "approve", "permission_mode": "auto_accept_edits"}
    wide = await phone.ask("controls.answer_plan", {**body, "permission_mode": "auto"}, **ids)
    assert (wide["code"], wide["reason"]) == ("not_allowed", "mode_above_limit")
    old = await phone.ask("controls.answer_plan", {**body, "plan_id": "another"}, **ids)
    assert (old["code"], old["reason"]) == ("failed", "old_plan")
    assert (await phone.ask("controls.answer_plan", body, **ids))["code"] == "ok"
    await until(lambda: len(computer.calls) == 2)
    await _idle()
    call = computer.calls[-1]
    assert (call["trust_mode"], call["user_message"]) == ("auto_accept_edits", session_controls.PLAN_PROMPT + _PLAN)
    assert (await phone.ask("controls.answer_plan", body, **ids))["reason"] == "old_plan"
    read = (await phone.ask("controls.read", chat=CHAT))["body"]
    assert (read["plan_mode"], "plan" in read, len(computer.calls)) == (False, False, 2)


async def test_an_answer_to_a_plan_that_waits_for_the_chat_does_not_hold_the_other_commands(
    computer: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A desk turn can hold the chat before anyone sees it. The phone can still allow its request."""
    await computer.change(session_approval=True)
    phone = await computer.phone()
    plan = await _plan_of(computer, phone)
    loop, began, go = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def left_account(_req: Any) -> None:
        """Hold the lock of the chat until the test goes on."""
        loop.call_soon_threadsafe(began.set)
        go.wait(10)

    monkeypatch.setattr(agent_mod, "_left_account_provider", left_account)
    computer.script = asks
    computer.desk()
    await began.wait()
    body = {"plan_id": plan["plan_id"], "decision": "feedback", "text": "Shorter."}
    waiting = phone.command("controls.answer_plan", body, chat=CHAT, turn=plan["turn_id"])
    handler: Any = computer.bridge.handlers["chats"]
    await until(lambda: handler._busy[CHAT])
    go.set()
    turn = await computer.turn()
    await until(lambda: turn.approvals)
    [approval] = (await phone.ask("chats.open", chat=CHAT))["body"]["approvals"]
    computer.script = finish_turn
    ids = answer_ids(approval)
    allowed = await phone.ask("controls.approve_session", {"request_hash": approval_hash(approval)}, **ids)
    assert allowed["code"] == "ok"
    assert (await phone.result(waiting))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))


async def test_a_phone_gets_a_part_of_a_long_plan_and_cannot_approve_it(
    computer: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat opens, the cut is visible, and only feedback is possible."""
    monkeypatch.setitem(globals(), "_PLAN", "\ud800" + "x" * 100_000)
    phone = await computer.phone()
    plan = await _plan_of(computer, phone)
    assert (len(plan["text"]), plan["text"][-3:], plan["complete"]) == (100_000, "[…]", False)
    opened = await phone.ask("chats.open", chat=CHAT)
    assert (opened["code"], opened["body"]["plan"]) == ("ok", plan)
    ids = {"chat": CHAT, "turn": plan["turn_id"]}
    body = {"plan_id": plan["plan_id"], "decision": "approve", "permission_mode": "supervised"}
    answer = await phone.ask("controls.answer_plan", body, **ids)
    assert (answer["code"], answer["reason"], len(computer.calls)) == ("failed", "plan_too_long", 1)
    body = {"plan_id": plan["plan_id"], "decision": "feedback", "text": "Shorter."}
    assert (await phone.ask("controls.answer_plan", body, **ids))["code"] == "ok"


async def test_feedback_keeps_plan_mode_on_the_computer(computer: World) -> None:
    """The text of the person is the next message, and the chat still plans."""
    phone = await computer.phone()
    plan = await _plan_of(computer, phone)
    body = {"plan_id": plan["plan_id"], "decision": "feedback", "text": "Keep the cache."}
    assert (await phone.ask("controls.answer_plan", body, chat=CHAT, turn=plan["turn_id"]))["code"] == "ok"
    await until(lambda: len(computer.calls) == 2)
    await _idle()
    assert computer.calls[-1]["user_message"] == "Keep the cache."
    assert (await phone.ask("controls.read", chat=CHAT))["body"]["plan_mode"] is True


async def test_a_phone_approves_for_the_session_only_when_the_switch_is_on(computer: World) -> None:
    """The request offers it and names its reach. The computer checks its switch and the hash again."""
    phone = await computer.phone()
    approval = await waiting_approval(computer, phone)
    assert ("accept_for_session" in approval["choices"], approval["session_reach"]) == (True, "kind")
    ids, good = answer_ids(approval), {"request_hash": approval_hash(approval)}
    off = await phone.ask("controls.approve_session", good, **ids)
    assert (off["code"], off["reason"]) == ("not_allowed", "session_off")
    await computer.change(session_approval=True)
    wrong = await phone.ask("controls.approve_session", {"request_hash": "A" * 43}, **ids)
    assert wrong["code"] == "request_changed"
    assert (await phone.ask("controls.approve_session", good, **ids))["code"] == "ok"
    await _idle()
    assert computer.factory.sessions[0].answers == {"r1": ApprovalDecision.ACCEPT_FOR_SESSION}
    assert (await phone.ask("controls.approve_session", good, **ids))["code"] == "not_waiting"
    handler = cast(controls_module.Handler, computer.bridge.handlers["controls"])
    await until(lambda: not handler.controls._allowed)


async def test_a_session_approval_ends_with_its_turn_also_after_phone_control_went_off(
    computer: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody listens to the turn when it ends. The approval must not count for a later turn."""
    hold = asyncio.Event()
    asks = test_remote_bridge.asks

    async def asks_and_waits(config: Any, provider: Any) -> Any:
        """Ask for one command, and go on after the answer until the test lets it end."""
        async for event in asks(config, provider):
            if isinstance(event, TurnCompleted):
                await hold.wait()
            yield event

    monkeypatch.setattr(test_remote_bridge, "asks", asks_and_waits)
    phone = await computer.phone()
    await computer.change(session_approval=True)
    approval = await waiting_approval(computer, phone)
    turn = await computer.turn()
    good = {"request_hash": approval_hash(approval)}
    assert (await phone.ask("controls.approve_session", good, **answer_ids(approval)))["code"] == "ok"
    handler = cast(controls_module.Handler, computer.bridge.handlers["controls"])
    [action] = handler.controls._allowed[CHAT]
    session = json.dumps([str(local_workspace(CHAT) / "session.json"), "x"])
    session_controls._SESSION_ALLOWED[session] = {json.dumps(["fake", *action])}
    await computer.change(enabled=False)
    await until(lambda: live_turns.listener is None)
    assert not turn.ended
    hold.set()
    await until(lambda: turn.ended)
    assert (handler.controls._allowed, session_controls._SESSION_ALLOWED[session]) == ({}, set())


@pytest.mark.parametrize(
    ("chat_reach", "helper", "reach"),
    [
        ("kind", "fx", None),
        ("kind", "acp:any", None),
        ("kind", "", None),
        ("action", "codex-cli", "kind"),
        ("action", "claude-code", "kind"),
        ("kind", "opencode", "action"),
    ],
)
async def test_the_cli_of_a_helper_decides_the_reach(
    computer: World, monkeypatch: pytest.MonkeyPatch, chat_reach: Any, helper: str, reach: str | None
) -> None:
    """A helper can run on another CLI than the chat. An unknown CLI offers no session."""
    monkeypatch.setitem(requests._SESSION_REACH, "fake", chat_reach)
    await computer.change(session_approval=True)
    real = generalist._ask_native_approval

    async def of_helper(registry: Any, emit: Any, owner: Any, pending: dict[str, Any]) -> Any:
        """Ask as the helper's CLI does."""
        return await real(registry, emit, owner, {**pending, "x_session_cli": helper})

    monkeypatch.setattr(generalist, "_ask_native_approval", of_helper)
    phone = await computer.phone()
    approval = await waiting_approval(computer, phone)
    assert approval.get("session_reach") == reach
    assert ("accept_for_session" in approval["choices"]) == (reach is not None)
    good = {"request_hash": approval_hash(approval)}
    answer = await phone.ask("controls.approve_session", good, **answer_ids(approval))
    assert answer["code"] == "ok" if reach else answer["reason"] == "not_offered"


async def test_a_cli_that_keeps_the_answer_offers_no_session(computer: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone gets no button, and a command that comes anyway is refused and answers nothing."""
    monkeypatch.delitem(requests._SESSION_REACH, "fake")
    await computer.change(session_approval=True)
    phone = await computer.phone()
    approval = await waiting_approval(computer, phone)
    assert "accept_for_session" not in approval["choices"]
    assert "session_reach" not in approval
    ids, good = answer_ids(approval), {"request_hash": approval_hash(approval)}
    answer = await phone.ask("controls.approve_session", good, **ids)
    assert (answer["code"], answer["reason"]) == ("failed", "not_offered")
    assert computer.factory.sessions[0].answers == {}
