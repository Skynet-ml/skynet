"""Tests for the AI co-tagging router (interview / predict / autotag).

Mounts the assist router (plus the session router for setup) on an in-memory
SQLite store, mirroring ``test_tagging_sessions_router``. LLM entry points on
the engine module are monkeypatched so no network is touched, and the
background worker is a recording fake — the job loop itself is covered in
``core.worker.tests.test_tagging_job``. Covers the interview turn, prediction
with exclusion semantics, bulk-job submission mechanics (job row + overview +
payload + session mirror), status reconciliation against the job row, cancel,
the autosave 409 while a job runs, the ownership guard, and the
pre-session synthetic-dataset route.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...billing import ProviderKeyVault
from ...config import settings
from ...constants import OPTIMIZATION_TYPE_TAGGING
from ...service_gateway import tagging
from ...storage.models import Base, BillingCustomerModel, TaggingSessionModel
from ...storage.remote import RemoteDBJobStore
from ...worker.tagging_job import TaggingAutotagPayload, run_autotag_job
from .. import model_catalog, model_router
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import tagger_assist
from ..routers.tagger_assist import (
    _effective_config,
    _resolve_assist_model,
    create_tagger_assist_router,
)
from ..routers.tagging_sessions import create_tagging_session_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())

_SESSION_BODY = {
    "name": "Sentiment pass",
    "phase": "interview",
    "config": {"mode": "binary", "inputColumns": ["text"], "question": "Positive?"},
    "columns": ["text"],
    "data": [
        {"id": 1, "text": "great"},
        {"id": 2, "text": "awful"},
        {"id": 3, "text": "meh"},
        {"id": 4, "text": "fine"},
    ],
    "annotations": {"1": "yes"},
    "assist": {
        "mode": "copilot",
        "calibrationStyle": "blind",
        "interview": {"turns": [], "done": False},
        "rubric": ["Sarcasm counts as negative."],
        "calibrationIds": ["1", "2"],
        "predictions": {},
        "provenance": {"1": "human"},
        "rounds": [],
    },
    "current_index": 0,
}


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store for assist-router tests (no pgvector).

    Beyond the tagging-session tables this one also services the job-row
    methods (``create_job`` / ``set_payload_overview`` / status reads), so the
    instance attributes those methods touch are seeded here.
    """

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)
        self._code_version = "test"
        self._max_progress_events = 100
        self._progress_counter_lock = threading.Lock()


class _FakeWorker:
    """Recording stand-in for the background worker."""

    def __init__(self) -> None:
        """Start with empty submission/cancellation logs."""
        self.submitted: list[tuple[str, TaggingAutotagPayload]] = []
        self.cancelled: list[str] = []

    def submit_job(self, job_id: str, payload: TaggingAutotagPayload) -> None:
        """Record the submission instead of enqueueing it."""
        self.submitted.append((job_id, payload))

    def cancel_job(self, job_id: str) -> bool:
        """Record the cancel request and report it was found locally."""
        self.cancelled.append(job_id)
        return True


def _client(
    user: AuthenticatedUser,
    store: _MemStore | None = None,
    worker: _FakeWorker | None = None,
    *,
    worker_available: bool = True,
) -> tuple[TestClient, _MemStore]:
    """Mount the session + assist routers on a shared store, authed as ``user``.

    Args:
        user: Identity the auth dependency resolves to for every request.
        store: Existing store to reuse (so two users can share one DB).
        worker: Fake worker the assist router submits bulk jobs to.
        worker_available: Whether the API process has an in-process worker.

    Returns:
        A ``(client, store)`` pair sharing one in-memory store.
    """
    store = store or _MemStore()
    worker = (worker or _FakeWorker()) if worker_available else None
    # No starting balance exists, so the authed user is funded explicitly to pass
    # the 402 balance gate on the LLM-invoking assist routes.
    with Session(store.engine) as session:
        if session.get(BillingCustomerModel, user.username) is None:
            session.add(
                BillingCustomerModel(
                    username=user.username,
                    stripe_customer_id=f"cus_{user.username}",
                    balance_cents=10_000,
                    grant_remaining=0,
                )
            )
            session.commit()
    app = FastAPI()
    app.include_router(create_tagging_session_router(job_store=store))
    app.include_router(create_tagger_assist_router(job_store=store, get_worker_ref=lambda: worker))
    app.dependency_overrides[get_authenticated_user] = lambda: user

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    return TestClient(app), store


def _create(client: TestClient) -> str:
    """Create an assist session via the API and return its new id.

    Args:
        client: The mounted test client.

    Returns:
        The created session's id.
    """
    resp = client.post("/tagging-sessions", json=_SESSION_BODY)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_create_roundtrips_assist_state() -> None:
    """The assist JSON persists on create and comes back on detail GET."""
    client, _ = _client(_ALICE)
    session_id = _create(client)
    detail = client.get(f"/tagging-sessions/{session_id}").json()
    assert detail["assist"]["mode"] == "copilot"
    assert detail["assist"]["rubric"] == ["Sarcasm counts as negative."]
    assert detail["phase"] == "interview"


