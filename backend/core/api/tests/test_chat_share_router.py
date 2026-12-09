"""Tests for chat sharing: owner-only management, the read-only view, fork and editor turns.

Mounts the chat sharing router on one in-memory SQLite store and switches the
acting user per client, so one store backs the owner and the people they
share with.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    AgentScratchFileModel,
    Base,
    ChatMediaModel,
    ChatShareLinkModel,
)
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_share as chat_share_mod
from ..routers import generalist_agent as agent_mod
from ..routers.agent_history import create_agent_history_router
from ..routers.chat_media import create_chat_media_router
from ..routers.chat_share import create_chat_share_router
from ..routers.generalist_agent import _ensure_conversation, _turn_owner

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
    monkeypatch.setattr(chat_share_mod, "stop_chat_runner", stopped.append)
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
    resp = carol.post(f"/agent/share/{token}/fork")
    assert resp.status_code == 200, resp.text
    fork_id = resp.json()["id"]
    assert fork_id != chat_id
    assert resp.json()["workspace"] is None
    with Session(store.engine) as session:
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
    editor_view = bob.get(f"/agent/conversations/{chat_id}").json()
    assert editor_view["workspace"] is None
    assert editor_view["pane_tabs"] is None
    assert [m["content"] for m in editor_view["messages"]] == ["hi", "hello"]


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


def test_transfer_drops_the_old_owner_environment() -> None:
    """Transfer clears the binding and the pane tabs, and deletes the scratch files."""
    store = _MemStore()
    chat_id = _chat(store)
    with Session(store.engine) as session:
        row = session.get(AgentConversationModel, chat_id)
        assert row is not None
        row.repo_path = "/Users/alice/private"
        row.repo_branch = "dev"
        row.pane_tabs = {"tabs": [{"id": "d1", "kind": "data", "ref": "/Users/alice/private"}]}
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
        paths = session.scalars(
            select(AgentScratchFileModel.path).where(AgentScratchFileModel.conversation_id == chat_id)
        ).all()
        assert paths == []
    body = bob.get(f"/agent/conversations/{chat_id}").json()
    assert body["workspace"] is None
    assert body["pane_tabs"] is None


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
    asked = datetime.now(UTC) - timedelta(minutes=5)
    with Session(store.engine) as session:
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == chat_id)
            .values(activity="question", activity_at=asked)
        )
        session.commit()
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
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username: None)
    monkeypatch.setattr(agent_mod, "charge_chat_sandbox", lambda *a, **k: 0)
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda engine, username, cid: ("runner", ["exec_command"]))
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
