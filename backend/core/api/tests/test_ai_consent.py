"""Tests for the consent to outside AI providers and the check of phone requests (SKY-1740).

The routes run over an in-memory database. A small app stands in for the phone
gate, which SKY-1709 adds: it runs the shared check before the route.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...provider_registry import BYOK_PROVIDER_SLUGS
from ...storage.models import AiConsentModel, Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import desktop_sync_route_allowed
from ..errors import DomainError
from ..model_catalog import _PROVIDER_META
from ..routers import ai_consent
from ..routers.ai_consent import create_ai_consent_router, require_ai_consent

_USER = "person@example.com"
_OTHER = "other@example.com"
_ROUTES = {("POST", "/chat"), ("POST", "/runs/{run_id}/resume")}


@pytest.fixture
def harness() -> SimpleNamespace:
    """Mount the consent routes and four routes behind the check.

    Returns:
        ``client``, ``engine``, ``worked`` (the calls that reached a route) and ``caller``,
        whose ``username`` and ``channel`` a test can change.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.state.job_store = SimpleNamespace(engine=engine)
    caller = SimpleNamespace(username=_USER, channel=None)
    worked: list[str] = []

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

    def user(request: Request) -> AuthenticatedUser:
        """Sign the caller in.

        Args:
            request: The request, which gets the caller's channel.

        Returns:
            The caller.
        """
        request.state.auth_channel = caller.channel
        return AuthenticatedUser(username=caller.username, role="user", groups=())

    def phone_gate(request: Request) -> None:
        """Run the shared check as the phone gate does.

        Args:
            request: The request.
        """
        require_ai_consent(request, user(request).username, _ROUTES)

    def work(request: Request) -> None:
        """Record that the route ran.

        Args:
            request: The request.
        """
        worked.append(f"{request.method} {request.url.path}")

    for method, path in (*_ROUTES, ("GET", "/chat"), ("POST", "/runs/{run_id}/cancel")):
        app.add_api_route(path, work, methods=[method], dependencies=[Depends(phone_gate)])
    app.include_router(create_ai_consent_router(job_store=app.state.job_store))
    app.dependency_overrides[get_authenticated_user] = user
    return SimpleNamespace(client=TestClient(app), engine=engine, worked=worked, caller=caller)


def _accept(client: TestClient, version: int | None = None) -> Any:
    """Accept a version of the text.

    Args:
        client: The test client.
        version: The version; the present one by default.

    Returns:
        The response.
    """
    return client.put("/ai-consent", json={"text_version": version or ai_consent.AI_CONSENT_TEXT_VERSION})


def test_a_new_account_has_no_consent(harness: SimpleNamespace) -> None:
    """The app learns which text version to show.

    Args:
        harness: The test client and its engine.
    """
    assert harness.client.get("/ai-consent").json() == {
        "text_version": ai_consent.AI_CONSENT_TEXT_VERSION,
        "accepted": False,
        "accepted_version": None,
        "accepted_at": None,
    }


def test_the_consent_keeps_the_version_the_time_and_the_account(harness: SimpleNamespace) -> None:
    """Only the caller's account consents, and a repeat keeps the first time.

    Args:
        harness: The test client and its engine.
    """
    before = datetime.now(UTC)
    first = _accept(harness.client)
    assert first.status_code == 200
    assert first.json()["accepted"] is True
    assert _accept(harness.client).json() == first.json()

    with Session(harness.engine) as session:
        [row] = session.scalars(select(AiConsentModel)).all()
    assert (row.username, row.text_version) == (_USER, ai_consent.AI_CONSENT_TEXT_VERSION)
    assert before <= row.accepted_at.replace(tzinfo=UTC) <= datetime.now(UTC)
    harness.caller.username = _OTHER
    assert harness.client.get("/ai-consent").json()["accepted"] is False


def test_a_newer_text_asks_again(harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The old consent stops counting, the old text cannot be accepted, and the new one can.

    Args:
        harness: The test client and its engine.
        monkeypatch: Raises the text version.
    """
    old = ai_consent.AI_CONSENT_TEXT_VERSION
    _accept(harness.client)
    monkeypatch.setattr(ai_consent, "AI_CONSENT_TEXT_VERSION", old + 1)

    status = harness.client.get("/ai-consent").json()
    assert (status["text_version"], status["accepted"], status["accepted_version"]) == (old + 1, False, old)
    assert harness.client.post("/chat").json() == {"code": "ai_consent.required"}
    refused = _accept(harness.client, old)
    assert (refused.status_code, refused.json()["code"]) == (409, "ai_consent.text_outdated")
    assert _accept(harness.client).json()["accepted_version"] == old + 1
    assert harness.client.post("/chat").status_code == 200


def test_an_api_token_cannot_consent_for_the_person(harness: SimpleNamespace) -> None:
    """A script with the person's token stores no consent.

    Args:
        harness: The test client and its engine.
    """
    harness.caller.channel = "api_token"

    assert _accept(harness.client).status_code == 403

    assert harness.client.get("/ai-consent").json()["accepted"] is False


@pytest.mark.parametrize("path", ["/chat", "/runs/r1/resume"])
def test_a_listed_route_runs_only_with_the_consent(harness: SimpleNamespace, path: str) -> None:
    """Without the consent the route does no work; a consent taken back stops the next request.

    Args:
        harness: The test client and its engine.
        path: A route that starts or continues model work.
    """
    refused = harness.client.post(path)
    assert (refused.status_code, refused.json()) == (403, {"code": "ai_consent.required"})
    assert harness.worked == []

    _accept(harness.client)
    assert harness.client.post(path).status_code == 200
    assert harness.worked == [f"POST {path}"]

    for _ in range(2):
        assert harness.client.delete("/ai-consent").json()["accepted"] is False
    assert harness.client.post(path).status_code == 403
    assert harness.worked == [f"POST {path}"]


def test_other_routes_need_no_consent(harness: SimpleNamespace) -> None:
    """Reading and stopping work without the consent, also the same path with another method.

    Args:
        harness: The test client and its engine.
    """
    assert harness.client.get("/chat").status_code == 200
    assert harness.client.post("/runs/r1/cancel").status_code == 200


def test_a_mac_link_token_cannot_change_the_consent() -> None:
    """The Mac asks for no consent, so its token must not give one for the phone."""
    for method in ("GET", "PUT", "DELETE"):
        assert not desktop_sync_route_allowed("/ai-consent", method)


def test_the_phone_app_holds_the_present_text_and_names_every_own_key_provider() -> None:
    """The app's text version and its provider list follow the server's."""
    folder = Path(__file__).parents[4] / "ios" / "Features" / "Consent"
    names = (folder / "AIConsentProviders.swift").read_text(encoding="utf-8").split("static let ownKey")[1]
    version = re.search(
        r"static let textVersion = (\d+)", (folder / "AIConsentModel.swift").read_text(encoding="utf-8")
    )

    assert re.findall(r'"([^"]+)"', names) == [_PROVIDER_META[prefix][0] for _, prefix in BYOK_PROVIDER_SLUGS]
    assert version is not None
    assert int(version[1]) == ai_consent.AI_CONSENT_TEXT_VERSION
