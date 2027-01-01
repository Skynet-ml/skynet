"""Tests for the local-mode API: hidden routes, the local session, and submission gates."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.service import GRANT_CENTS, grant_cents
from ...config import settings
from ...connectors.github_repo import RepoFetchError
from ...exceptions import ServiceError
from ...local import cli_accounts, cli_settings, git_access, run_clis
from ...local.chat_providers import kept_clis, provider_choices, registry
from ...local.cli_commands import CliHook
from ...local.paired_access import PAIRED_HEADER, SCOPES_HEADER, PairedAccessMiddleware, gate
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...models.blackbox import BlackboxProposer
from ...models.common import ModelConfig
from ...registry.core import ServiceRegistry
from ...storage.models import (
    AgentEnginePreferenceModel,
    BillingCustomerModel,
    ExecutionBudgetModel,
    UserIdentityModel,
    UserModel,
)
from .. import agent_engine, model_billing
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_billing import enforce_local_mode_sources, enforce_raw_local_mode_sources
from ..preflight_execution import WizardPreflightCheck, WizardPreflightRequest, _canonical_execution_payload
from ..routers import submissions as _sub_mod
from ..routers import wizard_preflight
from ..routers.accounts import create_accounts_router
from ..routers.local_runtime import create_local_runtime_router
from .conftest import bypass_auth
from .test_protected_submissions import _payload
from .test_submissions_router import (
    _billing_engine,
    _FakeJobStore,
    _verified_byok_row,
    make_client,
)

_SECRET = "test-internal-secret"
_REAL_ENSURE_API_BUDGET = _sub_mod._ensure_api_budget
_LOCAL_PATHS = ("/local/status", "/auth/local/session")
# A local run on the user's own OpenRouter key; _local_submit_client saves that key.
_LOCAL_RUN = {"token_source": "byok", "reflection_model_config": {"name": "openrouter/openai/gpt-4o"}}
_REMOVED_RUN = {
    "token_source": "subscription",
    "reflection_model_config": {"name": "anthropic/claude-sonnet-4.6", "token_source": "subscription"},
}


def _run_payload(**overrides: Any) -> dict[str, Any]:
    """Build a ``/blackbox/run`` repository body.

    Args:
        **overrides: Top-level keys replacing the defaults.

    Returns:
        A dict matching ``BlackboxRunRequest``.
    """
    return {**_payload(), "username": "alice", **overrides}


class _Store:
    """Minimal store exposing only the SQLAlchemy engine the account routes need."""

    def __init__(self, engine: Any) -> None:
        """Hold the engine the accounts router opens sessions on.

        Args:
            engine: A SQLAlchemy engine with the account tables created.
        """
        self.engine = engine


@pytest.fixture
def local_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a client for the account and local-status routers.

    Args:
        monkeypatch: Pytest fixture used to set the shared secret and the Docker path.

    Returns:
        A ``TestClient`` over in-memory SQLite. Local mode stays off until a
        test turns it on.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    monkeypatch.setattr(settings, "docker_bin", "/nonexistent/skynet-test-binary")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UserModel.__table__.create(engine)
    UserIdentityModel.__table__.create(engine)
    store = _Store(engine)
    app = FastAPI()
    app.include_router(create_accounts_router(job_store=store))
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    return TestClient(app)


def test_local_routes_are_404_outside_local_mode(local_client: TestClient) -> None:
    """Hosted deployments answer 404 on both local-only routes."""
    status = local_client.get("/local/status")
    session = local_client.post("/auth/local/session", headers={"X-Internal-Auth": _SECRET})

    assert status.status_code == 404
    assert session.status_code == 404


def test_local_skills_lists_the_skills_of_the_asked_claude_account(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The menu gives the skills that the turn's account loads, and none for an account that is gone.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Turns on local mode and moves HOME and the state folder.
        tmp_path: Holds HOME and the accounts.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(settings, "local_mode", True)
    work = cli_accounts.add("claude-code").id
    added = Path(cli_accounts.folder_env("claude-code", work)["CLAUDE_CONFIG_DIR"])
    for root, name in ((tmp_path / "home" / ".claude", "first-skill"), (added, "work-skill")):
        folder = root / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nx\n", encoding="utf-8")

    def menu(**params: str) -> list[str]:
        """Read the menu.

        Args:
            **params: The query.

        Returns:
            The names of the skills.
        """
        return [skill["name"] for skill in local_client.get("/local/skills", params=params).json()["skills"]]

    assert menu() == ["first-skill"]
    assert menu(claude_account=work) == ["work-skill"]
    assert menu(claude_account="gone") == []
    assert menu(claude_account="../../home/.claude") == []


def test_local_skills_lists_the_chat_folder_skills(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``/local/skills`` lists each found skill for a picked folder, 403s for another folder, and 404s outside local mode.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Pytest fixture used to turn on local mode and fake discovery.
        tmp_path: Pytest's temporary directory, used as the state folder.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(repo)]), encoding="utf-8")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    folders: list[str | None] = []

    def fake_discover(folder: str | None, **_: Any) -> list[SimpleNamespace]:
        """Record the folder and return one fixed skill.

        Args:
            folder: The folder the router asks about.
            **_: Unused.

        Returns:
            One ``review`` skill.
        """
        folders.append(folder)
        return [SimpleNamespace(name="review", description="Review the diff.")]

    monkeypatch.setattr("core.api.routers.local_runtime.discover_skills", fake_discover)
    assert local_client.get("/local/skills").status_code == 404

    monkeypatch.setattr(settings, "local_mode", True)
    refused = local_client.get("/local/skills", params={"folder": str(tmp_path / "other")})
    response = local_client.get("/local/skills", params={"folder": str(repo)})

    assert refused.status_code == 403
    assert response.status_code == 200
    assert response.json() == {"skills": [{"name": "review", "description": "Review the diff."}]}
    assert folders == [str(repo)]


def test_cli_commands_list_the_chat_folder_commands(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The route lists a CLI's commands for a picked folder only, and none for an unknown CLI or account.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Pytest fixture used to turn on local mode and fake the listing.
        tmp_path: Pytest's temporary directory, used as the state folder.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(repo)]), encoding="utf-8")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    row = {"name": "deploy", "description": "Ship it", "hint": "target", "aliases": []}
    asked: list[tuple[str, Path | None]] = []

    async def fake_listing(provider: Any, folder: Path | None, _env: Any) -> tuple[list[dict[str, Any]], bool]:
        """Record what the route asks for and return one fixed command.

        Args:
            provider: The provider's factory.
            folder: The chat's folder.
            _env: Unused.

        Returns:
            One ``deploy`` command, and that more can come.
        """
        asked.append((provider.provider_id, folder))
        return [row], True

    monkeypatch.setattr("core.api.routers.local_runtime.listing", fake_listing)

    def get(**params: str) -> Any:
        """Call the route.

        Args:
            **params: The query.

        Returns:
            The response.
        """
        return local_client.get("/local/host-cli/commands", params=params)

    assert get(provider="kiro").status_code == 404
    monkeypatch.setattr(settings, "local_mode", True)
    assert get(provider="kiro", folder=str(tmp_path / "other")).status_code == 403
    assert get(provider="gone").json() == {"label": "gone", "commands": [], "more": False}
    assert get(provider="claude-code", account="../x").json() == {"label": "Claude Code", "commands": [], "more": False}
    assert get(provider="kiro", folder=str(repo)).json() == {"label": "Kiro", "commands": [row], "more": True}
    assert asked == [("kiro", repo)]

    async def engine_commands(provider: str, account: str, folder: Path | None) -> Any:
        """Answer as a ready engine.

        Args:
            provider: The provider id.
            account: The account id.
            folder: The chat's folder.

        Returns:
            No commands, which is also an answer.
        """
        asked.append((f"engine {provider} {account}", folder))
        return [], False

    monkeypatch.setattr("core.api.routers.local_runtime.engine_commands", engine_commands)
    assert get(provider="kiro", folder=str(repo)).json() == {"label": "Kiro", "commands": [], "more": False}
    assert get(provider="kiro", folder=str(tmp_path / "other")).status_code == 403
    assert asked[1:] == [("engine kiro first", repo)]


def test_no_cli_starts_for_a_list_while_it_is_off(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A CLI that the user turned off gives no commands and no hooks, and does not start for them.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Pytest fixture used to turn on local mode and fake the two lists.
        tmp_path: Pytest's temporary directory, used as the state folder.
    """
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(tmp_path)]), encoding="utf-8")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(settings, "local_mode", True)
    started: list[str] = []

    async def fake_commands(provider: Any, _folder: Any, _env: Any) -> tuple[list[dict[str, Any]], bool]:
        """Record a command list.

        Args:
            provider: The provider's factory.
            _folder: Unused.
            _env: Unused.

        Returns:
            No commands.
        """
        started.append(provider.provider_id)
        return [], False

    async def fake_hooks(provider: Any, _folder: Any, _env: Any) -> list[dict[str, Any]]:
        """Record a hook list.

        Args:
            provider: The provider's factory.
            _folder: Unused.
            _env: Unused.

        Returns:
            No hooks.
        """
        started.append(provider.provider_id)
        return []

    monkeypatch.setattr("core.api.routers.local_runtime.listing", fake_commands)
    monkeypatch.setattr("core.api.routers.local_runtime.hook_listing", fake_hooks)
    path = provider_choices.choices_path(str(tmp_path))
    query = {"provider": "codex-cli", "folder": str(tmp_path)}

    provider_choices.save_choice(path, "codex-cli", provider_choices.ProviderChoice(enabled=False, removed=True))
    commands = local_client.get("/local/host-cli/commands", params=query).json()
    assert (commands["commands"], commands["more"]) == ([], False)
    assert local_client.get("/local/host-cli/hooks", params=query).json() == {"hooks": [], "failed": True}
    assert started == []

    provider_choices.save_choice(path, "codex-cli", provider_choices.ProviderChoice())
    for name in ("commands", "hooks"):
        assert local_client.get(f"/local/host-cli/{name}", params=query).status_code == 200
    assert started == ["codex-cli", "codex-cli"]


