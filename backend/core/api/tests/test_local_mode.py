"""Tests for the local-mode API: hidden routes, the local session, and submission gates."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.service import GRANT_CENTS, grant_cents
from ...config import settings
from ...i18n_en import t_en
from ...local import plan_share
from ...local.calibration_state import IN_PROGRESS_KEY, state_path, write_state
from ...local.cli_catalog import CLI_MODELS
from ...local.cli_probe import clear_probe_cache
from ...local.cli_sessions import CliSessions
from ...local.plan_calibration import MAX_MODEL_RISE_POINTS, PlanCalibrator
from ...local.tests.test_cli_sessions import CLAUDE_CHAT, fake_roots, write_claude_session
from ...local.tests.test_plan_calibration import (
    CLAUDE_MODEL,
    FakeProcesses,
    FakeRuns,
    ProcessInfo,
    ScriptedPlan,
    fake_calibrator,
)
from ...models.blackbox import HOST_CLI_AUTO_KEY, BlackboxProposer
from ...registry.core import ServiceRegistry
from ...storage.models import (
    AgentEnginePreferenceModel,
    BillingCustomerModel,
    ExecutionBudgetModel,
    UserIdentityModel,
    UserModel,
)
from ...worker import repo_staging
from .. import agent_engine
from ..agent_engine import fill_proposer_host_cli
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_billing import enforce_local_mode_sources, enforce_raw_local_mode_sources
from ..preflight_execution import WizardPreflightCheck, WizardPreflightRequest, _canonical_execution_payload
from ..routers import local_plan_calibration, wizard_preflight
from ..routers import submissions as _sub_mod
from ..routers.accounts import create_accounts_router
from ..routers.local_plan_calibration import create_local_plan_calibration_router
from ..routers.local_runtime import create_local_runtime_router
from ..routers.optimizations._local import execution_budget_view
from .conftest import bypass_auth
from .test_agent_engine import _CODEX_ID, _status
from .test_protected_submissions import _Harness, _payload
from .test_protected_submissions import harness as _harness_fixture
from .test_submissions_router import (
    _billing_engine,
    _FakeJobStore,
    _verified_byok_row,
    make_client,
)

harness = _harness_fixture

_SECRET = "test-internal-secret"
_REAL_ENSURE_API_BUDGET = _sub_mod._ensure_api_budget
_LOCAL_PATHS = ("/local/status", "/auth/local/session", "/local/plan-calibration")
_SUBSCRIPTION_MODELS = {
    "reflection_model": {
        "name": "anthropic/claude-sonnet-4.6",
        "token_source": "subscription",
        "cli_provider": "claude",
    }
}
_SUBSCRIPTION_RUN = {
    "token_source": "subscription",
    "reflection_model_config": _SUBSCRIPTION_MODELS["reflection_model"],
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
        monkeypatch: Pytest fixture used to set the shared secret and CLI paths.

    Returns:
        A ``TestClient`` over in-memory SQLite. Local mode stays off until a
        test turns it on.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    for name in ("codex_bin", "claude_bin", "docker_bin"):
        monkeypatch.setattr(settings, name, "/nonexistent/skynet-test-binary")
    clear_probe_cache()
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


def test_local_account_has_no_password_login(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The local row has an empty hash, so ``/auth/login`` never opens it.

    Args:
        local_client: Client over the account routes.
        monkeypatch: Pytest fixture used to turn on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    local_client.post("/auth/local/session", headers={"X-Internal-Auth": _SECRET})

    login = local_client.post(
        "/auth/login",
        json={"email": "local@skynet.local", "password": ""},
        headers={"X-Internal-Auth": _SECRET},
    )

    assert login.status_code != 200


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


def test_local_status_reports_docker_and_clis(local_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert [cli["id"] for cli in body["clis"]] == ["codex", "claude"]
    assert all(cli["path"] is None for cli in body["clis"])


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


def test_hosted_mode_does_not_check_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments sit behind their own load balancer host rules.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    client = TestClient(_full_app(monkeypatch, local_mode=False))

    assert client.get("/openapi.json", headers={"host": "api-staging.skynetml.com"}).status_code == 200


def _local_submit_client(monkeypatch: pytest.MonkeyPatch, *, local_mode: bool) -> tuple[TestClient, _FakeJobStore]:
    """Build a ``/blackbox/run`` client that runs the real budget step.

    The billing database has no wallet for ``alice``, so the account has a $0
    Stripe balance. The setup check itself is replaced; its behavior is
    covered by ``test_protected_submissions.py``. The payload's code check is
    replaced too.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the stubs.
        local_mode: Whether the deployment runs in local mode.

    Returns:
        The client and its fake store.
    """
    store = _FakeJobStore()
    store.engine = _billing_engine()
    client = make_client(store, monkeypatch=monkeypatch)
    monkeypatch.setattr(_sub_mod.settings, "local_mode", local_mode)
    monkeypatch.setattr(_sub_mod, "_ensure_api_budget", _REAL_ENSURE_API_BUDGET)
    # No CLI is ready unless a test says so, so the host's own CLIs never fill the proposer.
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [])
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
    return client, store


def test_local_subscription_run_creates_an_uncapped_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode a subscription run with a $0 balance is accepted, not refused with 402.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert resp.status_code == 201, resp.text
    with Session(store.engine) as session:
        budget = session.scalars(select(ExecutionBudgetModel)).one()
        wallet = session.get(BillingCustomerModel, "alice")
    assert budget.username == "alice"
    assert budget.uncapped is True
    assert wallet is not None
    assert wallet.balance_cents == 0
    payload = store._jobs[resp.json()["optimization_id"]]["payload"]
    assert payload["token_source"] == "subscription"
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
        WizardPreflightCheck(key="setup", status="failed", message="Traceback: raw internal text"),
        WizardPreflightCheck(key="usage", status="succeeded"),
    ]
    monkeypatch.setattr(
        _sub_mod,
        "run_preflight",
        lambda *args, **kwargs: SimpleNamespace(pending_reason=None, status="failed", checks=checks),
    )

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "submission.validation_failed"
    assert body["params"]["failures"] == [
        {"key": "repo_gate.missing_secret", "params": {"service": "jira", "secret": "JIRA_TOKEN"}},
        {"key": "repo_gate.unenforced_local", "params": {"key": "proposer.network"}},
        {"key": "workflow.validation_failed", "params": {"error": "Traceback: raw internal text"}},
    ]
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

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert resp.status_code == 409, resp.text
    assert resp.json()["params"]["failures"] == [
        {"key": "workflow.validation_failed", "params": {"error": "Auto needs at least 6 scorer runs."}}
    ]
    assert store.created_ids() == []


def test_local_subscription_run_naming_droid_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that names Droid gets 422 with a clear message and creates no job.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    reflection = {**_SUBSCRIPTION_MODELS["reflection_model"], "cli_provider": "droid"}

    resp = client.post(
        "/blackbox/run", json=_run_payload(token_source="subscription", reflection_model_config=reflection)
    )

    assert resp.status_code == 422, resp.text
    assert "Droid is no longer supported" in resp.text
    assert store.created_ids() == []


def test_subscription_run_is_refused_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted deployment refuses the same submission with 422.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=False)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert resp.status_code == 422
    assert resp.json()["code"] == "models.subscription_local_only"
    assert store.created_ids() == []


def test_host_cli_proposer_is_refused_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host-CLI proposer on a managed run is still a local-only run.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=False)

    resp = client.post("/blackbox/run", json=_run_payload(proposer={"host_cli": "codex"}))

    assert resp.status_code == 422
    assert resp.json()["code"] == "models.subscription_local_only"
    assert store.created_ids() == []


def test_droid_is_not_a_host_cli_option(monkeypatch: pytest.MonkeyPatch) -> None:
    """Droid cannot run isolated, so the submit schema refuses it as a host proposer.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, proposer={"host_cli": "droid"}))

    assert resp.status_code == 422, resp.text
    [issue] = [issue for issue in resp.json()["detail"] if issue["loc"][-1] == "host_cli"]
    assert issue["loc"] == ["body", "proposer", "host_cli"]
    assert "Droid is no longer supported" in issue["msg"]
    assert store.created_ids() == []
    schema = client.get("/openapi.json").json()["components"]["schemas"]["BlackboxProposer"]
    assert schema["properties"]["host_cli"]["anyOf"][0]["enum"] == ["codex", "claude"]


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
    enforce_local_mode_sources(payload, "subscription", [])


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
    with Session(store.engine) as session:
        session.add(_verified_byok_row(monkeypatch))
        session.commit()

    resp = client.post(
        "/blackbox/run",
        json=_run_payload(token_source="byok", reflection_model_config={"name": "openrouter/openai/gpt-4o"}),
    )

    assert resp.status_code == 201, resp.text
    overview = store._jobs[store.created_ids()[0]]["overview"]
    assert overview["token_source"] == "byok"
    assert set(overview["token_sources_by_model"].values()) == {"byok"}


