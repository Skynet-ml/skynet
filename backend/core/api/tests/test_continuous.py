"""Verify continuous optimization against real jobs, preflight and protected budgets."""

from __future__ import annotations

import calendar
import importlib.util
import logging
import os
import random
import re
import shutil
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import JSON, Column, MetaData, String, Table, create_engine, event, func, inspect, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from core.api import preflight_execution
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.errors import DomainError
from core.api.model_catalog import CatalogModel, ModelCatalogResponse
from core.api.routers import chat_schedules as chat_schedule_routes
from core.api.routers import continuous as continuous_routes
from core.api.routers import execution_budgets, submissions
from core.api.routers._helpers import automated_run_ids
from core.api.routers.chat_schedules import _set_rule as set_chat_rule
from core.api.routers.continuous import _HISTORY_LIMIT, create_continuous_router
from core.api.tests.test_protected_submissions import _Gateway, _Harness, _SQLiteJobStore
from core.billing import budgets, byok_vault
from core.billing.budget_amounts import CENT_SCALE, budget_wallet_hold
from core.billing.budgets import BudgetService
from core.billing.byok_vault import ProviderKeyVault
from core.service_gateway.agents.background_calls import as_utc
from core.storage import remote
from core.storage.models import (
    AgentConversationModel,
    Base,
    BillingCustomerModel,
    BillingProviderKeyModel,
    ChatScheduleModel,
    ContinuousCycleModel,
    ContinuousPlanModel,
    ExecutionBudgetModel,
    JobModel,
    ProgressEventModel,
    ScheduleRunModel,
    SetupBillingPreferenceModel,
    UserModel,
)
from core.worker import continuous
from core.worker.chat_schedules import (
    LEASE,
    NewSchedule,
    RunResult,
    claim_run,
    create_schedule,
    settle_run,
    start_run,
)
from core.worker.continuous_schedule import ScheduleRule
from core.worker.schedule_core import (
    RUN_NOW_PER_SCHEDULE,
    RUNS_PER_HOUR,
    TRIGGER_RERUN,
    TRIGGER_SCHEDULE,
    lock_account,
    next_room,
    record_run,
    start_lease,
    take_lease,
)

# The same local server as the chat schedule tests; the races below also run there.
_PG = os.environ.get("SKYNET_SCHEDULE_TEST_DB_URL")
_both_databases = pytest.mark.parametrize("store", ["sqlite", "postgres"], indirect=True)

BALANCE = 1000
WEEKLY = {"frequency": "weekly", "weekdays": [0], "time": "09:00", "timezone": "UTC"}
DAILY = {"frequency": "daily", "time": "09:00", "timezone": "UTC"}
# Half a day away: a real click must come before the sweeps shortly before the due time, at any hour of the day.
HALF_A_DAY_AWAY = {**DAILY, "time": f"{datetime.now(UTC) + timedelta(hours=12):%H:%M}"}
CYCLE_BUDGET = 20
# The incumbent's saved test score, which every check's run is compared with.
INCUMBENT_SCORE = 0.7
# The incumbent's own models: rated the same and priced the same.
CURRENT_MODELS = {"task": (40.0, 1e-6), "text": (40.0, 1e-6)}


@dataclass
class _Env:
    """Hold the API client, the store and the scripted model catalog."""

    harness: _Harness
    monkeypatch: pytest.MonkeyPatch

    @property
    def store(self) -> _SQLiteJobStore:
        """Return the shared store."""
        return self.harness.store

    @property
    def client(self) -> TestClient:
        """Return the API client."""
        assert self.harness.client is not None
        return self.harness.client

    def catalog(self, **models: tuple[float | None, float | None]) -> None:
        """Serve a hosted catalog whose models have the given rating and price.

        Args:
            **models: ``(rating, price per token)`` per model, keyed by the name after ``fixture/``.
        """
        entries = [
            CatalogModel(
                value=f"fixture/{name}",
                label=name,
                provider="fixture",
                available=True,
                intelligence_index=score,
                input_cost_per_token=price,
                output_cost_per_token=price,
            )
            for name, (score, price) in models.items()
        ]
        self.monkeypatch.setattr(
            continuous, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=entries)
        )

    def better(self) -> None:
        """Release a model rated higher than both current models at the same price."""
        self.catalog(**CURRENT_MODELS, strong=(60.0, 1e-6))

    def sweep(self, now: datetime) -> list[str]:
        """Run one sweep.

        Args:
            now: Sweep time.

        Returns:
            Checked cycle ids.
        """
        return continuous.run_due_checks(self.store, now=now)

    def count(self, model: Any) -> int:
        """Count rows of one table.

        Args:
            model: ORM model.

        Returns:
            Row count.
        """
        with Session(self.store.engine) as session:
            return session.scalar(select(func.count()).select_from(model))

    def plan(self) -> ContinuousPlanModel:
        """Read the only plan.

        Returns:
            The plan row, detached.
        """
        with Session(self.store.engine, expire_on_commit=False) as session:
            return session.scalars(select(ContinuousPlanModel)).one()

    def cycles(self) -> list[ContinuousCycleModel]:
        """Read every cycle in claim order.

        Returns:
            Detached cycle rows.
        """
        with Session(self.store.engine, expire_on_commit=False) as session:
            return list(session.scalars(select(ContinuousCycleModel).order_by(ContinuousCycleModel.slot)).all())

    def edit_plan(self, **values: Any) -> None:
        """Overwrite plan columns.

        Args:
            **values: Column values.
        """
        with Session(self.store.engine) as session, session.begin():
            plan = session.scalars(select(ContinuousPlanModel)).one()
            for key, value in values.items():
                setattr(plan, key, value)

    def edit_cycle(self, cycle_id: str, **values: Any) -> None:
        """Overwrite cycle columns.

        Args:
            cycle_id: The cycle.
            **values: Column values.
        """
        with Session(self.store.engine) as session, session.begin():
            cycle = session.get(ContinuousCycleModel, cycle_id)
            for key, value in values.items():
                setattr(cycle, key, value)

    def set_balance(self, cents: int) -> None:
        """Set the wallet balance.

        Args:
            cents: New balance.
        """
        with Session(self.store.engine) as session, session.begin():
            session.get(BillingCustomerModel, "alice").balance_cents = cents

    def balance(self) -> int:
        """Read the wallet balance.

        Returns:
            Balance cents.
        """
        with Session(self.store.engine) as session:
            return session.get(BillingCustomerModel, "alice").balance_cents

    def payload(self, optimization_id: str) -> dict[str, Any]:
        """Read a run's stored request.

        Args:
            optimization_id: The run.

        Returns:
            The request.
        """
        return self.store.get_job(optimization_id, include_payload=True)["payload"]


# The incumbent repository run's best version: a patch on its pinned commit.
REPO_BEST_PATCH = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
REPO_COMMIT = "a" * 40


def _stage_without_sandbox(payload: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any], SimpleNamespace]:
    """Record an empty setup environment, as staging does after it clones the repository.

    Args:
        payload: The protected repository request.
        **kwargs: Staging options, unused here.

    Returns:
        The request and a stand-in checkout with no files or secrets.
    """
    payload["target"]["repo"]["environment"] = {}
    return payload, SimpleNamespace(
        snapshot=SimpleNamespace(archive=None),
        secrets={},
        box_sources={},
        close_scorers=lambda: None,
        cleanup=lambda: None,
    )


def _incumbent_payload() -> dict[str, Any]:
    """Build a repository run request with inline cases.

    Returns:
        A request body without budget evidence.
    """
    return {
        "name": "Support answers",
        "objective": "Make the tests pass.",
        "recipe": "repo",
        "scorer": {"kind": "python", "metric_code": "def score(repo_path, case=None):\n    return 1.0"},
        "strategy": {"mode": "single", "engine": "gepa"},
        "target": {
            "kind": "repo",
            "repo": {
                "provider": "github",
                "repository": "example/site",
                "branch": "main",
                "commit": REPO_COMMIT,
                "editable_paths": ["src"],
            },
        },
        "cases": [{"input": {"path": f"/page/{index}"}, "expected": None} for index in range(10)],
        "reflection_model_config": {"name": "fixture/text"},
        "max_cost_cents": CYCLE_BUDGET,
    }


def _result(baseline: float, best: float, *, test: int = 2, held_out: bool = True, guard: bool = False) -> dict:
    """Build a finished repository run result.

    Args:
        baseline: Final-run score of the starting version.
        best: Final-run score of the winner.
        test: Held-out test cases in the split.
        held_out: Whether the report used unseen test cases.
        guard: Whether the regression guard kept the starting version.

    Returns:
        A stored result mapping.
    """
    return {
        "optimizer_name": "gepa",
        "strategy_mode": "single",
        "engine_used": "gepa",
        "baseline_score": baseline,
        "best_score": best,
        "best_candidate": REPO_BEST_PATCH,
        "regression_guard_applied": guard,
        "runtime_seconds": 1.0,
        "split_counts": {
            "train": 6,
            "val": 2,
            "test": test,
            "held_out": held_out,
            "selection_split": "val",
            "report_split": "test" if held_out else "val",
        },
    }


def _finish(
    env: _Env, optimization_id: str, status: str = "success", result: dict | None = None, ended: datetime | None = None
) -> None:
    """Mark a run finished with a result.

    Args:
        env: Test environment.
        optimization_id: The run.
        status: Terminal status.
        result: Stored result.
        ended: When it ended, if a test needs the time.
    """
    at = {} if ended is None else {"completed_at": ended.isoformat()}
    env.store.update_job(optimization_id, status=status, result=result, **at)


def _lose_run(env: _Env, optimization_id: str, found: datetime) -> None:
    """Fail a run the way the orphan sweep does after a restart.

    Args:
        env: Test environment.
        optimization_id: The run that the service lost.
        found: When the service came back, which is later than the end of the work.
    """
    env.store.update_job(optimization_id, status="failed", completed_at=found.isoformat(), stop_reason="interrupted")


class _PostgresJobStore(_SQLiteJobStore):
    """The same store in a schema of its own on the local test server."""

    def __init__(self, url: str) -> None:
        """Create the schema and its tables.

        Args:
            url: The test server.
        """
        schema = f"checks_{uuid4().hex[:12]}"
        self._admin = create_engine(url)
        self._drop = text(f"DROP SCHEMA {schema} CASCADE")
        with self._admin.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA {schema}"))
        self._engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        # The embedding tables need the vector extension, which no check uses.
        tables = [table for table in Base.metadata.sorted_tables if not table.name.endswith("_embeddings")]
        Base.metadata.create_all(self._engine, tables=tables)
        self._session_factory = sessionmaker(bind=self._engine)

    def close(self) -> None:
        """Remove the schema."""
        self._engine.dispose()
        with self._admin.begin() as connection:
            connection.execute(self._drop)
        self._admin.dispose()


def _build_app(store: _SQLiteJobStore) -> FastAPI:
    """Serve submissions, continuous and chat schedule routes on one store.

    Args:
        store: The database the routes use.

    Returns:
        The app, without a signed-in user.
    """
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render domain errors with their stable code.

        Args:
            request: The request that failed; not read.
            exc: The domain error to render.

        Returns:
            A JSON response with the error code and params.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    app.include_router(submissions.create_submissions_router(job_store=store))
    app.include_router(create_continuous_router(job_store=store))
    app.include_router(chat_schedule_routes.create_chat_schedules_router(job_store=store))
    return app


class _SharedSQLite:
    """One SQLite store and app for the module; each test starts from an empty database file."""

    def __init__(self, directory: Path) -> None:
        """Create the schema once, and keep the empty file to copy.

        Args:
            directory: Disposable directory of the module.
        """
        self._path = directory / "continuous.db"
        self._empty = directory / "empty.db"
        self.store = _SQLiteJobStore(self._path)
        self.store.engine.dispose()
        self._path.rename(self._empty)
        self._attributes = dict(vars(self.store))
        self.app = _build_app(self.store)

        @event.listens_for(self.store.engine, "connect")
        def _skip_disk_sync(connection: Any, _record: Any) -> None:
            """Leave out the wait for the disk; locks and rollbacks do not change.

            Args:
                connection: The new SQLite connection.
                _record: The pool record; not read.
            """
            connection.execute("PRAGMA synchronous=OFF")

    def reset(self) -> None:
        """Give the next test an empty database and a store without lazy state."""
        self.store.engine.dispose()
        self._path.with_name(f"{self._path.name}-journal").unlink(missing_ok=True)
        # A new file, not an overwrite: a connection that an earlier test leaked keeps the old one.
        self._path.unlink(missing_ok=True)
        shutil.copyfile(self._empty, self._path)
        vars(self.store).clear()
        vars(self.store).update(self._attributes)
        self.app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def shared_sqlite(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_SharedSQLite]:
    """Build the schema and the routes once, because they cost more than most tests.

    Args:
        tmp_path_factory: Gives the directory of the module.

    Yields:
        The shared store and app.
    """
    shared = _SharedSQLite(tmp_path_factory.mktemp("continuous"))
    yield shared
    shared.store.engine.dispose()


@pytest.fixture
def store(request: pytest.FixtureRequest, shared_sqlite: _SharedSQLite) -> Iterator[_SQLiteJobStore]:
    """Give a real store: SQLite, or PostgreSQL when a test asks for it.

    Args:
        request: Names the database.
        shared_sqlite: The SQLite store of the module.

    Yields:
        The store.
    """
    if getattr(request, "param", "sqlite") == "sqlite":
        shared_sqlite.reset()
        yield shared_sqlite.store
        return
    if not _PG:
        pytest.skip("SKYNET_SCHEDULE_TEST_DB_URL is not set")
    postgres = _PostgresJobStore(_PG)
    try:
        yield postgres
    finally:
        postgres.close()


@pytest.fixture
def env(store: _SQLiteJobStore, shared_sqlite: _SharedSQLite, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Env]:
    """Serve submissions, continuous and chat schedule routes on a real store.

    Args:
        store: The database.
        shared_sqlite: The app of the SQLite store.
        monkeypatch: Isolates provider adapters, the model catalog and deployment settings.

    Yields:
        The environment.
    """
    fixture = _Harness(store)
    with Session(store.engine) as session:
        session.add_all(
            BillingCustomerModel(
                username=name, stripe_customer_id=f"fixture-{name}", balance_cents=BALANCE, grant_remaining=0
            )
            for name in ("alice", "bob")
        )
        session.commit()

    def verify(
        gateway: _Gateway, payload: dict[str, Any], *, scope: str, identity: str, unchecked: tuple[str, ...]
    ) -> dict:
        """Run the measured fixture preflight instead of a sandbox.

        Args:
            gateway: The fixture gateway with the measured runtime.
            payload: The run request to check.
            scope: The scope of the check, not used.
            identity: The identity of the check.
            unchecked: The roles with a user image, not used.

        Returns:
            The fixture check result.
        """
        return fixture.verify(gateway.runtime, payload, identity)

    monkeypatch.setattr(preflight_execution, "ModelGateway", _Gateway)
    monkeypatch.setattr(preflight_execution, "bind_protected_sandbox", lambda *args, **kwargs: None)
    monkeypatch.setattr(preflight_execution, "_verify_anything", verify)
    # Staging clones the repository in a sandbox; the fixture preflight stands in for that sandbox.
    monkeypatch.setattr(preflight_execution, "stage_repository", _stage_without_sandbox)
    monkeypatch.setattr(preflight_execution, "check_repository", lambda *args, **kwargs: [])
    monkeypatch.setattr(preflight_execution, "infer_repo_setup", lambda *args, **kwargs: None)
    monkeypatch.setattr(preflight_execution, "bind_repo_scorer", lambda *args, **kwargs: None)
    monkeypatch.setattr(submissions, "validate_blackbox_payload", lambda payload: None)
    monkeypatch.setattr(submissions.settings, "usage_markup", 1.0)
    # These fixtures size budgets in cents to test holds, so the one-lease floor of a run limit stays out of the way.
    monkeypatch.setattr(execution_budgets, "CHUNK_CENTS", 1)
    monkeypatch.setattr(submissions.settings, "worker_enabled", False)
    monkeypatch.setattr(submissions.settings, "submissions_paused", False)
    monkeypatch.setattr(submissions.settings, "max_concurrent_jobs_per_user", 0)
    monkeypatch.setattr(submissions.settings, "rate_limit_submissions_per_minute", 0)
    monkeypatch.setattr(submissions.settings, "openrouter_api_key", SecretStr("fixture-only"))
    monkeypatch.setattr(submissions.settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    app = shared_sqlite.app if store is shared_sqlite.store else _build_app(store)
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(fixture.username, fixture.role, ())
    environment = _Env(fixture, monkeypatch)
    environment.catalog(**CURRENT_MODELS)
    with TestClient(app) as client:
        fixture.client = client
        yield environment


def _incumbent(env: _Env, score: float = INCUMBENT_SCORE, name: str | None = None) -> str:
    """Submit and finish the run a plan is enabled from.

    Args:
        env: Test environment.
        score: The incumbent's saved test score.
        name: Run name; a new name makes a new run instead of replaying an earlier submit.

    Returns:
        The incumbent's optimization id.
    """
    response = env.client.post("/blackbox/run", json={**_incumbent_payload(), **({"name": name} if name else {})})
    assert response.status_code == 201, response.text
    optimization_id = response.json()["optimization_id"]
    _finish(env, optimization_id, result=_result(0.5, score))
    return optimization_id


def _enable(env: _Env, optimization_id: str, **overrides: Any) -> dict[str, Any]:
    """Enable a weekly plan that may switch both models.

    Args:
        env: Test environment.
        optimization_id: The incumbent.
        **overrides: Request field overrides.

    Returns:
        The plan response.
    """
    body = {
        "schedule": WEEKLY,
        "permitted": {"task_model": True, "reflection_model": True},
        "monthly_limit_cents": 100,
        "cycle_budget_cents": CYCLE_BUDGET,
        **overrides,
    }
    response = env.client.post(f"/optimizations/{optimization_id}/continuous", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _due(env: _Env) -> datetime:
    """Return a moment just after the plan's next check.

    Args:
        env: Test environment.

    Returns:
        A sweep time at which the plan is due.
    """
    following = env.plan().next_check_at
    assert following is not None
    return as_utc(following) + timedelta(seconds=1)


def _started(env: _Env, **overrides: Any) -> tuple[str, dict[str, Any], ContinuousCycleModel]:
    """Enable a plan, release a better model and run the check that starts its run.

    Args:
        env: Test environment.
        **overrides: Plan request overrides.

    Returns:
        The incumbent's id, the plan and the optimizing cycle.
    """
    source_id = _incumbent(env)
    plan = _enable(env, source_id, **overrides)
    env.better()
    env.sweep(_due(env))
    cycle = env.cycles()[-1]
    assert cycle.status == "optimizing", cycle.detail_code
    return source_id, plan, cycle


def _refuse_after_charging(env: _Env, code: str, billed: int) -> None:
    """Make a submit create its budget and bill setup usage, then refuse the run.

    Args:
        env: Test environment.
        code: The refusal's error code.
        billed: Cents the preflight bills before it refuses.
    """

    def refuse(payload: Any, **kwargs: Any) -> Any:
        """Create the run's budget as a real preflight does, then refuse it.

        Args:
            payload: The run's request.
            **kwargs: Submission arguments, including the replay key.

        Raises:
            DomainError: Always, with ``code``.
        """
        budget_key = continuous.resolve_submission_replay_keys(
            payload, username="alice", workflow=submissions._BLACKBOX_WORKFLOW, supplied_key=kwargs["idempotency_key"]
        ).budget
        budget = BudgetService(engine=env.store.engine).create("alice", CYCLE_BUDGET, idempotency_key=budget_key)
        with Session(env.store.engine) as session, session.begin():
            session.get(ExecutionBudgetModel, budget.id).billed_cents = billed
        raise DomainError(code, status=409)

    env.monkeypatch.setattr(continuous, "submit_repo_payload", refuse)


def test_enable_inspect_pause_resume_and_next_check(env: _Env) -> None:
    """A successful run enables one plan with a visible next check; pause and resume toggle it.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    state = env.client.get(f"/optimizations/{source_id}/continuous").json()
    assert state == {"plan": None, "eligible": True, "held_out": True}

    before = datetime.now(UTC)
    plan = _enable(env, source_id)
    next_check = datetime.fromisoformat(plan["next_check_at"])
    assert before < next_check <= datetime.now(UTC) + timedelta(days=7)
    assert (next_check.weekday(), next_check.hour, next_check.minute) == (0, 9, 0)
    assert plan["schedule"] == {**WEEKLY, "every": 1, "month_day": 1, "skip": [], "extra": []}
    assert plan["permitted"] == {"task_model": True, "reflection_model": True}
    assert "source" not in plan
    assert "pending_inputs" not in plan
    assert len(plan["upcoming_checks"]) == 3
    assert plan["upcoming_checks"][0] == plan["next_check_at"]
    assert plan["status"] == "active"
    assert plan["usage"] == {
        "month": continuous.month_key(datetime.now(UTC)),
        "limit_cents": 100,
        "committed_cents": 0,
        "resets_at": plan["usage"]["resets_at"],
    }

    again = env.client.post(
        f"/optimizations/{source_id}/continuous",
        json={
            "schedule": DAILY,
            "permitted": {"task_model": True},
            "monthly_limit_cents": 50,
            "cycle_budget_cents": 10,
        },
    )
    assert again.status_code == 409
    assert again.json()["code"] == "continuous.already_enabled"

    paused = env.client.post(f"/continuous/{plan['id']}/pause").json()
    assert (paused["status"], paused["pause_reason"], paused["next_check_at"]) == ("paused", "user", None)
    assert env.sweep(datetime.now(UTC) + timedelta(days=30)) == []

    resumed = env.client.post(f"/continuous/{plan['id']}/resume").json()
    assert (resumed["status"], resumed["pause_reason"]) == ("active", None)
    resumed_at = datetime.fromisoformat(resumed["next_check_at"])
    assert datetime.now(UTC) < resumed_at <= datetime.now(UTC) + timedelta(days=7)
    assert resumed_at.weekday() == 0
    assert env.client.get(f"/optimizations/{source_id}/continuous").json()["plan"]["id"] == plan["id"]


def test_only_a_successful_repository_run_can_enable(env: _Env) -> None:
    """A failed run is not eligible, and a plan needs at least one model switch on.

    Args:
        env: Test environment.
    """
    response = env.client.post("/blackbox/run", json=_incumbent_payload())
    optimization_id = response.json()["optimization_id"]
    _finish(env, optimization_id, status="failed")
    assert env.client.get(f"/optimizations/{optimization_id}/continuous").json()["eligible"] is False
    refused = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={"schedule": WEEKLY, "permitted": {"task_model": True}, "cycle_budget_cents": 10},
    )
    assert refused.status_code == 409
    _finish(env, optimization_id, result=_result(0.5, INCUMBENT_SCORE))
    for permitted in ({}, {"task_model": False, "reflection_model": False}, {"data": True, "models": True}):
        no_switch = env.client.post(
            f"/optimizations/{optimization_id}/continuous",
            json={"schedule": WEEKLY, "permitted": permitted, "cycle_budget_cents": 10},
        )
        assert no_switch.status_code == 422, permitted


def _make_text_target(env: _Env, optimization_id: str) -> None:
    """Rewrite a stored run as a run whose target is a text, not a repository.

    Args:
        env: Test environment.
        optimization_id: The run to rewrite.
    """
    env.store.update_job(
        optimization_id,
        payload={
            "name": "Text run",
            "target": {"kind": "text", "text": "Answer the question."},
            "cases": [{"question": "Q?", "answer": "A"}],
        },
    )


def test_a_run_without_a_repository_cannot_enable_a_plan(env: _Env) -> None:
    """A run whose target is not a repository is never eligible, since a check copies a repository run.

    Args:
        env: Test environment.
    """
    optimization_id = _incumbent(env)
    _make_text_target(env, optimization_id)

    state = env.client.get(f"/optimizations/{optimization_id}/continuous")
    assert state.status_code == 200
    assert state.json()["eligible"] is False
    refused = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={"schedule": WEEKLY, "permitted": {"reflection_model": True}, "cycle_budget_cents": CYCLE_BUDGET},
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "continuous.not_eligible")


@pytest.mark.parametrize(("cycle_budget", "status"), [(budgets.CHUNK_CENTS - 1, 409), (budgets.CHUNK_CENTS, 201)])
def test_a_plan_with_a_run_budget_below_one_lease_is_refused(
    env: _Env, monkeypatch: pytest.MonkeyPatch, cycle_budget: int, status: int
) -> None:
    """Submit refuses a run limit below one lease, so a plan with one would fail every check (SKY-923).

    Args:
        env: Test environment.
        monkeypatch: Restores the real lease.
        cycle_budget: The plan's run budget.
        status: The expected status.
    """
    optimization_id = _incumbent(env)
    monkeypatch.setattr(execution_budgets, "CHUNK_CENTS", budgets.CHUNK_CENTS)

    response = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={"schedule": WEEKLY, "permitted": {"reflection_model": True}, "cycle_budget_cents": cycle_budget},
    )

    assert response.status_code == status, response.text
    if status == 409:
        assert response.json()["code"] == "budget.below_minimum"
        assert response.json()["params"] == {"minimum_total_cents": budgets.CHUNK_CENTS}
        assert env.client.get(f"/optimizations/{optimization_id}/continuous").json()["plan"] is None
    else:
        assert response.json()["cycle_budget_cents"] == budgets.CHUNK_CENTS


def test_a_local_plan_with_a_run_budget_below_one_lease_is_accepted(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A local check's run gets an uncapped budget, so its plan has no lease floor (SKY-923).

    Args:
        env: Test environment.
        monkeypatch: Restores the real lease and turns local mode on.
    """
    optimization_id = _incumbent(env)
    monkeypatch.setattr(execution_budgets, "CHUNK_CENTS", budgets.CHUNK_CENTS)
    monkeypatch.setattr(submissions.settings, "local_mode", True)

    enabled = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={
            "schedule": WEEKLY,
            "permitted": {"reflection_model": True},
            "cycle_budget_cents": budgets.CHUNK_CENTS - 1,
        },
    )

    assert enabled.status_code == 201, enabled.text
    assert enabled.json()["cycle_budget_cents"] == budgets.CHUNK_CENTS - 1


def test_a_better_model_starts_one_run_on_the_incumbents_exact_request(env: _Env) -> None:
    """A better model starts one funded run: the incumbent's request and cases, with only the models swapped.

    Args:
        env: Test environment.
    """
    source_id, _, cycle = _started(env)

    assert cycle.changes == ["reflection_model"]
    assert cycle.detail_code == "continuous.run_started"
    assert cycle.snapshot["compared_against"] == source_id
    assert cycle.snapshot["new_models"] == {"reflection_model": {"name": "fixture/strong", "byok_provider": None}}
    incumbent, payload = env.payload(source_id), env.payload(cycle.optimization_id)
    assert cycle.snapshot["old_models"] == {"reflection_model": "fixture/text"}
    assert payload["reflection_model_config"]["name"] == "fixture/strong"
    for key in ("objective", "scorer", "strategy", "target", "seed", "cases"):
        assert payload[key] == incumbent[key], key
    assert continuous.held_out_fingerprint(payload) == continuous.held_out_fingerprint(incumbent) is not None
    assert payload["preflight_id"]
    job = env.store.get_job(cycle.optimization_id, include_payload=False)
    assert BudgetService(engine=env.store.engine).get(job["execution_budget_id"], "alice").total_cents == CYCLE_BUDGET
    assert cycle.execution_budget_id == job["execution_budget_id"]
    assert env.count(JobModel) == 2


def test_an_incumbent_with_the_retired_stop_score_still_starts_a_cycle(env: _Env) -> None:
    """A run stored with ``budget.stop_at_score`` still starts a check; the new request drops the key (SKY-691).

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    stored = env.payload(source_id)
    env.store.update_job(source_id, payload={**stored, "budget": {**stored["budget"], "stop_at_score": 0.9}})
    _enable(env, source_id)
    env.better()
    env.sweep(_due(env))

    cycle = env.cycles()[-1]
    assert cycle.status == "optimizing", cycle.detail_code
    assert "stop_at_score" not in env.payload(cycle.optimization_id)["budget"]


@pytest.mark.parametrize("value", [0.9, None])
def test_a_new_run_with_the_retired_stop_score_is_refused(env: _Env, value: float | None) -> None:
    """``/blackbox/run`` refuses ``budget.stop_at_score``, also as null, and names ``[outcome] target`` (SKY-691).

    Args:
        env: Test environment.
        value: The ``stop_at_score`` value that the run sends.
    """
    response = env.client.post("/blackbox/run", json={**_incumbent_payload(), "budget": {"stop_at_score": value}})

    assert response.status_code == 422
    assert "[outcome] target" in response.text


@pytest.mark.parametrize(
    "models",
    [
        # Rated higher, but priced higher.
        {"pricier": (60.0, 2e-6)},
        # Cheaper, but rated lower.
        {"weaker": (30.0, 5e-7)},
        # Rated the same.
        {"equal": (40.0, 1e-6)},
        # No rating, or no price, so nothing to compare.
        {"unrated": (None, 1e-6)},
        {"unpriced": (90.0, None)},
    ],
)
def test_no_better_model_starts_no_run_and_cannot_be_rerun(env: _Env, models: dict) -> None:
    """With no better model the check is a visible skip that starts nothing, charges nothing and offers no rerun.

    Args:
        env: Test environment.
        models: Catalog models that are not better, as ``{name: (rating, price)}``.
    """
    source_id = _incumbent(env)
    plan = _enable(env, source_id)
    env.catalog(**CURRENT_MODELS, **models)
    jobs_before = env.count(JobModel)
    budgets_before = env.count(ExecutionBudgetModel)
    balance_before = env.balance()

    env.sweep(_due(env))

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code, cycle.optimization_id) == ("skipped", "continuous.skip_unchanged", None)
    assert (cycle.execution_budget_id, cycle.spent_cents) == (None, None)
    assert env.count(JobModel) == jobs_before
    assert env.count(ExecutionBudgetModel) == budgets_before
    assert env.balance() == balance_before
    state = env.client.get(f"/optimizations/{source_id}/continuous").json()["plan"]
    assert state["cycles"] == []
    assert env.client.post(f"/continuous/{plan['id']}/rerun").status_code in {404, 405}
    assert env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/rerun").status_code in {404, 405}


def test_a_current_model_missing_its_rating_or_price_is_never_switched(env: _Env) -> None:
    """A current model the catalog cannot rate or price has nothing to compare with, so nothing beats it.

    Args:
        env: Test environment.
    """
    _incumbent_id = _incumbent(env)
    _enable(env, _incumbent_id)
    env.catalog(task=(None, 1e-6), text=(40.0, None), strong=(90.0, 1e-7))

    env.sweep(_due(env))

    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"


@pytest.mark.parametrize(
    ("price_in", "price_out"),
    [
        # Cheaper for input, dearer for output.
        (5e-7, 2e-6),
        # Cheaper for output, dearer for input.
        (2e-6, 5e-7),
    ],
)
def test_a_price_that_rises_on_one_side_is_not_better(env: _Env, price_in: float, price_out: float) -> None:
    """A model must cost no more for input and for output; a higher price on either side rules it out.

    Args:
        env: Test environment.
        price_in: The new model's input price per token.
        price_out: The new model's output price per token.
    """
    entries = [
        CatalogModel(
            value=f"fixture/{name}",
            label=name,
            provider="fixture",
            available=True,
            intelligence_index=score,
            input_cost_per_token=price_in,
            output_cost_per_token=price_out,
        )
        for name, score, price_in, price_out in (
            ("task", 40.0, 1e-6, 1e-6),
            ("text", 40.0, 1e-6, 1e-6),
            ("lopsided", 90.0, price_in, price_out),
        )
    ]
    env.monkeypatch.setattr(
        continuous, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=entries)
    )
    _enable(env, _incumbent(env))

    env.sweep(_due(env))

    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"


def test_the_highest_rated_qualifying_model_is_tried(env: _Env) -> None:
    """Of the models that qualify, the highest-rated one is tried, even when a cheaper one also qualifies.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), permitted={"reflection_model": True})
    env.catalog(**CURRENT_MODELS, cheap=(50.0, 5e-7), best=(55.0, 1e-6), pricey=(90.0, 3e-6))

    env.sweep(_due(env))

    [cycle] = env.cycles()
    assert env.payload(cycle.optimization_id)["reflection_model_config"]["name"] == "fixture/best"


