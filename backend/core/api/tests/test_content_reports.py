"""Tests for the reports of people about bad AI answers (SKY-1740).

The route runs over an in-memory database, and the notice to support is
recorded instead of sent.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...storage.models import AgentConversationModel, AgentMessageModel, Base, ChatShareGrantModel, ContentReportModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import desktop_sync_route_allowed
from ..errors import DomainError
from ..routers import content_reports
from ..routers.content_reports import REPORTS_PER_HOUR, create_content_reports_router

_OWNER = "owner@example.com"
_GUEST = "guest@example.com"
_STRANGER = "stranger@example.com"
_QUESTION, _ANSWER, _OTHER_ANSWER = 1, 2, 3


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Mount the report route over the owner's chat, which a guest can view.

    Args:
        monkeypatch: Records the notices, and turns the rate limit off.

    Returns:
        ``client``, ``engine``, ``notices`` and ``caller``, whose ``username`` a test can change.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-1", username=_OWNER, title="secret title"))
        session.add(
            ChatShareGrantModel(conversation_id="chat-1", grantee_username=_GUEST, role="viewer", created_by=_OWNER)
        )
        for role, content in (("user", "secret question"), ("assistant", "secret answer"), ("assistant", "more")):
            session.add(AgentMessageModel(conversation_id="chat-1", role=role, content=content))
            session.flush()
        session.commit()
    notices: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(content_reports, "send_alert", lambda title, **rest: notices.append((title, rest)))
    monkeypatch.setattr(content_reports, "shared_redis_client", lambda: None)
    caller = SimpleNamespace(username=_OWNER)
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error as the app does.

        Args:
            request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    app.include_router(create_content_reports_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=caller.username, role="user", groups=()
    )
    return SimpleNamespace(client=TestClient(app), engine=engine, notices=notices, caller=caller)


def _report(client: TestClient, message_id: int = _ANSWER, reason: str = "harmful", note: str | None = None) -> Any:
    """Send one report.

    Args:
        client: The test client.
        message_id: The reported message.
        reason: The reason.
        note: The note.

    Returns:
        The response.
    """
    return client.post("/content-reports", json={"message_id": message_id, "reason": reason, "note": note})


def _rows(harness: SimpleNamespace) -> list[ContentReportModel]:
    """Read the stored reports.

    Args:
        harness: The test client and its engine.

    Returns:
        The rows.
    """
    with Session(harness.engine) as session:
        return list(session.scalars(select(ContentReportModel).order_by(ContentReportModel.username)))


def test_a_report_is_stored_and_support_gets_only_ids_and_the_reason(harness: SimpleNamespace) -> None:
    """The row keeps the note; the notice holds no text of the chat or the person, and no email address.

    Args:
        harness: The test client and its engine.
    """
    assert _report(harness.client, note="  it says: secret answer\x00 ").status_code == 204

    [row] = _rows(harness)
    assert (row.username, row.conversation_id, row.message_id) == (_OWNER, "chat-1", _ANSWER)
    assert (row.reason, row.note) == ("harmful", "it says: secret answer")
    [(title, rest)] = harness.notices
    assert "harmful" in title
    assert rest["body"] == f"report={row.id}\nconversation=chat-1\nmessage={_ANSWER}"
    assert "secret" not in f"{title}{rest}"
    assert _OWNER not in f"{title}{rest}"


def test_two_reports_of_one_answer_store_one_row(harness: SimpleNamespace) -> None:
    """A repeat changes nothing and sends no notice; another answer and another person count apart.

    Args:
        harness: The test client and its engine.
    """
    assert _report(harness.client).status_code == 204
    assert _report(harness.client, reason="other", note="again").status_code == 204
    assert [(row.reason, row.note) for row in _rows(harness)] == [("harmful", None)]
    assert len(harness.notices) == 1

    assert _report(harness.client, _OTHER_ANSWER).status_code == 204
    harness.caller.username = _GUEST
    assert _report(harness.client).status_code == 204
    assert len(_rows(harness)) == len(harness.notices) == 3


@pytest.mark.parametrize(("username", "message_id"), [(_STRANGER, _ANSWER), (_OWNER, 99), (_OWNER, _QUESTION)], ids=str)
def test_only_an_ai_answer_that_the_person_can_read_is_accepted(
    harness: SimpleNamespace, username: str, message_id: int
) -> None:
    """Another person's message, an unknown one and a person's own message all answer the same 404.

    Args:
        harness: The test client and its engine.
        username: The caller.
        message_id: The message.
    """
    harness.caller.username = username

    response = _report(harness.client, message_id)

    assert (response.status_code, response.json()) == (404, {"code": "content_reports.message_not_found"})
    assert _rows(harness) == harness.notices == []


@pytest.mark.parametrize("body", [{"reason": "spam"}, {"note": "x" * 1001}, {"message_id": 0}])
def test_a_wrong_report_is_refused(harness: SimpleNamespace, body: dict[str, Any]) -> None:
    """An unknown reason, a long note and an impossible id store nothing.

    Args:
        harness: The test client and its engine.
        body: The wrong field.
    """
    response = harness.client.post("/content-reports", json={"message_id": _ANSWER, "reason": "other", **body})

    assert response.status_code == 422
    assert _rows(harness) == []


def test_a_person_can_send_only_some_reports_in_an_hour(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request over the limit gets 429 and stores nothing.

    Args:
        harness: The test client and its engine.
        monkeypatch: Gives the limiter a counter that is already full.
    """
    monkeypatch.setattr(content_reports, "shared_redis_client", lambda: Redis(host="unused"))
    keys: list[str] = []

    def full(client: Redis, key: str, window_seconds: int) -> tuple[int, int]:
        """Count one hit too many.

        Args:
            client: Ignored.
            key: The counter's key.
            window_seconds: The window.

        Returns:
            The count and the rest of the window.
        """
        keys.append(key)
        return REPORTS_PER_HOUR + 1, window_seconds

    monkeypatch.setattr("core.api.rate_limit._hit_fixed_window", full)

    response = _report(harness.client)

    assert (response.status_code, response.json()["code"]) == (429, "rate_limit.exceeded")
    assert keys == [f"skynet:rl:content-report:{_OWNER}"]
    assert _rows(harness) == []


def test_a_mac_link_token_cannot_report() -> None:
    """The report button is only in the phone app for now, so the Mac's route list does not grow."""
    assert not desktop_sync_route_allowed("/content-reports", "POST")
