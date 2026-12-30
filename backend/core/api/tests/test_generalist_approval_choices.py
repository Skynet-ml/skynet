"""Test the chat's three approval choices, decline notes and the Jev auto-review (SKY-706).

Pins the chat-rule bounds (one exact tool, one user, one chat, never the
always-confirm or spend tools), the decline note that reaches the agent, the
extras that cross replicas, and the auto-review's allow, deny, error fallback,
wallet reservation and redaction.
"""

from __future__ import annotations

import asyncio
import json
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import dspy
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.budgets import BudgetInsufficientError
from ...billing.tests.test_decision_dispatch import CATALOG
from ...config import settings
from ...local.chat_providers.kept_clis import ScheduledPrompt
from ...models import ModelConfig
from ...service_gateway.agents import approval_choices, cli_turn
from ...service_gateway.agents import auto_review as review_mod
from ...service_gateway.agents import generalist as generalist_module
from ...service_gateway.agents.approval_choices import (
    DECLINE_NOTE_MAX_CHARS,
    post_approval_choice,
    take_approval_choice,
)
from ...service_gateway.agents.auto_review import (
    AutoReviewer,
    AutoReviewVerdict,
    parse_decision,
    review_request,
    send_protected_review,
)
from ...service_gateway.agents.chat_network_request import HostRequest
from ...service_gateway.agents.chat_repo import PULL_REQUEST_TOOL
from ...service_gateway.agents.chat_repo_publish import ChangeRefusedError, PreparedChange, approved_change
from ...service_gateway.agents.generalist import (
    _ALWAYS_CONFIRM_TOOLS,
    _NO_CHAT_RULE_TOOLS,
    CHAT_RULES_MAX_TOOLS,
    ApprovalRegistry,
    TrustMode,
    WizardState,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    approval_key,
    chat_rule_allowed,
    chat_rules,
)
from ...service_gateway.agents.local_command_runner import SessionTable
from ...service_gateway.agents.steering import SteerStore
from ...service_gateway.agents.subagents import StopUnconfirmedError
from ...service_gateway.optimization.blackbox.classification import ClassificationError
from ...storage.models import (
    AgentConversationModel,
    AgentSteerMessageModel,
    AgentSteerTurnModel,
    Base,
    BillingCustomerModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
)
from ..routers import generalist_agent as agent_mod
from ..routers.generalist_agent import ConfirmApprovalRequest, GeneralistAgentRequest
from .conftest import TEST_USER, bypass_auth

_SPEND_TOOLS = (
    "submit_unified_run_optimize_post",
    "clone_job_optimizations",
    "retry_job_optimizations",
    "resume_job_optimizations",
    "restart_job_optimizations",
)


@pytest.fixture(autouse=True)
def _fresh_steer_store(monkeypatch: pytest.MonkeyPatch) -> SteerStore:
    """Give each test its own in-process steer store.

    Args:
        monkeypatch: Replaces the shared store.

    Returns:
        The isolated store.
    """
    store = SteerStore()
    monkeypatch.setattr(approval_choices, "get_steer_store", lambda: store)
    return store


def _tool(name: str, calls: list[dict[str, Any]] | None = None) -> dspy.Tool:
    """Build a tool that records its calls and returns ``"ran"``.

    Args:
        name: The tool name.
        calls: Receives the kwargs of each call.

    Returns:
        The tool.
    """

    async def func(**kwargs: Any) -> str:
        """Record the call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            ``"ran"``.
        """
        if calls is not None:
            calls.append(kwargs)
        return "ran"

    return dspy.Tool(func=func, name=name, desc="test tool", args={}, arg_types={}, arg_desc={})


def _wrap(
    name: str,
    events: list[dict[str, Any]],
    registry: ApprovalRegistry,
    flag: _TurnAuthoringFlag,
    *,
    trust_mode: str = "supervised",
    owner: str | None = "alice",
    calls: list[dict[str, Any]] | None = None,
) -> dspy.Tool:
    """Wrap a recording tool with the approval gate.

    Args:
        name: The tool name.
        events: Receives the emitted events.
        registry: The approval registry.
        flag: The turn state shared by the turn's wrappers.
        trust_mode: The chat mode.
        owner: The stream's owner.
        calls: Receives the kwargs of each call that ran.

    Returns:
        The wrapped tool.
    """
    return _wrap_tool_with_approval(
        _tool(name, calls),
        trust_mode=trust_mode,  # type: ignore[arg-type]
        registry=registry,
        emit=events.append,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=flag,
        approval_owner=owner,
    )


async def _pending(events: list[dict[str, Any]], count: int = 1) -> dict[str, Any]:
    """Wait for the ``count``-th ``pending_approval`` event.

    Args:
        events: The emitted events.
        count: Which pending event to wait for, counted from 1.

    Returns:
        The event's data.
    """
    for _ in range(200):
        pending = [e for e in events if e["event"] == "pending_approval"]
        if len(pending) >= count:
            return pending[count - 1]["data"]
        await asyncio.sleep(0.01)
    raise AssertionError("no pending_approval event")


