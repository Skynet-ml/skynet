"""Tests for ``POST /feedback``: sign-in, limits, the email and honest failures."""

from __future__ import annotations

import smtplib
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ...config import settings
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import desktop_sync_route_allowed
from ..errors import DomainError
from ..rate_limit import RateLimiter
from ..routers import feedback as feedback_mod
from ..routers.feedback import create_feedback_router


def _domain_error_json(_request: Request, exc: Exception) -> JSONResponse:
    """Render a ``DomainError`` as its status and code.

    Args:
        _request: The failed request.
        exc: The raised error.

    Returns:
        The JSON answer.
    """
    assert isinstance(exc, DomainError)
    return JSONResponse({"code": str(exc.code)}, status_code=exc.status_code)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Configure a team inbox and replace the email transport with a list.

    Args:
        monkeypatch: Pytest patch helper.

    Returns:
        The emails as ``(to, subject, body)``.
    """
    emails: list[tuple[str, str, str]] = []
    monkeypatch.setattr(settings, "alert_email", "team@example.test")
    monkeypatch.setattr(feedback_mod, "email_configured", lambda: True)
    monkeypatch.setattr(feedback_mod, "shared_redis_client", lambda: None)
    monkeypatch.setattr(feedback_mod, "send_email", lambda to, subject, body: emails.append((to, subject, body)))
    return emails


def _client(*, signed_in: bool = True) -> TestClient:
    """Build an app with only the feedback router.

    Args:
        signed_in: Whether the caller has a session.

    Returns:
        A client for the app.
    """
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_json)
    app.include_router(create_feedback_router())
    if signed_in:
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username="alice@example.test", role="user", groups=()
        )
    return TestClient(app)


def test_feedback_reaches_the_team_with_its_reference(sent: list[tuple[str, str, str]]) -> None:
    """The email has the words, the chosen items, the sender and the returned reference."""
    response = _client().post(
        "/feedback",
        json={"message": "  The list is slow  ", "attachments": [{"label": "App log", "content": "line one"}]},
    )
    assert response.status_code == 201, response.text
    reference = response.json()["reference"]
    ((to, subject, body),) = sent
    assert to == "team@example.test"
    assert reference in subject
    assert "alice@example.test" in body
    assert "The list is slow" in body
    assert "--- App log ---\nline one" in body


def test_feedback_needs_sign_in(sent: list[tuple[str, str, str]]) -> None:
    """A caller with no session is refused and no email goes out."""
    assert _client(signed_in=False).post("/feedback", json={"message": "hello"}).status_code == 401
    assert sent == []


@pytest.mark.parametrize(
    "payload",
    [
        {"message": "   "},
        {"message": "x" * 8_001},
        {"message": "ok", "attachments": [{"label": "Log", "content": "x" * 60_001}]},
        {"message": "ok", "attachments": [{"label": "Log", "content": "x"}] * 5},
    ],
)
def test_feedback_outside_the_size_limits_is_refused(sent: list[tuple[str, str, str]], payload: dict[str, Any]) -> None:
    """Empty or too large input is a 422 and no email goes out."""
    assert _client().post("/feedback", json=payload).status_code == 422
    assert sent == []


def test_feedback_is_rate_limited_for_each_account(
    sent: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limiter runs on the account before the email goes out."""
    keys: list[tuple[str, int, int]] = []

    def refuse(_self: RateLimiter, key: str, *, limit: int, window_seconds: int) -> None:
        """Record the call and refuse it.

        Args:
            _self: The limiter.
            key: Caller-scoped key.
            limit: Maximum hits.
            window_seconds: Window length.

        Raises:
            DomainError: Always, as over the limit.
        """
        keys.append((key, limit, window_seconds))
        raise DomainError("rate_limit.exceeded", status=429, params={"retry_after": 60})

    monkeypatch.setattr(RateLimiter, "enforce", refuse)
    assert _client().post("/feedback", json={"message": "hello"}).status_code == 429
    assert keys == [("feedback:alice@example.test", 10, 3600)]
    assert sent == []


def test_feedback_with_no_inbox_is_not_a_success(
    sent: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server with no team inbox answers 503, so the app does not say that it was sent."""
    monkeypatch.setattr(settings, "alert_email", "")
    assert _client().post("/feedback", json={"message": "hello"}).status_code == 503
    assert sent == []


def test_a_failed_email_is_a_failed_request(sent: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused email gives 502 and no reference."""

    def fail(*_args: str) -> None:
        """Refuse the email.

        Raises:
            smtplib.SMTPServerDisconnected: Always.
        """
        raise smtplib.SMTPServerDisconnected("closed")

    monkeypatch.setattr(feedback_mod, "send_email", fail)
    response = _client().post("/feedback", json={"message": "hello"})
    assert response.status_code == 502
    assert "reference" not in response.json()


def test_a_linked_mac_may_send_feedback() -> None:
    """The hosted server takes the Mac app's token on this route."""
    assert desktop_sync_route_allowed("/feedback", "POST")