def test_effective_config_applies_inferred_mode() -> None:
    """The interview's inferred answer style overrides a provisional config."""
    client, store = _client(_ALICE)
    body = dict(_SESSION_BODY)
    body["config"] = {"mode": "freetext", "modeProvisional": True, "inputColumns": ["text"]}
    body["assist"] = {
        **_SESSION_BODY["assist"],
        "taskOverride": {
            "mode": "multiclass",
            "categories": [
                {"id": "cat1", "label": "Billing"},
                {"id": "cat2", "label": "Support"},
            ],
        },
    }
    resp = client.post("/tagging-sessions", json=body)
    assert resp.status_code == 201, resp.text
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, resp.json()["id"])
        config = _effective_config(row)
    assert config["mode"] == "multiclass"
    assert "modeProvisional" not in config
    assert [c["label"] for c in config["categories"]] == ["Billing", "Support"]


def test_interview_returns_turn(monkeypatch) -> None:
    """The interview route forwards the transcript and returns the turn."""
    seen: dict = {}

    def fake_turn(
        config, columns, data, turns, locale, model=None, reasoning_effort=None, usage_sink=None, model_config=None
    ):
        """Capture the forwarded arguments and return a canned turn."""
        seen.update(
            {
                "turns": turns,
                "locale": locale,
                "rows": len(data),
                "config": config,
                "model": model,
                "reasoning_effort": reasoning_effort,
            }
        )
        return {
            "message": "Does sarcasm count?",
            "options": [
                {"label": "Yes", "description": "Treat sarcasm as positive."},
                {"label": "No", "description": "Judge on literal wording."},
            ],
            "rubric": [],
            "done": False,
        }

    monkeypatch.setattr(tagging, "interview_turn", fake_turn)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/interview",
        json={
            "turns": [{"role": "user", "content": "hi"}],
            "locale": "he",
            "model": "openai/gpt-test",
            "reasoning_effort": "high",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Does sarcasm count?"
    assert resp.json()["done"] is False
    assert resp.json()["options"] == [
        {"label": "Yes", "description": "Treat sarcasm as positive."},
        {"label": "No", "description": "Judge on literal wording."},
    ]
    assert seen["locale"] == "he"
    assert seen["rows"] == 4
    assert seen["turns"] == [{"role": "user", "content": "hi"}]
    assert seen["config"]["_assist_mode"] == "copilot"
    assert seen["model"] == "openai/gpt-test"
    assert seen["reasoning_effort"] == "high"


def test_interview_rejects_unknown_model(monkeypatch) -> None:
    """A non-catalog interview model is refused before any LLM spend."""
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/interview",
        json={"turns": [], "model": "openai/not-a-model"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "models.unknown_model"


def test_interview_stream_forwards_model(monkeypatch) -> None:
    """The SSE interview route hands the chosen model to the engine."""
    seen: dict = {}

    async def fake_stream(
        config, columns, data, turns, locale, model=None, reasoning_effort=None, usage_sink=None, model_config=None
    ):
        """Capture the forwarded kwargs and finish immediately."""
        seen.update(
            {
                "turns": turns,
                "model": model,
                "reasoning_effort": reasoning_effort,
            }
        )
        yield {"event": "interview_done", "data": {"message": "hi", "done": False}}

    monkeypatch.setattr(tagging, "interview_turn_stream", fake_stream)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/interview/stream",
        json={"turns": [], "model": "openai/gpt-test", "reasoning_effort": "low"},
    )
    assert resp.status_code == 200
    assert "event: interview_done" in resp.text
    assert seen["model"] == "openai/gpt-test"
    assert seen["reasoning_effort"] == "low"


def test_interview_stream_tolerates_turn_bookkeeping_fields(monkeypatch) -> None:
    """Echoed turns with extra (even null) bookkeeping fields still validate."""
    seen: dict = {}

    async def fake_stream(
        config, columns, data, turns, locale, model=None, reasoning_effort=None, usage_sink=None, model_config=None
    ):
        """Capture the forwarded turns and finish immediately."""
        seen["turns"] = turns
        yield {"event": "interview_done", "data": {"message": "hi", "done": False}}

    monkeypatch.setattr(tagging, "interview_turn_stream", fake_stream)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/interview/stream",
        json={
            "turns": [
                {
                    "role": "assistant",
                    "content": "What counts as positive?",
                    "model": "openai/gpt-test",
                    "servedModel": None,
                },
                {"role": "user", "content": "Praise of the product."},
            ],
            "model": "openai/gpt-test",
        },
    )
    assert resp.status_code == 200, resp.text
    assert seen["turns"] == [
        {"role": "assistant", "content": "What counts as positive?"},
        {"role": "user", "content": "Praise of the product."},
    ]


def test_interview_stream_auto_runs_interview_default(monkeypatch) -> None:
    """No chosen model runs the catalog default with no router extras."""
    monkeypatch.setattr(model_router, "interview_model_id", lambda: "openrouter/anthropic/claude-sonnet-5")
    seen: dict = {}

    async def fake_stream(
        config, columns, data, turns, locale, model=None, reasoning_effort=None, usage_sink=None, model_config=None
    ):
        """Capture the forwarded kwargs and finish immediately."""
        seen.update({"model": model})
        yield {"event": "interview_done", "data": {"message": "hi", "done": False}}

    monkeypatch.setattr(tagging, "interview_turn_stream", fake_stream)
    monkeypatch.setattr(
        model_router,
        "get_catalog_cached",
        lambda: _catalog_with("openrouter/anthropic/claude-sonnet-5", default="openrouter/anthropic/claude-sonnet-5"),
    )
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/interview/stream",
        json={"turns": []},
    )
    assert resp.status_code == 200
    assert seen["model"] == "openrouter/anthropic/claude-sonnet-5"


