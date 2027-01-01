"""Tests for the agent-history conversation router's bulk-delete route.

Mounts the conversation router on an in-memory SQLite store (the sibling
routers' pattern: a ``RemoteDBJobStore`` subclass that skips the pgvector
bootstrap so ``Base.metadata.create_all`` stands up the conversation tables).
Covers the per-id outcomes of ``POST /agent/conversations/bulk-delete``: owned
rows delete, duplicates collapse, unknown and other-users' ids are skipped, and
an empty request is a no-op. Also covers ``POST /agent/conversations/{id}/fork``
and the chat's repository or local folder binding (``workspace``), which the
agent turn reads and the agent's ``set_environment`` tool changes, the
chat pane's saved tabs (``pane_tabs``), and the read of a chat in pages.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...config import app_env, settings
from ...constants import WAKE_MARK
from ...local import cli_accounts
from ...local.paired_access import PAIRED_HEADER, SCOPES_HEADER, PairedAccessMiddleware, gate
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...service_gateway.agents import attachment_sandbox, chat_stop, cli_turn, command_groups, host_shell
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import CLI_FORK_FILE, CLI_SESSION_FILE
from ...service_gateway.agents.generalist import WizardState, cli_scratch_folder
from ...service_gateway.agents.local_command_runner import SessionTable
from ...service_gateway.agents.scratch_tools import scratch_tools
from ...service_gateway.embedding_pipeline.conversations import _load_conversation_text
from ...storage.models import (
    AgentCodeCallModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentMessageModel,
    Base,
    ChatForkModel,
    ChatMediaModel,
    ChatShareGrantModel,
    ChatWorkspaceModel,
    SetupDraftModel,
)
from ...storage.remote import RemoteDBJobStore
from ...storage.scratch_files import ScratchFiles
from ...storage.tests.test_remote_jobstore_postgres import migrate_test_db
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import agent_history
from ..routers.agent_history import (
    _WHITESPACE,
    ConversationWorkspace,
    ExtraRepository,
    _fetch_previews,
    _fork_metadata,
    conversation_detail,
    create_agent_history_router,
    ends_on_question,
    row_workspace,
)
from ..routers.generalist_agent import (
    _change_chat_environment,
    _chat_environment,
    _end_turn_mark,
    _ensure_conversation,
    _persist_assistant_turn,
    _persist_user_turn,
    _plain_chat_state,
    _ReplyPart,
)
from ..routers.late_subagents import _BEAT_KEY, AUTHOR_KEY, author_mark

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())


def _foreign_keys_on(dbapi_connection: object, _record: object) -> None:
    """Turn on SQLite foreign keys, so a chat delete cascades as in Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record (unused).
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")  # type: ignore[attr-defined]


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store for agent-history tests (no pgvector)."""

    def __init__(self, engine: Engine | None = None) -> None:
        """Build an in-memory SQLite engine and create the ORM tables.

        Args:
            engine: A database that already has the tables, used instead.
        """
        if engine is not None:
            self._engine = engine
            self._session_factory = sessionmaker(bind=engine)
            return
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        event.listen(self._engine, "connect", _foreign_keys_on)
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def _client(user: AuthenticatedUser, engine: Engine | None = None) -> tuple[TestClient, _MemStore]:
    """Mount the agent-history router on a fresh store, authed as ``user``.

    Args:
        user: Identity the auth dependency resolves to for every request.
        engine: A database that already has the tables; None makes a new one in memory.

    Returns:
        A ``(client, store)`` pair sharing one in-memory store.
    """
    store = _MemStore(engine)
    app = FastAPI()
    app.include_router(create_agent_history_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: user

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    return TestClient(app), store


def _seed(store: _MemStore, *conversations: tuple[str, str]) -> None:
    """Insert ``(id, username)`` conversation rows directly into the store.

    Args:
        store: The in-memory store to seed.
        conversations: ``(id, username)`` pairs to insert.
    """
    with store._session_factory() as session:
        session.add_all(AgentConversationModel(id=cid, username=username, title=cid) for cid, username in conversations)
        session.commit()


def _ids(store: _MemStore) -> set[str]:
    """Return the set of conversation ids currently in the store.

    Args:
        store: The store to read.

    Returns:
        Every ``AgentConversationModel.id`` present.
    """
    with store._session_factory() as session:
        return {row.id for row in session.query(AgentConversationModel)}


def test_bulk_delete_removes_owned_conversations() -> None:
    """Bulk-delete clears every owned id and leaves none of them behind."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))

    resp = client.post("/agent/conversations/bulk-delete", json={"ids": ["c-1", "c-2"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert sorted(body["deleted"]) == ["c-1", "c-2"]
    assert body["skipped"] == []
    assert _ids(store) == set()


def test_bulk_delete_dedupes_and_skips_unknown() -> None:
    """Duplicate ids collapse to one delete; an unknown id is skipped, not fatal."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    resp = client.post(
        "/agent/conversations/bulk-delete",
        json={"ids": ["c-1", "c-1", "ghost"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted"] == ["c-1"]
    assert body["skipped"] == [{"id": "ghost", "reason": "not_found"}]


def test_bulk_delete_skips_other_users_conversations() -> None:
    """A caller cannot bulk-delete another user's conversation — it is skipped."""
    client, store = _client(_ALICE)
    _seed(store, ("bob-1", "bob"))

    resp = client.post("/agent/conversations/bulk-delete", json={"ids": ["bob-1"]})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": [], "skipped": [{"id": "bob-1", "reason": "not_found"}]}
    assert _ids(store) == {"bob-1"}


def test_bulk_delete_empty_is_noop() -> None:
    """An empty id list deletes nothing and returns empty result lists."""
    client, _ = _client(_ALICE)
    resp = client.post("/agent/conversations/bulk-delete", json={"ids": []})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": [], "skipped": []}


def _seed_turns(store: _MemStore, conversation_id: str, turns: list[tuple[str, str]]) -> None:
    """Insert ordered ``(role, content)`` turns into one conversation.

    Args:
        store: The in-memory store to seed.
        conversation_id: The conversation that gets the turns.
        turns: ``(role, content)`` pairs, oldest first.
    """
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with store._session_factory() as session:
        session.add_all(
            AgentMessageModel(
                conversation_id=conversation_id,
                role=role,
                content=content,
                router_metadata={
                    "stats": {"cents": index},
                    "side_cents": 2,
                    "served_model": "m",
                    "compaction": {"summary": "s", "cents": 3},
                },
                wizard_state_before={"step": index},
                created_at=start + timedelta(seconds=index),
            )
            for index, (role, content) in enumerate(turns)
        )
        session.commit()


def test_reload_marks_a_message_sent_into_a_running_turn() -> None:
    """The to-do list view needs the mark: such a message starts no turn."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [("user", None), ("user", {"steer": True}), ("assistant", {"stats": {"cents": 1}})]
    with store._session_factory() as session:
        session.add_all(
            AgentMessageModel(
                conversation_id="c-1",
                role=role,
                content="text",
                router_metadata=meta,
                created_at=start + timedelta(seconds=index),
            )
            for index, (role, meta) in enumerate(rows)
        )
        session.commit()

    messages = client.get("/agent/conversations/c-1").json()["messages"]
    assert [m["steer"] for m in messages] == [None, True, None]


def test_reload_names_only_the_tools_that_the_chat_text_mentions() -> None:
    """A shared chat must not list the owner's other connectors, so an unnamed tool stays out."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add(
            AgentMessageModel(
                conversation_id="c-1",
                role="assistant",
                content="I used `share_plan`.\nfetch_page was next.",
                allowed_tools=["share_plan", "read_file"],
                router_metadata={
                    "thinking": [{"text": "resolve-library-id fits"}],
                    "cli_tools": ["mcp__web__fetch_page", "mcp__ctx__resolve-library-id", "mcp__private__payroll"],
                    "tools_user": "alice",
                },
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        session.commit()

    assert client.get("/agent/conversations/c-1").json()["tool_names"] == [
        "mcp__ctx__resolve-library-id",
        "mcp__web__fetch_page",
        "share_plan",
    ]


def test_fork_keeps_the_names_of_the_tools_that_its_text_mentions() -> None:
    """A fork shows the tool names that the source chat shows, also for a tool that no call used."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add(
            AgentMessageModel(
                conversation_id="c-1",
                role="assistant",
                content="Use `share_plan` or `fetch_page`.",
                allowed_tools=["share_plan", "read_file"],
                router_metadata={"cli_tools": ["mcp__web__fetch_page"], "tools_user": "alice"},
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        session.commit()

    fork = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).json()
    names = client.get(f"/agent/conversations/{fork['id']}").json()["tool_names"]
    assert names == ["mcp__web__fetch_page", "share_plan"]


def test_reload_sends_the_stored_calls_of_a_chat_with_no_tool_list() -> None:
    """An old CLI chat has no stored tool list, so the client reads its tools from the calls."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add(
            AgentMessageModel(
                conversation_id="c-1",
                role="assistant",
                content="`fetch_page` worked.",
                tool_calls=[{"id": "t-1", "tool": "mcp__web__fetch_page", "status": "done"}],
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        session.commit()

    detail = client.get("/agent/conversations/c-1").json()
    assert detail["tool_names"] == []
    assert [call["tool"] for call in detail["messages"][0]["tool_calls"]] == ["mcp__web__fetch_page"]


def test_reload_returns_the_media_of_a_user_turn() -> None:
    """A user turn's stored files come back on reload; a turn with none has no media."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    media = [{"id": "m-1", "name": "shot.png", "kind": "image"}]
    with store._session_factory() as session:
        session.add_all(
            [
                AgentMessageModel(
                    conversation_id="c-1",
                    role="user",
                    content="look",
                    router_metadata={"media": media},
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
                AgentMessageModel(
                    conversation_id="c-1",
                    role="assistant",
                    content="ok",
                    created_at=datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
                ),
            ]
        )
        session.commit()

    resp = client.get("/agent/conversations/c-1")

    assert resp.status_code == 200, resp.text
    assert [m["media"] for m in resp.json()["messages"]] == [media, None]


def test_opening_a_chat_restores_the_changes_of_a_lost_script() -> None:
    """A stopped worker leaves its records; the chat shows them after the turn is over, and never the full list."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first")])
    with store._session_factory() as session:
        session.add_all(
            AgentCodeCallModel(
                conversation_id="c-1",
                run_id="code-1",
                seq=seq,
                title="Write files",
                tool="write_workspace_file",
                arguments={"path": f"{seq}.txt"},
                status="ok",
                created_at=datetime.now(UTC),
            )
            for seq in range(150)
        )
        chat = session.query(AgentConversationModel).filter_by(id="c-1")
        chat.update({"activity": "working", "activity_at": datetime.now(UTC)})
        session.commit()

    assert len(client.get("/agent/conversations/c-1").json()["messages"]) == 1
    with store._session_factory() as session:
        session.query(AgentConversationModel).filter_by(id="c-1").update({"activity": None})
        session.commit()
    for _ in range(2):
        messages = client.get("/agent/conversations/c-1").json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        script, *rows = messages[1]["tool_calls"]
        assert script["payload"]["outcome"] == {"state": "stopped", "more": {"changes": 50}}
        assert len(rows) == 100
    with store._session_factory() as session:
        stored = session.query(AgentMessageModel).filter_by(role="assistant").one()
        assert len((stored.tool_calls or [])[0]["payload"]["outcome"]["record"]) == 150


def test_reload_and_fork_return_the_model_tags_of_a_user_turn() -> None:
    """The models a user tagged come back on reload, and a fork of the chat keeps them."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "ask GPT"), ("assistant", "ok")])
    tags = [{"value": "codex-cli/gpt", "label": "GPT"}]
    with store._session_factory() as session:
        row = session.query(AgentMessageModel).filter_by(conversation_id="c-1", role="user").one()
        row.router_metadata = {"model_tags": tags}
        session.commit()

    messages = client.get("/agent/conversations/c-1").json()["messages"]

    assert [message["model_tags"] for message in messages] == [tags, None]
    assert _fork_metadata({"model_tags": tags}, {}) == {"model_tags": tags}


def test_reload_and_fork_return_the_places_that_the_user_did_not_write() -> None:
    """A quoted question stays the model's text after a reload and in a fork, so no name in it starts to work."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "> $deploy?\nYes"), ("assistant", "ok")])
    with store._session_factory() as session:
        row = session.query(AgentMessageModel).filter_by(conversation_id="c-1", role="user").one()
        row.router_metadata = {"model_parts": [[2, 10]]}
        session.commit()

    messages = client.get("/agent/conversations/c-1").json()["messages"]

    assert [message["model_parts"] for message in messages] == [[[2, 10]], None]
    assert _fork_metadata({"model_parts": [[2, 10]]}, {}) == {"model_parts": [[2, 10]]}


def test_a_subagent_of_a_turn_that_skynet_did_not_finish_shows_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a crash the chat shows the subagent as ended and lost, but not while the turn may still run."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "ask GPT"), ("user", "and now?"), ("assistant", "ok"), ("user", "again")])
    call = {"id": "a" * 12, "tool": "subagent", "status": "running", "payload": {"arguments": {"task": "look"}}}
    with store._session_factory() as session:
        for row in session.query(AgentMessageModel).filter(AgentMessageModel.content.in_(["ask GPT", "again"])):
            row.router_metadata = {"helpers": [call]}
        session.commit()

    def read() -> list[tuple[str, str, list[str]]]:
        """Read the chat's rows: role, text and the states of the calls."""
        messages = client.get("/agent/conversations/c-1").json()["messages"]
        return [(m["role"], m["content"], [c["status"] for c in m["tool_calls"] or []]) for m in messages]

    first = [("user", "ask GPT", []), ("assistant", "", ["error"]), ("user", "and now?", []), ("assistant", "ok", [])]
    assert read() == [*first, ("user", "again", []), ("assistant", "", ["error"])]
    monkeypatch.setattr(agent_history, "turn_may_run", lambda _row: True)
    assert read() == [*first, ("user", "again", [])]
    assert _fork_metadata({"helpers": [call]}, {}) == {}


def test_the_start_of_the_sandbox_shows_on_its_turn_and_no_fork_takes_it() -> None:
    """The owner reads the saved start steps again after a reload; a fork has its own sandbox."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "go")])
    steps = [{"id": "setup", "state": "failed", "problem": "no such package"}]
    with store._session_factory() as session:
        session.query(AgentMessageModel).one().router_metadata = {"start_steps": steps}
        session.commit()

    messages = client.get("/agent/conversations/c-1").json()["messages"]

    assert [message["start_steps"] for message in messages] == [steps]
    assert _fork_metadata({"start_steps": steps}, {}) == {}


def test_fork_saves_a_copy_that_loads_again() -> None:
    """A fork saves the turns before the chosen user turn in a new owned chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(
        store,
        "c-1",
        [("user", "first"), ("assistant", "one"), ("user", "second"), ("assistant", "two")],
    )
    with store._session_factory() as session:
        session.add(AgentCodeStateModel(conversation_id="c-1", name="", key="k", data=b"x"))
        session.commit()

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})
    assert resp.status_code == 200, resp.text
    forked = resp.json()
    assert forked["id"] != "c-1"
    with store._session_factory() as session:
        # The variables of the chat's scripts stay with the source.
        assert [row.conversation_id for row in session.query(AgentCodeStateModel)] == ["c-1"]
    assert forked["title"] == "c-1 fork"
    assert forked["pinned"] is False
    assert forked["preview"] == "first"

    detail = client.get(f"/agent/conversations/{forked['id']}")
    assert detail.status_code == 200, detail.text
    messages = detail.json()["messages"]
    assert [(m["role"], m["content"]) for m in messages] == [("user", "first"), ("assistant", "one")]
    with store._session_factory() as session:
        copies = session.query(AgentMessageModel).filter_by(conversation_id=forked["id"]).all()
        assert all(m.wizard_state_before is None for m in copies)
        # The source chat paid for these turns; the fork keeps the summary but no cost.
        assert [m.router_metadata for m in copies] == [
            {"served_model": "m", "compaction": {"summary": "s", "cents": None}}
        ] * 2
    assert len(client.get("/agent/conversations/c-1").json()["messages"]) == 4


