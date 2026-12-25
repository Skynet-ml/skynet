"""Tests for the per-chat setup draft endpoints, their edit lease, and the upload they keep."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...i18n_en import ENGLISH_MESSAGES
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    AgentStagedDatasetModel,
    Base,
    SetupDraftModel,
)
from ...storage.usage import StorageUsage, compute_user_storage, purge_expired_staged_datasets
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers.setup_draft import (
    AGENT_CLIENT_ID,
    SETUP_DRAFT_KEPT_WRITERS,
    SETUP_DRAFT_MAX_BYTES,
    _take_lease,
    create_setup_draft_router,
    hold_agent_setup_lock,
    load_chat_setup_draft,
    release_agent_setup_lock,
    save_chat_setup_draft,
)

_PATH = "/wizard/setup-draft"
_LOCK = "/wizard/setup-draft/lock"
_CHAT = "chat-a"
# Each test account's chats; the harness creates them.
_CHATS = {"chat-a": "alice", "chat-b": "alice", "bob-chat": "bob"}
# A left_at after every other draft the tests save.
_LATER = 9_999_999_999_999


class _ChatClient(TestClient):
    """A test client that names the caller's current chat on each draft call that names none."""

    caller: dict[str, str]

    def request(self, method: str, url: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        """Add the caller's chat as ``conversation_id`` to a draft call.

        Args:
            method: The HTTP method.
            url: The path.
            **kwargs: The other request arguments.

        Returns:
            The response.
        """
        if url == _PATH:
            params = dict(kwargs.get("params") or {})
            params.setdefault("conversation_id", self.caller["chat"])
            kwargs["params"] = params
        return super().request(method, url, **kwargs)


def _enable_foreign_keys(dbapi_connection: Any, _record: object) -> None:
    """Turn on SQLite FK checks, so a chat delete cascades to its draft as on Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record, unused.
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


def _store(engine: Engine, quota_bytes: int = 10**12) -> SimpleNamespace:
    """Return a job-store double with the engine and a storage budget.

    Args:
        engine: The test engine.
        quota_bytes: The owner's storage budget.

    Returns:
        The store.
    """
    return SimpleNamespace(
        engine=engine,
        get_effective_user_storage_quota=lambda _username: quota_bytes,
        compute_user_storage=lambda username: compute_user_storage(engine, username),
    )


def _harness(quota_bytes: int = 10**12) -> tuple[_ChatClient, Engine, dict[str, str]]:
    """Build a setup draft client over an in-memory database with the test chats.

    Args:
        quota_bytes: The caller's storage budget.

    Returns:
        The client, the engine, and a holder whose ``user`` names the caller
        and whose ``chat`` names the chat that draft calls use.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", _enable_foreign_keys)
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for chat_id, owner in _CHATS.items():
            session.add(AgentConversationModel(id=chat_id, username=owner, title="", created_at=now, updated_at=now))
        session.commit()
    app = FastAPI()
    app.include_router(create_setup_draft_router(job_store=_store(engine, quota_bytes)))
    caller = {"user": "alice", "chat": _CHAT}
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=caller["user"], role="user", groups=()
    )
    client = _ChatClient(app)
    client.caller = caller
    return client, engine, caller


def _draft(**overrides: object) -> dict[str, object]:
    """Return a small valid draft body.

    Args:
        **overrides: Fields to replace.

    Returns:
        The request body.
    """
    body: dict[str, object] = {
        "left_at": 1_700_000_000_000,
        "values": {"skynet.wizard.session.v1": '{"account":"alice"}'},
        "chat": {"id": "setup-1", "kicked": ["task"], "messages": [{"role": "user", "content": "hi"}]},
        "staged_dataset_id": None,
    }
    body.update(overrides)
    return body