def test_only_switched_on_roles_change(env: _Env) -> None:
    """A repository run has no task model, so only the reflection model changes, even with both switches on.

    Args:
        env: Test environment.
    """
    _, _, cycle = _started(env)

    payload = env.payload(cycle.optimization_id)
    assert cycle.changes == ["reflection_model"]
    assert payload.get("task_model_config") is None
    assert payload["reflection_model_config"]["name"] == "fixture/strong"


def test_an_old_plan_with_the_models_switch_tries_a_better_model(env: _Env) -> None:
    """A plan saved with the old ``models`` switch on may switch both roles, before and after the migration.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.edit_plan(permitted={"data": True, "models": True, "optimizers": False})
    plan = env.client.get(f"/optimizations/{env.plan().source_optimization_id}/continuous").json()["plan"]
    assert plan["permitted"] == {"task_model": True, "reflection_model": True}
    env.better()

    env.sweep(_due(env))

    [cycle] = env.cycles()
    assert (cycle.status, cycle.changes) == ("optimizing", ["reflection_model"])


def test_an_old_plan_without_the_models_switch_stays_skipped(env: _Env) -> None:
    """A plan saved with only the removed data and optimizer switches has no model switch on, so it never runs.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.edit_plan(permitted={"data": True, "models": False, "optimizers": True})
    env.better()

    env.sweep(_due(env))

    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"
    plan = env.client.get(f"/optimizations/{env.plan().source_optimization_id}/continuous").json()["plan"]
    assert plan["permitted"] == {"task_model": False, "reflection_model": False}


def _load_switches_migration() -> Any:
    """Load the migration that rewrites old plan switches from its file.

    Returns:
        The imported migration module.
    """
    path = Path(__file__).resolve().parents[3] / "alembic/versions/d2a8f4c6e1b9_split_continuous_model_switch.py"
    spec = importlib.util.spec_from_file_location("split_continuous_model_switch", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_switch_migration_rewrites_only_old_plans_and_can_run_twice() -> None:
    """Old ``models`` switches become both role switches; new and empty rows stay as they are."""
    migration = _load_switches_migration()
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    plans = Table("continuous_plans", metadata, Column("id", String(36), primary_key=True), Column("permitted", JSON))
    metadata.create_all(engine)
    rows = {
        "old-on": {"data": True, "models": True, "optimizers": False},
        "old-off": {"data": True, "models": False, "optimizers": True},
        "new": {"task_model": True, "reflection_model": False},
        "empty": {},
    }
    with engine.begin() as connection:
        connection.execute(plans.insert(), [{"id": key, "permitted": value} for key, value in rows.items()])
        for _ in range(2):
            with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
                migration.upgrade()
        stored = dict(connection.execute(select(plans.c.id, plans.c.permitted)).all())
    assert stored == {
        "old-on": {"task_model": True, "reflection_model": True},
        "old-off": {"task_model": False, "reflection_model": False},
        "new": {"task_model": True, "reflection_model": False},
        "empty": {},
    }


@_both_databases
def test_overlapping_sweeps_and_retries_create_one_cycle_and_one_spend(env: _Env) -> None:
    """Parallel workers and a retried check produce one cycle, one run and one budget.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.better()
    jobs_before = env.count(JobModel)
    budgets_before = env.count(ExecutionBudgetModel)
    now = _due(env)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: env.sweep(now), range(4)))
    env.sweep(now)

    [cycle] = env.cycles()
    assert env.count(JobModel) == jobs_before + 1
    assert env.count(ExecutionBudgetModel) == budgets_before + 1

    # A worker that died after submitting leaves the check in ``checking``;
    # the takeover replays the same run and budget instead of a second one.
    # Its own reservation must not make the wallet look short and pause the plan,
    # and an even better model released meanwhile must not relabel what that run used.
    env.set_balance(0)
    env.catalog(**CURRENT_MODELS, strong=(60.0, 1e-6), stronger=(70.0, 1e-6))
    env.edit_cycle(cycle.id, status="checking", optimization_id=None, lease_until=now - timedelta(seconds=1))
    env.sweep(now)
    [retried] = env.cycles()
    assert (retried.status, retried.optimization_id) == ("optimizing", cycle.optimization_id)
    assert retried.snapshot == cycle.snapshot
    assert env.plan().status == "active"
    assert env.count(JobModel) == jobs_before + 1
    assert env.count(ExecutionBudgetModel) == budgets_before + 1


def test_check_waits_while_a_cycle_runs_or_awaits_review(env: _Env) -> None:
    """A new check does not start a second run while one is active or unreviewed.

    Args:
        env: Test environment.
    """
    _, _, first = _started(env)
    env.sweep(_due(env))
    first, second = env.cycles()
    assert (second.status, second.detail_code) == ("skipped", "continuous.skip_busy")
    _finish(env, first.optimization_id, result=_result(0.5, 0.8))
    env.sweep(_due(env))
    first, second, third = env.cycles()
    assert first.status == "awaiting_review"
    assert (third.status, third.detail_code) == ("skipped", "continuous.skip_review_pending")


def test_a_spent_allowance_refuses_the_run_and_rollover_keeps_history(env: _Env) -> None:
    """A spent allowance starts no paid work; the next month does again, and every record stays.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, monthly_limit_cents=CYCLE_BUDGET, cycle_budget_cents=CYCLE_BUDGET)
    env.better()
    october = datetime(2026, 10, 20, tzinfo=UTC)
    env.edit_plan(next_check_at=october)
    env.sweep(october + timedelta(seconds=1))
    [first] = env.cycles()
    assert first.month == "2026-10"
    budget_before = BudgetService(engine=env.store.engine).get(first.execution_budget_id, "alice")
    _finish(env, first.optimization_id, status="failed", ended=october + timedelta(seconds=2))
    env.sweep(october + timedelta(seconds=2))
    env.edit_cycle(first.id, spent_cents=CYCLE_BUDGET)

    env.edit_plan(next_check_at=october + timedelta(days=5))
    jobs_before = env.count(JobModel)
    env.sweep(october + timedelta(days=5, seconds=1))
    plan = env.plan()
    assert (plan.status, plan.pause_reason) == ("active", None)
    assert env.cycles()[-1].detail_code == "continuous.paused_allowance"
    assert env.count(JobModel) == jobs_before

    # The sweep takes a given time, but a check closes at the real one.
    env.edit_cycle(env.cycles()[-1].id, updated_at=october + timedelta(days=5, seconds=1))
    balance_before = env.balance()
    november = datetime(2026, 11, 3, tzinfo=UTC)
    env.edit_plan(next_check_at=november)
    env.sweep(november + timedelta(seconds=1))
    plan = env.plan()
    assert (plan.status, plan.pause_reason) == ("active", None)
    cycles = env.cycles()
    assert [c.month for c in cycles] == ["2026-10", "2026-10", "2026-11"]
    assert cycles[0].spent_cents == CYCLE_BUDGET
    assert cycles[-1].status == "optimizing"
    assert env.count(JobModel) == jobs_before + 1
    budget_after = BudgetService(engine=env.store.engine).get(first.execution_budget_id, "alice")
    assert budget_after.total_cents == budget_before.total_cents
    assert budget_after.billed_cents == budget_before.billed_cents
    assert env.balance() <= balance_before


def test_a_paused_plan_with_no_better_model_resumes_from_a_system_pause(env: _Env) -> None:
    """A check that finds no better model costs nothing, so an allowance pause lifts once the allowance has room.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.edit_plan(status="paused", pause_reason="allowance")

    env.sweep(_due(env))

    plan = env.plan()
    assert (plan.status, plan.pause_reason) == ("active", None)
    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"


def test_a_finished_cycle_counts_usage_still_awaiting_reconciliation(env: _Env) -> None:
    """A finished cycle's held coverage stays in the allowance until it settles, not just what it billed.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, monthly_limit_cents=CYCLE_BUDGET + 1, cycle_budget_cents=CYCLE_BUDGET)
    env.better()
    october = datetime(2026, 10, 20, tzinfo=UTC)
    env.edit_plan(next_check_at=october)
    env.sweep(october + timedelta(seconds=1))
    [first] = env.cycles()
    _finish(env, first.optimization_id, status="failed", ended=october + timedelta(seconds=2))
    continuous.review_cycle(env.store, first.id)
    # Usage the run reported but billing has not settled yet keeps its wallet hold after the run ends.
    with Session(env.store.engine) as session, session.begin():
        budget = session.get(ExecutionBudgetModel, first.execution_budget_id)
        budget.wallet_reserved_units += CYCLE_BUDGET * CENT_SCALE
        held = budget.billed_cents + budget_wallet_hold(budget)
    [first] = env.cycles()
    assert held > (first.spent_cents or 0)

    with Session(env.store.engine) as session:
        assert continuous.month_committed(session, env.plan(), first.month) == held

    env.edit_plan(next_check_at=october + timedelta(days=5))
    env.sweep(october + timedelta(days=5, seconds=1))
    assert env.cycles()[-1].detail_code == "continuous.paused_allowance"


def test_a_pending_review_stays_visible_past_the_history_window(env: _Env) -> None:
    """A candidate waiting for approval is returned even after many newer checks.

    Args:
        env: Test environment.
    """
    source_id, _, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    continuous.review_cycle(env.store, cycle.id)
    plan_id = env.plan().id
    later = datetime.now(UTC) + timedelta(minutes=1)
    with Session(env.store.engine) as session, session.begin():
        session.add_all(
            ContinuousCycleModel(
                plan_id=plan_id,
                slot=f"later-{index}",
                month=cycle.month,
                status="failed",
                detail_code="continuous.run_failed",
                created_at=later + timedelta(minutes=index),
            )
            for index in range(_HISTORY_LIMIT)
        )

    cycles = env.client.get(f"/optimizations/{source_id}/continuous").json()["plan"]["cycles"]

    assert len(cycles) == _HISTORY_LIMIT + 1
    assert (cycles[-1]["id"], cycles[-1]["status"]) == (cycle.id, "awaiting_review")


def test_skipped_checks_never_push_runs_out_of_the_history(env: _Env) -> None:
    """Most checks find no better model; the history lists runs only, so skips cannot crowd them out.

    Args:
        env: Test environment.
    """
    source_id, _, cycle = _started(env)
    plan_id = env.plan().id
    later = datetime.now(UTC) + timedelta(minutes=1)
    with Session(env.store.engine) as session, session.begin():
        session.add_all(
            ContinuousCycleModel(
                plan_id=plan_id,
                slot=f"later-{index}",
                month=cycle.month,
                status="skipped",
                detail_code="continuous.skip_unchanged",
                created_at=later + timedelta(minutes=index),
            )
            for index in range(_HISTORY_LIMIT)
        )

    cycles = env.client.get(f"/optimizations/{source_id}/continuous").json()["plan"]["cycles"]

    assert [c["id"] for c in cycles] == [cycle.id]


def test_rollover_never_resumes_a_user_pause(env: _Env) -> None:
    """A new month leaves a customer's pause in place.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    plan = _enable(env, source_id)
    env.client.post(f"/continuous/{plan['id']}/pause")
    env.better()
    november = datetime(2026, 11, 3, tzinfo=UTC)
    env.edit_plan(next_check_at=november)
    jobs_before = env.count(JobModel)
    env.sweep(november + timedelta(seconds=1))
    current = env.plan()
    assert (current.status, current.pause_reason) == ("paused", "user")
    assert env.cycles()[-1].detail_code == "continuous.skip_paused"
    assert env.count(JobModel) == jobs_before


def test_an_empty_wallet_refuses_the_run_and_the_next_check_tries_again(env: _Env) -> None:
    """An empty wallet starts no paid work and is never topped up; with credit the next check runs.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.set_balance(5)
    env.better()
    jobs_before = env.count(JobModel)
    env.sweep(_due(env))
    plan = env.plan()
    assert (plan.status, plan.pause_reason) == ("active", None)
    assert env.cycles()[-1].detail_code == "continuous.paused_funds"
    assert env.count(JobModel) == jobs_before
    assert env.balance() == 5

    env.set_balance(BALANCE)
    env.sweep(_due(env))
    assert env.cycles()[-1].status == "optimizing"


@pytest.mark.parametrize(
    ("result", "status", "code"),
    [
        (_result(0.6, 0.5), "regressed", "continuous.review_regressed"),
        (_result(0.6, INCUMBENT_SCORE), "regressed", "continuous.review_regressed"),
        (_result(0.6, 0.9, test=3, held_out=False), "regressed", "continuous.review_not_held_out"),
        (_result(0.6, 0.9, test=0, held_out=False), "regressed", "continuous.review_not_held_out"),
        (_result(0.6, 0.705), "regressed", "continuous.review_within_margin"),
        (_result(0.6, 0.7099), "regressed", "continuous.review_within_margin"),
        (_result(0.6, 0.71), "awaiting_review", "continuous.review_ready"),
        (_result(0.6, 0.9), "awaiting_review", "continuous.review_ready"),
        # The guard kept the old prompt, but it scored higher on the new model, which is the change under test.
        (_result(0.6, 0.9, guard=True), "awaiting_review", "continuous.review_ready"),
    ],
)
def test_review_compares_with_the_incumbents_saved_test_score(env: _Env, result: dict, status: str, code: str) -> None:
    """Only a run that beats the incumbent's saved test score by the margin, on the same test cases, waits for review.

    Args:
        env: Test environment.
        result: The candidate run's result.
        status: The expected cycle status.
        code: The expected detail code.
    """
    source_id, plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=result)

    continuous.review_cycle(env.store, cycle.id)

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == (status, code)
    assert (cycle.incumbent_score, cycle.candidate_score) == (INCUMBENT_SCORE, result["best_score"])
    assert env.plan().incumbent_optimization_id == source_id
    approve = env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/approve")
    if status == "regressed":
        assert approve.status_code == 409
        assert env.plan().incumbent_optimization_id == source_id
    else:
        assert approve.status_code == 200, approve.text
        assert env.plan().incumbent_optimization_id == cycle.optimization_id


