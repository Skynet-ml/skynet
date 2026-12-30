"""Tests for chat sharing: owner-only management, the read-only view, fork and editor turns.

Mounts the chat sharing router on one in-memory SQLite store and switches the
acting user per client, so one store backs the owner and the people they
share with.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator, MutableMapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...service_gateway.agents import chat_storage_hold
from ...service_gateway.agents.chat_storage_hold import PaidSnapshots
from ...service_gateway.agents.chat_workspace import RepoChoice, SavedWorkspace, SupersededError, WorkspaceStore
from ...service_gateway.agents.generalist import ASK_USER_TOOL
from ...service_gateway.tests.chat_shell_box import FolderSnapshots, fund, open_holds, wallet_charges
from ...storage.models import (
    AgentCodeStateModel,
    AgentConversationModel,
    AgentMessageModel,
    AgentScratchFileModel,
    Base,
    ChatMediaModel,
    ChatShareLinkModel,
    ChatWorkspaceModel,
    ExecutionOperationModel,
    TreeObjectModel,
)
from ...storage.object_store import LocalObjectStore
from ...storage.remote import RemoteDBJobStore
from ...storage.tree_store import TreeEntry, TreeStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_share as chat_share_mod
from ..routers import generalist_agent as agent_mod
from ..routers._chat_window import stored_window
from ..routers.agent_history import create_agent_history_router
from ..routers.chat_media import create_chat_media_router
from ..routers.chat_share import create_chat_share_router
from ..routers.generalist_agent import _ensure_conversation, _turn_owner
from .message_reads import message_reads

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_CAROL = AuthenticatedUser(username="carol", role="user", groups=())
_ADMIN = AuthenticatedUser(username="root", role="admin", groups=())


@pytest.fixture(autouse=True)
def stopped_runners(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each chat whose sandbox the share router stops, and stop none.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The chat ids, in call order.
    """
    stopped: list[str] = []
    monkeypatch.setattr(
        chat_share_mod, "stop_chat_runner", lambda conversation_id, _owner=None: stopped.append(conversation_id)
    )
    return stopped


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store for chat-sharing tests (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def _client(store: _MemStore, user: AuthenticatedUser) -> TestClient:
    """Build a client over the chat share router, authed as ``user``.

    Args:
        store: Backing store.
        user: Identity the auth dependency resolves to.

    Returns:
        A test client whose ``DomainError``s render the production ``code`` envelope.
    """
    app = FastAPI()
    app.include_router(create_chat_share_router(job_store=store))
    app.include_router(create_agent_history_router(job_store=store))
    app.include_router(create_chat_media_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: user

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    return TestClient(app)


def _chat(store: _MemStore, owner: str = "alice") -> str:
    """Save a two-turn chat with one scratch file and a repository binding.

    Args:
        store: Backing store.
        owner: The chat owner's username.

    Returns:
        The chat id.
    """
    now = datetime.now(UTC)
    with Session(store.engine) as session:
        session.add(
            AgentConversationModel(
                id="c1",
                username=owner,
                title="Plan",
                pinned=True,
                repo_provider="github",
                repository="alice/private",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add_all(
            [
                AgentMessageModel(conversation_id="c1", role="user", content="hi", created_at=now),
                AgentMessageModel(
                    conversation_id="c1",
                    role="assistant",
                    content="hello",
                    router_metadata={"stats": {"cents": 3}, "plan": "p"},
                    created_at=now,
                ),
                AgentScratchFileModel(conversation_id="c1", path="notes.md", content="x", updated_at=now),
            ]
        )
        session.commit()
    return "c1"


def _share_anyone(owner: TestClient, chat_id: str) -> str:
    """Turn on the anyone-with-link policy and return the token.

    Args:
        owner: Owner client.
        chat_id: Chat to share.

    Returns:
        The share token.
    """
    resp = owner.put(f"/agent/conversations/{chat_id}/sharing", json={"general_access": "anyone"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["share_path"] == f"/chat/share/{body['token']}"
    return body["token"]


def test_only_the_owner_manages_sharing() -> None:
    """A stranger gets 404 and a member gets 403 on the management routes."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    assert bob.get(f"/agent/conversations/{chat_id}/sharing").status_code == 404
    resp = alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "Bob", "role": "viewer"})
    assert resp.json()["members"] == [{"username": "bob", "role": "viewer"}]
    assert bob.get(f"/agent/conversations/{chat_id}/sharing").json()["code"] == "agent.conversation.forbidden"
    resp = alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "alice", "role": "viewer"})
    assert resp.json()["code"] == "chat.share.cannot_grant_self"


def test_restricted_link_needs_an_invite() -> None:
    """A restricted link reads for an invited member only, and hides private state."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    alice.put(f"/agent/conversations/{chat_id}/sharing", json={"general_access": "restricted"})
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    assert carol.get(f"/agent/share/{token}").json()["code"] == "chat.share.not_found"
    body = bob.get(f"/agent/share/{token}").json()
    assert body["role"] == "editor"
    assert body["owner"] == "alice"
    assert [m["content"] for m in body["conversation"]["messages"]] == ["hi", "hello"]
    assert body["conversation"]["workspace"] is None
    assert body["conversation"]["pane_tabs"] is None


def test_fork_copies_turns_and_drops_the_binding() -> None:
    """A fork belongs to the caller, keeps turns, and drops the repo, cost and hidden scratch files."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    with Session(store.engine) as session:
        session.add(AgentCodeStateModel(conversation_id=chat_id, name="", key="k", data=b"alice"))
        session.commit()
    resp = carol.post(f"/agent/share/{token}/fork")
    assert resp.status_code == 200, resp.text
    fork_id = resp.json()["id"]
    assert fork_id != chat_id
    assert resp.json()["workspace"] is None
    with Session(store.engine) as session:
        assert session.scalars(select(AgentCodeStateModel.conversation_id)).all() == [chat_id]
        row = session.get(AgentConversationModel, fork_id)
        assert row is not None
        assert row.username == "carol"
        assert not row.pinned
        metas = session.scalars(
            select(AgentMessageModel.router_metadata).where(AgentMessageModel.conversation_id == fork_id)
        ).all()
        assert {"plan": "p"} in metas
        paths = session.scalars(
            select(AgentScratchFileModel.path).where(AgentScratchFileModel.conversation_id == fork_id)
        ).all()
        assert paths == []


def test_a_shared_chat_does_not_name_the_chat_that_it_is_a_fork_of() -> None:
    """Another person sees no source of the owner's fork, and a fork of a shared chat names none of the owner's chats."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    fork_id = alice.post(f"/agent/conversations/{chat_id}/fork", json={"user_turns": 1}).json()["id"]
    assert alice.get(f"/agent/conversations/{fork_id}").json()["forked_from"]["id"] == chat_id
    token = _share_anyone(alice, fork_id)
    assert f'"{chat_id}"' not in carol.get(f"/agent/share/{token}").text
    copy = carol.post(f"/agent/share/{token}/fork")
    assert copy.status_code == 200, copy.text
    detail = carol.get(f"/agent/conversations/{copy.json()['id']}").text
    assert f'"{chat_id}"' not in detail
    assert fork_id not in detail


def test_a_shared_chat_shows_no_connector_that_its_text_does_not_name() -> None:
    """A plain word such as "search" must not show another user the owner's connector, also not in a fork."""
    store = _MemStore()
    chat_id = _chat(store)
    with Session(store.engine) as session:
        session.add(
            AgentMessageModel(
                conversation_id=chat_id,
                role="assistant",
                content="I did a search, then `mcp__web__fetch_page`.",
                router_metadata={
                    "cli_tools": ["mcp__payroll__search", "mcp__web__fetch_page"],
                    "tools_user": "alice",
                },
                created_at=datetime.now(UTC),
            )
        )
        session.commit()
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    every, named = ["mcp__payroll__search", "mcp__web__fetch_page"], ["mcp__web__fetch_page"]
    assert alice.get(f"/agent/conversations/{chat_id}").json()["tool_names"] == every
    assert alice.get(f"/agent/share/{token}").json()["conversation"]["tool_names"] == every
    assert bob.get(f"/agent/conversations/{chat_id}").json()["tool_names"] == named
    assert carol.get(f"/agent/share/{token}").json()["conversation"]["tool_names"] == named
    fork_id = carol.post(f"/agent/share/{token}/fork").json()["id"]
    assert carol.get(f"/agent/conversations/{fork_id}").json()["tool_names"] == named


def test_chat_views_and_forks_do_not_read_the_training_columns() -> None:
    """These columns can hold several KB for each reply, and no view or fork uses them."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    training = {
        "wizard_state_before": {"step": 1},
        "wizard_state_after": {"step": 2},
        "tool_schema_hashes": {"read_file": "h"},
    }
    with Session(store.engine) as session:
        session.execute(
            update(AgentMessageModel)
            .where(AgentMessageModel.role == "assistant")
            .values(content="hello read_file", allowed_tools=["read_file"], **training)
        )
        session.commit()
    reads: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Keep each read of whole chat messages.

        Args:
            _conn: The connection (unused).
            _cursor: The cursor (unused).
            statement: The SQL text.
            _rest: The other event arguments (unused).
        """
        if statement.startswith("SELECT") and "agent_messages.tool_calls" in statement:
            reads.append(statement)

    event.listen(store.engine, "before_cursor_execute", record)
    opened = alice.get(f"/agent/conversations/{chat_id}").json()
    shared = carol.get(f"/agent/share/{token}").json()["conversation"]
    own_fork = alice.post(f"/agent/conversations/{chat_id}/fork", json={"user_turns": 1}).json()["id"]
    shared_fork = carol.post(f"/agent/share/{token}/fork").json()["id"]
    with Session(store.engine) as session:
        window, _summary = stored_window(session, chat_id)
    event.remove(store.engine, "before_cursor_execute", record)

    assert len(reads) == 5
    assert not [name for name in training for statement in reads if name in statement]
    texts = ["hi", "hello read_file"]
    assert [turn["content"] for turn in window] == texts
    for detail in (opened, shared):
        assert [message["content"] for message in detail["messages"]] == texts
        assert detail["tool_names"] == ["read_file"]
    for reader, fork_id in ((alice, own_fork), (carol, shared_fork)):
        copy = reader.get(f"/agent/conversations/{fork_id}").json()
        assert [message["content"] for message in copy["messages"]] == texts


def test_a_fork_keeps_the_question_of_its_last_reply() -> None:
    """A fork whose last copied reply asks a question waits on it, as the app shows it."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    plain = carol.post(f"/agent/share/{_share_anyone(alice, chat_id)}/fork").json()
    assert plain["activity"] == "idle"
    _set_question(store, chat_id)
    asking = carol.post(f"/agent/share/{_share_anyone(alice, chat_id)}/fork").json()
    assert asking["activity"] == "waiting"
    assert _activity(store, asking["id"])[0] == "question"


def test_chat_link_grants_only_viewer() -> None:
    """An anyone link may not grant editor, so a link visitor gets the read-only view."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    resp = alice.put(
        f"/agent/conversations/{chat_id}/sharing", json={"general_access": "anyone", "general_role": "editor"}
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "share.invalid_role"
    assert alice.get(f"/agent/conversations/{chat_id}/sharing").json()["general_role"] == "viewer"
    assert carol.get(f"/agent/share/{token}").json()["role"] == "viewer"
    assert carol.get(f"/agent/conversations/{chat_id}").status_code == 403


def test_an_old_editor_link_becomes_viewer_when_only_the_role_changes() -> None:
    """A stored editor link takes the viewer role although its access stays the same (SCH-r-1)."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    _share_anyone(alice, chat_id)
    with Session(store.engine) as session:
        session.execute(update(ChatShareLinkModel).values(general_role="editor"))
        session.commit()
    resp = alice.put(
        f"/agent/conversations/{chat_id}/sharing", json={"general_access": "anyone", "general_role": "viewer"}
    )
    assert resp.status_code == 200
    assert resp.json()["general_role"] == "viewer"
    with Session(store.engine) as session:
        assert session.scalars(select(ChatShareLinkModel.general_role)).all() == ["viewer"]


def test_share_view_reports_editor_only_when_the_caller_may_continue() -> None:
    """An admin and a link visitor get viewer; a named editor and the owner may continue."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    admin = _client(store, _ADMIN)
    token = _share_anyone(alice, chat_id)
    with Session(store.engine) as session:
        session.execute(update(ChatShareLinkModel).values(general_role="editor"))
        session.commit()
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    assert admin.get(f"/agent/share/{token}").json()["role"] == "viewer"
    assert admin.get(f"/agent/conversations/{chat_id}").status_code == 403
    assert carol.get(f"/agent/share/{token}").json()["role"] == "viewer"
    assert bob.get(f"/agent/share/{token}").json()["role"] == "editor"
    assert bob.get(f"/agent/conversations/{chat_id}").status_code == 200
    assert alice.get(f"/agent/share/{token}").json()["role"] == "owner"


def test_editor_gets_no_owner_workspace_or_pane_tabs() -> None:
    """A named editor opens the real chat without the owner's binding or saved tabs."""
    store = _MemStore()
    chat_id = _chat(store)
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        row.pane_tabs = {"tabs": [{"id": "d1", "kind": "data", "ref": "/Users/alice/private"}]}
        session.commit()
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    owner_view = alice.get(f"/agent/conversations/{chat_id}").json()
    assert owner_view["workspace"] is not None
    assert owner_view["pane_tabs"] is not None
    assert owner_view["owned"] is True
    editor_view = bob.get(f"/agent/conversations/{chat_id}").json()
    assert editor_view["workspace"] is None
    assert editor_view["pane_tabs"] is None
    assert editor_view["owned"] is False
    assert [m["content"] for m in editor_view["messages"]] == ["hi", "hello"]


def test_only_the_owner_gets_the_setup_output() -> None:
    """A failed setup's output stays with the owner: no editor and no link reader gets it."""
    store = _MemStore()
    chat_id = _chat(store)
    steps = [{"id": "setup", "state": "failed", "problem": "private-package not found"}]
    with Session(store.engine) as session:
        session.query(AgentMessageModel).filter_by(role="user").one().router_metadata = {"start_steps": steps}
        session.commit()
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    token = _share_anyone(alice, chat_id)

    assert alice.get(f"/agent/conversations/{chat_id}").json()["messages"][0]["start_steps"] == steps
    for answer in (
        bob.get(f"/agent/conversations/{chat_id}"),
        carol.get(f"/agent/share/{token}"),
        alice.get(f"/agent/share/{token}"),
    ):
        assert answer.status_code == 200, answer.text
        assert "hello" in answer.text
        assert "private-package" not in answer.text


def test_revoking_the_link_and_removing_members() -> None:
    """Restricting the link and removing a grant both close access."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    assert carol.get(f"/agent/share/{token}").json()["role"] == "viewer"
    alice.put(f"/agent/conversations/{chat_id}/sharing", json={"general_access": "restricted"})
    assert carol.get(f"/agent/share/{token}").status_code == 404
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "carol", "role": "viewer"})
    assert alice.delete(f"/agent/conversations/{chat_id}/sharing/members/carol").json()["members"] == []
    assert carol.get(f"/agent/share/{token}").status_code == 404
    resp = alice.delete(f"/agent/conversations/{chat_id}/sharing/members/carol")
    assert resp.json()["code"] == "chat.share.member_not_found"


def test_transfer_moves_ownership() -> None:
    """Transfer makes the member the owner and demotes the old owner to editor."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    resp = alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner"] == "bob"
    assert resp.json()["members"] == [{"username": "alice", "role": "editor"}]
    assert bob.get(f"/agent/conversations/{chat_id}/sharing").status_code == 200
    assert alice.get(f"/agent/conversations/{chat_id}/sharing").status_code == 403


def _other_writers(store: _MemStore, chat_id: str) -> bool:
    """Read whether a chat can hold messages of a person other than its owner.

    Args:
        store: Backing store.
        chat_id: The chat.

    Returns:
        The chat's permanent mark.
    """
    with Session(store.engine) as session:
        return session.get_one(AgentConversationModel, chat_id).had_other_writers


@pytest.mark.parametrize("first_role", ["editor", "viewer"])
def test_a_chat_that_had_an_editor_stays_marked_after_the_removal(first_role: str) -> None:
    """The editor's messages stay in the chat, so the mark outlives the grant; a viewer leaves none."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    members = f"/agent/conversations/{chat_id}/sharing/members"

    alice.post(members, json={"username": "bob", "role": first_role})
    assert _other_writers(store, chat_id) is (first_role == "editor")
    assert alice.patch(f"{members}/bob", json={"role": "editor"}).status_code == 200
    assert alice.patch(f"{members}/bob", json={"role": "viewer"}).status_code == 200
    assert alice.delete(f"{members}/bob").status_code == 200

    assert _other_writers(store, chat_id)


def test_an_invite_that_changes_a_viewer_to_editor_marks_the_chat() -> None:
    """A second invite of the same person replaces the role."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    for role in ("viewer", "editor"):
        alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": role})
        assert _other_writers(store, chat_id) is (role == "editor")


def test_a_transferred_chat_stays_marked_after_the_old_owner_goes() -> None:
    """The new owner's chat holds the old owner's messages."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
    assert bob.delete(f"/agent/conversations/{chat_id}/sharing/members/alice").status_code == 200

    assert _other_writers(store, chat_id)


def test_a_fork_keeps_whether_another_person_wrote_in_it() -> None:
    """A copy of another person's chat is marked; a copy of the own chat is as its source."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    own_fork = f"/agent/conversations/{chat_id}/fork"

    assert _other_writers(store, carol.post(f"/agent/share/{token}/fork").json()["id"])
    assert not _other_writers(store, alice.post(f"/agent/share/{token}/fork").json()["id"])
    assert not _other_writers(store, alice.post(own_fork, json={"user_turns": 1}).json()["id"])

    member = f"/agent/conversations/{chat_id}/sharing/members"
    alice.post(member, json={"username": "bob", "role": "editor"})
    alice.delete(f"{member}/bob")
    assert _other_writers(store, alice.post(f"/agent/share/{token}/fork").json()["id"])
    assert _other_writers(store, alice.post(own_fork, json={"user_turns": 1}).json()["id"])


def test_transfer_drops_the_old_owner_environment() -> None:
    """Transfer clears the binding and the pane tabs, and deletes the scratch files and the script state."""
    store = _MemStore()
    chat_id = _chat(store)
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        row.repo_path = "/Users/alice/private"
        row.repo_branch = "dev"
        row.environment_id = "alice-env"
        row.extra_repositories = [{"repository": "alice/added", "repo_branch": None}]
        row.pane_tabs = {"tabs": [{"id": "d1", "kind": "data", "ref": "/Users/alice/private"}]}
        session.add(AgentCodeStateModel(conversation_id=chat_id, name="", key="k", data=b"alice"))
        session.commit()
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert (row.repo_provider, row.repository, row.repo_path, row.repo_branch, row.pane_tabs) == (
            None,
            None,
            None,
            None,
            None,
        )
        assert row.environment_id is None
        assert row.extra_repositories is None
        paths = session.scalars(
            select(AgentScratchFileModel.path).where(AgentScratchFileModel.conversation_id == chat_id)
        ).all()
        assert paths == []
        assert session.scalars(select(AgentCodeStateModel.name)).all() == []
    body = bob.get(f"/agent/conversations/{chat_id}").json()
    assert body["workspace"] is None
    assert body["pane_tabs"] is None


def test_transfer_drops_connectors_that_the_text_does_not_name() -> None:
    """The new owner sees no connector of the old owner that only a plain word matches."""
    store = _MemStore()
    chat_id = _chat(store)
    every = ["mcp__payroll__search", "mcp__web__fetch_page", "read_file"]
    with Session(store.engine) as session:
        session.add(
            AgentMessageModel(
                conversation_id=chat_id,
                role="assistant",
                content="I did a search, then `mcp__web__fetch_page`.",
                allowed_tools=every,
                router_metadata={"cli_tools": every, "plan": "p", "tools_user": "alice"},
                created_at=datetime.now(UTC),
            )
        )
        session.commit()
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert bob.get(f"/agent/conversations/{chat_id}").json()["tool_names"] == ["mcp__web__fetch_page"]
    kept = ["mcp__web__fetch_page", "read_file"]
    with Session(store.engine) as session:
        row = session.scalars(select(AgentMessageModel).where(AgentMessageModel.allowed_tools.is_not(None))).all()[-1]
        assert row.allowed_tools == kept
        assert row.router_metadata == {"cli_tools": kept, "plan": "p"}


@pytest.mark.parametrize("mark", [{}, {"tools_user": "alice"}])
def test_an_owner_sees_no_connector_of_another_user(mark: dict[str, str]) -> None:
    """A chat transferred before the transfer dropped names still hides the old owner's connector.

    Args:
        mark: The turn's user, which rows from before the mark do not have.
    """
    store = _MemStore()
    chat_id = _chat(store)
    every = ["mcp__payroll__search", "mcp__web__fetch_page"]
    with Session(store.engine) as session:
        session.add(
            AgentMessageModel(
                conversation_id=chat_id,
                role="assistant",
                content="I did a search, then `mcp__web__fetch_page`.",
                allowed_tools=every,
                router_metadata={"cli_tools": every, **mark},
                created_at=datetime.now(UTC),
            )
        )
        session.execute(
            update(AgentConversationModel).where(AgentConversationModel.id == chat_id).values(username="bob")
        )
        session.commit()
    names = _client(store, _BOB).get(f"/agent/conversations/{chat_id}").json()["tool_names"]
    assert names == ["mcp__web__fetch_page"]


_OWN_STATS = {
    "duration_ms": 900,
    "input_tokens": 12,
    "cents": 3,
    "own_key_usd": 0.02,
    "cost_partial": False,
    "account": {"kind": "own_key", "provider": "openai", "label": "Work key"},
}
_PUBLIC_STATS = {"duration_ms": 900, "input_tokens": 12, "private": True}


def _set_stats(store: _MemStore, chat_id: str) -> None:
    """Store a turn's full details, a compaction and a side cost on every reply of the chat.

    Args:
        store: The test store.
        chat_id: The chat.
    """
    with Session(store.engine) as session:
        for row in session.scalars(
            select(AgentMessageModel).where(
                AgentMessageModel.conversation_id == chat_id, AgentMessageModel.role == "assistant"
            )
        ):
            row.router_metadata = {"stats": _OWN_STATS, "side_cents": 4, "compaction": {"cents": 5, "summary": "s"}}
        session.commit()


def test_only_the_owner_sees_the_account_and_the_cost_of_a_turn() -> None:
    """A viewer and an editor get the tokens and times, and a mark instead of the account and the cost (SKY-1443)."""
    store = _MemStore()
    chat_id = _chat(store)
    _set_stats(store, chat_id)
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})

    chats = [
        carol.get(f"/agent/share/{token}").json()["conversation"],
        bob.get(f"/agent/share/{token}").json()["conversation"],
        bob.get(f"/agent/conversations/{chat_id}").json(),
    ]
    for chat in chats:
        reply = next(m for m in chat["messages"] if m["role"] == "assistant")
        assert reply["stats"] == {"duration_ms": 900, "input_tokens": 12, "private": True}
        assert (reply["side_cents"], reply["compaction"]["cents"]) == (None, None)
        assert "Work key" not in str(chat)

    for chat in (
        alice.get(f"/agent/share/{token}").json()["conversation"],
        alice.get(f"/agent/conversations/{chat_id}").json(),
    ):
        reply = next(m for m in chat["messages"] if m["role"] == "assistant")
        assert reply["stats"] == _OWN_STATS
        assert (reply["side_cents"], reply["compaction"]["cents"]) == (4, 5)


def test_transfer_drops_the_old_owner_account_and_cost() -> None:
    """The new owner keeps a turn's tokens and times, but not the old owner's account and costs (SKY-1443)."""
    store = _MemStore()
    chat_id = _chat(store)
    _set_stats(store, chat_id)
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    chat = bob.get(f"/agent/conversations/{chat_id}").json()
    reply = next(m for m in chat["messages"] if m["role"] == "assistant")
    assert reply["stats"] == _PUBLIC_STATS
    assert (reply["side_cents"], reply["compaction"]) == (None, {"cents": None, "summary": "s"})


@pytest.mark.parametrize("transferred", [True, False])
async def test_late_stats_never_bring_back_what_a_transfer_removed(
    monkeypatch: pytest.MonkeyPatch, transferred: bool
) -> None:
    """The chat is idle after ``done``, so a transfer can come before the turn's late stats are saved (SKY-1443).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        transferred: Whether the chat moves to bob between ``done`` and the late stats.
    """
    overlap = _Overlap(monkeypatch)

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """End the turn, then report the usage of a late label.

        Yields:
            The turn's events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Done."}}
        yield {"event": "done", "data": {"assistant_message": "Done.", "stats": _OWN_STATS}}
        if transferred:
            assert await overlap.transfer() == 200
        yield {"event": "turn_stats", "data": {"stats": {**_OWN_STATS, "input_tokens": 20}}}

    async for _ in overlap.turn(turn(), await overlap.claim()):
        pass

    reader = _client(overlap.store, _BOB if transferred else _ALICE)
    stats = reader.get(f"/agent/conversations/{overlap.chat_id}").json()["messages"][-1]["stats"]
    assert stats == {**(_PUBLIC_STATS if transferred else _OWN_STATS), "input_tokens": 20}


async def test_a_reply_first_saved_after_a_transfer_keeps_nothing_private(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn whose heartbeat is stale does not stop a transfer, and can still save its reply later (SKY-1443).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    overlap = _Overlap(monkeypatch)

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Miss the heartbeats, lose the chat to bob, then end.

        Yields:
            The turn's events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Done."}}
        with overlap.lock, Session(overlap.store.engine) as session:
            session.execute(
                update(AgentConversationModel)
                .where(AgentConversationModel.id == overlap.chat_id)
                .values(activity_at=datetime.now(UTC) - timedelta(seconds=100))
            )
            session.commit()
        assert await overlap.transfer() == 200
        yield {"event": "done", "data": {"assistant_message": "Done.", "stats": _OWN_STATS}}

    async for _ in overlap.turn(turn(), await overlap.claim()):
        pass

    chat = _client(overlap.store, _BOB).get(f"/agent/conversations/{overlap.chat_id}").json()
    assert chat["messages"][-1]["content"] == "Done."
    assert chat["messages"][-1]["stats"] == _PUBLIC_STATS


async def test_an_editors_turn_stores_nothing_private(monkeypatch: pytest.MonkeyPatch) -> None:
    """The editor sees the own account and cost live, and the chat owner never gets them (SKY-1443).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    overlap = _Overlap(monkeypatch)
    overlap.alice.post(
        f"/agent/conversations/{overlap.chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """End the turn, then report the usage of a late label.

        Yields:
            The turn's events.
        """
        yield {"event": "message_patch", "data": {"chunk": "Done."}}
        yield {"event": "done", "data": {"assistant_message": "Done.", "stats": _OWN_STATS}}
        yield {"event": "turn_stats", "data": {"stats": _OWN_STATS}}

    claim = _turn_owner(overlap.store, overlap.chat_id, "bob", False)
    live = [event async for event in overlap.turn(turn(), claim, sender="bob")]
    assert [e["data"]["stats"] for e in live if e["event"] in ("done", "turn_stats")] == [_OWN_STATS, _OWN_STATS]

    with Session(overlap.store.engine) as session:
        asked = session.scalars(
            select(AgentMessageModel.id).where(
                AgentMessageModel.conversation_id == overlap.chat_id, AgentMessageModel.role == "user"
            )
        ).first()
    agent_mod._save_compaction(overlap.store, overlap.chat_id, "bob", asked, {"summary": "s", "cents": 5})
    agent_mod._add_side_cents(overlap.store, overlap.chat_id, "bob", 4)

    for reader in (_ALICE, _BOB):
        messages = _client(overlap.store, reader).get(f"/agent/conversations/{overlap.chat_id}").json()["messages"]
        assert messages[-1]["stats"] == _PUBLIC_STATS
        assert messages[-1]["side_cents"] is None
        assert [m["compaction"] for m in messages if m["compaction"]] == [{"summary": "s", "cents": None}]


def test_transfer_locks_the_messages_that_it_rewrites() -> None:
    """The transfer rewrites whole metadata values, so a save of a late label must wait for it."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    with message_reads() as reads:
        assert (
            alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
        )
    assert any(lock and fresh for lock, fresh in reads)


def test_transfer_stops_the_chat_sandbox(stopped_runners: list[str]) -> None:
    """Transfer stops the cached sandbox, so the new owner's turn gets a new box.

    Args:
        stopped_runners: The chats whose sandbox the router stopped.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert stopped_runners == []
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert stopped_runners == [chat_id]


def test_transfer_deletes_the_saved_repository_files(
    monkeypatch: pytest.MonkeyPatch, stopped_runners: list[str], tmp_path: Path
) -> None:
    """The new owner gets nothing of the old owner's repository copy: no state, no files, no sandbox image.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        stopped_runners: The chats whose sandbox the router stopped.
        tmp_path: Pytest's temporary folder.
    """
    dropped: list[tuple[list[dict[str, Any]], list[str]]] = []
    monkeypatch.setattr(
        chat_share_mod, "drop_snapshots", lambda images, _keeper: dropped.append((images, list(stopped_runners)))
    )
    store = _MemStore()
    chat_id = _chat(store)
    objects = LocalObjectStore(tmp_path)
    mine = WorkspaceStore(store.engine, objects, "alice", chat_id)
    choice = RepoChoice("acme/shop", "dev", "ok", commit="c" * 40)
    saved = mine.claim(choice, "box")

    def write(trees: TreeStore) -> tuple[SavedWorkspace, set[str]]:
        """Store one file.

        Args:
            trees: The tree store.

        Returns:
            The new state and its objects.
        """
        blob = trees.put_blob(saved.id, b"private")
        tree = trees.put_tree(saved.id, [TreeEntry("a.txt", "file", blob)])
        return replace(saved, tree_id=tree), {blob, tree}

    mine.save(saved, "box", write, list)
    mine.set_snapshot(saved.id, "box", {"id": "snap"})
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert WorkspaceStore(store.engine, objects, "bob", chat_id).load("acme/shop", "dev") is None
    with Session(store.engine) as session:
        assert session.scalars(select(ChatWorkspaceModel)).all() == []
        assert session.scalars(select(TreeObjectModel)).all() == []
    assert dropped == [([{"id": "snap"}], [chat_id])]
    with pytest.raises(SupersededError):
        mine.set_snapshot(saved.id, "box", {"id": "late"})


@pytest.mark.parametrize("end", ["delete", "bulk delete", "transfer"])
def test_the_owner_stops_paying_for_the_image_of_a_chat_that_goes(
    end: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The image goes, its used storage is charged once to the owner who had it, and nobody else pays.

    Args:
        end: How the owner gives the chat up.
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Pytest's temporary folder.
    """
    images = FolderSnapshots(tmp_path / "images")
    image = images.root / "snap-1"
    image.mkdir(parents=True)
    monkeypatch.setattr(chat_storage_hold, "VercelSnapshots", lambda: images)
    store = _MemStore()
    # The image goes in a thread, which needs its own connection.
    store._engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(store._engine)
    store._session_factory = sessionmaker(bind=store._engine)
    for name in ("alice", "bob"):
        fund(store.engine, 1_000, name)
    chat_id = _chat(store)
    PaidSnapshots(store.engine, "alice", images)._hold({"id": "snap-1", "builder": "box"}, 100_000_000_000)
    with Session(store.engine) as session:
        session.add(
            ChatWorkspaceModel(
                id="ws",
                conversation_id=chat_id,
                repository="acme/shop",
                ref="dev",
                commit="c",
                snapshot={"id": "snap-1"},
            )
        )
        session.execute(update(ExecutionOperationModel).values(dispatched_at=datetime.now(UTC) - timedelta(days=7)))
        session.commit()
    alice = _client(store, _ALICE)
    if end == "delete":
        assert alice.delete(f"/agent/conversations/{chat_id}").status_code == 204
    elif end == "bulk delete":
        assert alice.post("/agent/conversations/bulk-delete", json={"ids": [chat_id]}).status_code == 200
    else:
        alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
        moved = alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
        assert moved.status_code == 200
    for thread in threading.enumerate():
        if thread.name == "chat-snapshot-delete":
            thread.join()

    assert not image.exists()
    assert open_holds(store.engine) == 0
    assert len(wallet_charges(store.engine)) == 1
    assert wallet_charges(store.engine, "bob") == []


@pytest.mark.parametrize("activity", ["working", "approval"])
def test_transfer_refuses_while_a_turn_runs(activity: str, stopped_runners: list[str]) -> None:
    """A chat with a live turn keeps its owner and its files; a stale turn does not block.

    Args:
        activity: The running turn's state.
        stopped_runners: The chats whose sandbox the router stopped.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    with Session(store.engine) as session:
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == chat_id)
            .values(activity=activity, activity_at=datetime.now(UTC))
        )
        session.commit()
    resp = alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "chat.share.transfer_busy"
    assert stopped_runners == []
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert row.username == "alice"
        assert session.scalars(select(AgentScratchFileModel.path)).all() == ["notes.md"]
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == chat_id)
            .values(activity_at=datetime.now(UTC) - timedelta(hours=1))
        )
        session.commit()
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200


def test_a_turn_that_read_the_owner_blocks_a_transfer(stopped_runners: list[str]) -> None:
    """A turn marks the chat working when it reads the owner, so a transfer after that read gets 409.

    Args:
        stopped_runners: The chats whose sandbox the router stopped.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    claim = _turn_owner(store, chat_id, "alice", False)
    assert claim.owner == "alice"
    assert claim.beat is not None
    resp = alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "chat.share.transfer_busy"
    assert stopped_runners == []
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert row.username == "alice"


def test_a_turn_that_stops_early_releases_its_mark() -> None:
    """A turn that stops before it streams puts back the activity it replaced, so a transfer passes."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    _set_question(store, chat_id)
    claim = _turn_owner(store, chat_id, "alice", False)
    agent_mod._release_turn_claim(store, chat_id, claim)
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert row.activity == "question"
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200


def test_a_turn_after_a_transfer_uses_the_new_owner() -> None:
    """A turn that starts after a transfer reads the new owner, so the old owner's turn is a guest turn."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert _turn_owner(store, chat_id, "alice", False).owner == "bob"
    assert _turn_owner(store, chat_id, "bob", False).owner == "bob"


def test_shared_with_me_lists_a_chat_once_with_two_live_links() -> None:
    """A second live link (a double-click race) lists the chat once, under the newest link."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob = _client(store, _ALICE), _client(store, _BOB)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    with Session(store.engine) as session:
        session.add(
            ChatShareLinkModel(
                token="second",
                conversation_id=chat_id,
                created_by="alice",
                created_at=datetime.now(UTC) + timedelta(minutes=1),
                general_access="restricted",
                general_role="viewer",
            )
        )
        session.commit()
    items = bob.get("/agent/shared-with-me").json()
    assert [(i["conversation_id"], i["token"]) for i in items] == [(chat_id, "second")]
    assert alice.get(f"/agent/conversations/{chat_id}/sharing").json()["token"] == "second"


def _add_media(store: _MemStore, media_id: str, conversation_id: str | None, owner: str = "alice") -> None:
    """Save one image file for a chat and name it in a new user turn.

    Args:
        store: Backing store.
        media_id: The file id.
        conversation_id: The chat that holds the file.
        owner: The file owner's username.
    """
    now = datetime.now(UTC)
    with Session(store.engine) as session:
        session.add(
            ChatMediaModel(
                id=media_id,
                username=owner,
                filename="a.png",
                kind="image",
                mime_type="image/png",
                byte_size=3,
                data=b"png",
                created_at=now,
                conversation_id=conversation_id,
            )
        )
        session.add(
            AgentMessageModel(
                conversation_id="c1",
                role="user",
                content=f"see /media/{media_id}",
                router_metadata={"media": [{"id": media_id, "kind": "image"}]},
                created_at=now,
            )
        )
        session.commit()


def test_shared_media_reads_only_the_chat_files() -> None:
    """A viewer reads a file that the shared chat holds, and gets 404 for another chat's file."""
    store = _MemStore()
    chat_id = _chat(store)
    _add_media(store, "m1", chat_id)
    _add_media(store, "m2", None)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    resp = carol.get(f"/agent/share/{token}/media/m1")
    assert resp.status_code == 200, resp.text
    assert resp.content == b"png"
    assert carol.get(f"/agent/share/{token}/media/m2").status_code == 404
    assert carol.get("/agent/share/nope/media/m1").status_code == 404


def test_fork_copies_media_for_the_forker() -> None:
    """A fork gets its own copies of the chat's files and names the new ids."""
    store = _MemStore()
    chat_id = _chat(store)
    _add_media(store, "m1", chat_id)
    _add_media(store, "m2", None)
    alice, carol = _client(store, _ALICE), _client(store, _CAROL)
    token = _share_anyone(alice, chat_id)
    fork_id = carol.post(f"/agent/share/{token}/fork").json()["id"]
    with Session(store.engine) as session:
        copies = session.scalars(select(ChatMediaModel).where(ChatMediaModel.conversation_id == fork_id)).all()
        assert [(c.username, c.data) for c in copies] == [("carol", b"png")]
        new_id = copies[0].id
        assert new_id != "m1"
        turns = session.scalars(
            select(AgentMessageModel).where(
                AgentMessageModel.conversation_id == fork_id, AgentMessageModel.role == "user"
            )
        ).all()
        named = [item["id"] for t in turns for item in (t.router_metadata or {}).get("media", [])]
        assert new_id in named
        assert "m1" not in named


def test_shared_with_me_lists_member_chats() -> None:
    """An invite mints a link, and the member sees the chat with its token."""
    store = _MemStore()
    chat_id = _chat(store)
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    items = bob.get("/agent/shared-with-me").json()
    assert [(i["conversation_id"], i["owner"], i["role"], i["title"]) for i in items] == [
        (chat_id, "alice", "viewer", "Plan")
    ]
    assert bob.get(f"/agent/share/{items[0]['token']}").json()["role"] == "viewer"
    assert carol.get("/agent/shared-with-me").json() == []
    alice.delete(f"/agent/conversations/{chat_id}/sharing/members/bob")
    assert bob.get("/agent/shared-with-me").json() == []


def test_editor_opens_renames_and_reads_the_real_chat() -> None:
    """An editor loads the chat, renames it and reads its files; a viewer gets 403."""
    store = _MemStore()
    chat_id = _chat(store)
    _add_media(store, "m1", chat_id)
    alice, bob, carol = _client(store, _ALICE), _client(store, _BOB), _client(store, _CAROL)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "carol", "role": "viewer"})
    assert bob.get(f"/agent/conversations/{chat_id}").status_code == 200
    assert carol.get(f"/agent/conversations/{chat_id}").status_code == 403
    resp = bob.patch(f"/agent/conversations/{chat_id}", json={"title": "Renamed"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "Renamed"
    assert bob.patch(f"/agent/conversations/{chat_id}", json={"pinned": False}).status_code == 403
    assert carol.patch(f"/agent/conversations/{chat_id}", json={"title": "x"}).status_code == 403
    assert bob.post(f"/agent/conversations/{chat_id}/seen").status_code == 204
    assert carol.post(f"/agent/conversations/{chat_id}/seen").status_code == 403
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert row.last_seen_at is None
    assert bob.get("/agent/media/m1").content == b"png"
    assert carol.get("/agent/media/m1").status_code == 404


def test_editor_turn_runs_in_the_owner_chat() -> None:
    """An editor's turn uses the owner's chat, but may not attach files or use a local folder."""
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"})
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "carol", "role": "viewer"})
    assert _turn_owner(store, chat_id, "bob", False).owner == "alice"
    assert _turn_owner(store, chat_id, "alice", True).owner == "alice"
    assert _turn_owner(store, None, "bob", True).owner == "bob"
    with pytest.raises(DomainError):
        _turn_owner(store, chat_id, "bob", True)
    assert _ensure_conversation(store, chat_id, "bob", "next")[0] == chat_id
    with pytest.raises(DomainError):
        _ensure_conversation(store, chat_id, "carol", "next")
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        row.repo_provider = "local"
        session.commit()
    with pytest.raises(DomainError):
        _turn_owner(store, chat_id, "bob", False)


def test_editor_may_not_edit_or_regenerate() -> None:
    """An editor's edit or regenerate is refused before it deletes a turn; the owner's passes the check."""
    store = _MemStore()
    chat_id = _chat(store)
    _client(store, _ALICE).post(
        f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )
    assert _turn_owner(store, chat_id, "alice", False, True).owner == "alice"
    with pytest.raises(DomainError) as refused:
        _turn_owner(store, chat_id, "bob", False, True)
    assert refused.value.status_code == 403


def _agent_client(store: _MemStore, user: AuthenticatedUser) -> TestClient:
    """Build a client over the generalist agent router, authed as ``user``.

    Args:
        store: Backing store.
        user: Identity the auth dependency resolves to.

    Returns:
        A test client whose ``DomainError``s render the production ``code`` envelope.
    """
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: user

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    return TestClient(app)


@pytest.fixture
def agent_turns(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Run each agent turn as one reply, and record the arguments the agent gets.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The keyword arguments of each agent run.
    """
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username, **_: None)
    monkeypatch.setattr(agent_mod, "charge_chat_sandbox", lambda *a, **k: 0)
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda *_args, **_options: ("runner", ["exec_command"]))
    monkeypatch.setattr(agent_mod, "chat_runner", lambda engine, username, cid: pytest.fail("checkout box opened"))

    async def reply(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the agent's arguments and give a one-reply turn.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", reply)
    return seen


def test_editor_turn_gets_none_of_the_owner_tools(agent_turns: list[dict[str, Any]]) -> None:
    """An editor's turn gets no command box, repository, folder, secret or connector tools; the owner's does."""
    store = _MemStore()
    chat_id = _chat(store)
    _client(store, _ALICE).post(
        f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )
    body = {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    for user in (_BOB, _ALICE):
        resp = _agent_client(store, user).post("/optimizations/generalist-agent", json=body)
        assert resp.status_code == 200, resp.text
    editor, owner = agent_turns
    assert editor["file_tools"] is None
    assert editor["feedback_target"] is None
    assert editor["change_environment"] is None
    assert "repository" not in editor["wizard_state"]
    assert owner["file_tools"] == ["exec_command"]
    assert owner["feedback_target"] is not None
    assert owner["change_environment"] is not None
    assert owner["wizard_state"]["repository"] == "alice/private"


def test_editor_turn_gets_no_custom_instructions(
    monkeypatch: pytest.MonkeyPatch, agent_turns: list[dict[str, Any]]
) -> None:
    """The owner's turn uses the owner's own instructions; an editor's turn in the owner's chat uses none."""
    monkeypatch.setattr(agent_mod, "load_agent_instructions", lambda engine, username: f"for {username}")
    store = _MemStore()
    chat_id = _chat(store)
    _client(store, _ALICE).post(
        f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )
    body = {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    for user in (_BOB, _ALICE):
        resp = _agent_client(store, user).post("/optimizations/generalist-agent", json=body)
        assert resp.status_code == 200, resp.text
    assert [turn["custom_instructions"] for turn in agent_turns] == ["", "for alice"]


def test_editor_setup_turn_opens_no_checkout_box(agent_turns: list[dict[str, Any]]) -> None:
    """An editor's setup-screen turn with a repository opens no box, since the chat's box is the owner's."""
    store = _MemStore()
    chat_id = _chat(store)
    _client(store, _ALICE).post(
        f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )
    body = {
        "user_message": "next",
        "chat_history": [],
        "wizard_state": {"wizard_screen": "brief", "repository": "alice/private"},
        "conversation_id": chat_id,
    }
    resp = _agent_client(store, _BOB).post("/optimizations/generalist-agent", json=body)
    assert resp.status_code == 200, resp.text
    assert "checkout box opened" not in resp.text
    assert agent_turns[0]["file_tools"] is None
    assert agent_turns[0]["feedback_target"] is None


@pytest.mark.parametrize("change", [{"regenerate": True}, {"edit_user_text": "hi"}])
def test_editor_edit_or_regenerate_keeps_the_owner_history(
    agent_turns: list[dict[str, Any]], change: dict[str, Any]
) -> None:
    """An editor's edit or regenerate gets 403 and deletes none of the owner's turns."""
    store = _MemStore()
    chat_id = _chat(store)
    _client(store, _ALICE).post(
        f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "editor"}
    )
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id, **change}
    resp = _agent_client(store, _BOB).post("/optimizations/generalist-agent", json=body)
    assert resp.status_code == 403
    assert resp.json()["code"] == "agent.conversation.forbidden"
    assert agent_turns == []
    with Session(store.engine) as session:
        contents = session.scalars(
            select(AgentMessageModel.content).where(AgentMessageModel.conversation_id == chat_id)
        ).all()
    assert contents == ["hi", "hello"]


def _activity(store: _MemStore, chat_id: str) -> tuple[str | None, datetime | None]:
    """Read a chat's activity state and heartbeat.

    Args:
        store: Backing store.
        chat_id: The chat.

    Returns:
        ``(activity, activity_at)``; SQLite drops the time zone.
    """
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        return row.activity, row.activity_at


def _set_question(store: _MemStore, chat_id: str) -> datetime:
    """Store an asking reply and its old ``question`` state, which a released claim must put back.

    Args:
        store: Backing store.
        chat_id: The chat.

    Returns:
        The stored heartbeat.
    """
    asked = datetime.now(UTC) - timedelta(minutes=5)
    with Session(store.engine) as session:
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == chat_id)
            .values(activity="question", activity_at=asked)
        )
        options = [{"label": "Yes"}, {"label": "No"}]
        calls = [{"id": "q1", "tool": "ask_user", "status": "done", "payload": {"result": {"options": options}}}]
        session.add(AgentMessageModel(conversation_id=chat_id, role="assistant", content="", tool_calls=calls))
        session.commit()
    return asked


