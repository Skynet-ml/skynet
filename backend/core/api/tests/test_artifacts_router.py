"""Tests for the artifact routes (SKY-1046).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover owner isolation, every route, the 1 MB limit, the exact-match
update, chat deletion and the ``agent`` tag.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...storage import artifacts as artifacts_storage
from ...storage.artifacts import MAX_CONTENT_BYTES, ArtifactLibraryStore
from ...storage.models import (
    AgentConversationModel,
    ArtifactVersionModel,
    Base,
    DatasetModel,
    DatasetShareGrantModel,
)
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.agent_history import create_agent_history_router
from ..routers.artifacts import create_artifacts_router
from ..routers.experience import create_experience_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_ALICE_ADMIN = AuthenticatedUser(username="alice", role="admin", groups=())
_ROUTES = {
    ("POST", "/artifacts"): "create_artifact",
    ("POST", "/artifacts/{artifact_id}/rewrite"): "rewrite_artifact",
    ("POST", "/artifacts/{artifact_id}/update"): "update_artifact",
    ("GET", "/artifacts"): "list_artifacts",
    ("GET", "/artifacts/{artifact_id}"): "get_artifact",
    ("GET", "/artifacts/{artifact_id}/versions"): "list_artifact_versions",
    ("GET", "/artifacts/{artifact_id}/versions/{number}"): "get_artifact_version",
    ("DELETE", "/artifacts/{artifact_id}"): "delete_artifact",
    ("PATCH", "/artifacts/{artifact_id}"): "rename_artifact",
}


def _foreign_keys_on(dbapi_connection: object, _record: object) -> None:
    """Turn on SQLite foreign keys, so deletes cascade as in Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record (unused).
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")  # type: ignore[attr-defined]


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        event.listen(self._engine, "connect", _foreign_keys_on)
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