def _resolved(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the data of every ``approval_resolved`` event.

    Args:
        events: The emitted events.

    Returns:
        The event data, in order.
    """
    return [e["data"] for e in events if e["event"] == "approval_resolved"]


@pytest.mark.parametrize("tool", sorted(_ALWAYS_CONFIRM_TOOLS | _NO_CHAT_RULE_TOOLS))
def test_no_chat_rule_covers_the_always_confirm_spend_or_settings_tools(tool: str) -> None:
    """The protected, spend and settings tools ask on every call.

    Args:
        tool: A tool a chat rule may never cover.
    """
    assert not chat_rule_allowed(tool)
    assert chat_rules([tool]) == set()


def test_every_spend_tool_is_excluded() -> None:
    """Each tool that spends the balance is in the exclusion set."""
    assert set(_SPEND_TOOLS) <= _NO_CHAT_RULE_TOOLS
    assert "change_setting" in _NO_CHAT_RULE_TOOLS


@pytest.mark.parametrize(
    "tool", ["delete_job_optimizations", "rename_job_optimizations", "toggle_pin_job_optimizations"]
)
def test_a_chat_rule_covers_an_exact_gated_tool(tool: str) -> None:
    """A tool that asks in Ask mode and spends nothing may get a chat rule.

    Args:
        tool: An eligible tool.
    """
    assert chat_rule_allowed(tool)


@pytest.mark.parametrize(
    "tool", ["", "list_jobs_optimizations", "delete_job_optimizations ", "DELETE_JOB_OPTIMIZATIONS", "delete_*", "*"]
)
def test_unknown_padded_or_pattern_names_get_no_rule(tool: str) -> None:
    """A rule names one exact gated tool; no pattern, case change or padding matches.

    Args:
        tool: A name that is not an exact gated tool.
    """
    assert chat_rules([tool]) == set()


def test_chat_rules_keep_a_bounded_list() -> None:
    """Only the first names up to the bound count."""
    names = ["toggle_pin_job_optimizations"] * CHAT_RULES_MAX_TOOLS + ["delete_job_optimizations"]
    assert chat_rules(names) == {"toggle_pin_job_optimizations"}


def test_the_turn_request_bounds_its_chat_rules() -> None:
    """The turn request refuses an over-long list or name."""
    too_many = ["toggle_pin_job_optimizations"] * (CHAT_RULES_MAX_TOOLS + 1)
    with pytest.raises(ValidationError) as refused:
        GeneralistAgentRequest.model_validate({"user_message": "hi", "chat_allowed_tools": too_many})
    assert [error["loc"] for error in refused.value.errors()] == [("chat_allowed_tools",)]
    with pytest.raises(ValidationError) as refused:
        GeneralistAgentRequest.model_validate({"user_message": "hi", "chat_allowed_tools": ["x" * 129]})
    assert [error["loc"] for error in refused.value.errors()] == [("chat_allowed_tools", 0)]


def test_the_confirm_request_bounds_the_note_and_the_scope() -> None:
    """A note over 500 characters or an unknown scope is refused."""
    with pytest.raises(ValidationError) as refused:
        ConfirmApprovalRequest(call_id="c", approved=False, note="n" * (DECLINE_NOTE_MAX_CHARS + 1))
    assert [error["loc"] for error in refused.value.errors()] == [("note",)]
    with pytest.raises(ValidationError) as refused:
        ConfirmApprovalRequest.model_validate({"call_id": "c", "approved": True, "scope": "forever"})
    assert [error["loc"] for error in refused.value.errors()] == [("scope",)]
    assert ConfirmApprovalRequest(call_id="c", approved=True).scope == "once"


async def test_a_chat_rule_skips_the_prompt_for_its_tool_only() -> None:
    """A rule for one tool lets it run; another gated tool still asks."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.chat_allowed = chat_rules(["delete_job_optimizations"])
    assert await _wrap("delete_job_optimizations", events, registry, flag).func._async_body() == "ran"
    assert not [e for e in events if e["event"] == "pending_approval"]

    call = asyncio.create_task(_wrap("toggle_pin_job_optimizations", events, registry, flag).func._async_body())
    pending = await _pending(events)
    assert pending["tool"] == "toggle_pin_job_optimizations"
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"


_CHANGE = PreparedChange(
    repository="acme/shop",
    commit="c" * 40,
    base="dev",
    on_branch=True,
    branch="skynet/chat-1",
    patch="patch",
    title="Fix",
    body="",
    card={"repository": "acme/shop"},
)


@pytest.mark.parametrize("tool", sorted(_ALWAYS_CONFIRM_TOOLS - {"request_secret"}) + list(_SPEND_TOOLS))
async def test_a_forged_rule_never_skips_a_protected_or_spend_prompt(tool: str, tmp_path: Path) -> None:
    """A name put into the turn's rules without the filter still asks.

    Args:
        tool: A tool a rule may never cover.
        tmp_path: Pytest's temporary directory.
    """
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.chat_allowed = {tool}
    flag.prepare_pull_request = lambda _arguments: _CHANGE
    flag.prepare_host = lambda _arguments: HostRequest("env-1", "Tools", "api.example.com", "r")
    # use_folder refuses a missing folder before its card, so it gets a real one. Pytest resolves tmp_path.
    kwargs = {"path": str(tmp_path), "reason": "r"} if tool == "use_folder" else {}
    for mode in ("supervised", "auto"):
        call = asyncio.create_task(_wrap(tool, events, registry, flag, trust_mode=mode).func._async_body(**kwargs))
        pending = await _pending(events, 1 if mode == "supervised" else 2)
        assert pending["chat_rule"] is False
        registry.resolve(approval_key(pending["id"], "alice"), False)
        assert await call == "User declined"


async def test_allow_for_this_chat_adds_the_rule_for_later_calls() -> None:
    """The second choice lets later calls of the same tool run in this turn."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    tool = _wrap("delete_job_optimizations", events, registry, flag)
    call = asyncio.create_task(tool.func._async_body())
    pending = await _pending(events)
    assert pending["chat_rule"] is True
    post_approval_choice("alice", pending["id"], "conversation", None)
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert _resolved(events)[-1]["scope"] == "conversation"
    assert flag.chat_allowed == {"delete_job_optimizations"}

    assert await tool.func._async_body() == "ran"
    assert len([e for e in events if e["event"] == "pending_approval"]) == 1


async def test_allow_for_this_chat_is_ignored_for_a_spend_tool() -> None:
    """A conversation scope on a spend tool stays a one-time approval."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    call = asyncio.create_task(_wrap("submit_unified_run_optimize_post", events, registry, flag).func._async_body())
    pending = await _pending(events)
    post_approval_choice("alice", pending["id"], "conversation", None)
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert _resolved(events)[-1]["scope"] == "once"
    assert flag.chat_allowed == set()


async def test_another_users_extras_never_reach_the_call() -> None:
    """Extras posted by another account are not read; only the owner's count."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    call = asyncio.create_task(_wrap("delete_job_optimizations", events, registry, flag).func._async_body())
    pending = await _pending(events)
    post_approval_choice("mallory", pending["id"], "conversation", None)
    assert registry.resolve(approval_key(pending["id"], "mallory"), True) is False
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert _resolved(events)[-1]["scope"] == "once"
    assert flag.chat_allowed == set()


async def test_a_rule_stays_in_its_own_chat() -> None:
    """A new turn state, as another chat gets, starts with no rules."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    first = _TurnAuthoringFlag()
    call = asyncio.create_task(_wrap("delete_job_optimizations", events, registry, first).func._async_body())
    pending = await _pending(events)
    post_approval_choice("alice", pending["id"], "conversation", None)
    registry.resolve(approval_key(pending["id"], "alice"), True)
    await call

    other = _TurnAuthoringFlag()
    second = asyncio.create_task(_wrap("delete_job_optimizations", events, registry, other).func._async_body())
    pending = await _pending(events, 2)
    registry.resolve(approval_key(pending["id"], "alice"), False)
    assert await second == "User declined"


async def test_a_decline_note_reaches_the_agent_bounded_and_clean() -> None:
    """The note goes to the agent as quoted user text, clipped and without control characters."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    calls: list[dict[str, Any]] = []
    flag = _TurnAuthoringFlag()
    call = asyncio.create_task(
        _wrap("delete_job_optimizations", events, registry, flag, calls=calls).func._async_body()
    )
    pending = await _pending(events)
    note = "Archive it instead\x00\x1b[31m" + "x" * 1000
    post_approval_choice("alice", pending["id"], "once", note)
    registry.resolve(approval_key(pending["id"], "alice"), False)
    result = await call
    assert calls == []
    assert result.startswith('User declined. The user said instead: "Archive it instead[31m')
    assert "\x00" not in result
    assert "\x1b" not in result
    shown = _resolved(events)[-1]["note"]
    assert len(shown) == DECLINE_NOTE_MAX_CHARS
    end = [e for e in events if e["event"] == "tool_end"][-1]["data"]
    assert end["status"] == "error"
    assert end["result"] == result


@pytest.mark.parametrize("collected", [False, True])
async def test_an_approval_comment_needs_a_caller_that_passes_it_on(collected: bool) -> None:
    """The card offers a comment, and the chat shows it, only when the model will get it.

    Args:
        collected: Whether the caller of the tool collects comments.
    """
    comments: list[str] | None = [] if collected else None
    approval_choices.approval_comments.set(comments)
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    call = asyncio.create_task(_wrap("delete_job_optimizations", events, registry, flag).func._async_body())
    pending = await _pending(events)
    assert pending.get("comment", False) is collected
    post_approval_choice("alice", pending["id"], "once", "keep a copy")
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert _resolved(events)[-1].get("note") == ("keep a copy" if collected else None)
    if collected:
        assert comments == ['The user allowed delete_job_optimizations and wrote: "keep a copy"']


def test_the_extras_cross_replicas_through_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """A confirm on one replica stores the extras; the stream's replica reads them once.

    Args:
        monkeypatch: Points each side at its own store bound to one database.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    AgentSteerMessageModel.__table__.create(engine)
    AgentSteerTurnModel.__table__.create(engine)
    confirm_side, stream_side = SteerStore(), SteerStore()
    confirm_side.bind_engine(engine)
    stream_side.bind_engine(engine)
    monkeypatch.setattr(approval_choices, "get_steer_store", lambda: confirm_side)
    post_approval_choice("alice", "abc", "once", "Use the copy")
    monkeypatch.setattr(approval_choices, "get_steer_store", lambda: stream_side)
    assert take_approval_choice("bob", "abc").note == ""
    assert take_approval_choice("alice", "abc").note == "Use the copy"
    assert take_approval_choice("alice", "abc").note == ""


def test_the_confirm_route_stores_the_extras_before_the_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route stores the note under the caller, then resolves the call.

    Args:
        monkeypatch: Replaces the approval registry.
    """
    seen: list[str] = []

    class _Registry:
        """Record what the steer store held when the decision landed."""

        def resolve_or_persist(self, key: str, approved: bool) -> bool:
            """Record the stored note and accept the decision.

            Args:
                key: The approval key.
                approved: The decision.

            Returns:
                True.
            """
            seen.append(take_approval_choice(TEST_USER.username, "call1").note)
            return True

    monkeypatch.setattr(agent_mod, "get_approval_registry", _Registry)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/confirm",
        json={"call_id": "call1", "approved": False, "note": "Rename it instead"},
    )
    assert response.status_code == 200
    assert seen == ["Rename it instead"]


def test_the_confirm_route_carries_a_cancel_to_the_waiting_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A decline with T3's ``cancel`` scope reaches the waiting host CLI card as ``cancel``.

    Args:
        monkeypatch: Replaces the approval registry.
    """
    decided: list[bool] = []

    class _Registry:
        """Record the decision."""

        def resolve_or_persist(self, key: str, approved: bool) -> bool:
            """Record the decision and accept it.

            Args:
                key: The approval key.
                approved: The decision.

            Returns:
                True.
            """
            decided.append(approved)
            return True

    monkeypatch.setattr(agent_mod, "get_approval_registry", _Registry)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/confirm",
        json={"call_id": "call1", "approved": False, "scope": "cancel"},
    )
    assert response.status_code == 200
    assert decided == [False]
    assert take_approval_choice(TEST_USER.username, "call1").scope == "cancel"


