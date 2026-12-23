"""Tests for the custom color theme: derivation, the routes, and the assistant roster.

The derivation tests call the pure module. The route tests mount the theme
router over an in-memory database; the linked Mac app case stubs the hosted
link, so no network call runs.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...local import hosted_link
from ...service_gateway.agents.generalist import _ALWAYS_TOOLS, _SAFE_MUTATIONS, _needs_approval
from ...storage.models import AppThemePreferenceModel, Base
from .. import app_theme
from ..app_theme import (
    ALLOWED_VARS,
    ThemeRefusedError,
    contrast,
    derive_theme,
    validate_stored_theme,
)
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import app_theme as app_theme_router
from ..routers.app_theme import create_app_theme_router

_USER = "theme-user@example.com"
_DARK = {"surface_0": "#0f1720", "text_primary": "#f2efe8"}
_LIGHT = {"surface_0": "#f7f3ea", "text_primary": "#1b1a17"}


def _derive(**overrides: Any) -> app_theme.DerivedTheme:
    """Derive a theme with both default modes unless overridden.

    Args:
        **overrides: Keyword arguments for :func:`derive_theme`.

    Returns:
        The derived theme.
    """
    args: dict[str, Any] = {
        "label": "Test",
        "light": dict(_LIGHT),
        "dark": dict(_DARK),
        "roles": None,
        "only": None,
        "contrast_level": "normal",
    }
    args.update(overrides)
    return derive_theme(**args)


def test_maps_anchors_to_variables_and_fills_missing_ones() -> None:
    """Every output key is allowed and hex; omitted anchors get derived values."""
    theme = _derive().theme
    dark = theme["dark"]
    assert dark["--background"] == dark["--bg"] == dark["--sidebar"] == "#0f1720"
    assert dark["--foreground"] == dark["--text-1"] == "#f2efe8"
    assert dark["--card"] not in (None, "#0f1720")
    assert set(dark) <= ALLOWED_VARS
    assert all(app_theme.is_hex(value) for value in dark.values())
    assert theme["label"] == "Test"
    assert theme["only"] is None
    assert theme["contrast"] == "normal"


def test_omitted_roles_keep_the_apps_own_colors() -> None:
    """No role given means no role, code or diff variable in the map."""
    dark = _derive().theme["dark"]
    for name in ("--primary", "--danger", "--success", "--warning", "--info", "--code-keyword", "--diff-added"):
        assert name not in dark


def test_roles_keep_hue_and_reach_readable_lightness() -> None:
    """A dark accent on a dark page gets lighter until it reads; code colors follow the roles."""
    roles = {"accent": "#1d3a8a", "danger": "#b3261e", "success": "#1e7a3a", "warning": "#a86b00", "pro": "#5b3cc4"}
    dark = _derive(roles=roles).theme["dark"]
    assert contrast(dark["--primary"], "#0f1720") >= 4.5
    assert dark["--code-keyword"] == dark["--primary"]
    assert dark["--code-string"] == dark["--success"]
    assert dark["--code-number"] == dark["--info"]
    assert dark["--code-function"] == dark["--danger"] == dark["--destructive"]
    assert dark["--code-type"] == dark["--warning"]
    assert dark["--diff-added"] == dark["--success"]
    red, _, blue = (int(dark["--danger"][i : i + 2], 16) for i in (1, 3, 5))
    assert red > blue
    assert dark["--primary-foreground"] in ("#000000", "#ffffff")


def test_git_colors_override_the_diff_colors() -> None:
    """Given git colors win over the role colors."""
    dark = {**_DARK, "git": {"added": "#00ff88", "removed": None}}
    theme = _derive(dark=dark, roles={"danger": "#cc3333"}).theme["dark"]
    assert theme["--diff-added"] == "#00ff88"
    assert theme["--diff-removed"] == theme["--danger"]


def test_refuses_text_under_three_to_one() -> None:
    """Faint text refuses the whole theme and names the pair and ratio."""
    with pytest.raises(ThemeRefusedError) as caught:
        _derive(dark={"surface_0": "#202020", "text_primary": "#3a3a3a"})
    assert "dark text_primary on surface_0" in caught.value.field
    assert "needs at least 3:1" in caught.value.field


def test_refuses_a_given_muted_text_under_three_to_one() -> None:
    """A given text_muted must read on the page too."""
    with pytest.raises(ThemeRefusedError, match="text_muted on surface_0"):
        _derive(dark={**_DARK, "text_muted": "#1a2430"})


def test_notes_weak_contrast_but_applies() -> None:
    """Text between 3:1 and 7:1 applies with a note."""
    derived = _derive(light=None, dark={"surface_0": "#202020", "text_primary": "#8a8a8a"})
    assert derived.theme["dark"] is not None
    assert any("text_primary on surface_0" in note for note in derived.problems)


def test_only_keeps_one_mode_and_needs_it() -> None:
    """``only`` drops the other mode and refuses when its own mode is missing."""
    theme = _derive(only="dark").theme
    assert theme["light"] is None
    assert theme["dark"] is not None
    assert theme["only"] == "dark"
    with pytest.raises(ThemeRefusedError):
        _derive(light=None, only="light")


def test_more_contrast_gives_stronger_borders() -> None:
    """``contrast="more"`` moves the border further from the page."""
    normal = _derive().theme["dark"]["--border"]
    more = _derive(contrast_level="more").theme["dark"]["--border"]
    assert contrast(more, "#0f1720") > contrast(normal, "#0f1720")


def test_needs_a_mode() -> None:
    """A theme with no mode is refused."""
    with pytest.raises(ThemeRefusedError):
        _derive(light=None, dark=None)


def test_stored_theme_check_drops_unknown_keys_and_bad_values() -> None:
    """A stored theme with a foreign key, a non-hex value or faint text is dropped."""
    good = _derive().theme
    assert validate_stored_theme(good) == good
    assert validate_stored_theme({**good, "dark": {**good["dark"], "--evil": "#000000"}}) is None
    assert validate_stored_theme({**good, "dark": {**good["dark"], "--bg": "red;}body{x:y"}}) is None
    assert validate_stored_theme({**good, "dark": {**good["dark"], "--bg": "#0f1720\n"}}) is None
    assert validate_stored_theme({**good, "only": "sepia"}) is None
    assert validate_stored_theme({**good, "label": "x" * 65}) is None
    faint = {**good["dark"], "--foreground": "#101820"}
    assert validate_stored_theme({**good, "dark": faint}) is None
    assert validate_stored_theme({**good, "light": None, "dark": None}) is None
    assert validate_stored_theme("nope") is None


def _client(engine: Any) -> TestClient:
    """Mount the theme router for one signed-in user.

    Args:
        engine: The test database.

    Returns:
        A test client.
    """
    app = FastAPI()
    app.include_router(create_app_theme_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: Any, exc: DomainError) -> JSONResponse:
        """Mirror the app envelope."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    return TestClient(app)