def test_a_gain_of_exactly_the_margin_is_reviewable(env: _Env) -> None:
    """A gain of exactly 0.01 wins, though 0.57 - 0.56 is a hair under 0.01 in floating point.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env, 0.56))
    env.better()
    env.sweep(_due(env))
    [cycle] = env.cycles()
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.57))

    continuous.review_cycle(env.store, cycle.id)

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("awaiting_review", "continuous.review_ready")


def test_a_model_that_loses_is_not_tried_again_and_the_next_best_gets_its_turn(env: _Env) -> None:
    """A compared loss marks the model tried, so the next check picks the next best model instead.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, permitted={"reflection_model": True})
    env.catalog(**CURRENT_MODELS, middle=(50.0, 1e-6), strong=(60.0, 1e-6))
    env.sweep(_due(env))
    [first] = env.cycles()
    assert env.payload(first.optimization_id)["reflection_model_config"]["name"] == "fixture/strong"
    _finish(env, first.optimization_id, result=_result(0.8, 0.5))
    env.sweep(_due(env) - timedelta(days=1))
    assert env.plan().baseline_snapshot == {
        "incumbent": source_id,
        "tried_models": ["reflection_model:fixture/strong"],
    }

    env.sweep(_due(env))
    latest = env.cycles()[-1]
    assert latest.status == "optimizing"
    assert env.payload(latest.optimization_id)["reflection_model_config"]["name"] == "fixture/middle"
    _finish(env, latest.optimization_id, result=_result(0.8, 0.705))
    env.sweep(_due(env) - timedelta(days=1))

    jobs = env.count(JobModel)
    env.sweep(_due(env))
    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"
    assert env.count(JobModel) == jobs


def test_a_failed_run_keeps_the_incumbent_and_leaves_its_model_untried(env: _Env) -> None:
    """A failed run (a provider outage) never replaces the incumbent, and the same model runs again next check.

    Args:
        env: Test environment.
    """
    source_id, _, cycle = _started(env)
    baseline = env.plan().baseline_snapshot
    _finish(env, cycle.optimization_id, status="failed")
    env.sweep(_due(env) - timedelta(days=1))
    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("failed", "continuous.run_failed")
    assert env.plan().incumbent_optimization_id == source_id
    assert env.plan().baseline_snapshot == baseline

    env.sweep(_due(env))

    latest = env.cycles()[-1]
    assert latest.status == "optimizing"
    assert env.payload(latest.optimization_id)["reflection_model_config"]["name"] == "fixture/strong"


def test_a_run_on_other_test_cases_is_unscored_and_leaves_its_model_untried(env: _Env) -> None:
    """A run whose test cases differ from the incumbent's cannot be compared, so its model is tried again.

    Args:
        env: Test environment.
    """
    _, plan, cycle = _started(env)
    with Session(env.store.engine) as session, session.begin():
        job = session.get(JobModel, cycle.optimization_id)
        payload = dict(job.payload)
        payload["cases"] = [{**case, "expected": {"answer": "Z"}} for case in payload["cases"]]
        job.payload = payload
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))

    env.sweep(_due(env) - timedelta(days=1))

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("failed", "continuous.review_unscored")
    assert env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/approve").status_code == 409
    assert env.plan().baseline_snapshot["tried_models"] == []
    env.sweep(_due(env))
    latest = env.cycles()[-1]
    assert latest.status == "optimizing"
    assert env.payload(latest.optimization_id)["reflection_model_config"]["name"] == "fixture/strong"


def test_a_better_model_waits_for_explicit_approval_and_a_rejection_keeps_the_incumbent(env: _Env) -> None:
    """A winning run only offers a review; rejecting it keeps the incumbent and its model counts as tried.

    Args:
        env: Test environment.
    """
    source_id, plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    env.sweep(_due(env) - timedelta(days=1))
    assert env.cycles()[0].status == "awaiting_review"
    assert env.plan().incumbent_optimization_id == source_id

    rejected = env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/reject")
    assert rejected.status_code == 200
    assert env.cycles()[0].status == "rejected"
    assert env.plan().incumbent_optimization_id == source_id
    assert env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/approve").status_code == 409

    jobs = env.count(JobModel)
    env.sweep(_due(env))
    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"
    assert env.count(JobModel) == jobs


def test_approval_makes_the_new_run_current_and_later_checks_start_from_its_models(env: _Env) -> None:
    """After approval the new run is the incumbent, and later checks compare against its models and score.

    Args:
        env: Test environment.
    """
    _, plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    env.sweep(_due(env) - timedelta(days=1))

    approved = env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/approve")

    assert approved.status_code == 200, approved.text
    assert approved.json()["incumbent_optimization_id"] == cycle.optimization_id
    assert env.plan().baseline_snapshot == {"incumbent": cycle.optimization_id, "tried_models": []}
    jobs = env.count(JobModel)
    env.sweep(_due(env))
    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"
    assert env.count(JobModel) == jobs

    env.catalog(**CURRENT_MODELS, strong=(60.0, 1e-6), stronger=(70.0, 1e-6))
    env.sweep(_due(env))
    latest = env.cycles()[-1]
    assert latest.snapshot["compared_against"] == cycle.optimization_id
    assert latest.snapshot["old_models"] == {"reflection_model": "fixture/strong"}
    assert env.payload(latest.optimization_id)["reflection_model_config"]["name"] == "fixture/stronger"
    _finish(env, latest.optimization_id, result=_result(0.5, 0.905))
    env.sweep(_due(env) - timedelta(days=1))
    latest = env.cycles()[-1]
    assert (latest.status, latest.incumbent_score) == ("regressed", 0.9)


def test_pending_setup_usage_retries_the_same_check(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A check whose setup usage awaits confirmation stays claimed and later replays the same budget.

    Args:
        env: Test environment.
        monkeypatch: Restores the real submit.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.better()
    budgets_before = env.count(ExecutionBudgetModel)
    submit = continuous.submit_repo_payload
    _refuse_after_charging(env, "budget.pending", 2)
    now = _due(env)
    env.sweep(now)
    [cycle] = env.cycles()
    assert (cycle.status, cycle.optimization_id) == ("checking", None)
    assert cycle.lease_until is not None
    assert cycle.started_at is None
    assert cycle.execution_budget_id is not None
    assert cycle.detail_params["attempts"] == 0

    monkeypatch.setattr(continuous, "submit_repo_payload", submit)
    again = now + continuous.CYCLE_LEASE + timedelta(seconds=1)
    env.sweep(again)
    [retried] = env.cycles()
    assert retried.id == cycle.id
    assert retried.status == "optimizing"
    assert retried.execution_budget_id == cycle.execution_budget_id
    assert env.count(ExecutionBudgetModel) == budgets_before + 1
    # The run starts at the retry, so the hourly limit counts it from then.
    assert _starts(env) == [("schedule", again)]


def test_a_pending_retry_after_a_catalog_change_keeps_its_first_models_and_budget(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retried check replays the models it first chose, so its key meets the same request and budget.

    Args:
        env: Test environment.
        monkeypatch: Restores the real submit.
    """
    _enable(env, _incumbent(env))
    env.better()
    submit = continuous.submit_repo_payload
    _refuse_after_charging(env, "budget.pending", 2)
    now = _due(env)
    env.sweep(now)
    [cycle] = env.cycles()
    first_old = {"reflection_model": "fixture/first-reflection"}
    env.edit_cycle(cycle.id, snapshot={**cycle.snapshot, "old_models": first_old})
    env.catalog(**CURRENT_MODELS, strong=(60.0, 1e-6), stronger=(70.0, 1e-6))

    monkeypatch.setattr(continuous, "submit_repo_payload", submit)
    env.sweep(now + continuous.CYCLE_LEASE + timedelta(seconds=1))

    [retried] = env.cycles()
    assert (retried.id, retried.status) == (cycle.id, "optimizing")
    assert retried.snapshot["budget_key"] == cycle.snapshot["budget_key"]
    assert retried.snapshot["old_models"] == first_old
    assert retried.execution_budget_id == cycle.execution_budget_id
    assert env.payload(retried.optimization_id)["reflection_model_config"]["name"] == "fixture/strong"


@pytest.mark.parametrize("lacking", ["absent", None, {}])
def test_a_retry_naming_a_role_the_incumbent_lacks_fails_instead_of_sticking(
    env: _Env, monkeypatch: pytest.MonkeyPatch, lacking: str | dict | None
) -> None:
    """A retry whose saved models name a role the incumbent lacks fails with a reason, not a crash.

    Args:
        env: Test environment.
        monkeypatch: Restores the real submit.
        lacking: The incumbent's reflection model block; ``"absent"`` removes the key.
    """
    incumbent_id = _incumbent(env)
    _enable(env, incumbent_id)
    env.better()
    submit = continuous.submit_repo_payload
    _refuse_after_charging(env, "budget.pending", 2)
    now = _due(env)
    env.sweep(now)
    [cycle] = env.cycles()
    env.edit_cycle(cycle.id, snapshot={k: v for k, v in cycle.snapshot.items() if k != "old_models"})
    payload = {**env.payload(incumbent_id), "reflection_model_config": lacking}
    if lacking == "absent":
        del payload["reflection_model_config"]
    env.store.update_job(incumbent_id, payload=payload)

    monkeypatch.setattr(continuous, "submit_repo_payload", submit)
    env.sweep(now + continuous.CYCLE_LEASE + timedelta(seconds=1))

    [retried] = env.cycles()
    assert (retried.id, retried.status, retried.detail_code) == (cycle.id, "failed", "continuous.run_rejected")
    assert retried.detail_params == {"reason": "the incumbent has no reflection_model"}


def test_a_crashed_check_never_takes_another_users_budget_with_its_key(env: _Env) -> None:
    """Crash recovery finds the check's budget by its key among the owner's budgets only.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    [(claimed, token)] = continuous._claim_due(env.store.engine, _due(env))
    env.edit_cycle(claimed, snapshot={"budget_key": "shared-key"})
    BudgetService(engine=env.store.engine).create("bob", CYCLE_BUDGET, idempotency_key="shared-key")

    continuous.process_cycle(env.store, claimed, token)

    [cycle] = env.cycles()
    assert (cycle.status, cycle.execution_budget_id) == ("skipped", None)


def test_the_new_run_inlines_the_cases_instead_of_a_staged_upload(env: _Env) -> None:
    """A run copied from one that also named a staged upload is sent with the cases inline and no upload.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    payload = env.payload(source_id)
    env.store.update_job(source_id, payload={**payload, "staged_dataset_id": "gone"})
    _enable(env, source_id)
    env.better()
    submit = continuous.submit_repo_payload
    sent: list[Any] = []

    def record(request: Any, **kwargs: Any) -> Any:
        """Keep the request the check sends, then submit it.

        Args:
            request: The run's request.
            **kwargs: Submission arguments.

        Returns:
            The submission response.
        """
        sent.append(request.staged_dataset_id)
        return submit(request, **kwargs)

    env.monkeypatch.setattr(continuous, "submit_repo_payload", record)

    env.sweep(_due(env))

    assert sent == [None]
    [cycle] = env.cycles()
    assert cycle.status == "optimizing", cycle.detail_code
    copied = env.payload(cycle.optimization_id)
    assert copied.get("staged_dataset_id") is None
    assert copied["cases"] == payload["cases"]


def test_an_unavailable_hosted_model_is_never_chosen(env: _Env) -> None:
    """A better hosted model the catalog marks unavailable is not tried.

    Args:
        env: Test environment.
    """
    entries = [
        CatalogModel(
            value=f"fixture/{name}",
            label=name,
            provider="fixture",
            available=available,
            intelligence_index=score,
            input_cost_per_token=1e-6,
            output_cost_per_token=1e-6,
        )
        for name, score, available in (("task", 40.0, True), ("text", 40.0, True), ("strong", 90.0, False))
    ]
    env.monkeypatch.setattr(
        continuous, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=entries)
    )
    _enable(env, _incumbent(env))

    env.sweep(_due(env))

    assert env.cycles()[-1].detail_code == "continuous.skip_unchanged"


def test_a_cycle_of_another_plan_cannot_be_reviewed_through_this_plan(env: _Env) -> None:
    """Approve and reject refuse a cycle that belongs to another plan, the owner's own or another user's.

    Args:
        env: Test environment.
    """
    _, plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    env.sweep(_due(env) - timedelta(days=1))
    other = _enable(env, _incumbent(env, name="Other answers"))
    env.harness.username = "bob"
    bobs = _enable(env, _incumbent(env, name="Bob answers"))
    for action in ("approve", "reject"):
        assert env.client.post(f"/continuous/{bobs['id']}/cycles/{cycle.id}/{action}").status_code == 409
    env.harness.username = "alice"
    for action in ("approve", "reject"):
        assert env.client.post(f"/continuous/{other['id']}/cycles/{cycle.id}/{action}").status_code == 409

    assert env.cycles()[0].status == "awaiting_review"
    with Session(env.store.engine) as session:
        incumbents = {
            row.id: row.incumbent_optimization_id for row in session.scalars(select(ContinuousPlanModel)).all()
        }
    assert cycle.optimization_id not in incumbents.values()
    assert plan["id"] in incumbents


def test_a_pending_retry_at_the_allowance_edge_is_not_paused(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A retried check that already holds its budget does not need a second cycle budget of allowance.

    Args:
        env: Test environment.
        monkeypatch: Restores the real submit.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, monthly_limit_cents=CYCLE_BUDGET, cycle_budget_cents=CYCLE_BUDGET)
    env.better()
    submit = continuous.submit_repo_payload
    _refuse_after_charging(env, "budget.pending", 2)
    now = _due(env)
    env.sweep(now)
    [cycle] = env.cycles()
    assert cycle.execution_budget_id is not None

    monkeypatch.setattr(continuous, "submit_repo_payload", submit)
    env.sweep(now + continuous.CYCLE_LEASE + timedelta(seconds=1))
    [retried] = env.cycles()
    assert (retried.id, retried.status) == (cycle.id, "optimizing")
    plan = env.plan()
    assert (plan.status, plan.pause_reason) == ("active", None)


def test_a_refused_preflight_counts_its_charge_toward_the_monthly_limit(env: _Env) -> None:
    """A run refused after its preflight billed setup usage keeps that budget, and the allowance counts it.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, monthly_limit_cents=CYCLE_BUDGET * 2, cycle_budget_cents=CYCLE_BUDGET)
    env.better()
    _refuse_after_charging(env, "submission.validation_failed", 3)

    env.sweep(_due(env))

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("failed", "continuous.run_rejected")
    assert cycle.execution_budget_id is not None
    assert cycle.spent_cents == 3
    with Session(env.store.engine) as session:
        assert continuous.month_committed(session, env.plan(), cycle.month) >= 3


def test_a_refused_run_for_funds_keeps_its_charge(env: _Env) -> None:
    """A run refused for funds leaves the plan active and still records what its preflight billed.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.better()
    _refuse_after_charging(env, "billing.insufficient_funds", 4)

    env.sweep(_due(env))

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code, cycle.spent_cents) == ("paused", "continuous.paused_funds", 4)
    assert (env.plan().status, env.plan().pause_reason) == ("active", None)


def test_a_deleted_incumbent_fails_the_cycle_without_wedging_the_plan(env: _Env) -> None:
    """A check whose incumbent run is gone records why instead of staying in ``checking``.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.better()
    env.store.delete_job(source_id)

    env.sweep(_due(env))
    env.sweep(_due(env))

    cycles = env.cycles()
    assert [cycle.status for cycle in cycles] == ["failed", "failed"]
    assert cycles[0].detail_params["reason"] == "the incumbent run was deleted"


def test_other_users_cannot_read_or_change_a_plan(env: _Env) -> None:
    """A plan, its checks and its run stay private to the owner on every route.

    Args:
        env: Test environment.
    """
    source_id, plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    env.sweep(_due(env) - timedelta(days=1))
    env.harness.username = "bob"
    assert env.client.get(f"/optimizations/{source_id}/continuous").status_code == 404
    assert env.client.get(f"/optimizations/{cycle.optimization_id}/continuous").status_code == 404
    assert env.client.post(f"/optimizations/{source_id}/continuous", json={}).status_code in {404, 422}
    assert env.client.post(f"/continuous/{plan['id']}/pause").status_code == 404
    assert env.client.post(f"/continuous/{plan['id']}/resume").status_code == 404
    assert env.client.put(f"/continuous/{plan['id']}/schedule", json=DAILY).status_code == 404
    assert env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/approve").status_code == 404
    assert env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/reject").status_code == 404
    assert env.client.delete(f"/continuous/{plan['id']}").status_code == 404
    env.harness.username = "alice"
    assert env.cycles()[0].status == "awaiting_review"
    assert env.plan().incumbent_optimization_id == source_id


def test_another_users_run_with_a_checks_key_is_never_linked(env: _Env) -> None:
    """A run another user sent with a check's idempotency key does not count as that check's run.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.better()
    [(claimed, token)] = continuous._claim_due(env.store.engine, _due(env))
    env.harness.username = "bob"
    forged = env.client.post(
        "/blackbox/run", json=_incumbent_payload(), headers={"Idempotency-Key": f"continuous:{claimed}"}
    )
    assert forged.status_code == 201, forged.text
    env.harness.username = "alice"

    continuous.process_cycle(env.store, claimed, token)

    [cycle] = env.cycles()
    assert cycle.status == "optimizing"
    assert cycle.optimization_id != forged.json()["optimization_id"]
    assert env.store.get_job(cycle.optimization_id, include_payload=False)["username"] == "alice"


def test_schedule_change_moves_the_next_check_and_keeps_a_pause(env: _Env) -> None:
    """A new rule sets the next check from now; a paused plan stays paused with no check.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    rule = {"frequency": "monthly", "month_day": 31, "time": "18:30", "timezone": "Asia/Jerusalem"}
    changed = env.client.put(f"/continuous/{plan['id']}/schedule", json=rule).json()
    first = datetime.fromisoformat(changed["next_check_at"]).astimezone(ZoneInfo("Asia/Jerusalem"))
    assert (first.hour, first.minute) == (18, 30)
    assert first.day == calendar.monthrange(first.year, first.month)[1]
    assert changed["schedule"]["frequency"] == "monthly"
    assert len(changed["upcoming_checks"]) == 3

    env.client.post(f"/continuous/{plan['id']}/pause")
    paused = env.client.put(f"/continuous/{plan['id']}/schedule", json=DAILY).json()
    assert (paused["status"], paused["next_check_at"], paused["upcoming_checks"]) == ("paused", None, [])
    assert paused["schedule"]["frequency"] == "daily"


@pytest.mark.parametrize(
    "rule",
    [
        {"frequency": "weekly", "weekdays": [], "time": "09:00"},
        {"frequency": "daily", "time": "25:00"},
        {"frequency": "hourly", "every": 13},
        {"frequency": "daily", "timezone": "Mars/Olympus"},
        {"frequency": "weekly", "weekdays": [7]},
    ],
)
def test_an_impossible_schedule_is_refused(env: _Env, rule: dict[str, Any]) -> None:
    """A rule that can't run, or names an unknown zone, is refused on enable, edit and preview.

    Args:
        env: Test environment.
        rule: A schedule rule that cannot run.
    """
    source_id = _incumbent(env)
    assert env.client.post("/continuous/schedule-preview", json=rule).status_code == 422
    body = {"schedule": rule, "permitted": {"task_model": True}, "monthly_limit_cents": 50, "cycle_budget_cents": 10}
    assert env.client.post(f"/optimizations/{source_id}/continuous", json=body).status_code == 422
    plan = _enable(env, source_id)
    assert env.client.put(f"/continuous/{plan['id']}/schedule", json=rule).status_code == 422


def test_preview_lists_the_next_three_checks(env: _Env) -> None:
    """The preview gives the rule's next three times, at the chosen local time.

    Args:
        env: Test environment.
    """
    rule = {"frequency": "weekly", "weekdays": [0, 2, 4], "time": "07:15", "timezone": "America/New_York"}
    times = [
        datetime.fromisoformat(t)
        for t in env.client.post("/continuous/schedule-preview", json=rule).json()["next_checks"]
    ]
    local = [t.astimezone(ZoneInfo("America/New_York")) for t in times]
    assert len(local) == 3
    assert local == sorted(local)
    assert all(t.weekday() in {0, 2, 4} and (t.hour, t.minute) == (7, 15) for t in local)
    assert times[0] > datetime.now(UTC)


def test_a_plan_saved_before_rules_reads_as_a_rule(env: _Env) -> None:
    """A stored ``daily`` plan with no rule shows and schedules as daily at 09:00 UTC.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.edit_plan(schedule="daily", schedule_rule=None)
    env.sweep(_due(env))
    following = _due(env) - timedelta(seconds=1)
    assert (following.hour, following.minute) == (9, 0)
    plan = env.client.get(f"/optimizations/{source_id}/continuous").json()["plan"]
    assert (plan["schedule"]["frequency"], plan["schedule"]["time"]) == ("daily", "09:00")


def test_the_sidebar_flags_every_run_of_a_plan(env: _Env) -> None:
    """The source run and a run a check started are automated; an unrelated run is not.

    Args:
        env: Test environment.
    """
    other_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    source_id, _, cycle = _started(env)
    assert automated_run_ids(env.store, [source_id, cycle.optimization_id, other_id]) == {
        source_id,
        cycle.optimization_id,
    }


def test_a_plan_cycle_budget_counts_its_setup_in_the_total(env: _Env) -> None:
    """A plan cycle keeps the policy from before SKY-925, while the source run's budget does not.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _, _, cycle = _started(env)
    service = BudgetService(engine=env.store.engine)

    assert service.get(cycle.execution_budget_id, "alice").setup_in_total
    assert not service.get(env.store.get_job(source_id)["execution_budget_id"], "alice").setup_in_total


def _choose_setup_billing(env: _Env, *, from_wallet: bool) -> None:
    """Store alice's setup billing setting.

    Args:
        env: Test environment.
        from_wallet: Whether setup bills the wallet only.
    """
    with Session(env.store.engine) as session:
        session.add(SetupBillingPreferenceModel(username="alice", from_wallet=from_wallet))
        session.commit()


def test_a_run_budget_counts_setup_in_its_total_when_the_owner_turns_wallet_billing_off(env: _Env) -> None:
    """The setting off makes a new run's budget count setup against its limit.

    Args:
        env: Test environment.
    """
    _choose_setup_billing(env, from_wallet=False)
    source_id = _incumbent(env)
    budget_id = env.store.get_job(source_id)["execution_budget_id"]
    assert BudgetService(engine=env.store.engine).get(budget_id, "alice").setup_in_total


def test_a_plan_cycle_counts_setup_in_its_total_whatever_the_owner_chose(env: _Env) -> None:
    """A plan cycle ignores the setting: with wallet billing on, it still counts setup.

    Args:
        env: Test environment.
    """
    _choose_setup_billing(env, from_wallet=True)
    source_id = _incumbent(env)
    _, _, cycle = _started(env)
    service = BudgetService(engine=env.store.engine)

    assert service.get(cycle.execution_budget_id, "alice").setup_in_total
    assert not service.get(env.store.get_job(source_id)["execution_budget_id"], "alice").setup_in_total


def test_a_plan_without_amounts_reuses_the_run_budget_and_has_no_monthly_limit(env: _Env) -> None:
    """With no amounts, each run gets the source run's budget and only the wallet gates it.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    source = env.store.get_job(source_id, include_payload=True)
    expected = source["payload"].get("max_cost_cents") or (
        BudgetService(engine=env.store.engine).get(source["execution_budget_id"], "alice").total_cents
    )
    plan = _enable(env, source_id, monthly_limit_cents=None, cycle_budget_cents=None)
    assert plan["cycle_budget_cents"] == expected
    assert plan["usage"]["limit_cents"] is None
    env.catalog(**CURRENT_MODELS, first=(50.0, 1e-6), second=(55.0, 1e-6), third=(60.0, 1e-6))

    for _ in range(3):
        env.sweep(_due(env))
        cycle = env.cycles()[-1]
        assert cycle.status == "optimizing", cycle.detail_code
        _finish(env, cycle.optimization_id, result=_result(0.7, 0.6))
        env.sweep(datetime.now(UTC))
    assert env.plan().status == "active"


def test_a_plan_set_up_while_the_run_works_waits_for_its_success(env: _Env) -> None:
    """A plan made from the submit wizard waits, then starts when the run succeeds.

    Args:
        env: Test environment.
    """
    optimization_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    plan = _enable(env, optimization_id, monthly_limit_cents=None, cycle_budget_cents=None)
    assert (plan["status"], plan["next_check_at"]) == ("waiting", None)
    assert env.client.post(f"/continuous/{plan['id']}/pause").status_code == 409
    assert env.sweep(datetime.now(UTC) + timedelta(days=30)) == []

    _finish(env, optimization_id, result=_result(0.5, INCUMBENT_SCORE))
    started = env.client.get(f"/optimizations/{optimization_id}/continuous").json()["plan"]
    assert started["status"] == "active"
    assert started["next_check_at"] is not None


def test_a_waiting_plan_ends_with_a_failed_run(env: _Env) -> None:
    """A waiting plan ends, with the reason kept, when its run fails; the owner can then delete it.

    Args:
        env: Test environment.
    """
    optimization_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    plan = _enable(env, optimization_id, permitted={"task_model": True})
    _finish(env, optimization_id, status="failed")
    env.sweep(datetime.now(UTC))
    state = env.client.get(f"/optimizations/{optimization_id}/continuous").json()
    assert state["eligible"] is False
    assert (state["plan"]["status"], state["plan"]["pause_reason"], state["plan"]["next_check_at"]) == (
        "ended",
        "failed",
        None,
    )
    assert env.client.post(f"/continuous/{plan['id']}/resume").status_code == 409

    assert env.client.delete(f"/continuous/{plan['id']}").status_code == 204
    assert env.client.get(f"/optimizations/{optimization_id}/continuous").json() == {
        "plan": None,
        "eligible": False,
        "held_out": True,
    }
    assert env.client.delete(f"/continuous/{plan['id']}").status_code == 404


def test_a_run_without_test_cases_cannot_start_a_plan(env: _Env) -> None:
    """A plan could never replace a run that kept no test cases apart, so none starts from it.

    Args:
        env: Test environment.
    """
    optimization_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    _finish(env, optimization_id, result=_result(0.5, 0.7, test=0, held_out=False))
    state = env.client.get(f"/optimizations/{optimization_id}/continuous").json()
    assert (state["eligible"], state["held_out"]) == (False, False)
    refused = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={"schedule": WEEKLY, "permitted": {"task_model": True}, "cycle_budget_cents": CYCLE_BUDGET},
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "continuous.no_test_split")


def test_a_run_in_flight_without_a_test_split_cannot_start_a_plan(env: _Env) -> None:
    """The submit wizard cannot set up a plan for a run whose cases are too few for a test split.

    Args:
        env: Test environment.
    """
    payload = _incumbent_payload()
    # Two cases split into one train and one validation case, with none held out.
    payload["cases"] = payload["cases"][:2]
    optimization_id = env.client.post("/blackbox/run", json=payload).json()["optimization_id"]
    refused = env.client.post(
        f"/optimizations/{optimization_id}/continuous",
        json={"schedule": WEEKLY, "permitted": {"task_model": True}, "cycle_budget_cents": CYCLE_BUDGET},
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "continuous.no_test_split")


def test_a_waiting_plan_ends_when_its_run_keeps_no_test_cases(env: _Env) -> None:
    """A run with too few cases for a test split succeeds, and its waiting plan ends with the reason.

    Args:
        env: Test environment.
    """
    optimization_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    plan = _enable(env, optimization_id, monthly_limit_cents=None, cycle_budget_cents=None)
    assert plan["status"] == "waiting"
    _finish(env, optimization_id, result=_result(0.5, 0.7, test=0, held_out=False))
    env.sweep(datetime.now(UTC))
    ended = env.client.get(f"/optimizations/{optimization_id}/continuous").json()["plan"]
    assert (ended["status"], ended["pause_reason"], ended["next_check_at"]) == ("ended", "no_test_split", None)


def test_a_plan_deleted_while_its_check_submits_keeps_the_run(
    env: _Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A plan deleted mid-check leaves its run as an ordinary run and the check finishes quietly.

    Args:
        env: Test environment.
        monkeypatch: Installs the submit that deletes the plan first.
        caplog: Captures the log records to check for errors.
    """
    source_id = _incumbent(env)
    plan = _enable(env, source_id)
    env.better()
    submit = continuous.submit_repo_payload
    submitted: list[str] = []

    def delete_then_submit(*args: Any, **kwargs: Any) -> Any:
        """Delete the plan, then submit as usual.

        Args:
            *args: Forwarded to the real submit.
            **kwargs: Forwarded to the real submit.

        Returns:
            The real submit's response.
        """
        assert env.client.delete(f"/continuous/{plan['id']}").status_code == 204
        response = submit(*args, **kwargs)
        submitted.append(response.optimization_id)
        return response

    monkeypatch.setattr(continuous, "submit_repo_payload", delete_then_submit)
    env.sweep(_due(env))

    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert env.cycles() == []
    assert env.store.get_job(submitted[0], include_payload=False)["optimization_id"] == submitted[0]


def test_a_check_that_keeps_crashing_is_closed_and_frees_the_plan(env: _Env) -> None:
    """A check that loses its worker three times is failed, so later checks run again.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.better()
    now = _due(env)
    [(claimed, _)] = continuous._claim_due(env.store.engine, now)
    for attempt in range(continuous.MAX_CHECK_ATTEMPTS):
        now += continuous.CYCLE_LEASE + timedelta(seconds=1)
        reclaimed = continuous._reclaim_stale(env.store, now)
        assert [cycle_id for cycle_id, _ in reclaimed] == (
            [claimed] if attempt < continuous.MAX_CHECK_ATTEMPTS - 1 else []
        )

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("failed", "continuous.check_stuck")


def test_the_last_crash_retry_still_links_a_run_its_worker_started(env: _Env) -> None:
    """A worker that died right after its run was accepted leaves a paid run, which the last retry links.

    Args:
        env: Test environment.
    """
    _, _, cycle = _started(env)
    now = _due(env)
    env.edit_cycle(
        cycle.id,
        status="checking",
        optimization_id=None,
        execution_budget_id=None,
        detail_params={"attempts": continuous.MAX_CHECK_ATTEMPTS},
        lease_until=now - timedelta(seconds=1),
    )

    assert continuous._reclaim_stale(env.store, now) == []

    [linked] = env.cycles()
    assert (linked.status, linked.optimization_id) == ("optimizing", cycle.optimization_id)
    assert linked.execution_budget_id == cycle.execution_budget_id


def test_the_last_crash_retry_keeps_a_budget_its_preflight_charged(env: _Env) -> None:
    """A worker that died after a preflight billed its budget leaves that charge on the closed check.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), monthly_limit_cents=CYCLE_BUDGET * 2)
    now = _due(env)
    [(claimed, _)] = continuous._claim_due(env.store.engine, now)
    budget = BudgetService(engine=env.store.engine).create("alice", CYCLE_BUDGET, idempotency_key="fixture-budget")
    with Session(env.store.engine) as session, session.begin():
        session.get(ExecutionBudgetModel, budget.id).billed_cents = 5
    later = now + continuous.CYCLE_LEASE + timedelta(seconds=1)
    env.edit_cycle(
        claimed,
        snapshot={"new_models": {}, "budget_key": "fixture-budget"},
        detail_params={"attempts": continuous.MAX_CHECK_ATTEMPTS},
        lease_until=later - timedelta(seconds=1),
    )

    continuous._reclaim_stale(env.store, later)

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == ("failed", "continuous.check_stuck")
    assert cycle.execution_budget_id == budget.id
    with Session(env.store.engine) as session:
        assert continuous.month_committed(session, env.plan(), cycle.month) >= 5