@pytest.mark.parametrize(
    ("result", "status", "body"),
    [
        (("stopped", "cancelled"), 200, {"outcome": "cancelled"}),
        (("unknown", None), 404, None),
        (("forbidden", None), 403, None),
        (("unconfirmed", None), 409, None),
    ],
)
def test_the_subagent_stop_route_returns_the_native_outcome(
    monkeypatch: pytest.MonkeyPatch, result: tuple[str, str | None], status: int, body: dict[str, str] | None
) -> None:
    """The stop route asks the turn's registry as the caller and maps each answer to its status.

    Args:
        monkeypatch: Replaces the subagent registry.
        result: What the registry answers.
        status: The expected HTTP status.
        body: The expected body for a stop, or ``None``.
    """
    asked: list[tuple[str, str]] = []

    class _Stops:
        """Record the stop and give the chosen answer."""

        def stop(self, call_id: str, owner: str) -> tuple[str, str | None]:
            """Record the call.

            Args:
                call_id: The subagent call.
                owner: The caller.

            Returns:
                The chosen answer.
            """
            asked.append((call_id, owner))
            return result

    monkeypatch.setattr(agent_mod, "get_subagent_stops", _Stops)
    monkeypatch.setattr(settings, "local_mode", True)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post("/optimizations/generalist-agent/subagent-stop", json={"call_id": "toolu_a"})
    assert response.status_code == status
    if body is not None:
        assert response.json() == body
    assert asked == [("toolu_a", TEST_USER.username)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/optimizations/generalist-agent/subagent-stop", {"call_id": "toolu_a"}),
        ("/optimizations/generalist-agent/input", {"call_id": "abc123", "answers": {"q1": ["Postgres"]}}),
    ],
)
def test_the_host_cli_routes_are_hidden_outside_the_mac_app(
    monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any]
) -> None:
    """A hosted server answers the host CLI routes with 404, even for a live id; only the Mac app runs host CLIs.

    Args:
        monkeypatch: Turns local mode off and makes both registries answer.
        path: The host CLI route.
        body: A valid request body.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(
        agent_mod, "get_subagent_stops", lambda: SimpleNamespace(stop=lambda *a: ("stopped", "completed"))
    )
    monkeypatch.setattr(agent_mod, "get_user_input_registry", lambda: SimpleNamespace(resolve=lambda *a: "resolved"))
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post(path, json=body)
    assert response.status_code == 404


@pytest.mark.parametrize("trust_mode", [["auto"], {"mode": "auto"}, 3])
def test_a_trust_mode_that_is_not_text_fails_validation(trust_mode: object) -> None:
    """A list or dict trust mode is a validation error (HTTP 422), not a ``TypeError`` (HTTP 500).

    Args:
        trust_mode: A value that is not text.
    """
    with pytest.raises(ValidationError) as refused:
        GeneralistAgentRequest.model_validate({"user_message": "hi", "trust_mode": trust_mode})
    assert {error["loc"][0] for error in refused.value.errors()} == {"trust_mode"}


class _BrokenStore:
    """A steer store whose database is down."""

    def post(self, *args: Any) -> None:
        """Fail like a lost database connection.

        Args:
            *args: Ignored.

        Raises:
            OperationalError: Always.
        """
        raise OperationalError("insert", {}, Exception("database is down"))

    def take(self, *args: Any) -> None:
        """Fail like a lost database connection.

        Args:
            *args: Ignored.

        Raises:
            OperationalError: Always.
        """
        raise OperationalError("select", {}, Exception("database is down"))


def test_the_confirm_route_resolves_the_decision_when_the_extras_store_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database error on the extras drops only the extras; the decision still lands.

    Args:
        monkeypatch: Breaks the steer store and records the decision.
    """
    decided: list[bool] = []

    class _Registry:
        """Record the decision."""

        def resolve_or_persist(self, key: str, approved: bool) -> bool:
            """Record the decision and accept it.

            Args:
                key: The approval key.
                approved: The decision.

            Returns:
                True.
            """
            decided.append(approved)
            return True

    monkeypatch.setattr(approval_choices, "get_steer_store", _BrokenStore)
    monkeypatch.setattr(agent_mod, "get_approval_registry", _Registry)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router())
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/confirm",
        json={"call_id": "call1", "approved": True, "scope": "conversation"},
    )
    assert response.status_code == 200
    assert decided == [True]