def _stage(engine: Engine, staged_id: str, username: str = "alice") -> None:
    """Insert a staged upload older than the sweep's time limit.

    Args:
        engine: The test engine.
        staged_id: Id of the upload.
        username: Owner of the upload.
    """
    with Session(engine) as session:
        session.add(
            AgentStagedDatasetModel(
                id=staged_id,
                username=username,
                dataset_filename="cases.csv",
                rows=[{"q": "a"}],
                row_count=1,
                created_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
        session.commit()


def _staged_ids(engine: Engine) -> set[str]:
    """Return the ids of the staged uploads that remain.

    Args:
        engine: The test engine.

    Returns:
        The remaining ids.
    """
    with Session(engine) as session:
        return {row.id for row in session.query(AgentStagedDatasetModel).all()}


def _put(client: TestClient, body: dict[str, object], base: int = 0) -> dict[str, object]:
    """Save ``body`` from ``base`` and return the slot.

    Args:
        client: The test client.
        body: The draft.
        base: The revision the caller read.

    Returns:
        The slot JSON.
    """
    return client.put(_PATH, json=body, params={"base_revision": base}).json()


def _delete(client: TestClient, revision: int) -> dict[str, object]:
    """Delete from ``revision`` and return the slot.

    Args:
        client: The test client.
        revision: The revision the caller read.

    Returns:
        The slot JSON.
    """
    return client.delete(_PATH, params={"revision": revision}).json()


def _stored(client: TestClient) -> dict[str, object] | None:
    """Return the stored draft, or ``None``.

    Args:
        client: The test client.

    Returns:
        The draft JSON.
    """
    return client.get(_PATH).json()["draft"]


def test_missing_draft_reads_null_and_put_round_trips() -> None:
    """A new account has an empty slot; a saved draft reads back the same."""
    client, _, _ = _harness()

    assert client.get(_PATH).json() == {"revision": 0, "changed": False, "draft": None, "writer": None, "seq": None}
    saved = client.put(_PATH, json=_draft(), params={"base_revision": 0})

    assert saved.status_code == 200
    assert saved.json() == {"revision": 1, "changed": True, "draft": _draft(), "writer": None, "seq": None}
    assert _stored(client) == _draft()


def test_a_time_past_the_column_range_is_refused_before_the_write() -> None:
    """A left_at too large for BIGINT gets a 422 and leaves the slot empty."""
    client, _, _ = _harness()
    resp = client.put(_PATH, json=_draft(left_at=2**63), params={"base_revision": 0})
    assert resp.status_code == 422
    assert _stored(client) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"values": {"k": "a\x00b"}},
        {"values": {"k": "\ud800"}},
        {"chat": {"id": "c", "messages": [{"content": "\x00"}]}},
        {"chat": {"id": "c", "score": float("nan")}},
        {"staged_dataset_id": "ds\x00"},
    ],
)
def test_text_the_database_cannot_store_is_refused_before_the_write(overrides: dict[str, object]) -> None:
    """A NUL, a lone surrogate or a non-finite number gets a 422 and leaves the slot empty."""
    client, _, _ = _harness()
    # FastAPI's default handler echoes the input, which cannot be encoded; the app's handler does not.
    client.app.add_exception_handler(
        RequestValidationError, lambda _request, _exc: JSONResponse({"detail": "invalid"}, status_code=422)
    )
    body = json.dumps(_draft(**overrides), allow_nan=True)
    resp = client.put(_PATH, content=body, headers={"content-type": "application/json"}, params={"base_revision": 0})
    assert resp.status_code == 422
    assert _stored(client) is None


def test_a_save_from_the_current_revision_replaces_the_draft() -> None:
    """A save that read the current revision replaces the draft; the account keeps one row."""
    client, engine, _ = _harness()
    _put(client, _draft())
    second = _draft(left_at=5, values={"k": "second"}, chat=None)

    assert _put(client, second, base=1) == {
        "revision": 2,
        "changed": True,
        "draft": second,
        "writer": None,
        "seq": None,
    }

    assert _stored(client) == second
    with Session(engine) as session:
        assert session.query(SetupDraftModel).count() == 1


def test_a_stale_save_changes_nothing_whatever_its_clock() -> None:
    """A save from an old revision is refused even with a later left_at, and gets the current slot."""
    client, _, _ = _harness()
    _put(client, _draft(left_at=9_000_000_000_000, values={"k": "fast clock"}))
    _put(client, _draft(left_at=1, values={"k": "slow clock"}), base=1)

    late = _put(client, _draft(left_at=_LATER, values={"k": "stale"}), base=1)

    assert late["changed"] is False
    assert late["revision"] == 2
    assert late["draft"]["values"] == {"k": "slow clock"}
    assert _stored(client)["values"] == {"k": "slow clock"}


def test_draft_is_scoped_to_the_caller() -> None:
    """Another account cannot read, save, delete or lock a draft of the caller's chat."""
    client, engine, caller = _harness()
    _put(client, _draft())
    lease = _lease(engine)

    caller["user"] = "bob"
    assert client.get(_PATH).status_code == 404
    assert client.put(_PATH, json=_draft(), params={"base_revision": 1}).status_code == 404
    assert client.delete(_PATH, params={"revision": 1}).status_code == 404
    assert client.post(_LOCK, json={"conversation_id": _CHAT, "writer": "page-b", "take_over": True}).status_code == 404
    assert _lease(engine) == lease

    caller["user"] = "alice"
    assert _stored(client) == _draft()


def test_two_chats_of_one_account_keep_separate_drafts() -> None:
    """Each chat has its own slot and revision; a save or delete in one leaves the other."""
    client, engine, caller = _harness()
    _put(client, _draft(values={"k": "chat a"}))
    caller["chat"] = "chat-b"
    assert client.get(_PATH).json()["revision"] == 0
    _put(client, _draft(values={"k": "chat b"}))
    _put(client, _draft(values={"k": "chat b 2"}), base=1)

    caller["chat"] = "chat-a"
    assert (_stored(client) or {}).get("values") == {"k": "chat a"}
    assert _delete(client, 1)["changed"] is True

    caller["chat"] = "chat-b"
    assert ((_stored(client) or {}).get("values"), client.get(_PATH).json()["revision"]) == ({"k": "chat b 2"}, 2)
    with Session(engine) as session:
        assert session.query(SetupDraftModel).count() == 2


def test_an_unknown_chat_is_not_found() -> None:
    """A draft call for a chat that does not exist gets a 404 and stores nothing."""
    client, engine, caller = _harness()
    caller["chat"] = "missing"
    assert client.get(_PATH).status_code == 404
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0}).status_code == 404
    assert client.post(_LOCK, json={"conversation_id": "missing", "writer": "page-a"}).status_code == 404
    with Session(engine) as session:
        assert session.query(SetupDraftModel).count() == 0