@pytest.fixture
def engine() -> Any:
    """Provide an in-memory database with the app tables.

    Returns:
        The engine.
    """
    db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(db)
    return db


_TOOL_INPUT = {
    "label": "Deep ocean",
    "light": _LIGHT,
    "dark": _DARK,
    "roles": {"accent": "#ff7a59"},
}


def test_tool_sets_replaces_and_clears_the_one_slot(engine: Any) -> None:
    """The tool stores one theme per account; a clear deletes it."""
    client = _client(engine)
    reply = client.post("/agent/app-theme", json=_TOOL_INPUT).json()
    assert reply["ok"] is True
    assert reply["client_patch"]["custom_theme"]["label"] == "Deep ocean"
    assert client.get("/account/app-theme").json()["custom_theme"] == reply["client_patch"]["custom_theme"]

    client.post("/agent/app-theme", json={**_TOOL_INPUT, "label": "Second"})
    with Session(engine) as session:
        assert session.query(AppThemePreferenceModel).count() == 1
        row = session.get(AppThemePreferenceModel, _USER)
        assert row is not None
        assert row.theme["label"] == "Second"

    cleared = client.post("/agent/app-theme", json={"clear": True}).json()
    assert cleared["client_patch"] == {"custom_theme": None}
    assert client.get("/account/app-theme").json() == {"custom_theme": None}


def test_tool_refusal_sets_nothing(engine: Any) -> None:
    """A refused theme answers 422 with the failed pair and keeps the old theme."""
    client = _client(engine)
    client.post("/agent/app-theme", json=_TOOL_INPUT)
    bad = {"dark": {"surface_0": "#202020", "text_primary": "#2a2a2a"}}
    response = client.post("/agent/app-theme", json=bad)
    assert response.status_code == 422
    assert response.json()["code"] == "agent_settings.invalid_value"
    assert "text_primary on surface_0" in response.json()["params"]["field"]
    assert client.get("/account/app-theme").json()["custom_theme"]["label"] == "Deep ocean"