def test_local_mode_skips_the_global_spend_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform-wide ceiling never reads the ledger in local mode.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the ceiling.
    """
    monkeypatch.setattr(_sub_mod.settings, "local_mode", True)
    monkeypatch.setattr(_sub_mod.settings, "global_daily_spend_ceiling_cents", 1)

    _sub_mod._enforce_global_daily_spend_ceiling(SimpleNamespace(engine=object()))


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


def test_hosted_execution_check_refuses_a_subscription_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted setup check must not charge a subscription model as managed.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    monkeypatch.setattr(settings, "local_mode", False)

    with pytest.raises(DomainError) as refused:
        _canonical_execution_payload(_execution_request(**_SUBSCRIPTION_RUN), "alice", None)

    assert refused.value.status_code == 422
    assert refused.value.code == "models.subscription_local_only"


def test_hosted_execution_checks_local_mode_before_byok_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the local-only refusal ahead of BYOK admission for a full request."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(wizard_preflight, "enforce_submission_rate", lambda *_: None)
    app = FastAPI()
    app.include_router(wizard_preflight.create_wizard_preflight_router(job_store=object()))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice", "user", ())
    scorer = {**_payload()["scorer"], "model": {"name": "bare-model", "token_source": "byok"}}
    with TestClient(app) as client:
        response = client.post(
            "/wizard/preflight",
            json=_execution_request(**_SUBSCRIPTION_RUN, scorer=scorer).model_dump(mode="json"),
        )
    assert response.status_code == 422
    assert response.json()["detail"] == DomainError("models.subscription_local_only").detail


def test_local_execution_check_keeps_a_subscription_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode accepts the same check and keeps its subscription source.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    payload = _canonical_execution_payload(_execution_request(**_SUBSCRIPTION_RUN), "alice", None)

    assert payload["token_source"] == "subscription"


def test_local_execution_check_refuses_a_managed_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode refuses a managed check, as it refuses the managed run.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    with pytest.raises(DomainError) as refused:
        _canonical_execution_payload(_execution_request(), "alice", None)

    assert refused.value.code == "models.managed_unavailable_local"


# The evaluation check validates the scorer before it runs the gate, so these
# requests carry a valid scorer to reach the gate.
_VALID_SCORER = {"kind": "python", "metric_code": "def score(p):\n    return 1\n"}


@pytest.mark.parametrize(
    "payload",
    [
        {"token_source": "subscription"},
        {"proposer": {"host_cli": "codex"}},
        {"task_model_config": {"name": "anthropic/claude-sonnet-4.6", "token_source": "subscription"}},
        {"execution_runtime": "docker"},
        {"proposer_runtime": "docker"},
    ],
)
def test_hosted_wizard_check_refuses_local_only_work(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> None:
    """The hosted wizard check route refuses subscription work before it claims a budget.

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
    code = "local.not_available" if runtime_fields & payload.keys() else "models.subscription_local_only"
    assert response.json()["detail"] == DomainError(code).detail


