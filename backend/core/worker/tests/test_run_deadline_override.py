"""Tests for the removed per-run deadline and the sandbox provider on a repository run (SKY-1034, SKY-606)."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from core.api.routers.submissions import _persistable_payload
from core.billing.protected_execution import bind_protected_sandbox
from core.billing.tests.test_protected_execution_local import _Gateway, local_settings  # noqa: F401
from core.config import Settings
from core.models.blackbox import BlackboxRunRequest
from core.service_gateway.optimization.blackbox.repo_tree import REPO_SNAPSHOT_KEY
from core.storage.base import JobStore
from core.storage.models import ContinuousPlanModel

from .. import continuous, repo_staging
from .. import engine as engine_module
from ..engine import BackgroundWorker, reset_worker_for_tests
from .conftest import FakeJobStore
from .mocks import make_mp_context, make_result_event
from .test_repo_staging import _binding
from .test_repo_staging import _Gateway as _ScorerGateway

_OVERVIEW = {"optimization_type": "blackbox", "username": "alice"}


@pytest.fixture(autouse=True)
def _reset_global_worker() -> Iterator[None]:
    """Reset the module-level worker singleton around each test."""
    reset_worker_for_tests()
    yield
    reset_worker_for_tests()


def _request(**extra: Any) -> BlackboxRunRequest:
    """Build a minimal repository run request.

    Args:
        **extra: More request fields.

    Returns:
        The validated request.
    """
    return BlackboxRunRequest(
        username="alice",
        recipe="repo",
        scorer={"kind": "python", "metric_code": "def score(candidate, case=None): return 1.0"},
        target={"kind": "repo", "repo": {"repository": "acme/app", "editable_paths": ["src"]}},
        reflection_model_config={"name": "gpt-4o"},
        **extra,
    )


def _bind_kwargs(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one stored repository job and return the arguments it binds its sandbox with.

    Args:
        payload: The stored run request.

    Returns:
        The keyword arguments the engine passed to the sandbox bind.
    """
    store = FakeJobStore()
    store.engine = MagicMock()
    store.seed_job(
        "repo-deadline",
        payload=payload,
        payload_overview=_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker = BackgroundWorker(
        job_store=cast(JobStore, store),
        num_workers=1,
        poll_interval=1.0,
    )
    worker.enqueue_job("repo-deadline")
    gateway = MagicMock()
    gateway.protect_payload.side_effect = lambda payload, **kwargs: payload
    gateway.cost_ceiling_cents.return_value = 100

    def stage(payload: dict, **kwargs: object) -> tuple[dict, MagicMock]:
        """Stage the repository the way the real step leaves the payload."""
        payload["target"]["repo"][engine_module.ENVIRONMENT_KEY] = {}
        payload[REPO_SNAPSHOT_KEY] = {}
        return payload, MagicMock()

    ctx, _proc = make_mp_context(exitcode=0, result_events=[make_result_event()])
    with contextlib.ExitStack() as stack:
        for target, kwargs in (
            ("notify_job_completed", {}),
            ("record_server_event", {}),
            ("validate_blackbox_payload", {}),
            ("payload_uses_token_source", {"return_value": False}),
            ("ModelGateway", {"return_value": gateway}),
            ("BudgetService", {}),
            ("BudgetRuntime", {}),
            ("protected_image", {"return_value": None}),
            ("resolve_execution_credentials", {"side_effect": lambda payload, **kwargs: payload}),
            ("host_proposer", {"return_value": None}),
            ("stage_repository", {"side_effect": stage}),
            ("check_repository", {"return_value": []}),
            ("infer_repo_setup", {"return_value": None}),
            ("bind_repo_scorer", {}),
            ("has_exposed_execution_credentials", {"return_value": False}),
            ("publish_improvement", {}),
        ):
            stack.enter_context(patch(f"core.worker.engine.{target}", **kwargs))
        stack.enter_context(patch("core.worker.engine.mp.get_context", return_value=ctx))
        bind = stack.enter_context(patch("core.worker.engine.bind_protected_sandbox"))
        stack.enter_context(patch.object(worker, "_record_repo_commit"))
        stack.enter_context(patch.object(worker, "_record_repo_environment", return_value=None))
        stack.enter_context(patch.object(worker, "_close_budget_gateway", return_value=(None, None)))
        worker._process_job("repo-deadline", 0)
    bind.assert_called_once()
    assert "lifetime_seconds" not in bind.call_args.kwargs
    return bind.call_args.kwargs


def _stored_with_deadline() -> dict[str, Any]:
    """Build the stored payload of a run from before SKY-1034, which holds a deadline override.

    Returns:
        The stored run request with ``deadline_seconds``.
    """
    return {**_request().model_dump(mode="json", by_alias=True), "deadline_seconds": 120}


def test_a_request_drops_the_removed_deadline_field() -> None:
    """A request with the removed field still loads, at any value, and the model does not keep it."""
    for value in (120, 59):
        assert "deadline_seconds" not in _request(deadline_seconds=value).model_dump(mode="json", by_alias=True)


def test_a_stored_run_with_a_deadline_binds_no_guest_lifetime() -> None:
    """A run stored with a deadline override starts, and its sandbox bind gets no shorter guest lifetime."""
    assert "guest_lifetime_seconds" not in _bind_kwargs(_stored_with_deadline())


def test_stored_run_binds_its_chosen_sandbox_provider() -> None:
    """A run that names a sandbox provider binds its boxes on that provider (SKY-606)."""
    payload = _request(sandbox_provider="vercel").model_dump(mode="json", by_alias=True)

    assert _bind_kwargs(payload)["provider"] == "vercel"


def test_run_without_provider_binds_the_default_provider() -> None:
    """A run without a provider passes none, so the deployment default applies."""
    assert _bind_kwargs(_request().model_dump(mode="json", by_alias=True))["provider"] is None


def test_the_sandbox_bind_gives_every_box_the_configured_lifetime(
    local_settings: tuple[Settings, Path],  # noqa: F811
) -> None:
    """The bind has one lifetime, the configured one: no run setting shortens the guest's boxes."""
    settings, _ = local_settings
    configured = settings.vercel_sandbox_max_lifetime_seconds
    gateway = _Gateway()

    bound = bind_protected_sandbox(gateway, settings, owner_id="job-1")

    assert bound["lifetime_seconds"] == gateway.bound["lifetime_seconds"] == configured
    assert gateway.broker._maximum == configured
    assert not hasattr(gateway.broker, "_guest_maximum")
    with pytest.raises(TypeError, match="guest_lifetime_seconds"):
        bind_protected_sandbox(_Gateway(), settings, owner_id="job-2", guest_lifetime_seconds=120)


def test_scorer_box_asks_for_the_profile_maximum(tmp_path: Path) -> None:
    """The scorer box asks for the profile maximum, not the lifetime in the gateway descriptor."""
    payload, staged = _binding(tmp_path, None)
    payload["_budget_gateway_descriptor"]["lifetime_seconds"] = 120
    gateway = _ScorerGateway()

    repo_staging.bind_repo_scorer(payload, staged, gateway, owner_id="job-1")

    assert gateway.boxes[0].spec.lifetime_seconds == gateway.parent_sandbox_runtime().max_lifetime_seconds == 3600
    staged.close_scorers()


def test_a_new_stored_payload_has_no_deadline_field() -> None:
    """The payload that a submit stores does not hold the removed field."""
    stored = _persistable_payload(_request(deadline_seconds=120), job_store=None)

    assert "deadline_seconds" not in stored


def test_continuous_cycle_loads_an_incumbent_stored_with_a_deadline() -> None:
    """A continuous check copies the request of an incumbent from before SKY-1034, and the copy has no deadline."""
    incumbent = {"payload": _stored_with_deadline(), "payload_overview": {}, "result": {}}
    plan = cast(ContinuousPlanModel, SimpleNamespace(cycle_budget_cents=500))

    copy = continuous._cycle_payload(plan, incumbent, {}, 1)

    assert "deadline_seconds" not in copy.model_dump(mode="json", by_alias=True)