def test_a_worker_that_lost_its_lease_stops_before_it_submits(env: _Env) -> None:
    """A worker whose check another worker took over submits nothing and writes nothing.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.better()
    now = _due(env)
    [(claimed, stale)] = continuous._claim_due(env.store.engine, now)
    [(_, fresh)] = continuous._reclaim_stale(env.store, now + continuous.CYCLE_LEASE)
    jobs = env.count(JobModel)

    continuous.process_cycle(env.store, claimed, stale)

    [after] = env.cycles()
    assert env.count(JobModel) == jobs
    assert (after.status, after.optimization_id, after.lease_token) == ("checking", None, fresh)


def _submit_then(env: _Env, monkeypatch: pytest.MonkeyPatch, event: Callable[[], Any]) -> None:
    """Let something happen after a check's run is accepted and before the check records it.

    Args:
        env: Test environment.
        monkeypatch: Installs the submit.
        event: What happens meanwhile.
    """
    submit = continuous.submit_repo_payload

    def submit_first(*args: Any, **kwargs: Any) -> Any:
        """Submit as usual, then run the event.

        Args:
            *args: Forwarded to the real submit.
            **kwargs: Forwarded to the real submit.

        Returns:
            The real submit's response.
        """
        response = submit(*args, **kwargs)
        event()
        return response

    monkeypatch.setattr(continuous, "submit_repo_payload", submit_first)


def test_a_sweep_links_the_run_of_a_worker_that_still_submits(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the lease runs out right after the run was accepted, two workers record one and the same run.

    Args:
        env: Test environment.
        monkeypatch: Installs the submit that takes too long.
    """
    _enable(env, _incumbent(env))
    env.better()
    now = _due(env)
    jobs = env.count(JobModel)
    linked: list[Any] = []

    def sweep_after_the_lease() -> None:
        """Let another worker sweep once the lease ran out."""
        env.sweep(now + continuous.CYCLE_LEASE)
        linked.extend(env.cycles())

    _submit_then(env, monkeypatch, sweep_after_the_lease)
    env.sweep(now)

    [cycle] = env.cycles()
    assert [item.optimization_id for item in linked] == [cycle.optimization_id]
    assert (cycle.status, cycle.started_at) == ("optimizing", None)
    assert env.count(JobModel) == jobs + 1


def test_a_started_check_that_lost_its_worker_never_submits_again(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker that dies while it submits may have paid already, so the check is closed, not tried again.

    Args:
        env: Test environment.
        monkeypatch: Installs the submit that dies.
    """
    _enable(env, _incumbent(env))
    env.better()
    submitted: list[int] = []

    def die(*args: Any, **kwargs: Any) -> Any:
        """Count the try, then die without an answer.

        Args:
            *args: The request; not read.
            **kwargs: The submit options; not read.

        Raises:
            RuntimeError: Always.
        """
        submitted.append(1)
        raise RuntimeError("the worker is gone")

    monkeypatch.setattr(continuous, "submit_repo_payload", die)
    now = _due(env)
    env.sweep(now)
    [cycle] = env.cycles()
    assert (cycle.status, cycle.started_at is not None) == ("checking", True)

    assert env.sweep(now + continuous.CYCLE_LEASE) == []

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code, submitted) == ("failed", "continuous.check_stuck", [1])


@pytest.mark.parametrize("refused", [False, True])
def test_a_late_result_of_a_closed_check_is_kept(env: _Env, monkeypatch: pytest.MonkeyPatch, refused: bool) -> None:
    """A run accepted after its check was closed as lost is still linked, and a late refusal keeps its cost.

    Args:
        env: Test environment.
        monkeypatch: Installs the submit that answers late.
        refused: Whether the late answer is a refusal.
    """
    _enable(env, _incumbent(env))
    env.better()
    now = _due(env)
    if refused:
        _refuse_after_charging(env, "submission.validation_failed", 2)
    submit = continuous.submit_repo_payload

    def answer_late(*args: Any, **kwargs: Any) -> Any:
        """Submit only after another worker closed the check.

        Args:
            *args: Forwarded to the real submit.
            **kwargs: Forwarded to the real submit.

        Returns:
            The real submit's response.
        """
        env.sweep(now + continuous.CYCLE_LEASE)
        assert env.cycles()[0].status == "failed"
        return submit(*args, **kwargs)

    monkeypatch.setattr(continuous, "submit_repo_payload", answer_late)
    env.sweep(now)

    [cycle] = env.cycles()
    assert cycle.execution_budget_id is not None
    if refused:
        assert (cycle.status, cycle.detail_code, cycle.spent_cents) == ("failed", "continuous.check_stuck", 2)
    else:
        assert (cycle.status, cycle.optimization_id is not None) == ("optimizing", True)


def test_a_check_claimed_before_leases_had_tokens_is_tried_again(env: _Env) -> None:
    """A check left by the previous version of the service has no token and still finishes once.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.better()
    now = _due(env)
    [(claimed, _)] = continuous._claim_due(env.store.engine, now)
    env.edit_cycle(claimed, lease_token=None)

    assert env.sweep(now + timedelta(minutes=1)) == []
    assert env.sweep(now + continuous.CYCLE_LEASE) == [claimed]

    [cycle] = env.cycles()
    assert cycle.status == "optimizing"


def test_failing_checks_never_pause_the_plan(env: _Env) -> None:
    """A refused run shows its reason in the history, and the next check runs as usual.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    env.better()
    _refuse_after_charging(env, "submission.validation_failed", 0)
    for _ in range(5):
        env.sweep(_due(env))

    current = env.client.get(f"/optimizations/{plan['source_optimization_id']}/continuous").json()["plan"]
    assert (current["status"], current["pause_reason"]) == ("active", None)
    assert [(c["status"], c["detail_code"]) for c in current["cycles"]] == [("failed", "continuous.run_rejected")] * 5
    assert all(c["detail_params"]["reason"] for c in current["cycles"])


def test_a_plan_that_paused_for_failures_before_waits_for_resume(env: _Env) -> None:
    """The update starts no check of a plan that an earlier version paused.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    env.edit_plan(status="paused", pause_reason="failing", next_check_at=None)
    assert env.sweep(datetime.now(UTC) + timedelta(days=30)) == []
    assert (env.plan().status, env.plan().pause_reason) == ("paused", "failing")

    resumed = env.client.post(f"/continuous/{plan['id']}/resume").json()
    assert (resumed["status"], resumed["pause_reason"]) == ("active", None)
    assert resumed["next_check_at"] is not None


def test_an_old_plan_with_a_run_budget_below_one_lease_fails_each_check_for_free(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plan enabled before the lease floor fails each check for free (SKY-923).

    Args:
        env: Test environment.
        monkeypatch: Restores the real lease size after the plan is enabled, as for a plan made before the floor.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, schedule=DAILY)
    assert CYCLE_BUDGET < budgets.CHUNK_CENTS
    monkeypatch.setattr(execution_budgets, "CHUNK_CENTS", budgets.CHUNK_CENTS)
    env.better()
    jobs, run_budgets = env.count(JobModel), env.count(ExecutionBudgetModel)
    for _ in range(4):
        env.sweep(_due(env))

    cycles = env.cycles()
    assert env.plan().status == "active"
    assert [(c.status, c.detail_code) for c in cycles] == [("failed", "continuous.run_rejected")] * 4
    assert all("below the minimum" in c.detail_params["reason"] for c in cycles)
    assert (env.count(JobModel), env.count(ExecutionBudgetModel)) == (jobs, run_budgets)


def test_a_waiting_check_is_reported_as_busy(env: _Env) -> None:
    """A check behind another check still running says it is busy, not waiting for a review.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id)
    env.better()
    now = _due(env)
    continuous._claim_due(env.store.engine, now)
    env.edit_plan(next_check_at=now)
    assert continuous._claim_due(env.store.engine, now + timedelta(seconds=1)) == []
    assert sorted((c.status, c.detail_code) for c in env.cycles() if c.detail_code) == [
        ("skipped", "continuous.skip_busy")
    ]


def test_a_schedule_change_reaches_a_plan_paused_for_its_allowance(env: _Env) -> None:
    """A plan the system paused still checks, so a new rule moves its next check.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    env.edit_plan(status="paused", pause_reason="allowance")
    changed = env.client.put(f"/continuous/{plan['id']}/schedule", json=DAILY).json()
    first = datetime.fromisoformat(changed["next_check_at"])
    assert changed["status"] == "paused"
    assert (first.hour, first.minute) == (9, 0)
    assert first - datetime.now(UTC) <= timedelta(days=1)


def test_a_schedule_save_forgets_single_checks_that_passed(env: _Env) -> None:
    """Old single-date changes are dropped on save, so they never fill the slot limit.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    past, future = "2020-01-01T09:00", "2099-01-01T09:00"
    rule = {**DAILY, "skip": [past, future], "extra": [past]}
    saved = env.client.put(f"/continuous/{plan['id']}/schedule", json=rule).json()
    assert (saved["schedule"]["skip"], saved["schedule"]["extra"]) == ([future], [])


def _byok(monkeypatch: pytest.MonkeyPatch, connections: dict[str, str | None], models: dict[str, float]) -> None:
    """Serve saved BYOK connections and the models they reach, all at the same price.

    Args:
        monkeypatch: Pytest monkeypatch.
        connections: ``{provider: api_base}``; ``None`` is a native key.
        models: ``{"provider/model": rating}``; the provider is the part before the slash.
    """
    views = [SimpleNamespace(provider=provider, api_base=base) for provider, base in connections.items()]
    entries = [
        CatalogModel(
            value=name,
            label=name,
            provider=name.split("/", 1)[0],
            byok_provider=name.split("/", 1)[0],
            available=True,
            intelligence_index=rating,
            input_cost_per_token=1e-6,
            output_cost_per_token=1e-6,
        )
        for name, rating in models.items()
    ]
    vault = SimpleNamespace(run_keys=lambda username, **_: views)
    monkeypatch.setattr(continuous, "ProviderKeyVault", lambda engine: vault)
    monkeypatch.setattr(
        continuous, "byok_catalog_for_user", lambda vault, username: ModelCatalogResponse(providers=[], models=entries)
    )
    monkeypatch.setattr(continuous, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=[]))


def test_a_model_on_a_saved_custom_endpoint_is_never_switched(monkeypatch: pytest.MonkeyPatch) -> None:
    """A role on a connection with its own endpoint keeps its model even when a better one is listed.

    Args:
        monkeypatch: Serves the BYOK connections and the catalog.
    """
    _byok(monkeypatch, {"openai": "https://llm.test/v1"}, {"openai/now": 40.0, "openai/strong": 60.0})
    current = {"name": "openai/now", "token_source": "byok", "byok_provider": "openai"}

    assert continuous.better_model(SimpleNamespace(engine=None), "alice", current) is None


def test_a_custom_endpoint_model_without_its_provider_named_is_never_switched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A block that names no provider is matched to its connection by its model prefix, as submission does.

    Args:
        monkeypatch: Serves the BYOK connections and the catalog.
    """
    _byok(monkeypatch, {"openai": "https://llm.test/v1"}, {"openai/strong": 60.0})
    monkeypatch.setattr(
        continuous,
        "byok_catalog_for_user",
        lambda vault, username: ModelCatalogResponse(
            providers=[],
            models=[
                CatalogModel(
                    value=name,
                    label=name,
                    provider="openrouter",
                    byok_provider="openrouter",
                    available=True,
                    intelligence_index=rating,
                    input_cost_per_token=1e-6,
                    output_cost_per_token=1e-6,
                )
                for name, rating in (("openai/now", 40.0), ("openai/strong", 60.0))
            ],
        ),
    )
    current = {"name": "openai/now", "token_source": "byok", "byok_provider": None}

    assert continuous.better_model(SimpleNamespace(engine=None), "alice", current) is None


def test_a_model_on_a_custom_endpoint_is_never_a_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    """A native-key role never moves to a model that only a custom endpoint serves.

    Args:
        monkeypatch: Serves the BYOK connections and the catalog.
    """
    _byok(
        monkeypatch,
        {"openrouter": None, "openai": "https://llm.test/v1"},
        {"openrouter/now": 40.0, "openai/strong": 90.0, "openrouter/better": 60.0},
    )
    current = {"name": "openrouter/now", "token_source": "byok", "byok_provider": "openrouter"}

    better = continuous.better_model(SimpleNamespace(engine=None), "alice", current)

    assert better == {"name": "openrouter/better", "byok_provider": "openrouter"}


def test_a_stored_allowed_models_list_does_not_refuse_a_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old allowed models list on the key does not refuse the best model.

    Args:
        tmp_path: The folder for the key database.
        monkeypatch: Serves the catalog, the real vault and a vault key.
    """
    _byok(monkeypatch, {}, {"openrouter/now": 40.0, "openrouter/best": 90.0, "openrouter/better": 60.0})
    engine = create_engine(f"sqlite:///{tmp_path / 'keys.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(continuous, "ProviderKeyVault", ProviderKeyVault)
    monkeypatch.setattr(byok_vault.settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=SimpleNamespace(status_code=200, is_success=True)):
        view = vault.add_key("alice", "openrouter", "sk-or-synthetic")
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, view.id)
        assert row is not None
        row.allowed_models = ["openrouter/now", "openrouter/better"]
        session.commit()
    current = {"name": "openrouter/now", "token_source": "byok", "byok_provider": "openrouter"}

    better = continuous.better_model(SimpleNamespace(engine=engine), "alice", current)

    assert better == {"name": "openrouter/best", "byok_provider": "openrouter"}


def _picks(*ranked: str) -> continuous.ModelPicker:
    """Pick the best model in ``ranked`` the plan has not skipped.

    Args:
        *ranked: Model names, best first.

    Returns:
        A model picker.
    """

    def pick(job_store: Any, username: str, current: dict[str, Any], skip: frozenset[str]) -> dict[str, Any] | None:
        """Return the best ranked model that is not skipped and not the current one.

        Args:
            job_store: The job store; not read.
            username: The plan owner; not read.
            current: The current model, with its ``name``.
            skip: Model names the plan skips.

        Returns:
            The picked model, or ``None`` when no model is left.
        """
        name = next((name for name in ranked if name not in skip and name != current["name"]), None)
        return None if name is None else {"name": name, "byok_provider": None}

    return pick


@pytest.mark.parametrize("other_role", ["reflection_model", "metric_model", "extra_reflection_models"])
@pytest.mark.parametrize(
    ("ranked", "expected"),
    [(("fixture/b", "fixture/c"), {"task_model": "fixture/c"}), (("fixture/b",), {})],
)
def test_a_replacement_billed_another_way_in_another_role_gives_the_next_best_its_turn(
    ranked: tuple[str, ...], expected: dict[str, str], other_role: str
) -> None:
    """One model id under two billing sources is refused at submission, so it is never picked.

    Args:
        ranked: Model names that the picker offers, best first.
        expected: The expected replacement model for each role.
        other_role: The role that uses ``fixture/b`` with BYOK billing.
    """
    plan = SimpleNamespace(
        permitted={"task_model": True}, username="alice", baseline_snapshot=None, incumbent_optimization_id=None
    )
    other = {"name": "fixture/b", "token_source": "byok", "byok_provider": "openrouter"}
    models = {
        "task_model": {"name": "fixture/a", "token_source": "managed"},
        "reflection_model": {"name": "fixture/r", "token_source": "managed"},
        other_role: [other] if other_role == "extra_reflection_models" else other,
    }

    found = continuous.find_better_models(None, plan, models, _picks(*ranked))

    assert {role: better["name"] for role, better in found.items()} == expected


def test_a_repository_run_with_cases_can_enable_a_plan(env: _Env) -> None:
    """A successful repository run with inline cases is eligible.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)

    assert env.client.get(f"/optimizations/{source_id}/continuous").json()["eligible"] is True
    assert _enable(env, source_id, permitted={"reflection_model": True})["id"]