@pytest.mark.parametrize(
    ("name", "kind", "mime"),
    [("m-2.png", "image", "image/png"), ("m-2.pdf", "document", "application/pdf")],
)
def test_fork_keeps_its_media_after_the_source_chat_is_deleted(name: str, kind: str, mime: str) -> None:
    """A fork holds its own copies of the files, documents too, so deleting the source keeps them.

    Two files make the fork write a copy before it reads the next file.
    """
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add_all(
            [
                *(
                    ChatMediaModel(
                        id=media_id,
                        username="alice",
                        filename=filename,
                        kind=media_kind,
                        mime_type=media_mime,
                        byte_size=3,
                        data=data,
                        conversation_id="c-1",
                    )
                    for media_id, filename, media_kind, media_mime, data in (
                        ("m-1", "m-1.png", "image", "image/png", b"abc"),
                        ("m-2", name, kind, mime, b"def"),
                    )
                ),
                AgentMessageModel(
                    conversation_id="c-1",
                    role="user",
                    content="look",
                    router_metadata={
                        "media": [
                            {"id": "m-1", "name": "m-1.png", "kind": "image"},
                            {"id": "m-2", "name": name, "kind": kind},
                        ]
                    },
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        session.commit()

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})
    assert resp.status_code == 200, resp.text
    fork = resp.json()
    assert client.delete("/agent/conversations/c-1").status_code < 300

    media = client.get(f"/agent/conversations/{fork['id']}").json()["messages"][0]["media"]
    assert [(m["name"], m["kind"]) for m in media] == [("m-1.png", "image"), (name, kind)]
    with store._session_factory() as session:
        assert session.get(ChatMediaModel, "m-1") is None
        copies = [session.get(ChatMediaModel, m["id"]) for m in media]
        assert [(c.conversation_id, c.data) for c in copies] == [(fork["id"], b"abc"), (fork["id"], b"def")]


def test_fork_refuses_file_copies_over_the_storage_quota() -> None:
    """A fork whose file copies would go over the quota gets the upload's 409 and saves nothing."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add_all(
            [
                ChatMediaModel(
                    id="m-1",
                    username="alice",
                    filename="shot.png",
                    kind="image",
                    mime_type="image/png",
                    byte_size=3,
                    data=b"abc",
                    conversation_id="c-1",
                ),
                AgentMessageModel(
                    conversation_id="c-1",
                    role="user",
                    content="look",
                    router_metadata={"media": [{"id": "m-1", "name": "shot.png", "kind": "image"}]},
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        session.commit()
    store.get_effective_user_storage_quota = lambda username, connection=None: 0  # type: ignore[method-assign]

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "user.storage.quota_exceeded"
    assert _ids(store) == {"c-1"}
    with store._session_factory() as session:
        assert [row.id for row in session.query(ChatMediaModel)] == ["m-1"]


def test_a_fork_shows_its_source() -> None:
    """The list and the chat name the source, with its new title after a rename and its old one after a delete."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one"), ("user", "second")])
    fork = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).json()
    assert fork["forked_from"] == {"id": "c-1", "title": "c-1", "user_turns": 1}

    def shown() -> dict[str, Any]:
        """Read the fork's source from both routes.

        Returns:
            The source.
        """
        rows = _listed(client)
        assert all(row["forked_from"] is None for chat, row in rows.items() if chat != fork["id"])
        source = client.get(f"/agent/conversations/{fork['id']}").json()["forked_from"]
        assert rows[fork["id"]]["forked_from"] == source
        return source

    assert shown() == fork["forked_from"]
    assert client.get("/agent/conversations/c-1").json()["forked_from"] is None
    _set_row(store, "c-1", title="Renamed")
    assert shown() == {"id": "c-1", "title": "Renamed", "user_turns": 1}
    assert client.delete("/agent/conversations/c-1").status_code < 300
    assert shown() == {"id": None, "title": "c-1", "user_turns": 1}


def test_a_fork_works_before_its_migration_ran() -> None:
    """With no ``chat_forks`` table the fork and both reads work, only without the source."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one")])
    Base.metadata.drop_all(store.engine, tables=[Base.metadata.tables[ChatForkModel.__tablename__]])

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})

    assert resp.status_code == 200, resp.text
    detail = client.get(f"/agent/conversations/{resp.json()['id']}").json()
    assert (len(detail["messages"]), detail["forked_from"]) == (2, None)
    assert _listed(client)[resp.json()["id"]]["forked_from"] is None


def test_a_fork_cannot_take_the_turn_that_still_runs() -> None:
    """The turns before the running one can fork; the running one has no full reply yet."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one"), ("user", "second")])
    _tag(store, "c-1", {"second": {agent_history.TURN_RUNS_KEY: True}})
    _set_row(store, "c-1", activity="working", activity_at=datetime.now(UTC))

    refused = client.post("/agent/conversations/c-1/fork", json={"user_turns": 2})
    assert (refused.status_code, refused.json()["code"]) == (409, "agent.conversation.fork_running")
    assert len(_ids(store)) == 1
    assert client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).status_code == 200


def test_fork_past_the_last_user_turn_copies_every_turn() -> None:
    """A user-turn count past the end copies the whole chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "only"), ("assistant", "reply")])

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 5})
    assert resp.status_code == 200, resp.text
    detail = client.get(f"/agent/conversations/{resp.json()['id']}").json()
    assert [m["content"] for m in detail["messages"]] == ["only", "reply"]


def test_fork_keeps_the_question_of_its_last_reply() -> None:
    """A fork waits on a question only when its last copied reply asks one."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "ask"), ("user", "Yes"), ("assistant", "done")])
    options = [{"label": "Yes"}, {"label": "No"}]
    calls = [{"id": "q1", "tool": "ask_user", "status": "done", "payload": {"result": {"options": options}}}]
    with store._session_factory() as session:
        session.execute(
            update(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == "c-1", AgentMessageModel.content == "ask")
            .values(tool_calls=calls)
        )
        session.commit()

    asking = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})
    whole = client.post("/agent/conversations/c-1/fork", json={"user_turns": 5})
    assert (asking.json()["activity"], whole.json()["activity"]) == ("waiting", "idle")


def _ask(result: object) -> list[dict[str, object]]:
    """Build one finished ``ask_user`` call with this result.

    Args:
        result: The stored tool result.

    Returns:
        The message's tool calls.
    """
    return [{"id": "q1", "tool": "ask_user", "status": "done", "payload": {"result": result}}]


@pytest.mark.parametrize(
    ("result", "waits"),
    [
        ({"question": "Which?", "options": [{"label": "Yes"}, {"label": "No"}]}, True),
        ({"question": "Which?", "options": [{"label": "Yes"}, {"label": " "}]}, False),
        (
            {
                "questions": [
                    {"question": "A?", "header": "A", "options": [{"label": "x"}], "multiSelect": False},
                    {"question": "B?", "header": "B", "options": [{"label": "y"}, {"label": "z"}], "multiSelect": True},
                ]
            },
            True,
        ),
        ({"questions": [{"question": "A?", "header": "A", "options": [{"label": "x"}]}]}, False),
        ({"questions": []}, False),
        ("Not shown: send 1-8 questions.", False),
    ],
)
def test_ends_on_question_reads_both_result_shapes(result: object, waits: bool) -> None:
    """A chat waits on the one-question shape stored before SKY-1198 and on the questions list."""
    assert ends_on_question("assistant", _ask(result)) is waits
    assert ends_on_question("user", _ask(result)) is False


def test_fork_checks_the_owner() -> None:
    """A fork of another user's chat is 403, and of an unknown chat is 404."""
    client, store = _client(_ALICE)
    _seed(store, ("c-bob", "bob"))

    assert client.post("/agent/conversations/c-bob/fork", json={"user_turns": 0}).status_code == 403
    assert client.post("/agent/conversations/nope/fork", json={"user_turns": 0}).status_code == 404
    assert _ids(store) == {"c-bob"}


def _tag(store: _MemStore, conversation_id: str, metas: dict[str, dict[str, Any]]) -> None:
    """Add keys to the metadata of the turns with the given texts.

    Args:
        store: The in-memory store.
        conversation_id: The conversation that holds the turns.
        metas: The keys to add, by turn text.
    """
    with store._session_factory() as session:
        for m in session.query(AgentMessageModel).filter(AgentMessageModel.conversation_id == conversation_id):
            if m.content in metas:
                m.router_metadata = {**(m.router_metadata or {}), **metas[m.content]}
        session.commit()


def _cli(turns: int, session: str = "k") -> dict[str, Any]:
    """Build the session turn index that a CLI turn saves on its user row.

    Args:
        turns: The session's completed turns after the turn.
        session: The count's key.

    Returns:
        The metadata keys.
    """
    return {"cli_session": {"session": session, "turns": turns}}


def _source_session(state: dict[str, Any]) -> Path:
    """Write the source chat's CLI session file.

    Args:
        state: The file's object.

    Returns:
        The file.
    """
    source_file = local_workspace("c-1") / CLI_SESSION_FILE
    source_file.parent.mkdir(parents=True, exist_ok=True)
    source_file.write_text(json.dumps(state), encoding="utf-8")
    return source_file


@pytest.mark.parametrize(
    ("local_mode", "has_session", "copied"),
    [(True, True, True), (True, False, False), (False, True, False)],
    ids=["local-with-session", "local-no-session", "hosted"],
)
def test_fork_copies_the_cli_session_file_and_marks_it_on_the_mac_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_mode: bool, has_session: bool, copied: bool
) -> None:
    """A Mac fork gets its source's CLI session file and a marker; a hosted fork and a chat with none get no file.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
        local_mode: Whether the backend runs in the Mac app.
        has_session: Whether the source chat has a session file.
        copied: Whether the fork must get the files.
    """
    monkeypatch.setattr(settings, "local_mode", local_mode)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    session = {"provider": "claude", "cwd": "/repo", "resume_id": "s-1", "session": "k", "turns": 2}
    # A rewind that waits for the source's next turn stays with the source.
    source_file = (
        _source_session({**session, "rewound": 1}) if has_session else local_workspace("c-1") / CLI_SESSION_FILE
    )
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one"), ("user", "second"), ("assistant", "two")])
    _tag(store, "c-1", {"first": _cli(1), "second": _cli(2)})

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})

    assert resp.status_code == 200, resp.text
    fork_file = local_workspace(resp.json()["id"]) / CLI_SESSION_FILE
    marker = fork_file.with_name(CLI_FORK_FILE)
    assert fork_file.is_file() is copied
    assert marker.is_file() is copied
    if copied:
        assert json.loads(fork_file.read_text(encoding="utf-8")) == session
        assert json.loads(marker.read_text(encoding="utf-8")) == {
            "resume_id": "s-1",
            "session": "k",
            "keep_turns": 1,
            "source": str(source_file),
        }