def test_cli_hooks_need_a_picked_folder_and_a_cli_that_lists_them(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The route has the guards of the command list, and tells a failed read from an empty list.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Pytest fixture used to turn on local mode and fake Codex.
        tmp_path: Pytest's temporary directory, used as the state folder.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(repo)]), encoding="utf-8")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    asked: list[Path] = []
    answers: list[list[CliHook] | Exception] = [[CliHook("stop", "", "lint", "/a", True)], OSError("no CLI")]

    async def list_hooks(_self: Any, folder: Path, _env: Any) -> list[CliHook]:
        """Record the folder and give the next answer.

        Args:
            _self: The factory.
            folder: The chat's folder.
            _env: Unused.

        Returns:
            The hooks.
        """
        asked.append(folder)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(type(registry.PROVIDERS["codex-cli"]), "list_hooks", list_hooks)

    def get(**params: str) -> Any:
        """Call the route.

        Args:
            **params: The query.

        Returns:
            The response.
        """
        return local_client.get("/local/host-cli/hooks", params=params)

    failed = {"hooks": [], "failed": True}
    assert get(provider="codex-cli", folder=str(repo)).status_code == 404
    monkeypatch.setattr(settings, "local_mode", True)
    assert get(provider="codex-cli", folder=str(tmp_path / "other")).status_code == 403
    assert get(provider="gone", folder=str(repo)).json() == failed
    assert get(provider="kiro", folder=str(repo)).json() == failed
    assert get(provider="codex-cli", folder=str(repo), account="../x").json() == failed
    assert asked == []
    row = {"event": "stop", "matcher": "", "runs": "lint", "source": "/a", "enabled": True}
    assert get(provider="codex-cli", folder=str(repo)).json() == {"hooks": [row], "failed": False}
    assert get(provider="codex-cli", folder=str(repo)).json() == failed
    assert asked == [repo, repo]


def test_local_session_signs_in_the_local_user(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The right secret returns the local account; the first call creates it.

    Args:
        local_client: Client over the account routes.
        monkeypatch: Pytest fixture used to turn on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    first = local_client.post("/auth/local/session", headers={"X-Internal-Auth": _SECRET})
    second = local_client.post("/auth/local/session", headers={"X-Internal-Auth": _SECRET})

    assert first.status_code == 200, first.text
    assert first.json() == {
        "email": "local@skynet.local",
        "name": "local@skynet.local",
        "role": "user",
        "first_login": True,
    }
    assert second.json()["first_login"] is False


def test_local_session_rejects_a_wrong_secret(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wrong or missing internal secret gets 403.

    Args:
        local_client: Client over the account routes.
        monkeypatch: Pytest fixture used to turn on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    wrong = local_client.post("/auth/local/session", headers={"X-Internal-Auth": "wrong"})
    missing = local_client.post("/auth/local/session")

    assert wrong.status_code == 403
    assert missing.status_code == 403


def test_local_status_reports_docker(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode the status route reports each dependency.

    Args:
        local_client: Client over the local-status route.
        monkeypatch: Pytest fixture used to turn on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    body = local_client.get("/local/status").json()

    assert body["local_mode"] is True
    assert body["docker"]["available"] is False
    assert "Docker CLI not found" in body["docker"]["error"]
    assert body["sandbox_image"] is None
    assert "clis" not in body


def test_app_hides_local_routes_from_openapi() -> None:
    """The full app serves both routes but keeps them out of the schema."""
    with (
        patch("core.api.app.get_job_store"),
        patch("core.api.app.get_worker"),
    ):
        application = create_app(registry=ServiceRegistry())

    served = {getattr(route, "path", None) for route in application.routes}
    schema_paths = set(application.openapi()["paths"])

    assert set(_LOCAL_PATHS) <= served
    assert not set(_LOCAL_PATHS) & schema_paths


def _full_app(monkeypatch: pytest.MonkeyPatch, *, local_mode: bool) -> FastAPI:
    """Build the full app with local mode set before ``create_app`` reads it.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        local_mode: Whether the app starts in local mode.

    Returns:
        The assembled application with its stores and worker stubbed.
    """
    monkeypatch.setattr(settings, "local_mode", local_mode)
    with (
        patch("core.api.app.get_job_store"),
        patch("core.api.app.get_worker"),
    ):
        return create_app(registry=ServiceRegistry())


@pytest.mark.parametrize("host", ["127.0.0.1:48100", "localhost:48100", "127.0.0.1", "localhost:8000"])
def test_local_mode_serves_loopback_host_names(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    """The desktop app and local dev reach the API as 127.0.0.1 or localhost.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        host: The Host header the browser or the web server sends.
    """
    client = TestClient(_full_app(monkeypatch, local_mode=True))

    assert client.get("/openapi.json", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:48100", "127.0.0.1.evil.example", "[::1]:48100", ""])
def test_local_mode_refuses_a_foreign_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    """A DNS-rebound page keeps its own name in Host, so the API refuses it.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        host: A Host header that does not name this machine's loopback.
    """
    client = TestClient(_full_app(monkeypatch, local_mode=True))

    assert client.get("/openapi.json", headers={"host": host}).status_code == 400
    assert client.post("/auth/local/session", headers={"host": host}).status_code == 400


def test_local_mode_gives_a_page_of_an_agent_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page of an agent that gets to this API gets no answer: it has no token.

    Its frame has an opaque origin, so the browser sends ``Origin: null`` and no session.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    app = _full_app(monkeypatch, local_mode=True)
    client = TestClient(app, base_url="http://127.0.0.1:48100", headers={"origin": "null"})
    asked = [
        (method, re.sub(r"{[^}]*}", "x", route.path))
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(("/local/", "/auth/local/"))
        for method in route.methods
    ]

    answers = {(method, path): client.request(method, path) for method, path in asked}

    assert len(answers) > 20
    assert {
        asked: answer.status_code for asked, answer in answers.items() if answer.status_code not in (401, 403)
    } == {}
    assert not any("access-control-allow-origin" in answer.headers for answer in answers.values())


def test_hosted_mode_does_not_check_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments sit behind their own load balancer host rules.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    client = TestClient(_full_app(monkeypatch, local_mode=False))

    assert client.get("/openapi.json", headers={"host": "api-staging.skynetml.com"}).status_code == 200


def _local_submit_client(
    monkeypatch: pytest.MonkeyPatch, *, local_mode: bool, key: str | None = "verified"
) -> tuple[TestClient, _FakeJobStore]:
    """Build a ``/blackbox/run`` client that runs the real budget step.

    The billing database has no wallet for ``alice``, so the account has a $0
    Stripe balance. The setup check itself is replaced; its behavior is
    covered by ``test_protected_submissions.py``. The payload's code check is
    replaced too.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the stubs.
        local_mode: Whether the deployment runs in local mode.
        key: The status of ``alice``'s saved OpenRouter key, or ``None`` for no key.

    Returns:
        The client and its fake store.
    """
    store = _FakeJobStore()
    store.engine = _billing_engine()
    client = make_client(store, monkeypatch=monkeypatch)
    monkeypatch.setattr(_sub_mod.settings, "local_mode", local_mode)
    monkeypatch.setattr(_sub_mod, "_ensure_api_budget", _REAL_ENSURE_API_BUDGET)
    monkeypatch.setattr(
        _sub_mod,
        "run_preflight",
        lambda *args, **kwargs: SimpleNamespace(
            pending_reason=None, status="succeeded", id="preflight-fixture", fingerprint="fixture"
        ),
    )
    # The real check runs the metric in a subprocess with a 30s limit, which a
    # busy machine can miss; test_repo_submit.py covers that check.
    monkeypatch.setattr(_sub_mod, "validate_blackbox_payload", lambda payload: None)
    _save_openrouter_key(monkeypatch, store, key)
    return client, store


def test_local_own_key_run_creates_an_uncapped_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode a run on the user's own key with a $0 balance is accepted, not refused with 402.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN, max_cost_cents=None))

    assert resp.status_code == 201, resp.text
    with Session(store.engine) as session:
        budget = session.scalars(select(ExecutionBudgetModel)).one()
        wallet = session.get(BillingCustomerModel, "alice")
    assert budget.username == "alice"
    assert budget.uncapped is True
    assert wallet is not None
    assert wallet.balance_cents == 0
    payload = store._jobs[resp.json()["optimization_id"]]["payload"]
    assert payload["token_source"] == "byok"
    assert payload["execution_budget_id"] == budget.id


def test_failed_setup_gate_returns_its_reasons(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run the repository gate refuses gets a 409 that lists each failure (SKY-372, SKY-646).

    Args:
        monkeypatch: Pytest fixture used to set local mode and the failed setup check.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    checks = [
        WizardPreflightCheck(
            key="setup",
            status="failed",
            message="The service jira in ascent.toml needs the secret JIRA_TOKEN.",
            message_code="repo_gate.missing_secret",
            message_params={"service": "jira", "secret": "JIRA_TOKEN"},
        ),
        WizardPreflightCheck(
            key="setup",
            status="failed",
            message="ascent.toml sets proposer.network.",
            message_code="repo_gate.unenforced_local",
            message_params={"key": "proposer.network"},
        ),
        WizardPreflightCheck(
            key="setup",
            status="failed",
            message=(
                "Traceback (most recent call last):\n"
                '  File "/Users/someone/work/run.py", line 3, in main\n'
                "ValueError: No rows in /Users/someone/work/cases.csv with token=abc123"
            ),
        ),
        WizardPreflightCheck(key="usage", status="succeeded"),
    ]
    monkeypatch.setattr(
        _sub_mod,
        "run_preflight",
        lambda *args, **kwargs: SimpleNamespace(pending_reason=None, status="failed", checks=checks),
    )

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN))

    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "submission.validation_failed"
    assert body["params"]["failures"] == [
        {"key": "repo_gate.missing_secret", "params": {"service": "jira", "secret": "JIRA_TOKEN"}},
        {"key": "repo_gate.unenforced_local", "params": {"key": "proposer.network"}},
        {
            "key": "workflow.validation_failed",
            "params": {"error": "ValueError: No rows in cases.csv with token=[REDACTED]"},
        },
    ]
    # A client that reads only the English detail sees the same causes, and no name of a removed setting.
    assert body["detail"].startswith("The service jira in ascent.toml needs the secret JIRA_TOKEN")
    assert body["detail"].endswith("The setup check failed: ValueError: No rows in cases.csv with token=[REDACTED]")
    assert store.created_ids() == []


def test_uncoded_setup_failure_is_not_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """A setup failure without a catalog code still names its cause in the 409 (SKY-646).

    Args:
        monkeypatch: Pytest fixture used to set local mode and the failed setup check.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    checks = [WizardPreflightCheck(key="setup", status="failed", message="Auto needs at least 6 scorer runs.")]
    monkeypatch.setattr(
        _sub_mod,
        "run_preflight",
        lambda *args, **kwargs: SimpleNamespace(pending_reason=None, status="failed", checks=checks),
    )

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN))

    assert resp.status_code == 409, resp.text
    assert resp.json()["params"]["failures"] == [
        {"key": "workflow.validation_failed", "params": {"error": "Auto needs at least 6 scorer runs."}}
    ]
    assert store.created_ids() == []


def test_a_model_with_two_payment_sources_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal names the model that the user must fix (SKY-1442).

    Args:
        monkeypatch: Stands in the run's model list.
    """
    configs = [
        ModelConfig(name="openai/gpt-5", token_source="managed"),
        ModelConfig(name="openai/gpt-5", token_source="byok"),
    ]
    monkeypatch.setattr(model_billing, "request_model_configs", lambda payload: configs)

    payload: Any = SimpleNamespace(token_source="managed")

    with pytest.raises(DomainError) as refused:
        model_billing.normalize_model_token_sources(payload)

    assert refused.value.detail == (
        "The setup check failed: The model openai/gpt-5 has two payment sources. Use one source for each model."
    )


def test_an_invalid_run_names_its_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run rules' own refusal reaches the user, without the private path in it (SKY-1442).

    Args:
        monkeypatch: Pytest fixture used to set local mode and the refusal.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    def refuse(_payload: object) -> None:
        """Refuse the run as the run rules do.

        Args:
            _payload: The run request.

        Raises:
            ServiceError: Always.
        """
        raise ServiceError("Auto needs at least 6 scorer runs. See /Users/someone/work/ascent.toml")

    monkeypatch.setattr(_sub_mod, "_protected_submission", lambda *args, **kwargs: None)
    monkeypatch.setattr(_sub_mod, "validate_blackbox_payload", refuse)

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN))

    assert resp.status_code == 400, resp.text
    assert resp.json()["params"]["failures"] == [
        {
            "key": "workflow.validation_failed",
            "params": {"error": "Auto needs at least 6 scorer runs. See ascent.toml"},
        }
    ]
    assert store.created_ids() == []


@pytest.mark.parametrize("local_mode", [False, True])
def test_subscription_run_is_refused(monkeypatch: pytest.MonkeyPatch, local_mode: bool) -> None:
    """Every deployment refuses the removed subscription source with 422 (SKY-1208).

    Args:
        monkeypatch: Pytest fixture used to switch local mode.
        local_mode: Whether the deployment runs in local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=local_mode)

    resp = client.post("/blackbox/run", json=_run_payload(**_REMOVED_RUN))

    assert resp.status_code == 422
    assert store.created_ids() == []


@pytest.mark.parametrize("field", ["execution_runtime", "proposer_runtime"])
def test_docker_runtime_is_refused_outside_local_mode(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    """A hosted deployment runs only Vercel sandboxes, so a Docker run gets 422.

    Args:
        monkeypatch: Pytest fixture used to switch local mode.
        field: The runtime field that names Docker.
    """
    payload = SimpleNamespace(**{field: "docker"})
    monkeypatch.setattr(settings, "local_mode", False)

    with pytest.raises(DomainError) as refused:
        enforce_local_mode_sources(payload, "byok", [])

    assert refused.value.status_code == 422
    assert refused.value.code == "local.not_available"
    monkeypatch.setattr(settings, "local_mode", True)
    enforce_local_mode_sources(payload, "byok", [])


def test_managed_run_is_refused_in_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app has no managed routing, so a managed model gets 422.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    resp = client.post("/blackbox/run", json=_run_payload())

    assert resp.status_code == 422
    assert resp.json()["code"] == "models.managed_unavailable_local"
    assert store.created_ids() == []


def test_own_key_run_is_accepted_in_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app runs an optimization on the user's own OpenRouter key, billed as BYOK.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the vault key.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    resp = client.post(
        "/blackbox/run",
        json=_run_payload(token_source="byok", reflection_model_config={"name": "openrouter/openai/gpt-4o"}),
    )

    assert resp.status_code == 201, resp.text
    overview = store._jobs[store.created_ids()[0]]["overview"]
    assert overview["token_source"] == "byok"
    assert set(overview["token_sources_by_model"].values()) == {"byok"}


def test_local_mode_grants_the_local_credit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new local account gets ``local_grant_cents`` instead of the hosted grant.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_grant_cents", 12_345)
    assert grant_cents() == GRANT_CENTS

    monkeypatch.setattr(settings, "local_mode", True)
    assert grant_cents() == 12_345


def _execution_request(**overrides: Any) -> WizardPreflightRequest:
    """Build a repository execution setup check around ``_run_payload``.

    Args:
        **overrides: Top-level payload keys replacing the defaults.

    Returns:
        A request in the shape the wizard sends before a run.
    """
    return WizardPreflightRequest(
        scope="execution",
        workflow="anything",
        payload=_run_payload(**overrides),
        execution_budget_id="draft",
        execution_budget_revision=1,
    )


@pytest.mark.parametrize("local_mode", [False, True])
def test_execution_check_refuses_a_subscription_model(monkeypatch: pytest.MonkeyPatch, local_mode: bool) -> None:
    """Every setup check refuses the removed subscription source with 422 (SKY-1208).

    Args:
        monkeypatch: Pytest fixture used to switch local mode.
        local_mode: Whether the deployment runs in local mode.
    """
    monkeypatch.setattr(settings, "local_mode", local_mode)
    monkeypatch.setattr(wizard_preflight, "enforce_submission_rate", lambda *_: None)
    app = FastAPI()
    app.include_router(wizard_preflight.create_wizard_preflight_router(job_store=object()))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice", "user", ())
    request = _execution_request().model_dump(mode="json")
    request["payload"].update(_REMOVED_RUN)
    with TestClient(app) as client:
        response = client.post("/wizard/preflight", json=request)

    assert response.status_code == 422


def test_local_execution_check_refuses_a_managed_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode refuses a managed check, as it refuses the managed run.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    with pytest.raises(DomainError) as refused:
        _canonical_execution_payload(_execution_request(), "alice")

    assert refused.value.code == "models.managed_unavailable_local"


# The evaluation check validates the scorer before it runs the gate, so these
# requests carry a valid scorer to reach the gate.
_VALID_SCORER = {"kind": "python", "metric_code": "def score(p):\n    return 1\n"}


@pytest.mark.parametrize(
    "payload",
    [
        {"token_source": "subscription"},
        {"task_model_config": {"name": "anthropic/claude-sonnet-4.6", "token_source": "subscription"}},
        {"execution_runtime": "docker"},
        {"proposer_runtime": "docker"},
    ],
)
def test_hosted_wizard_check_refuses_local_only_work(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> None:
    """The hosted wizard check route refuses removed or local-only work before it claims a budget.

    The job store is a bare object, so the request would fail if the check
    went past the gate.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
        payload: Raw evaluation inputs that only a local deployment can run.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(wizard_preflight, "enforce_submission_rate", lambda username: None)
    app = FastAPI()
    app.include_router(wizard_preflight.create_wizard_preflight_router(job_store=object()))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice", "user", ())

    with TestClient(app) as client:
        response = client.post(
            "/wizard/preflight",
            json={
                "workflow": "anything",
                "scope": "evaluation",
                "payload": {**payload, "scorer": _VALID_SCORER, "target": {"kind": "repo"}},
                "execution_budget_id": "draft",
                "execution_budget_revision": 1,
            },
        )

    assert response.status_code == 422
    runtime_fields = {"execution_runtime", "proposer_runtime"}
    if runtime_fields & payload.keys():
        assert response.json()["detail"] == DomainError("local.not_available").detail
    else:
        assert response.json()["detail"] == (
            "The setup check failed: The payment source 'subscription' does not exist anymore. "
            "Use credit or your own key."
        )


def test_local_wizard_check_passes_the_raw_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode lets a raw own-key input through the gate.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    enforce_raw_local_mode_sources({"token_source": "byok", "proposer": {"harness": "codex"}})


def _engine_setup(store: Any, *, stored: str | None) -> None:
    """Write an old engine row for the caller.

    Args:
        store: Job store whose database receives the row.
        stored: The engine an old ``alice`` row names, or ``None`` for no row.
            The engine ignores these rows.
    """
    if stored is not None:
        with Session(store.engine) as session:
            session.add(AgentEnginePreferenceModel(username="alice", engine=stored))
            session.commit()


def _stored_proposer(store: _FakeJobStore, resp: Any) -> dict[str, Any]:
    """Return the proposer settings the accepted run stored.

    Args:
        store: The fake job store.
        resp: The accepted ``/blackbox/run`` response.

    Returns:
        The stored ``proposer`` object.
    """
    assert resp.status_code == 201, resp.text
    return store._jobs[resp.json()["optimization_id"]]["payload"]["proposer"]


def _save_openrouter_key(monkeypatch: pytest.MonkeyPatch, store: Any, status: str | None) -> None:
    """Save an OpenRouter key for ``alice`` with the given status.

    Args:
        monkeypatch: Pytest fixture used to install the vault key.
        store: Job store whose engine holds the key vault.
        status: The key's status, or ``None`` to save no key.
    """
    if status is None:
        return
    row = _verified_byok_row(monkeypatch)
    row.status = status
    with Session(store.engine) as session:
        session.add(row)
        session.commit()


@pytest.mark.parametrize("key", [None, "unverified", "verified"])
def test_local_agent_turn_with_no_model_stays_empty(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    """An old engine row never fills an empty agent pick; the router runs it on a verified key or refuses it (SKY-1208).

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        key: The status of the caller's saved OpenRouter key, or ``None`` for no key.
    """
    _client, store = _local_submit_client(monkeypatch, local_mode=True, key=key)
    _engine_setup(store, stored="openrouter")

    assert agent_engine.engine_agent_model(store, "alice", None) is None


@pytest.mark.parametrize(
    ("stored", "proposer"),
    [
        ("openrouter", {}),
        (None, {}),
        (None, {"harness": "custom", "run_command": "my-agent --model {model}"}),
    ],
)
def test_local_proposer_gets_no_cli_from_the_agent_engine(
    monkeypatch: pytest.MonkeyPatch,
    stored: str | None,
    proposer: dict[str, Any],
) -> None:
    """An old engine row or a custom harness adds no field to the stored proposer (SKY-1219).

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        stored: The engine an old row names, if any; it must not apply.
        proposer: The run's proposer settings.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(store, stored=stored)

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN, proposer=proposer))

    assert set(_stored_proposer(store, resp)) <= set(BlackboxProposer.model_fields)


def test_hosted_proposer_ignores_the_agent_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted mode stores only proposer fields.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    store = _FakeJobStore()
    client = make_client(store, monkeypatch=monkeypatch)
    monkeypatch.setattr(settings, "local_mode", False)

    resp = client.post("/blackbox/run", json=_run_payload())

    assert set(_stored_proposer(store, resp)) <= set(BlackboxProposer.model_fields)


def test_old_client_plan_shares_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """An old client that still sends ``plan_shares`` gets a normal run, and the job drops the field.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    shares = [{"cli": "codex", "limit": "weekly", "percent": 10}]

    resp = client.post("/blackbox/run", json=_run_payload(**_LOCAL_RUN, plan_shares=shares))

    assert resp.status_code == 201, resp.text
    assert "plan_shares" not in store._jobs[resp.json()["optimization_id"]]["payload"]


def test_local_git_access_lists_repositories_and_branches_with_the_detected_method(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The picker lists come from the Mac's own git with the detected method, and only in local mode (SKY-1249).

    Args:
        local_client: Client over the local routes.
        monkeypatch: Pytest fixture used to turn on local mode and fake the git lookups.
        tmp_path: The local state folder.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    assert local_client.get("/local/git-access/repos").status_code == 404
    assert local_client.get("/local/git-access/branches", params={"repo": "acme/app"}).status_code == 404

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(git_access, "detected_method", lambda: "gh")
    repo = {
        "full_name": "acme/app",
        "private": True,
        "description": None,
        "language": None,
        "default_branch": "main",
        "pushed_at": None,
    }
    calls: list[tuple[str, str]] = []

    def repositories(method: str, search: str) -> list[dict[str, Any]]:
        calls.append((method, search))
        return [repo]

    def branches(method: str, repository: str) -> dict[str, Any]:
        calls.append((method, repository))
        if repository == "acme/gone":
            raise RepoFetchError("git ls-remote failed: Repository not found. Run `gh auth login`.")
        return {"default_branch": "main", "branches": ["main"]}

    monkeypatch.setattr(git_access, "list_repositories", repositories)
    monkeypatch.setattr(git_access, "list_branches", branches)

    assert local_client.get("/local/git-access/repos", params={"search": "app"}).json() == {"repositories": [repo]}
    assert local_client.get("/local/git-access/branches", params={"repo": "acme/app"}).json() == {
        "default_branch": "main",
        "branches": ["main"],
    }
    assert calls == [("gh", "app"), ("gh", "acme/app")]
    gone = local_client.get("/local/git-access/branches", params={"repo": "acme/gone"})
    assert gone.status_code == 502
    assert "gh auth login" in gone.json()["detail"]
    assert local_client.get("/local/git-access/branches", params={"repo": "not a repo"}).status_code == 422


@pytest.mark.parametrize("answer", [True, False, None])
def test_the_login_status_tells_what_the_cli_says(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, answer: bool | None
) -> None:
    """The setup screen asks the CLI itself, and learns when nobody can tell."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(run_clis, "sign_in_status", lambda _provider: answer)
    monkeypatch.setattr(run_clis, "_with_models", {"kiro"})
    status = local_client.get("/local/host-cli/providers/kiro/login/status")
    assert (status.status_code, status.json()) == (
        200,
        {"signed_in": answer, "ready": answer is not False, "sign_out": True},
    )


def test_the_settings_tell_the_default_of_a_number(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The screen shows what Claude Code uses while the user gives no value."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    fields = local_client.get("/local/host-cli/providers/claude-code/settings").json()["fields"]
    [compact] = [field for field in fields if field["key"] == "autoCompactTokens"]
    assert (compact["value"], compact["default"]) == (None, 400_000)


@pytest.mark.parametrize(
    ("provider_id", "variable", "own"),
    [("claude-code", "CLAUDE_CONFIG_DIR", ".claude"), ("codex-cli", "CODEX_HOME", ".codex")],
)
def test_the_settings_tell_the_config_folder_of_the_cli(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider_id: str,
    variable: str,
    own: str,
) -> None:
    """The screen shows the CLI's own folder, or the one its variable names, while the user sets none."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    def folder() -> tuple[Any, Any]:
        """Return the value and the default of the config folder field."""
        fields = local_client.get(f"/local/host-cli/providers/{provider_id}/settings").json()["fields"]
        [found] = [field for field in fields if field["key"] == "configFolder"]
        return found["value"], found["default"]

    monkeypatch.delenv(variable, raising=False)
    assert folder() == (None, str(tmp_path / own))
    monkeypatch.setenv(variable, "/moved")
    assert folder() == (None, "/moved")


@pytest.mark.parametrize(
    ("values", "retired"),
    [
        ({"favoriteModels": ["opus"]}, []),
        ({"favoriteModels": ["opus"], "autoCompactTokens": 300_000}, ["claude-code"]),
    ],
)
def test_a_change_of_the_model_picker_alone_keeps_the_cli_running(
    local_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    values: dict[str, Any],
    retired: list[str],
) -> None:
    """A favorite model does not end the CLI of an open chat; a setting that the CLI reads does."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    ended: list[str] = []

    async def retire(provider_id: str) -> None:
        """Record the provider whose CLI ends."""
        ended.append(provider_id)

    monkeypatch.setattr(kept_clis, "retire_provider", retire)
    answer = local_client.put("/local/host-cli/providers/claude-code/settings", json={"values": values})
    assert (answer.status_code, ended) == (200, retired)


def test_the_model_lists_of_a_cli_come_from_the_chat_engine(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The engine's lists win over the file, and a save goes to the engine.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Turns on local mode and replaces the engine.
        tmp_path: The state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    lists: dict[str, Any] = {
        "favorites": [{"account": "claudeAgent", "model": "opus"}],
        "accounts": [{"account": "claudeAgent", "hidden": ["haiku"], "order": []}],
    }

    async def call(_group: str, method: str, *args: Any) -> Any:
        """Answer as the engine does."""
        if method == "setLists":
            lists["favorites"] = [{"account": args[0], "model": model} for model in args[1]["favorites"]]
            return None
        return lists

    engine = SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    monkeypatch.setattr("core.api.routers.local_runtime.get_engine", lambda: engine)

    def shown(answer: Any) -> dict[str, Any]:
        """Read the values of the model lists from an answer."""
        return {row["key"]: row["value"] for row in answer.json()["fields"] if row["key"] in cli_settings.MODEL_LISTS}

    path = "/local/host-cli/providers/claude-code/settings"
    assert shown(local_client.get(path)) == {"favoriteModels": ["opus"], "hiddenModels": ["haiku"], "modelOrder": None}
    saved = local_client.put(path, json={"values": {"favoriteModels": ["sonnet"]}})
    assert shown(saved) == {"favoriteModels": ["sonnet"], "hiddenModels": ["haiku"], "modelOrder": None}
    assert lists["favorites"] == [{"account": "claudeAgent", "model": "sonnet"}]


def test_a_paired_browser_gets_no_value_of_a_variable_and_keeps_it(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A browser with a pairing link sees the names only, and its save changes no value that it does not know.

    Args:
        local_client: Client over the local routes, as the owner's window.
        monkeypatch: Turns on local mode and replaces the engine.
        tmp_path: The state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(settings, "local_user_email", "me@example.test")
    synced: list[bool] = []

    async def sync(_client: Any) -> list[Any]:
        """Record that the engine got the settings."""
        synced.append(True)
        return []

    monkeypatch.setattr("core.api.routers.local_runtime.engine_accounts.sync", sync)
    monkeypatch.setattr("core.api.routers.local_runtime.get_engine", MagicMock)
    monkeypatch.setattr("core.api.routers.local_runtime.engine_lists", AsyncMock(return_value=None))
    app = cast(FastAPI, local_client.app)
    app.add_middleware(PairedAccessMiddleware)
    secret = gate.open()
    scopes = "orchestration:read settings:write providers:manage terminal:operate"
    paired = {PAIRED_HEADER: secret, SCOPES_HEADER: scopes}
    path = "/local/host-cli/providers/claude-code/settings"
    place = {"provider": "onepassword", "reference": "op://work/key/value"}
    try:
        own = local_client.put(path, json={"env": {"REGION": "unseen-1", "MODE": "unseen-2", "MY_TOKEN": place}})
        assert own.status_code == 200
        assert {"name": "REGION", "value": "unseen-1"} in own.json()["env"]
        assert synced == []

        seen = local_client.get(path, headers=paired)
        assert seen.status_code == 200
        assert "unseen" not in seen.text
        rows = {row["name"]: row["value"] for row in seen.json()["env"]}
        assert rows == {"REGION": None, "MODE": None, "MY_TOKEN": place}

        saved = local_client.put(path, headers=paired, json={"env": {"MODE": "changed", "NEW": "unseen-3"}})
        assert saved.status_code == 200
        assert "unseen" not in saved.text
        assert "changed" not in saved.text
        assert synced == [True]
        stored = {row["name"]: row["value"] for row in local_client.get(path).json()["env"]}
        assert stored == {"REGION": "unseen-1", "MODE": "changed", "NEW": "unseen-3", "MY_TOKEN": place}

        renamed = local_client.put(path, headers=paired, json={"env": {"OTHER": None}})
        assert renamed.status_code == 200, "a name that is gone already is no error"
        assert {row["name"]: row["value"] for row in local_client.get(path).json()["env"]} == stored

        reader = {PAIRED_HEADER: secret, SCOPES_HEADER: "orchestration:read"}
        assert local_client.put(path, headers=reader, json={"env": {}}).status_code == 403
    finally:
        gate.close()


def test_local_skills_come_from_the_chat_engine_for_the_chats_cli(
    local_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The engine tells the skills of the CLI, and the folders count while it cannot.

    Args:
        local_client: Client over the local routes.
        monkeypatch: Turns on local mode, replaces the engine and the discovery.
        tmp_path: The state folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    told: list[list[dict[str, str]] | None] = [[{"name": "ship", "description": "Ships"}], None]
    asked: list[tuple[str, str, str | None]] = []

    async def engine_skills(provider: str, account: str, folder: str | None) -> list[dict[str, str]] | None:
        """Record the question and give the next answer."""
        asked.append((provider, account, folder))
        return told.pop(0)

    monkeypatch.setattr("core.api.routers.local_runtime.engine_skills", engine_skills)
    monkeypatch.setattr(
        "core.api.routers.local_runtime.discover_skills",
        lambda *_args, **_kwargs: [SimpleNamespace(name="folder", description="d")],
    )
    query = {"provider": "codex-cli"}
    assert local_client.get("/local/skills", params=query).json()["skills"][0]["name"] == "ship"
    assert local_client.get("/local/skills", params=query).json()["skills"][0]["name"] == "folder"
    assert asked == [("codex-cli", "first", None)] * 2
    assert local_client.get("/local/skills", params={**query, "account": "gone"}).json() == {"skills": []}
    assert len(asked) == 2