def test_a_check_on_a_created_repository_publishes_a_draft_pull_request(env: _Env) -> None:
    """A check never moves ``skynet/best`` before the owner approves it, so it uses the draft pull request path.

    Args:
        env: Test environment.
    """
    payload = _incumbent_payload()
    payload["target"]["repo"]["created_by_skynet"] = True
    response = env.client.post("/blackbox/run", json=payload)
    assert response.status_code == 201, response.text
    source_id = response.json()["optimization_id"]
    _finish(env, source_id, result=_result(0.5, INCUMBENT_SCORE))
    _enable(env, source_id, permitted={"task_model": True, "reflection_model": True})
    env.better()
    env.sweep(_due(env))
    cycle = env.cycles()[-1]

    assert cycle.status == "optimizing", cycle.detail_code
    assert env.payload(source_id)["target"]["repo"]["created_by_skynet"] is True
    assert env.payload(cycle.optimization_id)["target"]["repo"]["created_by_skynet"] is False


def test_a_scheduled_check_reruns_a_repository_run_from_its_best_patch(env: _Env) -> None:
    """A check re-runs the repository run from the incumbent's best patch, on the same commit, cases and split.

    Args:
        env: Test environment.
    """
    source_id = _incumbent(env)
    _enable(env, source_id, permitted={"task_model": True, "reflection_model": True})
    env.better()
    env.sweep(_due(env))
    cycle = env.cycles()[-1]

    assert cycle.status == "optimizing", cycle.detail_code
    assert cycle.changes == ["reflection_model"]
    incumbent, payload = env.payload(source_id), env.payload(cycle.optimization_id)
    assert payload["target"]["kind"] == "repo"
    assert payload["seed_candidate"] == REPO_BEST_PATCH
    assert payload["reflection_model_config"]["name"] == "fixture/strong"
    assert payload.get("task_model_config") is None
    assert payload["target"]["repo"]["commit"] == incumbent["target"]["repo"]["commit"] == REPO_COMMIT
    for key in ("cases", "seed", "scorer", "strategy"):
        assert payload[key] == incumbent[key], key
    assert continuous.held_out_fingerprint(payload) == continuous.held_out_fingerprint(incumbent) is not None
    assert payload["preflight_id"]
    job = env.store.get_job(cycle.optimization_id, include_payload=False)
    assert BudgetService(engine=env.store.engine).get(job["execution_budget_id"], "alice").total_cents == CYCLE_BUDGET


def test_a_repository_fingerprint_changes_with_the_commit_or_the_scorer(env: _Env) -> None:
    """Scores on another commit or under other scorer code are not comparable.

    Args:
        env: Test environment.
    """
    incumbent = env.payload(_incumbent(env))
    other_commit = {**incumbent, "target": {**incumbent["target"], "repo": {**incumbent["target"]["repo"]}}}
    other_commit["target"]["repo"]["commit"] = "b" * 40
    other_scorer = {**incumbent, "scorer": {**incumbent["scorer"], "metric_code": "def score(p, case=None): return 0"}}

    base = continuous.held_out_fingerprint(incumbent)
    assert base is not None
    assert continuous.held_out_fingerprint(other_commit) != base
    assert continuous.held_out_fingerprint(other_scorer) != base


@pytest.mark.parametrize(
    ("best", "status", "code"),
    [
        (0.6, "awaiting_review", "continuous.review_ready"),
        (0.695, "regressed", "continuous.review_within_margin"),
        (INCUMBENT_SCORE, "regressed", "continuous.review_regressed"),
        (0.8, "regressed", "continuous.review_regressed"),
    ],
)
def test_a_minimize_review_wins_only_with_a_lower_score(env: _Env, best: float, status: str, code: str) -> None:
    """For ``[metric] direction = "minimize"`` the candidate must score lower than the incumbent by the margin (SKY-750).

    Args:
        env: Test environment.
        best: The candidate's test score.
        status: The expected cycle status.
        code: The expected detail code.
    """
    _source_id, _plan, cycle = _started(env)
    _finish(env, cycle.optimization_id, result={**_result(0.9, best), "direction": "minimize"})

    continuous.review_cycle(env.store, cycle.id)

    [cycle] = env.cycles()
    assert (cycle.status, cycle.detail_code) == (status, code)


def _race(count: int, work: Callable[[], Any]) -> list[Any]:
    """Run the same work in several workers that start together.

    Args:
        count: Number of workers.
        work: What each one does.

    Returns:
        Their results.
    """
    gate = threading.Barrier(count)

    def one(_: int) -> Any:
        """Wait for the others, then work.

        Args:
            _: The worker's number; not used.

        Returns:
            The work's result.
        """
        gate.wait(timeout=30)
        return work()

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(one, range(count)))


@_both_databases
def test_two_workers_at_once_take_over_a_check_once(env: _Env) -> None:
    """Only one worker gets a check whose worker is gone, so its count of tries grows by one.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now = _due(env)
    [(claimed, stale)] = continuous._claim_due(env.store.engine, now)
    later = now + continuous.CYCLE_LEASE

    taken = [item for items in _race(4, lambda: continuous._reclaim_stale(env.store, later)) for item in items]

    [cycle] = env.cycles()
    assert taken == [(claimed, cycle.lease_token)]
    assert cycle.lease_token != stale
    assert cycle.detail_params["attempts"] == 2


@_both_databases
def test_one_claim_that_runs_twice_at_once_submits_once(env: _Env) -> None:
    """The start mark lets one of two tries with the same lease submit.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    env.better()
    [(claimed, token)] = continuous._claim_due(env.store.engine, _due(env))
    submit = continuous.submit_repo_payload
    submitted: list[str] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        """Count the submit, then do it.

        Args:
            *args: Forwarded to the real submit.
            **kwargs: Forwarded to the real submit.

        Returns:
            The real submit's response.
        """
        submitted.append(kwargs["idempotency_key"])
        return submit(*args, **kwargs)

    env.monkeypatch.setattr(continuous, "submit_repo_payload", counted)
    _race(3, lambda: continuous.process_cycle(env.store, claimed, token))

    assert submitted == [f"continuous:{claimed}"]
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]


def test_a_worker_with_an_old_lease_changes_nothing(env: _Env) -> None:
    """A worker that wakes up after its check was taken over leaves the check to the new worker.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now = _due(env)
    [(claimed, stale)] = continuous._claim_due(env.store.engine, now)
    [(_, fresh)] = continuous._reclaim_stale(env.store, now + continuous.CYCLE_LEASE)

    continuous.process_cycle(env.store, claimed, stale)
    assert [(cycle.status, cycle.lease_token) for cycle in env.cycles()] == [("checking", fresh)]


def test_a_slow_worker_cannot_take_over_a_start_it_did_not_see(env: _Env) -> None:
    """A take-over needs the lease its worker read, even when a newer lease ran out too.

    Without it, the slow worker would treat a started and maybe paid run as
    one that never started.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now, length = _due(env), continuous.CYCLE_LEASE
    [(claimed, seen)] = continuous._claim_due(env.store.engine, now)
    second, third = now + length, now + 2 * length
    with Session(env.store.engine) as session, session.begin():
        lease = take_lease(session, ContinuousCycleModel, claimed, seen, length, second)
        assert lease is not None
        assert start_lease(session, ContinuousCycleModel, claimed, lease, length, second)
        assert take_lease(session, ContinuousCycleModel, claimed, seen, length, third) is None
        # A worker that read the newer lease decides on it, and its own start is open again.
        newest = take_lease(session, ContinuousCycleModel, claimed, lease, length, third)
        assert newest is not None
        assert start_lease(session, ContinuousCycleModel, claimed, newest, length, third)


def test_only_the_worker_with_the_lease_starts_a_run(env: _Env) -> None:
    """The lease alone keeps a second worker out, also when nothing else about the row changed.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now, length = _due(env), continuous.CYCLE_LEASE
    [(claimed, first)] = continuous._claim_due(env.store.engine, now)
    with Session(env.store.engine) as session, session.begin():
        # This worker read the row while it was still free.
        assert take_lease(session, ContinuousCycleModel, claimed, None, length, now) is None
        second = take_lease(session, ContinuousCycleModel, claimed, first, length, now + length)
        assert second is not None
        assert not start_lease(session, ContinuousCycleModel, claimed, first, length, now + length)
        assert start_lease(session, ContinuousCycleModel, claimed, second, length, now + length)


def test_a_pause_during_the_claim_stops_the_check(env: _Env) -> None:
    """A plan paused after a worker read it as due is not claimed, and stays without a next check.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now, write_if = _due(env), continuous.write_if

    def paused_meanwhile(*args: Any, **values: Any) -> bool:
        """Pause the plan right before the worker takes it.

        Args:
            *args: The write's arguments.
            **values: The write's values.

        Returns:
            Whether the worker got the plan.
        """
        env.edit_plan(status="paused", pause_reason="user", next_check_at=None)
        return write_if(*args, **values)

    env.monkeypatch.setattr(continuous, "write_if", paused_meanwhile)
    assert continuous._claim_due(env.store.engine, now) == []
    assert (env.cycles(), env.plan().next_check_at) == ([], None)