async def test_an_approved_call_runs_once_when_the_extras_store_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A storage error while reading the extras counts as no extras, so the approved call still runs.

    Args:
        monkeypatch: Breaks the steer store.
    """
    monkeypatch.setattr(approval_choices, "get_steer_store", _BrokenStore)
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    calls: list[dict[str, Any]] = []
    call = asyncio.create_task(
        _wrap("rename_job_optimizations", events, registry, flag, calls=calls).func._async_body()
    )
    pending = await _pending(events)
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert len(calls) == 1
    assert _resolved(events)[-1]["scope"] == "once"
    assert "rename_job_optimizations" not in flag.chat_allowed


def _decision(choice: Any = "allow", confidence: Any = 0.9, kind: str = "choice") -> bytes:
    """Build a Decisions API response body.

    Args:
        choice: The chosen option.
        confidence: The model's confidence.
        kind: The answer type.

    Returns:
        The JSON body.
    """
    answer = {"type": kind, "choice": choice, "probabilities": {}, "confidence": confidence}
    return json.dumps(
        {
            "model": "typesafe/jev-1.14",
            "answers": {"verdict": answer},
            "usage": {"input_tokens": 120, "output_tokens": 0, "cost": 0.00002},
            "id": "gen-dec-1-review",
            "provider": "TypeSafe",
        }
    ).encode()


def _reviewer(reply: Any) -> tuple[AutoReviewer, list]:
    """Build a reviewer whose sender returns ``reply`` and records its requests.

    Args:
        reply: The response body, or an exception to raise.

    Returns:
        The reviewer and the list of request bodies the sender got.
    """
    prompts: list = []

    def send(request: dict[str, Any]) -> bytes:
        """Return the fixed response.

        Args:
            request: The Decisions API body.

        Returns:
            The response body.
        """
        prompts.append(request)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return AutoReviewer(send=send, request="Rename my latest run to Q3"), prompts


async def test_an_allow_lets_the_safe_mutation_run_without_a_prompt() -> None:
    """In auto-safe mode an allow runs the call with one review."""
    events: list[dict[str, Any]] = []
    flag = _TurnAuthoringFlag()
    flag.auto_review, prompts = _reviewer(_decision("allow", 0.9))
    tool = _wrap("rename_job_optimizations", events, ApprovalRegistry(), flag, trust_mode="auto")
    assert await tool.func._async_body() == "ran"
    assert not [e for e in events if e["event"] == "pending_approval"]
    assert len(prompts) == 1


async def test_a_deny_stops_the_call_until_the_user_approves_anyway() -> None:
    """A deny shows the denial row; "Approve anyway" runs the call through the normal confirm."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    calls: list[dict[str, Any]] = []
    flag = _TurnAuthoringFlag()
    flag.auto_review, _ = _reviewer(_decision("deny", 0.8))
    tool = _wrap("rename_job_optimizations", events, registry, flag, trust_mode="auto", calls=calls)
    call = asyncio.create_task(tool.func._async_body())
    pending = await _pending(events)
    assert pending["auto_review"] == {"denied": True}
    assert calls == []
    registry.resolve(approval_key(pending["id"], "alice"), True)
    assert await call == "ran"
    assert _resolved(events)[-1]["auto_review_denied"] is True


@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("timeout"),
        b"not json",
        _decision("maybe"),
        _decision("allow", 0.49),
        _decision("deny", 0.3),
        _decision("allow", kind="refusal"),
    ],
)
async def test_a_failed_review_asks_the_user_and_never_allows(reply: Any) -> None:
    """An error, an unknown option or a low confidence falls back to the normal prompt, with no denial shown.

    Args:
        reply: A failing response.
    """
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.auto_review, prompts = _reviewer(reply)
    call = asyncio.create_task(
        _wrap("rename_job_optimizations", events, registry, flag, trust_mode="auto").func._async_body()
    )
    pending = await _pending(events)
    assert "auto_review" not in pending
    assert len(prompts) == 1
    registry.resolve(approval_key(pending["id"], "alice"), False)
    assert await call == "User declined"


