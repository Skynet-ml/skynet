"""Tests for the hosted remote MCP server and its tools (SKY-229).

The app mounts the real stateless Streamable HTTP server over in-memory
SQLite. Grants and tokens are written to the database directly; the OAuth
flow that issues them is covered in ``test_mcp_oauth.py``. The service-layer
functions are replaced in the ``remote_mcp`` namespace, so each test checks
what a tool hands to the service layer.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ... import i18n
from ...config import Settings, settings
from ...connectors.saved_secrets import SavedSecretStore
from ...models import BlackboxRunRequest
from ...models.optimizations import JobCancelResponse
from ...storage.models import Base, McpGrantModel, McpTokenModel, UserModel
from .. import remote_mcp, remote_mcp_repo
from ..auth import hash_api_token
from ..errors import DomainError
from ..model_billing import enforce_local_mode_sources, normalize_model_token_sources, request_model_configs
from ..remote_mcp import mount_remote_mcp
from ..remote_mcp_repo import register_repo_tools
from ..routers import _helpers as routers_helpers
from ..sharing_access import ShareRole
from .test_connectors_router import vault_key  # noqa: F401 - fixture re-export
from .test_submissions_router import unified_payload

RESOURCE = "https://mcp.example.test/mcp"
MCP_URL = RESOURCE
USER = "alice@example.test"
READ_TOKEN = "skym_at_read-only-token"
WRITE_TOKEN = "skym_at_read-write-token"


class _Store:
    """Minimal store exposing the engine and the MAU admission hook."""

    def __init__(self, engine: Any) -> None:
        """Hold the engine the token checks open sessions on.

        Args:
            engine: SQLAlchemy engine with the schema created.
        """
        self.engine = engine

    def admit_monthly_active_user(self, username: str, month_start: Any, cap: int) -> bool:
        """Admit every identity; the MAU cap is not under test here.

        Args:
            username: Identity to admit.
            month_start: First day of the month.
            cap: Configured cap.

        Returns:
            Always True.
        """
        return True


def _seed_token(engine: Any, token: str, scopes: str, grant_id: str) -> None:
    """Write a live grant and its access token.

    Args:
        engine: SQLAlchemy engine.
        token: Plaintext access token.
        scopes: Space-separated granted scopes.
        grant_id: Grant ID.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            McpGrantModel(
                id=grant_id,
                username=USER,
                client_id="mcpc_test",
                client_name="Test agent",
                scopes=scopes,
                resource=RESOURCE,
                created_at=now,
                absolute_expires_at=now + timedelta(days=1),
            )
        )
        session.add(
            McpTokenModel(
                token_hash=hash_api_token(token),
                grant_id=grant_id,
                kind="access",
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        session.commit()


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Build an app with the remote MCP server over in-memory SQLite.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        A ``(client, store, calls)`` tuple; ``calls`` records service-layer calls.
    """
    monkeypatch.setattr(settings, "mcp_resource_url", RESOURCE)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserModel(email=USER, name="Alice Example", password_hash="x"))
        session.commit()
    _seed_token(engine, READ_TOKEN, "runs:read", "mg_read")
    _seed_token(engine, WRITE_TOKEN, "runs:read runs:write", "mg_write")
    store = _Store(engine)
    calls: dict[str, Any] = {}
    worker = object()
    app = FastAPI()

    @app.get("/mcp")
    def api_mcp() -> dict[str, str]:
        """Stand in for the internal API ``/mcp`` route."""
        return {"served_by": "api"}

    mount_remote_mcp(app, job_store=store, get_worker=lambda: worker)
    calls["worker"] = worker
    with TestClient(app) as client:
        yield client, store, calls


def _rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any],
    token: str | None = WRITE_TOKEN,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    """Send one JSON-RPC request to the MCP endpoint.

    Args:
        client: Test client.
        method: JSON-RPC method.
        params: JSON-RPC params.
        token: Bearer token, or ``None`` for no header.
        extra_headers: More request headers, if any.

    Returns:
        The HTTP response.
    """
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    headers.update(extra_headers or {})
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(MCP_URL, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def _call(
    client: TestClient,
    tool: str,
    arguments: dict[str, Any],
    token: str = WRITE_TOKEN,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Call a tool and return its JSON-RPC result.

    Args:
        client: Test client.
        tool: Tool name.
        arguments: Tool arguments.
        token: Bearer token.
        extra_headers: More request headers, if any.

    Returns:
        The ``result`` member.
    """
    resp = _rpc(client, "tools/call", {"name": tool, "arguments": arguments}, token, extra_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    """Return the structured payload of a successful tool result."""
    assert not result.get("isError"), result
    return result["structuredContent"]


def _error_text(result: dict[str, Any]) -> str:
    """Return the text of a failed tool result."""
    assert result.get("isError") is True, result
    return result["content"][0]["text"]


def test_missing_token_gets_the_rfc9728_challenge(harness: Any) -> None:
    """Point a client without a token at the protected resource metadata."""
    client, _store, _calls = harness
    resp = _rpc(client, "tools/list", {}, token=None)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == (
        'Bearer resource_metadata="https://mcp.example.test/.well-known/oauth-protected-resource/mcp"'
    )


def test_unknown_token_gets_invalid_token(harness: Any) -> None:
    """Refuse a token that the server did not issue."""
    client, _store, _calls = harness
    resp = _rpc(client, "tools/list", {}, token="skym_at_forged")
    assert resp.status_code == 401
    assert 'error="invalid_token"' in resp.headers["www-authenticate"]
    assert resp.json() == {"error": "invalid_token"}


def test_token_for_another_resource_is_refused(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a token whose audience is another resource URL on this host."""
    client, _store, _calls = harness
    monkeypatch.setattr(settings, "mcp_resource_url", "https://mcp.example.test/other")
    resp = client.post(
        "https://mcp.example.test/other",
        headers={"Authorization": f"Bearer {WRITE_TOKEN}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert resp.status_code == 401


def test_other_hosts_reach_the_api(harness: Any) -> None:
    """Leave ``/mcp`` on the API host to the API."""
    client, _store, _calls = harness
    resp = client.get("https://api.example.test/mcp")
    assert resp.json() == {"served_by": "api"}


def test_unconfigured_server_serves_nothing(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Send every request to the API when no resource URL is configured."""
    client, _store, _calls = harness
    monkeypatch.setattr(settings, "mcp_resource_url", "")
    assert client.get(MCP_URL).json() == {"served_by": "api"}


def test_tools_list_names_the_run_tools(harness: Any) -> None:
    """List the run tools and the two secret tools, and no money tools."""
    client, _store, _calls = harness
    resp = _rpc(client, "tools/list", {})
    assert resp.status_code == 200, resp.text
    names = {tool["name"] for tool in resp.json()["result"]["tools"]}
    assert names == {
        "check_run",
        "start_run",
        "get_run",
        "get_run_progress",
        "list_runs",
        "stop_run",
        "list_secrets",
        "request_secret",
    }


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("start_run", {"spec": unified_payload(), "max_cost_cents": 500}),
        ("stop_run", {"optimization_id": "opt-1"}),
    ],
)
def test_read_scope_cannot_start_or_stop(
    harness: Any, monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]
) -> None:
    """Refuse write tools to a ``runs:read`` token before any service call."""
    client, _store, _calls = harness

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        """Fail the test if a write reaches the service layer."""
        raise AssertionError("service layer called")

    monkeypatch.setattr(remote_mcp, "cancel_optimization", forbidden)
    text = _error_text(_call(client, tool, arguments, token=READ_TOKEN))
    assert "insufficient_scope" in text
    assert "runs:write" in text


@pytest.mark.parametrize(
    ("tool", "arguments", "token"),
    [
        ("start_run", {"spec": unified_payload(), "max_cost_cents": 500}, WRITE_TOKEN),
        ("check_run", {"spec": unified_payload()}, READ_TOKEN),
    ],
)
def test_run_tools_refuse_dspy_program_runs(harness: Any, tool: str, arguments: dict[str, Any], token: str) -> None:
    """Refuse a DSPy program run with a 410 that says runs optimize repositories (SKY-316)."""
    client, _store, _calls = harness
    error = json.loads(_error_text(_call(client, tool, arguments, token=token)))
    assert error["code"] == "optimization.dspy_run_retired"
    assert error["status"] == 410
    assert "repositories" in error["detail"]


def _spec(fields: dict[str, Any]) -> BlackboxRunRequest:
    """Validate a new repository run request.

    Args:
        fields: Request fields without a target.

    Returns:
        The validated request.
    """
    return BlackboxRunRequest.model_validate(
        {"target": {"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}}, **fields}
    )


def test_declared_extra_reflection_model_normalizes_with_its_source() -> None:
    """A scorer naming an extra reflection model uses that role's source."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {"name": "openai/gpt-4o-mini", "token_source": "managed"},
            "extra_reflection_model_configs": [
                {"name": "anthropic/claude-x", "token_source": "byok", "byok_provider": "anthropic"}
            ],
            "scorer": {"kind": "python", "metric_code": "from openascent import llm\nllm(model='anthropic/claude-x')"},
        }
    )
    _, sources = normalize_model_token_sources(spec)
    assert sources["anthropic/claude-x"] == "byok"
    assert spec.scorer.model == spec.extra_reflection_model_settings[0]


def test_repo_submission_rejects_conflicting_stored_scorer_model() -> None:
    """Reject a legacy repository scorer model that conflicts with its code."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {"name": "openai/reflection"},
            "scorer": {
                "kind": "python",
                "model": {"name": "anthropic/old"},
                "metric_code": "llm(model='anthropic/new')",
            },
        }
    )
    with pytest.raises(DomainError) as exc:
        request_model_configs(spec)
    assert exc.value.code == "contract.metric_model_conflict"


@pytest.mark.parametrize(
    ("code", "expected"),
    [("llm(model='anthropic/judge')", "anthropic/judge"), ("llm('x')", "openai/reflection")],
)
def test_blackbox_submission_derives_scorer_model(code: str, expected: str) -> None:
    """Resolve an unconfigured scorer before billing."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {"name": "openai/reflection"},
            "scorer": {"kind": "python", "metric_code": code},
        }
    )
    assert request_model_configs(spec)[-1].name == expected
    assert spec.scorer.model is not None
    assert spec.scorer.model.name == expected


@pytest.mark.parametrize(
    ("name", "provider"),
    [("openai/reflection", "openrouter"), ("openai/judge", "openrouter")],
)
def test_blackbox_submission_uses_byok_role_connection(name: str, provider: str) -> None:
    """Derive the scorer connection from the matching or compatible role."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {
                "name": "openai/reflection",
                "token_source": "byok",
                "byok_provider": "openrouter",
            },
            "scorer": {"kind": "python", "metric_code": f"llm(model='{name}')"},
        }
    )
    request_model_configs(spec)
    assert spec.scorer.model is not None
    assert spec.scorer.model.byok_provider == provider