def test_local_wizard_check_passes_the_raw_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local mode lets raw subscription and host-CLI inputs through the gate.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)

    enforce_raw_local_mode_sources({"token_source": "subscription", "proposer": {"host_cli": "codex"}})


def _engine_setup(monkeypatch: pytest.MonkeyPatch, store: Any, *, ready: tuple[str, ...], stored: str | None) -> None:
    """Make CLIs look ready and write an old engine row for the caller.

    Args:
        monkeypatch: Pytest fixture used to replace the CLI probe.
        store: Job store whose database receives the row.
        ready: The CLIs the probe reports as ready, in probe order.
        stored: The engine an old ``alice`` row names, or ``None`` for no row.
            The engine ignores these rows.
    """
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status(cli) for cli in ready])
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


@pytest.mark.parametrize(
    ("ready", "stored", "expected"),
    [(("codex", "claude"), None, "codex"), (("claude",), None, "claude"), (("codex", "claude"), "claude", "codex")],
)
def test_local_proposer_follows_the_agent_engine(
    monkeypatch: pytest.MonkeyPatch, ready: tuple[str, ...], stored: str | None, expected: str
) -> None:
    """A local run with no proposer CLI pick runs its proposer on the first ready CLI.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
        ready: The CLIs the probe reports as ready.
        stored: The engine an old row names, if any; it must not apply.
        expected: The proposer CLI the stored run must name.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(monkeypatch, store, ready=ready, stored=stored)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert _stored_proposer(store, resp)["host_cli"] == expected


@pytest.mark.parametrize(("pick", "expected"), [("claude", "claude"), (None, None)])
def test_explicit_proposer_pick_overrides_the_agent_engine(
    monkeypatch: pytest.MonkeyPatch, pick: str | None, expected: str | None
) -> None:
    """A per-run pick, including an explicit sandbox proposer, wins over the engine.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
        pick: The run's explicit ``host_cli``.
        expected: The proposer CLI the stored run must name.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(monkeypatch, store, ready=("codex", "claude"), stored=None)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, proposer={"host_cli": pick}))

    assert _stored_proposer(store, resp)["host_cli"] == expected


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


@pytest.mark.parametrize("key", [None, "unverified", "invalid", "verified"])
def test_local_proposer_ignores_a_stored_openrouter_engine(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    """An old OpenRouter engine row runs the proposer on the first ready CLI, with or without a key.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
        key: The status of the caller's saved OpenRouter key, or ``None`` for no key.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(monkeypatch, store, ready=("codex", "claude"), stored="openrouter")
    _save_openrouter_key(monkeypatch, store, key)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert _stored_proposer(store, resp)["host_cli"] == "codex"


@pytest.mark.parametrize(
    ("ready", "key", "expected"),
    [
        (("codex", "claude"), None, _CODEX_ID),
        (("codex", "claude"), "unverified", _CODEX_ID),
        (("codex", "claude"), "verified", _CODEX_ID),
        ((), None, None),
        ((), "verified", None),
    ],
)
def test_local_agent_turn_with_no_model_ignores_a_stored_openrouter_engine(
    monkeypatch: pytest.MonkeyPatch, ready: tuple[str, ...], key: str | None, expected: str | None
) -> None:
    """An old OpenRouter engine row does not stop the first ready CLI from filling an empty agent pick.

    With no ready CLI the pick stays empty, so the router runs it on a
    verified key or refuses it.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
        ready: The CLIs the probe reports as ready.
        key: The status of the caller's saved OpenRouter key, or ``None`` for no key.
        expected: The filled model, or ``None`` for an unchanged empty pick.
    """
    _client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(monkeypatch, store, ready=ready, stored="openrouter")
    _save_openrouter_key(monkeypatch, store, key)

    assert agent_engine.engine_agent_model(store, "alice", None) == expected


@pytest.mark.parametrize(
    ("ready", "stored", "key", "proposer"),
    [
        ((), "openrouter", "verified", {}),
        ((), "openrouter", None, {}),
        ((), None, None, {}),
        (("codex",), None, None, {"harness": "custom", "run_command": "my-agent --model {model}"}),
    ],
)
def test_local_proposer_stays_in_the_sandbox_without_an_engine_cli(
    monkeypatch: pytest.MonkeyPatch,
    ready: tuple[str, ...],
    stored: str | None,
    key: str | None,
    proposer: dict[str, Any],
) -> None:
    """No ready CLI, also with a saved key, or a custom harness leaves ``host_cli`` unset.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
        ready: The CLIs the probe reports as ready.
        stored: The engine an old row names, if any; it must not apply.
        key: The status of the caller's saved OpenRouter key, or ``None`` for no key.
        proposer: The run's proposer settings.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    _engine_setup(monkeypatch, store, ready=ready, stored=stored)
    _save_openrouter_key(monkeypatch, store, key)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, proposer=proposer))

    assert _stored_proposer(store, resp)["host_cli"] is None