def test_an_agent_save_on_an_unknown_chat_keeps_the_callers_other_writes() -> None:
    """The 404 rolls back nothing, so an unrelated row the caller added in the same session still commits."""
    _, engine, _ = _harness()
    now = datetime.now(UTC)

    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-c", username="alice", title="", created_at=now, updated_at=now))
        with pytest.raises(DomainError) as refused:
            save_chat_setup_draft(session, "alice", "missing", _draft(), job_store=_store(engine))
        session.commit()

    assert (refused.value.code, refused.value.status_code) == ("agent.conversation.not_found", 404)
    with Session(engine) as session:
        assert session.get(AgentConversationModel, "chat-c") is not None
        assert session.query(SetupDraftModel).count() == 0


def test_deleting_the_chat_deletes_its_draft() -> None:
    """The draft's FK cascades, so a deleted chat leaves no draft behind."""
    client, engine, _ = _harness()
    _put(client, _draft())

    with Session(engine) as session:
        session.delete(session.get(AgentConversationModel, _CHAT))
        session.commit()
        assert session.query(SetupDraftModel).count() == 0


def _lock(client: TestClient, client_id: str, *, take_over: bool = False, chat: str = _CHAT) -> dict[str, object]:
    """Ask for the chat's edit lease and return the lease state.

    Args:
        client: The test client.
        client_id: The asking page.
        take_over: Whether to move another page's lease.
        chat: The chat.

    Returns:
        The lease JSON.
    """
    body = {"conversation_id": chat, "writer": client_id, "take_over": take_over}
    resp = client.post(_LOCK, json=body)
    assert resp.status_code == 200
    return resp.json()


def _lease(engine: Engine, chat: str = _CHAT) -> tuple[str | None, datetime | None]:
    """Return the stored lease holder and end of Alice's chat, live or not.

    Args:
        engine: The test engine.
        chat: The chat.

    Returns:
        The holder and the lease end, both ``None`` when the chat has no row.
    """
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", chat))
        return (None, None) if row is None else (row.lock_client_id, row.lock_expires_at)


def _expire_lease(engine: Engine, chat: str = _CHAT) -> None:
    """Move the chat's lease end into the past, as if its page closed.

    Args:
        engine: The test engine.
        chat: The chat.
    """
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", chat))
        assert row is not None
        row.lock_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()


def test_a_page_takes_and_renews_the_lease_and_another_page_cannot_write() -> None:
    """The first page gets the lease; a second page's lock call, save and delete are refused while it lives."""
    client, _, _ = _harness()

    first = _lock(client, "page-a")
    assert (first["held"], first["holder"], first["agent"]) == (True, "page-a", False)
    assert _lock(client, "page-a")["held"] is True
    assert client.get(_PATH).json() == {"revision": 0, "changed": False, "draft": None, "writer": None, "seq": None}
    second = _lock(client, "page-b")
    assert (second["held"], second["holder"]) == (False, "page-a")

    refused = client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-b"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == ENGLISH_MESSAGES["wizard.setup_draft.locked"]
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0}).status_code == 409
    assert client.delete(_PATH, params={"revision": 0, "writer": "page-b"}).status_code == 409
    saved = client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"})
    assert saved.json()["changed"] is True


def _reads_of_the_draft(engine: Engine, call: Callable[[], object]) -> int:
    """Count the statements of ``call`` that read the stored draft text.

    Args:
        engine: The test engine.
        call: The call to watch.

    Returns:
        The number of SELECT statements that name the ``draft_values`` or ``chat`` column.
    """
    statements: list[str] = []

    def record(*args: Any) -> None:
        """Keep the text of a statement.

        Args:
            *args: The event's arguments; the third is the statement.
        """
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", record)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert any("setup_drafts" in statement for statement in statements)
    columns = ("setup_drafts.draft_values", "setup_drafts.chat")
    return sum(any(column in statement for column in columns) for statement in statements)


def test_a_lease_call_reads_no_draft_and_a_save_reads_it_once() -> None:
    """A renewal, a refused page and an agent hold need the lease only; a save needs the old size only."""
    client, engine, _ = _harness()
    _put(client, _draft())
    _lock(client, "page-a")

    assert _reads_of_the_draft(engine, lambda: _lock(client, "page-a")) == 0
    assert _reads_of_the_draft(engine, lambda: _lock(client, "page-b")) == 0
    assert _reads_of_the_draft(engine, lambda: hold_agent_setup_lock(engine, _CHAT, 60)) == 0
    release_agent_setup_lock(engine, _CHAT)
    assert _reads_of_the_draft(engine, lambda: _put(client, _draft(values={"k": "2"}), base=1)) == 1
    assert _reads_of_the_draft(engine, lambda: _put(client, _draft(values={"k": "3"}), base=1)) == 1
    assert _stored(client) == _draft(values={"k": "2"})


