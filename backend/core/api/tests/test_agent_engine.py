"""Tests for the agent engine: the automatic pick, account data and routing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ... import config
from ...billing.tests.test_host_agent import local_settings
from ...local.cli_probe import CliStatus
from ...service_gateway import language_models
from ...storage.models import AgentEnginePreferenceModel, Base, UserModel
from .. import agent_engine, model_fast_mode, model_router
from .. import auth as auth_mod
from ..account_data_service import delete_account, export_account
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import CatalogModel
from ..routers import code_agent as code_agent_mod
from ..routers import generalist_agent as agent_mod
from ..routers.code_agent import create_code_agent_router
from ..routers.generalist_agent import create_generalist_agent_router
from .test_generalist_persistence import _SECRET, _fund, _session_token

_USER = "alice@example.com"
_OTHER = "bob@example.com"


def _status(cli: str, **overrides: Any) -> CliStatus:
    """Build a ready CLI status, with fields overridden.

    Args:
        cli: The CLI id.
        **overrides: Fields that make it not ready.

    Returns:
        The probe result.
    """
    fields: dict[str, Any] = {
        "id": cli,
        "path": f"/usr/local/bin/{cli}",
        "version": "9.9.9",
        "min_version": "0.0.0",
        "version_ok": True,
        "logged_in": True,
        "login_hint": "",
        "rate_limited_until": None,
        "models": [],
        **overrides,
    }
    return CliStatus(**fields)


def _engine() -> Engine:
    """Return an in-memory database with every table."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


class _NoDatabase:
    """A job store whose database must not be touched."""

    @property
    def engine(self) -> Engine:
        """Fail the test on any database access."""
        raise AssertionError("hosted mode read the database")


@pytest.fixture
def hosted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep local mode off, and fail if anything probes a CLI."""
    current = config.settings.model_copy(update={"local_mode": False})
    for module in (config, agent_engine, model_router):
        monkeypatch.setattr(module, "settings", current)

    def no_probe(_settings: object) -> list[CliStatus]:
        """Fail the test if hosted mode probes a CLI."""
        raise AssertionError("hosted mode probed a CLI")

    monkeypatch.setattr(agent_engine, "probe_clis", no_probe)


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[CliStatus]:
    """Turn local mode on everywhere.

    Returns:
        The probe results the engine default reads; tests replace its items.
    """
    current = local_settings(tmp_path)
    for module in (config, agent_engine, model_router, language_models):
        monkeypatch.setattr(module, "settings", current)
    statuses = [_status("codex"), _status("claude")]
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: list(statuses))
    return statuses


@pytest.mark.usefixtures("hosted")
def test_hosted_default_is_openrouter_without_a_database_read() -> None:
    """Answer ``openrouter`` in hosted mode, and leave an agent pick untouched, with no DB read."""
    assert agent_engine.effective_agent_engine(_NoDatabase(), _USER) == "openrouter"
    assert agent_engine.engine_agent_model(_NoDatabase(), _USER, None) is None
    assert agent_engine.engine_agent_model(_NoDatabase(), _USER, "openai/gpt-5.5") == "openai/gpt-5.5"


def test_local_default_is_the_first_ready_cli(local: list[CliStatus]) -> None:
    """Skip a missing, old, signed-out or capped CLI; with none ready, answer null and refuse the turn.

    Args:
        local: The probe results, edited in place.
    """
    store = SimpleNamespace(engine=_engine())
    assert agent_engine.effective_agent_engine(store, _USER) == "codex"
    local[0] = _status("codex", logged_in=False)
    local[1] = _status("claude", rate_limited_until="2099-01-01T00:00:00Z")
    assert agent_engine.effective_agent_engine(store, _USER) is None
    local[1] = _status("claude")
    assert agent_engine.effective_agent_engine(store, _USER) == "claude"
    local[1] = _status("claude", version_ok=False)
    assert agent_engine.effective_agent_engine(store, _USER) is None
    assert agent_engine.engine_agent_model(None, _USER, None) is None
    with pytest.raises(DomainError) as caught:
        model_router.route_agent_model(agent_engine.engine_agent_model(None, _USER, None))
    assert caught.value.code == "models.managed_unavailable_local"


def test_droid_is_never_the_engine(local: list[CliStatus]) -> None:
    """Skip a ready droid CLI: it cannot skip the user's config, hooks and MCP servers.

    Args:
        local: The probe results, edited in place.
    """
    local[:] = [_status("droid"), _status("claude")]
    assert agent_engine.effective_agent_engine(None, _USER) == "claude"
    local[:] = [_status("droid")]
    assert agent_engine.effective_agent_engine(None, _USER) is None
    assert agent_engine.engine_agent_model(None, _USER, None) is None


@pytest.mark.parametrize("stored", ["claude", "openrouter", "droid"])
def test_stored_engine_rows_are_ignored(local: list[CliStatus], stored: str) -> None:
    """Run on the first ready CLI for every caller, whatever engine an old row names.

    Args:
        local: The probe results, edited in place.
        stored: The engine an old ``agent_engine_preferences`` row names.
    """
    engine = _engine()
    with Session(engine) as session:
        session.add(AgentEnginePreferenceModel(username=_USER, engine=stored))
        session.commit()
    store = SimpleNamespace(engine=engine)
    for username in (_USER, _OTHER):
        assert agent_engine.effective_agent_engine(store, username) == "codex"
    local[0] = _status("codex", path=None)
    local[1] = _status("claude", logged_in=False)
    assert agent_engine.effective_agent_engine(store, _USER) is None


@pytest.mark.usefixtures("local")
@pytest.mark.parametrize(
    "model",
    [None, "", "auto:intelligent", "openai/gpt-5.5", "subscription/codex/openai/gpt-5.6-terra"],
    ids=["none", "empty", "retired_sentinel", "explicit_managed", "removed_subscription"],
)
def test_engine_never_fills_an_agent_pick(model: str | None) -> None:
    """Keep every agent pick as it is, with a ready CLI: no turn runs on a CLI login (SKY-1208).

    Args:
        model: The request's model value.
    """
    assert agent_engine.engine_agent_model(SimpleNamespace(engine=_engine()), _USER, model) == model


def test_account_data_exports_and_deletes_the_engine() -> None:
    """Export the caller's engine and delete only the caller's row."""
    engine = _engine()
    with Session(engine) as session:
        session.add_all(
            [
                AgentEnginePreferenceModel(username=_USER, engine="codex"),
                AgentEnginePreferenceModel(username=_OTHER, engine="claude"),
            ]
        )
        session.commit()
    with Session(engine) as session:
        assert export_account(session, _USER)["agent_engine"] == {"engine": "codex"}
        delete_account(session, _USER)
        session.commit()
    with Session(engine) as session:
        assert session.get(AgentEnginePreferenceModel, _USER) is None
        assert session.get(AgentEnginePreferenceModel, _OTHER).engine == "claude"
        assert export_account(session, _USER)["agent_engine"] == {"engine": None}


@pytest.mark.parametrize("effort", ["ultra", "ultracode"])
@pytest.mark.parametrize("priority", [False, True])
def test_hosted_chat_turn_maps_retired_effort_and_applies_supported_fast_mode(
    effort: str, priority: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run a hosted turn at its top level with fast mode only on supported endpoints.

    Args:
        effort: A retired level from an old pick.
        priority: Whether the selected model supports OpenRouter priority routing.
        monkeypatch: Swaps the agent loop and the catalog.
    """
    engine = _engine()
    _fund(engine)
    with Session(engine) as session:
        session.add(UserModel(email=_USER, name=_USER, password_hash="x"))
        session.commit()
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    slug = "openrouter/anthropic/claude-opus-5.5" if priority else "anthropic/claude-opus-5.5"
    monkeypatch.setattr(model_fast_mode, "fast_providers", lambda model: ("anthropic/fast",) if priority else ())
    ladder = CatalogModel(
        value=slug,
        label="Opus",
        provider="anthropic",
        available=True,
        supports_thinking=True,
        reasoning_efforts=["low", "medium", "high"],
        default_reasoning_effort="medium",
        reasoning_default_enabled=True,
    )
    monkeypatch.setattr(model_router, "get_catalog_cached", lambda: SimpleNamespace(models=[ladder]))
    monkeypatch.setattr(model_router, "require_known_model", lambda model: None)
    seen: dict[str, Any] = {}

    async def record_config(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's model config and finish the turn."""
        seen["config"] = kwargs["model_config"]
        yield {"event": "done", "data": {"assistant_message": "pong", "model": slug}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", record_config)
    monkeypatch.setattr(auth_mod.settings, "backend_auth_secret", SecretStr(_SECRET))
    store = SimpleNamespace(engine=engine)
    app = FastAPI()
    app.state.job_store = store
    app.include_router(create_generalist_agent_router(job_store=store))
    response = TestClient(app).post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "hi",
            "chat_history": [],
            "wizard_state": {},
            "trust_mode": "ask",
            "model": slug,
            "reasoning_effort": effort,
            "fast_mode": True,
        },
        headers={"Authorization": f"Bearer {_session_token(_USER)}"},
    )
    assert response.status_code == 200, response.text
    model_config = seen["config"]
    assert model_config.token_source != "subscription"
    assert model_config.extra.get("reasoning_effort") == "high"
    assert "skynet_cli_fast" not in (model_config.extra.get("extra_body") or {})
    if priority:
        assert model_config.extra["extra_body"]["provider"]["only"] == ["anthropic/fast"]