def test_hosted_proposer_ignores_the_agent_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted mode never probes a CLI for a proposer.

    Args:
        monkeypatch: Pytest fixture used to keep local mode off.
    """
    store = _FakeJobStore()
    client = make_client(store, monkeypatch=monkeypatch)
    monkeypatch.setattr(settings, "local_mode", False)

    def _no_probe(_settings: Any) -> list[Any]:
        """Fail the test if hosted mode probes a CLI."""
        raise AssertionError("hosted mode probed a CLI")

    monkeypatch.setattr(agent_engine, "probe_clis", _no_probe)

    resp = client.post("/blackbox/run", json=_run_payload())

    assert _stored_proposer(store, resp)["host_cli"] is None


def test_local_execution_check_fills_the_proposer_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """The setup check fills the same proposer CLI as the run, so its fingerprint matches.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    store = SimpleNamespace(engine=_billing_engine())
    _engine_setup(monkeypatch, store, ready=("claude", "codex"), stored=None)

    payload = _canonical_execution_payload(_execution_request(**_SUBSCRIPTION_RUN), "alice", store)

    assert payload["proposer"]["host_cli"] == "claude"


def test_blackbox_proposer_follows_the_agent_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A black-box request's top-level proposer follows the engine too.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    request = SimpleNamespace(proposer=BlackboxProposer())

    fill_proposer_host_cli(None, "alice", request)

    assert request.proposer.host_cli == "claude"


def test_a_filled_in_proposer_cli_is_not_the_runs_own_proposer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored request marks a filled-in CLI, so a repository's ``[proposer] entry`` still applies (SKY-753).

    Args:
        monkeypatch: Pytest fixture used to set local mode and the probe.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    request = SimpleNamespace(proposer=BlackboxProposer())

    fill_proposer_host_cli(None, "alice", request)
    stored = request.proposer.model_dump(mode="json")
    again = BlackboxProposer.model_validate(stored)

    assert stored["host_cli"] == "claude"
    assert stored[HOST_CLI_AUTO_KEY] is True
    assert again.host_cli == "claude"
    assert again.model_dump(mode="json") == stored
    assert not repo_staging._names_proposer({"proposer": stored})
    assert repo_staging._names_proposer({"proposer": BlackboxProposer(host_cli="claude").model_dump(mode="json")})


@pytest.mark.parametrize("route", ["/wizard/preflight", "/wizard/preflight/stream"])
def test_local_wizard_check_evidence_starts_a_run_on_the_engine_cli(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """The wizard check fills the proposer CLI like the run, so its evidence starts the run.

    Args:
        harness: Real setup, wallet, and job services.
        monkeypatch: Pytest fixture used to set local mode and the probe.
        route: The plain or streamed wizard check route.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    budget = harness.budgets.create(harness.username, 20, idempotency_key="engine")
    payload = {
        **_run_payload(**_SUBSCRIPTION_RUN),
        "execution_budget_id": budget.id,
        "execution_budget_revision": budget.revision,
    }

    response = harness.client.post(
        route,
        json={
            "scope": "execution",
            "workflow": "anything",
            "payload": payload,
            "execution_budget_id": budget.id,
            "execution_budget_revision": budget.revision,
        },
    )
    assert response.status_code == 200, response.text
    frames = [
        json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    checked = frames[-1] if route.endswith("/stream") else response.json()
    assert checked["status"] == "succeeded", checked
    assert harness.calls[0]["payload"]["proposer"]["host_cli"] == "claude"

    submitted = harness.client.post(
        "/blackbox/run",
        json={
            **payload,
            "execution_budget_revision": checked["budget"]["revision"],
            "preflight_id": checked["id"],
            "preflight_fingerprint": checked["fingerprint"],
        },
    )

    assert submitted.status_code == 201, submitted.text
    job = harness.store.get_job(submitted.json()["optimization_id"], include_payload=True)
    assert job["payload"]["proposer"]["host_cli"] == "claude"


def test_local_wizard_check_evidence_survives_a_cli_readiness_change(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A submit that sends the CLI its check resolved keeps that check current.

    The wizard reuses a passed check. If the engine CLI it resolved stops being
    ready before submit, the server must not resolve another CLI and refuse
    the evidence as a budget conflict on every retry.

    Args:
        harness: Real setup, wallet, and job services.
        monkeypatch: Pytest fixture used to set local mode and the probe.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("codex"), _status("claude")])
    budget = harness.budgets.create(harness.username, 20, idempotency_key="engine-change")
    payload = {
        **_run_payload(**_SUBSCRIPTION_RUN),
        "execution_budget_id": budget.id,
        "execution_budget_revision": budget.revision,
    }
    response = harness.client.post(
        "/wizard/preflight",
        json={
            "scope": "execution",
            "workflow": "anything",
            "payload": payload,
            "execution_budget_id": budget.id,
            "execution_budget_revision": budget.revision,
        },
    )
    assert response.status_code == 200, response.text
    checked = response.json()
    assert checked["status"] == "succeeded", checked
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    # The mark keeps the CLI filled in, so a repository's [proposer] entry applies as in the check (SKY-753).
    proposer = {**payload.get("proposer", {}), "host_cli": checked.get("proposer_host_cli"), HOST_CLI_AUTO_KEY: True}

    submitted = harness.client.post(
        "/blackbox/run",
        json={
            **payload,
            "proposer": proposer,
            "execution_budget_revision": checked["budget"]["revision"],
            "preflight_id": checked["id"],
            "preflight_fingerprint": checked["fingerprint"],
        },
    )

    assert submitted.status_code == 201, submitted.text
    job = harness.store.get_job(submitted.json()["optimization_id"], include_payload=True)
    assert job["payload"]["proposer"]["host_cli"] == "codex"
    assert job["payload"]["proposer"][HOST_CLI_AUTO_KEY] is True


def test_a_check_on_a_filled_in_cli_is_not_evidence_for_the_same_cli_picked(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A picked CLI replaces ``[proposer] entry`` and a filled-in one does not, so the check must run again (SKY-753).

    Args:
        harness: Real setup, wallet, and job services.
        monkeypatch: Pytest fixture used to set local mode and the probe.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    budget = harness.budgets.create(harness.username, 20, idempotency_key="picked")
    payload = {
        **_run_payload(**_SUBSCRIPTION_RUN),
        "execution_budget_id": budget.id,
        "execution_budget_revision": budget.revision,
    }
    response = harness.client.post(
        "/wizard/preflight",
        json={
            "scope": "execution",
            "workflow": "anything",
            "payload": payload,
            "execution_budget_id": budget.id,
            "execution_budget_revision": budget.revision,
        },
    )
    assert response.status_code == 200, response.text
    checked = response.json()
    assert checked["status"] == "succeeded", checked

    submitted = harness.client.post(
        "/blackbox/run",
        json={
            **payload,
            "proposer": {**payload.get("proposer", {}), "host_cli": checked["proposer_host_cli"]},
            "execution_budget_revision": checked["budget"]["revision"],
            "preflight_id": checked["id"],
            "preflight_fingerprint": checked["fingerprint"],
        },
    )

    assert submitted.status_code == 409, submitted.text


@pytest.mark.parametrize(
    "named",
    [{"harness": "codex"}, {"run_command": "python propose.py"}, {"install_command": "pip install proposer"}],
    ids=["harness", "run_command", "install_command"],
)
def test_a_check_cli_sent_back_without_its_mark_stays_current_when_the_run_names_its_proposer(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, named: dict[str, str]
) -> None:
    """A named harness or command never uses ``[proposer] entry``, so the mark cannot make the check stale (SKY-753).

    Args:
        harness: Real setup, wallet, and job services.
        monkeypatch: Pytest fixture used to set local mode and the probe.
        named: The proposer field that the request names.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("claude")])
    budget = harness.budgets.create(harness.username, 20, idempotency_key="named")
    payload = {
        **_run_payload(**_SUBSCRIPTION_RUN),
        "proposer": named,
        "execution_budget_id": budget.id,
        "execution_budget_revision": budget.revision,
    }
    response = harness.client.post(
        "/wizard/preflight",
        json={
            "scope": "execution",
            "workflow": "anything",
            "payload": payload,
            "execution_budget_id": budget.id,
            "execution_budget_revision": budget.revision,
        },
    )
    assert response.status_code == 200, response.text
    checked = response.json()
    assert checked["status"] == "succeeded", checked

    submitted = harness.client.post(
        "/blackbox/run",
        json={
            **payload,
            "proposer": {**named, "host_cli": checked["proposer_host_cli"]},
            "execution_budget_revision": checked["budget"]["revision"],
            "preflight_id": checked["id"],
            "preflight_fingerprint": checked["fingerprint"],
        },
    )

    assert submitted.status_code == 201, submitted.text
    job = harness.store.get_job(submitted.json()["optimization_id"], include_payload=True)
    assert job["payload"]["proposer"]["host_cli"] == "claude"