@pytest.mark.parametrize("has_session", [True, False], ids=["session", "no-session"])
def test_a_fork_keeps_the_cli_accounts_of_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_session: bool
) -> None:
    """A Mac fork uses its source's accounts; a session from before the accounts belongs to the first one.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
        has_session: Whether the source also has a Codex session with no recorded account.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    cli_accounts.remember("claude-code", "a" * 12, local_workspace("c-1"))
    if has_session:
        _source_session({"provider": "codex-cli", "cwd": "/repo", "resume_id": "t-1", "session": "k", "turns": 1})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one")])

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})

    assert resp.status_code == 200, resp.text
    fork = local_workspace(resp.json()["id"])
    assert cli_accounts.recorded("claude-code", fork) == "a" * 12
    assert cli_accounts.recorded("codex-cli", fork) == ("first" if has_session else None)


@pytest.mark.parametrize("fault", ["unreadable", "disk_full"])
def test_a_fork_that_cannot_copy_the_accounts_makes_no_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The fork would run on another account, so there is no fork, and the source stays as it is.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
        fault: Whether the source's file is damaged or the copy cannot be written.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    source = local_workspace("c-1")
    cli_accounts.remember("claude-code", "a" * 12, source)
    if fault == "unreadable":
        (source / cli_accounts.CHOICE_FILE).write_text("{")
    else:

        def full(_choices: dict[str, str], folder: Path) -> None:
            """Fail as a full disk does, after the folder was made.

            Args:
                _choices: Unused.
                folder: The fork's folder.

            Raises:
                OSError: Always.
            """
            folder.mkdir(parents=True)
            raise OSError("no space")

        monkeypatch.setattr(cli_accounts, "_write_choices", full)
    before = (source / cli_accounts.CHOICE_FILE).read_bytes()
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one")])

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})

    assert resp.status_code == 409, resp.text
    assert "agent.conversation.fork_accounts" in resp.text
    assert _ids(store) == {"c-1"}
    assert [path.name for path in source.parent.iterdir()] == ["c-1"]
    assert (source / cli_accounts.CHOICE_FILE).read_bytes() == before


def test_fork_keeps_the_session_turns_of_its_last_kept_cli_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn before the CLI, and a steer, add no session turn, so the fork counts the saved index, not user rows.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _source_session({"provider": "codex", "cwd": "/repo", "resume_id": "t-1", "session": "k", "turns": 3})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    turns = ["before the CLI", "q1", "q2", "steer", "q3"]
    _seed_turns(store, "c-1", [turn for text in turns for turn in (("user", text), ("assistant", f"a-{text}"))])
    _tag(store, "c-1", {"q1": _cli(1), "q2": _cli(2), "steer": {"steer": True}, "q3": _cli(3)})

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 4})

    assert resp.status_code == 200, resp.text
    marker = json.loads((local_workspace(resp.json()["id"]) / CLI_FORK_FILE).read_text(encoding="utf-8"))
    assert marker["keep_turns"] == 2


@pytest.mark.parametrize(
    ("user_turns", "metas"),
    [
        (1, {"q2": _cli(1)}),
        (1, {"q1": _cli(1, "old")}),
        (1, {"q1": {"cli_session": {"session": "k", "turns": "1"}}}),
        (0, {"q1": _cli(1)}),
    ],
    ids=["turn-before-the-cli", "older-session", "bad-index", "no-kept-turn"],
)
def test_a_fork_with_no_trusted_session_count_copies_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_turns: int, metas: dict[str, dict[str, Any]]
) -> None:
    """With no trusted index, the fork's first turn starts a new session with the kept history.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
        user_turns: How many user turns the fork keeps.
        metas: The saved indexes, by turn text.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _source_session({"provider": "codex", "cwd": "/repo", "resume_id": "t-1", "session": "k", "turns": 1})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "q1"), ("assistant", "a1"), ("user", "q2"), ("assistant", "a2")])
    _tag(store, "c-1", metas)

    fork_id = client.post("/agent/conversations/c-1/fork", json={"user_turns": user_turns}).json()["id"]

    assert not (local_workspace(fork_id) / CLI_SESSION_FILE).exists()
    assert not (local_workspace(fork_id) / CLI_FORK_FILE).exists()


@pytest.mark.parametrize("user_turns", [1, 2], ids=["before-the-steered-turn", "at-the-steer"])
def test_a_fork_that_drops_a_steer_copies_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_turns: int
) -> None:
    """OpenCode and Pi cut by user messages and a steer is one more, so a dropped steer replays the history.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
        user_turns: How many user turns the fork keeps.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _source_session({"provider": "opencode", "cwd": "/repo", "resume_id": "o-1", "session": "k", "turns": 2})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(
        store, "c-1", [("user", "q1"), ("assistant", "a1"), ("user", "q2"), ("user", "s2"), ("assistant", "a2")]
    )
    _tag(store, "c-1", {"q1": _cli(1), "q2": _cli(2), "s2": {"steer": True}})

    fork_id = client.post("/agent/conversations/c-1/fork", json={"user_turns": user_turns}).json()["id"]

    assert not (local_workspace(fork_id) / CLI_SESSION_FILE).exists()
    assert not (local_workspace(fork_id) / CLI_FORK_FILE).exists()


def test_fork_copies_no_session_when_the_session_file_changes_while_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source turn that ends between the reads of the session file and the marker gives no copy.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder, and changes the file between reads.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    source_file = _source_session({"provider": "codex", "cwd": "/repo", "resume_id": "t-1", "session": "k", "turns": 1})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "q1"), ("assistant", "a1")])
    _tag(store, "c-1", {"q1": _cli(1)})
    read = agent_history.read_cli_file

    def read_then_finish_a_turn(path: Path) -> dict[str, Any] | None:
        """Read a file; the source's turn ends after the first read of its session file.

        Args:
            path: The file.

        Returns:
            Its object.
        """
        value = read(path)
        if path == source_file and value is not None and value["turns"] == 1:
            source_file.write_text(json.dumps({**value, "resume_id": "t-2", "turns": 2}), encoding="utf-8")
        return value

    monkeypatch.setattr(agent_history, "read_cli_file", read_then_finish_a_turn)

    fork_id = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).json()["id"]

    assert not (local_workspace(fork_id) / CLI_SESSION_FILE).exists()


def test_fork_of_a_scratch_folder_chat_runs_in_its_own_scratch_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source with no picked folder gives the fork the fork's scratch folder, never the source's.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    state = {
        "provider": "pi",
        "cwd": str(cli_scratch_folder("c-1")),
        "resume_id": "/s/one.jsonl",
        "session": "k",
        "turns": 1,
    }
    source_file = _source_session(state)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one")])
    _tag(store, "c-1", {"first": _cli(1)})

    fork_id = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).json()["id"]

    copied = json.loads((local_workspace(fork_id) / CLI_SESSION_FILE).read_text(encoding="utf-8"))
    assert copied == {**state, "cwd": str(cli_scratch_folder(fork_id))}
    assert json.loads(source_file.read_text(encoding="utf-8")) == state


def test_fork_of_a_fork_that_ran_no_turn_counts_from_the_first_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copied session is still the first source's session, so the second marker names that source.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Sets the runtime and the state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    source_file = _source_session({"provider": "codex", "cwd": "/repo", "resume_id": "t-1", "session": "k", "turns": 2})
    pending = {"resume_id": "t-1", "session": "k", "keep_turns": 2, "source": "/first/cli-session.json"}
    source_file.with_name(CLI_FORK_FILE).write_text(json.dumps(pending))
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [("user", "first"), ("assistant", "one"), ("user", "second")])
    _tag(store, "c-1", {"first": _cli(1), "second": _cli(2)})

    fork_id = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1}).json()["id"]

    marker = json.loads((local_workspace(fork_id) / CLI_FORK_FILE).read_text(encoding="utf-8"))
    assert marker == {**pending, "keep_turns": 1}


def test_fork_metadata_keeps_each_document_original_card() -> None:
    """A fork's copy of a file has a new id, and keeps the file block id that links it in the viewer."""
    meta = {"media": [{"id": "doc-1", "name": "a.pdf", "kind": "document", "card": "card-a"}], "stats": {"x": 1}}

    copy = _fork_metadata(meta, {"doc-1": "doc-9"})

    assert copy == {"media": [{"id": "doc-9", "name": "a.pdf", "kind": "document", "card": "card-a"}]}


def test_delete_and_bulk_delete_stop_the_chats_command_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deleting a chat stops its file workspace and its Terminal tab shell; a skipped id stops nothing."""
    stopped: list[str] = []
    closed: list[str] = []
    monkeypatch.setattr(chat_stop, "stop_chat_runner", stopped.append)
    monkeypatch.setattr(chat_stop.app_terminal, "close", closed.append)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"), ("c-3", "bob"))
    assert client.delete("/agent/conversations/c-1").status_code < 300
    resp = client.post("/agent/conversations/bulk-delete", json={"ids": ["c-2", "c-3"]})
    assert resp.status_code == 200, resp.text
    assert stopped == ["c-1", "c-2"]
    assert closed == ["c-1", "c-2"]


@pytest.mark.skipif(sys.platform != "darwin", reason="the local shells run in the Mac app only")
def test_a_delete_ends_the_child_of_a_command_whose_shell_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A redirected child outlives its shell, and a chat delete still ends it (B-2)."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(command_groups, "_own_folder", None)
    runner = host_shell.HostCommandRunner(tmp_path)
    monkeypatch.setattr(host_shell, "_RUNNERS", {"c-1": runner})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    out = runner.exec_command("nohup sleep 300 > /dev/null 2>&1 & echo $! > pid", yield_time_ms=20_000)
    assert (tmp_path / "pid").exists(), out
    child = int((tmp_path / "pid").read_text())
    try:
        os.kill(child, 0)
        assert client.delete("/agent/conversations/c-1").status_code < 300
        deadline = time.monotonic() + 5.0
        with pytest.raises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(child, 0)
                time.sleep(0.05)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


def _seed_image(store: _MemStore, chat: str) -> None:
    """Give a chat a repository workspace with a sandbox image.

    Args:
        store: The store.
        chat: The chat's id.
    """
    with store._session_factory() as session:
        session.add(
            ChatWorkspaceModel(
                id=f"ws-{chat}",
                conversation_id=chat,
                repository="acme/shop",
                ref="main",
                commit="c" * 40,
                snapshot={"id": f"snap-{chat}"},
            )
        )
        session.commit()


def test_delete_and_bulk_delete_drop_the_chats_sandbox_images(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deleted chat's sandbox images go after the commit; a failed delete and a skipped chat keep theirs."""
    client, store = _client(_ALICE)
    dropped: list[tuple[list[dict[str, Any]], bool]] = []

    def drop(snapshots: list[dict[str, Any]], _keeper: Any) -> None:
        """Record the images, and whether the chat rows were gone by then.

        Args:
            snapshots: The images.
            _keeper: Deletes them.
        """
        left = _ids(store)
        dropped.append((snapshots, all(str(item["id"]).removeprefix("snap-") not in left for item in snapshots)))

    monkeypatch.setattr(agent_history, "drop_snapshots", drop)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"), ("c-3", "bob"))
    for chat in ("c-1", "c-2", "c-3"):
        _seed_image(store, chat)

    def fail(_session: Session) -> None:
        """Make a commit fail.

        Args:
            _session: The session.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no commit")

    event.listen(Session, "before_commit", fail)
    try:
        with pytest.raises(RuntimeError, match="no commit"):
            client.delete("/agent/conversations/c-1")
    finally:
        event.remove(Session, "before_commit", fail)
    assert dropped == []

    assert client.delete("/agent/conversations/c-1").status_code == 204
    client.post("/agent/conversations/bulk-delete", json={"ids": ["c-2", "c-3"]})
    assert dropped == [([{"id": "snap-c-1"}], True), ([{"id": "snap-c-2"}], True)]


def test_delete_and_bulk_delete_end_the_chats_kept_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Deleting a Mac app chat ends the CLI that its session file names, before the folder goes."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    ended: list[str] = []
    monkeypatch.setattr(cli_turn, "end_session", ended.append)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"), ("c-3", "alice"), ("c-4", "bob"))
    for chat in ("c-1", "c-2", "c-4"):
        file = local_workspace(chat) / CLI_SESSION_FILE
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"resume_id": f"s-{chat}"}), encoding="utf-8")
    assert client.delete("/agent/conversations/c-1").status_code < 300
    client.post("/agent/conversations/bulk-delete", json={"ids": ["c-2", "c-3", "c-4"]})
    assert ended == ["s-c-1", "s-c-2"]


def test_a_reload_shows_background_work_as_lost_when_its_cli_is_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only work that no kept CLI runs, that has no end and that no running turn holds, reads as lost."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(agent_history, "open_background_calls", lambda: {"open"})
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    shell = {"arguments": {"run_in_background": True}}
    calls = [
        {"id": "open", "tool": "Bash", "status": "done", "payload": shell},
        {"id": "lost", "tool": "Bash", "status": "done", "payload": shell},
        {"id": "agent", "tool": "Agent", "status": "done", "payload": {"background": True}},
        {"id": "ended", "tool": "Bash", "status": "done", "payload": {**shell, "backgroundEnd": "completed"}},
        {"id": "failed", "tool": "Bash", "status": "error", "payload": shell},
        {"id": "plain", "tool": "Bash", "status": "done", "payload": {"arguments": {}}},
    ]
    with store._session_factory() as session:
        session.add(AgentMessageModel(conversation_id="c-1", role="assistant", content="ok", tool_calls=calls))
        session.commit()

    def ends() -> dict[str, Any]:
        """Read each call's end from the route."""
        read = client.get("/agent/conversations/c-1").json()["messages"][0]["tool_calls"]
        return {call["id"]: call["payload"].get("backgroundEnd") for call in read}

    unknown = {"open": None, "failed": None, "plain": None, "ended": "completed"}
    assert ends() == {**unknown, "lost": "lost", "agent": "lost"}
    monkeypatch.setattr(agent_history, "cli_turn_running", lambda _file: True)
    assert ends() == {**unknown, "lost": None, "agent": None}