class _Harness:
    """One app on one store, with a switch for the signed-in user."""

    def __init__(self) -> None:
        """Mount the artifact, chat-history and experience routers on a fresh store."""
        self.store = _MemStore()
        self.user = _ALICE
        self.app = FastAPI()
        self.app.include_router(create_artifacts_router(job_store=self.store))
        self.app.include_router(create_agent_history_router(job_store=self.store))
        self.app.include_router(create_experience_router(job_store=self.store))
        self.app.dependency_overrides[get_authenticated_user] = lambda: self.user

        @self.app.exception_handler(DomainError)
        async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
            """Mirror the app-level envelope so tests can assert on ``code``."""
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": exc.code, "params": exc.params},
            )

        @self.app.exception_handler(RequestValidationError)
        async def _validation_error_handler(_request, _exc: RequestValidationError) -> JSONResponse:
            """Mirror the app-level 422, which does not echo the input back."""
            return JSONResponse(status_code=422, content={"code": "invalid_request"})

        self.client = TestClient(self.app)
        with Session(self.store.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(AgentConversationModel(id="chat-b", username="bob", title="b"))
            for dataset_id, owner in (("ds-alice", "alice"), ("ds-bob", "bob")):
                session.add(
                    DatasetModel(
                        id=dataset_id,
                        owner_username=owner,
                        name=dataset_id,
                        row_count=1,
                        column_count=1,
                        byte_size=1,
                        stored_bytes=1,
                        content_hash="0" * 64,
                    )
                )
            session.commit()
            session.add(
                DatasetShareGrantModel(dataset_id="ds-bob", grantee_username="alice", role="editor", created_by="bob")
            )
            session.commit()

    def post_escaped(self, path: str, body: dict) -> object:
        """Post a JSON body with every non-ASCII character escaped, as a lone surrogate needs.

        Args:
            path: The route.
            body: The body.

        Returns:
            The response.
        """
        return self.client.post(path, content=json.dumps(body), headers={"content-type": "application/json"})

    def create(self, **overrides: object) -> dict:
        """Create an artifact as the current user and return its body.

        Args:
            overrides: Fields that replace the defaults of the request.

        Returns:
            The response body.
        """
        body = {"conversation_id": "chat-a", "kind": "markdown", "title": "Notes", "content": "# one"}
        body.update(overrides)
        response = self.client.post("/artifacts", json=body)
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def harness() -> _Harness:
    """Build a harness with the artifact router mounted.

    Returns:
        The harness.
    """
    return _Harness()


def test_create_get_and_list(harness: _Harness) -> None:
    """Create returns the contract fields; get and list return the same artifact."""
    created = harness.create(dataset_id="ds-alice", message_id="msg-1")
    assert set(created) == {
        "id",
        "conversation_id",
        "kind",
        "title",
        "dataset_id",
        "budget_cap_cents",
        "latest_version",
        "content",
        "created_at",
        "updated_at",
    }
    assert created["latest_version"] == 1
    assert created["dataset_id"] == "ds-alice"
    assert created["budget_cap_cents"] is None
    assert harness.client.get(f"/artifacts/{created['id']}").json() == created
    listed = harness.client.get("/artifacts").json()
    assert listed == [
        {
            "id": created["id"],
            "conversation_id": "chat-a",
            "conversation_title": "a",
            "kind": "markdown",
            "title": "Notes",
            "latest_version": 1,
            "created_at": created["created_at"],
            "updated_at": created["updated_at"],
        }
    ]


def test_list_holds_the_artifacts_of_every_chat_of_the_caller(harness: _Harness) -> None:
    """The list needs no chat id: it holds the caller's artifacts from all chats and no other account's."""
    with Session(harness.store.engine) as session:
        session.add(AgentConversationModel(id="chat-a2", username="alice", title="a2"))
        session.commit()
    first = harness.create()["id"]
    second = harness.create(conversation_id="chat-a2")["id"]
    harness.user = _BOB
    bobs = harness.create(conversation_id="chat-b")["id"]
    assert [a["id"] for a in harness.client.get("/artifacts").json()] == [bobs]
    harness.user = _ALICE
    listed = harness.client.get("/artifacts").json()
    assert {(a["id"], a["conversation_id"]) for a in listed} == {(first, "chat-a"), (second, "chat-a2")}


def test_rewrite_update_and_versions(harness: _Harness) -> None:
    """Rewrite and update add versions; the version routes return each one."""
    aid = harness.create(message_id="m1")["id"]
    rewritten = harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": "# two\nbody", "message_id": "m2"})
    assert rewritten.status_code == 200
    assert rewritten.json()["latest_version"] == 2
    updated = harness.client.post(
        f"/artifacts/{aid}/update", json={"old_string": "body", "new_string": "text", "message_id": "m3"}
    )
    assert updated.status_code == 200
    assert (updated.json()["latest_version"], updated.json()["content"]) == (3, "# two\ntext")
    versions = harness.client.get(f"/artifacts/{aid}/versions").json()
    assert [(v["number"], v["content"], v["message_id"]) for v in versions] == [
        (1, "# one", "m1"),
        (2, "# two\nbody", "m2"),
        (3, "# two\ntext", "m3"),
    ]
    assert set(versions[0]) == {"artifact_id", "number", "content", "message_id", "created_at"}
    one = harness.client.get(f"/artifacts/{aid}/versions/1")
    assert (one.status_code, one.json()["content"]) == (200, "# one")
    assert harness.client.get(f"/artifacts/{aid}/versions/9").status_code == 404


@pytest.mark.parametrize(
    ("content", "code"), [("no match", "artifacts.update.no_match"), ("ab ab", "artifacts.update.multiple_matches")]
)
def test_update_needs_exactly_one_match(harness: _Harness, content: str, code: str) -> None:
    """An update answers 422 when the text occurs 0 times or more than once."""
    aid = harness.create(content=content)["id"]
    response = harness.client.post(f"/artifacts/{aid}/update", json={"old_string": "ab", "new_string": "x"})
    assert (response.status_code, response.json()["code"]) == (422, code)
    assert harness.client.get(f"/artifacts/{aid}").json()["latest_version"] == 1


def test_content_above_one_megabyte_is_413(harness: _Harness) -> None:
    """Create, rewrite and update answer 413 when the content is above 1 MB."""
    too_big = "x" * (MAX_CONTENT_BYTES + 1)
    response = harness.client.post(
        "/artifacts", json={"conversation_id": "chat-a", "kind": "code", "title": "t", "content": too_big}
    )
    assert (response.status_code, response.json()["code"]) == (413, "artifacts.content_too_large")
    aid = harness.create(content="x" * MAX_CONTENT_BYTES)["id"]
    assert harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": too_big}).status_code == 413
    grown = harness.client.post(
        f"/artifacts/{aid}/update", json={"old_string": "x" * MAX_CONTENT_BYTES, "new_string": too_big}
    )
    assert grown.status_code == 413


def test_unknown_kind_is_422(harness: _Harness) -> None:
    """Only the eight kinds are accepted."""
    response = harness.client.post(
        "/artifacts", json={"conversation_id": "chat-a", "kind": "pdf", "title": "t", "content": "x"}
    )
    assert response.status_code == 422


# Pydantic refuses a lone surrogate in a string field with a length limit
# (title, message_id, old_string), so that field answers the plain validation
# 422. Every other value reaches the store, which refuses it with its own code.
@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_unstorable_text_is_422(harness: _Harness, bad: str) -> None:
    """A NUL or a lone surrogate in a written text field answers 422 and writes nothing."""
    limited = "invalid_request" if "\ud800" in bad else "artifacts.text_unstorable"
    stored = "artifacts.text_unstorable"
    # Stored content never holds a NUL, so a NUL old_string simply does not match.
    no_match = "invalid_request" if "\ud800" in bad else "artifacts.update.no_match"
    base = {"conversation_id": "chat-a", "kind": "code", "title": "t", "content": "x"}
    aid = harness.create(content="one")["id"]
    writes = [
        ("/artifacts", {**base, "title": bad}, limited),
        ("/artifacts", {**base, "content": bad}, stored),
        ("/artifacts", {**base, "message_id": bad}, limited),
        (f"/artifacts/{aid}/rewrite", {"content": bad}, stored),
        (f"/artifacts/{aid}/rewrite", {"content": "x", "message_id": bad}, limited),
        (f"/artifacts/{aid}/update", {"old_string": "one", "new_string": bad}, stored),
        (f"/artifacts/{aid}/update", {"old_string": "one", "new_string": "x", "message_id": bad}, limited),
        (f"/artifacts/{aid}/update", {"old_string": bad, "new_string": "x"}, no_match),
    ]
    for path, body, code in writes:
        response = harness.post_escaped(path, body)
        assert (response.status_code, response.json()["code"]) == (422, code), body
    assert harness.client.get(f"/artifacts/{aid}").json()["latest_version"] == 1
    assert [a["id"] for a in harness.client.get("/artifacts").json()] == [aid]


@pytest.mark.parametrize(
    ("user", "dataset_id", "status"),
    [
        (_ALICE, "ds-alice", 201),
        (_ALICE, "ds-bob", 404),
        (_ALICE, "ds-missing", 404),
        (_ALICE, "ds\x00", 404),
        (_ALICE_ADMIN, "ds-alice", 201),
        (_ALICE_ADMIN, "ds-bob", 404),
        (_ALICE_ADMIN, "ds-missing", 404),
    ],
)
def test_create_binds_only_an_owned_dataset(
    harness: _Harness, user: AuthenticatedUser, dataset_id: str, status: int
) -> None:
    """Only the caller's own dataset binds; a shared, foreign or missing dataset answers 404, also for an admin."""
    harness.user = user
    response = harness.post_escaped(
        "/artifacts",
        {"conversation_id": "chat-a", "kind": "code", "title": "t", "content": "x", "dataset_id": dataset_id},
    )
    assert response.status_code == status, response.text
    if status == 201:
        assert response.json()["dataset_id"] == "ds-alice"
    else:
        assert response.json()["code"] == "dataset.library.not_found"
        assert harness.client.get("/artifacts").json() == []


def test_another_account_gets_404(harness: _Harness) -> None:
    """Another account gets 404 for every route on the artifact and cannot use the chat."""
    aid = harness.create()["id"]
    harness.user = _BOB
    responses = [
        harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": "x"}),
        harness.client.post(f"/artifacts/{aid}/update", json={"old_string": "one", "new_string": "two"}),
        harness.client.get(f"/artifacts/{aid}"),
        harness.client.get(f"/artifacts/{aid}/versions"),
        harness.client.get(f"/artifacts/{aid}/versions/1"),
        harness.client.delete(f"/artifacts/{aid}"),
        harness.client.patch(f"/artifacts/{aid}", json={"title": "Taken"}),
        harness.client.post(
            "/artifacts", json={"conversation_id": "chat-a", "kind": "code", "title": "t", "content": "x"}
        ),
    ]
    assert [r.status_code for r in responses] == [404] * 8
    assert harness.client.get("/artifacts").json() == []
    harness.user = _ALICE
    assert harness.client.get(f"/artifacts/{aid}").json()["latest_version"] == 1


def test_delete_removes_the_artifact(harness: _Harness) -> None:
    """Delete answers 204 and the artifact and its versions are gone."""
    aid = harness.create()["id"]
    assert harness.client.delete(f"/artifacts/{aid}").status_code == 204
    assert harness.client.get(f"/artifacts/{aid}").status_code == 404
    with Session(harness.store.engine) as session:
        assert session.scalar(select(func.count()).select_from(ArtifactVersionModel)) == 0


def test_rename_changes_only_the_title(harness: _Harness) -> None:
    """Rename changes the title and keeps the content and the version number."""
    aid = harness.create()["id"]
    response = harness.client.patch(f"/artifacts/{aid}", json={"title": "Labels"})
    assert response.status_code == 200, response.text
    assert (response.json()["title"], response.json()["latest_version"], response.json()["content"]) == (
        "Labels",
        1,
        "# one",
    )
    assert harness.client.get("/artifacts").json()[0]["title"] == "Labels"
    assert harness.client.patch(f"/artifacts/{aid}", json={"title": ""}).status_code == 422


@pytest.mark.parametrize("bulk", [False, True])
def test_deleting_the_chat_keeps_its_artifacts(harness: _Harness, bulk: bool) -> None:
    """Deleting a chat, alone or in bulk, keeps its artifacts; they lose only the chat link."""
    aid = harness.create()["id"]
    if bulk:
        response = harness.client.post("/agent/conversations/bulk-delete", json={"ids": ["chat-a"]})
        assert response.json()["deleted"] == ["chat-a"]
    else:
        assert harness.client.delete("/agent/conversations/chat-a").status_code == 204
    artifact = harness.client.get(f"/artifacts/{aid}").json()
    assert (artifact["conversation_id"], artifact["content"]) == (None, "# one")
    [listed] = harness.client.get("/artifacts").json()
    assert (listed["id"], listed["conversation_id"], listed["conversation_title"]) == (aid, None, None)
    rewritten = harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": "# two"})
    assert rewritten.json()["latest_version"] == 2


def test_routes_are_agent_tools() -> None:
    """Each route carries the ``agent`` tag and its tool name."""
    app = FastAPI()
    app.include_router(create_artifacts_router(job_store=_MemStore()))
    found = {}
    for path, item in app.openapi()["paths"].items():
        for method, operation in item.items():
            assert "agent" in operation["tags"]
            found[(method.upper(), path)] = operation["operationId"]
    assert found == _ROUTES


def test_every_artifact_version_goes_to_the_library(harness: _Harness) -> None:
    """Create makes one library entry; each new version adds a version to that same entry."""
    library = ArtifactLibraryStore(harness.store.engine)
    created = harness.create()
    entries = library.list_entries("alice")
    assert [(entry.title, entry.latest_version) for entry in entries] == [("Notes", 1)]
    harness.client.post(f"/artifacts/{created['id']}/rewrite", json={"content": "# two"})
    harness.client.post(f"/artifacts/{created['id']}/update", json={"old_string": "two", "new_string": "three"})
    entries = library.list_entries("alice")
    assert [(entry.title, entry.latest_version) for entry in entries] == [("Notes", 3)]
    assert library.list_entries("bob") == []


def test_one_turn_makes_one_library_version(harness: _Harness) -> None:
    """Writes from one chat message merge into one library version; the next message adds one."""
    library = ArtifactLibraryStore(harness.store.engine)
    aid = harness.create(message_id="m1")["id"]
    for word in ("two", "three"):
        harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": f"# {word}", "message_id": "m1"})
    [entry] = library.list_entries("alice")
    assert entry.latest_version == 1
    assert library.get("alice", entry.id)[1] == "# three"
    harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": "# four", "message_id": "m2"})
    [entry] = library.list_entries("alice")
    assert entry.latest_version == 2
    assert library.get("alice", entry.id)[1] == "# four"


def test_a_library_error_does_not_fail_the_artifact_write(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A library save that fails (a version race on a shared entry) is logged; the write still succeeds.

    Args:
        harness: The harness.
        monkeypatch: Pytest monkeypatch fixture.
        caplog: Pytest log capture fixture.
    """
    created = harness.create()

    def _fail(*_args: object, **_kwargs: object) -> None:
        """Fail as a lost version race fails.

        Raises:
            IntegrityError: Always.
        """
        raise IntegrityError("INSERT", {}, Exception("duplicate version"))

    monkeypatch.setattr(ArtifactLibraryStore, "save", _fail)
    response = harness.client.post(f"/artifacts/{created['id']}/rewrite", json={"content": "# two"})
    assert response.status_code == 200, response.text
    assert harness.client.get(f"/artifacts/{created['id']}").json()["content"] == "# two"
    assert "Failed to save an artifact to the library" in caplog.text


def test_a_full_library_does_not_fail_the_artifact_write(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The write succeeds and the library keeps its entries when the library is full."""
    monkeypatch.setattr(artifacts_storage, "MAX_LIBRARY_ENTRIES", 1)
    harness.create(title="First")
    harness.create(title="Second")
    assert [entry.title for entry in ArtifactLibraryStore(harness.store.engine).list_entries("alice")] == ["First"]
    assert len(harness.client.get("/artifacts").json()) == 2