def test_each_answer_shows_the_whole_slot_as_a_read_shows_it() -> None:
    """A first save, a later save, a stale save and a delete answer with the same slot as a read."""
    client, _, _ = _harness()

    def save(text: str, base: int, seq: int) -> dict[str, Any]:
        """Save from ``base`` as page-a.

        Args:
            text: The setup text.
            base: The revision the page read.
            seq: The page's count.

        Returns:
            The slot JSON.
        """
        params: dict[str, str | int] = {"base_revision": base, "writer": "page-a", "seq": seq}
        return client.put(_PATH, json=_draft(values={"k": text}), params=params).json()

    calls: list[tuple[Callable[[], dict[str, Any]], bool]] = [
        (lambda: save("one", 0, 1), True),
        (lambda: save("two", 1, 2), True),
        (lambda: save("stale", 1, 3), False),
        (lambda: _delete(client, 2), True),
    ]
    for call, changed in calls:
        answer = call()
        assert answer["changed"] is changed
        assert {**answer, "changed": False} == client.get(_PATH).json()


def test_take_over_moves_the_lease_and_an_ended_lease_is_free() -> None:
    """Take over moves a live lease to the new page; after a lease ends any page can write."""
    client, engine, _ = _harness()
    _lock(client, "page-a")

    moved = _lock(client, "page-b", take_over=True)
    assert (moved["held"], moved["holder"]) == (True, "page-b")
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"}).status_code == 409

    _expire_lease(engine)
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"}).json()["changed"]
    assert _lock(client, "page-c")["held"] is True


def test_a_stale_save_from_the_lease_holder_still_changes_nothing() -> None:
    """The lease does not replace the revision check."""
    client, _, _ = _harness()
    _lock(client, "page-a")
    client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"})

    stale = client.put(_PATH, json=_draft(values={"k": "stale"}), params={"base_revision": 0, "writer": "page-a"})

    assert (stale.status_code, stale.json()["changed"], stale.json()["revision"]) == (200, False, 1)


def test_a_lock_call_on_a_chat_with_no_draft_keeps_the_slot_empty() -> None:
    """The lease row reads as no draft, and the first save from revision 0 still lands."""
    client, _, _ = _harness()
    _lock(client, "page-a")

    assert _stored(client) is None
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"}).json()["revision"] == 1


def test_a_lock_body_with_a_bad_writer_is_refused() -> None:
    """A page id may not hold a ':', so no page can pose as the agent."""
    client, _, _ = _harness()
    body = {"conversation_id": _CHAT, "writer": AGENT_CLIENT_ID}
    assert client.post(_LOCK, json=body).status_code == 422


def test_the_agent_lease_blocks_pages_until_the_turn_releases_it() -> None:
    """An agent turn takes the lease from a page; no page can take it over; the release frees it."""
    client, engine, _ = _harness()
    _lock(client, "page-a")

    hold_agent_setup_lock(engine, _CHAT, 60)

    blocked = _lock(client, "page-a", take_over=True)
    assert (blocked["held"], blocked["holder"], blocked["agent"]) == (False, AGENT_CLIENT_ID, True)
    assert client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a"}).status_code == 409

    release_agent_setup_lock(engine, _CHAT)
    release_agent_setup_lock(engine, _CHAT)
    assert _lock(client, "page-a")["held"] is True


def test_the_agent_release_leaves_a_page_lease() -> None:
    """A release after a page took the lease does not end the page's lease."""
    client, engine, _ = _harness()
    _lock(client, "page-a")

    release_agent_setup_lock(engine, _CHAT)

    assert _lock(client, "page-b")["holder"] == "page-a"


def test_save_chat_setup_draft_raises_the_revision_and_reads_back() -> None:
    """The agent's save lands with no base revision, so an open page's next save is stale."""
    client, engine, _ = _harness()
    _put(client, _draft())

    with Session(engine) as session:
        assert (
            save_chat_setup_draft(session, "alice", _CHAT, _draft(values={"k": "agent"}), job_store=_store(engine)) == 2
        )
        session.commit()
    with Session(engine) as session:
        loaded = load_chat_setup_draft(session, "alice", _CHAT)
        assert load_chat_setup_draft(session, "alice", "chat-b") is None

    assert loaded == {**_draft(values={"k": "agent"}), "revision": 2}
    release_agent_setup_lock(engine, _CHAT)
    assert _put(client, _draft(values={"k": "page"}), base=1)["changed"] is False
    assert (_stored(client) or {}).get("values") == {"k": "agent"}


def test_save_chat_setup_draft_leaves_the_lease_and_makes_a_page_save_stale() -> None:
    """The agent's write takes no lease, so no lease outlives the turn; the page's older save is stale."""
    client, engine, _ = _harness()
    _lock(client, "page-a")

    with Session(engine) as session:
        save_chat_setup_draft(session, "alice", _CHAT, _draft(values={"k": "agent"}), job_store=_store(engine))
        session.commit()

    assert _lease(engine)[0] == "page-a"
    stale = client.put(_PATH, json=_draft(values={"k": "page"}), params={"base_revision": 0, "writer": "page-a"})
    assert stale.status_code == 200
    assert stale.json()["changed"] is False
    assert (_stored(client) or {}).get("values") == {"k": "agent"}