def test_a_check_without_a_token_is_not_taken_from_an_older_worker(env: _Env) -> None:
    """During a deploy, a worker of the old version renews a lease by its time only, and keeps it.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env))
    now, locked = _due(env), continuous._locked_check
    [(claimed, _)] = continuous._claim_due(env.store.engine, now)
    env.edit_cycle(claimed, lease_token=None)
    later = now + continuous.CYCLE_LEASE

    def renewed_meanwhile(session: Session, cycle_id: str) -> Any:
        """Let the old worker take the check before this one locks it.

        Args:
            session: The new worker's session.
            cycle_id: The check.

        Returns:
            The locked plan and check.
        """
        env.edit_cycle(cycle_id, lease_until=later + continuous.CYCLE_LEASE)
        return locked(session, cycle_id)

    env.monkeypatch.setattr(continuous, "_locked_check", renewed_meanwhile)
    assert continuous._reclaim_stale(env.store, later) == []
    assert [cycle.lease_token for cycle in env.cycles()] == [None]


@_both_databases
@pytest.mark.parametrize("action", ["pause", "delete"])
def test_a_pause_or_delete_before_the_start_stops_the_check(env: _Env, action: str) -> None:
    """A plan paused or deleted after the claim starts no run.

    Args:
        env: Test environment.
        action: What the customer does.
    """
    plan = _enable(env, _incumbent(env))
    env.better()
    [(claimed, token)] = continuous._claim_due(env.store.engine, _due(env))
    jobs = env.count(JobModel)
    path = f"/continuous/{plan['id']}"
    answer = env.client.delete(path) if action == "delete" else env.client.post(f"{path}/pause")
    assert answer.status_code in {200, 204}

    continuous.process_cycle(env.store, claimed, token)

    assert env.count(JobModel) == jobs
    assert [cycle.detail_code for cycle in env.cycles()] == ([] if action == "delete" else ["continuous.skip_paused"])


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.parametrize(
    "step", ["start", "take over", "record", "finish", "pause", "resume", "schedule", "run", "delete"]
)
def test_every_change_of_a_check_locks_its_plan_first(env: _Env, step: str) -> None:
    """While someone holds the plan, no step holds the check, so two of them never wait for each other.

    Args:
        env: Test environment.
        step: The change that waits for the plan.
    """
    source_id = _incumbent(env)
    plan = _enable(env, source_id)
    env.better()
    now = _due(env)
    [(claimed, token)] = continuous._claim_due(env.store.engine, now)
    path = f"/continuous/{plan['id']}"
    if step == "finish":
        env.edit_cycle(claimed, status="optimizing", optimization_id=source_id)
    owner = AuthenticatedUser("alice", "user", ())
    payload: Any = SimpleNamespace(optimization_id=source_id)
    env.monkeypatch.setattr(
        continuous, "submit_repo_payload", lambda *_args, **_kwargs: SimpleNamespace(optimization_id=source_id)
    )
    steps: dict[str, Callable[[], Any]] = {
        "start": lambda: continuous.process_cycle(env.store, claimed, token),
        "take over": lambda: continuous._reclaim_stale(env.store, now + continuous.CYCLE_LEASE),
        "record": lambda: continuous._submit_run(env.store, claimed, token, owner.username, payload),
        "finish": lambda: continuous.review_cycle(env.store, claimed),
        "pause": lambda: env.client.post(f"{path}/pause"),
        "resume": lambda: env.client.post(f"{path}/resume"),
        "schedule": lambda: env.client.put(f"{path}/schedule", json=DAILY),
        "run": lambda: env.client.post(f"{path}/run"),
        "delete": lambda: env.client.delete(path),
    }
    with ThreadPoolExecutor(1) as pool:
        with Session(env.store.engine) as holder:
            holder.get(ContinuousPlanModel, plan["id"], with_for_update=True)
            running = pool.submit(steps[step])
            with pytest.raises(TimeoutError):
                running.result(timeout=0.7)
            try:
                holder.get(ContinuousCycleModel, claimed, with_for_update={"nowait": True})
            except OperationalError as error:
                pytest.fail(f"{step} holds the check while it waits for the plan: {error.orig}")
        running.result(timeout=30)


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
def test_the_lease_migration_keeps_existing_plans_and_checks(env: _Env) -> None:
    """The upgrade adds empty columns that match the model; the downgrade removes them; all rows stay.

    Args:
        env: Test environment.
    """
    _started(env)
    path = Path(__file__).parents[3] / "alembic" / "versions" / "c4a8e1d6f3b9_add_check_lease_tokens.py"
    spec = importlib.util.spec_from_file_location("add_check_lease_tokens", path)
    assert spec is not None
    assert spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    added = {"continuous_plans": set(), "continuous_cycles": {"lease_token", "started_at"}}

    def rows(connection: Any, table: str) -> list[dict[str, Any]]:
        """Read a table without the new columns.

        Args:
            connection: The open connection.
            table: The table.

        Returns:
            Its rows.
        """
        found = connection.execute(text(f"SELECT * FROM {table}")).mappings()
        return [{key: value for key, value in row.items() if key not in added[table]} for row in found]

    with env.store.engine.begin() as connection:
        before = {table: rows(connection, table) for table in added}
        assert all(before.values())
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            for table, names in added.items():
                assert not names & {column["name"] for column in inspect(connection).get_columns(table)}
            migration.upgrade()
            migration.upgrade()
        for table in added:
            columns = {column["name"]: column["nullable"] for column in inspect(connection).get_columns(table)}
            assert columns == {column.name: column.nullable for column in Base.metadata.tables[table].columns}
        assert {table: rows(connection, table) for table in added} == before


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.parametrize(("change", "answers"), [("delete", {204}), ("approve", {200, 404, 409}), ("schedule", {200})])
@pytest.mark.parametrize("work", ["review", "reclaim", "claim", "start"])
def test_a_worker_and_the_owner_lock_the_plan_before_its_check(
    env: _Env, work: str, change: str, answers: set[int]
) -> None:
    """Let both sides hold their first lock at once; the opposite order would make PostgreSQL stop one of them.

    Args:
        env: Test environment.
        work: What the worker does.
        change: What the owner does.
        answers: The status codes the owner may get.
    """
    _, plan, cycle = _started(env)
    assert cycle.optimization_id is not None
    now = datetime.now(UTC)
    if work == "review":
        _finish(env, cycle.optimization_id, result=_result(0.5, 0.9))
    elif work == "claim":
        now = _due(env)
    elif work == "start":
        env.better()
        env.edit_cycle(
            cycle.id,
            status=continuous.CYCLE_CHECKING,
            optimization_id=None,
            lease_token="mine",
            lease_until=now + continuous.CYCLE_LEASE,
            started_at=None,
        )
    else:
        env.edit_cycle(
            cycle.id,
            status=continuous.CYCLE_CHECKING,
            lease_token="dead",
            lease_until=now - timedelta(minutes=1),
            started_at=now - timedelta(minutes=40),
        )
    both_hold = threading.Barrier(2)
    paused: set[int] = set()
    first_lock = re.compile(
        r"FROM continuous_(plans|cycles)\b.* FOR UPDATE|^(UPDATE|DELETE FROM) continuous_(plans|cycles)\b", re.DOTALL
    )

    def after(connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold a transaction after its first lock until the other side has one, or for one second.

        Args:
            connection: Tells the two sides apart.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        side = id(connection.connection.dbapi_connection)
        if side in paused or not first_lock.search(statement):
            return
        paused.add(side)
        try:
            both_hold.wait(1)
        except threading.BrokenBarrierError:
            # The other side waits for this lock, as it should.
            return

    def owner() -> int:
        """Send the owner's request.

        Returns:
            The status code.
        """
        path = f"/continuous/{plan['id']}"
        if change == "delete":
            return env.client.delete(path).status_code
        if change == "schedule":
            return env.client.put(f"{path}/schedule", json=DAILY).status_code
        return env.client.post(f"{path}/cycles/{cycle.id}/approve").status_code

    def worker() -> None:
        """Do the worker's part."""
        if work == "review":
            continuous.review_cycle(env.store, cycle.id)
        elif work == "claim":
            continuous._claim_due(env.store.engine, now)
        elif work == "start":
            continuous.process_cycle(env.store, cycle.id, "mine")
        else:
            continuous._reclaim_stale(env.store, now)

    event.listen(env.store.engine, "after_cursor_execute", after)
    try:
        with ThreadPoolExecutor(2) as pool:
            works, asks = pool.submit(worker), pool.submit(owner)
            works.result(60)
            assert asks.result(60) in answers
    finally:
        event.remove(env.store.engine, "after_cursor_execute", after)
    assert len(paused) == 2
    if change == "delete":
        with Session(env.store.engine) as session:
            assert session.scalars(select(ContinuousPlanModel.id)).all() == []
            assert session.scalars(select(ContinuousCycleModel.id)).all() == []
    if change == "schedule":
        kept = env.plan()
        assert continuous.plan_rule(kept).frequency == "daily"
        with Session(env.store.engine) as session:
            ran = session.scalars(select(ScheduleRunModel.created_at)).all()
        # The worker's clock is ahead of the owner's, who also stays clear of the runs that it made; the last one
        # sets the time.
        times = [continuous.next_check_after(kept, as_utc(clock)) for clock in (now, *ran)]
        assert kept.next_check_at is not None
        assert as_utc(kept.next_check_at) in times


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.parametrize("change", ["delete", "schedule"])
def test_opening_a_run_page_while_its_waiting_plan_changes(env: _Env, change: str) -> None:
    """The page starts a waiting plan; a delete or new times right after its first look at the plan win.

    Args:
        env: Test environment.
        change: What the owner does in another window.
    """
    optimization_id = env.client.post("/blackbox/run", json=_incumbent_payload()).json()["optimization_id"]
    plan = _enable(env, optimization_id)
    assert plan["status"] == "waiting"
    _finish(env, optimization_id, result=_result(0.5, INCUMBENT_SCORE))
    path = f"/continuous/{plan['id']}"
    changed: list[int] = []

    def after(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Change the plan, start to end, right after the page read it.

        Args:
            _connection: Not used.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        if changed or not re.search(r"FROM continuous_plans\b", statement):
            return
        changed.append(0)
        with ThreadPoolExecutor(1) as pool:
            if change == "delete":
                answer = pool.submit(env.client.delete, path)
            else:
                answer = pool.submit(env.client.put, f"{path}/schedule", json=DAILY)
            changed[0] = answer.result(30).status_code

    event.listen(env.store.engine, "after_cursor_execute", after)
    try:
        page = env.client.get(f"/optimizations/{optimization_id}/continuous")
    finally:
        event.remove(env.store.engine, "after_cursor_execute", after)
    assert changed == [204 if change == "delete" else 200]
    assert page.status_code == 200
    if change == "delete":
        assert page.json()["plan"] is None
        return
    shown = page.json()["plan"]
    assert (shown["status"], shown["schedule"]["frequency"]) == ("active", "daily")
    kept = env.plan()
    assert kept.next_check_at is not None
    assert as_utc(kept.next_check_at) == continuous.next_check_after(kept, datetime.now(UTC))


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
@pytest.mark.parametrize("action", ["page", "enable", "pause", "resume", "schedule", "run", "approve"])
def test_a_delete_right_after_an_answered_change(env: _Env, action: str) -> None:
    """The owner deletes the plan in another window right after a change is stored; the change still answers.

    Args:
        env: Test environment.
        action: The change.
    """
    source_id = _incumbent(env)
    page = f"/optimizations/{source_id}/continuous"
    if action != "enable":
        path = f"/continuous/{_enable(env, source_id)['id']}"
    if action == "approve":
        env.better()
        env.sweep(_due(env))
        cycle = env.cycles()[-1]
        assert cycle.optimization_id is not None
        _finish(env, cycle.optimization_id, result=_result(0.6, 0.9))
        env.sweep(datetime.now(UTC))
        path += f"/cycles/{cycle.id}"
    if action == "resume":
        assert env.client.post(f"{path}/pause").status_code == 200
    deleted: list[int] = []

    def delete_plan(_session: Session) -> None:
        """Delete the plan, start to end, right after the first commit of the change.

        Args:
            _session: Not used.
        """
        if deleted:
            return
        deleted.append(0)
        with ThreadPoolExecutor(1) as pool:
            with Session(env.store.engine) as other:
                plan_id = other.scalar(select(ContinuousPlanModel.id))
            deleted[0] = pool.submit(env.client.delete, f"/continuous/{plan_id}").result(30).status_code

    sent: dict[str, Callable[[], Any]] = {
        "page": lambda: env.client.get(page),
        "enable": lambda: env.client.post(page, json={"schedule": WEEKLY, "permitted": {"task_model": True}}),
        "schedule": lambda: env.client.put(f"{path}/schedule", json=DAILY),
    }
    event.listen(Session, "after_commit", delete_plan)
    try:
        answer = sent.get(action, lambda: env.client.post(f"{path}/{action}"))()
    finally:
        event.remove(Session, "after_commit", delete_plan)
    assert deleted == [204]
    assert answer.status_code == (201 if action == "enable" else 200)


def _fill_hour(env: _Env, count: int, trigger: str, at: datetime, schedule_id: str = "other") -> None:
    """Record runs that count for alice's hourly limits.

    Args:
        env: Test environment.
        count: How many.
        trigger: What started them.
        at: When they started.
        schedule_id: The schedule they belong to.
    """
    with Session(env.store.engine) as session:
        session.add_all(
            ScheduleRunModel(username="alice", schedule_id=schedule_id, trigger=trigger, created_at=at)
            for _ in range(count)
        )
        session.commit()


def test_a_check_over_the_hourly_limit_waits_until_the_hour_has_room(env: _Env) -> None:
    """The 101st scheduled run of an hour is not lost; it starts when the oldest one is an hour old.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    env.better()
    now = _due(env)
    first = now - timedelta(minutes=20)
    _fill_hour(env, 100, "schedule", first)

    assert env.sweep(now) == []
    assert (env.cycles(), env.plan().status) == ([], "active")
    room = _due(env)
    assert timedelta(0) <= room - (first + timedelta(hours=1)) <= timedelta(seconds=2)

    env.sweep(room)
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]


def test_the_desktop_app_has_no_hourly_limit(env: _Env) -> None:
    """On the user's own computer a full hour holds nothing back.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    now = _due(env)
    _fill_hour(env, 100, "schedule", now)
    env.monkeypatch.setattr(submissions.settings, "local_mode", True)
    assert len(continuous._claim_due(env.store.engine, now)) == 1


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
def test_two_workers_at_once_give_the_last_place_of_the_hour_once(env: _Env) -> None:
    """Two plans of one account are due together and one place is left: one check starts, one waits.

    Args:
        env: Test environment.
    """
    for name in ("first", "second"):
        _enable(env, _incumbent(env, name=name), schedule=DAILY)
    with Session(env.store.engine) as session:
        now = max(at for at in session.scalars(select(ContinuousPlanModel.next_check_at)) if at)
    now += timedelta(seconds=1)
    _fill_hour(env, 99, "schedule", now - timedelta(minutes=1))

    claimed = [item for items in _race(4, lambda: continuous._claim_due(env.store.engine, now)) for item in items]

    assert len(claimed) == 1
    assert len(env.cycles()) == 1


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
def test_a_check_and_a_chat_run_do_not_share_the_last_place_of_the_hour(env: _Env) -> None:
    """A scheduled chat of the account starts right after the check counted the hour: only one of them fits.

    Args:
        env: Test environment.
    """
    with Session(env.store.engine) as session, session.begin():
        # The row that both kinds of run lock.
        session.add(UserModel(email="alice", name="alice", password_hash="x"))
    _enable(env, _incumbent(env), schedule=DAILY)
    now = _due(env)
    _fill_hour(env, 99, "schedule", now - timedelta(minutes=1))
    chat_runs: list[Future[bool]] = []

    def start_chat_run() -> bool:
        """Take a place of the hour the way a scheduled chat does.

        Returns:
            Whether there was one.
        """
        with Session(env.store.engine) as session, session.begin():
            lock_account(session, "alice")
            if next_room(session, "alice", now) is not None:
                return False
            record_run(session, "alice", "chat", "schedule", now)
            return True

    def after(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Start the chat run after the check's count, and give it time to end if nothing holds it.

        Args:
            _connection: Not used.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        if chat_runs or not re.search(r"SELECT schedule_runs\.created_at", statement):
            return
        chat_runs.append(pool.submit(start_chat_run))
        wait(chat_runs, timeout=1)

    event.listen(env.store.engine, "after_cursor_execute", after)
    try:
        with ThreadPoolExecutor(1) as pool:
            claimed = continuous._claim_due(env.store.engine, now)
    finally:
        event.remove(env.store.engine, "after_cursor_execute", after)
    assert (len(claimed), [run.result() for run in chat_runs]) == (1, [False])


@pytest.mark.parametrize("reason", ["funds", "allowance"])
def test_a_plan_an_earlier_version_paused_for_money_recovers_by_itself(env: _Env, reason: str) -> None:
    """The next check of a plan stored as paused for money runs, and the plan is active again.

    Args:
        env: Test environment.
        reason: The stored pause.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    env.better()
    env.edit_plan(status="paused", pause_reason=reason)
    env.sweep(_due(env))
    assert (env.plan().status, env.plan().pause_reason) == ("active", None)
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]


@pytest.mark.parametrize(("late", "status"), [(6, "optimizing"), (9, "skipped")])
def test_a_missed_check_is_caught_up_for_seven_days(env: _Env, late: int, status: str) -> None:
    """After a long stop only the latest missed check runs, and none that is older than a week.

    Args:
        env: Test environment.
        late: Days after the missed check.
        status: What the history shows for it.
    """
    plan = _enable(env, _incumbent(env), schedule={**WEEKLY, "every": 4})
    env.better()
    now = _due(env) + timedelta(days=late)
    env.sweep(now)

    [cycle] = env.cycles()
    assert cycle.status == status
    assert cycle.detail_code == ("continuous.skip_missed" if status == "skipped" else cycle.detail_code)
    assert _due(env) > now
    shown = env.client.get(f"/optimizations/{plan['source_optimization_id']}/continuous").json()["plan"]["cycles"]
    assert [item["id"] for item in shown] == [cycle.id]


def _once(at: datetime) -> dict[str, Any]:
    """Return a rule with one run.

    Args:
        at: When it runs, in UTC.

    Returns:
        The rule.
    """
    return {"frequency": "once", "time": "09:00", "timezone": "UTC", "extra": [at.strftime("%Y-%m-%dT%H:%M")]}


def test_a_one_time_plan_completes_and_starts_again_with_a_new_time(env: _Env) -> None:
    """A single check runs once; only a new time or Run now starts it again.

    Args:
        env: Test environment.
    """
    today = datetime.now(UTC)
    plan = _enable(env, _incumbent(env), schedule=_once(today + timedelta(days=2)))
    env.sweep(_due(env))
    assert (env.plan().status, env.plan().pause_reason, env.plan().next_check_at) == ("ended", "completed", None)
    assert len(env.cycles()) == 1
    assert env.sweep(today + timedelta(days=60)) == []

    path = f"/continuous/{plan['id']}"
    refused = env.client.put(f"{path}/schedule", json=_once(today - timedelta(days=1)))
    assert (refused.status_code, env.plan().status) == (422, "ended")

    changed = env.client.put(f"{path}/schedule", json=_once(today + timedelta(days=5)))
    assert (changed.status_code, changed.json()["status"], changed.json()["pause_reason"]) == (200, "active", None)
    env.sweep(_due(env))
    assert (env.plan().status, len(env.cycles())) == ("ended", 2)


def test_a_waiting_one_time_plan_checks_once_after_its_first_run(env: _Env) -> None:
    """The time passed while the first run still worked, so its check comes right after that run."""
    plan = ContinuousPlanModel(
        status="waiting", schedule="once", schedule_rule=_once(datetime.now(UTC) - timedelta(hours=1))
    )
    now = datetime.now(UTC)
    continuous.settle_waiting(plan, "success", now)
    assert (plan.status, plan.next_check_at) == ("active", now)


def test_run_now_checks_at_once_and_keeps_the_schedule(env: _Env) -> None:
    """Run now starts one check; a second one waits for the first, and the next time stays.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    env.better()
    planned = env.plan().next_check_at
    path = f"/continuous/{plan['id']}/run"
    assert env.client.post(path).status_code == 200
    busy = env.client.post(path)
    assert (busy.status_code, busy.json()["code"]) == (409, "continuous.run_busy")

    env.sweep(datetime.now(UTC) + timedelta(seconds=1))
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]
    assert (env.plan().status, env.plan().next_check_at) == ("active", planned)


@pytest.mark.parametrize("state", [("paused", "user"), ("ended", "completed")])
def test_run_now_works_on_a_paused_or_completed_plan(env: _Env, state: tuple[str, str]) -> None:
    """The one check runs and the plan stays off.

    Args:
        env: Test environment.
        state: The plan's status and reason.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    env.better()
    env.edit_plan(status=state[0], pause_reason=state[1], next_check_at=None)
    assert env.client.post(f"/continuous/{plan['id']}/run").status_code == 200
    env.sweep(datetime.now(UTC) + timedelta(seconds=1))
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]
    assert (env.plan().status, env.plan().pause_reason, env.plan().next_check_at) == (*state, None)


def test_run_now_is_refused_for_a_plan_that_never_started(env: _Env) -> None:
    """A plan whose first run failed has no version to check.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    env.edit_plan(status="ended", pause_reason="failed", next_check_at=None)
    answer = env.client.post(f"/continuous/{plan['id']}/run")
    assert (answer.status_code, answer.json()["code"], env.cycles()) == (409, "continuous.not_eligible", [])


def test_a_new_time_does_not_start_a_plan_that_never_started(env: _Env) -> None:
    """Only a one-time plan that is over takes a new time; a plan without a first version stays ended.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    env.edit_plan(status="ended", pause_reason="failed", next_check_at=None)
    answer = env.client.put(f"/continuous/{plan['id']}/schedule", json=DAILY)
    assert (answer.status_code, answer.json()["code"], env.plan().status) == (409, "continuous.not_eligible", "ended")


@pytest.mark.parametrize(("own", "count"), [(True, 30), (False, 100)])
@pytest.mark.parametrize("action", ["run", "schedule"])
def test_run_now_and_a_new_one_time_run_share_the_hourly_limits(env: _Env, own: bool, count: int, action: str) -> None:
    """The 31st of one schedule and the 101st of the account fail, and nothing changes.

    Args:
        env: Test environment.
        own: Whether the earlier runs are of this plan.
        count: How many fill the limit.
        action: Run now, or a new time for a completed plan.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    env.edit_plan(status="ended", pause_reason="completed", next_check_at=None)
    _fill_hour(env, 1, "schedule", datetime.now(UTC), plan["id"])
    _fill_hour(env, count, "rerun" if action == "run" else "manual", datetime.now(UTC), plan["id"] if own else "other")
    path = f"/continuous/{plan['id']}/{action}"
    new_time = _once(datetime.now(UTC) + timedelta(days=3))
    answer = env.client.post(path) if action == "run" else env.client.put(path, json=new_time)
    assert (answer.status_code, answer.json()["code"]) == (429, "continuous.hour_limit")
    assert (env.cycles(), env.plan().status) == ([], "ended")
    assert (env.plan().schedule_rule or {})["extra"] != new_time["extra"]


def test_pause_drops_a_run_now_that_did_not_start(env: _Env) -> None:
    """Pause also stops a check the customer asked for a moment ago, and the history says so.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env))
    env.better()
    jobs = env.count(JobModel)
    env.client.post(f"/continuous/{plan['id']}/run")
    shown = env.client.post(f"/continuous/{plan['id']}/pause").json()
    assert [(c["status"], c["detail_code"]) for c in shown["cycles"]] == [("skipped", "continuous.skip_paused")]
    env.sweep(datetime.now(UTC) + timedelta(minutes=5))
    assert env.count(JobModel) == jobs


def test_a_plan_that_checks_more_than_hourly_keeps_its_times_until_an_edit(env: _Env) -> None:
    """The one-hour rule holds for new timing only; a stored plan keeps every check it has.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    day = _due(env).strftime("%Y-%m-%d")
    close = {**DAILY, "extra": [f"{day}T09:30"]}
    answer = env.client.put(f"/continuous/{plan['id']}/schedule", json=close)
    assert (answer.status_code, answer.json()["code"]) == (422, "continuous.invalid_schedule")

    env.edit_plan(schedule_rule={**(env.plan().schedule_rule or {}), "extra": close["extra"]})
    now = _due(env)
    env.sweep(now)
    assert _due(env) - now <= timedelta(minutes=30)
    env.sweep(_due(env))
    assert len(env.cycles()) == 2


def _at(env: _Env, now: datetime) -> None:
    """Set the clock of the routes and of the checks.

    Args:
        env: Test environment.
        now: The time they see.
    """

    class _Clock(datetime):
        """A clock that stands still."""

        @classmethod
        def now(cls, tz: Any = None) -> Any:
            """Return the set time.

            Args:
                tz: Not used.

            Returns:
                The time.
            """
            return now

    env.monkeypatch.setattr(continuous, "datetime", _Clock)
    env.monkeypatch.setattr(continuous_routes, "datetime", _Clock)
    env.monkeypatch.setattr(chat_schedule_routes, "datetime", _Clock)


@_both_databases
def test_a_single_check_that_waits_for_room_survives_pause_and_resume(env: _Env) -> None:
    """Its time passed while the hour was full, so Resume starts it now and does not refuse.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    env.better()
    due = _due(env)
    _fill_hour(env, 100, "schedule", due - timedelta(minutes=5))
    assert env.sweep(due) == []
    _at(env, due + timedelta(hours=1))

    assert env.client.post(f"/continuous/{plan['id']}/pause").status_code == 200
    resumed = env.client.post(f"/continuous/{plan['id']}/resume")

    assert (resumed.status_code, resumed.json()["status"]) == (200, "active")
    env.sweep(_due(env))
    assert [cycle.status for cycle in env.cycles()] == ["optimizing"]
    assert (env.plan().status, env.plan().next_check_at) == ("active", None)


def test_a_single_check_too_old_to_catch_up_ends_as_missed(env: _Env) -> None:
    """It never ran, so it is not completed; the customer can give it a new time or run it.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    env.better()
    late = _due(env) + timedelta(days=9)
    env.sweep(late)
    assert [(cycle.status, cycle.detail_code) for cycle in env.cycles()] == [("skipped", "continuous.skip_missed")]
    assert (env.plan().status, env.plan().pause_reason) == ("ended", "missed")

    _at(env, late)
    moved = env.client.put(f"/continuous/{plan['id']}/schedule", json=_once(late + timedelta(days=1)))
    assert (moved.status_code, moved.json()["status"]) == (200, "active")
    env.sweep(late + timedelta(days=30))
    assert env.plan().pause_reason == "missed"
    assert env.client.post(f"/continuous/{plan['id']}/run").status_code == 200


def test_edits_after_each_check_never_give_two_in_an_hour(env: _Env) -> None:
    """A new time inside the hour after the last check is passed over, also after pause and resume.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=DAILY)
    ran = _due(env)
    env.sweep(ran)
    _at(env, ran + timedelta(minutes=1))
    soon = ran + timedelta(minutes=5)

    path = f"/continuous/{plan['id']}"
    moved = env.client.put(f"{path}/schedule", json={**DAILY, "time": soon.strftime("%H:%M")})
    assert moved.status_code == 200
    next_day = (soon + timedelta(days=1)).replace(second=0, microsecond=0)
    assert _due(env) - timedelta(seconds=1) == next_day
    env.client.post(f"{path}/pause")
    assert env.client.post(f"{path}/resume").status_code == 200
    assert _due(env) - timedelta(seconds=1) == next_day

    refused = env.client.put(f"{path}/schedule", json=_once(soon))
    assert (refused.status_code, refused.json()["code"]) == (422, "continuous.invalid_schedule")
    assert _due(env) - timedelta(seconds=1) == next_day
    assert env.client.put(f"{path}/schedule", json=_once(ran + timedelta(hours=1, minutes=1))).status_code == 200


def test_a_finished_single_check_may_run_again_within_the_hour(env: _Env) -> None:
    """A new time for it counts as a start by hand, as for a chat, so the hour does not hold it back.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    ran = _due(env)
    env.sweep(ran)
    _at(env, ran + timedelta(minutes=1))
    soon = ran.replace(second=0, microsecond=0) + timedelta(minutes=10)
    again = env.client.put(f"/continuous/{plan['id']}/schedule", json=_once(soon))
    assert (again.status_code, datetime.fromisoformat(again.json()["next_check_at"])) == (200, soon)


@_both_databases
@pytest.mark.parametrize("kind", ["chat", "optimization"])
@pytest.mark.parametrize(
    ("ran", "edits"),
    [
        (True, [45]),
        (True, [45, 45]),
        (True, [45, 30]),
        (True, [45, 50]),
        (True, [45, 30, 50, 45]),
        (False, [45, 30, 50, 45]),
    ],
    ids=["first edit", "same time", "earlier", "later", "back", "never ran"],
)
def test_a_single_run_moves_freely_until_it_starts(env: _Env, kind: str, ran: bool, edits: list[int]) -> None:
    """Both kinds of schedule accept each new time; a run that is over starts again as one start by hand.

    Args:
        env: Test environment.
        kind: What the schedule starts.
        ran: Whether it ran a minute ago.
        edits: The new times, in minutes after now.
    """
    now = (datetime.now(UTC) + timedelta(days=1)).replace(second=0, microsecond=0)
    started = now - timedelta(minutes=1)
    engine = env.store.engine
    if kind == "optimization":
        schedule_id = _enable(env, _incumbent(env), schedule=_once(started if ran else now + timedelta(hours=9)))["id"]
        if ran:
            env.sweep(started)
            assert env.plan().status == "ended"
    else:
        with Session(engine) as session:
            session.add(AgentConversationModel(id="chat", username="alice", title="Chat"))
            session.flush()
            at = started if ran else now + timedelta(hours=9)
            new = NewSchedule(title="Build", prompt="Check.", kind="once", trust_mode="auto", first_at=at)
            row = create_schedule(session, "alice", "chat", new, now - timedelta(days=1))
            schedule_id = row.id
            if ran:
                row.status, row.reason, row.next_at = "ended", "done", None
                record_run(session, "alice", row.id, "schedule", started)
            session.commit()
    _at(env, now)

    for minutes in edits:
        at = now + timedelta(minutes=minutes)
        rule = ScheduleRule(**_once(at))
        if kind == "optimization":
            answer = env.client.put(f"/continuous/{schedule_id}/schedule", json=rule.model_dump())
            assert answer.status_code == 200, (minutes, answer.text)
            following = env.plan().next_check_at
        else:
            with Session(engine) as session:
                row = session.get_one(ChatScheduleModel, schedule_id)
                set_chat_rule(session, row, rule, now)
                session.commit()
                following = row.next_at
        assert following is not None
        assert as_utc(following) == at

    with Session(engine) as session:
        runs = select(ScheduleRunModel.trigger).where(ScheduleRunModel.schedule_id == schedule_id)
        assert sorted(session.scalars(runs)) == (["rerun", "schedule"] if ran else [])


def test_a_start_by_hand_frees_one_check_only(env: _Env) -> None:
    """After the check that it paid for, the hour holds a repeating plan that becomes a single check.

    Args:
        env: Test environment.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    path = f"/continuous/{plan['id']}/schedule"
    ran = _due(env).replace(second=0, microsecond=0) + timedelta(minutes=1)
    env.sweep(ran)
    _at(env, ran + timedelta(minutes=1))
    again = ran + timedelta(minutes=10)
    assert env.client.put(path, json=_once(again)).status_code == 200
    assert env.client.put(path, json={**DAILY, "time": again.strftime("%H:%M")}).status_code == 200
    env.sweep(again)
    _at(env, again + timedelta(minutes=1))

    refused = env.client.put(path, json=_once(again + timedelta(minutes=30)))
    assert (refused.status_code, refused.json()["code"]) == (422, "continuous.invalid_schedule")
    later = again + timedelta(hours=1, minutes=1)
    assert env.client.put(path, json=_once(later)).status_code == 200
    # The waiting check is a single one now, and still no user started it. Run now is another check.
    assert env.client.post(f"/continuous/{plan['id']}/run").status_code == 200
    assert env.client.put(path, json=_once(again + timedelta(minutes=30))).status_code == 422


@pytest.mark.parametrize(("delay", "resumed"), [(timedelta(seconds=55), 1), (timedelta(minutes=30), 2)])
def test_a_saved_edit_keeps_the_next_hourly_check(env: _Env, delay: timedelta, resumed: int) -> None:
    """The check of 9:00 started late; saving the same hourly rule does not drop the one of 10:00.

    Args:
        env: Test environment.
        delay: How late the check started.
        resumed: Hours to the next check after a pause and a resume, which keep the full hour.
    """
    hourly = {"frequency": "hourly", "timezone": "UTC"}
    plan = _enable(env, _incumbent(env), schedule=hourly)
    slot = _due(env) - timedelta(seconds=1)
    env.sweep(slot + delay)
    _at(env, slot + delay + timedelta(minutes=1))
    for hours in (1, resumed):
        env.client.put(f"/continuous/{plan['id']}/schedule", json=hourly)
        assert _due(env) - timedelta(seconds=1) == slot + timedelta(hours=hours)
        env.client.post(f"/continuous/{plan['id']}/pause")
        env.client.post(f"/continuous/{plan['id']}/resume")


# How a run that began may end, and the status of its job.
_RUN_ENDS = {"ok": "success", "end": "success", "fail": "failed", "stop": "cancelled", "lose": ""}


def _walk(env: _Env, kind: str, first: str, steps: list[tuple[int, str]]) -> list[tuple[int, str, int | None]]:
    """Do the steps on one schedule through its routes and its sweep.

    Args:
        env: Test environment.
        kind: What the schedule starts, ``optimization`` or ``chat``.
        first: The first rule, as in a step.
        steps: Minutes on the clock, and what happens then: ``once 45`` and ``daily 45`` edit the rule to
            that minute, ``start`` lets the sweep start and end what is due, ``begin`` lets it only start,
            ``ok``, ``fail``, ``stop`` and ``lose`` end a run that began, ``end`` does so before the next sweep,
            ``empty`` starts one with an empty wallet, and any other word is the route.

    Returns:
        After each step the status code (0 for what a worker does), the state, and the minute of the next run.
    """
    zero = (datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    engine = env.store.engine

    def rule(words: str) -> dict[str, Any]:
        """Build the rule of a step.

        Args:
            words: The frequency and the minute.

        Returns:
            The rule.
        """
        frequency, minute = words.split()
        at = zero + timedelta(minutes=int(minute))
        return _once(at) if frequency == "once" else {**DAILY, "timezone": "UTC", "time": at.strftime("%H:%M")}

    _at(env, zero - timedelta(hours=1))
    if kind == "optimization":
        schedule_id = _enable(env, _incumbent(env), schedule=rule(first))["id"]
        path = f"/continuous/{schedule_id}"
    else:
        with Session(engine) as session:
            session.add(UserModel(email="alice", name="Alice", password_hash="x"))
            session.add(AgentConversationModel(id="chat", username="alice", title="Chat"))
            session.flush()
            single = first.startswith("once")
            new = NewSchedule(
                title="Build",
                prompt="Check.",
                kind="once" if single else "calendar",
                trust_mode="auto",
                first_at=zero + timedelta(minutes=int(first.split()[1])) if single else None,
                rule=None if single else ScheduleRule(**rule(first)),
            )
            schedule_id = create_schedule(session, "alice", "chat", new, zero - timedelta(hours=1)).id
            session.commit()
        path = f"/chat-schedules/{schedule_id}"

    def work_on_optimization(step: str, now: datetime) -> None:
        """Do what the worker or the run does in a step.

        Args:
            step: The word of the step.
            now: The time.
        """
        if step in ("begin", "empty"):
            env.catalog(**CURRENT_MODELS, **{f"strong{len(trace)}": (60.0 + len(trace), 1e-6)})
        if step == "empty":
            env.set_balance(0)
        for cycle in env.cycles():
            if step in _RUN_ENDS and cycle.status == "optimizing":
                assert cycle.optimization_id is not None
                if step == "lose":
                    env.store.delete_job(cycle.optimization_id)
                else:
                    worse = _result(0.9, 0.1) if step in ("ok", "end") else None
                    _finish(env, cycle.optimization_id, _RUN_ENDS[step], worse, now)
        # What waited for the end of a run starts in the sweep after it.
        for _ in range(0 if step == "end" else 2):
            env.sweep(now)
        env.catalog(**CURRENT_MODELS)
        env.set_balance(10_000)

    def work_on_chat(step: str, now: datetime) -> None:
        """Do what the worker or the run does in a step.

        Args:
            step: The word of the step.
            now: The time.
        """
        with Session(engine) as session:
            if step == "lose" and tokens:
                tokens.clear()
                # The last sign of life is now; another worker finds the loss when the lease runs out.
                session.get_one(ChatScheduleModel, schedule_id).lease_until = now + LEASE
                session.flush()
                assert claim_run(session, schedule_id, now + LEASE, lambda _chat: False) is None
            if step in _RUN_ENDS and tokens:
                outcome = {"ok": "ok", "end": "ok", "fail": "failed", "stop": "stopped"}[step]
                assert settle_run(session, schedule_id, tokens.pop(), RunResult(outcome=outcome), now)
            for _ in range(0 if step == "end" else 2):
                run = claim_run(session, schedule_id, now, lambda _chat: False)
                if run is None or not start_run(session, schedule_id, run.token, now):
                    continue
                if step == "begin":
                    tokens.append(run.token)
                    break
                outcome = "balance" if step == "empty" else "ok"
                assert settle_run(session, schedule_id, run.token, RunResult(outcome=outcome), now)
            session.commit()

    tokens: list[str] = []
    trace: list[tuple[int, str, int | None]] = []
    for minute, step in steps:
        now = zero + timedelta(minutes=minute)
        _at(env, now)
        code = 0
        if tokens:
            # The worker of a run that goes on keeps its lease.
            with Session(engine) as session:
                running = session.get(ChatScheduleModel, schedule_id)
                if running is not None:
                    running.lease_until = now + timedelta(minutes=1)
                    session.commit()
        if step in ("start", "begin", "empty", *_RUN_ENDS):
            (work_on_optimization if kind == "optimization" else work_on_chat)(step, now)
        elif step == "delete":
            code = env.client.delete(path).status_code
        elif " " in step:
            code = env.client.put(f"{path}/schedule", json=rule(step)).status_code
        else:
            code = env.client.post(f"{path}/{step}").status_code
        with Session(engine) as session:
            model: Any = ContinuousPlanModel if kind == "optimization" else ChatScheduleModel
            row = session.get(model, schedule_id)
            if row is None:
                trace.append((code, "gone", None))
                continue
            following = row.next_check_at if kind == "optimization" else row.next_at
            left = None if following is None else round((as_utc(following) - zero) / timedelta(minutes=1))
            trace.append((code, row.status, left))
    with Session(engine) as session:
        records = session.scalars(
            select(ScheduleRunModel)
            .where(ScheduleRunModel.schedule_id == schedule_id)
            .order_by(ScheduleRunModel.created_at)
        ).all()
        last = None
        for record in records:
            if record.trigger == TRIGGER_RERUN:
                last = None
            elif record.trigger == TRIGGER_SCHEDULE:
                started = as_utc(record.created_at)
                assert last is None or started - last >= timedelta(hours=1), (first, steps, trace)
                last = started
    return trace


@pytest.mark.parametrize("kind", ["optimization", "chat"])
@pytest.mark.parametrize(
    ("first", "steps"),
    [
        (
            "once 0",
            [
                (-30, "once 45", 200, "active", 45),
                (-29, "pause", 200, "paused", None),
                (-28, "resume", 200, "active", 45),
                (-27, "resume", 200, "active", 45),
                (-26, "pause", 200, "paused", None),
                (-25, "once 50", 200, "paused", None),
                (-24, "resume", 200, "active", 50),
                (-23, "delete", 204, "gone", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (1, "resume", 409, "ended", None),
                (2, "once 12", 200, "active", 12),
                (3, "pause", 200, "paused", None),
                (4, "resume", 200, "active", 12),
                (5, "resume", 200, "active", 12),
                (6, "once 20", 200, "active", 20),
                (20, "start", 0, "ended", None),
                (21, "once 30", 200, "active", 30),
                (22, "delete", 204, "gone", None),
            ],
        ),
        (
            "once 0",
            [
                (-30, "run", 200, "active", 0),
                (-30, "run", 409, "active", 0),
                (-29, "start", 0, "active", 0),
                (0, "start", 0, "ended", None),
                (1, "run", 200, "ended", None),
                (2, "start", 0, "ended", None),
                (3, "delete", 204, "gone", None),
            ],
        ),
        (
            "once 0",
            [
                (-30, "pause", 200, "paused", None),
                (-29, "run", 200, "paused", None),
                (-28, "start", 0, "paused", None),
                (-27, "resume", 200, "active", 0),
                (-26, "run", 200, "active", 0),
                (-25, "pause", 200, "paused", None),
                (-24, "start", 0, "paused", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "pause", 200, "paused", None),
                (1, "once -5", 422, "paused", None),
                (1, "once 5", 200, "paused", None),
                (2, "delete", 204, "gone", None),
            ],
        ),
        (
            "daily 0",
            [
                (-30, "daily 45", 200, "active", 45),
                (-29, "daily 0", 200, "active", 0),
                (0, "start", 0, "active", 1440),
                (1, "daily 10", 200, "active", 1450),
                (2, "daily 70", 200, "active", 70),
                (3, "pause", 200, "paused", None),
                (4, "resume", 200, "active", 70),
                (5, "resume", 200, "active", 70),
                (6, "delete", 204, "gone", None),
            ],
        ),
        (
            "daily 0",
            [
                (0, "start", 0, "active", 1440),
                (1, "pause", 200, "paused", None),
                (2, "daily 10", 200, "paused", None),
                (3, "resume", 200, "active", 1450),
                (4, "daily 70", 200, "active", 70),
                (5, "daily -5", 200, "active", 1435),
            ],
        ),
        (
            "daily 0",
            [
                (-30, "run", 200, "active", 0),
                (-30, "run", 409, "active", 0),
                (-29, "start", 0, "active", 0),
                (0, "start", 0, "active", 1440),
                (1, "run", 200, "active", 1440),
                (2, "start", 0, "active", 1440),
                (3, "daily 30", 200, "active", 1470),
                (4, "pause", 200, "paused", None),
                (5, "run", 200, "paused", None),
                (6, "start", 0, "paused", None),
                (7, "resume", 200, "active", 1470),
            ],
        ),
        (
            "once 0",
            [
                (-30, "pause", 200, "paused", None),
                (10, "resume", 200, "active", 11),
                (10, "pause", 200, "paused", None),
                (11, "start", 0, "paused", None),
                (12, "resume", 200, "active", 13),
                (12, "start", 0, "active", 13),
                (13, "start", 0, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (1, "pause", 200, "ended", None),
                (2, "run", 200, "ended", None),
                (3, "pause", 200, "ended", None),
                (4, "run", 200, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (30, "start", 0, "ended", None),
                (31, "once 40", 200, "active", 40),
                (32, "pause", 200, "paused", None),
                (45, "resume", 200, "active", 46),
                (46, "start", 0, "ended", None),
                (90, "start", 0, "ended", None),
            ],
        ),
        (
            "daily 0",
            [
                (-30, "once 45", 200, "active", 45),
            ],
        ),
        (
            "daily 0",
            [
                (0, "start", 0, "active", 1440),
                (1, "pause", 200, "paused", None),
                (2, "once 5", 200, "paused", None),
                (6, "resume", 200, "active", 59),
            ],
        ),
        (
            "once 0",
            [
                (-30, "daily 45", 200, "active", 45),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (1, "daily 10", 200, "active", 1450),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (1, "once 30", 200, "active", 30),
                (2, "daily 10", 200, "active", 1450),
            ],
        ),
        (
            "once 0",
            [
                (0, "start", 0, "ended", None),
                (1, "once 30", 200, "active", 30),
                (2, "pause", 200, "paused", None),
                (3, "daily 10", 200, "paused", None),
                (4, "resume", 200, "active", 1450),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (0, "fail", 0, "ended", None),
                (1, "resume", 200, "active", 2),
                (2, "begin", 0, "active", None),
                (2, "fail", 0, "ended", None),
                (3, "resume", 200, "active", 4),
                (3, "pause", 200, "paused", None),
                (4, "start", 0, "paused", None),
                (5, "resume", 200, "active", 6),
                (6, "start", 0, "ended", None),
                (7, "resume", 409, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (90, "lose", 0, "ended", None),
                (91, "start", 0, "ended", None),
                (92, "resume", 200, "active", 93),
            ],
        ),
        (
            "once 0",
            [
                (0, "empty", 0, "ended", None),
                (1, "resume", 200, "active", 2),
                (2, "start", 0, "ended", None),
            ],
        ),
        (
            "daily 0",
            [
                (0, "empty", 0, "active", 1440),
                (1, "pause", 200, "paused", None),
                (2, "resume", 200, "active", 1440),
            ],
        ),
        (
            "once 0",
            [
                (15000, "start", 0, "ended", None),
                (15001, "resume", 200, "active", 15002),
                (15002, "start", 0, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "stop", 0, "ended", None),
                (2, "resume", 200, "active", 3),
            ],
        ),
        (
            "daily 0",
            [
                (0, "begin", 0, "active", 1440),
                (1, "stop", 0, "active", 1440),
            ],
        ),
        (
            "daily 0",
            [
                (0, "begin", 0, "active", 1440),
                (1, "fail", 0, "active", 1440),
                (1440, "begin", 0, "active", 2880),
                (1530, "lose", 0, "active", 2880),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "pause", 200, "paused", None),
                (2, "resume", 200, "active", None),
                (2, "run", 409, "active", None),
                (3, "ok", 0, "ended", None),
                (4, "resume", 409, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "pause", 200, "paused", None),
                (2, "ok", 0, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "pause", 200, "paused", None),
                (2, "fail", 0, "paused", None),
                (3, "resume", 200, "active", 4),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "once 30", 200, "active", 30),
                (2, "ok", 0, "active", 30),
                (30, "start", 0, "ended", None),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "pause", 200, "paused", None),
                (2, "once 30", 200, "paused", None),
                (3, "ok", 0, "paused", None),
                (4, "resume", 200, "active", 59),
            ],
        ),
        (
            "once 0",
            [
                (0, "begin", 0, "active", None),
                (1, "daily 10", 200, "active", 1450),
                (2, "fail", 0, "active", 1450),
            ],
        ),
        (
            "daily 0",
            [
                (0, "begin", 0, "active", 1440),
                (1, "once 30", 422, "active", 1440),
                (1, "once 70", 200, "active", 70),
                (2, "ok", 0, "active", 70),
                (70, "start", 0, "ended", None),
            ],
        ),
        (
            "daily 0",
            [
                (0, "begin", 0, "active", 1440),
                (1, "once 70", 200, "active", 70),
                (71, "start", 0, "active", 70),
            ],
        ),
        (
            "once 0",
            [
                (-30, "resume", 200, "active", 0),
                (1, "resume", 200, "active", 0),
                (1, "start", 0, "ended", None),
            ],
        ),
        (
            "daily 0",
            [
                (-30, "resume", 200, "active", 0),
                (1, "resume", 200, "active", 0),
                (1, "start", 0, "active", 1440),
            ],
        ),
        (
            "once 5",
            [
                (5, "run", 200, "active", 5),
                (5, "start", 0, "ended", None),
            ],
        ),
        (
            "daily 50",
            [
                (0, "run", 200, "active", 50),
                (50, "start", 0, "active", 1490),
                (51, "daily 60", 200, "active", 1500),
            ],
        ),
        (
            "daily 0",
            [
                (0, "begin", 0, "active", 1440),
                (1, "delete", 204, "gone", None),
            ],
        ),
        (
            "daily 0",
            [
                (-5, "run", 200, "active", 0),
                (-5, "begin", 0, "active", 0),
                (5, "ok", 0, "active", 1440),
                (6, "start", 0, "active", 1440),
            ],
        ),
        (
            "once 0",
            [
                (20000, "start", 0, "ended", None),
                (20001, "once 20010", 200, "active", 20010),
                (20010, "start", 0, "ended", None),
                (20011, "resume", 409, "ended", None),
            ],
        ),
        (
            "daily 0",
            [
                (0, "start", 0, "active", 1440),
                (1, "once 70", 200, "active", 70),
                (2, "pause", 200, "paused", None),
                (20000, "resume", 200, "active", 20001),
                (40000, "start", 0, "ended", None),
                (40001, "once 40005", 200, "active", 40005),
            ],
        ),
    ],
    ids=[
        "a single run is edited, paused, resumed and deleted",
        "a single run starts again, and pause and resume keep its time",
        "a run by hand keeps the time of a single run",
        "a paused single run runs by hand, and pause drops a run by hand",
        "a single run takes no time that is over",
        "a repeating rule moves, but not into the hour of its last run",
        "a paused repeating rule keeps the hour too",
        "a run by hand keeps the times of a repeating rule",
        "a single run whose time passed starts a minute after Resume, once",
        "pause after the end changes nothing, and drops a run by hand",
        "a single run that is over never starts again by itself",
        "a repeating rule becomes a single run",
        "a single run that repeated before does not resume in the hour",
        "a single run starts to repeat",
        "an ended single run repeats, but not in the hour",
        "a restarted single run repeats, but not in the hour",
        "a restarted single run repeats after pause and resume, but not in the hour",
        "a single run that failed starts again a minute after Resume",
        "a single run that was lost starts again a minute after Resume",
        "a single run without money starts again a minute after Resume",
        "a repeating rule without money goes on",
        "a single run missed for too long starts a minute after Resume",
        "a stopped single run ends, and may start again",
        "a stopped run leaves a repeating rule on",
        "a failed or lost run leaves a repeating rule on",
        "the end of a single run counts also after pause and resume",
        "a single run that finishes while paused is over",
        "a single run that fails while paused waits for Resume",
        "a new time during a single run starts one more run",
        "a new time during a paused single run keeps the hour",
        "a single run repeats from now on while it goes on",
        "a repeating rule becomes single while a run goes on",
        "a single time that comes during another run waits for it",
        "Resume of an active single run changes nothing",
        "Resume of an active repeating rule keeps a time that is due",
        "a click at the very time of a single run is one run",
        "the hour counts from the start of a run that serves a click and a time",
        "a schedule is deleted during its run",
        "a repeating time that comes during a run by hand is skipped",
        "a missed single run takes a new time, and is done after it",
        "a missed single run that repeated before takes a new time",
    ],
)
def test_both_kinds_of_schedule_act_the_same(
    env: _Env,
    kind: str,
    first: str,
    steps: list[tuple[int, str, int, str, int | None]],
) -> None:
    """Each action gives both kinds the same answer, state and next time.

    Args:
        env: Test environment.
        kind: What the schedule starts.
        first: The first rule.
        steps: The minute, the action, and then the status code, the state and the minute of the next run.
    """
    expected = [(code, state, following) for _minute, _step, code, state, following in steps]
    assert _walk(env, kind, first, [(minute, step) for minute, step, *_rest in steps]) == expected


@pytest.mark.parametrize("kind", ["optimization", "chat"])
def test_both_kinds_share_the_limit_of_starts_by_hand(env: _Env, kind: str) -> None:
    """The 31st start by hand in an hour is refused, by Run now, Resume and an edit of a started run.

    Args:
        env: Test environment.
        kind: What the schedule starts.
    """
    clicks = [(1 + index, step) for index in range(RUN_NOW_PER_SCHEDULE) for step in ("run", "start")]
    steps = [(0, "begin"), (0, "fail"), *clicks, (35, "run"), (35, "resume"), (35, "once 200"), (62, "run")]
    codes = [code for code, _state, _next in _walk(env, kind, "once 0", steps)]
    assert codes == [0, 0, *[200, 0] * RUN_NOW_PER_SCHEDULE, 429, 429, 429, 200]


def _starts(env: _Env) -> list[tuple[str, datetime]]:
    """List what counts as a start, of every schedule.

    Args:
        env: Test environment.

    Returns:
        The trigger and the time of each record, without missed times and dropped clicks.
    """
    with Session(env.store.engine) as session:
        records = session.scalars(select(ScheduleRunModel).order_by(ScheduleRunModel.id)).all()
        return [
            (record.trigger, as_utc(record.created_at))
            for record in records
            if record.outcome != "skipped" and (record.token is not None or record.outcome is None)
        ]


@pytest.mark.parametrize("kind", ["optimization", "chat"])
@pytest.mark.parametrize(
    ("first", "steps", "starts"),
    [
        ("daily 50", [(0, "run"), (50, "start")], ["schedule"]),
        ("once 50", [(0, "run"), (50, "start")], ["schedule"]),
        ("daily 0", [(-5, "run"), (-5, "begin"), (5, "ok"), (6, "start")], ["manual"]),
        ("daily 50", [(0, "run"), (1, "pause"), (2, "resume")], []),
        ("once 0", [(20000, "start"), (20001, "resume")], []),
        ("once 0", [(20000, "start"), (20001, "once 20010")], []),
        ("once 0", [(20000, "start"), (20001, "daily 20010")], []),
        ("once 0", [(0, "start"), (1, "once 10"), (2, "once 12")], ["schedule", "rerun"]),
        ("once 0", [(0, "empty"), (1, "resume"), (1, "pause"), (1, "resume")], ["schedule", "rerun"]),
    ],
    ids=[
        "a click and a repeating time are one start",
        "a click and a single time are one start",
        "a time that comes during a click starts nothing",
        "a dropped click starts nothing",
        "a missed time leaves Resume free",
        "a missed time leaves a new time free",
        "a missed time leaves a repeating rule free",
        "a new time of a done run counts once",
        "Resume of a run that began counts once",
    ],
)
def test_only_a_run_that_started_counts(
    env: _Env, kind: str, first: str, steps: list[tuple[int, str]], starts: list[str]
) -> None:
    """Both kinds count the same starts.

    Args:
        env: Test environment.
        kind: What the schedule starts.
        first: The first rule.
        steps: The minute and the action.
        starts: What triggered each counted start.
    """
    _walk(env, kind, first, steps)
    assert [trigger for trigger, _at in _starts(env)] == starts


@pytest.mark.parametrize("kind", ["optimization", "chat"])
def test_a_dropped_click_leaves_the_hour(env: _Env, kind: str) -> None:
    """Run now and Pause, again and again, start nothing, so the limit is not reached.

    Args:
        env: Test environment.
        kind: What the schedule starts.
    """
    # Two clicks are never at the same moment.
    steps = [(-55 + click, step) for click in range(RUN_NOW_PER_SCHEDULE + 1) for step in ("run", "pause")]
    assert {code for code, _state, _next in _walk(env, kind, "once 0", steps)} == {200}


@pytest.mark.parametrize("single", [True, False])
def test_a_check_that_waits_for_a_review_counts_no_start(env: _Env, single: bool) -> None:
    """A time that comes during a review is skipped, and leaves Resume and a new time free.

    Args:
        env: Test environment.
        single: Whether the plan checks once.
    """
    noon = (datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    daily = {**DAILY, "timezone": "UTC", "time": "12:00"}
    before = noon - timedelta(hours=1)
    _at(env, before)
    path = f"/continuous/{_enable(env, _incumbent(env), schedule=_once(noon) if single else daily)['id']}"
    assert env.client.post(f"{path}/run").status_code == 200
    env.better()
    env.sweep(before)
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    _finish(env, job_id, "success", _result(0.5, 0.9))
    env.sweep(before)
    assert env.cycles()[0].status == "awaiting_review"

    env.sweep(noon)
    assert "continuous.skip_review_pending" in [cycle.detail_code for cycle in env.cycles()]
    assert [trigger for trigger, _at in _starts(env)] == ["manual"]
    _at(env, noon + timedelta(minutes=1))
    if single:
        assert (env.plan().status, env.plan().pause_reason) == ("ended", "missed")
        assert env.client.post(f"{path}/resume").status_code == 200
        assert _due(env) - timedelta(seconds=1) == noon + timedelta(minutes=2)
    else:
        soon = {**daily, "time": "12:30"}
        assert env.client.put(f"{path}/schedule", json=soon).status_code == 200
        assert _due(env) - timedelta(seconds=1) == noon + timedelta(minutes=30)
    assert [trigger for trigger, _at in _starts(env)] == ["manual"]


@pytest.mark.parametrize("status", ["checking", "optimizing", "awaiting_review", "ended"])
def test_a_time_during_a_check_is_skipped_in_a_full_hour(
    env: _Env, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """The time does not move to the hour with room, where it would start a second check.

    Args:
        env: Test environment.
        monkeypatch: Holds the check back.
        status: What the check does when the time comes, or ``ended`` for a run that ends before the sweep.
    """
    _enable(env, _incumbent(env), schedule=HALF_A_DAY_AWAY)
    due = _due(env)
    before = due - timedelta(minutes=5)
    env.client.post(f"/continuous/{env.plan().id}/run")
    env.better()
    if status == "checking":
        monkeypatch.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
    env.sweep(before)
    if status == "awaiting_review":
        job_id = env.cycles()[0].optimization_id
        assert job_id is not None
        _finish(env, job_id, "success", _result(0.5, 0.9))
        env.sweep(before)
    assert env.cycles()[0].status == ("optimizing" if status == "ended" else status)
    if status == "ended":
        job_id = env.cycles()[0].optimization_id
        assert job_id is not None
        _at(env, due + timedelta(seconds=30))
        _finish(env, job_id, "success", _result(0.9, 0.1), due + timedelta(seconds=10))
    _fill_hour(env, RUNS_PER_HOUR, "schedule", due - timedelta(minutes=1), "other")
    env.sweep(due + timedelta(seconds=30))
    assert _due(env) - timedelta(days=1) == due


def test_a_waiting_click_does_not_take_the_time_in_a_full_hour(env: _Env) -> None:
    """The click runs by hand, and the time waits for the hour with room.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=HALF_A_DAY_AWAY)
    due = _due(env)
    env.client.post(f"/continuous/{env.plan().id}/run")
    _fill_hour(env, RUNS_PER_HOUR, "schedule", due - timedelta(minutes=1), "other")
    env.sweep(due)
    assert due < _due(env) < due + timedelta(hours=1)
    assert [trigger for trigger, _at in _starts(env)].count("manual") == 1