def test_the_openapi_schema_documents_the_filled_in_cli_mark() -> None:
    """A client can learn about ``host_cli_auto`` from openapi.json (SKY-753)."""
    with (
        patch("core.api.app.get_job_store"),
        patch("core.api.app.get_worker"),
    ):
        application = create_app(registry=ServiceRegistry())
    schemas = application.openapi()["components"]["schemas"]
    proposer = schemas.get("BlackboxProposer") or schemas["BlackboxProposer-Input"]
    field = proposer["properties"][HOST_CLI_AUTO_KEY]

    assert field["type"] == "boolean"
    assert "proposer_host_cli" in field["description"]


@pytest.mark.parametrize("route", ["/wizard/preflight", "/wizard/preflight/stream"])
def test_local_wizard_check_without_a_cli_survives_a_new_engine_cli(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """A check that ran with no proposer CLI sends that null back to the submit.

    The routes drop null fields. Without the key, the wizard leaves host_cli
    unset, the submit picks the CLI that became ready after the check, and
    every retry gets a budget conflict.

    Args:
        harness: Real setup, wallet, and job services.
        monkeypatch: Pytest fixture used to set local mode and the probe.
        route: The plain or streamed wizard check route.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [])
    budget = harness.budgets.create(harness.username, 20, idempotency_key="no-cli")
    payload = {
        **_run_payload(**_SUBSCRIPTION_RUN),
        "execution_budget_id": budget.id,
        "execution_budget_revision": budget.revision,
    }

    response = harness.client.post(
        route,
        json={
            "scope": "execution",
            "workflow": "anything",
            "payload": payload,
            "execution_budget_id": budget.id,
            "execution_budget_revision": budget.revision,
        },
    )
    assert response.status_code == 200, response.text
    frames = [
        json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    checked = frames[-1] if route.endswith("/stream") else response.json()
    assert checked["status"] == "succeeded", checked
    assert checked["proposer_host_cli"] is None
    assert "pending_reason" not in checked
    monkeypatch.setattr(agent_engine, "probe_clis", lambda _settings: [_status("codex")])
    proposer = {**payload.get("proposer", {}), "host_cli": checked["proposer_host_cli"]}

    submitted = harness.client.post(
        "/blackbox/run",
        json={
            **payload,
            "proposer": proposer,
            "execution_budget_revision": checked["budget"]["revision"],
            "preflight_id": checked["id"],
            "preflight_fingerprint": checked["fingerprint"],
        },
    )

    assert submitted.status_code == 201, submitted.text
    job = harness.store.get_job(submitted.json()["optimization_id"], include_payload=True)
    assert job["payload"]["proposer"].get("host_cli") is None


def _codex_weekly(used: float | None) -> dict[str, Any]:
    """Build a quota read with a codex weekly window.

    Args:
        used: The weekly used percent, or ``None`` for an unavailable read.

    Returns:
        ``{cli: quota}`` in ``read_cli_quotas`` shape.
    """
    if used is None:
        return {"codex": {"status": "unavailable", "windows": [], "models": []}}
    window = {"window": "7d", "used_percent": used, "resets_at": "2026-12-01T00:00:00+00:00"}
    return {"codex": {"status": "ok", "windows": [window], "models": []}}


_CODEX_SHARE = {"plan_shares": [{"cli": "codex", "limit": "weekly", "percent": 10}]}


def _quotas_read(monkeypatch: pytest.MonkeyPatch, quotas: dict[str, Any], age: float | None = 0.0) -> None:
    """Make the submit read fixed quotas whose good readings are ``age`` seconds old.

    Args:
        monkeypatch: Pytest fixture.
        quotas: ``{cli: quota}`` for the read.
        age: The age of every ``ok`` reading, or ``None`` for no known read time.
    """
    monkeypatch.setattr(_sub_mod, "read_cli_quotas", lambda _settings: quotas)
    monkeypatch.setattr(_sub_mod, "quota_age", lambda _cli, _quota: age)


def test_plan_share_above_the_remainder_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """A share above what the weekly limit has left gets 422 and creates no job.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(94.0))

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **_CODEX_SHARE))

    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "budget.plan_share_above_remainder"
    assert body["params"] == {"cli": "codex", "limit": "weekly", "remaining_percent": 6.0}
    assert store.created_ids() == []
    assert not (tmp_path / plan_share.PLAN_SHARES_FILENAME).exists()