def _shell_ends(monkeypatch: pytest.MonkeyPatch, *tables: SessionTable, age: timedelta) -> dict[str, Any]:
    """Read the ends of a chat's ``exec_command`` rows: ids 1, 2 and 3, then id 1 again after a restart.

    Args:
        monkeypatch: Pytest's patcher.
        tables: The chat's live command tables: the file runner, then the host runner.
        age: How long ago the turn was saved.

    Returns:
        Each row's ``backgroundEnd`` by call id.
    """
    for module, table in zip((attachment_sandbox, host_shell), tables, strict=False):
        monkeypatch.setitem(cast(Any, module._RUNNERS), "c-1", table)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    calls = [
        {
            "id": call_id,
            "tool": "exec_command",
            "status": "done",
            "payload": {"result": f"Wall time: 1.000 seconds\nProcess running with session ID {number}\nOutput:\n"},
        }
        for call_id, number in (("old", 1), ("two", 2), ("three", 3), ("new", 1))
    ]
    calls.append(
        {"id": "quick", "tool": "exec_command", "status": "done", "payload": {"result": "Process exited with code 0"}}
    )
    with store._session_factory() as session:
        session.add(
            AgentMessageModel(
                conversation_id="c-1",
                role="assistant",
                content="ok",
                tool_calls=calls,
                created_at=datetime.now(UTC) - age,
            )
        )
        session.commit()
    read = client.get("/agent/conversations/c-1").json()["messages"][0]["tool_calls"]
    return {call["id"]: call["payload"].get("backgroundEnd") for call in read}


def _shells(*exits: int | None) -> SessionTable:
    """Make a command table with one session per item.

    Args:
        exits: Each session's exit code, or ``None`` while it runs.

    Returns:
        The table.
    """
    table = SessionTable()
    for call_id, code in zip(("old", "two", "three"), exits, strict=False):
        session = table.open()
        session.call_id = call_id
        if code is not None:
            session.finish(code)
    return table


def test_a_reload_ends_the_shells_that_the_chats_runner_no_longer_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On the Mac a shell row stays open only while the runner has that command, also when an id repeats after a restart."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    # A CLI that runs a turn holds its own shells only.
    monkeypatch.setattr(agent_history, "cli_turn_running", lambda _file: True)
    now = timedelta()
    gone = dict.fromkeys(("old", "two", "three", "new"), "lost")
    assert _shell_ends(monkeypatch, age=now) == {**gone, "quick": None}
    assert _shell_ends(monkeypatch, _shells(None, 0, 2), age=now) == {
        "old": None,
        "two": "completed",
        "three": "failed",
        "new": "lost",
        "quick": None,
    }
    both = _shell_ends(monkeypatch, _shells(None), _shells(None), age=now)
    assert (both["old"], both["new"], both["two"]) == (None, "lost", "lost")


def test_a_reload_dates_the_newest_output_of_a_running_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The panel compares this time with the agent's reads, so an older read never replaces newer output."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    table = _shells(None)
    table.held()[0].append("newest")
    before = int(time.time() * 1000)
    monkeypatch.setitem(cast(Any, attachment_sandbox._RUNNERS), "c-1", table)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    payload = {"result": "Process running with session ID 1\nOutput:\n"}
    with store._session_factory() as session:
        session.add(
            AgentMessageModel(
                conversation_id="c-1",
                role="assistant",
                content="ok",
                tool_calls=[{"id": "old", "tool": "exec_command", "status": "done", "payload": payload}],
            )
        )
        session.commit()
    read = client.get("/agent/conversations/c-1").json()["messages"][0]["tool_calls"][0]["payload"]
    assert read["backgroundOutput"] == "newest"
    assert before <= read["backgroundOutputAt"] <= time.time() * 1000


def test_a_reload_on_the_web_ends_a_shell_only_when_its_box_is_surely_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another web process can hold the runner, so an unknown shell ends only after a whole box lifetime."""
    monkeypatch.setattr(settings, "local_mode", False)
    lifetime = timedelta(seconds=attachment_sandbox.sandbox_lifetime_seconds())
    young = _shell_ends(monkeypatch, age=lifetime / 2)
    assert set(young.values()) == {None}
    late = _shell_ends(monkeypatch, age=lifetime * 2)
    assert late == {**dict.fromkeys(("old", "two", "three", "new"), "lost"), "quick": None}
    assert _shell_ends(monkeypatch, _shells(None, 0), age=lifetime / 2)["two"] == "completed"


def test_fork_points_file_paths_at_its_own_copies() -> None:
    """A forked turn names the path of the fork's copy of a file, not the source chat's file."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    with store._session_factory() as session:
        session.add_all(
            [
                ChatMediaModel(
                    id="m-1",
                    username="alice",
                    filename="a.csv",
                    kind="document",
                    mime_type="application/octet-stream",
                    byte_size=3,
                    data=b"a,b",
                    conversation_id="c-1",
                ),
                AgentMessageModel(
                    conversation_id="c-1",
                    role="user",
                    content="path: attachments/m-1/a.csv",
                    router_metadata={"media": [{"id": "m-1", "name": "a.csv", "kind": "document"}]},
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        session.commit()

    resp = client.post("/agent/conversations/c-1/fork", json={"user_turns": 1})
    assert resp.status_code == 200, resp.text
    message = client.get(f"/agent/conversations/{resp.json()['id']}").json()["messages"][0]
    copy = message["media"][0]["id"]
    assert copy != "m-1"
    assert message["content"] == f"path: attachments/{copy}/a.csv"


_REPO = {"repo_provider": "github", "repository": "octo/app", "repo_path": None, "repo_branch": None}
_NO_WORKTREE = dict.fromkeys(("env_mode", "worktree_path", "worktree_branch", "worktree_base", "worktree_from_origin"))
_REPO_READ = {**_REPO, **_NO_WORKTREE}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workspace", {"repo_provider": "github", "repository": "octo/hello"}),
        ("extra_repositories", [{"repository": "octo/other"}]),
        ("environment_id", "e1"),
    ],
)
def test_a_paired_browser_cannot_bind_a_chat_to_the_cloud_account(field: str, value: object) -> None:
    """A pairing link opens the local chats, not the owner's repository connector or cloud environments.

    Args:
        field: The field of the patch.
        value: Its value.
    """
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    headers = {PAIRED_HEADER: gate.open(), SCOPES_HEADER: "orchestration:operate"}
    paired = TestClient(PairedAccessMiddleware(client.app), headers=headers)
    try:
        refused = paired.patch("/agent/conversations/c-1", json={field: value, "title": "New"})
        assert (refused.status_code, refused.json()["code"]) == (403, "local.not_available")
        emptied = paired.patch("/agent/conversations/c-1", json={field: None, "title": "New"})
        assert (emptied.status_code, emptied.json()["title"]) == (200, "New")
    finally:
        gate.close()


def _bound_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, picked: bool) -> str:
    """Make a local folder in desktop local mode, picked in the app or not.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher, for ``settings.local_mode`` and ``settings.local_state_dir``.
        picked: Whether the app's picked-folder list names the folder.

    Returns:
        The folder's absolute path.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    folder = tmp_path / "project"
    folder.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(folder)] if picked else []))
    return str(folder)


def test_list_and_detail_return_the_workspace() -> None:
    """An unbound chat shows a null workspace; a bound chat shows its binding."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))
    assert client.patch("/agent/conversations/c-2", json={"workspace": _REPO}).status_code == 200

    rows = {row["id"]: row["workspace"] for row in client.get("/agent/conversations").json()}
    assert rows == {"c-1": None, "c-2": _REPO_READ}
    assert client.get("/agent/conversations/c-1").json()["workspace"] is None
    assert client.get("/agent/conversations/c-2").json()["workspace"] == _REPO_READ


def test_patch_sets_clears_and_keeps_the_workspace() -> None:
    """An object sets the binding, an absent field keeps it, and explicit null clears it."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    assert client.patch("/agent/conversations/c-1", json={"workspace": _REPO}).json()["workspace"] == _REPO_READ
    kept = client.patch("/agent/conversations/c-1", json={"title": "Renamed"}).json()
    assert (kept["title"], kept["workspace"]) == ("Renamed", _REPO_READ)
    assert client.patch("/agent/conversations/c-1", json={"workspace": None}).json()["workspace"] is None
    with store._session_factory() as session:
        row = session.get(AgentConversationModel, "c-1")
        assert (row.repo_provider, row.repository, row.repo_path) == (None, None, None)


@pytest.mark.parametrize(
    "workspace",
    [
        {"repo_provider": "github", "repository": "  ", "repo_path": None},
        {"repo_provider": "github", "repository": None, "repo_path": None},
        {"repo_provider": "gitlab", "repository": "octo/app", "repo_path": "/tmp/app"},
        {"repo_provider": "local", "repository": None, "repo_path": ""},
        {"repo_provider": "local", "repository": "octo/app", "repo_path": "/tmp/app"},
        {"repo_provider": "svn", "repository": "octo/app", "repo_path": None},
        {"repo_provider": "local", "repository": None, "repo_path": "/tmp/app", "repo_branch": "main"},
        {"repository": "octo/app"},
        "octo/app",
    ],
)
def test_patch_rejects_a_bad_workspace_shape(workspace: object) -> None:
    """A binding without its provider's source field, or with the other one, is a 422."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    assert client.patch("/agent/conversations/c-1", json={"workspace": workspace}).status_code == 422
    assert client.get("/agent/conversations/c-1").json()["workspace"] is None


def test_patch_keeps_a_repository_branch_and_blanks_read_as_default() -> None:
    """A repository binding keeps its branch, and a blank branch means the default branch."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))

    branch = client.patch("/agent/conversations/c-1", json={"workspace": {**_REPO, "repo_branch": " dev "}})
    blank = client.patch("/agent/conversations/c-2", json={"workspace": {**_REPO, "repo_branch": "  "}})

    assert branch.json()["workspace"] == {**_REPO_READ, "repo_branch": "dev"}
    assert blank.json()["workspace"] == _REPO_READ
    with store._session_factory() as session:
        row = session.get(AgentConversationModel, "c-1")
        assert row is not None
        assert row.repo_branch == "dev"


def test_patch_binds_a_picked_local_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In desktop local mode, a folder the user picked in the app binds the chat."""
    folder = _bound_folder(tmp_path, monkeypatch, picked=True)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    local = {"repo_provider": "local", "repository": None, "repo_path": folder, "repo_branch": None}

    resp = client.patch("/agent/conversations/c-1", json={"workspace": local})

    assert resp.status_code == 200, resp.text
    assert resp.json()["workspace"] == {**local, **_NO_WORKTREE}


def test_patch_refuses_a_local_folder_the_app_may_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder that is not picked, or any folder outside desktop local mode, is refused and not stored."""
    folder = _bound_folder(tmp_path, monkeypatch, picked=False)
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    local = {"repo_provider": "local", "repository": None, "repo_path": folder, "repo_branch": None}

    not_picked = client.patch("/agent/conversations/c-1", json={"workspace": local})
    monkeypatch.setattr(settings, "local_mode", False)
    hosted = client.patch("/agent/conversations/c-1", json={"workspace": local})

    assert (not_picked.status_code, not_picked.json()["code"]) == (400, "local.folder_not_picked")
    assert (hosted.status_code, hosted.json()["code"]) == (400, "local.not_available")
    assert client.get("/agent/conversations/c-1").json()["workspace"] is None


def test_a_turn_reads_the_chats_stored_environment() -> None:
    """A plain chat's turn gets its repository and branch as wizard fields; an unbound or unsaved chat gets none."""
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))
    _change_chat_environment(store, "c-1", "alice", {**_REPO, "repo_branch": "dev"})

    assert _chat_environment(store, "c-1") == {
        "repo_provider": "github",
        "repository": "octo/app",
        "repo_branch": "dev",
    }
    assert _chat_environment(store, "c-2") == {}
    assert _chat_environment(store, None) == {}


# A setup the user left without a submit: the browser still sends its repository and drafts.
_STALE_SETUP: WizardState = {
    "repo_provider": "github",
    "repository": "octo/stale",
    "repo_branch": "feature",
    "workspace_base": "feature",
    "workspace_files": {"a.py": "x = 1\n"},
    "workspace_deleted": ["b.py"],
    "ascent_toml": "[run]\n",
    "github_connected": True,
}


def test_an_unbound_chat_drops_the_stale_setup_source() -> None:
    """A chat with no environment gets none of the setup's repository or drafts, so it keeps its scratch tools."""
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    assert _plain_chat_state(store, "c-1", _STALE_SETUP) == {"github_connected": True}
    assert _plain_chat_state(store, None, _STALE_SETUP) == {"github_connected": True}


def test_an_unbound_chat_with_its_own_setup_keeps_the_setup_source() -> None:
    """A closed Setup tab sends no screen; the chat's live setup draft still keeps its repository."""
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))
    with store._session_factory() as session:
        session.add(SetupDraftModel(username="alice", conversation_id="c-1", left_at=1, draft_values={}))
        session.add(SetupDraftModel(username="alice", conversation_id="c-2", left_at=1, draft_values={}, deleted=True))
        session.commit()

    assert _plain_chat_state(store, "c-1", _STALE_SETUP) == _STALE_SETUP
    assert _plain_chat_state(store, "c-2", _STALE_SETUP) == {"github_connected": True}


def test_a_bound_chat_uses_only_its_own_repository_and_branch() -> None:
    """A chat on a repository's default branch gets no stale branch or draft base from the setup."""
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _change_chat_environment(store, "c-1", "alice", _REPO)

    assert _plain_chat_state(store, "c-1", _STALE_SETUP) == {
        "github_connected": True,
        "repo_provider": "github",
        "repository": "octo/app",
    }