# Each route, its routing function and its module, with a minimal valid body.
_AGENT_ROUTES = [
    ("/account/intake-interview", code_agent_mod, "route_interview_model", {"phase": "billing"}),
]


@pytest.mark.usefixtures("local")
@pytest.mark.parametrize(
    ("path", "module", "router_fn", "body"),
    _AGENT_ROUTES,
    ids=["intake_interview"],
)
def test_agent_route_with_no_model_routes_the_empty_pick(
    path: str, module: Any, router_fn: str, body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send the empty pick to the model router on each agent route, even with a ready CLI.

    The balance gates and the session load are stubbed, and the model router
    records its input and stops the turn, so no agent runs and nothing is
    charged. The test fails if a route fills the pick from a CLI engine.

    Args:
        path: The agent route.
        module: The router module whose routing call is recorded.
        router_fn: The routing function the route calls.
        body: A valid request body with no model.
        monkeypatch: Stubs the gates and records the routed model.
    """
    engine = _engine()
    routed: list[str | None] = []

    def record(model: str | None) -> str:
        """Record the routed model and stop the turn before any agent runs."""
        routed.append(model)
        raise DomainError("test.routed", status=418)

    monkeypatch.setattr(module, router_fn, record)
    monkeypatch.setattr(code_agent_mod, "gate_intake_turn", lambda *_args: (None, False))
    monkeypatch.setattr(code_agent_mod, "_intake_catalog", lambda: ([], []))
    store = SimpleNamespace(engine=engine)
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error with its i18n code."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    app.include_router(create_code_agent_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    response = TestClient(app).post(path, json=body)
    assert (response.status_code, response.json()) == (418, {"code": "test.routed"})
    assert routed == [None]