def test_save_chat_setup_draft_keeps_to_the_storage_budget() -> None:
    """The agent's larger draft past the budget gets the shared quota error and changes nothing."""
    client, engine, _ = _harness()
    _put(client, _draft(values={"k": "x" * 3000}, chat=None))

    with Session(engine) as session, pytest.raises(DomainError) as refused:
        save_chat_setup_draft(
            session, "alice", _CHAT, _draft(values={"k": "x" * 5000}, chat=None), job_store=_store(engine, 4000)
        )

    assert (refused.value.code, refused.value.status_code) == ("user.storage.quota_exceeded", 409)
    assert (_stored(client) or {}).get("values") == {"k": "x" * 3000}
    with Session(engine) as session:
        assert (
            save_chat_setup_draft(
                session, "alice", _CHAT, _draft(values={"k": "small"}, chat=None), job_store=_store(engine, 4000)
            )
            == 2
        )


def test_a_refused_agent_save_on_a_chat_with_no_row_leaves_no_row() -> None:
    """The empty row the save inserts goes away with the refused save's session."""
    _, engine, _ = _harness()
    # The real usage query shares the one in-memory connection and would commit
    # the save's open insert, which a real database keeps apart.
    store = SimpleNamespace(
        engine=engine,
        get_effective_user_storage_quota=lambda _username: 10,
        compute_user_storage=lambda _username: StorageUsage(total=0, breakdown={}),
    )

    with Session(engine) as session, pytest.raises(DomainError) as refused:
        save_chat_setup_draft(session, "alice", "chat-b", _draft(), job_store=store)

    assert refused.value.code == "user.storage.quota_exceeded"
    with Session(engine) as session:
        assert session.get(SetupDraftModel, ("alice", "chat-b")) is None


def test_a_page_take_over_on_a_cached_row_cannot_move_the_agent_lease() -> None:
    """The lease check reads the row as the lock finds it, not an older copy the session holds."""
    client, engine, _ = _harness()
    _put(client, _draft())
    with Session(engine) as session:
        cached = session.get(SetupDraftModel, ("alice", _CHAT))
        assert cached is not None
        assert cached.lock_client_id is None
        hold_agent_setup_lock(engine, _CHAT, 60)

        row, held = _take_lease(session, "alice", _CHAT, "page-a", 30, take_over=True)

        assert held is False
        assert row is not None
        assert row.lock_client_id == AGENT_CLIENT_ID
    assert _lease(engine)[0] == AGENT_CLIENT_ID


def test_save_chat_setup_draft_refuses_another_accounts_chat() -> None:
    """The agent helper keeps drafts inside the chat owner's account."""
    _, engine, _ = _harness()
    with Session(engine) as session, pytest.raises(DomainError):
        save_chat_setup_draft(session, "bob", _CHAT, _draft(), job_store=_store(engine))


def test_load_chat_setup_draft_reads_a_deleted_draft_as_none() -> None:
    """A deleted mark holds no setup."""
    client, engine, _ = _harness()
    _put(client, _draft())
    _delete(client, 1)
    with Session(engine) as session:
        assert load_chat_setup_draft(session, "alice", _CHAT) is None


def test_delete_removes_the_draft_and_its_chat() -> None:
    """Delete keeps only a mark with no setup, so the chat goes."""
    client, engine, _ = _harness()
    _put(client, _draft())

    assert _delete(client, 1) == {"revision": 2, "changed": True, "draft": None, "writer": None, "seq": None}

    assert client.get(_PATH).json() == {"revision": 2, "changed": False, "draft": None, "writer": None, "seq": None}
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert (row.deleted, row.draft_values, row.chat, row.revision) == (True, {}, None, 2)


def test_a_delete_keeps_a_draft_saved_after_its_read() -> None:
    """A delete from an old revision leaves the newer draft; a delete from the current one removes it."""
    client, _, _ = _harness()
    _put(client, _draft(values={"k": "first"}))
    _put(client, _draft(values={"k": "other device"}), base=1)

    assert _delete(client, 1)["changed"] is False
    assert _stored(client)["values"] == {"k": "other device"}

    assert _delete(client, 2)["changed"] is True
    assert _stored(client) is None


def test_a_save_sent_before_a_delete_cannot_bring_the_setup_back() -> None:
    """A save from before a delete that lands after it is refused; a save that read the delete is kept."""
    client, _, _ = _harness()
    _put(client, _draft())
    _delete(client, 1)

    late = _put(client, _draft(), base=1)

    assert late == {"revision": 2, "changed": False, "draft": None, "writer": None, "seq": None}
    assert _stored(client) is None
    assert _put(client, _draft(left_at=1), base=2)["changed"] is True


def _send_copy(client: TestClient, body: dict[str, object], base: int, copy_base: int, **save: object) -> dict:
    """Send a browser copy again from ``base`` and return the slot.

    Args:
        client: The test client.
        body: The copy.
        base: The revision the load read.
        copy_base: The revision the copy builds on.
        **save: The copy's ``writer`` and ``seq``, when it has them.

    Returns:
        The slot JSON.
    """
    params = {"base_revision": base, "copy_base": copy_base, **save}
    return client.put(_PATH, json=body, params=params).json()