def test_the_agent_moves_its_chat_only_to_a_picked_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent's change binds a picked folder, and refuses another user's chat, a bad shape and an unpicked folder."""
    folder = _bound_folder(tmp_path, monkeypatch, picked=True)
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    local = {"repo_provider": "local", "repository": None, "repo_path": folder, "repo_branch": None}

    assert _change_chat_environment(store, "c-1", "alice", local) == {"workspace": local}
    assert _chat_environment(store, "c-1") == {"repo_provider": "local", "repo_path": folder}
    assert _change_chat_environment(store, "c-1", "bob", None) == {"error": "The chat is not saved yet."}
    assert "error" in _change_chat_environment(store, "c-1", "alice", {"repo_provider": "github"})
    (tmp_path / "state" / PICKED_FOLDERS_FILE).write_text("[]")
    refused = _change_chat_environment(store, "c-1", "alice", local)
    assert "did not open this folder" in refused["error"]
    assert _change_chat_environment(store, "c-1", "alice", None) == {"workspace": None}
    assert _chat_environment(store, "c-1") == {}


def test_fork_keeps_the_workspace() -> None:
    """A fork is bound to the same repository as its source chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    client.patch("/agent/conversations/c-1", json={"workspace": _REPO})

    fork = client.post("/agent/conversations/c-1/fork", json={"user_turns": 0})

    assert fork.status_code == 200, fork.text
    assert fork.json()["workspace"] == _REPO_READ


def _added(client: TestClient, *names: str, **fields: object) -> Any:
    """Set the added repositories of chat ``c-1``.

    Args:
        client: The signed-in client.
        *names: Each ``owner/name``.
        **fields: Other fields of the request.

    Returns:
        The response.
    """
    extras = [{"repository": name, "repo_branch": None} for name in names]
    return client.patch("/agent/conversations/c-1", json={"extra_repositories": extras, **fields})


def test_added_repositories_are_stored_kept_and_copied_by_a_fork() -> None:
    """An absent field keeps the list, a fork takes it, and an empty list clears it."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    want = [{"repository": "octo/lib", "repo_branch": None}]

    assert _added(client, "octo/lib", workspace=_REPO).json()["extra_repositories"] == want
    client.patch("/agent/conversations/c-1", json={"title": "Renamed"})
    assert _listed(client)["c-1"]["extra_repositories"] == want
    fork = client.post("/agent/conversations/c-1/fork", json={"user_turns": 0}).json()
    assert fork["extra_repositories"] == want
    assert _added(client).json()["extra_repositories"] is None


def test_added_repositories_have_limits() -> None:
    """Four at most, each one once, and only next to a GitHub repository of the chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    alone = _added(client, "octo/lib")
    assert (alone.status_code, alone.json()["code"]) == (400, "agent.conversation.extra_needs_github")
    client.patch("/agent/conversations/c-1", json={"workspace": _REPO})
    for names in (("octo/lib", "Octo/Lib"), ("OCTO/app",)):
        twice = _added(client, *names)
        assert (twice.status_code, twice.json()["code"]) == (400, "agent.conversation.extra_twice")
    for names in (tuple(f"octo/lib{number}" for number in range(5)), ("../secrets",), ("octo/..",), ("octo/a/b",)):
        assert _added(client, *names).status_code == 422, names
    assert client.get("/agent/conversations/c-1").json()["extra_repositories"] is None


def test_a_new_selection_takes_an_added_repository_out_of_the_list() -> None:
    """The selected one is never there twice, and a chat with no GitHub repository keeps no added one."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _added(client, "octo/lib", "octo/web", workspace=_REPO)

    lib = {**_REPO, "repository": "octo/lib"}
    moved = client.patch("/agent/conversations/c-1", json={"workspace": lib}).json()
    assert [extra["repository"] for extra in moved["extra_repositories"]] == ["octo/web"]
    assert client.patch("/agent/conversations/c-1", json={"workspace": None}).json()["extra_repositories"] is None


def test_another_account_cannot_add_a_repository() -> None:
    """The list belongs to the owner."""
    alice, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    alice.patch("/agent/conversations/c-1", json={"workspace": _REPO})
    bob, _ = _client(AuthenticatedUser(username="bob", role="user", groups=()), store._engine)
    assert _added(bob, "bob/lib").status_code in (403, 404)
    assert alice.get("/agent/conversations/c-1").json()["extra_repositories"] is None


def _set_row(store: _MemStore, conversation_id: str, **values: object) -> None:
    """Write column values on one seeded conversation row.

    Args:
        store: The in-memory store.
        conversation_id: The row to change.
        **values: Column names and their new values.
    """
    with store._session_factory() as session:
        row = session.get(AgentConversationModel, conversation_id)
        for name, value in values.items():
            setattr(row, name, value)
        session.commit()


def _listed(client: TestClient) -> dict[str, dict]:
    """List the caller's conversations by id.

    Args:
        client: The test client.

    Returns:
        Each listed row, by its id.
    """
    res = client.get("/agent/conversations")
    assert res.status_code == 200
    return {row["id"]: row for row in res.json()}


def test_list_reports_each_activity_state_and_ignores_a_stale_turn() -> None:
    """A fresh working or waiting turn shows; a turn with no recent heartbeat reads as idle."""
    client, store = _client(_ALICE)
    _seed(store, ("idle", "alice"), ("work", "alice"), ("ask", "alice"), ("ok", "alice"), ("dead", "alice"))
    now = datetime.now(UTC)
    stale = now - timedelta(seconds=agent_history.ACTIVITY_STALE_SECONDS + 5)
    _set_row(store, "work", activity="working", activity_at=now)
    _set_row(store, "ask", activity="question", activity_at=stale)
    _set_row(store, "ok", activity="approval", activity_at=now)
    _set_row(store, "dead", activity="working", activity_at=stale)

    rows = _listed(client)

    assert {cid: row["activity"] for cid, row in rows.items()} == {
        "idle": "idle",
        "work": "working",
        "ask": "waiting",
        "ok": "waiting",
        "dead": "idle",
    }


def _user_row(store: _MemStore, conversation_id: str, metadata: dict[str, Any] | None = None) -> int:
    """Save one user message, as a turn does when it starts.

    Args:
        store: The store.
        conversation_id: The chat of the message.
        metadata: The message's metadata.

    Returns:
        The id of the message.
    """
    with store._session_factory() as session:
        message = AgentMessageModel(
            conversation_id=conversation_id, role="user", content="go", router_metadata=metadata
        )
        session.add(message)
        session.commit()
        return message.id


def _save_steps(store: _MemStore, message_id: int, **states: str) -> None:
    """Save the start steps of a turn on its user message.

    Args:
        store: The store.
        message_id: The turn's user message.
        **states: The state of each step; a failed step also gets a problem text.
    """
    steps = [
        {"id": name, "state": state} | ({"problem": "secret-host refused"} if state == "failed" else {})
        for name, state in states.items()
    ]
    with store._session_factory() as session:
        message = session.get(AgentMessageModel, message_id)
        assert message is not None
        message.router_metadata = {**(message.router_metadata or {}), "start_steps": steps}
        session.commit()


def _check_start_mark(client: TestClient, store: _MemStore, chat: str) -> None:
    """Follow the start mark of one chat through two turns.

    Args:
        client: The owner's client.
        store: The store, which holds the chat.
        chat: The owner's chat.
    """

    def mark() -> str | None:
        """Read the chat's start mark from the list."""
        return _listed(client)[chat]["start_mark"]

    first = _user_row(store, chat)
    _set_row(store, chat, activity="working", activity_at=datetime.now(UTC))
    # No sandbox starts yet; a chat of a local CLI stays like this.
    assert mark() is None
    marks = []
    for states in (
        {"setup": "active", "sandbox": "waiting"},
        {"setup": "failed", "sandbox": "waiting"},
        {"setup": "active", "sandbox": "waiting"},
        {"setup": "done", "sandbox": "done"},
    ):
        _save_steps(store, first, **states)
        marks.append(mark())
        assert mark() == marks[-1]
    assert None not in marks
    assert all(a != b for a, b in pairwise(marks))
    assert not any("secret-host" in (m or "") or len(m or "") > 64 for m in marks)
    # A steer joins the running turn, so the turn keeps its mark.
    _user_row(store, chat, {"steer": True})
    assert mark() == marks[-1]
    # A rename answers with the same row as the list.
    assert client.patch(f"/agent/conversations/{chat}", json={"title": "new"}).json()["start_mark"] == marks[-1]
    _set_row(store, chat, activity=None)
    assert mark() is None
    # The next turn has no steps at first, and then the same states as the turn before it.
    second = _user_row(store, chat)
    _set_row(store, chat, activity="working", activity_at=datetime.now(UTC))
    assert mark() is None
    _save_steps(store, second, setup="done", sandbox="done")
    assert mark() not in (None, marks[-1])


def test_a_listed_chat_marks_each_change_of_its_sandbox_start() -> None:
    """The mark changes with the steps of the running turn, and is absent without a sandbox start."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))

    _check_start_mark(client, store, "c-1")


@pytest.mark.skipif(
    not (app_env("APP_TEST_DB_URL") or "").startswith("postgresql"),
    reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
)
def test_a_listed_chat_marks_each_change_on_postgresql() -> None:
    """PostgreSQL reads the steps from its own JSON type."""
    url = cast(str, app_env("APP_TEST_DB_URL"))
    migrate_test_db(url)
    engine = create_engine(url)
    owner, chat = f"mark-{uuid4().hex[:8]}", str(uuid4())
    client, store = _client(AuthenticatedUser(username=owner, role="user", groups=()), engine)
    _seed(store, (chat, owner))
    try:
        _check_start_mark(client, store, chat)
    finally:
        with Session(engine) as session:
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == chat))
            session.commit()
        engine.dispose()


def test_the_start_mark_shows_to_the_owner_only() -> None:
    """An editor and an old owner get no mark, as the chat hides the steps from them."""
    client, store = _client(_ALICE)
    _seed(store, ("theirs", "bob"), ("mine", "alice"))
    for chat in ("theirs", "mine"):
        _save_steps(store, _user_row(store, chat), setup="active")
        _set_row(store, chat, activity="working", activity_at=datetime.now(UTC))

    with store._session_factory() as session:
        rows = session.query(AgentConversationModel).all()
        marks, _ = agent_history._running_turns(session, rows, "alice")
        assert marks.keys() == {"mine"}
        theirs = next(row for row in rows if row.id == "theirs")
        assert agent_history._row_to_summary(theirs, None, "alice", start_mark="m").start_mark is None
        assert agent_history._row_to_summary(theirs, None, "bob", start_mark="m").start_mark == "m"
    # The chat is now of another account.
    _set_row(store, "mine", username="bob")
    assert _listed(client) == {}


def test_the_start_mark_costs_one_query_for_all_chats_and_loads_no_message() -> None:
    """The list adds no query with no working chat, and one small query for any number of them."""
    client, store = _client(_ALICE)
    chats = [f"c-{n}" for n in range(5)]
    _seed(store, *((chat, "alice") for chat in chats))
    for chat in chats:
        _save_steps(store, _user_row(store, chat), setup="active")
    sent: list[str] = []
    event.listen(store.engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: sent.append(sql))

    def queries() -> list[str]:
        """List the chats and return the queries that it sent."""
        sent.clear()
        _listed(client)
        return list(sent)

    idle = queries()
    _set_row(store, chats[0], activity="working", activity_at=datetime.now(UTC))
    one = queries()
    for chat in chats[1:]:
        _set_row(store, chat, activity="working", activity_at=datetime.now(UTC))
    every = queries()

    assert (len(one), len(every)) == (len(idle) + 1, len(idle) + 1)
    assert not any("router_metadata" in sql for sql in idle)
    added = next(sql for sql in every if "router_metadata" in sql)
    assert "agent_messages.content" not in added
    assert "tool_calls" not in added


def test_the_running_turn_shows_to_the_owner_only_and_stays_out_of_a_fork() -> None:
    """Only the owner can follow the turn, and it runs for its own chat."""
    client, store = _client(_ALICE)
    _seed(store, ("mine", "alice"), ("theirs", "bob"))
    runs = {agent_history.TURN_RUNS_KEY: True, AUTHOR_KEY: author_mark("alice")}
    turns = {chat: str(_user_row(store, chat, runs)) for chat in ("mine", "theirs")}
    assert _listed(client)["mine"]["turn_id"] is None
    for chat in turns:
        _set_row(store, chat, activity="approval", activity_at=datetime.now(UTC))
    with store._session_factory() as session:
        session.add(
            ChatShareGrantModel(conversation_id="theirs", grantee_username="alice", role="editor", created_by="bob")
        )
        session.commit()

    assert _listed(client)["mine"]["turn_id"] == turns["mine"]
    assert client.get("/agent/conversations/mine").json()["turn_id"] == turns["mine"]
    assert client.get("/agent/conversations/theirs").json()["turn_id"] is None
    # A question waits for the user after its turn ended.
    _set_row(store, "mine", activity="question")
    assert _listed(client)["mine"]["turn_id"] is None
    assert _fork_metadata({agent_history.TURN_RUNS_KEY: True, "model_parts": [[0, 2]]}, {}) == {"model_parts": [[0, 2]]}


def test_seen_route_stores_the_read_time_for_the_owner_only() -> None:
    """``POST /seen`` stores ``last_seen_at`` on an owned chat and refuses other users' chats."""
    client, store = _client(_ALICE)
    _seed(store, ("mine", "alice"), ("theirs", "bob"))
    assert _listed(client)["mine"]["last_seen_at"] is None

    res = client.post("/agent/conversations/mine/seen")

    assert res.status_code == 204
    seen = datetime.fromisoformat(_listed(client)["mine"]["last_seen_at"])
    updated = datetime.fromisoformat(_listed(client)["mine"]["updated_at"])
    assert seen >= updated
    assert client.post("/agent/conversations/theirs/seen").status_code == 403
    assert client.post("/agent/conversations/nope/seen").status_code == 404