def test_plan_share_is_accepted_when_the_reading_is_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """An unavailable quota read does not refuse the run; the meter starts without a baseline.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(None))

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **_CODEX_SHARE))

    assert resp.status_code == 201, resp.text
    budget_id = store._jobs[resp.json()["optimization_id"]]["payload"]["execution_budget_id"]
    [state] = plan_share.read_run(settings, str(budget_id))["shares"]
    assert state["base_used"] is None


def test_plan_share_on_a_limit_the_plan_does_not_show_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """A readable plan with no such limit gets 422, because the share could never be metered.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(30.0))
    share = {"plan_shares": [{"cli": "codex", "limit": "model:Opus", "percent": 10}]}

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **share))

    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "budget.plan_share_limit_missing"
    assert body["params"] == {"cli": "codex", "limit": "model:Opus"}
    assert store.created_ids() == []
    assert not (tmp_path / plan_share.PLAN_SHARES_FILENAME).exists()


@pytest.mark.parametrize("limit", ["model:", "model:   ", "model:\t"])
def test_plan_share_with_a_blank_model_name_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path, limit: str) -> None:
    """A model limit with an empty or blank name fails validation and reads no quota.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
        limit: The blank model limit.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(30.0))
    share = {"plan_shares": [{"cli": "codex", "limit": limit, "percent": 10}]}

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **share))

    assert resp.status_code == 422, resp.text
    assert store.created_ids() == []


def test_plan_share_ignores_a_reading_older_than_a_minute(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """An old good reading, served because the fresh read failed, neither refuses the run nor sets its baseline.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(94.0), age=120.0)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **_CODEX_SHARE))

    assert resp.status_code == 201, resp.text
    budget_id = store._jobs[resp.json()["optimization_id"]]["payload"]["execution_budget_id"]
    [state] = plan_share.read_run(settings, str(budget_id))["shares"]
    assert state["base_used"] is None


def test_accepted_plan_share_registers_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """An accepted share stores its start reading under the run's budget, and the view shows it.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(30.0))

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **_CODEX_SHARE))

    assert resp.status_code == 201, resp.text
    budget_id = str(store._jobs[resp.json()["optimization_id"]]["payload"]["execution_budget_id"])
    assert plan_share.read_run(settings, budget_id)["shares"][0]["base_used"] == 30.0
    view = execution_budget_view(
        SimpleNamespace(engine=None),
        {"status": "running", "terminal_evidence": {"execution_budget": {"id": budget_id}}},
    )
    assert view["plan_shares"] == [
        {"cli": "codex", "limit": "weekly", "percent": 10.0, "used_percent": 0.0, "stopped": False}
    ]


def test_failed_submit_stores_no_plan_share(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """A submit that fails before its job exists stores no share, so a retry on the same budget uses its own shares.

    Args:
        monkeypatch: Pytest fixture used to set local mode, the quota read and the job quota.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    _quotas_read(monkeypatch, _codex_weekly(30.0))
    real_quota = _sub_mod.enforce_job_quota

    def _full(_store: Any, _username: str) -> None:
        """Refuse the job like a full job quota.

        Args:
            _store: Unused.
            _username: Unused.

        Raises:
            DomainError: Always.
        """
        raise DomainError("quota.jobs_exceeded", status=429)

    monkeypatch.setattr(_sub_mod, "enforce_job_quota", _full)
    headers = {"Idempotency-Key": "plan-share-retry"}

    failed = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **_CODEX_SHARE), headers=headers)

    assert failed.status_code == 429, failed.text
    assert not (tmp_path / plan_share.PLAN_SHARES_FILENAME).exists()
    monkeypatch.setattr(_sub_mod, "enforce_job_quota", real_quota)
    changed = {"plan_shares": [{"cli": "codex", "limit": "weekly", "percent": 5}]}

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, **changed), headers=headers)

    assert resp.status_code == 201, resp.text
    budget_id = str(store._jobs[resp.json()["optimization_id"]]["payload"]["execution_budget_id"])
    assert [state["percent"] for state in plan_share.read_run(settings, budget_id)["shares"]] == [5.0]


