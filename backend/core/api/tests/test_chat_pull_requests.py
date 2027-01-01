"""Tests for the routes of the pull requests that a web chat opened (SKY-1409)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import settings
from ...service_gateway.agents.chat_pull_requests import MAX_FOLLOW_UP_TURNS
from ...service_gateway.tests.chat_repo_rig import RepoChat
from ...storage.models import AgentConversationModel, ChatPullRequestModel, ChatShareGrantModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.chat_pull_requests import create_chat_pull_requests_router

LIST = "/agent/conversations/chat-1/pull-requests"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give a chat that opened one pull request, through the approved publish.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the GitHub calls.

    Returns:
        The chat.
    """
    chat = RepoChat(tmp_path, monkeypatch)
    chat.run("echo edited > repo/app.py")
    assert chat.send(chat.prepare())["number"] == 1
    return chat


def _client(chat: RepoChat, username: str = "alice", channel: str | None = None) -> TestClient:
    """Sign a user in.

    Args:
        chat: The chat.
        username: The account.
        channel: How the request signed in; ``api_token`` for an API token.

    Returns:
        The client.
    """
    server = FastAPI()

    @server.exception_handler(DomainError)
    async def fail(_request: Any, error: DomainError) -> Any:
        """Answer an error as the app does.

        Returns:
            The response.
        """
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    def user(request: Request) -> AuthenticatedUser:
        """Authenticate the request.

        Args:
            request: The request.

        Returns:
            The account.
        """
        request.state.auth_channel = channel
        return AuthenticatedUser(username=username, role="user", groups=())

    server.include_router(create_chat_pull_requests_router(job_store=SimpleNamespace(engine=chat.engine)))
    server.dependency_overrides[get_authenticated_user] = user
    return TestClient(server)


def _row(chat: RepoChat) -> ChatPullRequestModel:
    """Read the stored pull request.

    Args:
        chat: The chat.

    Returns:
        The row.
    """
    with Session(chat.engine) as session:
        return session.scalars(select(ChatPullRequestModel)).one()


def test_a_new_pull_request_has_follow_up_off_until_the_user_turns_it_on(chat: RepoChat) -> None:
    """The switch keeps the model, effort and language of the later turns, and a new start gets all its turns."""
    client = _client(chat)
    [pull] = client.get(LIST).json()["items"]
    assert (pull["repository"], pull["number"], pull["follow_up"], pull["stopped"]) == ("acme/shop", 1, False, None)
    with Session(chat.engine) as session:
        row = session.scalars(select(ChatPullRequestModel)).one()
        row.turns, row.stopped = MAX_FOLLOW_UP_TURNS, "limit"
        session.commit()
    switch = f"/agent/pull-requests/{pull['id']}/follow-up"
    options = {"model": "some-model", "reasoning_effort": "high", "locale": "he"}
    on = client.put(switch, json={"follow_up": True, **options})
    assert (on.status_code, on.json()["follow_up"], on.json()["stopped"]) == (200, True, None)
    assert (_row(chat).options, _row(chat).turns) == (options, 0)
    off = client.put(switch, json={"follow_up": False})
    assert (off.json()["follow_up"], _row(chat).follow_up) == (False, False)


@pytest.mark.parametrize("effort", ["ultra", "ultrathink", "ultracode", "persistent"])
def test_the_switch_takes_an_effort_of_a_local_cli(chat: RepoChat, effort: str) -> None:
    """The later turns keep a level that only a CLI has."""
    switch = f"/agent/pull-requests/{_row(chat).id}/follow-up"
    assert _client(chat).put(switch, json={"follow_up": True, "reasoning_effort": effort}).status_code == 200
    assert _row(chat).options == {"reasoning_effort": effort}


@pytest.mark.parametrize(
    ("username", "channel", "status"), [("bob", None, 404), ("alice", "api_token", 403), ("bob", "api_token", 403)]
)
def test_only_the_owner_in_the_app_can_approve_pushes(
    chat: RepoChat, username: str, channel: str | None, status: int
) -> None:
    """Another account learns nothing of the pull request, and an API token cannot approve for its owner."""
    client = _client(chat, username, channel)
    answer = client.put(f"/agent/pull-requests/{_row(chat).id}/follow-up", json={"follow_up": True})
    assert answer.status_code == status
    assert not _row(chat).follow_up
    assert client.get(LIST).status_code == (404 if username == "bob" else 200)
    if channel is None:
        assert client.put("/agent/pull-requests/none/follow-up", json={"follow_up": True}).status_code == 404


def test_a_chat_with_an_editor_cannot_turn_follow_up_on(chat: RepoChat) -> None:
    """An editor can change the files, so their text must not go out with no question; off always works."""
    with Session(chat.engine) as session:
        grant = {"conversation_id": "chat-1", "grantee_username": "bob", "created_by": "alice"}
        session.add(ChatShareGrantModel(**grant, role="editor"))
        session.commit()
    client, switch = _client(chat), f"/agent/pull-requests/{_row(chat).id}/follow-up"
    refused = client.put(switch, json={"follow_up": True})
    assert (refused.status_code, refused.json()["code"]) == (409, "agent.follow_up.shared")
    assert not _row(chat).follow_up
    assert client.put(switch, json={"follow_up": False}).status_code == 200


def test_a_chat_that_had_an_editor_cannot_turn_follow_up_on(chat: RepoChat) -> None:
    """The editor is gone, and their messages are still in the chat."""
    with Session(chat.engine) as session:
        session.get_one(AgentConversationModel, "chat-1").had_other_writers = True
        session.commit()
    refused = _client(chat).put(f"/agent/pull-requests/{_row(chat).id}/follow-up", json={"follow_up": True})
    assert (refused.status_code, refused.json()["code"]) == (409, "agent.follow_up.shared")
    assert not _row(chat).follow_up


def test_one_pull_request_of_each_repository_is_followed(chat: RepoChat) -> None:
    """A chat has one copy of a repository, so a second approval there ends the first, and only there."""
    first = _row(chat)
    with Session(chat.engine) as session:
        for number, repository in ((2, "acme/shop"), (3, "acme/other")):
            session.add(
                ChatPullRequestModel(
                    id=f"pull-{number}",
                    conversation_id="chat-1",
                    repository=repository,
                    ref="dev",
                    commit=first.commit,
                    number=number,
                    url=f"https://github.com/{repository}/pull/{number}",
                    branch=f"skynet/{number}",
                    base="dev",
                    head_sha=first.head_sha,
                )
            )
        session.commit()
    client = _client(chat)
    for pull_id in (first.id, "pull-3", "pull-2"):
        assert client.put(f"/agent/pull-requests/{pull_id}/follow-up", json={"follow_up": True}).status_code == 200
    followed = {(pull["repository"], pull["number"]): pull["follow_up"] for pull in client.get(LIST).json()["items"]}
    assert followed == {("acme/shop", 1): False, ("acme/shop", 2): True, ("acme/other", 3): True}


def test_only_a_local_chat_keeps_a_permission_mode(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A web turn has no mode; a local watch keeps its own when the request names none, and else asks first."""
    client = _client(chat)
    switch = f"/agent/pull-requests/{_row(chat).id}/follow-up"
    assert client.put(switch, json={"follow_up": True, "trust_mode": "full_access"}).status_code == 200
    assert _row(chat).options == {}

    monkeypatch.setattr(settings, "local_mode", True)
    for sent, kept in ((None, "supervised"), ("auto", "auto"), (None, "auto")):
        assert client.put(switch, json={"follow_up": True, "trust_mode": sent}).status_code == 200
        assert _row(chat).options == {"trust_mode": kept}