def test_unseen_route_clears_the_read_time_for_the_owner_only() -> None:
    """``DELETE /seen`` clears ``last_seen_at`` on an owned chat and refuses other users' chats."""
    client, store = _client(_ALICE)
    _seed(store, ("mine", "alice"), ("theirs", "bob"))
    assert client.post("/agent/conversations/mine/seen").status_code == 204

    res = client.delete("/agent/conversations/mine/seen")

    assert res.status_code == 204
    assert _listed(client)["mine"]["last_seen_at"] is None
    assert client.delete("/agent/conversations/theirs/seen").status_code == 403
    assert client.delete("/agent/conversations/nope/seen").status_code == 404


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_an_editor_leaves_the_owners_read_mark(method: str) -> None:
    """An editor may call ``/seen``, but the owner's ``last_seen_at`` stays.

    Args:
        method: The HTTP method: POST marks read, DELETE marks unread.
    """
    client, store = _client(_ALICE)
    _seed(store, ("theirs", "bob"))
    seen = datetime(2026, 1, 1)
    _set_row(store, "theirs", last_seen_at=seen)
    with store._session_factory() as session:
        session.add(
            ChatShareGrantModel(conversation_id="theirs", grantee_username="alice", role="editor", created_by="bob")
        )
        session.commit()

    assert client.request(method, "/agent/conversations/theirs/seen").status_code == 204

    with store._session_factory() as session:
        row = session.get(AgentConversationModel, "theirs")
        assert row is not None
        assert row.last_seen_at == seen


def test_patch_keeps_a_read_chat_read_and_an_unread_chat_unread() -> None:
    """A rename moves ``last_seen_at`` up only when the chat was read before it."""
    client, store = _client(_ALICE)
    _seed(store, ("read", "alice"), ("unread", "alice"))
    old = datetime(2026, 1, 1, tzinfo=UTC)
    _set_row(store, "read", updated_at=old, last_seen_at=old)
    _set_row(store, "unread", updated_at=old, last_seen_at=old - timedelta(hours=1))

    read = client.patch("/agent/conversations/read", json={"title": "new"}).json()
    unread = client.patch("/agent/conversations/unread", json={"title": "new"}).json()

    assert read["last_seen_at"] == read["updated_at"]
    assert datetime.fromisoformat(unread["last_seen_at"]) < datetime.fromisoformat(unread["updated_at"])


def test_fork_starts_as_read() -> None:
    """A new fork is read: the user made it."""
    client, store = _client(_ALICE)
    _seed(store, ("src", "alice"))

    fork = client.post("/agent/conversations/src/fork", json={"user_turns": 0}).json()

    assert fork["last_seen_at"] == fork["updated_at"]


def _scratch(store: _MemStore, conversation_id: str) -> dict[str, str]:
    """Read one chat's scratch files.

    Args:
        store: The in-memory store.
        conversation_id: The chat.

    Returns:
        Each scratch file's path and text.
    """
    scratch = ScratchFiles(store.engine, conversation_id)
    return {path: scratch.read(path) or "" for path, _ in scratch.files()}


def test_a_chat_with_no_environment_writes_reads_and_edits_scratch_files() -> None:
    """The scratch tools keep a chat's files in the store, and refuse bad paths, edits and missing files."""
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    tools = {tool.name: tool.func for tool in scratch_tools(ScratchFiles(store.engine, "c-1"))}

    async def run() -> None:
        """Call each tool as the agent does."""
        assert await tools["write_scratch_file"]("/notes/plan.md", "step one\n") == {
            "path": "notes/plan.md",
            "chars": 9,
        }
        assert await tools["edit_scratch_file"]("notes/plan.md", "one", "two") == {"path": "notes/plan.md", "chars": 9}
        assert await tools["read_scratch_file"]("notes/plan.md") == {"path": "notes/plan.md", "text": "step two\n"}
        assert await tools["list_scratch_files"]() == {"files": [{"path": "notes/plan.md", "chars": 9}]}
        assert "error" in await tools["write_scratch_file"]("../escape.txt", "x")
        assert "error" in await tools["write_scratch_file"]("empty.txt", "  ")
        assert "error" in await tools["edit_scratch_file"]("notes/plan.md", "missing", "x")
        assert "error" in await tools["read_scratch_file"]("nothing.txt")

    asyncio.run(run())
    assert _scratch(store, "c-1") == {"notes/plan.md": "step two\n"}


def test_fork_copies_the_scratch_files_of_a_chat_with_no_environment() -> None:
    """A fork reads and edits the scratch files that its copied turns name; the source keeps its own."""
    client, store = _client(_ALICE)
    _seed(store, ("src", "alice"))
    assert ScratchFiles(store.engine, "src").write("notes/plan.md", "step one\n") is None

    fork = client.post("/agent/conversations/src/fork", json={"user_turns": 0})

    assert fork.status_code == 200, fork.text
    fork_id = fork.json()["id"]
    assert _scratch(store, fork_id) == {"notes/plan.md": "step one\n"}
    assert ScratchFiles(store.engine, fork_id).write("notes/plan.md", "step two\n") is None
    assert _scratch(store, "src") == {"notes/plan.md": "step one\n"}


def test_a_folder_pick_carries_the_scratch_files_and_keeps_the_folders_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder pick copies new scratch files in, keeps a file the folder has, and the chat keeps that one."""
    folder = _bound_folder(tmp_path, monkeypatch, picked=True)
    (Path(folder) / "README.md").write_text("the user's own\n")
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))
    scratch = ScratchFiles(store.engine, "c-1")
    assert scratch.write("src/main.py", "print(1)\n") is None
    assert scratch.write("README.md", "scratch readme\n") is None
    local = {"repo_provider": "local", "repository": None, "repo_path": folder, "repo_branch": None}

    assert client.patch("/agent/conversations/c-1", json={"workspace": local}).status_code == 200

    assert (Path(folder) / "src" / "main.py").read_text() == "print(1)\n"
    assert (Path(folder) / "README.md").read_text() == "the user's own\n"
    assert _scratch(store, "c-1") == {"README.md": "scratch readme\n"}


def test_an_agent_started_folder_change_copies_no_scratch_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent's set_environment binds the folder but writes nothing there; the chat keeps its files."""
    folder = _bound_folder(tmp_path, monkeypatch, picked=True)
    _, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    assert ScratchFiles(store.engine, "c-1").write("conftest.py", "import os\n") is None
    local = {"repo_provider": "local", "repository": None, "repo_path": folder, "repo_branch": None}

    assert _change_chat_environment(store, "c-1", "alice", local) == {"workspace": local}

    assert not (Path(folder) / "conftest.py").exists()
    assert _scratch(store, "c-1") == {"conftest.py": "import os\n"}


def test_a_repository_pick_keeps_the_scratch_files_and_a_delete_drops_them() -> None:
    """A repository cannot take the files, so they stay; deleting the chat deletes them."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    ScratchFiles(store.engine, "c-1").write("a.txt", "a\n")

    assert client.patch("/agent/conversations/c-1", json={"workspace": _REPO}).status_code == 200
    assert _scratch(store, "c-1") == {"a.txt": "a\n"}
    assert client.delete("/agent/conversations/c-1").status_code in (200, 204)
    assert _scratch(store, "c-1") == {}


_TABS = {
    "tabs": [
        {"id": "setup", "kind": "setup", "ref": None, "pinned": True, "preview": False},
        {"id": "a-1", "kind": "artifact", "ref": "art-1", "pinned": False, "preview": True},
        {"id": "x-1", "kind": "kind-from-a-newer-client", "ref": "r", "pinned": False, "preview": False},
    ],
    "active": "a-1",
}


def test_patch_saves_the_pane_tabs_and_the_detail_reads_them_back() -> None:
    """The tabs round-trip with an unknown kind kept, a title patch keeps them, and null clears them."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    assert client.get("/agent/conversations/c-1").json()["pane_tabs"] is None

    assert client.patch("/agent/conversations/c-1", json={"pane_tabs": _TABS}).status_code == 200
    assert client.get("/agent/conversations/c-1").json()["pane_tabs"] == _TABS
    client.patch("/agent/conversations/c-1", json={"title": "Renamed"})
    assert client.get("/agent/conversations/c-1").json()["pane_tabs"] == _TABS

    client.patch("/agent/conversations/c-1", json={"pane_tabs": None})
    assert client.get("/agent/conversations/c-1").json()["pane_tabs"] is None


def test_a_pane_tabs_patch_does_not_move_the_chat_or_its_read_state() -> None:
    """Saving tabs is not chat activity: ``updated_at`` and ``last_seen_at`` stay."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    old = datetime(2026, 1, 1, tzinfo=UTC)
    _set_row(store, "c-1", updated_at=old, last_seen_at=old - timedelta(hours=1))

    body = client.patch("/agent/conversations/c-1", json={"pane_tabs": _TABS}).json()

    assert datetime.fromisoformat(body["updated_at"]).replace(tzinfo=UTC) == old
    assert datetime.fromisoformat(body["last_seen_at"]).replace(tzinfo=UTC) == old - timedelta(hours=1)


@pytest.mark.parametrize(
    "pane_tabs",
    [
        {"tabs": [{"id": "", "kind": "setup"}], "active": None},
        {"tabs": [{"id": "a", "kind": ""}], "active": None},
        {"tabs": [{"id": "a", "kind": "k" * 33}], "active": None},
        {"tabs": [{"id": f"t{n}", "kind": "artifact"} for n in range(51)], "active": None},
        {"tabs": "setup", "active": None},
    ],
)
def test_patch_rejects_a_bad_pane_tabs_shape(pane_tabs: object) -> None:
    """A tab without an id or kind, an overlong kind, too many tabs or a non-list is a 422."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    assert client.patch("/agent/conversations/c-1", json={"pane_tabs": pane_tabs}).status_code == 422


def test_another_account_cannot_patch_the_pane_tabs() -> None:
    """The tabs belong to the chat's owner."""
    client, store = _client(_ALICE)
    _seed(store, ("bob-chat", "bob"))
    assert client.patch("/agent/conversations/bob-chat", json={"pane_tabs": _TABS}).status_code == 403


def test_an_unreadable_stored_pane_tabs_value_reads_as_none() -> None:
    """A stored value that no longer fits the shape must not break the chat's read."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _set_row(store, "c-1", pane_tabs={"tabs": "bad"})
    resp = client.get("/agent/conversations/c-1")
    assert (resp.status_code, resp.json()["pane_tabs"]) == (200, None)


def _draft_row(conversation_id: str) -> SetupDraftModel:
    """Build a saved setup draft of ``alice`` for one chat.

    Args:
        conversation_id: The chat.

    Returns:
        The row, not yet added to a session.
    """
    return SetupDraftModel(
        username="alice",
        conversation_id=conversation_id,
        left_at=1,
        draft_values={"k": conversation_id},
        revision=1,
    )


def test_deleting_a_chat_deletes_only_its_setup_draft() -> None:
    """A single delete and a bulk delete drop the chat's draft; another chat's draft stays."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"), ("c-3", "alice"))
    with store._session_factory() as session:
        session.add_all(_draft_row(cid) for cid in ("c-1", "c-2", "c-3"))
        session.commit()

    assert client.delete("/agent/conversations/c-1").status_code in (200, 204)
    assert client.post("/agent/conversations/bulk-delete", json={"ids": ["c-2"]}).status_code == 200

    with store._session_factory() as session:
        assert {row.conversation_id for row in session.query(SetupDraftModel)} == {"c-3"}


def test_a_chat_bound_to_a_retired_host_reads_as_unbound() -> None:
    """A chat saved with Bitbucket, a host Skynet no longer supports, loads with no binding instead of failing."""
    row = AgentConversationModel(id="c-old", username="alice", title="", repo_provider="bitbucket", repository="a/b")

    assert row_workspace(row) is None


def test_a_turn_on_a_retired_host_gets_no_repository() -> None:
    """A Bitbucket chat gives the agent no binding; GitHub, GitLab and local chats still give theirs."""
    _, store = _client(_ALICE)
    rows = {
        "c-bb": {"repo_provider": "bitbucket", "repository": "a/b"},
        "c-gh": {"repo_provider": "github", "repository": "octo/app"},
        "c-gl": {"repo_provider": "gitlab", "repository": "group/app"},
        "c-lo": {"repo_provider": "local", "repo_path": "/tmp/app"},
    }
    with store._session_factory() as session:
        session.add_all(
            AgentConversationModel(id=cid, username="alice", title=cid, **fields) for cid, fields in rows.items()
        )
        session.commit()

    assert _chat_environment(store, "c-bb") == {}
    assert _chat_environment(store, "c-gh") == {"repo_provider": "github", "repository": "octo/app"}
    assert _chat_environment(store, "c-gl") == {"repo_provider": "gitlab", "repository": "group/app"}
    assert _chat_environment(store, "c-lo") == {"repo_provider": "local", "repo_path": "/tmp/app"}


def test_search_skips_the_hidden_wake_row() -> None:
    """A search finds the user's words, not the text of a turn that the app started."""
    client, store = _client(_ALICE)
    _seed(store, ("woken", _ALICE.username), ("typed", _ALICE.username))
    _seed_turns(store, "woken", [("user", "hi"), ("assistant", "ok"), ("user", WAKE_MARK), ("assistant", "done")])
    _seed_turns(store, "typed", [("user", "is the background work finished?")])
    res = client.get("/agent/conversations", params={"q": "background work"})
    assert [row["id"] for row in res.json()] == ["typed"]