def test_interview_stream_opening_over_budget_posts_the_fixed_opening(monkeypatch) -> None:
    """Sampled rows over the opening budget stream the fixed opening, never the model."""

    async def must_not_run(*_args, **_kwargs):
        """Fail the test if the engine is reached."""
        raise AssertionError("the model must not run")
        yield {}

    monkeypatch.setattr(tagging, "interview_turn_stream", must_not_run)
    client, _ = _client(_ALICE)
    resp = client.post(
        "/tagging-sessions",
        json={**_SESSION_BODY, "data": [{"id": i, "text": "x" * 20_000} for i in range(8)]},
    )
    session_id = resp.json()["id"]
    resp = client.post(f"/tagging-sessions/{session_id}/assist/interview/stream", json={"turns": []})
    assert resp.status_code == 200
    assert "event: kickoff_oversized" in resp.text
    assert '"subject": "data"' in resp.text


def test_predict_excludes_requested_rows_from_examples(monkeypatch) -> None:
    """Predictions come back per row; requested ids never leak into examples."""
    captured: dict = {}

    def fake_predict(
        config,
        instructions,
        rows,
        on_batch=None,
        cancel=None,
        usage_sink=None,
        model_config=None,
    ):
        """Return a canned prediction for every requested row."""
        captured["instructions"] = instructions
        return (
            {str(r["id"]): {"value": "no", "confidence": 0.8, "reason": "test"} for r in rows},
            2,
        )

    monkeypatch.setattr(tagging, "predict_rows", fake_predict)
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(f"/tagging-sessions/{session_id}/assist/predict", json={"row_ids": ["2", "3"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["cents"] == 2
    assert set(body["predictions"]) == {"2", "3"}
    # Row 1 is the only labeled row, so it is the only candidate example; the
    # requested rows must not appear as examples even if labeled.
    assert "great" in captured["instructions"]
    resp = client.post(f"/tagging-sessions/{session_id}/assist/predict", json={"row_ids": ["999"]})
    assert resp.status_code == 404
    assert resp.json()["code"] == "tagger.assist.rows_not_found"


def test_local_mode_refuses_managed_tagging_without_a_call(monkeypatch) -> None:
    """In local mode, a session with no BYOK model gets 422 before any model call."""

    def never_called(*args, **kwargs):
        """Fail the test if a tagging model call is made."""
        raise AssertionError("local mode called a managed tagging model")

    monkeypatch.setattr(tagging, "predict_rows", never_called)
    monkeypatch.setattr(settings, "local_mode", True)
    client, _ = _client(_ALICE)
    session_id = _create(client)
    for path in ("predict", "predict/stream"):
        resp = client.post(f"/tagging-sessions/{session_id}/assist/{path}", json={"row_ids": ["2"]})
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "models.managed_unavailable_local"


def test_predict_stream_emits_rows_then_done(monkeypatch) -> None:
    """The SSE predict route relays per-row events, then the terminal summary."""
    captured: dict = {}

    async def fake_stream(config, instructions, rows, usage_sink=None, model_config=None):
        """Yield one event per requested row, then the merged summary."""
        captured["instructions"] = instructions
        captured["ids"] = [str(r["id"]) for r in rows]
        merged = {}
        for r in rows:
            prediction = {"value": "no", "confidence": 0.8, "reason": "test"}
            merged[str(r["id"])] = prediction
            yield {"event": "prediction", "data": {"id": str(r["id"]), "prediction": prediction}}
        yield {"event": "predict_done", "data": {"predictions": merged, "cents": 2}}

    monkeypatch.setattr(tagging, "predict_rows_stream", fake_stream)
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(f"/tagging-sessions/{session_id}/assist/predict/stream", json={"row_ids": ["2", "3"]})
    assert resp.status_code == 200, resp.text
    assert captured["ids"] == ["2", "3"]
    # Same exclusion semantics as the non-streaming route: row 1 is the only
    # labeled candidate, and the requested rows never appear as examples.
    assert "great" in captured["instructions"]
    assert resp.text.count("event: prediction") == 2
    assert resp.text.index("event: predict_done") > resp.text.rindex("event: prediction")
    resp = client.post(f"/tagging-sessions/{session_id}/assist/predict/stream", json={"row_ids": ["999"]})
    assert resp.status_code == 404
    assert resp.json()["code"] == "tagger.assist.rows_not_found"


def test_estimate_counts_untagged_rows() -> None:
    """The estimate covers exactly the rows without a final label."""
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.post(f"/tagging-sessions/{session_id}/assist/estimate")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["rows"] == 3
    assert body["cents_high"] >= body["cents_low"] >= 0


def _catalog_with(*values: str, default: str | None = None) -> SimpleNamespace:
    """Build a stand-in model catalog carrying just the given model ids."""
    return SimpleNamespace(
        models=[
            SimpleNamespace(
                value=v,
                is_default=v == default,
                supports_thinking=True,
                reasoning_efforts=None,
                reasoning_default_enabled=None,
            )
            for v in values
        ]
    )


def test_estimate_runs_on_chosen_model(monkeypatch) -> None:
    """A session's chosen tagging model drives (and is echoed by) the estimate."""
    monkeypatch.setattr(tagger_assist, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    body = dict(_SESSION_BODY)
    body["assist"] = {**_SESSION_BODY["assist"], "model": "openai/gpt-test"}
    resp = client.post("/tagging-sessions", json=body)
    assert resp.status_code == 201, resp.text
    session_id = resp.json()["id"]
    resp = client.post(f"/tagging-sessions/{session_id}/assist/estimate")
    assert resp.status_code == 200, resp.text
    assert resp.json()["model"] == "openai/gpt-test"


def test_resolve_assist_model_injects_verified_byok_connection(monkeypatch) -> None:
    """A tagging BYOK selection resolves its verified key only at execution time."""
    store = _MemStore()
    monkeypatch.setattr(
        settings,
        "byok_vault_key",
        SecretStr(Fernet.generate_key().decode("utf-8")),
    )
    with patch(
        "core.billing.byok_vault.httpx.get",
        return_value=SimpleNamespace(status_code=200, is_success=True),
    ):
        ProviderKeyVault(engine=store.engine).save_key(
            _ALICE.username,
            "openrouter",
            "sk-or-test",
        )
    resolved = _resolve_assist_model(
        store,
        _ALICE.username,
        {
            "model": "openrouter/openai/gpt-test",
            "modelParams": {
                "token_source": "byok",
                "byok_provider": "openrouter",
                "extra": {"api_key": "inline-secret"},
            },
        },
    )
    assert resolved.token_source == "byok"
    assert resolved.byok_provider == "openrouter"
    assert resolved.extra == {"api_key": "sk-or-test"}


def test_byok_tagger_without_verified_connection_is_blocked() -> None:
    """A tagging BYOK model never starts spending without its vault connection."""
    client, _ = _client(_ALICE)
    body = dict(_SESSION_BODY)
    body["assist"] = {
        **_SESSION_BODY["assist"],
        "model": "openrouter/openai/gpt-test",
        "modelParams": {
            "token_source": "byok",
            "byok_provider": "openrouter",
        },
    }
    resp = client.post("/tagging-sessions", json=body)
    assert resp.status_code == 201, resp.text
    session_id = resp.json()["id"]
    resp = client.post(f"/tagging-sessions/{session_id}/assist/estimate")
    assert resp.status_code == 400
    assert resp.json()["code"] == "billing.byok_missing_connection"


def test_unknown_model_rejected_before_spending(monkeypatch) -> None:
    """A model outside the curated catalog is refused on every spend route."""
    monkeypatch.setattr(tagger_assist, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    worker = _FakeWorker()
    client, _ = _client(_ALICE, worker=worker)
    body = dict(_SESSION_BODY)
    body["assist"] = {**_SESSION_BODY["assist"], "model": "smuggled/frontier-xl"}
    resp = client.post("/tagging-sessions", json=body)
    assert resp.status_code == 201, resp.text
    session_id = resp.json()["id"]
    for route, kwargs in (
        ("predict", {"json": {"row_ids": ["2"]}}),
        ("estimate", {}),
        ("autotag", {}),
    ):
        resp = client.post(f"/tagging-sessions/{session_id}/assist/{route}", **kwargs)
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "tagger.assist.unknown_model"
    assert worker.submitted == []


def test_autotag_start_submits_worker_job(monkeypatch) -> None:
    """Start creates the job row, submits to the worker, and mirrors state."""
    worker = _FakeWorker()
    client, store = _client(_ALICE, worker=worker)
    session_id = _create(client)
    resp = client.post(f"/tagging-sessions/{session_id}/assist/autotag")
    assert resp.status_code == 202, resp.text
    assert resp.json()["total"] == 3

    (job_id, payload) = worker.submitted[0]
    assert payload.session_id == session_id
    assert payload.username == "alice"
    job = store.get_job(job_id)
    assert job["status"] == "pending"
    assert job["optimization_type"] == OPTIMIZATION_TYPE_TAGGING
    assert job["username"] == "alice"

    detail = client.get(f"/tagging-sessions/{session_id}").json()
    assert detail["phase"] == "autotagging"
    assert detail["assist"]["autotag"]["status"] == "running"
    assert detail["assist"]["autotag"]["job_id"] == job_id
    status = client.get(f"/tagging-sessions/{session_id}/assist/autotag").json()
    assert status["status"] == "running"
    assert status["live"] is True

    # A second start while the job row is still active is rejected.
    resp = client.post(f"/tagging-sessions/{session_id}/assist/autotag")
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.autotag_running"

    # Run the job body the worker would execute; the session row completes.
    def fake_predict(
        config,
        instructions,
        rows,
        on_batch=None,
        cancel=None,
        usage_sink=None,
        model_config=None,
    ):
        """Emit one canned batch through on_batch, like the real engine."""
        batch = {str(r["id"]): {"value": "no", "confidence": 0.4, "reason": "test"} for r in rows}
        if on_batch is not None:
            on_batch(batch)
        return batch, 5

    monkeypatch.setattr(tagging, "predict_rows", fake_predict)
    outcome = run_autotag_job(store, job_id, session_id, cancel_event=threading.Event(), heartbeat=lambda: None)
    assert outcome == {"status": "done", "rows_tagged": 3, "cents_spent": 5}

    detail = client.get(f"/tagging-sessions/{session_id}").json()
    assert detail["phase"] == "complete"
    assert detail["tagged_count"] == 4
    assert detail["annotations"]["2"] == "no"
    assert detail["assist"]["provenance"]["2"] == "ai_auto"
    # The pre-existing human label was never overwritten.
    assert detail["annotations"]["1"] == "yes"
    assert detail["assist"]["provenance"]["1"] == "human"

    resp = client.post(f"/tagging-sessions/{session_id}/assist/autotag")
    assert resp.status_code == 422
    assert resp.json()["code"] == "tagger.assist.nothing_to_tag"


def test_autotag_start_persists_payload_without_local_worker() -> None:
    """Queue a durable bulk job when the API and worker processes are split."""
    client, store = _client(_ALICE, worker_available=False)
    session_id = _create(client)

    resp = client.post(f"/tagging-sessions/{session_id}/assist/autotag")

    assert resp.status_code == 202, resp.text
    detail = client.get(f"/tagging-sessions/{session_id}").json()
    job_id = detail["assist"]["autotag"]["job_id"]
    job = store.get_job(job_id)
    assert job["status"] == "pending"
    assert job["payload"] == {"session_id": session_id, "username": "alice"}


def test_autotag_cancel_flips_job_row_and_reconciles_status() -> None:
    """Cancel signals the worker, CAS-cancels the job row, and status maps it."""
    worker = _FakeWorker()
    client, store = _client(_ALICE, worker=worker)
    session_id = _create(client)
    client.post(f"/tagging-sessions/{session_id}/assist/autotag")
    (job_id, _) = worker.submitted[0]

    resp = client.delete(f"/tagging-sessions/{session_id}/assist/autotag")
    assert resp.json()["cancelled"] is True
    assert worker.cancelled == [job_id]
    assert store.get_job_status_fields(job_id)["status"] == "cancelled"

    # The session mirror still says running; the status route reconciles.
    status = client.get(f"/tagging-sessions/{session_id}/assist/autotag").json()
    assert status["status"] == "canceled"
    assert status["live"] is False


def test_autosave_blocked_while_autotag_running() -> None:
    """A stale tab's autosave cannot clobber a running job's writes."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        row.assist = {**row.assist, "autotag": {"status": "running", "total": 3, "done": 1}}
        db.commit()
    resp = client.put(
        f"/tagging-sessions/{session_id}",
        json={"annotations": {}, "current_index": 0},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.autotag_running"


def test_stale_running_mirror_reports_not_live_or_failed() -> None:
    """A 'running' mirror without an active job reconciles honestly."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    # No job_id at all (e.g. legacy in-process session): running but dead.
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        row.assist = {**row.assist, "autotag": {"status": "running", "total": 3, "done": 1}}
        db.commit()
    body = client.get(f"/tagging-sessions/{session_id}/assist/autotag").json()
    assert body["status"] == "running"
    assert body["live"] is False

    # A job row that failed (e.g. exhausted orphan-recovery attempts) surfaces.
    store.create_job("job-dead", username="alice")
    store.update_job("job-dead", status="failed")
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        row.assist = {
            **row.assist,
            "autotag": {"status": "running", "total": 3, "done": 1, "job_id": "job-dead"},
        }
        db.commit()
    body = client.get(f"/tagging-sessions/{session_id}/assist/autotag").json()
    assert body["status"] == "failed"
    assert body["live"] is False


def test_ownership_enforced_on_assist_routes() -> None:
    """A user with no grant gets 404 on every assist surface (no leak)."""
    alice_client, store = _client(_ALICE)
    session_id = _create(alice_client)
    bob_client, _ = _client(_BOB, store=store)
    resp = bob_client.post(f"/tagging-sessions/{session_id}/assist/interview", json={"turns": []})
    assert resp.status_code == 404
    resp = bob_client.post(f"/tagging-sessions/{session_id}/assist/estimate")
    assert resp.status_code == 404
    resp = bob_client.get(f"/tagging-sessions/{session_id}/assist/autotag")
    assert resp.status_code == 404


_SYNTHETIC_BODY = {
    **_SESSION_BODY,
    "config": {"mode": "freetext", "modeProvisional": True, "inputColumns": [], "synthetic": True},
    "columns": [],
    "data": [],
    "annotations": {},
    "assist": {**_SESSION_BODY["assist"], "model": "openai/gpt-test", "provenance": {}},
}


def test_synthesize_persists_rows_on_the_session(monkeypatch) -> None:
    """The route writes the rows with the session's model and stores them as input columns."""
    seen: dict = {}

    def fake_synthesize(brief, columns, count, usage_sink=None, model_config=None):
        """Capture the request and return a tiny dataset."""
        seen.update({"brief": brief, "columns": columns, "count": count, "model": model_config.name})
        return ["text", "channel"], [{"text": "Card declined", "channel": "chat"}], 3

    monkeypatch.setattr(tagging, "synthesize_rows", fake_synthesize)
    monkeypatch.setattr(tagger_assist, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    resp = client.post("/tagging-sessions", json=_SYNTHETIC_BODY)
    assert resp.status_code == 201, resp.text
    session_id = resp.json()["id"]
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/synthesize",
        json={"brief": "Bank support chats", "rows": 1, "columns": ["text", "channel"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["columns"] == ["text", "channel"]
    assert body["rows"] == [
        {
            "text": "text: Card declined\nchannel: chat",
            "channel": "chat",
            "id": 1,
            "fields": [{"column": "text", "value": "Card declined"}, {"column": "channel", "value": "chat"}],
        }
    ]
    assert body["cents"] == 3
    assert body["model"] == "openai/gpt-test"
    assert seen == {
        "brief": "Bank support chats",
        "columns": ["text", "channel"],
        "count": 1,
        "model": "openai/gpt-test",
    }
    detail = client.get(f"/tagging-sessions/{session_id}").json()
    assert detail["row_count"] == 1
    assert detail["columns"] == ["text", "channel"]
    assert detail["config"]["inputColumns"] == ["text", "channel"]
    assert detail["data"] == body["rows"]
    # A second run would overwrite generated rows, so it is refused.
    resp = client.post(
        f"/tagging-sessions/{session_id}/assist/synthesize", json={"brief": "Bank support chats", "rows": 1}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.not_synthetic"


def test_synthesize_refuses_sessions_with_data_or_unknown_models(monkeypatch) -> None:
    """Only data-less synthetic sessions generate, and a non-catalog model is refused before spending."""
    called = []
    monkeypatch.setattr(tagging, "synthesize_rows", lambda *a, **k: called.append(1))
    monkeypatch.setattr(tagger_assist, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    uploaded = _create(client)
    resp = client.post(f"/tagging-sessions/{uploaded}/assist/synthesize", json={"brief": "Reviews", "rows": 5})
    assert resp.status_code == 409
    body = dict(_SYNTHETIC_BODY)
    body["assist"] = {**_SYNTHETIC_BODY["assist"], "model": "openai/nope"}
    session_id = client.post("/tagging-sessions", json=body).json()["id"]
    too_many = tagging.MAX_SYNTH_ROWS + 1
    resp = client.post(f"/tagging-sessions/{session_id}/assist/synthesize", json={"brief": "Reviews", "rows": too_many})
    assert resp.status_code == 422
    resp = client.post(f"/tagging-sessions/{session_id}/assist/synthesize", json={"brief": "Reviews", "rows": 5})
    assert resp.status_code == 422
    assert resp.json()["code"] == "tagger.assist.unknown_model"
    assert called == []


def test_synthesize_maps_engine_failure_to_502(monkeypatch) -> None:
    """A generator that produced nothing surfaces as the shared LLM-failure code."""

    def boom(*args, **kwargs):
        """Simulate a model that wrote no usable rows."""
        raise RuntimeError("no rows")

    monkeypatch.setattr(tagging, "synthesize_rows", boom)
    monkeypatch.setattr(tagger_assist, "get_catalog_cached", lambda: _catalog_with("openai/gpt-test"))
    client, _ = _client(_ALICE)
    session_id = client.post("/tagging-sessions", json=_SYNTHETIC_BODY).json()["id"]
    resp = client.post(f"/tagging-sessions/{session_id}/assist/synthesize", json={"brief": "Reviews", "rows": 5})
    assert resp.status_code == 502
    assert resp.json()["code"] == "tagger.assist.llm_failed"


def test_predict_stream_does_not_block_the_event_loop_on_a_cold_catalog(monkeypatch) -> None:
    """A cold catalog build runs off the loop, so the loop can still run while it waits (SKY-603)."""
    release = threading.Event()
    builds: list[bool] = []

    def held_build() -> model_catalog.ModelCatalogResponse:
        """Hold the build until the event loop releases it.

        Returns:
            A catalog with the session's model.
        """
        builds.append(release.wait(2))
        model = model_catalog.CatalogModel(value="openai/gpt-test", label="gpt-test", provider="openai", available=True)
        return model_catalog.ModelCatalogResponse(providers=[], models=[model])

    async def fake_stream(config, instructions, rows, usage_sink=None, model_config=None):
        """Finish at once with no predictions."""
        yield {"event": "predict_done", "data": {"predictions": {}, "cents": 0}}

    monkeypatch.setattr(tagging, "predict_rows_stream", fake_stream)
    client, _ = _client(_ALICE)
    body = {**_SESSION_BODY, "assist": {**_SESSION_BODY["assist"], "model": "openai/gpt-test"}}
    created = client.post("/tagging-sessions", json=body)
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    monkeypatch.setattr(model_catalog, "_cached_response", None)
    monkeypatch.setattr(model_catalog, "_refresh_in_flight", False)
    monkeypatch.setattr(model_catalog, "_refresh_thread", None)
    monkeypatch.setattr(model_catalog, "get_catalog", held_build)

    async def post_and_release() -> httpx.Response:
        """Send the request, then release the build from the event loop.

        Returns:
            The route's response.
        """
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            request = asyncio.create_task(
                http.post(f"/tagging-sessions/{session_id}/assist/predict/stream", json={"row_ids": ["2"]})
            )
            await asyncio.sleep(0.05)
            release.set()
            return await request

    resp = asyncio.run(post_and_release())

    assert resp.status_code == 200, resp.text
    assert builds == [True]


def test_tagging_guide_reads_the_session_guide() -> None:
    """The chat reads the task, rubric and a dataset sample of a session."""
    client, _ = _client(_ALICE)
    session_id = _create(client)
    resp = client.get(f"/tagging-sessions/{session_id}/assist/guide")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "binary"
    assert body["question"] == "Positive?"
    assert body["rubric"] == ["Sarcasm counts as negative."]
    assert body["needs_dataset_spec"] is False
    assert body["autotag_running"] is False
    assert "great" in body["dataset"]


def test_tagging_guide_save_writes_the_shapes_predictions_read() -> None:
    """A saved guide lands in assist.rubric and assist.taskOverride, so the effective config follows it."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    resp = client.put(
        f"/tagging-sessions/{session_id}/assist/guide",
        json={
            "rubric": ["  Emoji alone is neutral. ", " "],
            "task": {"mode": "binary", "question": "Is the review positive overall?"},
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["rubric"] == ["Emoji alone is neutral."]
    assert body["mode"] == "binary"
    assert body["question"] == "Is the review positive overall?"
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        assert row.assist["rubric"] == ["Emoji alone is neutral."]
        assert row.assist["taskOverride"] == {"question": "Is the review positive overall?"}
        assert row.assist["calibrationIds"] == ["1", "2"]
        config = _effective_config(row)
    assert config["mode"] == "binary"
    assert config["question"] == "Is the review positive overall?"
    # Without a task the save keeps the stored task.
    resp = client.put(f"/tagging-sessions/{session_id}/assist/guide", json={"rubric": ["Only the rule changes."]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["question"] == "Is the review positive overall?"


def test_tagging_guide_save_refuses_unusable_guides() -> None:
    """An empty rubric, a long rule or an unusable task is refused and nothing is written."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    url = f"/tagging-sessions/{session_id}/assist/guide"
    assert client.put(url, json={"rubric": []}).status_code == 422
    resp = client.put(url, json={"rubric": ["  "]})
    assert resp.status_code == 422
    assert resp.json()["code"] == "tagger.assist.invalid_guide"
    resp = client.put(url, json={"rubric": ["x" * (tagger_assist.MAX_GUIDE_RULE_CHARS + 1)]})
    assert resp.status_code == 422
    resp = client.put(url, json={"rubric": ["Rule."], "task": {"question": " "}})
    assert resp.status_code == 422
    # A session whose answer style is chosen keeps it, as in the interview.
    task = {"mode": "multiclass", "categories": ["Positive", "Negative"]}
    resp = client.put(url, json={"rubric": ["Rule."], "task": task})
    assert resp.status_code == 422
    with Session(store.engine) as db:
        assert db.get(TaggingSessionModel, session_id).assist["rubric"] == ["Sarcasm counts as negative."]


def test_tagging_guide_save_on_a_provisional_synthetic_session() -> None:
    """A session with no answer style needs a task, and a session with no rows needs a dataset spec."""
    client, store = _client(_ALICE)
    session_id = client.post("/tagging-sessions", json=_SYNTHETIC_BODY).json()["id"]
    url = f"/tagging-sessions/{session_id}/assist/guide"
    guide = client.get(url).json()
    assert guide["mode"] is None
    assert guide["needs_dataset_spec"] is True
    spec = {"brief": "Bank support chats", "columns": ["text"], "rows": 20}
    task = {"mode": "binary", "question": "Is the customer angry?"}
    resp = client.put(url, json={"rubric": ["Caps lock counts as angry."], "dataset_spec": spec})
    assert resp.status_code == 422
    resp = client.put(url, json={"rubric": ["Caps lock counts as angry."], "task": task})
    assert resp.status_code == 422
    resp = client.put(url, json={"rubric": ["Rule."], "task": task, "dataset_spec": {"brief": ""}})
    assert resp.status_code == 422
    resp = client.put(url, json={"rubric": ["Caps lock counts as angry."], "task": task, "dataset_spec": spec})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "binary"
    assert body["question"] == "Is the customer angry?"
    assert body["dataset_spec"]["brief"] == "Bank support chats"
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        assert row.assist["datasetSpec"]["brief"] == "Bank support chats"
        assert _effective_config(row)["mode"] == "binary"
    # A session with rows takes no dataset spec.
    uploaded = _create(client)
    resp = client.put(f"/tagging-sessions/{uploaded}/assist/guide", json={"rubric": ["Rule."], "dataset_spec": spec})
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.not_synthetic"


def test_tagging_guide_save_refuses_while_autotag_runs_or_without_assist() -> None:
    """The save follows the autosave rule while the bulk job runs, and needs an assist session."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        row.assist = {**row.assist, "autotag": {"status": "running"}}
        db.commit()
    assert client.get(f"/tagging-sessions/{session_id}/assist/guide").json()["autotag_running"] is True
    resp = client.put(f"/tagging-sessions/{session_id}/assist/guide", json={"rubric": ["Rule."]})
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.autotag_running"
    plain = client.post("/tagging-sessions", json={**_SESSION_BODY, "assist": None}).json()["id"]
    resp = client.put(f"/tagging-sessions/{plain}/assist/guide", json={"rubric": ["Rule."]})
    assert resp.status_code == 409
    assert resp.json()["code"] == "tagger.assist.not_enabled"


def test_tagging_guide_routes_enforce_ownership() -> None:
    """Another user gets 404 on the guide read and save, and the guide stays the same."""
    alice_client, store = _client(_ALICE)
    session_id = _create(alice_client)
    bob_client, _ = _client(_BOB, store=store)
    assert bob_client.get(f"/tagging-sessions/{session_id}/assist/guide").status_code == 404
    resp = bob_client.put(f"/tagging-sessions/{session_id}/assist/guide", json={"rubric": ["Bob's rule."]})
    assert resp.status_code == 404
    with Session(store.engine) as db:
        assert db.get(TaggingSessionModel, session_id).assist["rubric"] == ["Sarcasm counts as negative."]


def test_tagging_guide_save_keeps_the_mode_a_provisional_session_chose() -> None:
    """After a provisional session picks its answer style, later saves keep it."""
    client, store = _client(_ALICE)
    session_id = client.post("/tagging-sessions", json=_SYNTHETIC_BODY).json()["id"]
    url = f"/tagging-sessions/{session_id}/assist/guide"
    spec = {"brief": "Bank support chats", "columns": ["text"], "rows": 20}
    first = {"rubric": ["Caps lock counts as angry."], "task": {"mode": "binary", "question": "Angry?"}}
    assert client.put(url, json={**first, "dataset_spec": spec}).status_code == 200
    resp = client.put(url, json={"rubric": ["Rule."], "task": {"mode": "multiclass", "categories": ["a", "b"]}})
    assert resp.status_code == 422
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        assert row.assist["taskOverride"] == {"mode": "binary", "question": "Angry?"}
        assert row.assist["rubric"] == ["Caps lock counts as angry."]
    resp = client.put(url, json={"rubric": ["Rule."], "task": {"question": "Is the customer angry?"}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "binary"
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        assert row.assist["taskOverride"] == {"mode": "binary", "question": "Is the customer angry?"}
    resp = client.put(url, json={"rubric": ["Only the rule changes."]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "binary"
    assert resp.json()["question"] == "Is the customer angry?"


def test_tagging_guide_save_keeps_an_autosaved_override_mode() -> None:
    """A stored-binary session whose autosave set a multiclass override stays multiclass."""
    client, store = _client(_ALICE)
    session_id = _create(client)
    assist = {
        **_SESSION_BODY["assist"],
        "taskOverride": {
            "mode": "multiclass",
            "categories": [{"id": "cat1", "label": "a"}, {"id": "cat2", "label": "b"}],
        },
    }
    resp = client.put(f"/tagging-sessions/{session_id}", json={"annotations": {}, "assist": assist, "current_index": 0})
    assert resp.status_code == 200, resp.text
    url = f"/tagging-sessions/{session_id}/assist/guide"
    for task in ({"mode": "multiclass", "categories": ["x", "y"]}, {"categories": ["x", "y"]}):
        resp = client.put(url, json={"rubric": ["Rule."], "task": task})
        assert resp.status_code == 200, resp.text
        assert resp.json()["mode"] == "multiclass"
        assert resp.json()["categories"] == ["x", "y"]
        with Session(store.engine) as db:
            override = db.get(TaggingSessionModel, session_id).assist["taskOverride"]
        assert override["mode"] == "multiclass"


def test_tagging_guide_save_keeps_a_chosen_freetext_mode() -> None:
    """A provisional session that picks freetext stays freetext on a save with no mode."""
    client, store = _client(_ALICE)
    session_id = client.post("/tagging-sessions", json=_SYNTHETIC_BODY).json()["id"]
    url = f"/tagging-sessions/{session_id}/assist/guide"
    spec = {"brief": "Bank support chats", "columns": ["text"], "rows": 20}
    task = {"mode": "freetext", "prompt": "Summarize the complaint."}
    assert client.put(url, json={"rubric": ["Rule."], "task": task, "dataset_spec": spec}).status_code == 200
    resp = client.put(url, json={"rubric": ["Rule."], "task": {"prompt": "Name the product."}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "freetext"
    assert resp.json()["prompt"] == "Name the product."
    with Session(store.engine) as db:
        row = db.get(TaggingSessionModel, session_id)
        assert row.assist["taskOverride"]["mode"] == "freetext"
        assert "modeProvisional" not in _effective_config(row)


def test_require_known_model_checks_a_cli_pick_against_its_cli(monkeypatch) -> None:
    """Accept a model the chosen CLI runs and reject one it does not.

    Args:
        monkeypatch: Turns local mode on.
    """
    monkeypatch.setattr(tagging.settings, "local_mode", True)
    params = {"token_source": "subscription", "cli_provider": "claude"}
    tagger_assist._require_known_model({"model": "anthropic/claude-sonnet-5.5", "modelParams": params})
    with pytest.raises(DomainError) as caught:
        tagger_assist._require_known_model({"model": "openai/gpt-6-sol", "modelParams": params})
    assert (caught.value.status_code, caught.value.code) == (422, "tagger.assist.unknown_model")
