"""Tests for the agent engine: agent picks, account data, routing and the subscription check."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ... import config
from ...config import Settings
from ...exceptions import AppError
from ...models import blackbox
from ...models.blackbox import (
    BOX_LOGIN_RETIRED,
    STORED_PAYLOAD_CONTEXT,
    BlackboxMetricModel,
    BlackboxProposer,
    CliSetup,
)
from ...service_gateway import language_models
from ...storage.models import AgentEnginePreferenceModel, Base, UserModel
from .. import agent_engine, model_fast_mode, model_router
from .. import auth as auth_mod
from ..account_data_service import delete_account, export_account
from ..errors import DomainError
from ..model_catalog import CatalogModel
from ..routers import generalist_agent as agent_mod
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
    for module in (config, agent_engine, blackbox, model_router, language_models):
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


@pytest.mark.parametrize("effort", ["ultra", "ultrathink", "ultracode"])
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


def _cli_request(*, metric: bool = False, **proposer: Any) -> Any:
    """Build a request whose proposer, or only its metric, runs on the user's own CLI.

    Args:
        metric: Whether the metric model names the CLI, and the proposer names none.
        **proposer: The proposer's fields.

    Returns:
        The request stand-in.
    """
    if metric:
        return SimpleNamespace(proposer=BlackboxProposer(), metric_model=BlackboxMetricModel(cli="codex-cli"))
    return SimpleNamespace(proposer=BlackboxProposer.model_validate({"subscription_cli": "codex-cli", **proposer}))


@pytest.fixture
def checked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, CliSetup | None]]:
    """Answer each CLI check with no problem, so no test starts a CLI of this Mac.

    Args:
        monkeypatch: Pytest's patch fixture.

    Returns:
        The CLIs that the engine checked, each with its setup.
    """
    seen: list[tuple[str, CliSetup | None]] = []
    monkeypatch.setattr(agent_engine, "cli_problem", lambda cli, setup=None: seen.append((cli, setup)))
    return seen


@pytest.mark.usefixtures("hosted")
@pytest.mark.parametrize("metric", [False, True], ids=["proposer", "metric"])
def test_a_hosted_run_refuses_a_cli(checked: list[Any], metric: bool) -> None:
    """Refuse a CLI outside the Mac app with a 422, and check no CLI.

    Args:
        checked: The CLIs that the engine checked.
        metric: Whether only the metric names the CLI.
    """
    # The model refuses a hosted proposer with a CLI first; a stand-in passes it, as the evaluation preflight does.
    request = _cli_request(metric=True) if metric else SimpleNamespace(proposer=SimpleNamespace(subscription_cli="pi"))
    with pytest.raises(AppError, match="only in the desktop app") as refused:
        agent_engine.check_subscription_clis(request)
    assert refused.value.status_code == 422
    assert checked == []


@pytest.mark.usefixtures("hosted")
def test_a_hosted_run_without_a_cli_is_accepted(checked: list[Any]) -> None:
    """Accept a hosted run on API models, and check no CLI.

    Args:
        checked: The CLIs that the engine checked.
    """
    agent_engine.check_subscription_clis(SimpleNamespace(proposer=BlackboxProposer(), metric_model=None))
    assert checked == []


@pytest.mark.usefixtures("local")
def test_a_stored_box_login_is_refused(checked: list[Any]) -> None:
    """Refuse a stored run that used a login inside its box, with no check of the CLI on this Mac.

    Args:
        checked: The CLIs that the engine checked.
    """
    proposer = BlackboxProposer.model_validate(
        {"harness": "codex", "subscription_cli": "codex"}, context=STORED_PAYLOAD_CONTEXT
    )
    with pytest.raises(AppError, match=re.escape(BOX_LOGIN_RETIRED)) as refused:
        agent_engine.check_subscription_clis(SimpleNamespace(proposer=proposer))
    assert refused.value.status_code == 422
    assert checked == []


@pytest.mark.usefixtures("local")
@pytest.mark.parametrize("metric", [False, True], ids=["proposer", "metric"])
def test_a_cli_with_a_problem_is_refused(monkeypatch: pytest.MonkeyPatch, metric: bool) -> None:
    """Give the user the CLI's own problem as the refusal.

    Args:
        monkeypatch: Pytest's patch fixture.
        metric: Whether only the metric names the CLI.
    """
    monkeypatch.setattr(agent_engine, "cli_problem", lambda cli, setup=None: f"Sign in to {cli}.")
    with pytest.raises(AppError, match="Sign in to codex-cli") as refused:
        agent_engine.check_subscription_clis(_cli_request(metric=metric))
    assert refused.value.status_code == 422


@pytest.mark.usefixtures("local")
def test_a_ready_cli_is_accepted_with_its_setup(checked: list[Any]) -> None:
    """Accept a CLI with no problem, and check it with the parts that the run turns off.

    Args:
        checked: The CLIs that the engine checked.
    """
    setup = CliSetup(hooks=False)
    request = _cli_request(cli_setup=setup)

    agent_engine.check_subscription_clis(request)

    assert request.proposer.harness == "local_cli"
    assert checked == [("codex-cli", setup)]


@pytest.mark.parametrize("effort", ["ultra", "ultrathink", "ultracode", "persistent"])
def test_a_request_takes_an_effort_of_a_local_cli(effort: str) -> None:
    """The level of a saved pick is valid for the turn and for a tagged model."""
    tag = {"value": "claude-code/opus", "label": "Opus", "effort": effort}
    assert agent_mod.ModelTag.model_validate(tag).effort == effort
    request = {"user_message": "hello", "reasoning_effort": effort, "model_tags": [tag]}
    assert agent_mod.GeneralistAgentRequest.model_validate(request).reasoning_effort == effort