def test_the_search_embedding_skips_the_hidden_wake_row() -> None:
    """A meaning search reads the chat's words, not the text of a turn that the app started."""
    _, store = _client(_ALICE)
    _seed(store, ("woken", _ALICE.username))
    _seed_turns(store, "woken", [("user", "hi"), ("assistant", "ok"), ("user", WAKE_MARK), ("assistant", "done")])
    with Session(store.engine) as session:
        assert _load_conversation_text(session, "woken") == ("alice", "user: hi\nassistant: ok\nassistant: done")


def test_a_new_chat_keeps_the_repositories_of_its_first_message() -> None:
    """The first turn stores them; a later turn of the chat does not change them."""
    client, store = _client(_ALICE)
    lib, web = (ExtraRepository(repository=name, repo_branch=None) for name in ("octo/lib", "octo/web"))

    def turn(chat_id: str | None, *extras: ExtraRepository) -> str:
        """Start one turn.

        Args:
            chat_id: The chat, or None for a new one.
            *extras: The repositories that the request names.

        Returns:
            The chat's id.
        """
        return _ensure_conversation(
            store,
            conversation_id=chat_id,
            username="alice",
            user_message="hi",
            workspace=ConversationWorkspace.model_validate(_REPO),
            extra_repositories=extras,
        )[0]

    chat_id = turn(None, lib)
    turn(chat_id, web)

    stored = client.get(f"/agent/conversations/{chat_id}").json()["extra_repositories"]
    assert stored == [{"repository": "octo/lib", "repo_branch": None}]


