"""Tests for the agent engine: agent picks, account data, routing and the subscription check."""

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
from ...config import Settings
from ...exceptions import AppError
from ...models.blackbox import BlackboxProposer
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


def local_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Return local-mode settings with a state folder in ``tmp_path``.

    Args:
        tmp_path: The test's directory.
        **overrides: More settings fields.

    Returns:
        A settings copy.
    """
    return config.settings.model_copy(
        update={
            "local_mode": True,
            "local_state_dir": str(tmp_path / "state"),
            **overrides,
        }
    )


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
    """Keep local mode off."""
    current = config.settings.model_copy(update={"local_mode": False})
    for module in (config, agent_engine, model_router):
        monkeypatch.setattr(module, "settings", current)


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn local mode on everywhere."""
    current = local_settings(tmp_path)
    for module in (config, agent_engine, model_router, language_models):
        monkeypatch.setattr(module, "settings", current)


@pytest.mark.usefixtures("hosted")
def test_hosted_agent_pick_stays_without_a_database_read() -> None:
    """Leave an agent pick untouched in hosted mode, with no DB read."""
    assert agent_engine.engine_agent_model(_NoDatabase(), _USER, None) is None
    assert agent_engine.engine_agent_model(_NoDatabase(), _USER, "openai/gpt-5.5") == "openai/gpt-5.5"


@pytest.mark.usefixtures("local")
def test_local_empty_agent_pick_is_refused() -> None:
    """Keep an empty agent pick empty in local mode, and let the model router refuse it."""
    assert agent_engine.engine_agent_model(None, _USER, None) is None
    with pytest.raises(DomainError) as caught:
        model_router.route_agent_model(agent_engine.engine_agent_model(None, _USER, None))
    assert caught.value.code == "models.managed_unavailable_local"


@pytest.mark.usefixtures("local")
@pytest.mark.parametrize(
    "model",
    [None, "", "auto:intelligent", "openai/gpt-5.5", "subscription/codex/openai/gpt-5.6-terra"],
    ids=["none", "empty", "retired_sentinel", "explicit_managed", "removed_subscription"],
)
def test_engine_never_fills_an_agent_pick(model: str | None) -> None:
    """Keep every agent pick as it is: no turn runs on a CLI login (SKY-1208).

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
@pytest.mark.parametrize("ultrafast", [False, True])
def test_hosted_chat_turn_maps_retired_effort_and_applies_supported_fast_mode(
    effort: str, priority: bool, ultrafast: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run a hosted turn at its top level with fast or Ultrafast mode only on supported endpoints.

    Args:
        effort: A retired level from an old pick.
        priority: Whether the selected model supports OpenRouter priority and Ultrafast routing.
        ultrafast: Whether the composer chose the Ultrafast tier.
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
    monkeypatch.setattr(
        model_fast_mode, "ultrafast_providers", lambda model: ("anthropic/ultrafast",) if priority else ()
    )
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
            "ultrafast_mode": ultrafast,
        },
        headers={"Authorization": f"Bearer {_session_token(_USER)}"},
    )
    assert response.status_code == 200, response.text
    model_config = seen["config"]
    assert model_config.token_source != "subscription"
    assert model_config.extra.get("reasoning_effort") == "high"
    assert "skynet_cli_fast" not in (model_config.extra.get("extra_body") or {})
    if priority:
        tag = "anthropic/ultrafast" if ultrafast else "anthropic/fast"
        assert model_config.extra["extra_body"]["provider"]["only"] == [tag]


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
    """Send the empty pick to the model router on each agent route.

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


def _subscription_request(*, proposer: bool = True, task: bool = False, provider: str | None = None) -> Any:
    """Build a request that names the Antigravity subscription.

    Args:
        proposer: Whether the proposer runs on the subscription.
        task: Whether the request carries a stored run's task subscription, which no box uses (SKY-1247).
        provider: The request's sandbox provider.

    Returns:
        The request stand-in.
    """
    return SimpleNamespace(
        proposer=BlackboxProposer(subscription_cli="antigravity") if proposer else BlackboxProposer(),
        task_subscription_cli="antigravity" if task else None,
        sandbox_provider=provider,
    )


def _logins(monkeypatch: pytest.MonkeyPatch, status: str) -> list[str]:
    """Answer every login check with ``status`` and record the CLIs checked.

    Args:
        monkeypatch: Pytest's patch fixture.
        status: The login folder's state.

    Returns:
        The CLIs that the engine checked.
    """
    checked: list[str] = []

    def login_state(cli: str, _settings: object) -> dict[str, str]:
        """Record the CLI and answer with the test's login state.

        Args:
            cli: The CLI that the engine checks.
            _settings: Unused.

        Returns:
            The login folder's state.
        """
        checked.append(cli)
        return {"status": status}

    monkeypatch.setattr(agent_engine, "login_state", login_state)
    return checked


@pytest.mark.usefixtures("hosted")
def test_a_hosted_run_refuses_a_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a subscription proposer outside the Mac app with a 422, and check no login.

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    checked = _logins(monkeypatch, "signed_in")
    with pytest.raises(AppError, match="only in the Mac app") as refused:
        agent_engine.check_subscription_clis(_subscription_request())
    assert refused.value.status_code == 422
    assert checked == []


@pytest.mark.usefixtures("hosted")
def test_a_task_subscription_alone_needs_no_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check no login for a stored task subscription, because no box mounts it any more (SKY-1247).

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    checked = _logins(monkeypatch, "signed_out")

    agent_engine.check_subscription_clis(_subscription_request(proposer=False, task=True))

    assert checked == []


@pytest.mark.usefixtures("local")
def test_a_subscription_needs_apple_container_boxes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a subscription on any other local provider, named or the default.

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    _logins(monkeypatch, "signed_in")
    monkeypatch.setattr(agent_engine.settings, "local_sandbox_provider", "docker")
    for provider in ("docker", None):
        with pytest.raises(AppError, match="apple_container") as refused:
            agent_engine.check_subscription_clis(_subscription_request(provider=provider))
        assert refused.value.status_code == 422


@pytest.mark.parametrize("status", ["signed_out", "not_installed", "signing_in", "error"])
@pytest.mark.usefixtures("local")
def test_a_subscription_needs_a_signed_in_login(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    """Refuse a subscription whose login folder is not signed in, and tell the user to sign in.

    Args:
        monkeypatch: Pytest's patch fixture.
        status: The login folder's state.
    """
    checked = _logins(monkeypatch, status)
    with pytest.raises(AppError, match="Sign in to antigravity") as refused:
        agent_engine.check_subscription_clis(_subscription_request(provider="apple_container"))
    assert refused.value.status_code == 422
    assert checked == ["antigravity"]


@pytest.mark.usefixtures("local")
def test_a_signed_in_subscription_proposer_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept a signed-in subscription in apple_container boxes, and keep its proposer on its harness.

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    checked = _logins(monkeypatch, "signed_in")
    request = _subscription_request(provider="apple_container")

    agent_engine.check_subscription_clis(request)

    assert request.proposer.harness == "antigravity_cli"
    assert checked == ["antigravity"]