def test_a_copy_whose_save_landed_is_refused_after_a_later_edit() -> None:
    """The page's save landed, another device edited after it: the copy sent again changes nothing."""
    client, _, _ = _harness()
    copy = _draft(values={"k": "page A"})
    client.put(_PATH, json=copy, params={"base_revision": 0, "writer": "page-a", "seq": 3})
    _put(client, _draft(values={"k": "device B"}), base=1)

    refused = _send_copy(client, copy, base=2, copy_base=0, writer="page-a", seq=3)

    assert (refused["changed"], refused["revision"]) == (False, 2)
    assert _stored(client)["values"] == {"k": "device B"}
    assert _send_copy(client, copy, base=2, copy_base=0, writer="page-a", seq=2)["changed"] is False


def test_a_copy_that_never_landed_goes_on_top_of_a_later_edit() -> None:
    """The page's save never landed, so its copy wins over another device's later edit."""
    client, _, _ = _harness()
    client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a", "seq": 1})
    _put(client, _draft(values={"k": "device B"}), base=1)
    copy = _draft(values={"k": "page A"})

    assert _send_copy(client, copy, base=2, copy_base=1, writer="page-a", seq=2)["changed"] is True
    assert _stored(client)["values"] == {"k": "page A"}


def test_the_slot_names_the_page_and_count_of_the_save_that_made_it() -> None:
    """A page can tell its own earlier save from another page's setup; a delete or an unmarked save names none."""
    client, _, _ = _harness()
    made = client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-a", "seq": 2}).json()
    assert (made["writer"], made["seq"]) == ("page-a", 2)
    stale = client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-b", "seq": 1}).json()
    assert (stale["changed"], stale["writer"], stale["seq"]) == (False, "page-a", 2)
    assert client.get(_PATH).json()["writer"] == "page-a"

    unmarked = _put(client, _draft(values={"k": "device B"}), base=1)
    assert (unmarked["writer"], unmarked["seq"]) == (None, None)
    client.put(_PATH, json=_draft(), params={"base_revision": 2, "writer": "page-a", "seq": 3})
    deleted = _delete(client, 3)
    assert (deleted["writer"], deleted["seq"]) == (None, None)


def test_a_copy_is_refused_after_a_delete_newer_than_its_base() -> None:
    """A submit or Start new after the copy's base keeps the slot empty; a delete the copy read does not."""
    client, _, _ = _harness()
    _put(client, _draft())
    _delete(client, 1)

    assert _send_copy(client, _draft(), base=2, copy_base=1, writer="page-a", seq=1)["changed"] is False
    assert _stored(client) is None
    assert _send_copy(client, _draft(), base=2, copy_base=2, writer="page-a", seq=1)["changed"] is True


def test_a_copy_older_than_a_delete_is_refused_after_a_new_save() -> None:
    """A new setup saved after a submit does not let an older copy bring the submitted setup back."""
    client, _, _ = _harness()
    client.put(_PATH, params={"base_revision": 0, "writer": "page-a", "seq": 1}, json=_draft())
    _delete(client, 1)
    client.put(_PATH, params={"base_revision": 2, "writer": "page-b", "seq": 1}, json=_draft(values={"k": "new"}))

    assert (
        _send_copy(client, _draft(values={"k": "old"}), base=3, copy_base=1, writer="page-a", seq=2)["changed"] is False
    )
    assert _send_copy(client, _draft(values={"k": "old"}), base=3, copy_base=1)["changed"] is False
    assert _stored(client)["values"] == {"k": "new"}


def test_a_delete_keeps_the_saves_and_the_list_keeps_recent_pages() -> None:
    """Each page keeps one entry with its highest count, and only the latest pages stay."""
    client, engine, _ = _harness()
    client.put(_PATH, json=_draft(), params={"base_revision": 0, "writer": "page-0", "seq": 5})
    client.put(_PATH, json=_draft(), params={"base_revision": 1, "writer": "page-0", "seq": 4})
    _delete(client, 2)
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert row is not None
        assert row.saves == [["page-0", 5, 2]]

    for n in range(1, SETUP_DRAFT_KEPT_WRITERS + 1):
        client.put(_PATH, json=_draft(), params={"base_revision": n + 2, "writer": f"page-{n}", "seq": 1})
    with Session(engine) as session:
        row = session.get(SetupDraftModel, ("alice", _CHAT))
        assert row is not None
        saves, evicted = row.saves, row.evicted_revision
    assert len(saves) == SETUP_DRAFT_KEPT_WRITERS
    assert saves[0] == ["page-1", 1, 4]
    assert evicted == 2


def test_a_copy_from_a_page_that_left_the_list_is_refused_when_it_may_have_landed() -> None:
    """A page that left the list may have landed its save; its copy from before that revision changes nothing."""
    client, _, _ = _harness()
    copy = _draft(values={"k": "page A"})
    client.put(_PATH, json=copy, params={"base_revision": 0, "writer": "page-a", "seq": 1})
    for n in range(1, SETUP_DRAFT_KEPT_WRITERS + 1):
        body = _draft(values={"k": f"device B {n}"})
        client.put(_PATH, json=body, params={"base_revision": n, "writer": f"page-b{n}", "seq": 1})
    revision = SETUP_DRAFT_KEPT_WRITERS + 1

    assert _send_copy(client, copy, base=revision, copy_base=0, writer="page-a", seq=1)["changed"] is False
    assert _send_copy(client, copy, base=revision, copy_base=0)["changed"] is False
    assert _stored(client)["values"] == {"k": f"device B {SETUP_DRAFT_KEPT_WRITERS}"}
    assert _send_copy(client, copy, base=revision, copy_base=1, writer="page-new", seq=1)["changed"] is True