async def test_a_review_that_times_out_asks_the_user() -> None:
    """A slow review counts as failed."""
    reviewer, prompts = _reviewer(_decision())
    send = reviewer._send
    reviewer._timeout = 0.01
    reviewer._send = lambda request: time.sleep(0.5) or send(request)
    assert await reviewer.review("rename_job_optimizations", {}) is None
    assert prompts == []
    reviewer._timeout = 5
    assert await reviewer.review("rename_job_optimizations", {}) is not None


async def test_the_review_masks_secrets_in_the_arguments() -> None:
    """Secret-like keys and credential-shaped values never reach the decision model."""
    reviewer, prompts = _reviewer(_decision("allow", 1))
    secret = "sk-or-v1-" + "a" * 48
    verdict = await reviewer.review(
        "update_wizard_state", {"api_key": "plain-value-123", "notes": f"use {secret}", "job_name": "Q3"}
    )
    assert verdict == AutoReviewVerdict(allowed=True, confidence=1.0)
    text = str(prompts[0])
    assert "plain-value-123" not in text
    assert secret not in text
    assert "Q3" in text
    assert "Rename my latest run to Q3" in text


async def test_the_review_runs_only_where_auto_safe_skips_the_prompt() -> None:
    """Read-only tools, destructive tools and Ask mode get no review."""
    flag = _TurnAuthoringFlag()
    flag.auto_review, prompts = _reviewer(_decision())
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    assert await _wrap("list_jobs_optimizations", events, registry, flag, trust_mode="auto").func._async_body()
    call = asyncio.create_task(
        _wrap("delete_job_optimizations", events, registry, flag, trust_mode="auto").func._async_body()
    )
    pending = await _pending(events)
    registry.resolve(approval_key(pending["id"], "alice"), False)
    await call
    assert prompts == []


def test_the_reviewer_uses_the_jev_decision_model() -> None:
    """The review model is TypeSafe Jev 1.14 under the auto-review role, and it passes the catalog check."""
    assert review_mod.AUTO_REVIEW_MODEL == "openrouter/typesafe/jev-1.14"
    assert review_mod.AUTO_REVIEW_ROLE == "auto_review"
    review_mod.require_known_model(review_mod.AUTO_REVIEW_MODEL, role=review_mod.AUTO_REVIEW_ROLE)


def test_the_review_request_keeps_the_request_and_the_call_as_state() -> None:
    """The user's request and the masked call go in ``state``; the question is a fixed allow or deny choice."""
    body = review_request("rename_job_optimizations", {"job_id": "j1", "token": "hidden-1"}, "Rename it")
    assert body is not None
    assert body["model"] == "typesafe/jev-1.14"
    assert body["state"]["user_latest_request"] == "Rename it"
    assert body["state"]["tool_call"]["name"] == "rename_job_optimizations"
    assert body["state"]["tool_call"]["args"]["job_id"] == "j1"
    assert "hidden-1" not in json.dumps(body)
    question = body["questions"]["verdict"]
    assert question["type"] == "choice"
    assert set(question["criteria"]) == {"allow", "deny"}
    assert "Rename it" not in question["instructions"]


def test_the_review_request_clips_only_the_user_request() -> None:
    """A long user request keeps its last 2000 characters; arguments that fit stay whole."""
    body = review_request("update_wizard_state", {"notes": "n" * 3000}, "x" * 5000)
    assert body is not None
    assert body["state"]["tool_call"]["args"] == {"notes": "n" * 3000}
    assert len(body["state"]["user_latest_request"]) == 2000


def test_arguments_too_long_to_show_get_no_review_request() -> None:
    """A call the reviewer cannot see in full gets no review body, so a hidden tail cannot pass."""
    assert review_request("update_wizard_state", {"notes": "n" * 3990, "tail": "drop"}, "x") is None


async def test_a_call_too_long_to_review_asks_the_user_with_no_paid_call() -> None:
    """Arguments over the limit skip the review, send nothing, and show the normal prompt with no denial."""
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    calls: list[dict[str, Any]] = []
    flag = _TurnAuthoringFlag()
    flag.auto_review, prompts = _reviewer(_decision("allow", 0.99))
    tool = _wrap("rename_job_optimizations", events, registry, flag, trust_mode="auto", calls=calls)
    call = asyncio.create_task(tool.func._async_body(new_name="n" * 5000))
    pending = await _pending(events)
    assert "auto_review" not in pending
    assert prompts == []
    assert calls == []
    registry.resolve(approval_key(pending["id"], "alice"), False)
    await call
    assert calls == []


@pytest.mark.parametrize(
    ("body", "allowed"),
    [(_decision("allow", 0.5), True), (_decision("deny", 0.99), False), (_decision("allow", 1), True)],
)
def test_the_decision_maps_to_a_verdict(body: bytes, allowed: bool) -> None:
    """A confident allow or deny maps to the verdict.

    Args:
        body: The response.
        allowed: The expected verdict.
    """
    assert parse_decision(body).allowed is allowed


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b'{"answers": {}}',
        b'{"answers": {"verdict": "allow"}}',
        _decision("Allow"),
        _decision("allow", None),
        _decision("allow", True),
        _decision("allow", "0.9"),
        _decision("allow", 1.5),
        _decision("allow", 0.2),
        _decision("allow", kind="score"),
    ],
)
def test_the_decision_parser_refuses_a_bad_answer(body: bytes) -> None:
    """No answer, another type, an unknown option or a missing, invalid or low confidence all raise.

    Args:
        body: A bad response.
    """
    with pytest.raises(ClassificationError):
        parse_decision(body)


