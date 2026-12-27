"""Tests for the balance texts that the agent of a phone chat reads (SKY-1740).

A phone turn must never read or send the advice to add credit. A web turn must
read each text exactly as Skynet wrote it. The turns run on the scripted model
of the generalist tests, so no paid call runs.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import dspy
import pytest

from ...i18n_en import ENGLISH_MESSAGES
from ...service_gateway import agents as agents_package
from ...service_gateway.agents import attachment_sandbox, chat_box_hold, pi_react, subagents
from ...service_gateway.agents import generalist as generalist_module
from ...service_gateway.agents.chat_box_hold import PHONE_BALANCE_RULE, BoxUnpaidError, phone_balance_text
from ...service_gateway.agents.generalist import ApprovalRegistry, WizardState, chat_instructions
from ...service_gateway.tests.test_generalist_agent import _FakeSession, _ScriptedLM
from ...service_gateway.tests.test_pi_react import _simulated_pi
from ..auth import AuthenticatedUser
from ..routers import generalist_agent as agent_mod
from ..routers.ai_consent import is_phone_session
from .test_generalist_persistence import _fund, _post_turn, _session_token, persistence_client

__all__ = ["persistence_client"]

_ADVICE = re.compile(r"\b(add|buy)\s+(more\s+)?(credits?|funds)\b|top[ -]up", re.IGNORECASE)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_LIMIT_TEXT = generalist_module._limit_above_balance(
    cast(WizardState, {"spending_limit_usd": 100, "wallet_balance_cents": 186})
)
_TEXTS = {
    "limit above the balance": f"Error: {_LIMIT_TEXT}",
    "unpaid sandbox": chat_box_hold.UNPAID_TEXT,
    "subagent out of balance": subagents.BALANCE_RAN_OUT,
    "no network": attachment_sandbox._NETWORK_UNPAID_NOTE,
    "sandbox stopped": attachment_sandbox._UNPAID_STOP_TEXT,
    "last sandbox closed": f"{attachment_sandbox._UNPAID_NOTE}Tell the user to add credit.\n\n",
    "run refused": json.dumps({"detail": ENGLISH_MESSAGES["billing.insufficient_funds"]}),
}


class _PhoneUser(AuthenticatedUser):
    """A caller with the field that SKY-1709 gives a phone session."""

    client_kind = "phone"


@pytest.fixture(autouse=True)
def _offline_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run turns on the in-process Pi stand-in and an MCP session with no tools.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_FakeSession]:
        """Yield the empty session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.

        Yields:
            The session.
        """
        yield _FakeSession([])

    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    monkeypatch.setattr(generalist_module, "_mcp_session", session)


async def _turn(
    text: str, *, raises: bool = False, history: list[dict] | None = None, **options: Any
) -> tuple[_ScriptedLM, list[dict]]:
    """Run one chat turn whose only tool call answers with a text.

    Args:
        text: What the tool answers.
        raises: Whether the tool raises the text as its error.
        history: The chat before the turn.
        **options: More options of the turn, such as ``phone``.

    Returns:
        The model with its requests, and the events of the stream.
    """

    async def read_note() -> str:
        """Answer with the text.

        Returns:
            The text.

        Raises:
            BoxUnpaidError: When the test wants an error.
        """
        if raises:
            raise BoxUnpaidError(text)
        return text

    lm = _ScriptedLM([("read_note", {}), ("submit", {"assistant_message": "The balance is too low."})])
    events: list[dict] = []
    await generalist_module._drive_generalist_agent(
        mcp_url="http://unused/mcp/",
        wizard_state=WizardState(),
        chat_history=history or [],
        user_message="Run it.",
        trust_mode="full_access",
        registry=ApprovalRegistry(),
        emit=events.append,
        lm=lm,
        reply_language="English",
        file_tools=[dspy.Tool(read_note, name="read_note", desc="Read a note.", args={})],
        command_variables=True,
        **options,
    )
    return lm, events


def _tool_result(lm: _ScriptedLM) -> str:
    """Read what the model got from its tool call.

    Args:
        lm: The model of an ended turn.

    Returns:
        The text of the tool message.
    """
    return next(m["content"] for m in reversed(lm.requests[-1]["messages"]) if m["role"] == "tool")


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("text", list(_TEXTS.values()), ids=list(_TEXTS))
async def test_a_phone_turn_reads_no_advice_to_add_credit(text: str, raises: bool) -> None:
    """The model and the app get the balance fact with no advice, from a result and from an error.

    Args:
        text: What the tool answers.
        raises: Whether the tool raises it.
    """
    assert _ADVICE.search(text)

    lm, events = await _turn(text, raises=raises, phone=True)

    sent = json.dumps(lm.requests[-1]["messages"]).replace(json.dumps(PHONE_BALANCE_RULE)[1:-1], "")
    assert not _ADVICE.search(sent)
    assert "balance" in _tool_result(lm)
    ends = json.dumps([event["data"] for event in events if event["event"] == "tool_end"])
    assert "balance" in ends
    assert not _ADVICE.search(ends)


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("text", list(_TEXTS.values()), ids=list(_TEXTS))
async def test_a_web_turn_reads_each_text_as_it_was_written(text: str, raises: bool) -> None:
    """A turn that is not from a phone gives the model the exact text.

    Args:
        text: What the tool answers.
        raises: Whether the tool raises it.
    """
    lm, _events = await _turn(text, raises=raises)

    result = _tool_result(lm)
    assert text.strip() in result if raises else result == text


async def test_only_a_phone_turn_changes_the_prompt() -> None:
    """The web prompt has no new byte, so its cached prefix stays; the phone prompt gets the rule."""
    web, web_events = await _turn("ok")
    off, _ = await _turn("ok", phone=False)
    phone, phone_events = await _turn("ok", phone=True)
    web_system, phone_system = (lm.requests[0]["messages"][0]["content"] for lm in (web, phone))
    tools = set(web_events[0]["data"]["allowed_tools"])

    assert web.requests[0] == off.requests[0]
    assert chat_instructions(tools) in web_system
    assert PHONE_BALANCE_RULE not in web_system
    assert phone_balance_text(chat_instructions(tools)) in phone_system
    assert phone_system.count(PHONE_BALANCE_RULE) == 1
    assert web.requests[0]["tools"] == phone.requests[0]["tools"]
    assert web_events[0] == phone_events[0]


def test_the_artifact_rule_of_the_prompt_changes_for_a_phone() -> None:
    """The prompt itself tells the agent to send the user to a payment, so the phone prompt must not."""
    prompt = generalist_module.GENERALIST_SYSTEM_PROMPT
    assert _ADVICE.search(prompt)

    assert not _ADVICE.search(phone_balance_text(prompt))


async def test_a_phone_turn_reads_an_earlier_web_result_with_the_phone_text() -> None:
    """The stored result of a web turn loses its advice, and the user's own words stay."""
    said = "Why did you say: tell the user to add credit?"
    history = [
        {"role": "user", "content": said},
        {
            "role": "assistant",
            "content": "It did not run.",
            "tools": [{"tool": "exec_command", "status": "done", "result": chat_box_hold.UNPAID_TEXT}],
        },
    ]

    lm, _events = await _turn("ok", history=history, phone=True)

    sent = json.dumps(lm.requests[0]["messages"])
    assert said in sent
    assert chat_box_hold.UNPAID_TEXT not in sent
    assert phone_balance_text(chat_box_hold.UNPAID_TEXT) in sent


