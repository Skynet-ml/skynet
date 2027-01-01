"""Regression coverage for generalist-agent conversation persistence.

The SSE endpoint persists each turn by resolving the caller via a *direct*
call to :func:`get_authenticated_user` (not a FastAPI ``Depends``, so the
test-suite auth override never reaches it). When the PAT feature added a
required ``request`` positional to that function, the call site still passed
``authorization`` only — raising a ``TypeError`` that the endpoint's
``except Exception: username = None`` swallowed, silently dropping every
conversation. These tests exercise the real auth + persistence path end to
end so that regression can't return unnoticed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, select
from sqlalchemy import event as sa_event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from core.api.routers import late_subagents

from ...config import settings
from ...constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ...models import ModelConfig
from ...service_gateway.agents.chat_stop import TurnCause, TurnEnd, stoppable_turn
from ...service_gateway.agents.code_mode_text import OLD_VARIABLES
from ...service_gateway.agents.feedback import FEEDBACK_NOT_SENT, send_feedback_tool
from ...service_gateway.agents.generalist import ApprovalRegistry, TurnContext, approval_key
from ...service_gateway.agents.subagents import HelperTask, SubagentCatalog
from ...service_gateway.tests.test_code_mode import _Driver, _Log, _script, _tools
from ...storage.code_state import CodeState
from ...storage.models import (
    AgentCodeCallModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentFeedbackReportModel,
    AgentMessageModel,
    Base,
    BillingCustomerModel,
    ChatMediaModel,
    UserModel,
)
from ...storage.usage import UNSENT_MEDIA_RETENTION, StorageUsage, compute_user_storage
from .. import auth as auth_mod
from .. import local_model_menu, model_catalog
from ..routers import _helpers as helpers_mod
from ..routers import agent_history as history_mod
from ..routers import generalist_agent as agent_mod
from ..routers._helpers import sse_from_events
from ..routers.account_data import create_account_data_router
from ..routers.agent_history import conversation_detail, create_agent_history_router
from ..routers.generalist_agent import (
    ChatToolCall,
    ChatTurn,
    create_generalist_agent_router,
    history_for_agent,
)
from .conftest import TEST_USER, bypass_auth
from .message_reads import message_reads
from .turn_ends import TURN_ERROR, TURN_KINDS, install_waiting_turn, quiet_background

_SECRET = "test-secret"


def _sign(payload: dict[str, Any], secret: str = _SECRET) -> str:
    """Sign a compact HS256 JWT matching the frontend's session token shape.

    Args:
        payload: JWT claims to encode.
        secret: Shared HMAC secret.

    Returns:
        A compact ``header.body.signature`` JWT string.
    """
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8")).decode("ascii").rstrip("=")
    )
    body = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    signature = (
        base64.urlsafe_b64encode(
            hmac.new(secret.encode("utf-8"), f"{header}.{body}".encode("ascii"), hashlib.sha256).digest()
        )
        .decode("ascii")
        .rstrip("=")
    )
    return f"{header}.{body}.{signature}"


def _session_token(name: str = "alice@example.com") -> str:
    """Mint a valid backend session token for ``name``."""
    now = int(time.time())
    return _sign(
        {
            "aud": "skynet-backend",
            "iss": "skynet-frontend",
            "sub": name,
            "name": name,
            "role": "user",
            "iat": now,
            "exp": now + 300,
        }
    )


async def _fake_stream(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
    """Stand in for ``run_generalist_agent`` with a minimal one-reply turn."""
    yield {"event": "message_patch", "data": {"chunk": "שלום"}}
    yield {"event": "done", "data": {"assistant_message": "שלום", "model": "test-model"}}


class _StubStore:
    """Job-store double exposing only the engine the persistence path touches."""

    def __init__(self, engine: Engine) -> None:
        """Store the engine the persistence path reads through.

        Args:
            engine: The SQLite engine backing the stub job-store.
        """
        self.engine = engine
        self.quota = 1 << 40

    def get_effective_user_storage_quota(self, username: str) -> int:
        """Return the storage quota that a test sets.

        Args:
            username: The user (unused).

        Returns:
            The quota in bytes.
        """
        return self.quota

    def compute_user_storage(self, username: str) -> StorageUsage:
        """Measure the user's storage with the real query.

        Args:
            username: The user to measure.

        Returns:
            The user's storage usage.
        """
        return compute_user_storage(self.engine, username)


@pytest.fixture
def persistence_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[TestClient, Engine]:
    """Mount the generalist router over a real SQLite engine with agent tables.

    Args:
        monkeypatch: Pytest fixture used to stub the agent runtime, the
            embedding hook, and the backend auth secret.
        tmp_path: Pytest fixture for the folder of the database file.

    Returns:
        The bound ``TestClient`` and the SQLite ``Engine`` so tests can assert
        on the persisted rows directly.
    """
    # A turn reads and writes from several threads at once. On one shared in-memory
    # connection, a read can miss a row and a rollback can undo another thread's write.
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for email in ("alice@example.com", "mallory@example.com"):
            session.add(UserModel(email=email, name=email, password_hash="x"))
        session.commit()
    monkeypatch.setattr(auth_mod.settings, "backend_auth_secret", SecretStr(_SECRET))
    monkeypatch.setattr(agent_mod, "run_generalist_agent", _fake_stream)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)

    store = _StubStore(engine)
    app = FastAPI()
    app.state.job_store = store
    app.include_router(create_generalist_agent_router(job_store=store))
    return TestClient(app), engine


def _fund(engine: Engine) -> None:
    """Give the test identity a purchased balance to pass the 402 balance gate.

    There is no starting balance, so any turn that should stream must be backed by
    an explicitly funded account.
    """
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(
                username="alice@example.com",
                stripe_customer_id="cus_alice",
                balance_cents=10_000,
                grant_remaining=0,
            )
        )
        session.commit()


def _post_turn(
    client: TestClient,
    message: str,
    token: str | None,
    *,
    conversation_id: str | None = None,
    regenerate: bool = False,
    edit_user_text: str | None = None,
    edit_user_occurrence: int = 0,
) -> Any:
    """POST one generalist-agent turn and return the response.

    Args:
        client: Bound test client.
        message: User message text.
        token: Bearer token, or None to omit the Authorization header.
        conversation_id: Existing conversation to continue, if any.
        regenerate: Whether to replace the conversation's final persisted turn.
        edit_user_text: Original text of the user turn this message edits, if any.
        edit_user_occurrence: How many earlier chat user turns have the same text as the edited one.

    Returns:
        The streaming ``Response`` (already fully read by the test client).
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": message,
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "conversation_id": conversation_id,
            "regenerate": regenerate,
            "edit_user_text": edit_user_text,
            "edit_user_occurrence": edit_user_occurrence,
        },
        headers=headers,
    )


def test_authenticated_turn_persists_conversation_and_messages(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A signed-in turn writes the conversation header and both messages."""
    client, engine = persistence_client
    _fund(engine)

    resp = _post_turn(client, "hi", _session_token())

    assert resp.status_code == 200
    assert "conversation_meta" in resp.text
    with Session(engine) as session:
        convs = session.query(AgentConversationModel).all()
        assert len(convs) == 1
        assert convs[0].title == "hi"
        assert convs[0].username == "alice@example.com"
        msgs = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
        assert [(m.role, m.content) for m in msgs] == [
            ("user", "hi"),
            ("assistant", "שלום"),
        ]


def test_depleted_account_gets_402_before_streaming(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A zero-balance account is refused before any LLM work or persistence."""
    client, engine = persistence_client
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(
                username="alice@example.com",
                stripe_customer_id="cus_alice",
                balance_cents=0,
                grant_remaining=0,
            )
        )
        session.commit()

    resp = _post_turn(client, "hi", _session_token())

    # The bare test app skips create_app's DomainError handler (which adds the
    # machine-readable ``code``), so the status is the assertable contract.
    assert resp.status_code == 402
    with Session(engine) as session:
        assert session.query(AgentConversationModel).count() == 0


def test_turn_forwards_chosen_model(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The composer menu's model rides the request into the agent engine."""
    client, engine = persistence_client
    _fund(engine)
    seen: dict[str, Any] = {}

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded kwargs and finish in one turn."""
        seen.update(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)
    monkeypatch.setattr(
        model_catalog,
        "get_catalog_cached",
        lambda: SimpleNamespace(
            models=[SimpleNamespace(value="openai/gpt-test", supports_thinking=True, reasoning_efforts=None)]
        ),
    )
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "hi",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "model": "openai/gpt-test",
            "reasoning_effort": "high",
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )
    assert resp.status_code == 200
    assert seen["model_config"] is not None
    assert seen["model_config"].name == "openai/gpt-test"
    assert seen["model_config"].extra == {"reasoning_effort": "high"}


def test_each_message_decides_whether_its_commands_run_in_the_sandbox(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The turn gets the sandbox setting of its own message, and a message without one gets it off."""
    client, engine = persistence_client
    _fund(engine)
    seen: list[bool] = []

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded setting and finish in one turn."""
        seen.append(kwargs["command_sandbox"])
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)
    for body in ({}, {"command_sandbox": True}):
        response = client.post(
            "/optimizations/generalist-agent",
            json={"user_message": "hi"} | body,
            headers={"Authorization": f"Bearer {_session_token()}"},
        )
        assert response.status_code == 200
    assert seen == [False, True]


def test_the_first_message_fixes_the_code_mode_of_a_chat(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later change of the setting reaches new chats only, so the tools of a chat never change."""
    client, engine = persistence_client
    _fund(engine)
    seen: list[bool] = []

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded mode and finish in one turn."""
        seen.append(kwargs["code_mode"])
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)

    def send(code_mode: bool, conversation_id: str | None) -> str:
        """Send one message and return the chat's id."""
        response = client.post(
            "/optimizations/generalist-agent",
            json={"user_message": "hi", "code_mode": code_mode, "conversation_id": conversation_id},
            headers={"Authorization": f"Bearer {_session_token()}"},
        )
        assert response.status_code == 200
        with Session(engine) as session:
            newest = session.scalars(
                select(AgentConversationModel).order_by(AgentConversationModel.created_at.desc())
            ).first()
            assert newest is not None
            return conversation_id or newest.id

    for first in (True, False):
        chat = send(first, None)
        send(not first, chat)

    assert seen == [True, True, False, False]


def test_model_tags_are_stored_and_reach_the_agent_with_the_chats_finished_helpers(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tags are data of the message, and a later message can continue a helper that finished before."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first"])
    call = {
        "id": "a" * 12,
        "tool": "subagent",
        "status": "done",
        "payload": {
            "kind": "subagent",
            "result": "looked",
            "arguments": {"task": "look", "model": "openai/gpt-test"},
        },
    }
    with Session(engine) as session:
        session.query(AgentMessageModel).filter_by(role="assistant").one().tool_calls = [call]
        session.commit()
    seen: dict[str, Any] = {}

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded kwargs and finish in one turn."""
        seen.update(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    async def catalogue(*_args: Any, **_kwargs: Any) -> SubagentCatalog:
        """List one model a subagent may use."""
        return SubagentCatalog({"openai/gpt-test": ("low", "high")}, "openai/gpt-test")

    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)
    monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", catalogue)
    tags = [
        {"value": "openai/gpt-test", "label": "GPT Test"},
        {"value": "openai/gpt-test", "label": "GPT Test", "effort": "high", "at": [[4, 13], [20, 29]]},
    ]
    body = {
        "user_message": "ask it again",
        "chat_history": [],
        "wizard_state": {},
        "trust_mode": "ask",
        "conversation_id": conversation_id,
        "model_tags": tags,
    }

    resp = client.post("/optimizations/generalist-agent", json=body, headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200
    assert seen["model_tags"] == [
        {"value": "openai/gpt-test", "label": "GPT Test"},
        {"value": "openai/gpt-test", "label": "GPT Test", "effort": "high"},
    ]
    assert seen["subagents"].earlier == (HelperTask("a" * 12, "openai/gpt-test", None, "look", "looked"),)
    with Session(engine) as session:
        users = session.query(AgentMessageModel).filter_by(role="user").order_by(AgentMessageModel.id).all()
        assert [(row.router_metadata or {}).get("model_tags") for row in users] == [None, tags]


def _helper_call(call_id: str, status: str, **payload: Any) -> dict[str, Any]:
    """Build a stored subagent call.

    Args:
        call_id: The call's id.
        status: Its row state.
        **payload: More payload keys.

    Returns:
        The call.
    """
    arguments = {"task": "look", "model": "openai/gpt-test"}
    return {
        "id": call_id,
        "tool": "subagent",
        "status": status,
        "payload": {"kind": "subagent", "arguments": arguments, **payload},
    }


def test_the_chat_gives_each_missed_subagent_end_once(wrapper_engine: Engine) -> None:
    """A stopped turn and a crashed turn both leave an end for the next message; a told one does not come again."""
    stopped = _helper_call("a" * 12, "error", uncollected=True)
    crashed = _helper_call("b" * 12, "running", uncollected=True)
    known = _helper_call("c" * 12, "done", result="looked")
    told = _helper_call("d" * 12, "done", result="told", uncollected=True)
    rows = [
        ("user", None, None),
        ("assistant", [stopped, known, told], None),
        ("user", None, {"helpers": [crashed], "helper_notices": ["d" * 12]}),
        ("user", None, None),
    ]
    with Session(wrapper_engine) as session:
        for role, calls, meta in rows:
            session.add(
                AgentMessageModel(
                    conversation_id=_CONV_ID, role=role, content="x", tool_calls=calls, router_metadata=meta
                )
            )
        session.commit()
    earlier, notices = agent_mod._chat_helpers(wrapper_engine, _CONV_ID, "alice")
    assert [(task.helper, task.end) for task in earlier] == [
        ("a" * 12, "failed"),
        ("c" * 12, "done"),
        ("d" * 12, "done"),
        ("b" * 12, "failed"),
    ]
    assert [notice.call_id for notice in notices] == ["a" * 12, "b" * 12]
    assert "done" not in [notice.state for notice in notices]


async def _helper_turn(
    engine: Engine, source: AsyncIterator[dict[str, Any]], turn_end: TurnEnd | None = None
) -> tuple[Any, int]:
    """Wrap a turn that has a stored user row.

    Args:
        engine: The database.
        source: The turn's events.
        turn_end: Why the turn ended.

    Returns:
        The wrapped stream and the user row's id.
    """
    with Session(engine) as session:
        row = AgentMessageModel(conversation_id=_CONV_ID, role="user", content="ask GPT")
        session.add(row)
        session.commit()
        user_id = row.id
    wrapped = agent_mod._wrap_with_persistence(
        source,
        job_store=_StubStore(engine),
        conversation_id=_CONV_ID,
        title="hi",
        user_message_id=user_id,
        turn_end=turn_end,
    )
    return wrapped, user_id


def _user_meta(engine: Engine, message_id: int) -> dict[str, Any]:
    """Read the metadata of a user row.

    Args:
        engine: The database.
        message_id: The row's id.

    Returns:
        The metadata.
    """
    with Session(engine) as session:
        return session.get_one(AgentMessageModel, message_id).router_metadata or {}


async def test_the_sandbox_start_is_on_the_user_row_while_it_runs_and_after_it_fails(wrapper_engine: Engine) -> None:
    """A reload reads the steps of a turn that has no reply yet, and of one that never gets a reply."""

    def event(state: str, **details: str) -> dict[str, Any]:
        """Build the event of one start step.

        Args:
            state: The step's state.
            **details: More of the step.

        Returns:
            The event.
        """
        return {"event": "start_steps", "data": {"steps": [{"id": "setup", "state": state, **details}]}}

    active, failed = event("active"), event("failed", problem="no such package")

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Start the sandbox, and fail.

        Yields:
            The events.
        """
        yield active
        yield failed
        yield {"event": "error", "data": {"error": "setup failed"}}

    wrapped, user_id = await _helper_turn(wrapper_engine, turn())
    seen = []
    async for item in wrapped:
        if item["event"] == "start_steps":
            seen.append(item)
            assert _user_meta(wrapper_engine, user_id)["start_steps"] == item["data"]["steps"]

    assert seen == [active, failed]
    assert _user_meta(wrapper_engine, user_id)["start_steps"] == failed["data"]["steps"]
    assert _assistant_rows(wrapper_engine) == []


def _helper_start(call_id: str) -> dict[str, Any]:
    """Build the start event of a subagent.

    Args:
        call_id: The call's id.

    Returns:
        The event.
    """
    data = {"id": call_id, "tool": "subagent", "kind": "subagent", "arguments": {"task": "x"}, "uncollected": True}
    return {"event": "tool_start", "data": data}