def test_tool_rejects_a_non_hex_color(engine: Any) -> None:
    """Request validation refuses a color that is not a 6-digit hex."""
    client = _client(engine)
    response = client.post("/agent/app-theme", json={"dark": {"surface_0": "navy", "text_primary": "#ffffff"}})
    assert response.status_code == 422


def test_put_checks_the_theme_and_delete_removes_it(engine: Any) -> None:
    """The account route stores only a valid derived theme; Remove colors deletes it."""
    client = _client(engine)
    theme = _derive().theme
    assert client.put("/account/app-theme", json=theme).json() == {"custom_theme": theme}
    bad = {**theme, "dark": {**theme["dark"], "--evil": "#000000"}}
    assert client.put("/account/app-theme", json=bad).status_code == 422
    assert client.delete("/account/app-theme").json() == {"custom_theme": None}
    assert client.get("/account/app-theme").json() == {"custom_theme": None}


def test_linked_mac_app_uses_the_hosted_account(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A linked Mac app reads and writes the hosted account's theme, not its own table."""
    calls: list[tuple[str, str, Any]] = []
    stored: dict[str, Any] = {"custom_theme": None}

    def fake_request(_engine: Any, username: str, method: str, path: str, body: Any = None, **_kw: Any) -> Any:
        """Record the hosted call and keep the hosted slot in memory."""
        calls.append((method, path, body))
        if method == "PUT":
            stored["custom_theme"] = body
        elif method == "DELETE":
            stored["custom_theme"] = None
        return dict(stored)

    monkeypatch.setattr(app_theme_router.settings, "local_mode", True)
    monkeypatch.setattr(hosted_link, "link_status", lambda _engine, _username: object())
    monkeypatch.setattr(hosted_link, "hosted_request", fake_request)
    client = _client(engine)

    reply = client.post("/agent/app-theme", json=_TOOL_INPUT).json()
    assert calls[0][:2] == ("PUT", "/account/app-theme")
    assert client.get("/account/app-theme").json()["custom_theme"] == reply["client_patch"]["custom_theme"]
    client.delete("/account/app-theme")
    assert calls[-1][:2] == ("DELETE", "/account/app-theme")
    with Session(engine) as session:
        assert session.query(AppThemePreferenceModel).count() == 0


def test_unlinked_mac_app_keeps_the_theme_locally(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unlinked Mac app stores the theme in its own database."""
    monkeypatch.setattr(app_theme_router.settings, "local_mode", True)
    monkeypatch.setattr(hosted_link, "link_status", lambda _engine, _username: None)
    client = _client(engine)
    client.post("/agent/app-theme", json=_TOOL_INPUT)
    with Session(engine) as session:
        assert session.get(AppThemePreferenceModel, _USER) is not None


def test_linked_mac_app_keeps_the_theme_locally_when_hosted_has_no_route(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hosted 404 for the theme route makes a linked Mac app use its own database."""

    def missing_route(*_args: Any, **_kw: Any) -> Any:
        """Answer as a hosted site without the theme route."""
        raise DomainError("hosted_link.failed", status=404)

    monkeypatch.setattr(app_theme_router.settings, "local_mode", True)
    monkeypatch.setattr(hosted_link, "link_status", lambda _engine, _username: object())
    monkeypatch.setattr(hosted_link, "hosted_request", missing_route)
    client = _client(engine)
    reply = client.post("/agent/app-theme", json=_TOOL_INPUT)
    assert reply.status_code == 200
    assert client.get("/account/app-theme").json()["custom_theme"] == reply.json()["client_patch"]["custom_theme"]
    assert client.delete("/account/app-theme").status_code == 200
    with Session(engine) as session:
        assert session.query(AppThemePreferenceModel).count() == 0


def test_tool_is_an_agent_route_and_on_the_roster() -> None:
    """``set_app_theme`` is an agent tool, always offered, and asks only in Supervised."""
    app = FastAPI()
    app.include_router(create_app_theme_router(job_store=SimpleNamespace(engine=None)))
    agent_ops = {
        op["operationId"]
        for path in app.openapi()["paths"].values()
        for op in path.values()
        if "agent" in op.get("tags", [])
    }
    assert agent_ops == {"set_app_theme"}
    assert "set_app_theme" in _ALWAYS_TOOLS
    assert "set_app_theme" in _SAFE_MUTATIONS
    assert _needs_approval("set_app_theme", "supervised") is True
    assert _needs_approval("set_app_theme", "auto") is False