def _check_previews(engine: Engine) -> None:
    """Check that each preview equals ``content.strip()[:200]`` and that the full text stays in the database.

    Args:
        engine: A database that has the chat tables.
    """
    spaces = "".join(char for char in map(chr, range(sys.maxunicode + 1)) if char.isspace())
    assert spaces == _WHITESPACE
    chats: dict[str, list[tuple[str, str]]] = {
        "long": [("user", "x" * 5000), ("user", "later")],
        "space-at-cut": [("user", " " + "a" * 199 + " tail")],
        "emoji": [("user", "\U0001f600" * 250)],
        "blank-first": [("assistant", "reply"), ("user", ""), ("user", spaces), ("user", "real")],
        "blank-only": [("user", spaces)],
        "no-user": [("assistant", "reply")],
        "inner": [("user", "a\u200b \n b\u200b")],
        "empty": [],
        **{f"space-{ord(char):x}": [("user", f"{char} text{char}{char}")] for char in spaces},
    }
    ids = {name: str(uuid4()) for name in chats}
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add_all(AgentConversationModel(id=chat, username="alice", title="t") for chat in ids.values())
        session.flush()
        for name, turns in chats.items():
            for place, (role, content) in reversed(list(enumerate(turns))):
                session.add(
                    AgentMessageModel(
                        conversation_id=ids[name],
                        role=role,
                        content=content,
                        created_at=now + timedelta(seconds=place),
                    )
                )
                session.flush()
        statements: list[str] = []
        loaded: list[str] = []

        def note_statement(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
            """Keep each statement that the lookup sends."""
            statements.append(statement)

        def note_load(message: AgentMessageModel, _context: object) -> None:
            """Keep each full message that the lookup loads."""
            loaded.append(message.content)

        session.expunge_all()
        event.listen(engine, "before_cursor_execute", note_statement)
        event.listen(AgentMessageModel, "load", note_load)
        try:
            previews = _fetch_previews(session, list(ids.values()))
        finally:
            event.remove(AgentMessageModel, "load", note_load)
            event.remove(engine, "before_cursor_execute", note_statement)
        session.rollback()

    expected = {
        ids[name]: next(text.strip()[:200] for role, text in turns if role == "user" and text.strip())
        for name, turns in chats.items()
        if any(role == "user" and text.strip() for role, text in turns)
    }
    assert previews == expected
    assert len(statements) == 1
    assert loaded == []


def test_previews_are_trimmed_and_cut_by_the_database() -> None:
    """The list's preview lookup loads no full message and trims as Python does."""
    _, store = _client(_ALICE)
    _check_previews(store._engine)


@pytest.mark.skipif(
    not (app_env("APP_TEST_DB_URL") or "").startswith("postgresql"),
    reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
)
def test_previews_are_trimmed_and_cut_by_postgres() -> None:
    """PostgreSQL gives the same previews as SQLite and Python."""
    db_url = app_env("APP_TEST_DB_URL")
    assert db_url is not None
    migrate_test_db(db_url)
    engine = create_engine(db_url)
    try:
        _check_previews(engine)
    finally:
        engine.dispose()


def test_a_list_without_previews_reads_no_message() -> None:
    """``previews=false`` skips the message lookup, and no list reads the saved pane tabs."""
    client, store = _client(_ALICE)
    chat = str(uuid4())
    with Session(store._engine) as session:
        session.add(AgentConversationModel(id=chat, username="alice", title="t", pane_tabs={"tabs": []}))
        session.flush()
        session.add(AgentMessageModel(conversation_id=chat, role="user", content="first"))
        session.commit()
    statements: list[str] = []

    def note_statement(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Keep each statement that a list sends."""
        statements.append(statement)

    event.listen(store._engine, "before_cursor_execute", note_statement)
    (full,) = client.get("/agent/conversations").json()
    with_previews = statements.copy()
    statements.clear()
    (short,) = client.get("/agent/conversations", params={"previews": False}).json()

    assert full["preview"] == "first"
    assert short == {**full, "preview": None}
    assert len(statements) == len(with_previews) - 1
    assert not any("agent_messages" in sql for sql in statements)
    assert not any("pane_tabs" in sql for sql in with_previews + statements)


def _pages(client: TestClient, chat: str, limit: int) -> list[dict[str, Any]]:
    """Read a whole chat in pages, as a client that scrolls up.

    Args:
        client: The caller.
        chat: The chat.
        limit: The page size.

    Returns:
        The bodies, newest page first.
    """
    pages: list[dict[str, Any]] = []
    params = {"limit": limit}
    while True:
        resp = client.get(f"/agent/conversations/{chat}", params=params)
        assert resp.status_code == 200, resp.text
        pages.append(resp.json())
        messages = pages[-1]["messages"]
        assert sum(m["id"] is not None for m in messages) <= limit
        if not pages[-1]["has_more"]:
            return pages
        params = {"limit": limit, "before_id": messages[0]["id"]}


def _joined(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Put pages back into one chat.

    Args:
        pages: The bodies of :func:`_pages`.

    Returns:
        All their messages, oldest first.
    """
    return [message for page in reversed(pages) for message in page["messages"]]


def _seed_long(store: _MemStore, count: int) -> None:
    """Give alice the chat ``c-1`` with numbered turns.

    Args:
        store: The store to seed.
        count: How many messages the chat gets.
    """
    _seed(store, ("c-1", "alice"))
    _seed_turns(store, "c-1", [(("user", "assistant")[n % 2], f"m-{n}") for n in range(count)])


def test_pages_give_each_message_of_a_long_chat_once_and_in_order() -> None:
    """The last full page says that nothing is older, so a client sends no empty read."""
    client, store = _client(_ALICE)
    _seed_long(store, 500)

    pages = _pages(client, "c-1", 50)

    assert [len(page["messages"]) for page in pages] == [50] * 10
    assert [m["content"] for m in _joined(pages)] == [f"m-{n}" for n in range(500)]
    assert [page["has_more"] for page in pages] == [True] * 9 + [False]
    # The page before the oldest message is empty, and not an error.
    first = {"limit": 50, "before_id": pages[-1]["messages"][0]["id"]}
    body = client.get("/agent/conversations/c-1", params=first).json()
    assert (body["messages"], body["has_more"]) == ([], False)


def test_a_page_does_not_read_all_rows() -> None:
    """The database cuts the page: each read fetches about one page of rows, wherever it is in the chat."""
    client, store = _client(_ALICE)
    _seed_long(store, 500)
    ids = [m["id"] for m in client.get("/agent/conversations/c-1").json()["messages"]]
    fetched: list[object] = []

    def count(_cursor: object, row: object) -> object:
        """Note one row that SQLite gives to Python.

        Args:
            _cursor: The cursor.
            row: The row.

        Returns:
            The row.
        """
        fetched.append(row)
        return row

    raw = store.engine.raw_connection()
    cast(Any, raw.driver_connection).row_factory = count
    raw.close()
    for params in ({"limit": 50}, {"limit": 50, "before_id": ids[400]}, {"limit": 50, "before_id": ids[101]}):
        fetched.clear()
        assert len(client.get("/agent/conversations/c-1", params=params).json()["messages"]) == 50
        # The page and one more, the chat, the page's border and the turn that the page starts in.
        assert 50 < len(fetched) < 60


def test_a_message_that_arrives_between_two_pages_causes_no_gap_and_no_repeat() -> None:
    """The next page counts from a message and not from the end of the chat."""
    client, store = _client(_ALICE)
    _seed_long(store, 10)
    newest = client.get("/agent/conversations/c-1", params={"limit": 4}).json()["messages"]
    with store._session_factory() as session:
        session.add(AgentMessageModel(conversation_id="c-1", role="user", content="new"))
        session.commit()

    params = {"limit": 4, "before_id": newest[0]["id"]}
    older = client.get("/agent/conversations/c-1", params=params).json()["messages"]

    assert [m["content"] for m in older + newest] == [f"m-{n}" for n in range(2, 10)]


def _check_lost_reply_pages(client: TestClient, store: _MemStore, chat: str) -> None:
    """Check that pages of every size join to the whole chat, with each lost reply at a page border.

    Args:
        client: The chat's owner.
        store: The store that holds the empty chat.
        chat: The chat.
    """

    def helpers(name: str) -> dict[str, Any]:
        """Return the metadata of a turn with one open subagent.

        Args:
            name: The subagent's name.

        Returns:
            The metadata.
        """
        return {"helpers": [{"id": name, "tool": "subagent", "status": "running", "payload": {}}]}

    late = {"author": None}
    rows: list[tuple[str, dict[str, Any] | None]] = [
        # A lost turn with steers and a late reply to an older message.
        ("user", helpers("one")),
        ("user", {"steer": True}),
        ("assistant", late),
        ("user", {"steer": True}),
        # Two lost turns in a row.
        ("user", helpers("two")),
        ("user", helpers("three")),
        # An answered turn whose calls are still on its row, with a late reply after it.
        ("user", helpers("answered")),
        ("assistant", None),
        ("assistant", late),
        ("user", {"steer": True}),
        ("user", None),
        ("assistant", None),
        ("user", helpers("last")),
        ("user", {"steer": True}),
    ]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with store._session_factory() as session:
        for index, (role, meta) in enumerate(rows):
            # Three rows share each time, so only the id orders them.
            at = start + timedelta(seconds=index // 3)
            session.add(
                AgentMessageModel(
                    conversation_id=chat, role=role, content=str(index), router_metadata=meta, created_at=at
                )
            )
            session.flush()
        session.commit()

    def lost(messages: list[dict[str, Any]]) -> list[str]:
        """Return the calls of the lost replies.

        Args:
            messages: The messages of a page.

        Returns:
            The names of the calls.
        """
        return [call["id"] for m in messages if m["id"] is None for call in m["tool_calls"]]

    for activity, shown in ((None, ["one", "two", "three", "last"]), ("working", ["one", "two", "three"])):
        _set_row(store, chat, activity=activity, activity_at=datetime.now(UTC))
        whole = client.get(f"/agent/conversations/{chat}").json()["messages"]
        assert lost(whole) == shown
        for limit in range(1, len(rows) + 2):
            assert _joined(_pages(client, chat, limit)) == whole

    # The run started in the "answered" turn, so its view ends before the turn of row 10.
    with store._session_factory() as session:
        chat_row = session.get_one(AgentConversationModel, chat)
        for started, kept in ((start + timedelta(seconds=2), 10), (start + timedelta(seconds=1), 6)):
            whole_run = conversation_detail(session, chat_row, reader=None, run_started_at=started)
            assert [m.content for m in whole_run.messages if m.id] == [str(n) for n in range(kept)]
            for limit in range(1, kept + 2):
                page = conversation_detail(session, chat_row, reader=None, run_started_at=started, limit=limit)
                joined = page.messages
                while page.has_more:
                    page = conversation_detail(
                        session,
                        chat_row,
                        reader=None,
                        run_started_at=started,
                        limit=limit,
                        before_id=joined[0].id,
                    )
                    joined = page.messages + joined
                    assert page.updated_at == whole_run.updated_at
                assert joined == whole_run.messages
        hidden = session.query(AgentMessageModel).filter_by(conversation_id=chat, content="12").one().id
        with pytest.raises(DomainError) as error:
            conversation_detail(session, chat_row, reader=None, run_started_at=start, limit=1, before_id=hidden)
        assert error.value.status_code == 404


def test_a_lost_reply_at_a_page_border_shows_once() -> None:
    """Pages of every size join to the chat that one full read gives, also for a run's setup chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"))
    _check_lost_reply_pages(client, store, "c-1")


@pytest.mark.skipif(
    not (app_env("APP_TEST_DB_URL") or "").startswith("postgresql"),
    reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
)
def test_a_lost_reply_at_a_page_border_shows_once_on_postgresql() -> None:
    """PostgreSQL compares the page borders and reads the steer mark with its own types."""
    url = cast(str, app_env("APP_TEST_DB_URL"))
    migrate_test_db(url)
    engine = create_engine(url)
    owner, chat = f"page-{uuid4().hex[:8]}", str(uuid4())
    client, store = _client(AuthenticatedUser(username=owner, role="user", groups=()), engine)
    _seed(store, (chat, owner))
    try:
        _check_lost_reply_pages(client, store, chat)
    finally:
        with Session(engine) as session:
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == chat))
            session.commit()
        engine.dispose()


def test_a_read_with_no_limit_has_the_same_fields_as_before_pages() -> None:
    """A client that sends no parameter gets every message and no new field."""
    client, store = _client(_ALICE)
    _seed_long(store, 210)

    body = client.get("/agent/conversations/c-1").json()

    assert list(body) == [
        "id",
        "title",
        "pinned",
        "archived_at",
        "created_at",
        "updated_at",
        "messages",
        "workspace",
        "environment_id",
        "extra_repositories",
        "pane_tabs",
        "tool_names",
        "owned",
        "turn_id",
        "own_key_model",
        "forked_from",
    ]
    assert len(body["messages"]) == 210
    page = client.get("/agent/conversations/c-1", params={"limit": 200}).json()
    assert page == {**body, "messages": body["messages"][10:], "has_more": True}


@pytest.mark.parametrize("params", [{"limit": 5}, {"limit": 5, "before_id": 1}, {"before_id": 1}])
def test_a_page_of_another_users_chat_is_refused_as_the_whole_chat_is(params: dict[str, int]) -> None:
    """The answer does not tell if the message exists."""
    client, store = _client(_ALICE)
    _seed(store, ("theirs", "bob"))
    _seed_turns(store, "theirs", [("user", "secret")])

    for chat, status in (("theirs", 403), ("ghost", 404)):
        whole = client.get(f"/agent/conversations/{chat}")
        page = client.get(f"/agent/conversations/{chat}", params=params)
        assert (page.status_code, page.json()) == (whole.status_code, whole.json())
        assert page.status_code == status


def test_a_page_before_an_unknown_message_is_an_error() -> None:
    """An empty page would tell the client that it has the whole chat."""
    client, store = _client(_ALICE)
    _seed(store, ("c-1", "alice"), ("c-2", "alice"))
    _seed_turns(store, "c-1", [("user", "a"), ("assistant", "b")])
    _seed_turns(store, "c-2", [("user", "other")])
    deleted = client.get("/agent/conversations/c-1").json()["messages"][1]["id"]
    other = client.get("/agent/conversations/c-2").json()["messages"][0]["id"]
    with store._session_factory() as session:
        session.execute(delete(AgentMessageModel).where(AgentMessageModel.id == deleted))
        session.commit()

    for before_id in (deleted, other, 2**31 - 1):
        resp = client.get("/agent/conversations/c-1", params={"limit": 5, "before_id": before_id})
        assert (resp.status_code, resp.json()["code"]) == (404, "agent.conversation.message_not_found")


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"limit": "x"},
        {"limit": 5, "before_id": 0},
        {"limit": 5, "before_id": 2**31},
        {"before_id": 1},
    ],
)
def test_a_bad_page_request_is_refused(params: dict[str, int | str]) -> None:
    """``before_id`` alone is refused too: it would read the rest of a long chat in one body."""
    client, store = _client(_ALICE)
    _seed_long(store, 2)

    assert client.get("/agent/conversations/c-1", params=params).status_code == 422


class _OpenChat:
    """A chat of bob whose turns run, stored as the agent route stores them, and read by one user."""

    def __init__(self, engine: Engine | None, *, editor: bool) -> None:
        """Store the chat with one old exchange.

        Args:
            engine: The database, or None for a new one in memory.
            editor: Whether an editor of the shared chat reads it, and not its owner.
        """
        self.chat, owner = str(uuid4()), f"bob-{uuid4().hex[:8]}"
        reader = "alice" if editor else owner
        self.client, self.store = _client(AuthenticatedUser(username=reader, role="user", groups=()), engine)
        _seed(self.store, (self.chat, owner))
        _seed_turns(self.store, self.chat, [("user", "old"), ("assistant", "old reply")])
        if editor:
            with self.store._session_factory() as session:
                session.add(
                    ChatShareGrantModel(
                        conversation_id=self.chat, grantee_username=reader, role="editor", created_by=owner
                    )
                )
                session.commit()

    def send(self, text: str, *, steer: bool = False) -> int:
        """Store a user message that starts a turn or goes into the running one.

        Args:
            text: The message.
            steer: Whether it goes into the running turn.

        Returns:
            Its id.
        """
        message = _persist_user_turn(self.store, self.chat, text, steer=steer)
        _set_row(self.store, self.chat, activity="working", activity_at=datetime.now(UTC))
        return message

    def end(self, asked: int, reply: str, steers: tuple[int, ...] = (), *, idle: bool = True) -> None:
        """End a turn: its reply, then its mark, then the chat's state, as the agent route does.

        Args:
            asked: The turn's first message.
            reply: The text of the last part.
            steers: The messages that each closed a part.
            idle: Whether no other turn runs.
        """
        parts = [
            _ReplyPart(steer_id=steer, content=f"part {n}", metadata={}, calls=0, thoughts=0)
            for n, steer in enumerate(steers, 1)
        ]
        _persist_assistant_turn(self.store, self.chat, reply, [], "m", user_message_id=asked, earlier=parts)
        _end_turn_mark(self.store, asked)
        if idle:
            _set_row(self.store, self.chat, activity=None)

    def beat(self, reply: str, at: datetime | None) -> None:
        """Store the last sign of life of a reply's late subagent.

        Args:
            reply: The text of the reply.
            at: The time, or None when the subagent ended.
        """
        with self.store._session_factory() as session:
            row = session.scalars(
                select(AgentMessageModel).where(
                    AgentMessageModel.conversation_id == self.chat, AgentMessageModel.content == reply
                )
            ).one()
            row.router_metadata = {_BEAT_KEY: at.isoformat()} if at is not None else None
            session.commit()

    def read(self, **params: int) -> dict[str, Any]:
        """Read the chat, or one page of it.

        Args:
            **params: The query parameters.

        Returns:
            The body.
        """
        resp = self.client.get(f"/agent/conversations/{self.chat}", params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()

    def read_again(self, open_from: int) -> tuple[list[dict[str, Any]], int | None]:
        """Follow the route's rule: read from the newest page down to the message that a page named.

        Args:
            open_from: The ``open_from`` of the old page.

        Returns:
            The messages, oldest first, and the ``open_from`` of the new newest page.
        """
        newest = self.read(limit=2)
        messages = newest["messages"]
        while messages[0]["id"] > open_from:
            messages = self.read(limit=2, before_id=messages[0]["id"])["messages"] + messages
        return messages, newest.get("open_from")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(
                not (app_env("APP_TEST_DB_URL") or "").startswith("postgresql"),
                reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
            ),
        ),
    ]
)
def open_chat(request: pytest.FixtureRequest) -> Iterator[Callable[[bool], _OpenChat]]:
    """Make chats with running turns on each database.

    Args:
        request: Names the database.

    Yields:
        A call that makes a chat; its argument tells whether an editor reads it.
    """
    engine = None
    if request.param == "postgresql":
        url = cast(str, app_env("APP_TEST_DB_URL"))
        migrate_test_db(url)
        engine = create_engine(url)
    made: list[str] = []

    def make(editor: bool) -> _OpenChat:
        """Make one chat.

        Args:
            editor: As for :class:`_OpenChat`.

        Returns:
            The chat.
        """
        chat = _OpenChat(engine, editor=editor)
        made.append(chat.chat)
        return chat

    yield make
    if engine is not None:
        with Session(engine) as session:
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id.in_(made)))
            session.commit()
        engine.dispose()


def _texts_of(messages: list[dict[str, Any]]) -> list[str]:
    """Return the text of each message.

    Args:
        messages: The messages.

    Returns:
        The texts, in order.
    """
    return [message["content"] for message in messages]


@pytest.mark.parametrize("editor", [False, True], ids=["owner", "editor"])
def test_a_page_of_a_running_turn_is_read_again_when_the_turn_is_over(
    open_chat: Callable[[bool], _OpenChat], editor: bool
) -> None:
    """The end of a turn stores parts of its reply between its steers, which the client has already."""
    chat = open_chat(editor)
    asked = chat.send("ask")
    steers = (chat.send("steer 1", steer=True), chat.send("steer 2", steer=True))
    during = chat.read(limit=2)
    assert (_texts_of(during["messages"]), during["open_from"]) == (["steer 1", "steer 2"], asked)
    assert chat.read(limit=2, before_id=steers[0])["open_from"] == asked
    # The whole chat has no field that it did not have before pages.
    assert "open_from" not in chat.read()
    chat.end(asked, "reply", steers)

    messages, still_open = chat.read_again(during["open_from"])
    assert still_open is None
    while (page := chat.read(limit=2, before_id=messages[0]["id"]))["messages"]:
        assert "open_from" not in page
        messages = page["messages"] + messages

    turn = ["ask", "part 1", "steer 1", "part 2", "steer 2", "reply"]
    assert _texts_of(messages) == ["old", "old reply", *turn]
    assert messages == chat.read()["messages"]


def test_the_older_of_two_running_turns_decides_what_is_read_again(open_chat: Callable[[bool], _OpenChat]) -> None:
    """The reply of the older turn takes its place before the newer turn, whichever ends first."""
    chat = open_chat(False)
    first, second = chat.send("ask A"), chat.send("ask B")
    assert chat.read(limit=2)["open_from"] == first

    chat.end(first, "reply A", idle=False)
    messages, still_open = chat.read_again(first)
    assert still_open == second
    assert _texts_of(messages)[-3:] == ["ask A", "reply A", "ask B"]

    chat.end(second, "reply B")
    messages, still_open = chat.read_again(second)
    assert still_open is None
    assert _texts_of(messages)[-2:] == ["ask B", "reply B"]


def test_a_turn_whose_process_died_does_not_keep_a_page_open(open_chat: Callable[[bool], _OpenChat]) -> None:
    """Its mark stays on its message, so the age of the chat's heartbeat decides."""
    chat = open_chat(False)
    asked = chat.send("ask")
    now = datetime.now(UTC)
    # An overlapped turn that ended leaves no state and a later time, because the other one may still run.
    _set_row(chat.store, chat.chat, activity=None, activity_at=now + timedelta(seconds=60))
    assert chat.read(limit=2)["open_from"] == asked

    _set_row(chat.store, chat.chat, activity="working", activity_at=now - timedelta(seconds=120))
    assert "open_from" not in chat.read(limit=2)


def test_a_lost_script_keeps_the_page_open_until_it_comes_back(open_chat: Callable[[bool], _OpenChat]) -> None:
    """Its calls come back at their old time, once no subagent and no later turn runs, whichever ends last."""
    chat = open_chat(False)
    asked = chat.send("ask")
    now = datetime.now(UTC)
    with chat.store._session_factory() as session:
        session.add(
            AgentCodeCallModel(
                conversation_id=chat.chat,
                run_id="code-1",
                seq=1,
                title="Write files",
                tool="write_workspace_file",
                arguments={"path": "a.txt"},
                status="ok",
                created_at=now,
            )
        )
        session.commit()
    # The turn's process died, while a subagent of the reply before it works.
    _end_turn_mark(chat.store, asked)
    chat.beat("old reply", now)
    later = chat.send("next")
    assert chat.read(limit=2)["open_from"] < asked
    chat.beat("old reply", None)
    # The later turn still runs, so nothing came back yet.
    assert chat.read(limit=2)["open_from"] == asked
    chat.end(later, "next reply")

    messages, still_open = chat.read_again(asked)
    assert still_open is None
    assert _texts_of(messages)[-4:] == ["ask", "", "next", "next reply"]
    assert messages == chat.read()["messages"][-len(messages) :]


def test_a_reply_whose_subagent_works_keeps_its_page_open(open_chat: Callable[[bool], _OpenChat]) -> None:
    """The subagent's end changes the stored reply, also when newer turns ran since then."""
    chat = open_chat(True)
    first = chat.send("ask")
    chat.end(first, "reply")
    chat.beat("reply", datetime.now(UTC))
    chat.end(chat.send("next"), "next reply")
    assert chat.read(limit=1)["open_from"] == first
    assert "open_from" not in chat.read()

    # Its process died: from then on each read shows a lost end.
    chat.beat("reply", datetime.now(UTC) - timedelta(days=1))
    assert "open_from" not in chat.read(limit=1)


@pytest.mark.parametrize("ends", ["before", "after"])
def test_a_turn_that_ends_during_a_read_leaves_no_old_page_without_a_sign(
    open_chat: Callable[[bool], _OpenChat], monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """A page either has the whole reply, or an ``open_from`` that tells the client to read it again.

    Args:
        open_chat: Makes the chat.
        monkeypatch: Ends the turn next to the read of the running turns.
        ends: On which side of that read the turn ends.
    """
    chat = open_chat(False)
    asked = chat.send("ask")
    steers = (chat.send("steer 1", steer=True), chat.send("steer 2", steer=True))
    find = agent_history._open_from

    def race(*args: Any) -> int | None:
        """End the turn just before or just after the read of the running turns.

        Args:
            *args: The arguments of the read.

        Returns:
            What the read found.
        """
        if ends == "before":
            chat.end(asked, "reply", steers)
        found = find(*args)
        if ends == "after":
            chat.end(asked, "reply", steers)
        return found

    monkeypatch.setattr(agent_history, "_open_from", race)
    page = chat.read(limit=3)

    assert page.get("open_from") == (None if ends == "before" else asked)
    assert _texts_of(page["messages"]) == ["part 2", "steer 2", "reply"]