async def test_a_running_subagent_is_stored_before_the_reply(wrapper_engine: Engine) -> None:
    """A crash loses no subagent: the user row has it until the reply's row does."""
    first, second = "a" * 12, "b" * 12

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Start two subagents, collect one, and reply."""
        yield _helper_start(first)
        yield _helper_start(second)
        yield {"event": "tool_end", "data": {"id": first, "tool": "subagent", "status": "ok", "result": "looked"}}
        yield {"event": "tool_end", "data": {"id": second, "tool": "subagent", "status": "ok", "result": "late"}}
        yield {"event": "subagent_collected", "data": {"id": first}}
        yield {"event": "subagent_notices", "data": {"ids": ["d" * 12]}}
        yield {"event": "message_patch", "data": {"chunk": "ok"}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    wrapped, user_id = await _helper_turn(wrapper_engine, turn())
    names, during = [], []
    async for event in wrapped:
        names.append(event["event"])
        if event["event"] == "tool_start":
            during.append([call["status"] for call in _user_meta(wrapper_engine, user_id)["helpers"]])
    assert during == [["running"], ["running", "running"]]
    assert not {"subagent_collected", "subagent_notices"} & set(names)
    meta = _user_meta(wrapper_engine, user_id)
    assert (meta["helpers"], meta["helper_notices"]) == (None, ["d" * 12])
    calls = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert [call["payload"].get("uncollected") for call in calls] == [None, True]


async def test_the_chat_gets_the_tool_names_and_keeps_the_clis_own(wrapper_engine: Engine) -> None:
    """The stream carries names only, and the CLI's names are stored apart from the training data."""

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Send both tool lists, then a reply."""
        yield {
            "event": "turn_metadata",
            "data": {"allowed_tools": ["read_file"], "tool_schema_hashes": {"read_file": "h"}},
        }
        yield {"event": "tool_names", "data": {"names": ["Read", "mcp__docs__search"]}}
        yield {"event": "message_patch", "data": {"chunk": "ok"}}
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    wrapped, _ = await _helper_turn(wrapper_engine, turn(), TurnEnd(owner="u"))
    events = [event async for event in wrapped]
    assert [event["data"] for event in events if event["event"] == "tool_names"] == [
        {"names": ["read_file"]},
        {"names": ["Read", "mcp__docs__search"]},
    ]
    assert "turn_metadata" not in [event["event"] for event in events]
    with Session(wrapper_engine) as session:
        reply = session.query(AgentMessageModel).filter_by(conversation_id=_CONV_ID, role="assistant").one()
        assert reply.allowed_tools == ["read_file"]
        assert reply.router_metadata is not None
        assert reply.router_metadata["cli_tools"] == ["Read", "mcp__docs__search"]
        assert reply.router_metadata["tools_user"] == "u"


def test_late_saves_lock_the_message_that_they_rewrite(wrapper_engine: Engine) -> None:
    """Each saver replaces the whole metadata value, so it must read the row again under a lock."""
    store = _StubStore(wrapper_engine)
    with Session(wrapper_engine) as session:
        owner = session.get_one(AgentConversationModel, _CONV_ID).username
        row = AgentMessageModel(conversation_id=_CONV_ID, role="user", content="q")
        session.add(row)
        session.commit()
        row_id = row.id
    saves = (
        lambda: agent_mod._save_late_metadata(store, row_id, {"thinking": []}),
        lambda: agent_mod._save_compaction(store, _CONV_ID, owner, row_id, {"summary": "s"}, None),
        lambda: agent_mod._add_side_cents(store, _CONV_ID, owner, 1.0, row_id),
    )
    for save in saves:
        with message_reads() as reads:
            save()
        # A compaction then reads the chat for its author; that read replaces nothing.
        assert reads[0] == (True, True)
        assert (False, True) not in reads
    assert set(_user_meta(wrapper_engine, row_id)) == {"thinking", "compaction", "side_cents"}


async def test_a_stopped_turn_stores_which_subagent_never_started(wrapper_engine: Engine) -> None:
    """The next message must know that a queued task did nothing, so the row keeps its mark until the task begins."""
    began, queued = "a" * 12, "b" * 12

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Start one subagent, queue another, then work on."""
        for call_id in (began, queued):
            start = _helper_start(call_id)
            start["data"]["not_started"] = True
            start["data"]["arguments"] = {"task": "x", "model": "codex-cli/gpt"}
            yield start
        yield {"event": "subagent_began", "data": {"id": began}}
        yield {"event": "message_patch", "data": {"chunk": "ok"}}
        await asyncio.sleep(3600)

    wrapped, user_id = await _helper_turn(wrapper_engine, turn())
    names = []
    async for event in wrapped:
        names.append(event["event"])
        if event["event"] == "message_patch":
            break
    assert "subagent_began" not in names
    during = _user_meta(wrapper_engine, user_id)["helpers"]
    assert [call["payload"].get("not_started") for call in during] == [None, True]
    await wrapped.aclose()
    earlier, _ = agent_mod._chat_helpers(wrapper_engine, _CONV_ID, "alice")
    assert [(task.helper, task.began) for task in earlier] == [(began, True), (queued, False)]


@pytest.mark.parametrize(
    ("cause", "status"),
    [("stopped", "done"), ("failed", "error"), ("app_closed", "error"), ("connection_lost", "error")],
)
async def test_a_cut_off_turn_keeps_the_subagent_that_still_worked(
    wrapper_engine: Engine, cause: TurnCause, status: str
) -> None:
    """Each cut-off turn stores the subagent's row with an end, although the turn wrote no text."""

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Start a subagent, then work on."""
        yield _helper_start("a" * 12)
        await asyncio.sleep(3600)

    wrapped, user_id = await _helper_turn(wrapper_engine, turn(), TurnEnd(cause=cause))
    async for event in wrapped:
        if event["event"] == "tool_start":
            break
    await wrapped.aclose()
    calls = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert [(call["status"], call["payload"]["uncollected"]) for call in calls] == [(status, True)]
    lost = cause if cause in ("app_closed", "connection_lost") else None
    assert calls[0]["payload"].get("backgroundReason") == lost
    assert _user_meta(wrapper_engine, user_id)["helpers"] is None


@pytest.mark.parametrize(("owner", "status"), [(TEST_USER.username, "done"), ("someone-else", "error")])
@pytest.mark.parametrize("here", [True, False])
async def test_the_stop_route_stops_only_the_callers_turn(
    wrapper_engine: Engine, monkeypatch: pytest.MonkeyPatch, owner: str, status: str, here: bool
) -> None:
    """The user's Stop marks the open subagent as stopped, also when another API task streams the turn.

    Args:
        wrapper_engine: The database.
        monkeypatch: Sets the mode and binds the shared table.
        owner: The turn's owner.
        status: The state of the subagent.
        here: Whether the task that gets the stop streams the turn.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(agent_mod.get_pi_subagent_stops(), "_engine", wrapper_engine)
    app = FastAPI()
    app.include_router(create_generalist_agent_router(job_store=_StubStore(wrapper_engine)))
    bypass_auth(app)
    end = TurnEnd(owner=owner, steer_key="k")

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Start a subagent, then work on."""
        yield _helper_start("a" * 12)
        await asyncio.sleep(3600)

    wrapped, _ = await _helper_turn(wrapper_engine, turn(), end)
    async for event in wrapped:
        if event["event"] == "tool_start":
            break
    client, path = TestClient(app), "/optimizations/generalist-agent/stop"
    with stoppable_turn(_CONV_ID, end) if here else contextlib.nullcontext() as scope:
        posting = asyncio.create_task(asyncio.to_thread(client.post, path, json={"steer_key": "k"}))
        # Neither wait cancels the request when the stop cancels this block.
        await asyncio.wait([posting])
        await asyncio.sleep(0.2)
    response = await posting
    assert response.status_code == 204
    assert scope is None or scope.cancelled_caught is (owner == TEST_USER.username)
    await wrapped.aclose()
    (helper,) = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert (helper["status"], helper["payload"].get("stopped")) == (status, True if status == "done" else None)


def _rows(engine: Engine) -> list[str]:
    """Read the chat's texts in the order that the user sees.

    Args:
        engine: The database.

    Returns:
        The texts.
    """
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AgentMessageModel.content)
                .where(AgentMessageModel.conversation_id == _CONV_ID)
                .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
            )
        )


@pytest.mark.parametrize(
    ("steer", "cut", "left"),
    [
        (False, None, ["one", "late reply", "two", "reply two"]),
        (True, None, ["one", "two", "late reply", "reply two"]),
        (False, "edit", ["one", "late reply"]),
        (False, "regenerate", ["one", "late reply"]),
        (False, "edit first", []),
    ],
)
def test_a_late_reply_stands_before_the_next_message(
    wrapper_engine: Engine, steer: bool, cut: str | None, left: list[str]
) -> None:
    """A reply stored after the next message takes its true place, and a later edit cuts by that order.

    Args:
        wrapper_engine: The database.
        steer: Whether the second message is a steer, which belongs to the running turn.
        cut: What the user does then.
        left: The texts that stay.
    """
    store = _StubStore(wrapper_engine)
    one = agent_mod._persist_user_turn(store, _CONV_ID, "one")
    two = agent_mod._persist_user_turn(store, _CONV_ID, "two", steer=steer)
    assert agent_mod._persist_assistant_turn(store, _CONV_ID, "late reply", [], None, user_message_id=one)
    assert agent_mod._persist_assistant_turn(store, _CONV_ID, "reply two", [], None, user_message_id=two)
    if cut == "regenerate":
        agent_mod._discard_latest_turn(store, _CONV_ID)
    elif cut:
        agent_mod._discard_from_user_turn(store, _CONV_ID, "one" if cut == "edit first" else "two", 0)
    assert _rows(wrapper_engine) == left


def test_a_reply_to_a_deleted_message_is_not_stored(wrapper_engine: Engine) -> None:
    """An edit deleted the message, so its old reply does not come back under the new one."""
    store = _StubStore(wrapper_engine)
    one = agent_mod._persist_user_turn(store, _CONV_ID, "one")
    with Session(wrapper_engine) as session:
        # SQLite gives the id of a deleted last row to the next row. PostgreSQL does not.
        session.add(AgentMessageModel(conversation_id="other", role="user", content="x", created_at=datetime.now(UTC)))
        session.commit()
    agent_mod._discard_from_user_turn(store, _CONV_ID, "one", 0)
    agent_mod._persist_user_turn(store, _CONV_ID, "edited")
    assert agent_mod._persist_assistant_turn(store, _CONV_ID, "late", [], None, user_message_id=one) is None
    assert _rows(wrapper_engine) == ["edited"]


def test_a_message_takes_any_number_of_model_tags(persistence_client: tuple[TestClient, Engine]) -> None:
    """The user can tag every model they have. The wallet, not the list, limits the paid helpers."""
    client, engine = persistence_client
    _fund(engine)
    body = {
        "user_message": "hi",
        "chat_history": [],
        "wizard_state": {},
        "trust_mode": "ask",
        "model_tags": [{"value": f"m/{index}", "label": "M"} for index in range(40)],
    }
    headers = {"Authorization": f"Bearer {_session_token()}"}
    assert client.post("/optimizations/generalist-agent", json=body, headers=headers).status_code == 200


def test_turn_rejects_unknown_model(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-catalog model is refused before the engine ever runs."""
    client, engine = persistence_client
    _fund(engine)
    monkeypatch.setattr(
        model_catalog,
        "get_catalog_cached",
        lambda: SimpleNamespace(models=[SimpleNamespace(value="openai/gpt-test")]),
    )
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "hi",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "model": "openai/not-a-model",
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )
    assert resp.status_code == 422


def test_a_model_tag_with_a_place_before_the_message_is_refused(persistence_client: tuple[TestClient, Any]) -> None:
    """The place of a tag counts from the start of the message."""
    client, _ = persistence_client
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "ask @GPT",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "model_tags": [{"value": "openai/gpt-test", "label": "GPT", "at": [[-1, 4]]}],
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )
    assert resp.status_code == 422
    assert "model_tags" in resp.text


def test_unauthenticated_turn_is_rejected(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """Without a token the turn is rejected with 401 and nothing is persisted.

    Pins the security contract: an anonymous caller must not drive the
    orchestrator LLM, so the route 401s before streaming instead of degrading
    to an ephemeral anonymous turn.
    """
    client, engine = persistence_client

    resp = _post_turn(client, "hi", token=None)

    assert resp.status_code == 401
    with Session(engine) as session:
        assert session.query(AgentConversationModel).count() == 0
        assert session.query(AgentMessageModel).count() == 0


def test_regenerate_replaces_final_persisted_turn(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """Regenerating the latest reply keeps one user/assistant pair after reload."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()

    first = _post_turn(client, "hi", token)
    assert first.status_code == 200
    with Session(engine) as session:
        conversation_id = session.query(AgentConversationModel.id).scalar()

    regenerated = _post_turn(
        client,
        "hi",
        token,
        conversation_id=conversation_id,
        regenerate=True,
    )

    assert regenerated.status_code == 200
    with Session(engine) as session:
        messages = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
        assert [(message.role, message.content) for message in messages] == [
            ("user", "hi"),
            ("assistant", "שלום"),
        ]


def _start_conversation(client: TestClient, engine: Engine, token: str, texts: list[str]) -> str:
    """Send ``texts`` as consecutive turns of one new conversation.

    Args:
        client: Bound test client.
        engine: Engine of the test database.
        token: Bearer token of the signed-in user.
        texts: User messages to send in order; must not be empty.

    Returns:
        The id of the new conversation.
    """
    assert _post_turn(client, texts[0], token).status_code == 200
    with Session(engine) as session:
        conversation_id = session.query(AgentConversationModel.id).scalar()
    for text in texts[1:]:
        assert _post_turn(client, text, token, conversation_id=conversation_id).status_code == 200
    return conversation_id


def _stored_contents(engine: Engine) -> list[str]:
    """Return the content of every stored agent message in insertion order."""
    with Session(engine) as session:
        return [m.content for m in session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()]


def test_edit_and_resend_replaces_the_edited_turn_and_later_rows(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """Editing an earlier turn deletes it and every later row before the new turn is saved."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second", "third"])

    edited = _post_turn(client, "second, edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert edited.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "second, edited", "שלום"]


@pytest.mark.parametrize("silent", [False, True], ids=["script", "no script first"])
@pytest.mark.parametrize(
    ("message", "fields", "noted"),
    [
        pytest.param("second", {"regenerate": True}, True, id="regenerate"),
        pytest.param("new", {"edit_user_text": "first"}, True, id="edit"),
        pytest.param("second", {"edit_user_text": "gone", "regenerate": True}, True, id="retry of a saved edit"),
        pytest.param("new", {"edit_user_text": "never stored"}, True, id="edit of a turn that was never stored"),
        pytest.param("third", {}, False, id="next message"),
    ],
)
async def test_a_turn_that_cuts_the_history_leaves_one_note_about_old_variables(
    persistence_client: tuple[TestClient, Engine], message: str, fields: dict[str, Any], noted: bool, silent: bool
) -> None:
    """The deleted reply can be the one that read the last note, so the next script gives it again, once.

    Args:
        persistence_client: The client and its database.
        message: The text of the turn that follows.
        fields: What makes the turn take back stored turns.
        noted: Whether the next script says that variables can be old.
        silent: Whether the turn that cuts ends without a script.
    """
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    chat = _start_conversation(client, engine, token, ["first", "second"])
    found = []
    for turn in ("before", *(["silent"] if silent else []), "after", "last"):
        if (turn == "after" and not silent) or turn == "silent":
            assert _post_turn(client, message, token, conversation_id=chat, **fields).status_code == 200
        driver = _Driver(_tools(_Log()), store=CodeState(engine, chat, "alice@example.com"), ran_before=True)
        await driver.ready(restored=turn != "before")
        if turn != "silent":
            found.append(OLD_VARIABLES in await _script(driver, turn.encode()))
        await driver.code_mode.close()
    assert found == [False, noted, False]


def test_a_cut_marks_no_chat_without_scripts(persistence_client: tuple[TestClient, Engine]) -> None:
    """A chat that never had code mode gets no row for its scripts.

    Args:
        persistence_client: The client and its database.
    """
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    chat = _start_conversation(client, engine, token, ["first"])
    assert _post_turn(client, "first", token, conversation_id=chat, regenerate=True).status_code == 200
    with Session(engine) as session:
        assert session.scalars(select(AgentCodeStateModel)).all() == []


def _store_compaction(engine: Engine, content: str, entry: dict[str, Any]) -> None:
    """Store ``entry`` as the compaction of the user row with ``content``, as a /compact save does."""
    with Session(engine) as session:
        row = session.query(AgentMessageModel).filter_by(role="user", content=content).one()
        row.router_metadata = {**(row.router_metadata or {}), "compaction": entry}
        session.commit()


def _user_compactions(engine: Engine) -> list[tuple[str, Any]]:
    """Return each stored user row's text and compaction entry, in insertion order."""
    with Session(engine) as session:
        rows = session.query(AgentMessageModel).filter_by(role="user").order_by(AgentMessageModel.id).all()
        return [(row.content, (row.router_metadata or {}).get("compaction")) for row in rows]


def test_regenerate_keeps_the_compaction_of_the_replaced_turn(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A /compact that kept only the latest turn stays, with its cost, when that turn is regenerated."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second"])
    entry = {"summary": "s", "cents": 3.0, "kept_turns": 2}
    _store_compaction(engine, "second", entry)

    assert _post_turn(client, "second", token, conversation_id=conversation_id, regenerate=True).status_code == 200

    assert _user_compactions(engine) == [("first", None), ("second", entry)]


def test_edit_keeps_the_compaction_of_the_edited_turn_only(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """The edited turn's summary covers only earlier turns, so it stays; a later turn's summary goes with its turns."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second", "third"])
    entry = {"summary": "s2", "cents": 2.0, "kept_turns": 4}
    _store_compaction(engine, "second", entry)
    _store_compaction(engine, "third", {"summary": "s3", "cents": 1.0, "kept_turns": 2})

    edited = _post_turn(client, "second, edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert edited.status_code == 200
    assert _user_compactions(engine) == [("first", None), ("second, edited", entry)]


def test_unsaved_turn_streams_the_reply_and_stores_nothing(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A turn sent with ``persist`` False streams the reply but writes no conversation or message."""
    client, engine = persistence_client
    _fund(engine)

    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "hi",
            "chat_history": [],
            "wizard_state": {"wizard_screen": "brief"},
            "trust_mode": "ask",
            "conversation_id": "setup-local-id",
            "persist": False,
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )

    assert resp.status_code == 200
    assert "conversation_meta" not in resp.text
    assert "שלום" in resp.text
    with Session(engine) as session:
        assert session.query(AgentConversationModel).count() == 0
        assert session.query(AgentMessageModel).count() == 0


