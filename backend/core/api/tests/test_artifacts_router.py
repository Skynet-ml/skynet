"""Tests for the artifact routes (SKY-1046).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover the rollout switch, owner isolation, every route, the 1 MB limit,
the exact-match update, chat deletion, the ``agent`` tag and the
``artifacts_enabled`` field of the experience profile.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...storage.artifacts import MAX_CONTENT_BYTES
from ...storage.models import AgentConversationModel, ArtifactModel, ArtifactVersionModel, Base
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.agent_history import create_agent_history_router
from ..routers.artifacts import create_artifacts_router
from ..routers.experience import create_experience_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_ROUTES = {
    ("POST", "/artifacts"): "create_artifact",
    ("POST", "/artifacts/{artifact_id}/rewrite"): "rewrite_artifact",
    ("POST", "/artifacts/{artifact_id}/update"): "update_artifact",
    ("GET", "/artifacts"): "list_artifacts",
    ("GET", "/artifacts/{artifact_id}"): "get_artifact",
    ("GET", "/artifacts/{artifact_id}/versions"): "list_artifact_versions",
    ("GET", "/artifacts/{artifact_id}/versions/{number}"): "get_artifact_version",
    ("DELETE", "/artifacts/{artifact_id}"): "delete_artifact",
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

        self.client = TestClient(self.app)
        with Session(self.store.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(AgentConversationModel(id="chat-b", username="bob", title="b"))
            session.commit()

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
def harness(monkeypatch: pytest.MonkeyPatch) -> _Harness:
    """Build a harness with the artifact switch on.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The harness.
    """
    monkeypatch.setattr(settings, "artifacts_enabled", True)
    return _Harness()


def test_every_route_is_404_when_the_switch_is_off(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the switch off, every artifact route answers 404, also for an existing artifact."""
    created = harness.create()
    monkeypatch.setattr(settings, "artifacts_enabled", False)
    aid = created["id"]
    responses = [
        harness.client.post(
            "/artifacts", json={"conversation_id": "chat-a", "kind": "code", "title": "t", "content": "x"}
        ),
        harness.client.post(f"/artifacts/{aid}/rewrite", json={"content": "x"}),
        harness.client.post(f"/artifacts/{aid}/update", json={"old_string": "one", "new_string": "two"}),
        harness.client.get("/artifacts", params={"conversation_id": "chat-a"}),
        harness.client.get(f"/artifacts/{aid}"),
        harness.client.get(f"/artifacts/{aid}/versions"),
        harness.client.get(f"/artifacts/{aid}/versions/1"),
        harness.client.delete(f"/artifacts/{aid}"),
    ]
    assert [r.status_code for r in responses] == [404] * 8
    assert {r.json()["code"] for r in responses} == {"artifacts.not_found"}


def test_create_get_and_list(harness: _Harness) -> None:
    """Create returns the contract fields; get and list return the same artifact."""
    created = harness.create(dataset_id="ds-1", message_id="msg-1")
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
    assert created["dataset_id"] == "ds-1"
    assert created["budget_cap_cents"] is None
    assert harness.client.get(f"/artifacts/{created['id']}").json() == created
    listed = harness.client.get("/artifacts", params={"conversation_id": "chat-a"}).json()
    assert [a["id"] for a in listed] == [created["id"]]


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
        harness.client.post(
            "/artifacts", json={"conversation_id": "chat-a", "kind": "code", "title": "t", "content": "x"}
        ),
    ]
    assert [r.status_code for r in responses] == [404] * 7
    assert harness.client.get("/artifacts", params={"conversation_id": "chat-a"}).json() == []
    harness.user = _ALICE
    assert harness.client.get(f"/artifacts/{aid}").json()["latest_version"] == 1


def test_delete_removes_the_artifact(harness: _Harness) -> None:
    """Delete answers 204 and the artifact and its versions are gone."""
    aid = harness.create()["id"]
    assert harness.client.delete(f"/artifacts/{aid}").status_code == 204
    assert harness.client.get(f"/artifacts/{aid}").status_code == 404
    with Session(harness.store.engine) as session:
        assert session.scalar(select(func.count()).select_from(ArtifactVersionModel)) == 0


@pytest.mark.parametrize("bulk", [False, True])
def test_deleting_the_chat_deletes_its_artifacts(harness: _Harness, bulk: bool) -> None:
    """Deleting a chat, alone or in bulk, deletes its artifacts and their versions."""
    harness.create()
    if bulk:
        response = harness.client.post("/agent/conversations/bulk-delete", json={"ids": ["chat-a"]})
        assert response.json()["deleted"] == ["chat-a"]
    else:
        assert harness.client.delete("/agent/conversations/chat-a").status_code == 204
    with Session(harness.store.engine) as session:
        assert session.scalar(select(func.count()).select_from(ArtifactModel)) == 0
        assert session.scalar(select(func.count()).select_from(ArtifactVersionModel)) == 0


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


@pytest.mark.parametrize("enabled", [False, True])
def test_experience_profile_reports_the_switch(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """``GET /account/experience`` returns ``artifacts_enabled``."""
    monkeypatch.setattr(settings, "artifacts_enabled", enabled)
    response = harness.client.get("/account/experience")
    assert response.status_code == 200
    assert response.json()["artifacts_enabled"] is enabled