def test_run_without_plan_shares_is_unchanged(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """No share means no quota read, no state file and no ``plan_shares`` in the view.

    Args:
        monkeypatch: Pytest fixture used to set local mode and the quota read.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))

    def _no_read(_settings: Any) -> dict[str, Any]:
        """Fail the test when the submit reads quotas.

        Args:
            _settings: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("a run without plan shares must not read quotas")

    monkeypatch.setattr(_sub_mod, "read_cli_quotas", _no_read)

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN, plan_shares=[]))

    assert resp.status_code == 201, resp.text
    with Session(store.engine) as session:
        budget = session.scalars(select(ExecutionBudgetModel)).one()
    assert budget.uncapped is True
    assert not (tmp_path / plan_share.PLAN_SHARES_FILENAME).exists()
    view = execution_budget_view(
        SimpleNamespace(engine=None),
        {"status": "success", "terminal_evidence": {"execution_budget": {"id": budget.id}}},
    )
    assert "plan_shares" not in view


@pytest.fixture
def calibration_client(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[tuple[TestClient, Any, ScriptedPlan]]:
    """Build a client over the plan calibration routes with a fully fake calibrator.

    The calibrator's process list, killer, CLI and quota reader are fakes, so
    no route call here can stop a real process or spend plan usage. The CLI
    session files live in a temporary home folder.

    Args:
        monkeypatch: Pytest fixture used to turn on local mode.
        tmp_path: The calibrator's state directory and fake CLI folder.

    Yields:
        The client, the calibrator's settings and the scripted plan. The plan
        holds every CLI call until a test releases it.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    calibration_settings = settings.model_copy(
        update={
            "local_mode": True,
            "local_state_dir": str(tmp_path / "state"),
            "claude_bin": str(tmp_path / "claude"),
            "codex_bin": str(tmp_path / "codex"),
        }
    )
    (tmp_path / "claude").write_text("#!/bin/sh\n")
    (tmp_path / "claude").chmod(0o755)
    plan = ScriptedPlan()
    plan.release.clear()
    procs = FakeProcesses([ProcessInfo(pid=20, ppid=1, exe=str(tmp_path / "claude"))])
    roots = fake_roots(tmp_path / "home")
    write_claude_session(roots, 20, CLAUDE_CHAT)
    calibrator = fake_calibrator(
        calibration_settings,
        plan=plan,
        procs=procs,
        runs=FakeRuns([{"id": "run-1", "label": "My run"}]),
        sessions=CliSessions(roots, open_files=lambda pid: []),
    )
    app = FastAPI()
    app.include_router(create_local_plan_calibration_router(calibrator=calibrator))
    bypass_auth(app)
    yield TestClient(app), calibration_settings, plan
    calibrator.cancel()
    plan.release.set()
    calibrator.join(5)


def test_calibration_status_shows_the_contract_fields(calibration_client: tuple[TestClient, Any, ScriptedPlan]) -> None:
    """The status lists the state, the rates, the ratios, the models and what quiet mode would stop.

    Args:
        calibration_client: Client over the calibration routes.
    """
    client, _calibration_settings, _plan = calibration_client

    body = client.get("/local/plan-calibration").json()
    session = body["would_stop"][1].pop("session")
    models = body.pop("models")

    assert body == {
        "status": "idle",
        "started_at": None,
        "finished_at": None,
        "rates": [],
        "kind_ratios": {},
        "max_points_per_model": MAX_MODEL_RISE_POINTS,
        "would_stop": [
            {"kind": "skynet_run", "label": "My run", "pid": None, "session": None},
            {"kind": "cli_process", "label": "claude", "pid": 20},
        ],
    }
    assert set(session) == {"title", "message_count", "updated_at", "path"}
    assert session["title"] == "Fix the bug"
    assert models[0] == {"cli": "claude", "model": CLAUDE_MODEL, "default": True}
    assert {entry["model"] for entry in models} == set(CLI_MODELS["claude"])


def test_calibration_session_chat_reads_only_a_listed_stop(
    calibration_client: tuple[TestClient, Any, ScriptedPlan],
) -> None:
    """The chat route returns a listed CLI stop's chat and 404 for any other pid.

    Args:
        calibration_client: Client over the calibration routes.
    """
    client, _calibration_settings, _plan = calibration_client

    chat = client.get("/local/plan-calibration/sessions/20/chat")
    other = client.get("/local/plan-calibration/sessions/21/chat")

    assert chat.status_code == 200
    assert chat.json()["cli"] == "claude"
    assert chat.json()["total"] == 6
    assert [message["role"] for message in chat.json()["messages"]][:2] == ["user", "assistant"]
    assert other.status_code == 404


def test_calibration_session_open_opens_only_a_listed_claude_stop(
    calibration_client: tuple[TestClient, Any, ScriptedPlan], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open route hands a listed Claude stop to the Claude app and 404s any other pid.

    Args:
        calibration_client: Client over the calibration routes.
        monkeypatch: Replaces the URL opener.
    """
    client, _calibration_settings, _plan = calibration_client
    opened: list[str] = []
    monkeypatch.setattr(local_plan_calibration, "open_url", opened.append)

    listed = client.post("/local/plan-calibration/sessions/20/open")
    other = client.post("/local/plan-calibration/sessions/21/open")

    assert listed.status_code == 204
    assert other.status_code == 404
    assert opened == ["claude://resume?session=11111111-2222-3333-4444-555555555555"]


def test_calibration_session_open_answers_502_when_no_app_opens_the_link(
    calibration_client: tuple[TestClient, Any, ScriptedPlan], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Mac with no handler for ``claude://`` gets a clean 502, not a 500.

    Args:
        calibration_client: Client over the calibration routes.
        monkeypatch: Replaces the URL opener.
    """
    client, _calibration_settings, _plan = calibration_client

    def fail(url: str) -> None:
        """Fail the way ``open`` fails with no handler.

        Args:
            url: The link to open.

        Raises:
            subprocess.CalledProcessError: Always.
        """
        raise subprocess.CalledProcessError(1, ["open", url])

    monkeypatch.setattr(local_plan_calibration, "open_url", fail)

    assert client.post("/local/plan-calibration/sessions/20/open").status_code == 502


@pytest.mark.parametrize("body", [{}, {"confirm": False}])
def test_calibration_start_needs_confirm(calibration_client: tuple[TestClient, Any, ScriptedPlan], body: dict) -> None:
    """A start without ``confirm: true`` is refused and starts nothing.

    Args:
        calibration_client: Client over the calibration routes.
        body: A request body without a true confirm.
    """
    client, calibration_settings, _plan = calibration_client

    response = client.post("/local/plan-calibration/start", json=body)

    assert response.status_code == 422
    assert client.get("/local/plan-calibration").json()["status"] == "idle"
    assert not state_path(calibration_settings).exists()


def test_calibration_start_then_busy_then_cancel(calibration_client: tuple[TestClient, Any, ScriptedPlan]) -> None:
    """A confirmed start answers 202, a second start 409, and cancel returns to idle.

    Args:
        calibration_client: Client over the calibration routes.
    """
    client, _calibration_settings, plan = calibration_client

    started = client.post("/local/plan-calibration/start", json={"confirm": True})
    busy = client.post("/local/plan-calibration/start", json={"confirm": True})
    assert plan.called.wait(5)
    cancelled = client.post("/local/plan-calibration/cancel")

    assert started.status_code == 202, started.text
    assert started.json()["status"] == "running"
    assert busy.status_code == 409
    # The bare test app has no DomainError handler, so only the English detail is sent.
    assert busy.json()["detail"] == t_en(IN_PROGRESS_KEY)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "idle"


def test_calibration_start_measures_the_ticked_models(
    calibration_client: tuple[TestClient, Any, ScriptedPlan], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start hands each ticked ``(cli, model)`` to the calibrator.

    Args:
        calibration_client: Client over the calibration routes.
        monkeypatch: Replaces the calibrator's start.
    """
    client, _calibration_settings, _plan = calibration_client
    seen: list[list[tuple[str, str]]] = []

    def start(_self: PlanCalibrator, models: Sequence[tuple[str, str]] = ()) -> None:
        """Record the models a start gets, and start nothing.

        Args:
            _self: The calibrator.
            models: The ticked ``(cli, model)`` pairs.
        """
        seen.append(list(models))

    monkeypatch.setattr(PlanCalibrator, "start", start)

    response = client.post(
        "/local/plan-calibration/start",
        json={"confirm": True, "models": [{"cli": "claude", "model": "anthropic/claude-opus-4.6"}]},
    )
    bare = client.post("/local/plan-calibration/start", json={"confirm": True})

    assert response.status_code == 202, response.text
    assert bare.status_code == 202, bare.text
    assert seen == [[("claude", "anthropic/claude-opus-4.6")], []]


@pytest.mark.parametrize(
    "models",
    [
        [{"cli": "claude", "model": "anthropic/no-such-model"}],
        [{"cli": "claude", "model": "openai/gpt-6-sol"}],
        [{"cli": "gemini", "model": "anthropic/claude-opus-4.6"}],
        [{"cli": "claude"}],
    ],
)
def test_calibration_start_refuses_an_unknown_model(
    calibration_client: tuple[TestClient, Any, ScriptedPlan], models: list[dict[str, str]]
) -> None:
    """A model that is not in its CLI's catalog gets 422 and starts nothing.

    Args:
        calibration_client: Client over the calibration routes.
        models: A ``models`` list with one unknown entry.
    """
    client, calibration_settings, plan = calibration_client

    response = client.post("/local/plan-calibration/start", json={"confirm": True, "models": models})

    path = state_path(calibration_settings)
    assert response.status_code == 422
    assert path is not None
    assert not path.exists()
    assert not plan.called.is_set()


def test_calibration_has_no_schedule_route(calibration_client: tuple[TestClient, Any, ScriptedPlan]) -> None:
    """Calibration runs only when the user starts it, so the schedule route is gone.

    Args:
        calibration_client: Client over the calibration routes.
    """
    client, _calibration_settings, _plan = calibration_client

    response = client.put("/local/plan-calibration/schedule", json={"schedule": None})

    assert response.status_code in (404, 405)


def test_calibration_routes_are_404_outside_local_mode(
    calibration_client: tuple[TestClient, Any, ScriptedPlan], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted deployments answer 404 on every calibration route.

    Args:
        calibration_client: Client over the calibration routes.
        monkeypatch: Pytest fixture used to turn local mode off.
    """
    client, _calibration_settings, plan = calibration_client
    monkeypatch.setattr(settings, "local_mode", False)
    opened: list[str] = []
    monkeypatch.setattr(local_plan_calibration, "open_url", opened.append)

    assert client.get("/local/plan-calibration").status_code == 404
    assert client.post("/local/plan-calibration/start", json={"confirm": True}).status_code == 404
    assert client.post("/local/plan-calibration/cancel").status_code == 404
    assert client.get("/local/plan-calibration/sessions/20/chat").status_code == 404
    assert client.post("/local/plan-calibration/sessions/20/open").status_code == 404
    assert opened == []
    assert not plan.called.is_set()


def test_submit_is_refused_while_a_plan_calibration_runs(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """A run submitted during a calibration gets 409 and creates no job.

    Args:
        monkeypatch: Pytest fixture used to set local mode.
        tmp_path: The local state directory.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    write_state(state_path(settings), {"status": "running"})

    resp = client.post("/blackbox/run", json=_run_payload(**_SUBSCRIPTION_RUN))

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == IN_PROGRESS_KEY
    assert store.created_ids() == []