def test_blackbox_submission_rejects_unsafe_scorer_without_stored_model() -> None:
    """Reject ambiguous scorer declarations before billing."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {"name": "openai/reflection"},
            "scorer": {"kind": "python", "metric_code": "llm(model=x)"},
        }
    )
    with pytest.raises(DomainError) as exc:
        request_model_configs(spec)
    assert exc.value.code == "contract.metric_model_declaration"


def test_blackbox_submission_rejects_mixed_model_declarations() -> None:
    """Report ambiguous model use as a declaration error."""
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": {"name": "openai/reflection"},
            "scorer": {"kind": "python", "metric_code": "llm('x'); llm('y', model='anthropic/judge')"},
        }
    )
    with pytest.raises(DomainError) as exc:
        request_model_configs(spec)
    assert exc.value.code == "contract.metric_model_declaration"


def test_unmatched_metric_model_is_managed_in_subscription_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject a managed scorer model in local mode rather than assigning it a CLI plan."""
    monkeypatch.setattr(settings, "local_mode", True)
    spec = _spec(
        {
            "objective": "optimize",
            "token_source": "subscription",
            "reflection_model_config": {
                "name": "subscription/codex/model",
                "token_source": "subscription",
                "cli_provider": "codex",
            },
            "scorer": {"kind": "python", "metric_code": "from openascent import llm\nllm(model='openai/judge')"},
        }
    )
    configs, _ = normalize_model_token_sources(spec)
    assert spec.scorer.model.token_source == "managed"
    assert spec.scorer.model.cli_provider is None
    with pytest.raises(DomainError) as exc:
        enforce_local_mode_sources(spec, "subscription", configs)
    assert exc.value.code == "models.managed_unavailable_local"