class _Provider:
    """A synthetic OpenRouter that records each paid call and the ledger state it saw."""

    def __init__(self, engine: Any, status: int = 200) -> None:
        """Bind the provider to the test wallet.

        Args:
            engine: The test database.
            status: The status of each decision answer.
        """
        self.engine = engine
        self.status = status
        self.posts: list[httpx.Request] = []
        self.states_at_call: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer the price lookup and the decision call.

        Args:
            request: The outgoing request.

        Returns:
            Live-shaped prices, or a decision answer with a reported cost.
        """
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        self.posts.append(request)
        with Session(self.engine) as session:
            operation = session.scalar(select(ExecutionOperationModel))
            self.states_at_call.append(operation.state if operation else "none")
        if self.status >= 400:
            return httpx.Response(self.status, json={"error": {"message": "provider failed"}})
        return httpx.Response(200, content=_decision(), headers={"content-type": "application/json"})


@pytest.fixture
def wallet(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run the real reservation and settlement code over a synthetic provider.

    Args:
        tmp_path: Private database directory.
        monkeypatch: Replaces only the provider network and the privacy lookup.

    Returns:
        The test database, with 100 cents for ``alice``.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'review.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.commit()
    monkeypatch.setattr(settings, "usage_markup", 1.0)
    monkeypatch.setattr(review_mod, "data_policy_for", lambda username: "deny")
    return engine


def _route(monkeypatch: pytest.MonkeyPatch, provider: _Provider) -> None:
    """Send the review's HTTP calls to ``provider``.

    Args:
        monkeypatch: Patches the review module's HTTP client.
        provider: The synthetic provider.
    """
    factory = httpx.Client
    monkeypatch.setattr(
        review_mod.httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(provider), **kwargs)
    )


def _ledger(engine: Any) -> tuple[list[str], list[str], list[int], int]:
    """Read the review's ledger rows.

    Args:
        engine: The test database.

    Returns:
        The operation states, the budget states, the charged wallet units and
        the wallet balance in cents.
    """
    with Session(engine) as session:
        operations = list(session.scalars(select(ExecutionOperationModel)))
        budgets = list(session.scalars(select(ExecutionBudgetModel)))
        balance = session.scalar(select(BillingCustomerModel.balance_cents))
    return (
        [o.state for o in operations],
        [b.state for b in budgets],
        [o.actual_wallet_units for o in operations],
        balance,
    )


def test_the_review_reserves_before_the_provider_call_and_settles_after(
    wallet: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wallet holds the priced maximum while Jev runs, then pays the reported cost.

    Args:
        wallet: The test database.
        monkeypatch: Routes the provider network.
    """
    provider = _Provider(wallet)
    _route(monkeypatch, provider)
    body = review_request("rename", {}, "x")
    assert body is not None
    reply = send_protected_review(wallet, "alice", "synthetic-platform-key", body)
    assert parse_decision(reply).allowed is True
    assert provider.states_at_call == ["dispatched"]
    assert str(provider.posts[0].url) == "https://openrouter.ai/api/alpha/decisions"
    assert provider.posts[0].headers["authorization"] == "Bearer synthetic-platform-key"
    operations, budgets, charged, _ = _ledger(wallet)
    assert operations == ["settled"]
    assert budgets == ["closed"]
    assert charged[0] > 0


async def test_an_empty_wallet_skips_the_review_and_asks_the_user(wallet: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no funds the reservation fails, Jev gets no call, and the normal prompt shows.

    Args:
        wallet: The test database.
        monkeypatch: Routes the provider network.
    """
    with Session(wallet) as session:
        session.scalar(select(BillingCustomerModel)).balance_cents = 0
        session.commit()
    provider = _Provider(wallet)
    _route(monkeypatch, provider)
    body = review_request("rename", {}, "x")
    assert body is not None
    with pytest.raises(BudgetInsufficientError):
        send_protected_review(wallet, "alice", "synthetic-platform-key", body)
    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.auto_review = AutoReviewer(
        send=partial(send_protected_review, wallet, "alice", "synthetic-platform-key"), request="Rename it"
    )
    calls: list[dict[str, Any]] = []
    call = asyncio.create_task(
        _wrap("rename_job_optimizations", events, registry, flag, trust_mode="auto", calls=calls).func._async_body()
    )
    pending = await _pending(events)
    assert "auto_review" not in pending
    assert calls == []
    registry.resolve(approval_key(pending["id"], "alice"), False)
    assert await call == "User declined"
    assert provider.posts == []
    operations, _, _, balance = _ledger(wallet)
    assert operations == []
    assert balance == 0


async def test_a_provider_error_releases_the_reservation_and_asks_the_user(
    wallet: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed Jev call charges nothing, closes its budget, and falls back to the prompt.

    Args:
        wallet: The test database.
        monkeypatch: Routes the provider network.
    """
    provider = _Provider(wallet, status=500)
    _route(monkeypatch, provider)
    reviewer = AutoReviewer(
        send=partial(send_protected_review, wallet, "alice", "synthetic-platform-key"), request="Rename it"
    )
    assert await reviewer.review("rename_job_optimizations", {"job_id": "j1"}) is None
    assert provider.states_at_call == ["dispatched"]
    operations, budgets, charged, balance = _ledger(wallet)
    assert operations == ["released"]
    assert budgets == ["closed"]
    assert charged == [0]
    assert balance == 100


_MANAGED_TURN = ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5")


@pytest.fixture
def _review_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as a hosted server with a managed OpenRouter key.

    Args:
        monkeypatch: Sets the mode and the key.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("synthetic-platform-key"))


@pytest.mark.parametrize(("mode", "reviewed"), [("auto", True), ("auto_accept_edits", False), ("supervised", False)])
async def test_only_auto_gets_the_paid_review(monkeypatch: pytest.MonkeyPatch, mode: str, reviewed: bool) -> None:
    """As T3, only Auto sends calls to the auto-review; Auto-accept edits runs its edits with no paid review.

    Args:
        monkeypatch: Replaces the turn's agent loop and its model.
        mode: The turn's chat mode.
        reviewed: Whether the turn gets a reviewer.
    """
    seen: list[AutoReviewer | None] = []

    async def fake_drive(**kwargs: Any) -> str:
        """Record the turn's reviewer.

        Args:
            **kwargs: The turn's arguments.

        Returns:
            A fixed reply.
        """
        seen.append(kwargs.get("auto_review"))
        return "ok"

    monkeypatch.setattr(generalist_module, "_drive_generalist_agent", fake_drive)
    monkeypatch.setattr(generalist_module, "_build_generalist_lm", object)
    async for _event in generalist_module.run_generalist_agent(
        wizard_state=WizardState(),
        chat_history=[],
        user_message="rename my run",
        locale="en",
        trust_mode=mode,  # type: ignore[arg-type]
        auto_review_send=lambda _body: b"",
        command_variables=True,
    ):
        pass
    assert len(seen) == 1
    assert (seen[0] is not None) is reviewed