def test_a_delete_before_the_first_save_arrives_refuses_that_save() -> None:
    """A delete with no stored draft still refuses a save sent before it."""
    client, _, _ = _harness()
    _delete(client, 0)

    assert _put(client, _draft())["changed"] is False
    assert _stored(client) is None


def test_large_chat_loses_its_oldest_messages_first() -> None:
    """A draft over the cap keeps the setup and the newest chat messages."""
    client, _, _ = _harness()
    text = "x" * 60_000
    messages = [{"role": "user", "content": f"{index}:{text}"} for index in range(200)]

    stored = _put(client, _draft(chat={"id": "setup-1", "kicked": [], "messages": messages}))["draft"]

    kept = stored["chat"]["messages"]
    assert 0 < len(kept) < len(messages)
    assert kept == messages[-len(kept) :]
    assert stored["values"] == _draft()["values"]
    stored_size = len(json.dumps(stored["values"]).encode()) + len(json.dumps(stored["chat"]).encode())
    assert stored_size <= SETUP_DRAFT_MAX_BYTES


def test_setup_over_the_cap_without_chat_is_rejected() -> None:
    """When the setup alone is too large, the save fails and stores nothing."""
    client, _, _ = _harness()

    response = client.put(
        _PATH, json=_draft(values={"k": "x" * (SETUP_DRAFT_MAX_BYTES + 1)}), params={"base_revision": 0}
    )

    assert response.status_code == 413
    assert response.json()["detail"] == ENGLISH_MESSAGES["wizard.setup_draft.too_large"]
    assert _stored(client) is None


def test_sweep_keeps_an_upload_the_draft_uses() -> None:
    """The sweep keeps the caller's referenced upload and purges the others."""
    client, engine, _ = _harness()
    _stage(engine, "kept")
    _stage(engine, "loose")
    _put(client, _draft(staged_dataset_id="kept"))

    assert purge_expired_staged_datasets(engine, max_age_seconds=600) == 1

    assert _staged_ids(engine) == {"kept"}


def test_another_accounts_draft_does_not_keep_an_upload() -> None:
    """A draft keeps only its own account's upload."""
    client, engine, caller = _harness()
    _stage(engine, "alice-upload", username="alice")
    caller["user"] = "bob"
    caller["chat"] = "bob-chat"
    _put(client, _draft(staged_dataset_id="alice-upload"))

    purge_expired_staged_datasets(engine, max_age_seconds=600)

    assert _staged_ids(engine) == set()


def test_delete_or_replace_releases_the_upload() -> None:
    """After the draft drops its upload, the next sweep purges it."""
    client, engine, _ = _harness()
    _stage(engine, "first")
    _stage(engine, "second")
    _put(client, _draft(staged_dataset_id="first"))
    _put(client, _draft(staged_dataset_id="second"), base=1)

    purge_expired_staged_datasets(engine, max_age_seconds=600)
    assert _staged_ids(engine) == {"second"}

    _delete(client, 2)
    purge_expired_staged_datasets(engine, max_age_seconds=600)
    assert _staged_ids(engine) == set()


def test_the_draft_counts_in_the_storage_budget() -> None:
    """The draft's bytes count in the caller's storage; a deleted draft counts almost nothing."""
    client, engine, _ = _harness()
    _put(client, _draft(values={"k": "x" * 5000}, chat=None))

    usage = compute_user_storage(engine, "alice")

    assert usage.total >= 5000
    assert usage.breakdown["staged_uploads"] == usage.total
    _delete(client, 1)
    assert compute_user_storage(engine, "alice").total < 10


def test_a_save_over_the_storage_budget_is_refused() -> None:
    """A larger draft past the budget gets the shared quota error; a smaller one still saves."""
    client, _, _ = _harness(quota_bytes=4000)
    _put(client, _draft(values={"k": "x" * 3000}, chat=None))

    over = client.put(_PATH, json=_draft(values={"k": "x" * 5000}, chat=None), params={"base_revision": 1})

    assert over.status_code == 409
    assert over.json()["detail"] == ENGLISH_MESSAGES["user.storage.quota_exceeded"].format(used_mb=0.0, quota_mb=0.0)
    assert _stored(client)["values"] == {"k": "x" * 3000}
    assert _put(client, _draft(values={"k": "small"}, chat=None), base=1)["changed"] is True


async def _run_turn(engine: Engine, source: AsyncIterator[dict[str, Any]]) -> None:
    """Run an agent turn on Alice's chat through the generalist persistence wrapper.

    Args:
        engine: The test engine.
        source: The turn's upstream events.
    """
    wrapped = agent_mod._wrap_with_persistence(source, job_store=_store(engine), conversation_id=_CHAT, title="t")
    async for _event in wrapped:
        pass


@pytest.fixture
def no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off the chat embedding that a persisted turn queues.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)