def test_get_run_is_owner_scoped(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Load the run through the owner check and return its budget."""
    client, _store, calls = harness

    def load(job_store: Any, optimization_id: str, user: Any) -> dict[str, Any]:
        """Record the owner check."""
        calls["load"] = (optimization_id, user.username)
        return {"optimization_id": optimization_id, "payload": {"username": USER}, "result": {"best": 1}}

    monkeypatch.setattr(remote_mcp, "load_job_for_user", load)
    monkeypatch.setattr(
        remote_mcp,
        "build_summary",
        lambda job: SimpleNamespace(status="success", model_dump=lambda mode: {"status": "success"}),
    )
    monkeypatch.setattr(remote_mcp, "execution_budget_view", lambda store, job: {"limit_cents": 500})
    body = _payload(_call(client, "get_run", {"optimization_id": "opt-1"}, token=READ_TOKEN))
    assert calls["load"] == ("opt-1", USER)
    assert body["terminal"] is True
    assert body["result"] == {"best": 1}
    assert body["execution_budget"] == {"limit_cents": 500}


def test_get_run_returns_the_run_record_as_stored(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The record of a contract run reaches the caller with every field unchanged (SKY-694, SKY-764)."""
    client, _store, _calls = harness
    record = {
        "record_version": 1,
        "base_commit": "c" * 40,
        "change_sha256": "4" * 64,
        "baseline_score": 0.1 + 0.2,
        "final_score": 0.9,
        "contract_sha256": "1" * 64,
        "metric_sha256": "2" * 64,
        "metric_source": "repository",
        "cases_sha256": None,
        "cases_source": None,
        "seed": 7,
        "split": None,
        "image": "registry.example/sandbox@sha256:" + "a" * 64,
        "target_reached": True,
        "contract_met": True,
    }
    stored = {"best_score": 0.9, "details": {"outcome": {"target": 0.8, "target_reached": True}, "record": record}}
    job = {"optimization_id": "opt-1", "payload": {"username": USER}, "result": stored}
    monkeypatch.setattr(remote_mcp, "load_job_for_user", lambda store, oid, user: job)
    monkeypatch.setattr(
        remote_mcp,
        "build_summary",
        lambda job: SimpleNamespace(status="success", model_dump=lambda mode: {"status": "success"}),
    )
    monkeypatch.setattr(remote_mcp, "execution_budget_view", lambda store, job: None)

    body = _payload(_call(client, "get_run", {"optimization_id": "opt-1"}, token=READ_TOKEN))

    assert body["result"] == stored


def test_list_runs_lists_only_the_callers_runs(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Filter the list by the token's account and clamp the page size."""
    client, store, calls = harness
    store.count_jobs = lambda **kwargs: calls.setdefault("count", kwargs) and 1
    store.list_jobs = lambda **kwargs: calls.setdefault("list", kwargs) and [{"optimization_id": "opt-1"}]
    monkeypatch.setattr(
        remote_mcp, "build_summary", lambda job: SimpleNamespace(model_dump=lambda mode: {"id": job["optimization_id"]})
    )
    body = _payload(_call(client, "list_runs", {"limit": 5, "status": "running"}, token=READ_TOKEN))
    assert calls["count"]["username"] == USER
    assert calls["list"] == {"status": "running", "username": USER, "limit": 5, "offset": 0}
    assert body["runs"] == [{"id": "opt-1", "stop_reason": None}]
    assert "Unknown status" in _error_text(_call(client, "list_runs", {"status": "bogus"}, token=READ_TOKEN))


def test_stored_stop_reason_is_english_unless_accept_language_asks(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Render the Hebrew-base cancel reason in English, or in the asked locale."""
    client, store, _calls = harness
    hebrew = i18n.term("cancellationReason")
    job = {"optimization_id": "opt-1", "payload": {"username": USER}}
    monkeypatch.setattr(remote_mcp, "load_job_for_user", lambda store, oid, user: job)
    monkeypatch.setattr(remote_mcp, "execution_budget_view", lambda store, job: None)
    monkeypatch.setattr(
        remote_mcp,
        "build_summary",
        lambda job: SimpleNamespace(model_dump=lambda mode: {"status": "cancelled", "message": hebrew}),
    )
    store.count_jobs = lambda **kwargs: 1
    store.list_jobs = lambda **kwargs: [job]

    run = _payload(_call(client, "get_run", {"optimization_id": "opt-1"}, token=READ_TOKEN))["run"]
    assert run["message"] == "Cancelled by the user"
    listed = _payload(_call(client, "list_runs", {}, token=READ_TOKEN))["runs"][0]
    assert listed["message"] == "Cancelled by the user"
    asked = _call(client, "get_run", {"optimization_id": "opt-1"}, READ_TOKEN, {"Accept-Language": "he"})
    assert _payload(asked)["run"]["message"] == hebrew


def test_get_run_returns_the_stop_reason(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Return why a stopped run stopped, so the agent can tell a spent budget apart."""
    client, _store, _calls = harness
    job = {
        "optimization_id": "opt-1",
        "status": "stopped",
        "stop_reason": "budget_reached",
        "created_at": "2026-11-01T00:00:00+00:00",
        "payload": {"username": USER},
    }
    monkeypatch.setattr(remote_mcp, "load_job_for_user", lambda store, oid, user: job)
    monkeypatch.setattr(remote_mcp, "execution_budget_view", lambda store, job: None)
    run = _payload(_call(client, "get_run", {"optimization_id": "opt-1"}, token=READ_TOKEN))["run"]
    assert run["status"] == "stopped"
    assert run["stop_reason"] == "budget_reached"


def test_stop_run_cancels_through_the_service_layer(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel like the Stop button, with the background worker."""
    client, _store, calls = harness

    def cancel(job_store: Any, optimization_id: str, user: Any, worker: Any) -> JobCancelResponse:
        """Record the cancellation."""
        calls["cancel"] = (optimization_id, user.username, worker)
        return JobCancelResponse(optimization_id=optimization_id, status="cancelled")

    monkeypatch.setattr(remote_mcp, "cancel_optimization", cancel)
    monkeypatch.setattr(remote_mcp, "load_job_for_user", lambda store, oid, user: {"payload": {"username": USER}})
    body = _payload(_call(client, "stop_run", {"optimization_id": "opt-1"}))
    assert body == {"optimization_id": "opt-1", "status": "cancelled"}
    assert calls["cancel"] == ("opt-1", USER, calls["worker"])


def _other_users_run(store: Any, monkeypatch: pytest.MonkeyPatch, calls: dict[str, Any]) -> None:
    """Serve one run owned by another account and record any cancellation.

    Args:
        store: Harness store; gets a ``get_job`` that serves the run.
        monkeypatch: Pytest monkeypatch fixture.
        calls: Harness call log.
    """
    job = {"optimization_id": "opt-bob", "payload": {"username": "bob@example.test"}, "status": "running"}

    def get_job(optimization_id: str) -> dict[str, Any]:
        """Return the run, or raise for an unknown ID."""
        if optimization_id != "opt-bob":
            raise KeyError(optimization_id)
        return dict(job)

    store.get_job = get_job
    monkeypatch.setattr(remote_mcp, "cancel_optimization", lambda *args: calls.setdefault("cancel", args))


def test_admin_allowlist_gives_no_access_to_other_runs(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse another account's run even when the token's account is on the admin allowlist."""
    client, store, calls = harness
    _other_users_run(store, monkeypatch, calls)
    monkeypatch.setattr(settings, "admin_usernames", USER)
    for tool in ("get_run", "stop_run"):
        error = json.loads(_error_text(_call(client, tool, {"optimization_id": "opt-bob"})))
        assert error["code"] == "optimization.not_found"
        assert error["status"] == 404
    assert "cancel" not in calls


def test_viewer_grant_can_read_but_not_stop(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a viewer grant read a shared run, and refuse it the Stop action."""
    client, store, calls = harness
    _other_users_run(store, monkeypatch, calls)
    for module in (remote_mcp, routers_helpers):
        monkeypatch.setattr(module, "_grant_role", lambda job_store, optimization_id, username: ShareRole.viewer)
    monkeypatch.setattr(
        remote_mcp,
        "build_summary",
        lambda job: SimpleNamespace(status="running", model_dump=lambda mode: {"status": "running"}),
    )
    monkeypatch.setattr(remote_mcp, "execution_budget_view", lambda store, job: {})
    body = _payload(_call(client, "get_run", {"optimization_id": "opt-bob"}))
    assert body["run"] == {"status": "running", "stop_reason": None}
    error = json.loads(_error_text(_call(client, "stop_run", {"optimization_id": "opt-bob"})))
    assert error["code"] == "optimization.insufficient_role"
    assert "cancel" not in calls


def _progress_store(store: Any, monkeypatch: pytest.MonkeyPatch, events: int, candidates: int) -> None:
    """Serve one of the caller's runs with ``events`` progress events and ``candidates`` candidates.

    Args:
        store: Harness store; gets the progress and candidate reads.
        monkeypatch: Pytest monkeypatch fixture.
        events: Number of stored progress events.
        candidates: Number of stored candidates.
    """
    job = {
        "optimization_id": "opt-1",
        "status": "running",
        "payload": {"username": USER},
        "latest_metrics": {"best_score": 0.75},
    }
    monkeypatch.setattr(remote_mcp, "load_job_for_user", lambda store, oid, user: job)
    rows = [{"event": "iteration", "index": index} for index in range(events)]
    store.get_progress_count = lambda optimization_id: len(rows)
    store.get_progress_events = lambda optimization_id, since=0: rows[since:]
    store.list_run_candidates = lambda optimization_id, limit, offset: [{}] * max(0, min(limit, candidates - offset))


def test_get_run_progress_returns_the_new_events_and_the_best_score(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return the events after since, the next cursor, the best score and every candidate (SKY-600)."""
    client, store, _calls = harness
    _progress_store(store, monkeypatch, events=5, candidates=1203)
    monkeypatch.setattr(settings, "progress_events_per_job_cap", 100)
    body = _payload(_call(client, "get_run_progress", {"optimization_id": "opt-1", "since": 3}, token=READ_TOKEN))
    assert body["progress_offset"] == 3
    assert [event["index"] for event in body["progress_events"]] == [3, 4]
    assert body["next_since"] == 5
    assert body["best_score"] == 0.75
    assert body["candidate_count"] == 1203
    assert (body["status"], body["terminal"]) == ("running", False)
    first = _payload(_call(client, "get_run_progress", {"optimization_id": "opt-1"}, token=READ_TOKEN))
    assert (first["progress_offset"], len(first["progress_events"])) == (0, 5)


@pytest.mark.parametrize(("since", "cap"), [(9, 100), (3, 5)])
def test_get_run_progress_resends_the_stream_after_a_reset(
    harness: Any, monkeypatch: pytest.MonkeyPatch, since: int, cap: int
) -> None:
    """Send the whole stream for a cursor past the end, or once the retention cap evicts events."""
    client, store, _calls = harness
    _progress_store(store, monkeypatch, events=5, candidates=0)
    monkeypatch.setattr(settings, "progress_events_per_job_cap", cap)
    arguments = {"optimization_id": "opt-1", "since": since}
    body = _payload(_call(client, "get_run_progress", arguments, token=READ_TOKEN))
    assert (body["progress_offset"], len(body["progress_events"]), body["next_since"]) == (0, 5, 5)
    assert body["candidate_count"] == 0


def test_get_run_progress_counts_events_that_arrive_during_the_read(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Set next_since after the events it returns, so a new event is not sent twice (SKY-600)."""
    client, store, _calls = harness
    _progress_store(store, monkeypatch, events=7, candidates=0)
    store.get_progress_count = lambda optimization_id: 5
    monkeypatch.setattr(settings, "progress_events_per_job_cap", 100)
    body = _payload(_call(client, "get_run_progress", {"optimization_id": "opt-1", "since": 3}, token=READ_TOKEN))
    assert [event["index"] for event in body["progress_events"]] == [3, 4, 5, 6]
    assert body["next_since"] == 7


def test_get_run_progress_refuses_another_accounts_run(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer not_found for a run the account neither owns nor was granted."""
    client, store, calls = harness
    _other_users_run(store, monkeypatch, calls)
    store.get_progress_count = lambda optimization_id: calls.setdefault("read", optimization_id) and 0
    error = json.loads(_error_text(_call(client, "get_run_progress", {"optimization_id": "opt-bob"})))
    assert (error["code"], error["status"]) == ("optimization.not_found", 404)
    assert "read" not in calls


LOCAL_URL = "http://127.0.0.1:8123/remote-mcp"


def test_local_mode_serves_the_mcp_on_the_app_port(tmp_path: Any) -> None:
    """Set the local MCP URL from the API host and port when none is configured."""
    local = Settings(
        _env_file=None,
        local_mode=True,
        local_state_dir=str(tmp_path),
        api_host="127.0.0.1",
        port=8123,
        mcp_resource_url="",
    )
    assert local.mcp_resource_url == LOCAL_URL
    explicit = Settings(
        _env_file=None,
        local_mode=True,
        local_state_dir=str(tmp_path),
        api_host="127.0.0.1",
        port=8123,
        mcp_resource_url="http://127.0.0.1:8123/other",
    )
    assert explicit.mcp_resource_url == "http://127.0.0.1:8123/other"


_SENTINEL = "test-SENTINEL-mcp-41d2"


def test_no_tool_takes_a_secret_value(harness: Any) -> None:
    """No tool has an input that could carry a secret value (SKY-641)."""
    client, _store, _calls = harness
    tools = _rpc(client, "tools/list", {}).json()["result"]["tools"]
    inputs = {tool["name"]: set(tool["inputSchema"].get("properties", {})) for tool in tools}
    assert inputs["list_secrets"] == set()
    assert inputs["request_secret"] == {"name"}
    assert all("value" not in names and "secret" not in names for names in inputs.values())


@pytest.mark.usefixtures("vault_key")
def test_list_secrets_returns_names_only(harness: Any) -> None:
    """List the caller's secret names; never a value, never another account's secret."""
    client, store, _calls = harness
    secrets = SavedSecretStore(store.engine)
    secrets.save(USER, "MAPS_KEY", _SENTINEL)
    secrets.save("bob@example.test", "BOB_KEY", "bob-value")
    result = _call(client, "list_secrets", {}, token=READ_TOKEN)
    assert [item["name"] for item in _payload(result)["secrets"]] == ["MAPS_KEY"]
    assert set(_payload(result)["secrets"][0]) == {"name", "updated_at"}
    assert _SENTINEL not in json.dumps(result)


@pytest.mark.usefixtures("vault_key")
def test_request_secret_links_to_the_prefilled_settings_page(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Return the settings link with the name filled in, and whether it is saved."""
    client, store, _calls = harness
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.test/")
    assert _payload(_call(client, "request_secret", {"name": "MAPS_KEY"}, token=READ_TOKEN)) == {
        "name": "MAPS_KEY",
        "url": "https://app.example.test/?settings=secrets&secret=MAPS_KEY",
        "already_saved": False,
    }
    SavedSecretStore(store.engine).save(USER, "MAPS_KEY", _SENTINEL)
    result = _call(client, "request_secret", {"name": "MAPS_KEY"}, token=READ_TOKEN)
    assert _payload(result)["already_saved"] is True
    assert _SENTINEL not in json.dumps(result)


@pytest.mark.parametrize("name", ["maps-key", "1KEY", "A&secret=x", ""])
def test_request_secret_refuses_a_bad_name(harness: Any, name: str) -> None:
    """Refuse a name that is not an environment variable name."""
    client, _store, _calls = harness
    result = _call(client, "request_secret", {"name": name}, token=READ_TOKEN)
    assert result.get("isError") is True


def test_mcp_provider_routing_is_validated_and_lists_the_sorts() -> None:
    """Refuse a bad routing object with the valid sort values, and a key that names no model (SKY-961)."""
    names = ["openai/gpt-4o-mini", "anthropic/claude-x"]
    parsed = remote_mcp_repo.parse_provider_routing(
        {"openai/gpt-4o-mini": {"only": ["azure"], "allow_fallbacks": True, "sort": "price"}}, names
    )
    assert parsed == {"openai/gpt-4o-mini": {"only": ["azure"], "sort": "price"}}
    with pytest.raises(remote_mcp_repo.ToolError, match="sort is one of: price, throughput, latency"):
        remote_mcp_repo.parse_provider_routing({"openai/gpt-4o-mini": {"sort": "cheapest"}}, names)
    with pytest.raises(remote_mcp_repo.ToolError, match="not valid"):
        remote_mcp_repo.parse_provider_routing({"openai/gpt-4o-mini": {"zdr": True}}, names)
    with pytest.raises(remote_mcp_repo.ToolError, match="not a model of this step"):
        remote_mcp_repo.parse_provider_routing({"other/model": {"only": ["x"]}}, names)


def test_mcp_provider_routing_reaches_the_request() -> None:
    """Carry a draft model's routing into its run config, where the gateway route sends it."""
    models = {"provider_routing": {"openai/gpt-4o-mini": {"only": ["azure"]}}}
    config = remote_mcp_repo._model_config(("openai/gpt-4o-mini", "managed", None), models)
    assert config == {"name": "openai/gpt-4o-mini", "token_source": "managed", "provider_routing": {"only": ["azure"]}}
    assert "provider_routing" not in remote_mcp_repo._model_config(("anthropic/claude-x", "managed", None), models)
    spec = _spec(
        {
            "objective": "optimize",
            "reflection_model_config": config,
            "scorer": {"kind": "python", "metric_code": "def score(output, expected):\n    return 1.0\n"},
        }
    )
    normalize_model_token_sources(spec)
    assert spec.reflection_model_settings.provider_routing.only == ["azure"]
    assert "extra_body" not in spec.reflection_model_settings.extra


def test_mcp_drops_a_defaults_only_routing() -> None:
    """Store no routing for an object that only repeats the defaults, so no route check sees it."""
    names = ["openai/gpt-4o-mini"]
    assert remote_mcp_repo.parse_provider_routing({"openai/gpt-4o-mini": {"allow_fallbacks": True}}, names) == {}
    models = {"provider_routing": {"openai/gpt-4o-mini": {}}}
    assert "provider_routing" not in remote_mcp_repo._model_config(("openai/gpt-4o-mini", "managed", None), models)


@pytest.mark.parametrize(
    ("models", "flagged"),
    [
        ({"reflection_model": "openai/gpt-4o-mini", "token_source": "managed"}, False),
        ({"reflection_model": "openrouter/deepseek/deepseek-v4", "token_source": "byok"}, False),
        ({"reflection_model": "anthropic/claude-x", "token_source": "byok"}, True),
        ({"reflection_model": "subscription/claude/claude-x", "token_source": "subscription"}, True),
    ],
)
def test_mcp_models_step_reports_routing_that_cannot_reach_openrouter(models: dict[str, Any], flagged: bool) -> None:
    """Report routing on a subscription model or a non-OpenRouter key at the step, not only at submit.

    Args:
        models: The draft's models part, without its routing.
        flagged: Whether the step must report the routing.
    """
    name = models["reflection_model"]
    issues = remote_mcp_repo.routing_issues({**models, "provider_routing": {name: {"only": ["azure"]}}})
    assert bool(issues) is flagged
    assert remote_mcp_repo.routing_issues(models) == []


def test_server_subscription_routing_is_an_issue_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report routing on a server subscription model with no CLI, so the step and later checks do not raise.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "mcp_resource_url", RESOURCE)
    name = "anthropic/claude-sonnet-4.5"
    models = {"reflection_model": name, "token_source": "subscription", "provider_routing": {name: {"only": ["x"]}}}
    assert remote_mcp_repo.routing_issues(models) == [
        f"provider_routing applies only to managed models or an OpenRouter key. Remove it from '{name}'."
    ]
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserModel(email=USER, name="Alice Example", password_hash="x"))
        session.commit()
    _seed_token(engine, WRITE_TOKEN, "runs:read runs:write", "mg_write")
    app = FastAPI()
    mount_remote_mcp(
        app,
        job_store=_Store(engine),
        get_worker=object,
        extensions=[partial(register_repo_tools, job_store=_Store(engine))],
    )
    with TestClient(app) as client:
        draft_id = _payload(_call(client, "repo_draft_start", {"objective": "x"}))["draft_id"]
        body = _payload(
            _call(
                client,
                "repo_draft_set_models",
                {
                    "draft_id": draft_id,
                    "reflection_model": name,
                    "token_source": "subscription",
                    "provider_routing": {name: {"only": ["x"]}},
                },
            )
        )
    assert any("provider_routing applies only" in issue for issue in body["issues"])