def test_no_text_of_the_agents_keeps_the_advice_on_a_phone() -> None:
    """A new text in the agents' code that sends the user to a payment fails here until the phone has its own."""
    left = []
    for path in sorted(Path(agents_package.__path__[0]).glob("*.py")):
        nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
        # No model reads the docstring of a function.
        docs = {id(n.body[0].value) for n in nodes if isinstance(n, _FUNCTIONS) and isinstance(n.body[0], ast.Expr)}
        left.extend(
            f"{path.name}:{node.lineno}: {node.value[:200]}"
            for node in nodes
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docs
            and node.value not in PHONE_BALANCE_RULE
            and _ADVICE.search(phone_balance_text(node.value))
        )
    # The patterns of the phone text itself name the advice.
    assert [entry for entry in left if not entry.startswith("chat_box_hold.py")] == []


def test_the_phone_text_keeps_other_values() -> None:
    """Only Skynet's own sentences change; other text and other types stay."""
    value = {"a": ["To add funds, open the bank's page.", 3, None, True], "b": {"c": "add credit"}}

    assert phone_balance_text(value) == value


def test_only_a_phone_caller_starts_a_phone_turn(persistence_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat route marks the turn of a phone session, and no other one.

    Args:
        persistence_client: The chat route over an in-memory database.
        monkeypatch: Records what the route gives the agent.
    """
    client, engine = persistence_client
    _fund(engine)
    seen: list[bool] = []

    async def record(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's kind and answer.

        Args:
            **kwargs: The turn's options.

        Yields:
            The end of the turn.
        """
        seen.append(kwargs["phone"])
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", record)
    assert _post_turn(client, "hi", _session_token()).status_code == 200
    client.app.dependency_overrides[agent_mod.get_authenticated_user] = lambda: _PhoneUser(
        username="alice@example.com", role="user", groups=()
    )
    assert _post_turn(client, "hi", _session_token()).status_code == 200

    assert seen == [False, True]
    assert not is_phone_session(AuthenticatedUser(username="a", role="user", groups=(), desktop=True, link_id="l"))
