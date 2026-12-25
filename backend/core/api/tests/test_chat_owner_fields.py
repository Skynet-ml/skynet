"""Only a chat's owner sees its repository binding, environment and pane tabs, on every route that returns a chat."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr, TypeAdapter
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...registry.core import ServiceRegistry
from ...storage.models import AgentConversationModel, AgentMessageModel, Base
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.agent_history import create_agent_history_router
from ..routers.chat_environments import create_chat_environments_router
from ..routers.chat_share import create_chat_share_router
from ..routers.submissions import _bind_setup_chat
from .test_run_setup_chat import _client as run_client
from .test_run_setup_chat import _store

_CHAT = "c1"
_PRIVATE = ("alice/private", "env-of-alice", "/Users/alice/tab", "alice/added")
_ROLES = ("alice", "bob", "carol", "guest")

# Each route that returns a chat, a request to it, and the roles that see the owner's fields and that get a chat.
# The run's chat is the setup part only, without a binding; ``test_the_run_chat_has_no_owner_fields`` covers it.
_ROUTES: list[tuple[str, str, dict[str, Any] | None, set[str], set[str]]] = [
    ("GET", "/agent/conversations", None, {"alice"}, set(_ROLES)),
    ("GET", "/agent/conversations/{conversation_id}", None, {"alice"}, {"alice", "bob"}),
    ("PATCH", "/agent/conversations/{conversation_id}", {"title": "New"}, {"alice"}, {"alice", "bob"}),
    ("POST", "/agent/conversations/{conversation_id}/fork", {"user_turns": 1}, {"alice"}, {"alice"}),
    ("GET", "/agent/share/{token}", None, set(), set(_ROLES)),
    ("POST", "/agent/share/{token}/fork", None, set(), set(_ROLES)),
    ("GET", "/agent/shared-with-me", None, set(), set(_ROLES)),
]
_RUN_CHAT = ("GET", "/optimizations/{optimization_id}/chat")


@pytest.fixture
def shared() -> SimpleNamespace:
    """Store a chat of alice with an editor (bob), a viewer (carol) and an open link.

    Returns:
        ``call(username, method, path, body)`` and the link ``token``.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id=_CHAT,
                username="alice",
                title="Plan",
                repo_provider="github",
                repository=_PRIVATE[0],
                environment_id=_PRIVATE[1],
                extra_repositories=[{"repository": _PRIVATE[3], "repo_branch": None}],
                pane_tabs={"tabs": [{"id": "d1", "kind": "data", "ref": _PRIVATE[2]}]},
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(AgentMessageModel(conversation_id=_CHAT, role="user", content="hi", created_at=now))
        session.commit()
    state = SimpleNamespace(user="alice")
    app = FastAPI()
    store = SimpleNamespace(engine=engine)
    app.include_router(create_chat_share_router(job_store=store))
    app.include_router(create_agent_history_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=state.user, role="user", groups=()
    )
    # A refused call is an answer here, not a crash.
    client = TestClient(app, raise_server_exceptions=False)

    def call(username: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Send one request as a user.

        Args:
            username: The caller.
            method: The HTTP method.
            path: The path.
            body: The JSON body.

        Returns:
            The response.
        """
        state.user = username
        return client.request(method, path, json=body)

    sharing = f"/agent/conversations/{_CHAT}/sharing"
    token = call("alice", "PUT", sharing, {"general_access": "anyone"}).json()["token"]
    for name, role in (("bob", "editor"), ("carol", "viewer")):
        assert call("alice", "POST", f"{sharing}/members", {"username": name, "role": role}).is_success
    return SimpleNamespace(call=call, token=token)


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(("method", "path", "body", "sees", "opens"), _ROUTES, ids=[f"{r[0]} {r[1]}" for r in _ROUTES])
def test_only_the_owner_sees_the_owner_fields(
    shared: SimpleNamespace,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    sees: set[str],
    opens: set[str],
    role: str,
) -> None:
    """The owner, an editor, a viewer and a link guest get only their own part of a chat."""
    response = shared.call(role, method, path.format(conversation_id=_CHAT, token=shared.token), body)
    assert response.is_success is (role in opens)
    found = [value for value in _PRIVATE if value in response.text]
    assert bool(found) is (role in sees), found


def test_the_run_chat_has_no_owner_fields() -> None:
    """The setup chat of a run shows no binding to its user or to an admin."""
    store = _store()
    _bind_setup_chat(store, "opt-1", "alice", "c-alice")
    with Session(store.engine) as session:
        for row in session.query(AgentConversationModel):
            row.repo_provider, row.repository, row.environment_id = "github", _PRIVATE[0], _PRIVATE[1]
            row.pane_tabs = {"tabs": [{"id": "d1", "kind": "data", "ref": _PRIVATE[2]}]}
            row.extra_repositories = [{"repository": _PRIVATE[3], "repo_branch": None}]
        session.commit()
    for name, role in (("alice", "user"), ("root", "admin")):
        response = run_client(store, name, role).get("/optimizations/opt-1/chat")
        assert response.status_code == 200
        assert not [value for value in _PRIVATE if value in response.text]


def test_the_table_names_every_route_that_returns_a_chat() -> None:
    """A new route whose answer can hold an environment id must join the table above."""
    with (
        patch("core.api.app.get_job_store", return_value=MagicMock()),
        patch("core.api.app.get_worker", return_value=MagicMock()),
    ):
        application = create_app(registry=ServiceRegistry())
    returning = {
        (method, route.path)
        for route in application.routes
        if isinstance(route, APIRoute) and route.response_model is not None
        for method in route.methods
        if '"environment_id"' in json.dumps(TypeAdapter(route.response_model).json_schema())
    }
    listed = {(method, path) for method, path, *_ in _ROUTES} | {_RUN_CHAT}
    assert returning
    assert returning <= listed


def test_no_log_or_error_holds_a_variable_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A refused or a failed save names the line or the field, never the value."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    caplog.set_level("DEBUG")
    # No table exists, so a valid body ends in a database error with its parameters.
    broken = SimpleNamespace(engine=create_engine("sqlite://", poolclass=StaticPool))
    with (
        patch("core.api.app.get_job_store", return_value=MagicMock()),
        patch("core.api.app.get_worker", return_value=MagicMock()),
    ):
        application = create_app(registry=ServiceRegistry())
    application.router.routes[:] = [
        route for route in application.router.routes if "/agent/environments" not in getattr(route, "path", "")
    ]
    application.include_router(create_chat_environments_router(job_store=broken))
    application.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    client = TestClient(application, raise_server_exceptions=False)
    secret = "hunter2-value"
    bodies = [
        {"name": "Web", "variables": f"KEY={secret}"},
        {"name": "Web", "variables": f"KEY={secret}\n{secret} is no line"},
        {"name": " ", "variables": f"KEY={secret}"},
        {"name": "Web", "variables": [f"KEY={secret}"]},
        {"name": "Web", "variables": f"KEY={secret}" + "x" * 40_000},
    ]
    for body in bodies:
        response = client.post("/agent/environments", json=body)
        assert response.status_code >= 400
        assert secret not in response.text
    assert secret not in caplog.text