@pytest.mark.usefixtures("no_embed")
async def test_a_setup_write_tool_holds_the_agent_lease_until_the_turn_ends() -> None:
    """A tool in SETUP_DRAFT_WRITE_TOOLS takes the agent's lease for the turn; the turn's end frees it."""
    client, engine, _ = _harness()
    _lock(client, "page-a")
    seen: list[str | None] = []

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Start a setup write tool, record the lease, then end the turn."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "start_optimization", "input": {}}}
        seen.append(_lease(engine)[0])
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _run_turn(engine, _turn())

    assert seen == [AGENT_CLIENT_ID]
    assert _lease(engine) == (None, None)
    assert _lock(client, "page-a")["held"] is True


@pytest.mark.usefixtures("no_embed")
async def test_a_tool_that_writes_no_draft_takes_no_lease() -> None:
    """A tool outside SETUP_DRAFT_WRITE_TOOLS, also one with a wizard_state patch, leaves a page's lease."""
    client, engine, _ = _harness()
    _lock(client, "page-a")

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Run a tool that only returns a wizard_state patch."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "set_wizard_fields", "input": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "result": {"wizard_state": {"k": "v"}}}}
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _run_turn(engine, _turn())

    assert _lease(engine)[0] == "page-a"


def _serialize_store_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the turn's store calls one at a time.

    The threads share one SQLite connection here, so one thread's rollback can
    undo a write that another thread has not committed yet. On Postgres each
    thread has its own connection.

    Args:
        monkeypatch: Pytest fixture.
    """
    lock = threading.RLock()

    def _locked(call: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a store call so that it runs under the lock.

        Args:
            call: The store call.

        Returns:
            The wrapped call.
        """

        def _run(*args: Any, **kwargs: Any) -> Any:
            """Run the store call under the lock.

            Args:
                *args: The call's arguments.
                **kwargs: The call's keyword arguments.

            Returns:
                The call's result.
            """
            with lock:
                return call(*args, **kwargs)

        return _run

    for name in (
        "_persist_assistant_turn",
        "_write_activity",
        "hold_agent_setup_lock",
        "release_agent_setup_lock",
    ):
        monkeypatch.setattr(agent_mod, name, _locked(getattr(agent_mod, name)))


@pytest.mark.usefixtures("no_embed")
async def test_the_turn_heartbeat_renews_the_agent_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each heartbeat after the first hold renews the agent's lease.

    Args:
        monkeypatch: Pytest fixture.
    """
    _, engine, _ = _harness()
    holds: list[datetime | None] = []
    real_hold = agent_mod.hold_agent_setup_lock

    def _hold(*args: Any) -> None:
        """Hold the lease, then record its end.

        Args:
            *args: The real hold's arguments.
        """
        real_hold(*args)
        holds.append(_lease(engine)[1])

    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    monkeypatch.setattr(agent_mod, "hold_agent_setup_lock", _hold)
    _serialize_store_calls(monkeypatch)

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Start a setup write tool, wait for some heartbeats, then end the turn."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "start_optimization", "input": {}}}
        await asyncio.sleep(0.2)
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _run_turn(engine, _turn())

    assert len(holds) >= 2
    assert holds[-1] is not None
    assert holds[0] is not None
    assert holds[-1] > holds[0]
    assert _lease(engine) == (None, None)


@pytest.mark.usefixtures("no_embed")
async def test_a_cancel_during_the_first_hold_still_frees_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel that lands while the first hold runs in its thread waits for that hold, then frees the lease.

    Args:
        monkeypatch: Pytest fixture.
    """
    _, engine, _ = _harness()
    started = threading.Event()
    gate = threading.Event()
    real_hold = agent_mod.hold_agent_setup_lock

    def _slow_hold(*args: Any) -> None:
        """Hold the lease only after the test opens the gate.

        Args:
            *args: The real hold's arguments.
        """
        started.set()
        gate.wait(5)
        real_hold(*args)

    monkeypatch.setattr(agent_mod, "hold_agent_setup_lock", _slow_hold)

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Start a setup write tool, then never end."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "start_optimization", "input": {}}}
        await asyncio.Event().wait()

    task = asyncio.create_task(_run_turn(engine, _turn()))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _lease(engine) == (None, None)


@pytest.mark.usefixtures("no_embed")
async def test_a_stream_cancelled_by_its_task_group_still_frees_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disconnect cancels the stream's anyio scope at every await; the salvage write and the lease release still run.

    Args:
        monkeypatch: Pytest fixture.
    """
    _, engine, _ = _harness()
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.02)
    _serialize_store_calls(monkeypatch)
    tool_ended = anyio.Event()

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """End a setup write tool, then never end the turn."""
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "start_optimization", "input": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "status": "ok", "result": {}}}
        tool_ended.set()
        await asyncio.Event().wait()

    async with anyio.create_task_group() as group:
        group.start_soon(_run_turn, engine, _turn())
        await tool_ended.wait()
        assert _lease(engine)[0] == AGENT_CLIENT_ID
        group.cancel_scope.cancel()

    assert _lease(engine) == (None, None)
    await asyncio.sleep(0.1)
    assert _lease(engine) == (None, None)
    with Session(engine) as session:
        assert session.query(AgentMessageModel).filter_by(conversation_id=_CHAT, role="assistant").count() == 1
