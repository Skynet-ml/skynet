"""Tests for the public start configuration of the iPhone app (SKY-1741)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.api.routers.mobile_config import create_mobile_config_router
from core.config import Settings, settings


@pytest.fixture
def client() -> TestClient:
    """Serve only the mobile configuration router, with no sign-in set up.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_mobile_config_router())
    return TestClient(app)


@pytest.mark.parametrize(("configured", "answer"), [("", None), ("1.4.0", "1.4.0")])
def test_the_route_returns_the_minimum_version_with_no_sign_in(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, configured: str, answer: str | None
) -> None:
    """The answer holds the configured version, or null when none is set, and no cache keeps it.

    Args:
        client: The test client.
        monkeypatch: Pytest monkeypatch fixture.
        configured: The configured minimum.
        answer: The expected ``minimum_version``.
    """
    monkeypatch.setattr(settings, "mobile_min_app_version", configured)
    response = client.get("/mobile/config")
    assert response.status_code == 200
    assert response.json() == {"minimum_version": answer}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("value", ["", "0.0.1", "12.30.456"])
def test_the_environment_sets_the_minimum_version(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """A full version or an empty value is accepted as it is.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        value: The environment value.
    """
    monkeypatch.setenv("MOBILE_MIN_APP_VERSION", value)
    assert Settings().mobile_min_app_version == value


def test_no_minimum_is_set_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no environment value, no version is refused.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.delenv("MOBILE_MIN_APP_VERSION", raising=False)
    assert Settings(_env_file=None).mobile_min_app_version == ""


@pytest.mark.parametrize("value", ["1", "1.2", "1.2.3.4", "v1.2.3", "1.2.3-beta", "1.2.3\n", " 1.2.3", "1.2.٣", "none"])
def test_a_malformed_minimum_stops_the_start(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """A malformed value fails the settings check, so it never reaches an installed app.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        value: The environment value.
    """
    monkeypatch.setenv("MOBILE_MIN_APP_VERSION", value)
    with pytest.raises(ValidationError, match="MOBILE_MIN_APP_VERSION"):
        Settings()