@pytest.mark.parametrize("taken_over", [False, True])
def test_a_check_that_a_pause_stops_counts_no_start(
    env: _Env, monkeypatch: pytest.MonkeyPatch, taken_over: bool
) -> None:
    """A pause between the claim and the check leaves no record, also after a second worker took the check.

    Args:
        env: Test environment.
        monkeypatch: Holds the check back.
        taken_over: Whether the first worker died.
    """
    plan = _enable(env, _incumbent(env), schedule=_once(datetime.now(UTC) + timedelta(days=1)))
    due = _due(env)
    with monkeypatch.context() as held:
        held.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
        env.sweep(due)
        if taken_over:
            due += continuous.CYCLE_LEASE + timedelta(minutes=1)
            env.sweep(due)
    assert [trigger for trigger, _at in _starts(env)] == ["schedule"]
    _at(env, due)
    assert env.client.post(f"/continuous/{plan['id']}/pause").status_code == 200
    cycle = env.cycles()[0]
    assert cycle.lease_token is not None
    continuous.process_cycle(env.store, cycle.id, cycle.lease_token, now=due)
    assert [c.detail_code for c in env.cycles()] == ["continuous.skip_paused"]
    assert _starts(env) == []

    assert env.client.post(f"/continuous/{plan['id']}/resume").status_code == 200
    assert (_starts(env), _due(env) - timedelta(seconds=1)) == ([], due + timedelta(minutes=1))