@pytest.mark.usefixtures("_review_settings")
@pytest.mark.parametrize(
    "model_config",
    [_MANAGED_TURN, ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5", token_source="managed")],
)
def test_a_managed_turn_gets_the_review_bound_to_its_own_wallet(model_config: ModelConfig) -> None:
    """A managed OpenRouter turn gets the Jev sender, bound to the caller's wallet and the platform key.

    Args:
        model_config: A managed turn's model.
    """
    engine = object()
    sender = agent_mod._auto_review_sender(model_config, "alice", engine)
    assert isinstance(sender, partial)
    assert sender.func is agent_mod.send_protected_review
    assert sender.args == (engine, "alice", "synthetic-platform-key")


@pytest.mark.usefixtures("_review_settings")
@pytest.mark.parametrize(
    "model_config",
    [
        ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5", token_source="byok", byok_provider="openrouter"),
        ModelConfig(name="anthropic/claude-sonnet-4.5", token_source="byok", byok_provider="anthropic"),
    ],
)
def test_byok_turns_never_get_the_paid_review(monkeypatch: pytest.MonkeyPatch, model_config: ModelConfig) -> None:
    """A BYOK turn is reviewed on its own model, so its approvals can never charge the managed wallet.

    Args:
        monkeypatch: Records the review and its payer.
        model_config: A turn that does not run on the managed route.
    """
    paid: list[object] = []
    own: list[ModelConfig] = []
    asked: list[str] = []

    def own_model(config: ModelConfig, _timeout: float) -> Any:
        """Record the model that reviews, and each question that it gets.

        Args:
            config: The turn's model.
            _timeout: Unused.

        Returns:
            A model that gives no answer.
        """
        own.append(config)

        def answer(messages: list[dict[str, str]]) -> list[str]:
            """Record the question and give no answer.

            Args:
                messages: The review's messages.

            Returns:
                No output.
            """
            asked.append(messages[-1]["content"])
            return []

        return answer

    monkeypatch.setattr(agent_mod, "send_protected_review", lambda *args, **_kwargs: paid.append(args))
    monkeypatch.setattr(agent_mod, "build_byok_review_lm", own_model)
    sender = agent_mod._auto_review_sender(model_config, "alice", object())
    assert sender is not None
    body = review_request("rename_job_optimizations", {"job_id": "j1"}, "Rename it")
    assert body is not None
    # The model gives no answer. The review must fail and not fall back to the wallet.
    with pytest.raises(ClassificationError):
        sender(body)
    assert own == [model_config]
    assert [json.loads(question) for question in asked] == [body["state"]]
    assert paid == []


def test_a_local_turn_gets_no_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode no managed wallet exists, so no review runs.

    Args:
        monkeypatch: Sets local mode with a key present.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("synthetic-platform-key"))
    assert agent_mod._auto_review_sender(_MANAGED_TURN, "alice", object()) is None


def test_a_turn_without_an_openrouter_key_or_a_database_gets_no_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no platform key, or no wallet database to reserve on, the review does not run.

    Args:
        monkeypatch: Sets hosted mode and removes the key.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "openrouter_api_key", None)
    assert agent_mod._auto_review_sender(_MANAGED_TURN, "alice", object()) is None
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("synthetic-platform-key"))
    assert agent_mod._auto_review_sender(_MANAGED_TURN, "alice", None) is None


class _ChatStore:
    """A job store whose engine holds two chats."""

    def __init__(self, folder: Path) -> None:
        """Create the chats of the caller and of another user.

        Args:
            folder: Holds the database file.
        """
        self.engine = create_engine(f"sqlite:///{folder / 'chats.db'}")
        Base.metadata.create_all(self.engine, tables=[Base.metadata.tables[AgentConversationModel.__tablename__]])
        with Session(self.engine) as session:
            session.add(AgentConversationModel(id="mine", username=TEST_USER.username, title="mine"))
            session.add(AgentConversationModel(id="theirs", username="somebody-else", title="theirs"))
            session.commit()


@pytest.mark.parametrize("local", [True, False])
def test_the_stop_route_ends_a_command_of_the_callers_chat_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, local: bool
) -> None:
    """A row's Stop ends the command that a call left running, in the Mac app and on the web (B-3).

    Args:
        monkeypatch: Sets the mode and registers the commands.
        tmp_path: Holds the database and the app's state.
        local: Whether this is the Mac app.
    """
    monkeypatch.setattr(settings, "local_mode", local)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    table = SessionTable()
    monkeypatch.setattr(agent_mod, "command_tables", lambda _chat: [table])
    command = table.open()
    command.call_id = "call-1"
    killed: list[bool] = []

    def kill() -> None:
        """End the command as its process group's end does."""
        killed.append(True)
        command.finish(143)

    monkeypatch.setattr(table, "_end", lambda _session: kill())
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_ChatStore(tmp_path)))
    bypass_auth(app)
    client = TestClient(app)

    def stop(call_id: str, chat: str) -> tuple[int, Any]:
        """Ask for one stop.

        Args:
            call_id: The call.
            chat: The chat.

        Returns:
            The status and the body.
        """
        response = client.post(
            "/optimizations/generalist-agent/subagent-stop", json={"call_id": call_id, "conversation_id": chat}
        )
        return response.status_code, response.json()

    assert stop("call-1", "theirs")[0] == 403
    assert stop("call-1", "nobody")[0] == 404
    assert stop("other", "mine")[0] == 404
    assert not killed
    assert stop("call-1", "mine") == (200, {"outcome": "cancelled"})
    assert killed == [True]