def test_unsaved_edit_and_regenerate_leave_saved_turns_alone(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """With ``persist`` False the edit and regenerate fields delete no stored turn."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["one", "two"])
    before = _stored_contents(engine)

    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "two",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "conversation_id": conversation_id,
            "regenerate": True,
            "edit_user_text": "one",
            "persist": False,
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200
    assert "conversation_meta" not in resp.text
    assert _stored_contents(engine) == before


def test_retry_of_an_edit_refused_by_the_balance_gate_replaces_the_edited_turn_and_later_rows(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 402 on an edit stores nothing, and its retry with the edit target deletes the edited turn and later rows."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second", "third"])
    real_balance = agent_mod.enforce_llm_balance

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the turn the way a depleted balance is refused."""
        raise agent_mod.DomainError("billing.insufficient_balance", status=402)

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", refuse)
    refused = _post_turn(client, "second, edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert refused.status_code == 402
    assert _stored_contents(engine) == ["first", "שלום", "second", "שלום", "third", "שלום"]

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", real_balance)
    retried = _post_turn(client, "second, edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert retried.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "second, edited", "שלום"]


def test_edit_of_the_first_turn_keeps_only_the_new_turn(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """Editing the first turn leaves only the new turn and its reply."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second"])

    assert _post_turn(client, "redo", token, conversation_id=conversation_id, edit_user_text="first").status_code == 200

    assert _stored_contents(engine) == ["redo", "שלום"]


def test_edit_finds_the_edited_turn_when_the_chat_shows_an_unsaved_turn(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A chat turn with no stored row (a send refused with 402) must not shift the edit onto a later turn."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    # The chat shows [u0, u1 (refused, never stored), u2, u3]; the user edits u2.
    conversation_id = _start_conversation(client, engine, token, ["u0", "u2", "u3"])

    edited = _post_turn(client, "u2 edited", token, conversation_id=conversation_id, edit_user_text="u2")

    assert edited.status_code == 200
    assert _stored_contents(engine) == ["u0", "שלום", "u2 edited", "שלום"]


def test_edit_finds_the_edited_turn_after_a_stored_turn_the_chat_never_showed(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """A stored steered message that never reached the chat must not shift the edit onto an earlier turn."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["u0"])
    with Session(engine) as session:
        session.add(
            AgentMessageModel(
                conversation_id=conversation_id,
                role="user",
                content="steer",
                tool_calls=None,
                model=None,
                created_at=datetime.now(UTC),
            )
        )
        session.commit()
    assert _post_turn(client, "u1", token, conversation_id=conversation_id).status_code == 200

    # The chat shows [u0, u1]; the user edits u1.
    edited = _post_turn(client, "u1 edited", token, conversation_id=conversation_id, edit_user_text="u1")

    assert edited.status_code == 200
    assert _stored_contents(engine) == ["u0", "שלום", "steer", "u1 edited", "שלום"]


def test_edit_of_a_repeated_text_picks_the_matching_occurrence(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """When several turns have the same text, the occurrence count selects the edited one."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["hi", "hi", "bye"])

    edited = _post_turn(
        client, "hello", token, conversation_id=conversation_id, edit_user_text="hi", edit_user_occurrence=1
    )

    assert edited.status_code == 200
    assert _stored_contents(engine) == ["hi", "שלום", "hello", "שלום"]


def test_edit_with_no_matching_stored_turn_deletes_nothing(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """With no stored turn of that text and occurrence, the history stays and the new turn is appended."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["u0"])

    assert _post_turn(client, "a", token, conversation_id=conversation_id, edit_user_text="other").status_code == 200
    assert (
        _post_turn(
            client, "b", token, conversation_id=conversation_id, edit_user_text="u0", edit_user_occurrence=1
        ).status_code
        == 200
    )

    assert _stored_contents(engine) == ["u0", "שלום", "a", "שלום", "b", "שלום"]


def test_edit_refused_by_model_routing_stores_nothing_and_its_retry_replaces_the_edited_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routing 4xx on an edit writes nothing, so a retry with the edit target leaves no duplicate."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second"])
    real_route = agent_mod.route_agent_model

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        """Refuse the model the way an unknown catalog model is refused."""
        raise agent_mod.DomainError("models.unknown_model", status=422)

    monkeypatch.setattr(agent_mod, "route_agent_model", refuse)
    refused = _post_turn(client, "edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert refused.status_code == 422
    assert _stored_contents(engine) == ["first", "שלום", "second", "שלום"]

    monkeypatch.setattr(agent_mod, "route_agent_model", real_route)
    retried = _post_turn(client, "edited", token, conversation_id=conversation_id, edit_user_text="second")

    assert retried.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "edited", "שלום"]


def _refused_send_then_retry(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> list[str]:
    """Send ``A``, fail send ``B`` in model routing, retry ``B`` with ``regenerate``, and return the stored rows.

    Args:
        client: Bound test client; it must return 5xx responses instead of raising.
        engine: Engine of the test database.
        monkeypatch: Pytest fixture used to make model routing fail once.
        error: Exception that model routing raises for the failed send.

    Returns:
        The content of every stored message after the retry.
    """
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["A"])
    real_route = agent_mod.route_agent_model

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        """Fail model routing with ``error``."""
        raise error

    monkeypatch.setattr(agent_mod, "route_agent_model", fail)
    assert _post_turn(client, "B", token, conversation_id=conversation_id).status_code >= 400
    assert _stored_contents(engine) == ["A", "שלום"]

    monkeypatch.setattr(agent_mod, "route_agent_model", real_route)
    retried = _post_turn(client, "B", token, conversation_id=conversation_id, regenerate=True)
    assert retried.status_code == 200
    return _stored_contents(engine)


def test_retry_of_a_send_refused_by_model_routing_keeps_the_previous_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routing 422 stores nothing, so the ``regenerate`` retry must not delete the previous good turn."""
    client, engine = persistence_client
    error = agent_mod.DomainError("models.unknown_model", status=422)

    assert _refused_send_then_retry(client, engine, monkeypatch, error) == ["A", "שלום", "B", "שלום"]


def test_retry_of_a_send_that_crashed_in_model_routing_keeps_the_previous_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routing 5xx stores nothing, so the ``regenerate`` retry must not delete the previous good turn."""
    client, engine = persistence_client
    client = TestClient(client.app, raise_server_exceptions=False)

    assert _refused_send_then_retry(client, engine, monkeypatch, RuntimeError("routing crashed")) == [
        "A",
        "שלום",
        "B",
        "שלום",
    ]


def test_retry_of_a_saved_edit_with_the_edit_target_and_regenerate_leaves_no_duplicate(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """An edit the server saved but the client never confirmed is replaced by its retry, not duplicated."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second"])
    assert (
        _post_turn(client, "edited", token, conversation_id=conversation_id, edit_user_text="second").status_code == 200
    )

    retried = _post_turn(
        client, "edited", token, conversation_id=conversation_id, regenerate=True, edit_user_text="second"
    )

    assert retried.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "edited", "שלום"]


def test_retry_of_a_refused_middle_edit_with_regenerate_deletes_only_from_the_edited_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The found edit target wins over ``regenerate``, and an unmatched target never deletes another turn."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second", "third"])
    real_balance = agent_mod.enforce_llm_balance

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the turn the way a depleted balance is refused."""
        raise agent_mod.DomainError("billing.insufficient_balance", status=402)

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", refuse)
    refused = _post_turn(client, "second, edited", token, conversation_id=conversation_id, edit_user_text="second")
    assert refused.status_code == 402
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", real_balance)

    retried = _post_turn(
        client, "second, edited", token, conversation_id=conversation_id, regenerate=True, edit_user_text="second"
    )

    assert retried.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "second, edited", "שלום"]

    unmatched = _post_turn(
        client, "new", token, conversation_id=conversation_id, regenerate=True, edit_user_text="missing"
    )

    assert unmatched.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "second, edited", "שלום", "new", "שלום"]


def test_new_edit_of_an_edit_refused_before_save_replaces_the_old_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second edit after a refused first edit sends the old target with ``regenerate`` and leaves no duplicate."""
    client, engine = persistence_client
    _fund(engine)
    token = _session_token()
    conversation_id = _start_conversation(client, engine, token, ["first", "second"])
    real_balance = agent_mod.enforce_llm_balance

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the turn the way a depleted balance is refused."""
        raise agent_mod.DomainError("billing.insufficient_balance", status=402)

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", refuse)
    refused = _post_turn(client, "v1", token, conversation_id=conversation_id, edit_user_text="second")
    assert refused.status_code == 402
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", real_balance)

    edited_again = _post_turn(
        client, "v2", token, conversation_id=conversation_id, regenerate=True, edit_user_text="second"
    )

    assert edited_again.status_code == 200
    assert _stored_contents(engine) == ["first", "שלום", "v2", "שלום"]


_CONV_ID = "conv-1"


@pytest.fixture
def wrapper_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Engine:
    """Create a SQLite engine with agent tables and a seeded conversation row.

    Args:
        monkeypatch: Pytest fixture used to no-op the embedding hook so the
            persistence path can run without a live engine background thread.
        tmp_path: The test's own folder for the database file.

    Returns:
        The bound ``Engine`` holding one ``agent_conversations`` row.
    """
    # A stopped turn writes from two threads at the same time. A file gives each session its own
    # connection; on one shared in-memory connection, one session's rollback drops the other's write.
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    with Session(engine) as session:
        session.add(AgentConversationModel(id=_CONV_ID, username="alice@example.com", title="hi"))
        session.commit()
    return engine


async def _drain(source: AsyncIterator[dict[str, Any]], engine: Engine) -> list[dict[str, Any]]:
    """Run a turn of the chat's owner through ``_wrap_with_persistence`` to natural completion.

    Args:
        source: Upstream event stream to wrap.
        engine: Engine backing the stub job-store.

    Returns:
        Every event the wrapper yielded.
    """
    wrapped = agent_mod._wrap_with_persistence(
        source,
        job_store=_StubStore(engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        turn_end=TurnEnd(owner="alice@example.com"),
    )
    return [event async for event in wrapped]


async def _turn_with(text: str, parent: dict[str, str]) -> AsyncIterator[dict[str, Any]]:
    """Stream a turn whose call, result and reply hold one text.

    Args:
        text: The text.
        parent: The script that made the call, or nothing.

    Yields:
        The turn's events.
    """
    yield {"event": "tool_start", "data": {"id": "c", "tool": "w", "reason": "", "arguments": {"p": text}, **parent}}
    yield {"event": "tool_end", "data": {"id": "c", "tool": "w", "status": "ok", "result": text, **parent}}
    yield {"event": "done", "data": {"assistant_message": text, "model": "m"}}


@pytest.mark.parametrize("parent", [{}, {"parent_id": "r"}])
@pytest.mark.parametrize(
    ("text", "clean"), [("a\ud83d", "a?"), ("a\x00b", "ab"), ("שלום 😀 é\n", "שלום 😀 é\n"), ("日本\t", "日本\t")]
)
async def test_a_turn_reaches_the_browser_and_the_store_with_any_text(
    wrapper_engine: Engine, text: str, clean: str, parent: dict[str, str]
) -> None:
    """Text that UTF-8 or PostgreSQL refuses is cleaned once, and normal text stays the same (SKY-1390).

    Args:
        wrapper_engine: The database, with one chat.
        text: What the tool and the model gave.
        clean: What the browser and the store get.
        parent: The script that made the call, or nothing.
    """
    events = await _drain(_turn_with(text, parent), wrapper_engine)

    async def again() -> AsyncIterator[dict[str, Any]]:
        """Replay the events.

        Yields:
            Each event.
        """
        for event in events:
            yield event

    stream = b"".join([chunk.encode() async for chunk in sse_from_events(again())])
    sent = [json.loads(line[6:]) for line in stream.decode().split("\n") if line.startswith("data: ")]
    assert [data["arguments"]["p"] for data in sent if "arguments" in data] == [clean]
    assert [data["result"] for data in sent if "result" in data] == [clean]
    [row] = _assistant_rows(wrapper_engine)
    assert row.content == clean
    [call] = row.tool_calls or []
    assert (call["payload"]["arguments"], call["payload"]["result"]) == ({"p": clean}, clean)


async def _drive_then_close(source: AsyncIterator[dict[str, Any]], engine: Engine, *, until: str) -> None:
    """Pull events until one named ``until`` is seen, then ``aclose()`` early.

    Mirrors the frontend tearing down the SSE stream after a successful submit
    but before the upstream ``done`` event arrives.

    Args:
        source: Upstream event stream to wrap.
        engine: Engine backing the stub job-store.
        until: Event name after which to close the wrapped generator.
    """
    wrapped = agent_mod._wrap_with_persistence(
        source,
        job_store=_StubStore(engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
    )
    async for event in wrapped:
        if event.get("event") == until:
            break
    await wrapped.aclose()


def _assistant_rows(engine: Engine) -> list[AgentMessageModel]:
    """Return all persisted assistant-role rows ordered by id.

    Args:
        engine: Engine to query.

    Returns:
        The assistant ``agent_messages`` rows.
    """
    with Session(engine) as session:
        return (
            session.query(AgentMessageModel)
            .filter(AgentMessageModel.role == "assistant")
            .order_by(AgentMessageModel.id)
            .all()
        )


async def test_persist_on_early_close_after_successful_submit(wrapper_engine: Engine) -> None:
    """A successful submit turn persists once even if closed before ``done``.

    Reproduces the lost-turn bug: the source emits ``tool_start`` /
    ``tool_end`` (status ``ok``) for ``submit_job_run_post`` and the wrapper is
    ``aclose()``-d before any ``done`` event, exactly as the frontend does when
    it navigates away on a successful submit.
    """

    async def _submit_then_dangle() -> AsyncIterator[dict[str, Any]]:
        """Emit a successful submit turn that dangles without ever sending ``done``."""
        yield {"event": "message_patch", "data": {"chunk": "מגיש"}}
        yield {
            "event": "tool_start",
            "data": {"id": "t1", "tool": "submit_job_run_post", "arguments": {}},
        }
        yield {
            "event": "tool_end",
            "data": {"id": "t1", "status": "ok", "result": {"job_id": "d94bbebc"}},
        }
        # The frontend has navigated away; ``done`` never arrives.
        while True:
            yield {"event": "message_patch", "data": {"chunk": "..."}}

    await _drive_then_close(_submit_then_dangle(), wrapper_engine, until="tool_end")

    rows = _assistant_rows(wrapper_engine)
    assert len(rows) == 1
    assert rows[0].content == "מגיש"
    assert [c["tool"] for c in (rows[0].tool_calls or [])] == ["submit_job_run_post"]
    assert rows[0].tool_calls[0]["status"] == "done"


def _todo_update(statuses: list[str], status: str = "active") -> dict[str, Any]:
    """Build a to-do list event.

    Args:
        statuses: The status of each step.
        status: The status of the list.

    Returns:
        The ``todo_update`` event.
    """
    steps = [{"step": f"s{n}", "status": step} for n, step in enumerate(statuses)]
    return {"event": "todo_update", "data": {"explanation": "I fix it.", "steps": steps, "status": status}}


@pytest.mark.parametrize(
    ("updates", "cut", "stored"),
    [
        ([_todo_update(["completed", "in_progress"])], False, ["completed", "completed"]),
        ([_todo_update(["in_progress", "pending"])], False, ["in_progress", "pending"]),
        ([_todo_update(["completed", "in_progress"])], True, ["completed", "in_progress"]),
        ([_todo_update(["in_progress"]), _todo_update(["in_progress"], "superseded")], False, []),
        ([_todo_update(["in_progress"]), _todo_update(["in_progress"], "superseded")], True, []),
    ],
)
async def test_the_stored_reply_keeps_its_to_do_list_as_the_turn_ended(
    wrapper_engine: Engine, updates: list[dict[str, Any]], cut: bool, stored: list[str]
) -> None:
    """A normal end closes a lone last step, a cut keeps it open with a mark, and a removed list is empty.

    Args:
        wrapper_engine: SQLite engine with a seeded conversation.
        updates: The turn's list events.
        cut: Whether the stream closes before ``done``.
        stored: The status of each stored step.
    """

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Yield a reply with a list and its end.

        Yields:
            The list events, the reply text and ``done``.
        """
        for update in updates:
            yield update
        yield {"event": "message_patch", "data": {"chunk": "ok"}}
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    if cut:
        await _drive_then_close(source(), wrapper_engine, until="message_patch")
    else:
        await _drain(source(), wrapper_engine)

    todos = (_assistant_rows(wrapper_engine)[0].router_metadata or {})["todos"]
    assert [step["status"] for step in todos["steps"]] == stored
    assert todos.get("cut_short", False) == cut


@pytest.mark.parametrize(
    ("wake", "is_done", "rows", "cause"), [(True, True, 0, None), (False, True, 1, None), (True, False, 0, "failed")]
)
async def test_a_wake_turn_with_no_output_stores_no_reply(
    wrapper_engine: Engine, wake: bool, is_done: bool, rows: int, cause: TurnCause | None
) -> None:
    """A wake turn that streamed nothing leaves no empty reply in the chat, and it failed only without its end.

    Args:
        wrapper_engine: SQLite engine with a seeded conversation.
        wake: Whether the turn is a wake turn.
        is_done: Whether the turn sends its end.
        rows: The stored assistant rows.
        cause: Why the turn ended, or ``None`` for a normal end.
    """

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Yield an end with no text and no tool call.

        Yields:
            The done event.
        """
        if is_done:
            yield {"event": "done", "data": {"assistant_message": ""}}

    turn_end = TurnEnd()
    wrapped: Any = agent_mod._wrap_with_persistence(
        source(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        wake=wake,
        turn_end=turn_end,
    )
    _ = [event async for event in wrapped]
    assert (len(_assistant_rows(wrapper_engine)), turn_end.cause) == (rows, cause)


async def test_a_stopped_turn_stores_its_last_context_state(wrapper_engine: Engine) -> None:
    """A stop closes the stream before the turn reports its context; the salvaged reply still stores it (SKY-1334).

    The turn emits ``context_state`` only in its ``finally``, as a stopped Pi turn does, so no
    event reaches the wrapper. The wrapper stops the turn and stores what the turn reported.

    Args:
        wrapper_engine: The SQLite engine with the seeded chat.
    """
    turn_context = TurnContext()
    state = {"fingerprint": "f", "system_and_tools": 900, "parts": {"system_prompt": 900}}

    async def turn(started: asyncio.Event) -> str:
        """Wait until the stop, then report the context as the turn's ``finally`` does.

        Args:
            started: Set once the turn runs.

        Returns:
            Nothing; the wait never ends.
        """
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            turn_context.state = state
        return ""

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Start the turn, send its first text, then wait for more.

        Yields:
            One ``message_patch``.
        """
        started = asyncio.Event()
        turn_context.task = asyncio.create_task(turn(started))
        await started.wait()
        yield {"event": "message_patch", "data": {"chunk": "Working"}}
        await asyncio.Event().wait()

    async def stopped_context() -> dict[str, Any] | None:
        """Stop the turn and add the router's sent state.

        Returns:
            The state the reply stores.
        """
        reported = await agent_mod._stop_for_context(turn_context)
        return {**reported, "turn_model": "openai/test"} if reported else None

    # The wrapper is an async generator; its declared type has no ``aclose``.
    wrapped: Any = agent_mod._wrap_with_persistence(
        source(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        stopped_context=stopped_context,
    )
    async for event in wrapped:
        if event.get("event") == "message_patch":
            break
    await wrapped.aclose()
    await asyncio.gather(*agent_mod._stopped_context_tasks)

    rows = _assistant_rows(wrapper_engine)
    assert [row.content for row in rows] == ["Working"]
    assert (rows[0].router_metadata or {}).get("context") == {**state, "turn_model": "openai/test"}
    assert turn_context.task is not None
    assert turn_context.task.cancelled()


async def test_a_stop_does_not_cut_short_the_turns_stop_cleanup() -> None:
    """A turn the closed stream already cancelled gets no second cancel, so its stop cleanup runs in full (SKY-1334).

    The CLI turn waits a grace for its interrupt, and Pi waits for its process
    to stop before a kill. A second cancel would end that wait early.
    """
    turn_context = TurnContext()
    cleanup_started = asyncio.Event()
    grace_done = False

    async def turn() -> str:
        """Wait until the stop, then run a cleanup that waits a grace period.

        Returns:
            Nothing; the wait never ends.
        """
        nonlocal grace_done
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleanup_started.set()
            await asyncio.sleep(0.3)
            grace_done = True
            raise
        return ""

    task = asyncio.create_task(turn())
    turn_context.task = task
    await asyncio.sleep(0)
    # The closed stream's stop reaches the turn first.
    turn_context.stop()
    await cleanup_started.wait()

    await agent_mod._stop_for_context(turn_context)

    assert grace_done
    assert task.cancelled()


async def test_a_pi_turn_closed_between_its_usage_and_state_reports_keeps_its_context(
    wrapper_engine: Engine,
) -> None:
    """A Pi turn's ``context_usage`` does not take the place of its ``context_state`` (SKY-1334).

    The stream closes after ``context_usage`` and before ``context_state``. A
    stub with only the window and no ``turn_model`` is useless to the next
    turn, so the wrapper must still store the state the stopped turn reports.

    Args:
        wrapper_engine: The SQLite engine with the seeded chat.
    """
    turn_context = TurnContext()
    state = {"fingerprint": "f", "system_and_tools": 900, "parts": {"system_prompt": 900}}

    async def turn(started: asyncio.Event) -> str:
        """Wait until the stop, then report the context as the turn's ``finally`` does.

        Args:
            started: Set once the turn runs.

        Returns:
            Nothing; the wait never ends.
        """
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            turn_context.state = state
        return ""

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Start the turn, send its text and usage report, then wait for more.

        Yields:
            One ``message_patch`` and one ``context_usage``.
        """
        started = asyncio.Event()
        turn_context.task = asyncio.create_task(turn(started))
        await started.wait()
        yield {"event": "message_patch", "data": {"chunk": "Working"}}
        yield {"event": "context_usage", "data": {"context_window": 200_000, "used_tokens": 1_000}}
        await asyncio.Event().wait()

    async def stopped_context() -> dict[str, Any] | None:
        """Stop the turn and add the router's sent state.

        Returns:
            The state the reply stores.
        """
        reported = await agent_mod._stop_for_context(turn_context)
        return {**reported, "turn_model": "openai/test"} if reported else None

    # The wrapper is an async generator; its declared type has no ``aclose``.
    wrapped: Any = agent_mod._wrap_with_persistence(
        source(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        stopped_context=stopped_context,
    )
    async for event in wrapped:
        if event.get("event") == "context_usage":
            break
    await wrapped.aclose()
    await asyncio.gather(*agent_mod._stopped_context_tasks)

    rows = _assistant_rows(wrapper_engine)
    assert [row.content for row in rows] == ["Working"]
    assert (rows[0].router_metadata or {}).get("context") == {**state, "turn_model": "openai/test"}


async def test_a_stopped_reply_is_saved_before_the_next_user_message(wrapper_engine: Engine) -> None:
    """A turn that is slow to stop does not hold the salvaged reply, so a message sent at once sorts after it.

    Args:
        wrapper_engine: The SQLite engine with the seeded chat.
    """
    turn_context = TurnContext()
    state = {"fingerprint": "f", "system_and_tools": 900}

    async def turn(started: asyncio.Event) -> str:
        """Wait until the stop, then take a second to report the context.

        Args:
            started: Set once the turn runs.

        Returns:
            Nothing; the wait never ends.
        """
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.shield(asyncio.sleep(1))
            turn_context.state = state
        return ""

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Start the turn, send its first text, then wait for more.

        Yields:
            One ``message_patch``.
        """
        started = asyncio.Event()
        turn_context.task = asyncio.create_task(turn(started))
        await started.wait()
        yield {"event": "message_patch", "data": {"chunk": "Working"}}
        await asyncio.Event().wait()

    async def stopped_context() -> dict[str, Any] | None:
        """Stop the turn.

        Returns:
            The state the turn reported.
        """
        return await agent_mod._stop_for_context(turn_context)

    # The wrapper is an async generator; its declared type has no ``aclose``.
    wrapped: Any = agent_mod._wrap_with_persistence(
        source(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        stopped_context=stopped_context,
    )
    async for event in wrapped:
        if event.get("event") == "message_patch":
            break
    closing = asyncio.create_task(wrapped.aclose())
    await asyncio.sleep(0.2)
    # The user sends again right after the stop.
    with Session(wrapper_engine) as session:
        session.add(AgentMessageModel(conversation_id=_CONV_ID, role="user", content="next"))
        session.commit()
    await closing
    await asyncio.gather(*agent_mod._stopped_context_tasks)

    with Session(wrapper_engine) as session:
        rows = (
            session.query(AgentMessageModel)
            .filter(AgentMessageModel.conversation_id == _CONV_ID, AgentMessageModel.content.in_(["Working", "next"]))
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
            .all()
        )
    assert [row.content for row in rows] == ["Working", "next"]
    assert (rows[0].router_metadata or {}).get("context") == state


async def test_persist_on_done_writes_exactly_once(wrapper_engine: Engine) -> None:
    """When ``done`` fires the turn persists once — the finally must not re-write."""

    async def _normal_turn() -> AsyncIterator[dict[str, Any]]:
        """Emit a normal turn that reaches ``done``."""
        yield {"event": "message_patch", "data": {"chunk": "שלום"}}
        yield {"event": "done", "data": {"assistant_message": "שלום", "model": "test-model"}}

    await _drain(_normal_turn(), wrapper_engine)

    rows = _assistant_rows(wrapper_engine)
    assert len(rows) == 1
    assert rows[0].content == "שלום"
    assert rows[0].model == "test-model"


async def test_turn_plan_is_saved_with_the_reply(wrapper_engine: Engine) -> None:
    """The turn's plan is kept on its row so a reload still shows it; labels are not."""

    async def _planned_turn() -> AsyncIterator[dict[str, Any]]:
        """Emit a turn that shares a plan, labels a thought, then replies."""
        yield {"event": "plan", "data": {"text": "I'll fill the inputs, then move on."}}
        yield {"event": "thinking_summary", "data": {"index": 0, "text": "Picked pairs"}}
        yield {"event": "message_patch", "data": {"chunk": "Done"}}
        yield {"event": "done", "data": {"assistant_message": "Done", "model": "test-model"}}

    events = await _drain(_planned_turn(), wrapper_engine)

    assert [e["event"] for e in events if e["event"] in ("plan", "thinking_summary")] == ["plan", "thinking_summary"]
    rows = _assistant_rows(wrapper_engine)
    assert len(rows) == 1
    assert rows[0].router_metadata == {"plan": "I'll fill the inputs, then move on."}


async def test_turn_thinking_rows_are_saved_with_their_summaries(wrapper_engine: Engine) -> None:
    """Each thinking row is kept in the panel's shape, so a reload shows the same rows and labels."""

    async def _thinking_turn() -> AsyncIterator[dict[str, Any]]:
        """Think, call a tool, think again, label both rows, then reply."""
        yield {"event": "reasoning_patch", "data": {"chunk": "Pairs fit "}}
        yield {"event": "reasoning_patch", "data": {"chunk": "this task."}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "update_wizard_state", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": {}}}
        yield {"event": "thinking_summary", "data": {"index": 0, "text": "Picked pairs"}}
        yield {"event": "reasoning_patch", "data": {"chunk": "Now ask for data."}}
        yield {"event": "message_patch", "data": {"chunk": "Upload it"}}
        yield {"event": "thinking_summary", "data": {"index": 1, "text": "Asked for data"}}
        yield {"event": "done", "data": {"assistant_message": "Upload it", "model": "test-model"}}

    await _drain(_thinking_turn(), wrapper_engine)

    rows = _assistant_rows(wrapper_engine)
    thinking = (rows[0].router_metadata or {})["thinking"]
    assert [(t["reasoning"], t["toolsBefore"], t["summary"]) for t in thinking] == [
        ("Pairs fit this task.", 0, "Picked pairs"),
        ("Now ask for data.", 1, "Asked for data"),
    ]
    assert all(t["startedAt"] <= t["endedAt"] for t in thinking)


async def test_only_skynets_form_tools_write_the_saved_form(wrapper_engine: Engine) -> None:
    """A connector's result, a CLI's own tool with a Skynet name and a failed call leave the saved form.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    def _call(call: str, tool: str, status: str = "ok", **mark: Any) -> list[dict[str, Any]]:
        """Build a call and its end, whose result names one form field.

        Args:
            call: The call's id and the field.
            tool: The tool.
            status: The call's status.
            **mark: The ``own`` mark, when the tool is Skynet's.

        Returns:
            The stream events.
        """
        data = {"id": call, "tool": tool}
        end = {**data, "status": status, "result": {"wizard_state": {call: "v"}}, **mark}
        return [{"event": "tool_start", "data": {**data, "arguments": {}}}, {"event": "tool_end", "data": end}]

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """End one good call and four that must not write.

        Yields:
            The turn's stream events.
        """
        for event in (
            *_call("good", "update_wizard_state", own=True),
            *_call("connector", "docs__fetch"),
            *_call("same_name", "update_wizard_state"),
            *_call("other_tool", "search_docs", own=True),
            *_call("failed", "update_wizard_state", "error", own=True),
        ):
            yield event
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _drain(_turn(), wrapper_engine)

    assert _assistant_rows(wrapper_engine)[0].wizard_state_after == {"good": "v"}


async def test_cli_notices_are_saved_in_order_with_their_arrival_time(wrapper_engine: Engine) -> None:
    """Each ``provider_notice`` is saved with ``at``, as T3 saves its notices, also one after ``done``.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    async def _notice_turn() -> AsyncIterator[dict[str, Any]]:
        """Retry, call a tool, reply, then warn after the end.

        Yields:
            The turn's stream events.
        """
        yield {"event": "provider_notice", "data": {"level": "warning", "kind": "retry", "message": "Retrying"}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "command", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": "ok"}}
        yield {"event": "message_patch", "data": {"chunk": "Done"}}
        yield {"event": "done", "data": {"assistant_message": "Done", "model": "test-model"}}
        yield {"event": "provider_notice", "data": {"level": "info", "kind": "", "message": "Late"}}

    await _drain(_notice_turn(), wrapper_engine)

    rows = _assistant_rows(wrapper_engine)
    notices = (rows[0].router_metadata or {})["notices"]
    assert [(n["level"], n["kind"], n["message"]) for n in notices] == [
        ("warning", "retry", "Retrying"),
        ("info", "", "Late"),
    ]
    started = (rows[0].tool_calls or [])[0]["startedAt"]
    assert notices[0]["at"] <= started <= notices[1]["at"]
    with Session(wrapper_engine) as session:
        conversation = session.get(AgentConversationModel, _CONV_ID)
        assert conversation is not None
        detail = conversation_detail(session, conversation, reader=None)
    assert detail.messages[-1].notices == notices


async def test_a_cli_call_keeps_its_card_fields_and_a_plan_turn_its_proposal(wrapper_engine: Engine) -> None:
    """A reload shows the same CLI card (kind, subagent parent, file changes, exit code) and a runnable plan.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    async def _cli_turn() -> AsyncIterator[dict[str, Any]]:
        """Run a subagent and a command inside it, then propose a plan.

        Yields:
            The turn's stream events.
        """
        start = {"id": "s1", "tool": "Task", "arguments": {}, "kind": "subagent", "stoppable": True}
        yield {"event": "tool_start", "data": start}
        yield {"event": "tool_start", "data": {"id": "c1", "tool": "Bash", "kind": "command", "parent_id": "s1"}}
        change = {"path": "b.py", "change": "move", "diff": "@@", "old_path": "a.py"}
        yield {"event": "tool_end", "data": {"id": "c1", "status": "ok", "result": "", "changes": [change]}}
        yield {"event": "tool_end", "data": {"id": "s1", "status": "error", "result": "", "exit_code": 2}}
        yield {"event": "plan", "data": {"text": "1. Move the file."}}
        yield {"event": "done", "data": {"assistant_message": "Plan ready", "model": "test-model"}}

    wrapped = agent_mod._wrap_with_persistence(
        _cli_turn(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        proposes_plan=True,
    )
    _ = [event async for event in wrapped]

    row = _assistant_rows(wrapper_engine)[0]
    payloads = {c["id"]: c["payload"] for c in row.tool_calls or []}
    assert payloads["s1"] == {"arguments": {}, "kind": "subagent", "stoppable": True, "result": "", "exitCode": 2}
    assert payloads["c1"] == {
        "arguments": {},
        "kind": "command",
        "parentId": "s1",
        "result": "",
        "changes": [{"path": "b.py", "change": "move", "diff": "@@", "oldPath": "a.py"}],
    }
    with Session(wrapper_engine) as session:
        conversation = session.get(AgentConversationModel, _CONV_ID)
        assert conversation is not None
        assert conversation_detail(session, conversation, reader=None).messages[-1].proposed_plan is True


async def test_a_script_of_code_mode_keeps_its_card_for_a_reload(wrapper_engine: Engine) -> None:
    """A reload shows the script, its code, its own calls and that the user stopped it.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """
    arguments = {"title": "Read two files", "code": "return 1"}

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Run a script with one call, which ends as stopped.

        Yields:
            The turn's stream events.
        """
        start = {"id": "r1", "tool": "run_code", "reason": "Read two files", "arguments": arguments, "kind": "code"}
        yield {"event": "tool_start", "data": start}
        yield {"event": "tool_start", "data": {"id": "c1", "tool": "read_repo_file", "parent_id": "r1"}}
        yield {"event": "tool_end", "data": {"id": "c1", "status": "ok", "result": "text"}}
        yield {"event": "tool_end", "data": {"id": "r1", "status": "stopped", "result": "Stopped."}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    wrapped = agent_mod._wrap_with_persistence(
        _turn(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
    )
    _ = [event async for event in wrapped]

    calls = {c["id"]: c for c in _assistant_rows(wrapper_engine)[0].tool_calls or []}
    assert calls["r1"]["payload"] == {"arguments": arguments, "kind": "code", "result": "Stopped.", "stopped": True}
    assert (calls["r1"]["status"], calls["r1"]["reason"]) == ("done", "Read two files")
    assert calls["c1"]["payload"]["parentId"] == "r1"


async def test_the_stored_turn_takes_the_record_of_its_own_script(wrapper_engine: Engine) -> None:
    """A cut-off script keeps its changes in the turn, and another turn's script keeps its journal.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """
    with Session(wrapper_engine) as session:
        session.add_all(
            AgentCodeCallModel(
                conversation_id=_CONV_ID,
                run_id=run,
                seq=0,
                title="Write",
                tool="write_workspace_file",
                arguments={"path": "a.txt"},
                status="started",
                created_at=datetime.now(UTC),
            )
            for run in ("r1", "other")
        )
        session.commit()

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Start a script that never ends.

        Yields:
            The turn's stream events.
        """
        yield {"event": "tool_start", "data": {"id": "r1", "tool": "run_code", "reason": "Write", "kind": "code"}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    wrapped = agent_mod._wrap_with_persistence(
        _turn(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
    )
    _ = [event async for event in wrapped]

    [script] = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert script["payload"]["outcome"]["record"] == [["write_workspace_file", {"path": "a.txt"}, "unsure"]]
    with Session(wrapper_engine) as session:
        assert session.scalars(select(AgentCodeCallModel.run_id)).all() == ["other"]


@pytest.mark.parametrize("cause", ["stopped", "failed", "app_closed", "connection_lost"])
async def test_a_stop_during_a_script_reloads_as_stopped(wrapper_engine: Engine, cause: TurnCause) -> None:
    """The script and its open call are stopped, another open call failed, and the outcome is stored.

    A subagent and a command that the script started tell their own true end, under the script.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
        cause: Why the turn ended.
    """

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """End one script, then hang inside a second one.

        Yields:
            The turn's stream events.
        """
        yield {"event": "tool_start", "data": {"id": "r0", "tool": "run_code", "kind": "code"}}
        yield {"event": "tool_end", "data": {"id": "r0", "status": "ok", "result": "x", "outcome": {"state": "ok"}}}
        yield {"event": "tool_start", "data": {"id": "c0", "tool": "list_jobs"}}
        yield {"event": "tool_start", "data": {"id": "r1", "tool": "run_code", "kind": "code"}}
        yield {"event": "tool_start", "data": {"id": "c1", "tool": "read_repo_file", "parent_id": "r1"}}
        yield {"event": "tool_start", "data": {"id": "s1", "tool": "subagent", "kind": "subagent", "parent_id": "r1"}}
        yield {"event": "tool_start", "data": {"id": "x1", "tool": "exec_command", "parent_id": "r1"}}
        yield {"event": "tool_start", "data": {"id": "last", "tool": "list_jobs"}}

    wrapped = agent_mod._wrap_with_persistence(
        _turn(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        turn_end=TurnEnd(cause=cause),
    )
    async for event in wrapped:
        if event["data"].get("id") == "last":
            break
    await cast(Any, wrapped).aclose()

    calls = {c["id"]: c for c in _assistant_rows(wrapper_engine)[0].tool_calls or []}
    # The same table as for work outside a script, and as the web app's live rows.
    saved = json.loads(Path(__file__).with_name("turn_end_rows.json").read_text())[cause]
    assert calls["r0"]["payload"]["outcome"] == {"state": "ok"}
    states = {key: (call["status"], call["payload"].get("stopped")) for key, call in calls.items()}
    assert states == {
        "r0": ("done", None),
        "c0": ("error", None),
        "r1": ("done", True),
        "c1": ("done", True),
        "s1": (saved["subagent"][0], saved["subagent"][1]),
        "x1": (saved["shell"][0], saved["shell"][1]),
        "last": ("error", None),
    }
    ends = {
        key: [calls[key]["payload"].get(name) for name in ("backgroundEnd", "backgroundReason")] for key in ("s1", "x1")
    }
    assert ends == {"s1": saved["subagent"][2:], "x1": saved["shell"][2:]}
    assert {calls[key]["payload"]["parentId"] for key in ("c1", "s1", "x1")} == {"r1"}


async def test_a_cli_turn_keeps_its_commentary_todo_list_and_compaction_for_a_reload(wrapper_engine: Engine) -> None:
    """A reload shows the CLI's progress text, its last to-do list and its context compaction, as the panel did.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    async def _cli_turn() -> AsyncIterator[dict[str, Any]]:
        """Stream progress text, two to-do lists and a CLI compaction, then reply.

        Yields:
            The turn's stream events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Reading fi", "phase": "commentary"}}
        yield {"event": "message_patch", "data": {"chunk": "files", "phase": "commentary", "replace": 2}}
        yield {"event": "todo_update", "data": {"explanation": "", "steps": [{"step": "a", "status": "pending"}]}}
        steps = [{"step": "a", "status": "completed"}]
        yield {"event": "todo_update", "data": {"explanation": "Done", "steps": steps}}
        yield {"event": "compaction", "data": {"source": "cli", "trigger": "auto", "summary": ""}}
        yield {"event": "message_patch", "data": {"chunk": "Done"}}
        yield {"event": "done", "data": {"assistant_message": "Done", "model": "test-model"}}

    await _drain(_cli_turn(), wrapper_engine)

    meta = _assistant_rows(wrapper_engine)[0].router_metadata or {}
    assert meta["commentary"] == "Reading files"
    assert meta["todos"] == {"explanation": "Done", "steps": [{"step": "a", "status": "completed"}]}
    assert [(n["level"], n["kind"]) for n in meta["notices"]] == [("info", "compaction")]
    with Session(wrapper_engine) as session:
        conversation = session.get(AgentConversationModel, _CONV_ID)
        assert conversation is not None
        message = conversation_detail(session, conversation, reader=None).messages[-1]
    assert (message.commentary, message.todos) == (meta["commentary"], meta["todos"])


async def test_a_cli_turn_saves_its_commentary_cut_at_the_tool_calls(wrapper_engine: Engine) -> None:
    """A reload heads each step group with the commentary written before its first call.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    async def _cli_turn() -> AsyncIterator[dict[str, Any]]:
        """Stream commentary, a call, more commentary and a second call, then reply.

        Yields:
            The turn's stream events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Reading fi", "phase": "commentary"}}
        yield {"event": "message_patch", "data": {"chunk": "files", "phase": "commentary", "replace": 2}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "Read", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": "ok"}}
        yield {"event": "message_patch", "data": {"chunk": "Now the tests", "phase": "commentary"}}
        yield {"event": "tool_start", "data": {"id": "t2", "tool": "Bash", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t2", "status": "ok", "result": "ok"}}
        yield {"event": "message_patch", "data": {"chunk": "Done"}}
        yield {"event": "done", "data": {"assistant_message": "Done", "model": "test-model"}}

    await _drain(_cli_turn(), wrapper_engine)

    meta = _assistant_rows(wrapper_engine)[0].router_metadata or {}
    assert meta["narration"] == [
        {"text": "Reading files", "toolsBefore": 0},
        {"text": "Now the tests", "toolsBefore": 1},
    ]
    with Session(wrapper_engine) as session:
        conversation = session.get(AgentConversationModel, _CONV_ID)
        assert conversation is not None
        assert conversation_detail(session, conversation, reader=None).messages[-1].narration == meta["narration"]


async def test_a_stopped_turn_saves_only_its_reply_text(wrapper_engine: Engine) -> None:
    """Commentary and subagent text are not the reply, and a replacing patch cuts the text it replaces.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """

    async def _cli_turn() -> AsyncIterator[dict[str, Any]]:
        """Stream progress, subagent text and a restarted reply, then stop with no ``done``.

        Yields:
            The turn's stream events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Looking around", "phase": "commentary"}}
        yield {"event": "message_patch", "data": {"chunk": "sub text", "parent_id": "s1"}}
        yield {"event": "message_patch", "data": {"chunk": "Hello wor"}}
        yield {"event": "message_patch", "data": {"chunk": "world!", "replace": 3}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "Bash", "arguments": {}}}
        await asyncio.sleep(3600)

    await _drive_then_close(_cli_turn(), wrapper_engine, until="tool_start")

    assert [r.content for r in _assistant_rows(wrapper_engine)] == ["Hello world!"]


async def test_the_cli_session_turn_index_is_saved_on_the_user_row_and_not_sent(wrapper_engine: Engine) -> None:
    """A fork counts the CLI session's turns from the user rows, so the index goes on the turn's user row.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """
    with Session(wrapper_engine) as session:
        user_row = AgentMessageModel(conversation_id=_CONV_ID, role="user", content="hi", router_metadata={"x": 1})
        session.add(user_row)
        session.commit()
        user_id = user_row.id

    async def _cli_turn() -> AsyncIterator[dict[str, Any]]:
        """Reply, then report the session's turn index.

        Yields:
            The turn's stream events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Done"}}
        yield {"event": "cli_session", "data": {"session": "k-1", "turns": 3}}
        yield {"event": "done", "data": {"assistant_message": "Done", "model": "test-model"}}

    wrapped = agent_mod._wrap_with_persistence(
        _cli_turn(),
        job_store=_StubStore(wrapper_engine),
        conversation_id=_CONV_ID,
        title="hi",
        wizard_state_before={},
        user_message_id=user_id,
    )
    events = [event async for event in wrapped]

    assert "cli_session" not in [e["event"] for e in events]
    with Session(wrapper_engine) as session:
        saved = session.get(AgentMessageModel, user_id)
        assert saved is not None
        assert saved.router_metadata == {"x": 1, "cli_session": {"session": "k-1", "turns": 3}}


async def test_a_label_written_after_done_reaches_the_saved_turn(wrapper_engine: Engine) -> None:
    """The last row is often labelled after ``done``; the saved turn still gets the label, once."""

    async def _late_label_turn() -> AsyncIterator[dict[str, Any]]:
        """Think, reply, finish, then label the row."""
        yield {"event": "reasoning_patch", "data": {"chunk": "Ask for the data."}}
        yield {"event": "message_patch", "data": {"chunk": "Upload it"}}
        yield {"event": "done", "data": {"assistant_message": "Upload it", "model": "test-model"}}
        yield {"event": "thinking_summary", "data": {"index": 0, "text": "Asked for the data"}}
        yield {"event": "turn_stats", "data": {"stats": {"cents": 3, "input_tokens": 10}}}

    events = await _drain(_late_label_turn(), wrapper_engine)

    assert [e["event"] for e in events][-2:] == ["thinking_summary", "turn_stats"]
    rows = _assistant_rows(wrapper_engine)
    assert len(rows) == 1
    metadata = rows[0].router_metadata or {}
    assert [t.get("summary") for t in metadata["thinking"]] == ["Asked for the data"]
    assert metadata["stats"] == {"cents": 3, "input_tokens": 10}


async def test_a_row_whose_label_never_came_is_saved_with_one_from_its_reasoning(wrapper_engine: Engine) -> None:
    """A stream dropped before the last label arrived still saves a label for every row."""

    async def _unlabelled_turn() -> AsyncIterator[dict[str, Any]]:
        """Think at length, reply and finish; no label ever arrives."""
        yield {"event": "reasoning_patch", "data": {"chunk": "The user has support tickets. They need answers."}}
        yield {"event": "message_patch", "data": {"chunk": "Upload it"}}
        yield {"event": "done", "data": {"assistant_message": "Upload it", "model": "test-model"}}

    await _drain(_unlabelled_turn(), wrapper_engine)

    thinking = (_assistant_rows(wrapper_engine)[0].router_metadata or {})["thinking"]
    assert [t["summary"] for t in thinking] == ["The user has support tickets. They need answers."]


async def test_retracted_preamble_is_not_salvaged_as_the_reply(wrapper_engine: Engine) -> None:
    """Text withdrawn by ``message_reset`` stays out of a turn persisted on teardown."""

    async def _preamble_then_dangle() -> AsyncIterator[dict[str, Any]]:
        """Stream a preamble, retract it, settle a tool call, then dangle."""
        yield {"event": "message_patch", "data": {"chunk": "בודק את הנתונים"}}
        yield {"event": "message_reset", "data": {}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "submit_job_run_post", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": {"job_id": "d94bbebc"}}}
        while True:
            yield {"event": "ping", "data": {}}

    await _drive_then_close(_preamble_then_dangle(), wrapper_engine, until="tool_end")

    rows = _assistant_rows(wrapper_engine)
    assert len(rows) == 1
    assert rows[0].content == ""


async def test_salvaged_turn_stores_no_call_as_running(wrapper_engine: Engine) -> None:
    """A call that a closed stream cut off is saved as an error, not as running.

    A page reload closes the stream. A saved ``running`` wizard write made the
    reloaded wizard lock its fields and wait for the write forever.
    """

    async def _write_cut_off() -> AsyncIterator[dict[str, Any]]:
        """Settle one call, start a wizard write, then dangle."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "read_file", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": {}}}
        yield {"event": "tool_start", "data": {"id": "t2", "tool": "update_wizard_state", "arguments": {"x": 1}}}
        while True:
            yield {"event": "ping", "data": {}}

    await _drive_then_close(_write_cut_off(), wrapper_engine, until="ping")

    calls = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert [(c["id"], c["status"]) for c in calls] == [("t1", "done"), ("t2", "error")]
    assert calls[1]["endedAt"] is not None


async def test_empty_greeting_turn_does_not_persist_on_teardown(wrapper_engine: Engine) -> None:
    """A teardown with no text and no settled tool-calls writes no empty row."""

    async def _empty_then_dangle() -> AsyncIterator[dict[str, Any]]:
        """Emit only a ``conversation_meta`` event, then dangle with no settled content."""
        yield {"event": "conversation_meta", "data": {}}
        while True:
            yield {"event": "ping", "data": {}}

    await _drive_then_close(_empty_then_dangle(), wrapper_engine, until="conversation_meta")

    assert _assistant_rows(wrapper_engine) == []


def test_history_for_agent_attaches_tool_trace_to_assistant_turns() -> None:
    """Prior assistant turns carry what they called, so ids and failures survive the turn."""
    turns = [
        ChatTurn(role="user", content="submit it"),
        ChatTurn(
            role="assistant",
            content="Submitted.",
            tool_calls=[ChatToolCall(tool="submit_job_run_post", status="done", result='{"optimization_id":"opt_1"}')],
        ),
    ]

    history = history_for_agent(turns)

    assert history[0] == {"role": "user", "content": "submit it"}
    assert history[1]["tools"] == [
        {"tool": "submit_job_run_post", "status": "done", "result": '{"optimization_id":"opt_1"}'}
    ]


def test_history_for_agent_names_each_file_of_a_user_turn() -> None:
    """A user turn's files reach the agent as short notes; a turn with only files is not empty."""
    turns = [
        ChatTurn(role="user", content="see this", media=[{"name": "shot.png", "kind": "image"}]),
        ChatTurn(role="assistant", content="ok"),
        ChatTurn(
            role="user", content="", media=[{"name": "a.mp4", "kind": "video"}, {"name": "b.mp3", "kind": "audio"}]
        ),
    ]

    history = history_for_agent(turns)

    assert history[0]["content"] == "see this\n[image: shot.png]"
    assert history[1]["content"] == "ok"
    assert history[2]["content"] == "[video: a.mp4] [audio: b.mp3]"


def test_title_falls_back_to_the_first_media_file_name() -> None:
    """A message with no text is titled from its first media file; typed text still wins."""
    assert agent_mod._derive_title("", "screenshot.png") == "screenshot.png"
    assert agent_mod._derive_title("Fix the chart", "screenshot.png") == "Fix the chart"
    assert agent_mod._derive_title("") == ""


def test_long_title_keeps_the_message_without_an_ellipsis() -> None:
    """A long first message fills the title column; the UI, not the title, marks the cut."""
    long = "word " * 60
    assert agent_mod._derive_title(long) == long.strip()[: agent_mod.TITLE_MAX_CHARS].rstrip()
    assert "…" not in agent_mod._derive_title(long)


def test_history_for_agent_keeps_every_turn_and_tool_result_in_full() -> None:
    """No turn, tool call or result is cut: compaction alone bounds the history."""
    calls = [ChatToolCall(tool=f"t{i}", status="done", result="r" * 5000) for i in range(50)]
    turns = [ChatTurn(role="user", content=f"m{i}") for i in range(30)]
    turns.append(ChatTurn(role="assistant", content="x" * 9000, tool_calls=calls))

    history = history_for_agent(turns)

    assert len(history) == 31
    assert history[0]["content"] == "m0"
    last = history[-1]
    assert len(last["content"]) == 9000
    assert [call["tool"] for call in last["tools"]] == [f"t{i}" for i in range(50)]
    assert all(len(call["result"]) == 5000 for call in last["tools"])


def test_title_skips_attached_file_and_pasted_text_blocks() -> None:
    """A new conversation is titled from the typed question, not from a file's or paste's text."""
    message = (
        "Summarise the report\n\n"
        '<attached_file name="report.pdf">\nPage 1\nQuarterly revenue\n</attached_file>\n\n'
        "<pasted_text>\nlong paste\n</pasted_text>"
    )
    assert agent_mod._derive_title(message) == "Summarise the report"
    only_file = '<attached_file name="report.pdf">\nPage 1\nQuarterly revenue\n</attached_file>'
    assert agent_mod._derive_title(only_file) == "report.pdf"
    assert agent_mod._derive_title("<pasted_text>\nlong paste\n</pasted_text>") == ""
    with_id = '<attached_file name="report.pdf" id="c-1">\nPage 1\n</attached_file>'
    assert agent_mod._derive_title(with_id) == "report.pdf"
    assert agent_mod._derive_title("Read it " + with_id) == "Read it"


def test_title_skips_the_setup_wizard_hidden_turns() -> None:
    """A setup chat is not titled from the wizard's hidden kickoff or from its Back marker."""
    kickoff = (
        "[The wizard opened this screen; I typed nothing.] If what you know is enough, fill this screen in "
        "and continue; otherwise ask me the one thing you need."
    )
    assert agent_mod._derive_title(kickoff) == ""
    back = "[The wizard went back to this screen for your request; I typed nothing.] Change the metric to F1"
    assert agent_mod._derive_title(back) == "Change the metric to F1"
    assert agent_mod._derive_title("[The wizard went back to this screen for your request; I typed nothing.]") == ""


def test_turn_forwards_tool_trace_and_owner(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stream receives the bounded history and the caller its approvals are bound to."""
    client, engine = persistence_client
    _fund(engine)
    seen: dict[str, Any] = {}

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded kwargs and finish in one turn."""
        seen.update(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "what was the id?",
            "chat_history": [
                {
                    "role": "assistant",
                    "content": "Submitted.",
                    "tool_calls": [{"tool": "submit_job_run_post", "status": "done", "result": "opt_1"}],
                }
            ],
            "wizard_state": {},
            "trust_mode": "ask",
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )

    assert resp.status_code == 200
    assert seen["approval_owner"] == "alice@example.com"
    assert seen["chat_history"][0]["tools"][0]["result"] == "opt_1"


def test_confirm_resolves_only_for_the_stream_owner(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another account holding the call id cannot approve someone else's pending tool."""
    client, _engine = persistence_client
    registry = ApprovalRegistry()
    monkeypatch.setattr(agent_mod, "get_approval_registry", lambda: registry)
    decided = registry.register_blocking(approval_key("abc123", "alice@example.com"))

    def confirm(name: str) -> int:
        """POST a confirm for the shared call id as ``name``.

        Args:
            name: The session identity sending the confirm.

        Returns:
            The HTTP status code.
        """
        return client.post(
            "/optimizations/generalist-agent/confirm",
            json={"call_id": "abc123", "approved": True},
            headers={"Authorization": f"Bearer {_session_token(name)}"},
        ).status_code

    assert confirm("mallory@example.com") == 404
    assert not decided.is_set()
    assert confirm("alice@example.com") == 200
    assert decided.is_set()


def test_turn_does_not_block_the_event_loop_on_a_cold_catalog(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cold catalog build runs off the loop, so the loop can still run while it waits (SKY-603)."""
    client, engine = persistence_client
    _fund(engine)
    release = threading.Event()
    builds: list[bool] = []

    def held_build() -> model_catalog.ModelCatalogResponse:
        """Hold the build until the event loop releases it.

        Returns:
            A catalog with the chosen model.
        """
        builds.append(release.wait(2))
        model = model_catalog.CatalogModel(value="openai/gpt-test", label="gpt-test", provider="openai", available=True)
        return model_catalog.ModelCatalogResponse(providers=[], models=[model])

    monkeypatch.setattr(model_catalog, "_cached_response", None)
    monkeypatch.setattr(model_catalog, "_refresh_in_flight", False)
    monkeypatch.setattr(model_catalog, "get_catalog", held_build)

    async def post_and_release() -> httpx.Response:
        """Send the turn, then release the build from the event loop.

        Returns:
            The route's response.
        """
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            request = asyncio.create_task(
                http.post(
                    "/optimizations/generalist-agent",
                    json={
                        "user_message": "hi",
                        "chat_history": [],
                        "wizard_state": {},
                        "trust_mode": "ask",
                        "model": "openai/gpt-test",
                    },
                    headers={"Authorization": f"Bearer {_session_token()}"},
                )
            )
            await asyncio.sleep(0.05)
            release.set()
            return await request

    resp = asyncio.run(post_and_release())

    assert resp.status_code == 200, resp.text
    assert builds
    assert all(builds)


def test_steer_is_stored_before_the_agent_reads_it_and_feedback_keys_on_it(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The steer hook stores the steer row once and points the feedback target at it (SKY-580)."""
    client, engine = persistence_client
    _fund(engine)
    seen: dict[str, Any] = {}

    async def steer_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Take one steer the way the agent loop does, then finish the turn.

        Args:
            **kwargs: The router's arguments for the turn.

        Yields:
            The steer event and the terminal ``done`` event.
        """
        first_id = kwargs["feedback_target"].user_message_id
        await asyncio.to_thread(kwargs["on_steer"], "also the score is wrong")
        seen.update(kwargs, first_id=first_id)
        yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also the score is wrong"}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steer_stream)
    resp = client.post(
        "/optimizations/generalist-agent",
        json={"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": "ask"},
        headers={"Authorization": f"Bearer {_session_token()}"},
    )

    assert resp.status_code == 200
    assert _stored_contents(engine) == ["hi", "also the score is wrong", "ok"]
    with Session(engine) as session:
        rows = session.query(AgentMessageModel).all()
        ids = {m.content: m.id for m in rows}
        authors = [(m.router_metadata or {}).get(late_subagents.AUTHOR_KEY) for m in rows if m.role == "user"]
    # Both name their sender, so a turn that Skynet starts knows whose results it may read.
    assert authors == [late_subagents.author_mark("alice@example.com")] * 2
    assert seen["first_id"] == ids["hi"]
    assert seen["feedback_target"].user_message_id == ids["also the score is wrong"]


def test_the_places_that_the_user_did_not_write_are_stored_and_reach_the_agent(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The message, the history and a steer keep clean text, with the places of the model's text beside it."""
    client, engine = persistence_client
    _fund(engine)
    seen: dict[str, Any] = {}

    async def steer_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Take one steer with marks, then finish the turn.

        Args:
            **kwargs: The router's arguments for the turn.

        Yields:
            The terminal ``done`` event.
        """
        seen.update(kwargs)
        await asyncio.to_thread(kwargs["on_steer"], "\u2063/deploy\u2064 now")
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steer_stream)
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "> $deploy?\nYes",
            "model_parts": [[2, 10]],
            "chat_history": [
                {"role": "user", "content": "Go", "model_parts": [[0, 2]]},
                {"role": "assistant", "content": "ok"},
            ],
            "wizard_state": {},
            "trust_mode": "ask",
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )

    assert resp.status_code == 200
    assert seen["user_message"] == "> $deploy?\nYes"
    assert [list(part) for part in seen["model_parts"]] == [[2, 10]]
    assert [list(part) for part in seen["chat_history"][0]["model_parts"]] == [[0, 2]]
    with Session(engine) as session:
        users = session.query(AgentMessageModel).filter_by(role="user").order_by(AgentMessageModel.id).all()
        assert [(row.content, (row.router_metadata or {}).get("model_parts")) for row in users] == [
            ("> $deploy?\nYes", [[2, 10]]),
            ("/deploy now", [[0, 7]]),
        ]


def test_failed_steer_store_gives_feedback_not_sent(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A steer whose store fails gives "not sent", not a report on the first message (SKY-580)."""
    client, engine = persistence_client
    _fund(engine)
    persist = agent_mod._persist_user_turn
    seen: dict[str, Any] = {}

    def failing_persist(job_store: Any, conversation_id: str, text: str, **kwargs: Any) -> int:
        """Store the first message, and fail on the steer.

        Args:
            job_store: The router's store.
            conversation_id: The chat.
            text: The user text.
            **kwargs: The store options, such as ``steer``.

        Returns:
            The stored message id.

        Raises:
            RuntimeError: The text is the steer.
        """
        if text == "also the score is wrong":
            raise RuntimeError("store down")
        return persist(job_store, conversation_id, text, **kwargs)

    async def steer_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Take one steer whose store fails, then send feedback about it.

        Args:
            **kwargs: The router's arguments for the turn.

        Yields:
            The terminal ``done`` event.
        """
        with pytest.raises(RuntimeError):
            await asyncio.to_thread(kwargs["on_steer"], "also the score is wrong")
        tool = send_feedback_tool(kwargs["feedback_target"], agent="generalist")
        seen["result"] = await tool.func(tool_name="t", user_quote="also the score is wrong", summary="s")
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "_persist_user_turn", failing_persist)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", steer_stream)
    resp = client.post(
        "/optimizations/generalist-agent",
        json={"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": "ask"},
        headers={"Authorization": f"Bearer {_session_token()}"},
    )

    assert resp.status_code == 200
    assert seen["result"] == FEEDBACK_NOT_SENT
    with Session(engine) as session:
        assert session.query(AgentFeedbackReportModel).count() == 0


def _add_media(engine: Engine, media_id: str, kind: str, owner: str = "alice@example.com") -> None:
    """Store one chat media row.

    Args:
        engine: The SQLite engine.
        media_id: The row id.
        kind: ``image``, ``video``, ``audio`` or ``document``.
        owner: The username that owns the row.
    """
    mime = {"image": "image/png", "video": "video/mp4", "audio": "audio/mpeg", "document": "application/pdf"}[kind]
    with Session(engine) as session:
        session.add(
            ChatMediaModel(
                id=media_id,
                username=owner,
                filename=f"{media_id}.bin",
                kind=kind,
                mime_type=mime,
                byte_size=3,
                data=b"abc",
            )
        )
        session.commit()


def _media_turn(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    media_ids: list[str],
    *,
    vision: bool,
    persist: bool = False,
    **fields: Any,
) -> tuple[Any, dict[str, Any]]:
    """Run one turn with media on a catalog model that does or does not accept images.

    Args:
        client: Bound test client.
        monkeypatch: Pytest fixture used to stub the catalog and the agent.
        media_ids: The media ids the turn sends.
        vision: Whether the catalog marks the model as a vision model.
        persist: Whether the server stores the turn.
        **fields: More request fields, such as ``conversation_id``.

    Returns:
        The response and the arguments the agent received.
    """
    seen: dict[str, Any] = {}

    async def capture_stream(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the forwarded kwargs and finish in one turn."""
        seen.update(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    entry = SimpleNamespace(
        value="openai/gpt-test",
        supports_thinking=False,
        reasoning_efforts=None,
        supports_vision=vision,
        max_input_tokens=None,
        max_output_tokens=None,
    )
    monkeypatch.setattr(agent_mod, "run_generalist_agent", capture_stream)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: SimpleNamespace(models=[entry]))
    monkeypatch.setattr(agent_mod, "catalog_snapshot", lambda: SimpleNamespace(models=[entry]))
    resp = client.post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "look",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "model": "openai/gpt-test",
            "persist": persist,
            "media_ids": media_ids,
            **fields,
        },
        headers={"Authorization": f"Bearer {_session_token()}"},
    )
    return resp, seen


def test_vision_model_gets_images_and_video_stays_a_reference(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A vision model sees the image as a data URI; the video is only named, with a notice."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _add_media(engine, "vid-1", "video")

    resp, seen = _media_turn(client, monkeypatch, ["img-1", "vid-1"], vision=True)

    assert resp.status_code == 200
    assert seen["images"] == [f"data:image/png;base64,{base64.b64encode(b'abc').decode()}"]
    assert seen["user_message"].startswith("look")
    assert "vid-1.bin" in seen["user_message"]
    assert "img-1.bin" not in seen["user_message"]
    assert 'event: media_notice\ndata: {"reference_ids": ["vid-1"]}' in resp.text


def test_model_without_vision_names_the_image_as_a_reference(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model with no image input gets no images, and the image becomes a named reference."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")

    resp, seen = _media_turn(client, monkeypatch, ["img-1"], vision=False)

    assert resp.status_code == 200
    assert seen["images"] is None
    assert "img-1.bin" in seen["user_message"]
    assert "cannot view" in seen["user_message"]
    assert '"reference_ids": ["img-1"]' in resp.text


def test_stored_turn_names_its_media_and_moves_it_to_the_chat(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored user turn names its files for a reload, and the files belong to the chat."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _add_media(engine, "vid-1", "video")

    resp, _ = _media_turn(client, monkeypatch, ["img-1", "vid-1"], vision=True, persist=True)

    assert resp.status_code == 200
    with Session(engine) as session:
        turn = session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").one()
        assert turn.content == "look"
        assert turn.router_metadata["media"] == [
            {"id": "img-1", "name": "img-1.bin", "kind": "image"},
            {"id": "vid-1", "name": "vid-1.bin", "kind": "video"},
        ]
        owners = {row.id: row.conversation_id for row in session.query(ChatMediaModel)}
    assert owners == {"img-1": turn.conversation_id, "vid-1": turn.conversation_id}


def test_stored_turn_links_each_document_original_to_its_file_block(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A document original keeps its file block's id as ``card``; other media gets none."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "doc-1", "document")
    _add_media(engine, "doc-2", "document")
    _add_media(engine, "img-1", "image")

    resp, _ = _media_turn(
        client,
        monkeypatch,
        ["doc-1", "doc-2", "img-1"],
        vision=True,
        persist=True,
        media_cards={"doc-1": "card-a", "img-1": "card-x"},
    )

    assert resp.status_code == 200
    with Session(engine) as session:
        turn = session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").one()
        assert turn.router_metadata["media"] == [
            {"id": "doc-1", "name": "doc-1.bin", "kind": "document", "card": "card-a"},
            {"id": "doc-2", "name": "doc-2.bin", "kind": "document"},
            {"id": "img-1", "name": "img-1.bin", "kind": "image"},
        ]


@pytest.mark.parametrize(
    "cards",
    [{"doc-2": "card-a"}, {"doc-1": "bad card"}, {"doc-1": ""}, {"doc-1": "a" * 65}, {"doc-1": '"><x'}],
)
def test_turn_refuses_a_bad_media_card_link(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
    cards: dict[str, str],
) -> None:
    """A card link for a file the turn does not send, or a card id that is not plain, is a 422."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "doc-1", "document")

    resp, _ = _media_turn(client, monkeypatch, ["doc-1"], vision=True, persist=True, media_cards=cards)

    assert resp.status_code == 422
    with Session(engine) as session:
        assert session.query(AgentMessageModel).count() == 0


@pytest.mark.parametrize("text", ["", "same"])
def test_regenerate_retry_keeps_a_previous_turn_with_other_files(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
    text: str,
) -> None:
    """A retry with equal text but other files keeps the previous turn and its file.

    A refused send stores nothing, so its ``regenerate`` retry finds the
    previous turn last. Equal text alone (empty for messages with only
    files) must not let the retry delete that turn.
    """
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-a", "image")
    _add_media(engine, "img-b", "image")
    first, _ = _media_turn(client, monkeypatch, ["img-a"], vision=True, persist=True, user_message=text)
    assert first.status_code == 200
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id

    retried, _ = _media_turn(
        client,
        monkeypatch,
        ["img-b"],
        vision=True,
        persist=True,
        user_message=text,
        conversation_id=cid,
        regenerate=True,
    )

    assert retried.status_code == 200
    with Session(engine) as session:
        turns = (
            session.query(AgentMessageModel)
            .filter(AgentMessageModel.role == "user")
            .order_by(AgentMessageModel.id)
            .all()
        )
        assert [[item["id"] for item in turn.router_metadata["media"]] for turn in turns] == [["img-a"], ["img-b"]]
        assert {row.id for row in session.query(ChatMediaModel)} == {"img-a", "img-b"}


def test_regenerate_retry_with_the_same_files_replaces_the_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A retry with the same text and files replaces the saved turn and keeps its file."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-a", "image")
    first, _ = _media_turn(client, monkeypatch, ["img-a"], vision=True, persist=True, user_message="")
    assert first.status_code == 200
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id

    retried, _ = _media_turn(
        client, monkeypatch, ["img-a"], vision=True, persist=True, user_message="", conversation_id=cid, regenerate=True
    )

    assert retried.status_code == 200
    with Session(engine) as session:
        assert session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").count() == 1
        assert session.get(ChatMediaModel, "img-a").conversation_id == cid


def test_media_only_first_turn_titles_the_chat_from_the_file_name(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first turn with files and no text names the chat after the first file, and the title task sees it."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    titled: list[tuple[str, str]] = []
    monkeypatch.setattr(
        agent_mod,
        "_start_title_task",
        lambda _store, _user, _model, _cid, message, cut: titled.append((message, cut)),
    )

    resp, _ = _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True, user_message="")

    assert resp.status_code == 200
    with Session(engine) as session:
        assert session.query(AgentConversationModel).one().title == "img-1.bin"
    assert titled == [("img-1.bin", "img-1.bin")]


def test_turn_in_another_chat_copies_media_and_leaves_the_source_in_place(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file that another chat holds stays there; the new chat stores its own copy.

    The model cannot see images, so the notice names the file by the copy's id.
    """
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id="src", username="alice@example.com", title="src", pinned=False, created_at=now, updated_at=now
            )
        )
        session.flush()
        session.get(ChatMediaModel, "img-1").conversation_id = "src"
        session.commit()

    resp, _ = _media_turn(client, monkeypatch, ["img-1"], vision=False, persist=True)

    assert resp.status_code == 200
    with Session(engine) as session:
        turn = session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").one()
        copy_id = turn.router_metadata["media"][0]["id"]
        assert copy_id != "img-1"
        assert session.get(ChatMediaModel, "img-1").conversation_id == "src"
        copy = session.get(ChatMediaModel, copy_id)
        assert (copy.conversation_id, copy.data, copy.filename) == (turn.conversation_id, b"abc", "img-1.bin")
        assert copy.created_at is not None
    assert f'"reference_ids": ["{copy_id}"]' in resp.text


def test_edit_deletes_the_files_that_only_the_old_turn_named(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An edit that sends other files deletes the old turn's files from the chat."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _add_media(engine, "img-2", "image")
    _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id

    resp, _ = _media_turn(
        client, monkeypatch, ["img-2"], vision=True, persist=True, conversation_id=cid, edit_user_text="look"
    )

    assert resp.status_code == 200
    with Session(engine) as session:
        owners = {row.id: row.conversation_id for row in session.query(ChatMediaModel)}
    assert owners == {"img-2": cid}


def _edit_with_kept_file(client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> str:
    """Store a chat whose first turn holds two files and whose second turn holds one.

    Args:
        client: Bound test client.
        engine: The SQLite engine.
        monkeypatch: Pytest fixture used to stub the agent.

    Returns:
        The chat's id.
    """
    _fund(engine)
    for media_id in ("img-1", "img-2", "img-3", "img-4"):
        _add_media(engine, media_id, "image")
    _media_turn(client, monkeypatch, ["img-1", "img-2"], vision=True, persist=True)
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id
    later, _ = _media_turn(
        client, monkeypatch, ["img-3"], vision=True, persist=True, conversation_id=cid, user_message="later"
    )
    assert later.status_code == 200
    return cid


def test_edit_that_sends_a_kept_file_by_its_id_does_not_delete_it(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An edit names a file of the old turn again: it stays, with no copy, and the dropped files go."""
    client, engine = persistence_client
    cid = _edit_with_kept_file(client, engine, monkeypatch)

    resp, _ = _media_turn(
        client,
        monkeypatch,
        ["img-1", "img-4"],
        vision=True,
        persist=True,
        conversation_id=cid,
        user_message="edited",
        edit_user_text="look",
    )

    assert resp.status_code == 200
    with Session(engine) as session:
        turn = session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").one()
        assert turn.router_metadata is not None
        assert [item["id"] for item in turn.router_metadata["media"]] == ["img-1", "img-4"]
        assert {row.id: row.conversation_id for row in session.query(ChatMediaModel)} == {"img-1": cid, "img-4": cid}


@pytest.mark.parametrize("foreign", [False, True])
def test_failed_edit_with_a_kept_file_keeps_the_old_turns_and_files(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
    foreign: bool,
) -> None:
    """A file that goes away, or that another user owns, fails the edit; the old turns and files stay."""
    client, engine = persistence_client
    cid = _edit_with_kept_file(client, engine, monkeypatch)
    added = "img-4"
    if foreign:
        added = "bob-1"
        _add_media(engine, added, "image", owner="bob@example.com")
    else:
        _delete_before_attach(monkeypatch, added)

    resp, _ = _media_turn(
        client,
        monkeypatch,
        ["img-1", added],
        vision=True,
        persist=True,
        conversation_id=cid,
        user_message="edited",
        edit_user_text="look",
    )

    assert resp.status_code == 404
    with Session(engine) as session:
        turns = session.query(AgentMessageModel).filter(AgentMessageModel.role == "user").order_by(AgentMessageModel.id)
        assert [turn.content for turn in turns] == ["look", "later"]
        owners = {row.id: row.conversation_id for row in session.query(ChatMediaModel)}
    assert owners == {"img-1": cid, "img-2": cid, "img-3": cid, "img-4": None} | ({"bob-1": None} if foreign else {})


def test_send_refuses_a_file_copy_over_the_storage_quota(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that must copy another chat's file over the quota gets the upload's 409 and makes no chat."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id="src", username="alice@example.com", title="src", pinned=False, created_at=now, updated_at=now
            )
        )
        session.flush()
        session.get(ChatMediaModel, "img-1").conversation_id = "src"
        session.commit()
    client.app.state.job_store.quota = 0

    resp, _ = _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)

    assert resp.status_code == 409
    with Session(engine) as session:
        assert [row.id for row in session.query(ChatMediaModel)] == ["img-1"]
        assert session.query(AgentMessageModel).count() == 0
        assert [row.id for row in session.query(AgentConversationModel)] == ["src"]


def test_stale_unsent_media_is_a_404_and_stores_nothing(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A send that names a stale unsent file fails before the turn is stored."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    with Session(engine) as session:
        session.get(ChatMediaModel, "img-1").created_at = (
            datetime.now(UTC) - UNSENT_MEDIA_RETENTION - timedelta(hours=1)
        )
        session.commit()

    resp, seen = _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)

    assert resp.status_code == 404
    assert seen == {}
    with Session(engine) as session:
        assert session.query(AgentMessageModel).count() == 0


def test_attach_failure_fails_the_send_instead_of_dropping_the_turn(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file that goes away while the turn is stored fails the send; the turn is never silently lost."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")

    def gone(*_args: Any) -> dict[str, str]:
        """Fail as attach_media_to_chat does when a file is deleted under it."""
        raise HTTPException(status_code=404, detail="Attachment not found.")

    monkeypatch.setattr(agent_mod, "attach_media_to_chat", gone)

    resp, seen = _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)

    assert resp.status_code == 404
    assert seen == {}
    with Session(engine) as session:
        assert session.query(AgentMessageModel).count() == 0


def _delete_before_attach(monkeypatch: pytest.MonkeyPatch, media_id: str) -> None:
    """Delete a file inside the send's transaction, just before the attach reads it.

    This stands for a delete that commits after the quota check and before
    the attach locks the rows.

    Args:
        monkeypatch: Pytest fixture used to wrap the attach.
        media_id: The file to delete.
    """
    real = agent_mod.attach_media_to_chat

    def attach(session: Session, *args: Any) -> dict[str, str]:
        """Delete the file in the send's session, then attach as usual."""
        session.execute(delete(ChatMediaModel).where(ChatMediaModel.id == media_id))
        return real(session, *args)

    monkeypatch.setattr(agent_mod, "attach_media_to_chat", attach)


def test_file_deleted_during_a_new_chat_send_leaves_no_chat(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file deleted after the quota check fails the send and rolls back the new chat."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _delete_before_attach(monkeypatch, "img-1")

    resp, seen = _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)

    assert resp.status_code == 404
    assert seen == {}
    with Session(engine) as session:
        assert session.query(AgentConversationModel).count() == 0
        assert session.query(AgentMessageModel).count() == 0
        assert [row.id for row in session.query(ChatMediaModel)] == ["img-1"]


def test_file_deleted_during_an_edit_keeps_the_old_turns(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file deleted after the quota check fails an edit; the turns it would replace stay."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _add_media(engine, "img-2", "image")
    _media_turn(client, monkeypatch, ["img-1"], vision=True, persist=True)
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id
        before = [(row.role, row.content) for row in session.query(AgentMessageModel).order_by(AgentMessageModel.id)]
    _delete_before_attach(monkeypatch, "img-2")

    resp, _ = _media_turn(
        client, monkeypatch, ["img-2"], vision=True, persist=True, conversation_id=cid, edit_user_text="look"
    )

    assert resp.status_code == 404
    with Session(engine) as session:
        after = [(row.role, row.content) for row in session.query(AgentMessageModel).order_by(AgentMessageModel.id)]
        owners = {row.id: row.conversation_id for row in session.query(ChatMediaModel)}
    assert after == before
    assert owners == {"img-1": cid, "img-2": None}


def test_send_loads_bytes_only_for_the_images_the_model_sees(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Video and reference files keep their bytes in the database during the turn."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-1", "image")
    _add_media(engine, "vid-1", "video")
    read: list[list[str]] = []
    real = agent_mod.load_media_data
    monkeypatch.setattr(agent_mod, "load_media_data", lambda eng, ids: read.append(ids) or real(eng, ids))

    resp, seen = _media_turn(client, monkeypatch, ["img-1", "vid-1"], vision=True)

    assert resp.status_code == 200
    assert read == [["img-1"]]
    assert len(seen["images"]) == 1


def test_split_media_sends_images_only_up_to_the_turn_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Images past the turn's image budget become named references."""
    monkeypatch.setattr(agent_mod, "MAX_MODEL_IMAGE_BYTES", 5)
    rows = [
        ChatMediaModel(id=f"img-{n}", filename="f.png", kind="image", mime_type="image/png", byte_size=3, data=b"abc")
        for n in (1, 2)
    ]

    images, references = agent_mod._split_media(rows, sees_images=True)

    assert [row.id for row in images] == ["img-1"]
    assert [row.id for row in references] == ["img-2"]


def test_split_media_leaves_document_originals_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A document original is neither model input nor a reference note: the message holds its text."""
    rows = [
        ChatMediaModel(id="doc-1", filename="a.pdf", kind="document", mime_type="application/pdf", byte_size=3),
        ChatMediaModel(id="vid-1", filename="v.mp4", kind="video", mime_type="video/mp4", byte_size=3),
    ]

    images, references = agent_mod._split_media(rows, sees_images=True)

    assert images == []
    assert [row.id for row in references] == ["vid-1"]


def test_history_names_media_but_not_document_originals() -> None:
    """A past turn's media gets a short note; its document original gets none."""
    turn = agent_mod.ChatTurn(
        role="user",
        content="see",
        media=[{"name": "a.pdf", "kind": "document"}, {"name": "v.mp4", "kind": "video"}],
    )
    only_document = agent_mod.ChatTurn(role="user", content="read", media=[{"name": "a.pdf", "kind": "document"}])

    history = history_for_agent([turn, only_document])

    assert history[0]["content"] == "see\n[video: v.mp4]"
    assert history[1]["content"] == "read"


def test_turn_without_media_keeps_the_message(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn with no media sends the text as it is and emits no notice."""
    client, engine = persistence_client
    _fund(engine)

    resp, seen = _media_turn(client, monkeypatch, [], vision=True)

    assert resp.status_code == 200
    assert seen["user_message"] == "look"
    assert seen["images"] is None
    assert "media_notice" not in resp.text


def test_turn_refuses_another_users_media(
    persistence_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A media id that another user owns gets a 404, and the agent never runs."""
    client, engine = persistence_client
    _fund(engine)
    _add_media(engine, "img-m", "image", owner="mallory@example.com")

    resp, seen = _media_turn(client, monkeypatch, ["img-m"], vision=True)

    assert resp.status_code == 404
    assert seen == {}


@pytest.mark.parametrize(
    ("vision", "expected"),
    [(True, True), (False, False)],
)
def test_sees_images_follows_the_catalog(monkeypatch: pytest.MonkeyPatch, vision: bool, expected: bool) -> None:
    """Only a catalog vision model gets image input."""
    entry = SimpleNamespace(value="openai/gpt-test", supports_vision=vision)
    monkeypatch.setattr(agent_mod, "catalog_snapshot", lambda: SimpleNamespace(models=[entry]))
    config = ModelConfig(name="openai/gpt-test", token_source=TOKEN_SOURCE_MANAGED)

    assert agent_mod._sees_images(config) is expected


@pytest.mark.parametrize(("base_url", "expected"), [(None, True), ("https://203.0.113.7/v1", False)])
def test_sees_images_follows_the_local_menu_except_on_an_own_endpoint(
    monkeypatch: pytest.MonkeyPatch, base_url: str | None, expected: bool
) -> None:
    """With an empty catalog the Mac app's menu answers, but not for an endpoint that reuses a model's name."""
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod, "catalog_snapshot", lambda: None)
    monkeypatch.setattr(local_model_menu, "_vision", {"openrouter/a/sees": True})
    config = ModelConfig(name="openrouter/a/sees", token_source=TOKEN_SOURCE_BYOK, base_url=base_url)

    assert agent_mod._sees_images(config) is expected


def test_sees_images_is_false_before_the_catalog_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no catalog yet, the turn treats every image as a reference."""
    monkeypatch.setattr(agent_mod, "catalog_snapshot", lambda: None)

    assert agent_mod._sees_images(ModelConfig(name="openai/gpt-test")) is False


def _post_bound_turn(client: TestClient, workspace: Any, conversation_id: str | None = None) -> Any:
    """POST one turn that names a chat binding.

    Args:
        client: Bound test client.
        workspace: The ``workspace`` field of the request.
        conversation_id: Existing conversation to continue, if any.

    Returns:
        The streaming ``Response``.
    """
    return client.post(
        "/optimizations/generalist-agent",
        json={"user_message": "hi", "conversation_id": conversation_id, "workspace": workspace},
        headers={"Authorization": f"Bearer {_session_token()}"},
    )


def _binding(engine: Engine) -> list[tuple[Any, Any, Any]]:
    """Read the binding of every stored conversation.

    Args:
        engine: The test engine.

    Returns:
        One ``(repo_provider, repository, repo_path)`` tuple per conversation.
    """
    with Session(engine) as session:
        return [(c.repo_provider, c.repository, c.repo_path) for c in session.query(AgentConversationModel)]


def test_first_turn_stores_the_workspace_and_a_later_turn_keeps_it(
    persistence_client: tuple[TestClient, Engine],
) -> None:
    """The turn that creates the chat binds it; a later turn's workspace changes nothing."""
    client, engine = persistence_client
    _fund(engine)

    first = _post_bound_turn(client, {"repo_provider": "gitlab", "repository": "team/app", "repo_path": None})
    assert first.status_code == 200, first.text
    with Session(engine) as session:
        cid = session.query(AgentConversationModel).one().id
    later = _post_bound_turn(client, {"repo_provider": "github", "repository": "octo/other", "repo_path": None}, cid)
    unbound = _post_bound_turn(client, None, cid)

    assert (later.status_code, unbound.status_code) == (200, 200)
    assert _binding(engine) == [("gitlab", "team/app", None)]


def test_turn_rejects_a_bad_workspace_shape(persistence_client: tuple[TestClient, Engine]) -> None:
    """A host binding without ``repository`` is a 422 and stores no chat."""
    client, engine = persistence_client
    _fund(engine)

    resp = _post_bound_turn(client, {"repo_provider": "github", "repository": None, "repo_path": None})

    assert resp.status_code == 422
    assert _binding(engine) == []


def test_turn_refuses_a_local_folder_outside_desktop_local_mode(
    persistence_client: tuple[TestClient, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hosted turn cannot bind a chat to a path on the server, and stores no chat."""
    client, engine = persistence_client
    _fund(engine)
    monkeypatch.setattr(agent_mod.settings, "local_mode", False)

    resp = _post_bound_turn(client, {"repo_provider": "local", "repository": None, "repo_path": "/etc"})

    assert resp.status_code == 400
    assert _binding(engine) == []


def _activity(engine: Engine) -> tuple[str | None, datetime | None]:
    """Read the seeded conversation's activity state and heartbeat.

    Args:
        engine: Engine to query.

    Returns:
        ``(activity, activity_at)`` of the seeded row.
    """
    with Session(engine) as session:
        row = session.get(AgentConversationModel, _CONV_ID)
        assert row is not None
        return row.activity, row.activity_at


async def test_turn_marks_the_chat_working_then_idle(wrapper_engine: Engine) -> None:
    """A turn writes ``working`` while it runs and clears the state when it ends."""
    seen: list[str | None] = []

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Record the stored state mid-turn, then end the turn."""
        yield {"event": "message_patch", "data": {"chunk": "hi"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "done", "data": {"assistant_message": "hi"}}

    await _drain(_turn(), wrapper_engine)

    assert seen == ["working"]
    activity, at = _activity(wrapper_engine)
    assert activity is None
    assert at is not None


async def test_turn_marks_a_pending_approval_and_its_resolution(wrapper_engine: Engine) -> None:
    """``pending_approval`` stores ``approval``; ``approval_resolved`` goes back to ``working``."""
    seen: list[str | None] = []

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Ask for one approval, record the stored states, then end the turn."""
        yield {"event": "pending_approval", "data": {"call_id": "c1"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "approval_resolved", "data": {"call_id": "c1"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _drain(_turn(), wrapper_engine)

    assert seen == ["approval", "working"]
    assert _activity(wrapper_engine)[0] is None


async def test_turn_marks_a_cli_question_as_waiting(wrapper_engine: Engine) -> None:
    """A CLI question stores ``approval``; the chat goes back to ``working`` when no card waits.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """
    seen: list[str | None] = []

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Ask one CLI question, record the stored states, then end the turn."""
        yield {"event": "user_input_request", "data": {"request_id": "r1", "questions": []}}
        yield {"event": "pending_approval", "data": {"id": "a1", "tool": "Bash"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "user_input_resolved", "data": {"request_id": "r1"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "approval_expired", "data": {"id": "a1"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _drain(_turn(), wrapper_engine)

    # The approval still waits after the question is answered.
    assert seen == ["approval", "approval", "working"]


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ([{"label": "A"}, {"label": "B"}], "question"),
        ([{"label": "A"}, {"label": " "}], None),
    ],
)
async def test_turn_that_asks_the_user_leaves_a_question(
    wrapper_engine: Engine, options: list[dict[str, str]], expected: str | None
) -> None:
    """A turn ending on ``ask_user`` with two real options leaves ``question``; fewer leave idle."""

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Ask the user a question and end the turn."""
        yield {"event": "tool_start", "data": {"id": "q1", "tool": "ask_user", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "q1", "status": "ok", "result": {"options": options}}}
        yield {"event": "done", "data": {"assistant_message": "?"}}

    await _drain(_turn(), wrapper_engine)

    assert _activity(wrapper_engine)[0] == expected


async def test_closed_stream_clears_the_working_state(wrapper_engine: Engine) -> None:
    """A stream that closes before ``done`` still clears ``working``."""

    async def _dangle() -> AsyncIterator[dict[str, Any]]:
        """Stream text forever without a ``done`` event."""
        while True:
            yield {"event": "message_patch", "data": {"chunk": "..."}}

    await _drive_then_close(_dangle(), wrapper_engine, until="message_patch")

    assert _activity(wrapper_engine)[0] is None


async def test_turn_does_not_clear_the_state_of_a_newer_turn(wrapper_engine: Engine) -> None:
    """When a newer turn writes its own heartbeat, the older turn's end leaves it."""
    newer = datetime(2030, 1, 1, tzinfo=UTC)

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Let a newer turn take the row, then end this turn."""
        with Session(wrapper_engine) as session:
            row = session.get(AgentConversationModel, _CONV_ID)
            assert row is not None
            row.activity = "working"
            row.activity_at = newer
            session.commit()
        yield {"event": "done", "data": {"assistant_message": "hi"}}

    await _drain(_turn(), wrapper_engine)

    activity, at = _activity(wrapper_engine)
    assert activity == "working"
    assert at is not None
    assert at.replace(tzinfo=UTC) == newer


def test_sending_a_message_marks_the_chat_read(wrapper_engine: Engine) -> None:
    """The user's own message marks an existing chat and a new chat read."""
    store = _StubStore(wrapper_engine)

    agent_mod._ensure_conversation(store, _CONV_ID, "alice@example.com", "again")
    new_id, _ = agent_mod._ensure_conversation(store, None, "alice@example.com", "first")

    with Session(wrapper_engine) as session:
        for cid in (_CONV_ID, new_id):
            row = session.get(AgentConversationModel, cid)
            assert row is not None
            assert row.last_seen_at is not None
            assert row.last_seen_at >= row.updated_at


class _RunningChat:
    """A server with every chat route, and one stored chat whose next turn waits after its first paid output."""

    def __init__(self, app: FastAPI, engine: Engine) -> None:
        """Start with a closed gate.

        Args:
            app: The app that serves the routes.
            engine: The app's database.
        """
        self.app = app
        self.engine = engine
        self.conversation_id = ""
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.ran: list[str] = []
        self.charged: list[str] = []

    async def paid(self, name: str, usage_sink: list) -> AsyncIterator[dict[str, Any]]:
        """Use a paid model, then wait for the gate.

        Args:
            name: The work, as the test reads it.
            usage_sink: Receives the used model.

        Yields:
            One output event.
        """
        self.ran.append(name)
        usage_sink.append(SimpleNamespace(token_source=TOKEN_SOURCE_MANAGED))
        yield {"event": "message_patch", "data": {"chunk": "partial"}}
        self.started.set()
        await self.gate.wait()

    async def turn(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer a turn: at once for "hi", and after the gate for every other message.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        text = kwargs["user_message"]
        if text != "hi":
            async for event in self.paid(text, kwargs["usage_sink"]):
                yield event
        yield {"event": "done", "data": {"assistant_message": f"re: {text}", "model": "test-model"}}

    async def request(
        self, method: str, path: str, *, name: str = "alice@example.com", **kwargs: Any
    ) -> httpx.Response:
        """Send one request.

        Args:
            method: The HTTP method.
            path: The route.
            name: The signed-in user.
            **kwargs: The request options.

        Returns:
            The response.
        """
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.request(
                method, path, headers={"Authorization": f"Bearer {_session_token(name)}"}, **kwargs
            )

    async def send(self, text: str) -> httpx.Response:
        """Send one user message to the chat.

        Args:
            text: The message.

        Returns:
            The whole response.
        """
        body = {"user_message": text, "chat_history": [], "wizard_state": {}, "conversation_id": self.conversation_id}
        return await self.request("POST", "/optimizations/generalist-agent", json=body)

    async def compact(self) -> httpx.Response:
        """Condense the chat with ``/compact``.

        Returns:
            The whole response.
        """
        turns = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "re: hi"}]
        body = {"chat_history": turns, "conversation_id": self.conversation_id}
        return await self.request("POST", "/optimizations/generalist-agent/compact", json=body)

    async def send_until_client_leaves(
        self, text: str, conversation_id: str | None, *, broken_send: bool = False
    ) -> None:
        """Send one user message, and close the connection when the turn is at work, as the Stop button does.

        ``httpx.ASGITransport`` never reports a closed connection, so this calls the app itself.

        Args:
            text: The message.
            conversation_id: The chat, or None for a new one.
            broken_send: Whether the server learns of the closed connection from a failed send, as Uvicorn
                reports it to an app of ASGI 2.4, and not from a message.
        """
        body = {"user_message": text, "chat_history": [], "wizard_state": {}, "conversation_id": conversation_id}
        messages = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

        async def receive() -> dict[str, Any]:
            """Give the request, and then the end of the connection.

            Returns:
                The ASGI message.
            """
            if messages:
                return messages.pop()
            await (asyncio.Event() if broken_send else self.started).wait()
            return {"type": "http.disconnect"}

        async def send(_message: Any) -> None:
            """Take a part of the response.

            Args:
                _message: The ASGI message.

            Raises:
                OSError: When the connection is closed.
            """
            if broken_send and self.started.is_set():
                raise OSError("the connection is closed")

        path = "/optimizations/generalist-agent"
        token = f"Bearer {_session_token('alice@example.com')}"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4" if broken_send else "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("client", 1),
            "headers": [(b"content-type", b"application/json"), (b"authorization", token.encode())],
        }
        await self.app(scope, receive, send)

    async def delete(self, how: str, *, name: str = "alice@example.com") -> httpx.Response:
        """Delete the chat on one of the delete paths.

        Args:
            how: "single", "bulk" or "account".
            name: The signed-in user.

        Returns:
            The response.
        """
        if how == "single":
            return await self.request("DELETE", f"/agent/conversations/{self.conversation_id}", name=name)
        if how == "bulk":
            ids = {"ids": [self.conversation_id]}
            return await self.request("POST", "/agent/conversations/bulk-delete", name=name, json=ids)
        return await self.request("POST", "/account/delete", name=name)

    def delete_now(self) -> None:
        """Delete the chat from another thread, also while this one is the server's event loop."""
        done: list[httpx.Response] = []
        thread = threading.Thread(target=lambda: done.append(asyncio.run(self.delete("single"))))
        thread.start()
        thread.join(10)
        assert done[0].is_success

    def delete_in_another_process(self) -> None:
        """Delete the chat's rows only, so this process does not hear of it."""
        with Session(self.engine) as session:
            session.execute(delete(AgentMessageModel))
            session.execute(delete(AgentConversationModel))
            session.commit()

    def stored(self) -> tuple[int, list[str]]:
        """Read what the database keeps.

        Returns:
            The number of chats, and the text of every message, oldest first.
        """
        with Session(self.engine) as session:
            rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return session.query(AgentConversationModel).count(), [str(row.content) for row in rows]


@pytest.fixture
async def running_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[_RunningChat]:
    """Serve the chat, history and account routes, with one stored chat of a funded user.

    Args:
        monkeypatch: Fakes the agent and records the charges.
        tmp_path: Holds the database.

    Yields:
        The chat.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    # As PostgreSQL does, a chat's delete removes its messages.
    sa_event.listen(engine, "connect", lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for email in ("alice@example.com", "mallory@example.com"):
            session.add(UserModel(email=email, name=email, password_hash="x"))
        session.commit()
    _fund(engine)
    store = _StubStore(engine)
    app = FastAPI()
    app.state.job_store = store
    for create in (create_generalist_agent_router, create_agent_history_router, create_account_data_router):
        app.include_router(create(job_store=store))
    chat = _RunningChat(app, engine)
    monkeypatch.setattr(auth_mod.settings, "backend_auth_secret", SecretStr(_SECRET))
    monkeypatch.setattr(agent_mod, "run_generalist_agent", chat.turn)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    monkeypatch.setattr(helpers_mod, "_turn_stats", lambda *a: {"cents": 1, "input_tokens": 1, "output_tokens": 1})
    monkeypatch.setattr(
        helpers_mod, "meter_llm_run", lambda _engine, username, _lms, **_kwargs: chat.charged.append(username)
    )
    first = await chat.send("hi")
    chat.conversation_id = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    yield chat
    chat.gate.set()
    engine.dispose()


async def _finished(work: asyncio.Task[httpx.Response]) -> httpx.Response:
    """Wait a short time for a response that must end without the gate.

    Args:
        work: The request.

    Returns:
        The response.
    """
    return await asyncio.wait_for(work, 5)


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Read the logged errors, which raise the production log alarm.

    Args:
        caplog: The log records.

    Returns:
        The message of every ERROR record.
    """
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.fixture
def fake_summary(running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the summary call of ``/compact`` wait for the gate.

    Args:
        running_chat: The chat.
        monkeypatch: Fakes the call.
    """
    monkeypatch.setattr(agent_mod.compaction, "manual_cut", lambda *_args: 1)
    monkeypatch.setattr(
        agent_mod, "_compaction_events", lambda **kwargs: running_chat.paid("compact", kwargs["usage_sink"])
    )


@pytest.mark.parametrize("new_chat", [False, True])
@pytest.mark.parametrize("end", ["stop", "delete", "normal"])
async def test_every_end_of_a_turn_charges_once_and_logs_no_error(
    running_chat: _RunningChat, caplog: pytest.LogCaptureFixture, end: str, new_chat: bool
) -> None:
    """The turn's stages end before the response does, so nothing closes one that still runs (BG-k-1).

    Args:
        running_chat: The chat.
        caplog: Records the logs.
        end: What ends the turn.
        new_chat: Whether it is a chat's first turn, whose stream also carries the title.
    """
    chat = running_chat
    caplog.clear()
    known = chat.conversation_id
    if new_chat:
        chat.conversation_id = ""
    if end == "stop":
        await asyncio.wait_for(chat.send_until_client_leaves("slow", chat.conversation_id or None), 5)
    else:
        turn = asyncio.create_task(chat.send("slow"))
        await asyncio.wait_for(chat.started.wait(), 5)
        if end == "delete":
            with Session(chat.engine) as session:
                ids = [row.id for row in session.query(AgentConversationModel).all()]
            chat.conversation_id = next(i for i in ids if i != known) if new_chat else known
            assert (await chat.delete("single")).is_success
        else:
            chat.gate.set()
        await _finished(turn)
    # Read at once: a charge that comes after the response can be lost in a server shutdown.
    assert chat.charged == ["alice@example.com"]
    await asyncio.sleep(0.1)
    assert chat.charged == ["alice@example.com"]
    assert _errors(caplog) == []


@pytest.mark.parametrize("kind", TURN_KINDS)
@pytest.mark.parametrize("end", ["normal", "error", "stop", "delete", "disconnect"])
async def test_no_end_of_a_real_turn_leaves_a_lost_task(
    running_chat: _RunningChat,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    end: str,
) -> None:
    """Every task of a first turn is awaited, cancelled or read, whatever ends the turn (BG-l).

    Args:
        running_chat: The chat's server.
        monkeypatch: Fakes the model side of the turn.
        tmp_path: Holds the fake's files.
        caplog: Records the logs.
        kind: Whose model runs the turn.
        end: What ends the turn.
    """
    chat = running_chat
    known = chat.conversation_id
    chat.conversation_id = ""
    run, finish = install_waiting_turn(monkeypatch, tmp_path, kind, chat.started.set, talks=end == "disconnect")
    monkeypatch.setattr(agent_mod, "run_generalist_agent", run)
    async with quiet_background(caplog) as expected:
        if end in ("stop", "disconnect"):
            with contextlib.suppress(ClientDisconnect):
                await asyncio.wait_for(chat.send_until_client_leaves("slow", None, broken_send=end == "disconnect"), 10)
        else:
            sent = asyncio.create_task(chat.send("slow"))
            await asyncio.wait_for(chat.started.wait(), 10)
            if end == "delete":
                with Session(chat.engine) as session:
                    ids = [row.id for row in session.query(AgentConversationModel).all()]
                chat.conversation_id = next(i for i in ids if i != known)
                assert (await chat.delete("single")).is_success
            else:
                finish(end)
            text = (await asyncio.wait_for(sent, 10)).text
            assert ("event: done" in text) == (end == "normal")
            assert (TURN_ERROR in text) == (end == "error")
        assert chat.started.is_set()
        if end == "error" and kind != "cli":
            # The one real failure gives one ERROR. A CLI's own error is for the user only.
            expected.append("generalist agent failed")


# What a page gets when another page deletes the chat that it shows. The web app's test of that page reads the same file.
_DELETED_CHAT_STREAM = Path(__file__).with_name("deleted_chat_stream.sse").read_text(encoding="utf-8")


async def test_a_page_whose_chat_is_deleted_gets_an_end_that_says_so(running_chat: _RunningChat) -> None:
    """The stream ends with one error event, and the page can start no paid work in the chat after it (BG-w-1).

    Args:
        running_chat: The chat.
    """
    chat = running_chat

    async def with_subagent(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Start a subagent, then wait for the gate.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        call = {"id": "s1", "tool": "Task", "reason": "", "arguments": {}, "kind": "subagent"}
        yield {"event": "tool_start", "data": call}
        async for event in chat.paid("slow", kwargs["usage_sink"]):
            yield event

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agent_mod, "run_generalist_agent", with_subagent)
        turn = asyncio.create_task(chat.send("slow"))
        await asyncio.wait_for(chat.started.wait(), 5)
        assert (await chat.delete("single")).is_success
        text = (await _finished(turn)).text
    text = text.replace(chat.conversation_id, "c1")
    text = re.sub(r'"(updated_from|updated_at)": "[^"]+"', r'"\1": "2026-12-23T10:00:00+00:00"', text)
    assert text == _DELETED_CHAT_STREAM

    charged = list(chat.charged)
    for refused in (await chat.send("again"), await chat.compact()):
        assert (refused.status_code, refused.json()["detail"]) == (404, "agent.conversation.not_found")
    assert chat.charged == charged == ["alice@example.com"]
    assert chat.stored() == (0, [])


@pytest.mark.parametrize("how", ["single", "bulk", "account"])
async def test_every_delete_path_stops_the_running_turn_and_charges_it(running_chat: _RunningChat, how: str) -> None:
    """The turn ends without the client's help, its cost is charged once, and the chat does not come back (BG-j-1).

    Args:
        running_chat: The chat.
        how: The delete path.
    """
    chat = running_chat
    turn = asyncio.create_task(chat.send("slow"))
    await asyncio.wait_for(chat.started.wait(), 5)
    assert (await chat.delete(how)).is_success
    response = await _finished(turn)
    assert response.status_code == 200
    assert "partial" in response.text
    assert "re: slow" not in response.text
    assert chat.charged == ["alice@example.com"]
    assert chat.stored() == (0, [])


@pytest.mark.parametrize("route", ["turn", "compact"])
async def test_a_stream_that_breaks_on_the_server_ends_with_an_error(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """The page shows a failed turn and not a lost connection, also when the agent never started.

    Args:
        running_chat: The chat.
        monkeypatch: Breaks the step before the model runs.
        route: The route whose stream breaks.
    """
    chat = running_chat

    def broken(*_args: Any, **_kwargs: Any) -> None:
        """Fail as a bug in the history code does.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("an internal detail")

    monkeypatch.setattr(agent_mod, "history_for_agent", broken)
    text = (await (chat.send("slow") if route == "turn" else chat.compact())).text
    assert text.endswith("event: error\ndata: {}\n\n")
    assert text.count("event: error") == 1
    assert "event: done" not in text
    assert "an internal detail" not in text
    assert chat.ran == []


@pytest.mark.usefixtures("fake_summary")
async def test_a_delete_stops_a_running_compaction_and_charges_it(
    running_chat: _RunningChat, caplog: pytest.LogCaptureFixture
) -> None:
    """The summary call of ``/compact`` is paid work of the chat too (BG-j-1).

    Args:
        running_chat: The chat.
        caplog: Records the logs.
    """
    chat = running_chat
    compact = asyncio.create_task(chat.compact())
    await asyncio.wait_for(chat.started.wait(), 5)
    assert (await chat.delete("single")).is_success
    text = (await _finished(compact)).text
    assert '"done"' not in text
    assert text.endswith(_DELETED_CHAT_STREAM[_DELETED_CHAT_STREAM.index("event: error") :])
    assert chat.charged == ["alice@example.com"]
    assert chat.stored() == (0, [])
    assert _errors(caplog) == []


@pytest.mark.usefixtures("fake_summary")
async def test_a_compaction_of_a_chat_that_another_server_deleted_stops_at_the_next_heartbeat(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """``/compact`` writes no activity, so it looks for its chat itself (BG-k-2).

    Args:
        running_chat: The chat.
        monkeypatch: Makes the heartbeat fast.
        caplog: Records the logs.
    """
    chat = running_chat
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.05)
    compact = asyncio.create_task(chat.compact())
    await asyncio.wait_for(chat.started.wait(), 5)
    await asyncio.sleep(0.2)
    assert not compact.done()
    chat.delete_in_another_process()
    await _finished(compact)
    assert chat.charged == ["alice@example.com"]
    assert _errors(caplog) == []


@pytest.mark.usefixtures("fake_summary")
async def test_a_compaction_goes_on_when_one_look_for_its_chat_fails(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A short database failure neither stops the summary nor the later looks (BG-k-2).

    Args:
        running_chat: The chat.
        monkeypatch: Makes the heartbeat fast and its first look fail.
    """
    chat = running_chat
    looks: list[str] = []
    look = agent_mod._stop_if_deleted

    def fail_once(job_store: Any, conversation_id: str) -> bool:
        """Fail the first look.

        Args:
            job_store: The store.
            conversation_id: The chat.

        Returns:
            Whether the chat is gone.

        Raises:
            RuntimeError: On the first look.
        """
        looks.append(conversation_id)
        if len(looks) == 1:
            raise RuntimeError("the database is down")
        return look(job_store, conversation_id)

    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.05)
    monkeypatch.setattr(agent_mod, "_stop_if_deleted", fail_once)
    compact = asyncio.create_task(chat.compact())
    await asyncio.wait_for(chat.started.wait(), 5)
    await asyncio.sleep(0.2)
    assert not compact.done()
    chat.delete_in_another_process()
    await _finished(compact)
    assert len(looks) > 1


@pytest.mark.usefixtures("fake_summary")
async def test_a_compaction_that_ends_looks_for_its_chat_no_more(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The looks end with the summary, which is charged once (BG-k-2).

    Args:
        running_chat: The chat.
        monkeypatch: Makes the heartbeat fast and counts the looks.
        caplog: Records the logs.
    """
    chat = running_chat
    chat.gate.set()
    looks: list[str] = []
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    monkeypatch.setattr(agent_mod, "_stop_if_deleted", lambda _store, chat_id: looks.append(chat_id))
    assert "event: done" in (await _finished(asyncio.create_task(chat.compact()))).text
    # A look that already runs in its thread can still end.
    await asyncio.sleep(0.05)
    seen = len(looks)
    await asyncio.sleep(0.2)
    assert len(looks) == seen
    assert chat.charged == ["alice@example.com"]
    assert _errors(caplog) == []


@pytest.mark.usefixtures("fake_summary")
async def test_a_compaction_of_a_deleted_chat_is_a_404_and_free(running_chat: _RunningChat) -> None:
    """A turn refuses a chat that is not stored, and so does ``/compact`` (BG-k-2).

    Args:
        running_chat: The chat.
    """
    chat = running_chat
    chat.delete_in_another_process()
    response = await _finished(asyncio.create_task(chat.compact()))
    assert response.status_code == 404
    assert chat.ran == []
    assert chat.charged == []


@pytest.mark.usefixtures("fake_summary")
async def test_a_chat_deleted_during_the_setup_of_its_compaction_makes_no_paid_call(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete finds no running work yet, so the work itself reads the delete's mark (BG-k-3).

    Args:
        running_chat: The chat.
        monkeypatch: Deletes the chat between the route's checks and its stream.
    """
    chat = running_chat
    turn_limits = agent_mod._turn_limits

    def delete_then_limits(*args: Any) -> Any:
        """Delete the chat, then read the limits.

        Args:
            *args: The limits' arguments.

        Returns:
            The limits.
        """
        chat.delete_now()
        return turn_limits(*args)

    monkeypatch.setattr(agent_mod, "_turn_limits", delete_then_limits)
    await _finished(asyncio.create_task(chat.compact()))
    assert chat.ran == []
    assert chat.charged == []


async def test_a_chat_deleted_during_the_turns_setup_runs_no_agent(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete finds no running turn yet, so the turn itself must not start (BG-j-1).

    Args:
        running_chat: The chat.
        monkeypatch: Deletes the chat right after the turn stores its message.
    """
    chat = running_chat
    command_tools = agent_mod.chat_command_tools

    def delete_then_tools(*args: Any, **options: Any) -> Any:
        """Delete the chat, then make the turn's command tools.

        Args:
            *args: The tools' arguments.
            **options: The tools' options.

        Returns:
            The runner and its tools.
        """
        chat.delete_now()
        return command_tools(*args, **options)

    monkeypatch.setattr(agent_mod, "chat_command_tools", delete_then_tools)
    await _finished(asyncio.create_task(chat.send("slow")))
    assert chat.ran == []
    assert chat.stored() == (0, [])


async def test_a_chat_deleted_while_its_reply_is_saved_does_not_come_back(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save starts before the delete and reaches the database after it (BG-j-1).

    Args:
        running_chat: The chat.
        monkeypatch: Deletes the chat between the two.
    """
    chat = running_chat
    chat.gate.set()
    persist = agent_mod._persist_assistant_turn

    def delete_then_persist(*args: Any, **kwargs: Any) -> Any:
        """Delete the chat, then store the reply.

        Args:
            *args: The reply's arguments.
            **kwargs: The reply's options.

        Returns:
            The reply's id.
        """
        chat.delete_now()
        return persist(*args, **kwargs)

    monkeypatch.setattr(agent_mod, "_persist_assistant_turn", delete_then_persist)
    await _finished(asyncio.create_task(chat.send("slow")))
    assert chat.charged == ["alice@example.com"]
    assert chat.stored() == (0, [])


async def test_a_chat_that_another_server_deleted_stops_at_the_next_heartbeat(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete ran in a process that does not know this turn, so the turn's own heartbeat finds it (BG-j-1).

    Args:
        running_chat: The chat.
        monkeypatch: Makes the heartbeat fast.
    """
    chat = running_chat
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.05)
    turn = asyncio.create_task(chat.send("slow"))
    await asyncio.wait_for(chat.started.wait(), 5)
    chat.delete_in_another_process()
    await _finished(turn)
    assert chat.charged == ["alice@example.com"]
    assert chat.stored() == (0, [])


@pytest.mark.parametrize("how", ["single", "bulk", "account"])
async def test_a_delete_by_another_user_does_not_stop_the_turn(running_chat: _RunningChat, how: str) -> None:
    """A user can name another user's chat, or delete their own account, and that chat works on.

    Args:
        running_chat: The chat.
        how: The delete path.
    """
    chat = running_chat
    turn = asyncio.create_task(chat.send("slow"))
    await asyncio.wait_for(chat.started.wait(), 5)
    await chat.delete(how, name="mallory@example.com")
    await asyncio.sleep(0.1)
    assert not turn.done()
    chat.gate.set()
    assert "re: slow" in (await _finished(turn)).text
    assert chat.stored() == (1, ["hi", "re: hi", "slow", "re: slow"])


@pytest.mark.parametrize("how", ["single", "bulk"])
async def test_a_delete_that_fails_leaves_the_turn_and_the_chat_working(
    running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The database refuses the commit, so nothing stops and the next message runs too.

    Args:
        running_chat: The chat.
        monkeypatch: Breaks the delete's commit.
        how: The delete path.
    """

    class Broken(Session):
        """A session whose commit fails."""

        def commit(self) -> None:
            """Fail.

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("the database is down")

    chat = running_chat
    turn = asyncio.create_task(chat.send("slow"))
    await asyncio.wait_for(chat.started.wait(), 5)
    with monkeypatch.context() as patched:
        patched.setattr(history_mod, "Session", Broken)
        assert (await chat.delete(how)).status_code == 500
    await asyncio.sleep(0.1)
    assert not turn.done()
    chat.gate.set()
    assert "re: slow" in (await _finished(turn)).text
    assert "re: next" in (await chat.send("next")).text
    assert chat.stored() == (1, ["hi", "re: hi", "slow", "re: slow", "next", "re: next"])


async def test_a_wait_for_memory_is_stored_and_sent_while_the_turn_runs(wrapper_engine: Engine) -> None:
    """A reload in the middle of the turn shows the wait, and the start or the end of the subagent clears it."""
    starts, ends = "a" * 12, "b" * 12

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Two subagents wait; one starts and one ends in the line."""
        for call_id in (starts, ends):
            yield _helper_start(call_id)
            yield {"event": "subagent_waiting", "data": {"id": call_id, "waiting": True}}
        yield {"event": "message_patch", "data": {"chunk": "1"}}
        yield {"event": "subagent_waiting", "data": {"id": starts, "waiting": False}}
        yield {"event": "tool_end", "data": {"id": ends, "tool": "subagent", "status": "stopped", "result": "x"}}
        yield {"event": "message_patch", "data": {"chunk": "2"}}
        yield {"event": "done", "data": {"assistant_message": "12", "model": "m"}}

    wrapped, user_id = await _helper_turn(wrapper_engine, turn())
    sent, during = [], []
    async for event in wrapped:
        if event["event"] == "subagent_waiting":
            sent.append((event["data"]["id"], event["data"]["waiting"]))
        if event["event"] == "message_patch":
            during.append([call["payload"].get("waiting") for call in _user_meta(wrapper_engine, user_id)["helpers"]])
    assert sent == [(starts, True), (ends, True), (starts, False)]
    assert during[0] == [True, True]
    assert during[1][0] is None
    calls = _assistant_rows(wrapper_engine)[0].tool_calls or []
    assert ["waiting" in call["payload"] for call in calls] == [False, False]