def test_a_pause_drops_a_click_that_a_worker_holds(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """The click counts no start when its check did not begin.

    Args:
        env: Test environment.
        monkeypatch: Holds the check back.
    """
    plan = _enable(env, _incumbent(env))
    env.client.post(f"/continuous/{plan['id']}/run")
    monkeypatch.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
    env.sweep(datetime.now(UTC) + timedelta(minutes=1))
    assert [trigger for trigger, _at in _starts(env)] == ["manual"]
    env.client.post(f"/continuous/{plan['id']}/pause")
    assert _starts(env) == []


@_both_databases
@pytest.mark.parametrize("kind", ["chat", "optimization"])
@pytest.mark.parametrize(
    ("ended", "starts"),
    [(-1, ["manual", "schedule"]), (0, ["manual"]), (1, ["manual"])],
    ids=["before", "at", "after"],
)
def test_a_time_during_a_run_is_skipped_though_the_run_ended_before_the_sweep(
    env: _Env, kind: str, ended: int, starts: list[str]
) -> None:
    """The end of the run decides, not the sweep that sees it.

    Args:
        env: Test environment.
        kind: What the schedule starts.
        ended: Minutes between the due time and the end of the run.
        starts: What counts as a start after the sweep.
    """
    steps = [(-9, "run"), (-8, "begin"), (ended, "end"), (2, "start")]
    assert _walk(env, kind, "daily 0", steps)[-1] == (0, "active", 24 * 60)
    assert [trigger for trigger, _at in _starts(env)] == starts


@pytest.mark.parametrize("kind", ["chat", "optimization"])
def test_a_time_after_the_end_of_the_run_is_still_caught_up(env: _Env, kind: str) -> None:
    """Only the times up to the end of the run are skipped when the sweep comes a day later.

    Args:
        env: Test environment.
        kind: What the schedule starts.
    """
    day = 24 * 60
    steps = [(-9, "run"), (-8, "begin"), (1, "end"), (day + 5, "start")]
    assert _walk(env, kind, "daily 0", steps)[-1] == (0, "active", 2 * day)
    assert [trigger for trigger, _at in _starts(env)] == ["manual", "schedule"]


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_time_before_the_decision_on_a_review_is_skipped(env: _Env, decision: str) -> None:
    """A review that ends between the time and the sweep skips the time, though its run ended long before.

    Args:
        env: Test environment.
        decision: What the customer decides.
    """
    zero = (datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    _at(env, zero - timedelta(hours=1))
    plan = _enable(env, _incumbent(env), schedule={**DAILY, "timezone": "UTC", "time": "12:00"})
    env.client.post(f"/continuous/{plan['id']}/run")
    env.catalog(**CURRENT_MODELS, strong=(60.0, 1e-6))
    env.sweep(zero - timedelta(minutes=50))
    (cycle,) = env.cycles()
    assert cycle.optimization_id is not None
    _finish(env, cycle.optimization_id, "success", _result(0.5, 0.95), zero - timedelta(minutes=40))
    env.sweep(zero - timedelta(minutes=39))
    assert env.cycles()[0].status == "awaiting_review"
    _at(env, zero + timedelta(seconds=20))
    answer = env.client.post(f"/continuous/{plan['id']}/cycles/{cycle.id}/{decision}")
    assert answer.status_code == 200, answer.text
    # A click after the decision is a run of its own, as the time is skipped already.
    _at(env, zero + timedelta(seconds=40))
    assert env.client.post(f"/continuous/{plan['id']}/run").status_code == 200
    env.sweep(zero + timedelta(minutes=1))
    codes = [row.detail_code for row in env.cycles() if row.id != cycle.id]
    assert len(codes) == 2
    assert codes.count("continuous.skip_review_pending") == 1
    assert [trigger for trigger, _at in _starts(env)] == ["manual", "manual"]


def test_a_slow_check_skips_the_time_that_came_before_its_outcome(env: _Env) -> None:
    """A check that starts no run ends with its outcome; one that was itself skipped worked on nothing.

    Args:
        env: Test environment.
    """
    zero = (datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    _at(env, zero - timedelta(hours=1))
    plan = _enable(env, _incumbent(env), schedule={**DAILY, "timezone": "UTC", "time": "12:00"})
    env.client.post(f"/continuous/{plan['id']}/run")
    _at(env, zero + timedelta(seconds=20))
    env.sweep(zero - timedelta(minutes=1))
    assert env.cycles()[0].status == "skipped"
    env.sweep(zero + timedelta(minutes=1))
    assert [row.detail_code for row in env.cycles()][1:] == ["continuous.skip_busy"]
    # The skipped time was closed after this one, and it holds nothing back.
    _at(env, zero + timedelta(days=1, minutes=1))
    with Session(env.store.engine) as session:
        session.scalars(
            select(ContinuousCycleModel).where(ContinuousCycleModel.detail_code == "continuous.skip_busy")
        ).one().updated_at = zero + timedelta(days=1, seconds=30)
        session.commit()
    env.sweep(zero + timedelta(days=1, minutes=1))
    assert [trigger for trigger, _at in _starts(env)] == ["manual", "schedule"]


@pytest.mark.parametrize("kind", ["chat", "optimization"])
@pytest.mark.parametrize("sweeps", [[], [(0, "start")]], ids=["swept after the run", "swept during the run"])
def test_a_one_time_schedule_runs_after_the_run_that_passed_its_time(
    env: _Env, kind: str, sweeps: list[tuple[int, str]]
) -> None:
    """A one-time schedule has no later time, so its time is not skipped.

    Args:
        env: Test environment.
        kind: What the schedule starts.
        sweeps: Sweeps while the run by hand still works.
    """
    steps = [(-9, "run"), (-8, "begin"), *sweeps, (1, "end"), (2, "start")]
    assert _walk(env, kind, "once 0", steps)[-1] == (0, "ended", None)
    assert [trigger for trigger, _at in _starts(env)] == ["manual", "schedule"]


@pytest.mark.parametrize("kind", ["chat", "optimization"])
def test_a_click_after_the_run_that_passed_the_time_is_one_run_by_hand(env: _Env, kind: str) -> None:
    """The time is skipped already, so the click does not become its run.

    Args:
        env: Test environment.
        kind: What the schedule starts.
    """
    steps = [(-9, "run"), (-8, "begin"), (1, "ok"), (2, "run"), (3, "start")]
    assert _walk(env, kind, "daily 0", steps)[-1] == (0, "active", 24 * 60)
    assert [trigger for trigger, _at in _starts(env)] == ["manual", "manual"]


@pytest.mark.parametrize("seed", range(12))
def test_random_actions_give_both_kinds_the_same(env: _Env, seed: int) -> None:
    """Any order of actions gives both kinds the same answers, states and times.

    Args:
        env: Test environment.
        seed: Which order.
    """
    chance = random.Random(seed)
    minute, steps = -30, []
    for _ in range(16):
        minute += chance.choice((1, 1, 2, 9, 31, 61))
        step = chance.choice(
            ["start", "begin", "ok", "fail", "stop", "lose", "empty", "run", "pause"]
            + ["resume", "once", "daily", "end"] * 2
        )
        if step == "end":
            # A run ends just before, at or just after a time, and the sweep comes a minute later.
            rule = f"{chance.choice(('once', 'daily', 'daily'))} {minute + 3}"
            steps += [(minute, rule), (minute + 1, "run"), (minute + 1, "begin")]
            minute += chance.choice((2, 3, 4))
        if step in ("once", "daily"):
            step = f"{step} {minute + chance.choice((-5, 1, 10, 30, 70))}"
        steps.append((minute, step))
        if step == "end":
            minute += 1
            steps.append((minute, "start"))
    first = chance.choice(("once 0", "daily 0"))

    optimization = _walk(env, "optimization", first, steps)
    of_optimization = _starts(env)
    chat = _walk(env, "chat", first, steps)
    works, rule = False, first
    for index, (minute, step) in enumerate(steps):
        works = step == "begin" or (works and step not in _RUN_ENDS)
        if step == "end":
            # The next sweep sees the end of a check, and the step after this one compares it.
            continue
        next_minute = chat[index][2]
        rule = step if step.startswith(("once", "daily")) and chat[index][0] == 200 else rule
        skips = works and rule.startswith("daily") and next_minute is not None and next_minute <= minute
        # Both kinds skip a time that comes during a run: a check at once, a chat when its run ends.
        shown = 2 if skips else 3
        assert optimization[index][:shown] == chat[index][:shown], (first, steps[: index + 1])
    assert _starts(env)[len(of_optimization) :] == of_optimization, (first, steps)


def test_a_refused_click_changes_nothing_on_the_plan(env: _Env) -> None:
    """The click gets the answer; the plan keeps its state and its times, and no check is queued.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    _fill_hour(env, RUNS_PER_HOUR, "manual", datetime.now(UTC) - timedelta(minutes=5))

    def stored() -> dict[str, Any]:
        """Read every column.

        Returns:
            Values by column name.
        """
        plan = env.plan()
        return {column.key: getattr(plan, column.key) for column in ContinuousPlanModel.__table__.columns}

    before = stored()
    answer = env.client.post(f"/continuous/{env.plan().id}/run")
    assert (answer.status_code, answer.json()["code"]) == (429, "continuous.hour_limit")
    assert (stored(), env.cycles(), len(_starts(env))) == (before, [], RUNS_PER_HOUR)


@_both_databases
def test_a_busy_plan_does_not_take_the_last_place_of_the_hour(env: _Env) -> None:
    """Its due check starts nothing, so the other plan that is due starts at its own time.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=HALF_A_DAY_AWAY)
    due = _due(env)
    _enable(env, _incumbent(env, name="Second answers"), schedule=HALF_A_DAY_AWAY)
    with Session(env.store.engine) as session:
        # The sweep takes plans with the same time in this order.
        busy, free = session.scalars(select(ContinuousPlanModel.id).order_by(ContinuousPlanModel.id)).all()
    env.better()
    assert env.client.post(f"/continuous/{busy}/run").status_code == 200
    env.sweep(due - timedelta(minutes=5))
    _fill_hour(env, RUNS_PER_HOUR - 1, "schedule", due - timedelta(minutes=1))

    env.sweep(due)

    with Session(env.store.engine) as session:
        times = [session.get_one(ContinuousPlanModel, key).next_check_at for key in (busy, free)]
        started = session.scalars(
            select(ScheduleRunModel.schedule_id).where(
                ScheduleRunModel.schedule_id.in_((busy, free)), ScheduleRunModel.trigger == TRIGGER_SCHEDULE
            )
        ).all()
    assert started == [free]
    assert [at and as_utc(at) for at in times] == [due - timedelta(seconds=1) + timedelta(days=1)] * 2
    assert [cycle.detail_code for cycle in env.cycles() if cycle.plan_id == busy and cycle.status == "skipped"] == [
        "continuous.skip_busy"
    ]


@_both_databases
@pytest.mark.parametrize("how", ["checking", "submitting", "scheduled", "by_hand", "no_run"])
def test_a_service_that_returns_days_later_catches_up_once(
    env: _Env, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """A run that the service lost does not work on, so the times after its last event were missed.

    Args:
        env: Test environment.
        monkeypatch: Lets the worker die during the check.
        how: What went on when the service went away; ``submitting`` is a check that may be paid already.
    """
    _enable(env, _incumbent(env), schedule=HALF_A_DAY_AWAY)
    due = _due(env)
    began = due - timedelta(minutes=30) if how == "by_hand" else due
    back = due + timedelta(days=3, hours=1)
    env.better()
    if how == "by_hand":
        assert env.client.post(f"/continuous/{env.plan().id}/run").status_code == 200
    if how in ("checking", "submitting"):
        with monkeypatch.context() as patch_check:
            patch_check.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
            env.sweep(began)
        if how == "submitting":
            env.edit_cycle(env.cycles()[0].id, started_at=began)
    elif how != "no_run":
        env.sweep(began)
        job_id = env.cycles()[0].optimization_id
        assert job_id is not None
        with Session(env.store.engine) as session:
            session.add(ProgressEventModel(optimization_id=job_id, timestamp=began + timedelta(minutes=1)))
            session.commit()
        _lose_run(env, job_id, back)
    before = len(_starts(env))
    env.catalog(**CURRENT_MODELS, stronger=(70.0, 1e-6))
    _at(env, back)
    for minute in range(3):
        env.sweep(back + timedelta(minutes=minute))
    # A check that never submitted is tried again, and that is the catch-up.
    assert [trigger for trigger, _at_time in _starts(env)[before:]] == ([] if how == "checking" else ["schedule"])
    assert _due(env) == due + timedelta(days=4)
    submitted = [cycle.optimization_id for cycle in env.cycles() if cycle.optimization_id is not None]
    assert len(submitted) == len(set(submitted)) == (2 if how in ("scheduled", "by_hand") else 1)


def test_a_lost_run_still_skips_the_times_before_its_last_event(env: _Env) -> None:
    """The run worked at that time, so only later times were missed.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    env.better()
    env.sweep(due)
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    with Session(env.store.engine) as session:
        session.add(ProgressEventModel(optimization_id=job_id, timestamp=due + timedelta(days=1, minutes=1)))
        session.commit()
    back = due + timedelta(days=1, hours=1)
    _lose_run(env, job_id, back)
    _at(env, back)
    env.sweep(back)
    assert [trigger for trigger, _at_time in _starts(env)] == ["schedule"]
    assert _due(env) == due + timedelta(days=2)


def test_a_restart_on_the_same_day_never_pays_a_check_twice(env: _Env) -> None:
    """The time of the lost run is used, and no other time came.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    env.better()
    env.sweep(due)
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    _lose_run(env, job_id, due + timedelta(minutes=10))
    _at(env, due + timedelta(minutes=10))
    for minute in (10, 11, 60):
        env.sweep(due + timedelta(minutes=minute))
    assert [cycle.optimization_id for cycle in env.cycles()] == [job_id]
    assert [trigger for trigger, _at_time in _starts(env)] == ["schedule"]


@pytest.mark.parametrize("submitting", [False, True])
def test_a_lost_check_and_a_full_hour_still_give_one_run(
    env: _Env, monkeypatch: pytest.MonkeyPatch, submitting: bool
) -> None:
    """A check that is tried again is the catch-up itself; one that may be paid gets its catch-up when the hour has room.

    Args:
        env: Test environment.
        monkeypatch: Lets the worker die during the check.
        submitting: Whether the lost check may be paid already.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    env.better()
    with monkeypatch.context() as patch_check:
        patch_check.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
        env.sweep(due)
    if submitting:
        env.edit_cycle(env.cycles()[0].id, started_at=due)
    back = due + timedelta(days=3, hours=1)
    _fill_hour(env, RUNS_PER_HOUR, "schedule", back - timedelta(minutes=30))
    _at(env, back)
    env.sweep(back)
    runs = [cycle.optimization_id for cycle in env.cycles() if cycle.optimization_id is not None]
    assert len(runs) == (0 if submitting else 1)
    if runs:
        _finish(env, runs[0], "success", _result(0.9, 0.1), back + timedelta(minutes=5))
        assert _due(env) == due + timedelta(days=4)
    env.catalog(**CURRENT_MODELS, stronger=(70.0, 1e-6))
    for minute in (31, 32):
        _at(env, back + timedelta(minutes=minute))
        env.sweep(back + timedelta(minutes=minute))
    assert len([cycle for cycle in env.cycles() if cycle.optimization_id is not None]) == 1
    assert _due(env) == due + timedelta(days=4)


def _work(env: _Env, optimization_id: str, began: datetime, seen: datetime | None, lease: datetime) -> None:
    """Put a run on a worker.

    Args:
        env: Test environment.
        optimization_id: The run.
        began: When it began.
        seen: When it wrote its only event; ``None`` for a run without one.
        lease: When its worker's lease ends.
    """
    with Session(env.store.engine) as session:
        job = session.get_one(JobModel, optimization_id)
        job.status, job.started_at, job.lease_expires_at = "running", began, lease
        if seen is not None:
            session.add(ProgressEventModel(optimization_id=optimization_id, timestamp=seen))
        session.commit()


def _budget_reads(env: _Env, optimization_id: str) -> dict[str, Any]:
    """Change what every later read of a run's budget reports; the budgets of other runs stay real.

    Args:
        env: Test environment.
        optimization_id: The run.

    Returns:
        The snapshot fields to replace; a test fills and empties it.
    """
    budget_id = env.store.get_job(optimization_id).get("execution_budget_id")
    original, fields = BudgetService.get, {}

    def _get(self: BudgetService, asked: str, username: str, **kwargs: Any) -> Any:
        """Report the real budget with the replaced fields.

        Args:
            self: The service.
            asked: Budget to read.
            username: Its owner.
            **kwargs: Other read options.

        Returns:
            The snapshot.
        """
        snapshot = original(self, asked, username, **kwargs)
        return replace(snapshot, **fields) if asked == budget_id else snapshot

    env.monkeypatch.setattr(BudgetService, "get", _get)
    return fields


def _recover(env: _Env, now: datetime) -> None:
    """Run the real sweep that resumes or ends the runs that lost their worker.

    Args:
        env: Test environment.
        now: Sweep time.
    """
    _at(env, now)
    env.monkeypatch.setattr(remote, "datetime", continuous.datetime)
    env.store._checkpoints = remote.PostgresCheckpointBlobStore(env.store.engine)
    env.store.recover_orphaned_jobs()


# How the run of a daily check ends, and the status it has then. The last five lost their worker.
_ENDS = {
    "finished": "success",
    "failed": "failed",
    "stopped by the user": "cancelled",
    "used its whole budget": "stopped",
    "interrupted": "failed",
    "no budget to resume": "stopped",
    "waits for usage, then fails": "failed",
    "waits for usage, then resumes": "running",
    "dies before its first event": "failed",
}


@_both_databases
@pytest.mark.parametrize("due_time", ["before the end", "in the outage", "in the recovery", "after the return"])
@pytest.mark.parametrize("how", list(_ENDS))
def test_each_end_of_a_run_gives_the_next_time_its_one_answer(env: _Env, how: str, due_time: str) -> None:
    """A time during the work is skipped once; any other time gives one run, also when the service was away.

    A run that resumes still works, so it skips the time in every column.

    Args:
        env: Test environment.
        how: How the run of the first day ends.
        due_time: When the time of the second day comes.
    """
    silent = how == "dies before its first event"
    if silent and due_time == "before the end":
        pytest.skip("Nothing shows that this run still worked.")
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    second = due + timedelta(days=1)
    env.better()
    env.sweep(due)
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    env.catalog(**CURRENT_MODELS, stronger=(70.0, 1e-6))
    ended = second + timedelta(seconds=30) if due_time == "before the end" else due + timedelta(minutes=2)
    back = (
        second
        + {
            "before the end": timedelta(hours=1),
            "in the outage": timedelta(hours=1),
            "in the recovery": -timedelta(minutes=5),
            "after the return": -timedelta(hours=1),
        }[due_time]
    )
    closed = how in ("finished", "failed", "stopped by the user", "used its whole budget")
    seen = due + timedelta(minutes=1) if closed else ended
    _work(env, job_id, due, None if silent else seen, ended + timedelta(minutes=2))
    budget = _budget_reads(env, job_id)
    if closed:
        _finish(env, job_id, _ENDS[how], _result(0.9, 0.1) if how == "finished" else None, ended)
        if how == "used its whole budget":
            evidence = {"final_evaluation_reason": "budget_reached"}
            env.store.update_job(job_id, stop_reason="budget_reached", terminal_evidence=evidence)
    elif how == "no budget to resume":
        budget["available_cents"] = 0
    elif how.startswith("waits"):
        budget["pending_operations"] = 1
    else:
        env.store.update_job(job_id, attempts=remote.settings.job_max_attempts)

    minutes = {back + timedelta(minutes=minute) for minute in range(20)}
    minutes |= {second + timedelta(minutes=minute) for minute in (*range(-2, 5), 23 * 60)}
    for now in sorted(minute for minute in minutes if minute >= back):
        if how == "waits for usage, then resumes" and now >= back + timedelta(minutes=8):
            budget.clear()
        _at(env, now)
        env.sweep(now)
        _recover(env, now)
        if env.store.get_job(job_id)["status"] == "pending":
            _work(env, job_id, now, now, now + timedelta(days=9))

    assert env.store.get_job(job_id)["status"] == _ENDS[how]
    runs = 0 if due_time == "before the end" or how == "waits for usage, then resumes" else 1
    assert [trigger for trigger, _started_at in _starts(env)] == ["schedule"] * (1 + runs)
    # One answer and no record for each sweep that waited for the recovery.
    first, answer = env.cycles()
    assert first.optimization_id == job_id
    assert (answer.optimization_id is not None, answer.detail_code == "continuous.skip_busy") == (runs == 1, runs == 0)
    assert _due(env) == due + timedelta(days=2)


@_both_databases
def test_a_plan_that_waits_for_a_recovery_holds_no_other_plan_back(env: _Env) -> None:
    """The plan stays due and writes nothing, and the other plan starts in the same sweep.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=HALF_A_DAY_AWAY)
    due = _due(env)
    _enable(env, _incumbent(env, name="Second answers"), schedule=HALF_A_DAY_AWAY)
    with Session(env.store.engine) as session:
        # The sweep takes plans with the same time in this order.
        waits, free = session.scalars(select(ContinuousPlanModel.id).order_by(ContinuousPlanModel.id)).all()
    env.better()
    assert env.client.post(f"/continuous/{waits}/run").status_code == 200
    env.sweep(due - timedelta(minutes=30))
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    _work(env, job_id, due - timedelta(minutes=30), None, due - timedelta(minutes=20))

    env.sweep(due)
    env.sweep(due + timedelta(minutes=1))

    with Session(env.store.engine) as session:
        times = [session.get_one(ContinuousPlanModel, key).next_check_at for key in (waits, free)]
    slot = due - timedelta(seconds=1)
    assert [at and as_utc(at) for at in times] == [slot, slot + timedelta(days=1)]
    assert sorted(cycle.plan_id for cycle in env.cycles()) == sorted((waits, free))


def test_a_run_that_recovery_ends_during_the_sweep_keeps_its_catch_up(env: _Env) -> None:
    """The sweep saw the run open and then finds it ended, so the next sweep decides about the time.

    Args:
        env: Test environment.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    env.better()
    env.sweep(due)
    job_id = env.cycles()[0].optimization_id
    assert job_id is not None
    _work(env, job_id, due, due + timedelta(minutes=1), due + timedelta(minutes=3))
    env.catalog(**CURRENT_MODELS, stronger=(70.0, 1e-6))
    back = due + timedelta(days=1, hours=1)
    _at(env, back)
    with env.monkeypatch.context() as patch_sweep:
        # This step comes after the review of the open checks and before the due times.
        patch_sweep.setattr(continuous, "_settle_waiting_plans", lambda *_args: _lose_run(env, job_id, back))
        env.sweep(back)
    assert len(env.cycles()) == 1
    env.sweep(back + timedelta(minutes=1))
    assert [trigger for trigger, _started_at in _starts(env)] == ["schedule", "schedule"]
    assert _due(env) == due + timedelta(days=2)


@_both_databases
@pytest.mark.parametrize("submitting", [False, True])
def test_a_check_that_is_tried_again_counts_in_the_hour_of_its_run(env: _Env, submitting: bool) -> None:
    """The retry starts the run, so it takes a place of that hour; a check that is only closed takes none.

    Args:
        env: Test environment.
        submitting: Whether the lost check may be paid already, so that it is not tried again.
    """
    _enable(env, _incumbent(env), schedule=DAILY)
    due = _due(env)
    env.better()
    with env.monkeypatch.context() as patch_check:
        patch_check.setattr(continuous, "process_cycle", lambda *_args, **_kwargs: None)
        env.sweep(due)
    if submitting:
        env.edit_cycle(env.cycles()[0].id, started_at=due)
    back = due + timedelta(hours=5)
    _fill_hour(env, RUNS_PER_HOUR - 1, "schedule", back)
    _at(env, back)
    env.sweep(back)
    assert _starts(env)[0] == ("schedule", due if submitting else back)
    with Session(env.store.engine) as session:
        room = next_room(session, "alice", back + timedelta(minutes=1))
    assert (room is None) == submitting