@pytest.mark.parametrize(
    ("outcome", "open_calls", "status"),
    [("cancelled", set(), 200), (None, {"call-1"}, 409), (None, set(), 404)],
)
def test_the_stop_route_reaches_work_that_a_kept_cli_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str | None, open_calls: set[str], status: int
) -> None:
    """A row's Stop asks the chat's CLI, and says so when the CLI does not confirm the end (B-3).

    Args:
        monkeypatch: Sets the mode and replaces the CLI.
        tmp_path: Holds the database and the app's state.
        outcome: What the CLI answers.
        open_calls: The calls that the CLI still runs.
        status: The expected answer.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    asked: list[tuple[str, str]] = []

    async def stop(conversation_id: str, call_id: str) -> str | None:
        """Record the stop and answer as the CLI does.

        Args:
            conversation_id: The chat.
            call_id: The call.

        Returns:
            The outcome.
        """
        asked.append((conversation_id, call_id))
        return outcome

    monkeypatch.setattr(agent_mod, "stop_cli_background_call", stop)
    monkeypatch.setattr(agent_mod, "open_background_calls", lambda: open_calls)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_ChatStore(tmp_path)))
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/subagent-stop", json={"call_id": "call-1", "conversation_id": "mine"}
    )
    assert response.status_code == status
    assert asked == [("mine", "call-1")]


def test_the_prompts_that_a_cli_scheduled_are_listed_and_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner reads and cancels them; a running turn hides them and refuses the cancel.

    Args:
        tmp_path: Holds the database and the app's state.
        monkeypatch: Sets the mode and replaces the CLI.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    prompt = ScheduledPrompt("cron:1", "Check CI", None, True, "Every hour", 1e12)
    monkeypatch.setattr(cli_turn, "_own_session_id", lambda _file: "sess-1")
    monkeypatch.setattr(cli_turn, "scheduled_prompts", lambda _session: [prompt])
    ended: list[tuple[str, str]] = []
    monkeypatch.setattr(cli_turn, "end_session", lambda *args: ended.append(args))
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_ChatStore(tmp_path)))
    bypass_auth(app)
    client = TestClient(app)
    path = "/optimizations/generalist-agent/cli-schedules?conversation_id="
    row = {"id": "cron:1", "prompt": "Check CI", "fires_at": None, "recurring": True, "schedule": "Every hour"}
    assert client.get(f"{path}mine").json() == {"prompts": [row]}
    assert client.delete(f"{path}mine").status_code == 204
    assert ended == [("sess-1", "user")]
    assert client.get(f"{path}nobody").status_code == client.delete(f"{path}nobody").status_code == 404
    monkeypatch.setattr(cli_turn, "cli_turn_running", lambda _file: True)
    assert client.get(f"{path}mine").json() == {"prompts": None}
    assert client.delete(f"{path}mine").status_code == 409
    assert len(ended) == 1


def test_a_web_stop_without_a_confirmed_end_is_a_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the route never says stopped when the worker that runs the command could not confirm it."""

    async def unconfirmed(_call_id: str, _owner: str) -> bool:
        """Answer as for a command that its worker could not stop.

        Args:
            _call_id: The call.
            _owner: The caller.

        Raises:
            StopUnconfirmedError: Always.
        """
        raise StopUnconfirmedError

    monkeypatch.setattr(agent_mod.settings, "local_mode", False)
    monkeypatch.setattr(agent_mod.get_pi_subagent_stops(), "stop_elsewhere", unconfirmed)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_ChatStore(tmp_path)))
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/subagent-stop", json={"call_id": "call-1", "conversation_id": "mine"}
    )
    assert response.status_code == 409


@pytest.mark.parametrize("local", [True, False], ids=["mac", "web"])
def test_a_command_stop_without_an_end_here_is_a_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local: bool
) -> None:
    """Check that the route never says stopped for a command of this process that did not end in time."""
    table = SessionTable()
    monkeypatch.setattr(agent_mod.settings, "local_mode", local)
    monkeypatch.setattr(agent_mod, "command_tables", lambda _conversation_id: [table])
    monkeypatch.setattr(table, "stop_and_wait", lambda _session, _reason: False)
    table.open().call_id = "call-1"
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_ChatStore(tmp_path)))
    bypass_auth(app)
    response = TestClient(app).post(
        "/optimizations/generalist-agent/subagent-stop", json={"call_id": "call-1", "conversation_id": "mine"}
    )
    assert response.status_code == 409


@pytest.mark.parametrize("mode", ["supervised", "auto_accept_edits", "auto", "full_access"])
async def test_a_pull_request_sends_the_change_of_its_card_in_every_mode(mode: TrustMode) -> None:
    """Every mode asks, the card shows the files, and the tool gets exactly the change that the card showed.

    Args:
        mode: The chat mode.
    """
    events: list[dict[str, Any]] = []
    sent: list[PreparedChange | None] = []
    registry = ApprovalRegistry()
    flag = _TurnAuthoringFlag()
    flag.prepare_pull_request = lambda _arguments: _CHANGE

    async def send(title: str) -> str:
        """Record the approved change.

        Args:
            title: The call's title.

        Returns:
            ``"sent"``.
        """
        sent.append(approved_change.get())
        return "sent"

    tool = _wrap_tool_with_approval(
        dspy.Tool(func=send, name=PULL_REQUEST_TOOL, desc="test tool"),
        trust_mode=mode,
        registry=registry,
        emit=events.append,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=flag,
        approval_owner="alice",
    )
    for count, approved in enumerate((False, True), start=1):
        call = asyncio.create_task(cast(Any, tool.func)._async_body(title="Fix"))
        pending = await _pending(events, count)
        assert pending["pull_request"] == {"repository": "acme/shop"}
        assert sent == []
        registry.resolve(approval_key(pending["id"], "alice"), approved)
        assert await call == ("sent" if approved else "User declined")
    assert sent == [_CHANGE]
    assert approved_change.get() is None


@pytest.mark.parametrize("prepared", [True, False])
async def test_a_refused_change_opens_no_card(prepared: bool) -> None:
    """A change that cannot go out, or a turn with no repository workspace, ends the call with an error.

    Args:
        prepared: Whether the turn has a repository workspace.
    """

    def refuse(_arguments: dict[str, Any]) -> PreparedChange:
        """Refuse the change.

        Raises:
            ChangeRefusedError: Always.
        """
        raise ChangeRefusedError("a link")

    events: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    flag = _TurnAuthoringFlag()
    flag.prepare_pull_request = refuse if prepared else None
    tool = _wrap(PULL_REQUEST_TOOL, events, ApprovalRegistry(), flag, trust_mode="auto", calls=calls)
    result = await cast(Any, tool.func)._async_body(title="Fix")
    assert result["error"]
    assert ("a link" in result["error"]) is prepared
    assert calls == []
    assert not [e for e in events if e["event"] == "pending_approval"]
    assert [e["data"]["status"] for e in events if e["event"] == "tool_end"] == ["error"]