@pytest.mark.parametrize("role", ["viewer", None])
def test_a_caller_who_may_not_continue_marks_nothing(
    agent_turns: list[dict[str, Any]], stopped_runners: list[str], role: str | None
) -> None:
    """A viewer's or a stranger's turn gets 403, writes no mark and does not block a transfer.

    Args:
        agent_turns: The agent runs.
        stopped_runners: The chats whose sandbox the router stopped.
        role: The caller's grant; ``None`` for a stranger.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    if role is not None:
        alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "carol", "role": role})
    with pytest.raises(DomainError) as refused:
        _turn_owner(store, chat_id, "carol", False)
    assert refused.value.status_code == 403
    body = {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    resp = _agent_client(store, _CAROL).post("/optimizations/generalist-agent", json=body)
    assert resp.status_code == 403
    assert resp.json()["code"] == "agent.conversation.forbidden"
    assert agent_turns == []
    assert _activity(store, chat_id) == (None, None)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert stopped_runners == [chat_id]


@pytest.mark.parametrize("status", [403, 422])
def test_a_turn_refused_after_its_claim_puts_the_activity_back(
    agent_turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A turn that model routing refuses after the claim puts back the old state, so a transfer passes.

    Args:
        agent_turns: The agent runs.
        monkeypatch: Pytest monkeypatch fixture.
        status: The refusal's status.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    asked = _set_question(store, chat_id)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the turn's model.

        Args:
            *_args: The routing arguments.
            **_kwargs: The routing options.

        Raises:
            DomainError: Always.
        """
        raise DomainError("models.refused", status=status)

    monkeypatch.setattr(agent_mod, "route_agent_model", refuse)
    body = {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    resp = _agent_client(store, _ALICE).post("/optimizations/generalist-agent", json=body)
    assert resp.status_code == status
    assert agent_turns == []
    assert _activity(store, chat_id) == ("question", asked.replace(tzinfo=None))
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200


def test_a_turn_whose_save_fails_puts_the_activity_back(
    agent_turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that runs unsaved after a failed save puts back the old state before it streams.

    Args:
        agent_turns: The agent runs.
        monkeypatch: Pytest monkeypatch fixture.
    """
    store = _MemStore()
    chat_id = _chat(store)
    asked = _set_question(store, chat_id)

    def fail(*_args: Any, **_kwargs: Any) -> int:
        """Fail the user turn's save.

        Args:
            *_args: The save's arguments.
            **_kwargs: The save's options.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("db down")

    monkeypatch.setattr(agent_mod, "_persist_user_turn", fail)
    body = {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    resp = _agent_client(store, _ALICE).post("/optimizations/generalist-agent", json=body)
    assert resp.status_code == 200, resp.text
    assert "conversation_meta" not in resp.text
    assert len(agent_turns) == 1
    assert _activity(store, chat_id) == ("question", asked.replace(tzinfo=None))


async def test_a_running_turn_takes_its_mark_back_after_a_failed_later_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    """A later claim that stops early hands the row back, and the running turn keeps its heartbeat and end state.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    # SQLite ignores the claim's row lock, which on Postgres orders the claim
    # after any heartbeat write in flight; this lock stands in for it. It also
    # covers every read and the reply save: the threads share one SQLite
    # connection, so one thread's rollback could undo a write that another
    # thread has not committed yet.
    row_lock = threading.Lock()
    write_activity = agent_mod._write_activity
    persist_turn = agent_mod._persist_assistant_turn

    def locked_write(*args: Any) -> bool:
        """Write a heartbeat under the stand-in row lock.

        Args:
            *args: The ``_write_activity`` arguments.

        Returns:
            Whether the row changed.
        """
        with row_lock:
            return write_activity(*args)

    def locked_persist(*args: Any, **kwargs: Any) -> int | None:
        """Save the reply under the stand-in row lock.

        Args:
            *args: The ``_persist_assistant_turn`` arguments.
            **kwargs: The ``_persist_assistant_turn`` keyword arguments.

        Returns:
            The new message's id.
        """
        with row_lock:
            return persist_turn(*args, **kwargs)

    def locked_claim() -> agent_mod.TurnClaim:
        """Claim the turn under the stand-in row lock.

        Returns:
            The later turn's claim.
        """
        with row_lock:
            return _turn_owner(store, chat_id, "alice", False)

    def locked_read() -> datetime | None:
        """Read the chat's heartbeat under the stand-in row lock.

        Returns:
            The stored heartbeat.
        """
        with row_lock:
            return _activity(store, chat_id)[1]

    def locked_release(claim: agent_mod.TurnClaim) -> None:
        """Release a claim under the stand-in row lock.

        Args:
            claim: The claim to release.
        """
        with row_lock:
            agent_mod._release_turn_claim(store, chat_id, claim)

    monkeypatch.setattr(agent_mod, "_write_activity", locked_write)
    monkeypatch.setattr(agent_mod, "_persist_assistant_turn", locked_persist)
    store = _MemStore()
    chat_id = _chat(store)
    first = _turn_owner(store, chat_id, "alice", False)
    later_failed = asyncio.Event()
    beats: list[datetime | None] = []

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Run while a later claim starts and fails, then end on a question.

        Yields:
            The turn's events.
        """
        yield {"event": "tool_start", "data": {"id": "q1", "tool": ASK_USER_TOOL}}
        await later_failed.wait()
        await asyncio.sleep(0.15)
        beats.append(await asyncio.to_thread(locked_read))
        await asyncio.sleep(0.1)
        beats.append(await asyncio.to_thread(locked_read))
        options = [{"label": "Yes"}, {"label": "No"}]
        yield {"event": "tool_end", "data": {"id": "q1", "status": "ok", "result": {"options": options}}}
        yield {"event": "done", "data": {"assistant_message": "Which one?"}}

    wrapped = agent_mod._wrap_with_persistence(
        turn(), job_store=store, conversation_id=chat_id, title="Plan", claimed_beat=first.beat
    )
    assert (await anext(wrapped))["event"] == "conversation_meta"
    assert (await anext(wrapped))["event"] == "tool_start"
    await asyncio.sleep(0.05)
    later = await asyncio.to_thread(locked_claim)
    await asyncio.sleep(0.05)
    await asyncio.to_thread(locked_release, later)
    restored = await asyncio.to_thread(locked_read)
    later_failed.set()
    events = [event async for event in wrapped]
    assert events[-1]["event"] == "done"
    assert restored is not None
    assert beats[0] is not None
    assert beats[0] > restored
    assert beats[1] is not None
    assert beats[1] > beats[0]
    assert _activity(store, chat_id)[0] == "question"


class _Overlap:
    """Two or more turns of one chat that run at the same time, on one store.

    SQLite ignores the row lock that orders the activity writes, the claims
    and the transfer on Postgres, and the threads share one SQLite
    connection; ``lock`` stands in for the row lock.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Build the store and the chat, and share it with bob as a viewer.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """
        self.lock = threading.Lock()
        write_activity = agent_mod._write_activity

        def locked_write(*args: Any) -> bool:
            """Write the activity under the stand-in row lock.

            Args:
                *args: The ``_write_activity`` arguments.

            Returns:
                What ``_write_activity`` returns.
            """
            with self.lock:
                return write_activity(*args)

        monkeypatch.setattr(agent_mod, "_write_activity", locked_write)
        persist_turn = agent_mod._persist_assistant_turn

        def locked_persist(*args: Any, **kwargs: Any) -> int | None:
            """Save the reply under the stand-in row lock.

            Without it, another thread's rollback on the shared connection can
            drop the reply before its commit.

            Args:
                *args: The ``_persist_assistant_turn`` arguments.
                **kwargs: The ``_persist_assistant_turn`` keyword arguments.

            Returns:
                The new message's id.
            """
            with self.lock:
                return persist_turn(*args, **kwargs)

        monkeypatch.setattr(agent_mod, "_persist_assistant_turn", locked_persist)
        monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
        self.store = _MemStore()
        self.chat_id = _chat(self.store)
        self.alice = _client(self.store, _ALICE)
        self.alice.post(
            f"/agent/conversations/{self.chat_id}/sharing/members", json={"username": "bob", "role": "viewer"}
        )

    async def claim(self) -> agent_mod.TurnClaim:
        """Claim a turn of the chat for alice.

        Returns:
            The claim.
        """

        def locked() -> agent_mod.TurnClaim:
            """Claim under the stand-in row lock.

            Returns:
                The claim.
            """
            with self.lock:
                return _turn_owner(self.store, self.chat_id, "alice", False)

        return await asyncio.to_thread(locked)

    async def release(self, claim: agent_mod.TurnClaim) -> None:
        """Release a claim whose turn stops before it streams.

        Args:
            claim: The claim.
        """

        def locked() -> None:
            """Release under the stand-in row lock."""
            with self.lock:
                agent_mod._release_turn_claim(self.store, self.chat_id, claim)

        await asyncio.to_thread(locked)

    async def activity(self) -> tuple[str | None, datetime | None]:
        """Read the chat's activity state and heartbeat.

        Returns:
            ``(activity, activity_at)``.
        """

        def locked() -> tuple[str | None, datetime | None]:
            """Read under the stand-in row lock.

            Returns:
                ``(activity, activity_at)``.
            """
            with self.lock:
                return _activity(self.store, self.chat_id)

        return await asyncio.to_thread(locked)

    async def transfer(self) -> int:
        """Try to transfer the chat to bob.

        Returns:
            The response status.
        """

        def locked() -> int:
            """Transfer under the stand-in row lock.

            Returns:
                The response status.
            """
            with self.lock:
                url = f"/agent/conversations/{self.chat_id}/sharing/transfer"
                return self.alice.post(url, json={"username": "bob"}).status_code

        return await asyncio.to_thread(locked)

    def turn(
        self, source: AsyncIterator[dict[str, Any]], claim: agent_mod.TurnClaim, sender: str = "alice"
    ) -> AsyncIterator[dict[str, Any]]:
        """Wrap a turn's events as the router does.

        Args:
            source: The turn's events.
            claim: The turn's claim.
            sender: Who sent the turn and pays for it.

        Returns:
            The wrapped stream.
        """
        return agent_mod._wrap_with_persistence(
            source,
            job_store=self.store,
            conversation_id=self.chat_id,
            title="Plan",
            claimed_beat=claim.beat,
            claim_overlaps=claim.overlaps,
            turn_end=agent_mod.TurnEnd(owner=sender),
        )

    async def wait_for_working(self, after: datetime) -> None:
        """Wait until a running turn's beat rewrites the row as ``working``.

        Args:
            after: The beat must be later than this time.
        """
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            activity, at = await self.activity()
            if activity == "working" and at is not None and at.replace(tzinfo=UTC) > after:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the running turn did not take the row back")


async def _long_turn(release: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
    """Run one long tool call, then end on a question.

    Args:
        release: Set to end the turn.

    Yields:
        The turn's events.
    """
    yield {"event": "tool_start", "data": {"id": "q1", "tool": ASK_USER_TOOL}}
    await release.wait()
    options = [{"label": "Yes"}, {"label": "No"}]
    yield {"event": "tool_end", "data": {"id": "q1", "status": "ok", "result": {"options": options}}}
    yield {"event": "done", "data": {"assistant_message": "Which one?"}}


async def _short_turn() -> AsyncIterator[dict[str, Any]]:
    """End at once with a plain reply.

    Yields:
        The turn's events.
    """
    yield {"event": "done", "data": {"assistant_message": "Done."}}


@pytest.mark.parametrize("beats", [False, True])
async def test_a_later_turn_that_ends_first_keeps_a_transfer_out(monkeypatch: pytest.MonkeyPatch, beats: bool) -> None:
    """A turn that starts and ends while an earlier turn runs leaves the chat busy, and the earlier end state stays.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        beats: Whether the earlier turn beats after the later turn ends;
            without beats, only the later turn's end hold keeps the chat busy.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02 if beats else 3600)
    chat = _Overlap(monkeypatch)
    first_claim = await chat.claim()
    assert not first_claim.overlaps
    release = asyncio.Event()
    first = chat.turn(_long_turn(release), first_claim)
    assert (await anext(first))["event"] == "conversation_meta"
    assert (await anext(first))["event"] == "tool_start"
    later_claim = await chat.claim()
    assert later_claim.overlaps
    later_events = [event async for event in chat.turn(_short_turn(), later_claim)]
    assert later_events[-1]["event"] == "done"
    ended = datetime.now(UTC)
    assert await chat.transfer() == 409
    if beats:
        await chat.wait_for_working(ended)
        assert await chat.transfer() == 409
    release.set()
    first_events = [event async for event in first]
    assert first_events[-1]["event"] == "done"
    activity, at = await chat.activity()
    assert activity == "question"
    assert at is not None
    assert at.replace(tzinfo=UTC) > datetime.now(UTC)
    assert await chat.transfer() == 409
    with Session(chat.store.engine) as session:
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == chat.chat_id)
            .values(activity_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        session.commit()
    assert await chat.transfer() == 200


async def test_two_failed_later_claims_keep_a_running_turn_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two later claims that overlap and both stop early leave the running turn's chat busy and its end state.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    chat = _Overlap(monkeypatch)
    release = asyncio.Event()
    first = chat.turn(_long_turn(release), await chat.claim())
    assert (await anext(first))["event"] == "conversation_meta"
    assert (await anext(first))["event"] == "tool_start"
    second = await chat.claim()
    third = await chat.claim()
    await chat.release(second)
    await chat.release(third)
    released = datetime.now(UTC)
    assert await chat.transfer() == 409
    await chat.wait_for_working(released)
    assert await chat.transfer() == 409
    release.set()
    assert [event async for event in first][-1]["event"] == "done"
    assert (await chat.activity())[0] == "question"
    assert await chat.transfer() == 409


async def test_a_turn_alone_ends_with_no_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn that ran alone stores its end state at once, so a transfer passes right after it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    chat = _Overlap(monkeypatch)
    release = asyncio.Event()
    turn = chat.turn(_long_turn(release), await chat.claim())
    assert (await anext(turn))["event"] == "conversation_meta"
    assert (await anext(turn))["event"] == "tool_start"
    await asyncio.sleep(0.05)
    assert await chat.transfer() == 409
    release.set()
    assert [event async for event in turn][-1]["event"] == "done"
    activity, at = await chat.activity()
    assert activity == "question"
    assert at is not None
    assert at.replace(tzinfo=UTC) <= datetime.now(UTC)
    assert await chat.transfer() == 200


async def test_a_turn_ends_after_a_beat_that_committed_and_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """A beat write that commits and then raises stays the turn's own, so the turn still stores its end state.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    chat = _Overlap(monkeypatch)
    locked_write = agent_mod._write_activity
    failed = threading.Event()

    def write_then_raise(*args: Any) -> bool:
        """Raise once after a running beat's write commits.

        Args:
            *args: The ``_write_activity`` arguments.

        Returns:
            What ``_write_activity`` returns.

        Raises:
            OSError: After the first running beat's commit.
        """
        result = locked_write(*args)
        if not failed.is_set() and not args[-1]:
            failed.set()
            raise OSError("connection lost after the commit")
        return result

    monkeypatch.setattr(agent_mod, "_write_activity", write_then_raise)
    release = asyncio.Event()
    turn = chat.turn(_long_turn(release), await chat.claim())
    assert (await anext(turn))["event"] == "conversation_meta"
    assert (await anext(turn))["event"] == "tool_start"
    assert await asyncio.to_thread(failed.wait, 5)
    release.set()
    assert [event async for event in turn][-1]["event"] == "done"
    assert (await chat.activity())[0] == "question"


async def test_a_beat_that_committed_and_raised_keeps_a_transfer_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A beat that sees another turn's claim, commits and raises still ends its turn as an overlapped turn.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 3600)
    chat = _Overlap(monkeypatch)
    locked_write = agent_mod._write_activity
    failed = threading.Event()

    def write_then_raise(*args: Any) -> bool:
        """Raise once after a running beat's write commits.

        Args:
            *args: The ``_write_activity`` arguments.

        Returns:
            What ``_write_activity`` returns.

        Raises:
            OSError: After the first running beat's commit.
        """
        result = locked_write(*args)
        if not failed.is_set() and not args[-1]:
            failed.set()
            raise OSError("connection lost after the commit")
        return result

    monkeypatch.setattr(agent_mod, "_write_activity", write_then_raise)
    first_claim = await chat.claim()
    assert (await chat.claim()).overlaps
    assert [event async for event in chat.turn(_short_turn(), first_claim)][-1]["event"] == "done"
    assert failed.is_set()
    assert await chat.transfer() == 409


async def _held_turn(release: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
    """Run one long tool call, then end with a plain reply.

    Args:
        release: Set to end the turn.

    Yields:
        The turn's events.
    """
    yield {"event": "tool_start", "data": {"id": "t1", "tool": "read_file"}}
    await release.wait()
    yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": {}}}
    yield {"event": "done", "data": {"assistant_message": "Done."}}


@pytest.mark.parametrize("asks_first", [True, False])
async def test_the_newest_reply_decides_the_question(monkeypatch: pytest.MonkeyPatch, asks_first: bool) -> None:
    """The chat keeps a question only when the asking reply is its newest message, as the app shows it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        asks_first: Whether the asking turn ends before the other turn.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    chat = _Overlap(monkeypatch)
    ask, plain_end = asyncio.Event(), asyncio.Event()
    asking = chat.turn(_long_turn(ask), await chat.claim())
    assert (await anext(asking))["event"] == "conversation_meta"
    assert (await anext(asking))["event"] == "tool_start"
    plain = chat.turn(_held_turn(plain_end), await chat.claim())
    assert (await anext(plain))["event"] == "conversation_meta"
    assert (await anext(plain))["event"] == "tool_start"
    first, second = ((asking, ask), (plain, plain_end)) if asks_first else ((plain, plain_end), (asking, ask))
    first[1].set()
    assert [event async for event in first[0]][-1]["event"] == "done"
    if asks_first:
        for _ in range(250):
            if (await chat.activity())[0] == "working":
                break
            await asyncio.sleep(0.02)
        assert (await chat.activity())[0] == "working"
    assert await chat.transfer() == 409
    second[1].set()
    assert [event async for event in second[0]][-1]["event"] == "done"
    assert (await chat.activity())[0] == (None if asks_first else "question")
    assert await chat.transfer() == 409


async def test_a_released_claim_drops_an_answered_question(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn that stops after it stored the user's answer does not put the question back.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    chat = _Overlap(monkeypatch)
    ask = asyncio.Event()
    ask.set()
    assert [event async for event in chat.turn(_long_turn(ask), await chat.claim())][-1]["event"] == "done"
    assert (await chat.activity())[0] == "question"
    unanswered = await chat.claim()
    await chat.release(unanswered)
    assert (await chat.activity())[0] == "question"
    answered = await chat.claim()
    agent_mod._persist_user_turn(chat.store, chat.chat_id, "Yes")
    await chat.release(answered)
    assert (await chat.activity())[0] is None


async def _failed_turn(release: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
    """Fail at once with no reply, then wait.

    Args:
        release: Set to end the turn.

    Yields:
        The turn's events.
    """
    yield {"event": "error", "data": {"message": "failed"}}
    await release.wait()


async def test_a_turn_that_saves_no_reply_keeps_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    """A question stays when the turn that ends after it saved no message: the asking reply is still last.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    chat = _Overlap(monkeypatch)
    ask, failed_end = asyncio.Event(), asyncio.Event()
    asking = chat.turn(_long_turn(ask), await chat.claim())
    assert (await anext(asking))["event"] == "conversation_meta"
    assert (await anext(asking))["event"] == "tool_start"
    failed = chat.turn(_failed_turn(failed_end), await chat.claim())
    assert (await anext(failed))["event"] == "conversation_meta"
    assert (await anext(failed))["event"] == "error"
    ask.set()
    assert [event async for event in asking][-1]["event"] == "done"
    failed_end.set()
    assert not [event async for event in failed]
    assert (await chat.activity())[0] == "question"
    assert await chat.transfer() == 409


def test_a_transfer_stops_only_the_previous_owners_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """The transfer names the previous owner, so the stop leaves a runner the new owner already made.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    stops: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        chat_share_mod, "stop_chat_runner", lambda conversation_id, owner=None: stops.append((conversation_id, owner))
    )
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})
    assert alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"}).status_code == 200
    assert stops == [(chat_id, "alice")]


def _turn_scope(body: bytes, spec_version: str) -> dict[str, Any]:
    """Build the ASGI scope of one turn request.

    Args:
        body: The JSON request body.
        spec_version: The ASGI HTTP spec version the server reports.

    Returns:
        The scope.
    """
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/optimizations/generalist-agent",
        "raw_path": b"/optimizations/generalist-agent",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        "client": ("test", 1),
        "server": ("test", 80),
    }


@pytest.mark.parametrize("spec_version", ["2.4", "2.3"])
async def test_a_turn_whose_stream_never_starts_releases_its_mark(
    agent_turns: list[dict[str, Any]], spec_version: str
) -> None:
    """A failed header send, or a disconnect before the first body read, releases the turn's mark.

    The turn stored the user's answer first, so the old question does not come back.

    Args:
        agent_turns: The agent runs.
        spec_version: ``2.4`` sends with no disconnect watch, so its failed
            send raises; ``2.3`` watches for a disconnect, which comes at once.
    """
    store = _MemStore()
    chat_id = _chat(store)
    asked = _set_question(store, chat_id)
    app = _agent_client(store, _ALICE).app
    body = json.dumps(
        {"user_message": "next", "chat_history": [], "wizard_state": {}, "conversation_id": chat_id}
    ).encode()
    reads = 0

    async def receive() -> dict[str, Any]:
        """Give the body, then a disconnect.

        Returns:
            The ASGI message.
        """
        nonlocal reads
        reads += 1
        if reads == 1:
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        """Fail the header send, as a closed socket does.

        Args:
            message: The ASGI message.

        Raises:
            OSError: For the response start.
        """
        if message["type"] == "http.response.start":
            raise OSError("socket closed")

    with contextlib.suppress(Exception):
        await app(_turn_scope(body, spec_version), receive, send)
    assert agent_turns == []
    assert _activity(store, chat_id) == (None, asked.replace(tzinfo=None))


def test_a_transfer_whose_commit_fails_keeps_the_sandbox(
    monkeypatch: pytest.MonkeyPatch, stopped_runners: list[str]
) -> None:
    """A transfer that fails to commit leaves the old owner's sandbox and ownership in place.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        stopped_runners: The chats whose sandbox the router stopped.
    """
    store = _MemStore()
    chat_id = _chat(store)
    alice = _client(store, _ALICE)
    alice.post(f"/agent/conversations/{chat_id}/sharing/members", json={"username": "bob", "role": "viewer"})

    def fail(_session: Session) -> None:
        """Fail the commit.

        Args:
            _session: The session.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("commit failed")

    monkeypatch.setattr(Session, "commit", fail)
    with pytest.raises(RuntimeError):
        alice.post(f"/agent/conversations/{chat_id}/sharing/transfer", json={"username": "bob"})
    monkeypatch.undo()
    assert stopped_runners == []
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        assert row.username == "alice"
