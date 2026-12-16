"""Bind the setup check's sandbox for the time its own checks need, not the run's ceiling."""

import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from core.api import preflight_execution
from core.api.preflight_execution import WizardPreflightRequest, _perform_preflight
from core.api.routers.execution_budgets import CHUNK_CENTS
from core.exceptions import ServiceError
from core.local.cli_login_folders import GUEST_HOME, RunLogin
from core.sandbox.resources import HostMount
from core.service_gateway.optimization.blackbox import sandbox_broker
from core.service_gateway.optimization.blackbox.sandbox import SandboxSpec
from core.service_gateway.optimization.blackbox.sandbox_broker import SandboxBroker
from core.service_gateway.optimization.blackbox.sandbox_contract import CommandResult

SCORER = {"kind": "python", "metric_code": "def metric(candidate, case):\n    return 1.0\n"}
IMAGE = "vcr.example/skynet/optimizer@sha256:" + "a" * 64
PASSED = {"checks": [{"key": "scorer.readiness", "status": "succeeded"}]}


class _Gateway:
    """Stand in for the model gateway without any paid transport."""

    def __init__(self, runtime: Any) -> None:
        """Keep the runtime the stub gateway wraps."""
        self.runtime = runtime

    def protect_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """Hand the payload back unchanged."""
        return payload

    def close(self) -> None:
        """Nothing to settle."""


def _run(
    monkeypatch: pytest.MonkeyPatch, request: WizardPreflightRequest, *, setup_in_total: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Perform one attempt with every transport replaced.

    Args:
        monkeypatch: The pytest fixture that replaces the transports.
        request: The preflight request to perform.
        setup_in_total: Whether the stub budget counts setup in its limit.

    Returns:
        The arguments the preflight bound its sandbox with, and those it built its budget runtime with.
    """
    bound: dict[str, Any] = {}
    runtime_kwargs: dict[str, Any] = {}

    def runtime(*args: Any, **kwargs: Any) -> object:
        """Record how the preflight meters its own calls."""
        runtime_kwargs.update(kwargs)
        return object()

    def bind(gateway: Any, settings: Any, **kwargs: Any) -> dict[str, Any]:
        """Record what the preflight asks the broker for."""
        bound.update(kwargs)
        return {"image": "image", "lifetime_seconds": kwargs["lifetime_seconds"]}

    monkeypatch.setattr(preflight_execution, "ModelGateway", _Gateway)
    monkeypatch.setattr(preflight_execution, "BudgetRuntime", runtime)
    monkeypatch.setattr(preflight_execution, "bind_protected_sandbox", bind)
    monkeypatch.setattr(preflight_execution, "payload_uses_token_source", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        preflight_execution, "_verify_anything", lambda gateway, payload, *, scope, identity, unchecked: dict(PASSED)
    )
    status, _ = _perform_preflight(
        request,
        SimpleNamespace(username="alice"),
        object(),
        SimpleNamespace(id="budget", generation=1, setup_in_total=setup_in_total),
        {"id": "setup"},
        attempt=1,
        engine=object(),
    )
    assert status == "succeeded"
    return bound, runtime_kwargs


def test_anything_check_binds_a_request_sized_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound lifetime is the check's own bound, rounded up to whole seconds."""
    request = WizardPreflightRequest(
        scope="evaluation",
        workflow="anything",
        payload={"scorer": {**SCORER, "timeout_seconds": 120.25}},
        execution_budget_id="draft",
        execution_budget_revision=1,
    )

    bound, _ = _run(monkeypatch, request)

    assert bound["lifetime_seconds"] == 961
    assert bound["owner_id"] == "setup"


@pytest.mark.parametrize(("setup_in_total", "kept"), [(True, CHUNK_CENTS), (False, 0)])
def test_only_a_setup_in_total_check_keeps_one_lease(
    monkeypatch: pytest.MonkeyPatch, setup_in_total: bool, kept: int
) -> None:
    """Keep the run's first lease only when setup counts in the limit; else the wallet alone bounds setup (SKY-925)."""
    request = WizardPreflightRequest(
        scope="evaluation",
        workflow="anything",
        payload={"scorer": SCORER},
        execution_budget_id="draft",
        execution_budget_revision=1,
    )

    _, runtime_kwargs = _run(monkeypatch, request, setup_in_total=setup_in_total)

    assert runtime_kwargs["phase"] == "setup"
    assert runtime_kwargs["keep_cents"] == kept


class _Runtime:
    """Record each box spec the broker opens, with no provider behind it."""

    injects_headers = False

    def __init__(self) -> None:
        """Start with no boxes."""
        self.specs: list[SandboxSpec] = []

    def open(self, spec: SandboxSpec) -> SimpleNamespace:
        """Record the spec and hand back a box that names its user and closes with no work.

        Args:
            spec: The box the broker asks for.

        Returns:
            A stand-in box.
        """
        self.specs.append(spec)
        return SimpleNamespace(close=lambda: None, run=lambda command, **kwargs: CommandResult(0, "1001\n1001\n"))


@contextlib.asynccontextmanager
async def _copy(cli: str, settings: Any, *, lifetime_seconds: float = 0.0) -> AsyncGenerator[RunLogin]:
    """Stand in for ``run_copy`` with a folder that never exists.

    Args:
        cli: The vendor CLI.
        settings: Unused.
        lifetime_seconds: Unused.

    Yields:
        The copy's mount at the guest home, with no login env.
    """
    yield RunLogin(HostMount(f"/copies/{cli}", GUEST_HOME), {})


def test_a_task_subscription_check_binds_no_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind no CLI login for a stored task subscription, so no candidate box can mount one (SKY-1247)."""
    runtime = _Runtime()
    brokers: list[SandboxBroker] = []
    budgets: Any = object()

    def bind(gateway: Any, settings: Any, **kwargs: Any) -> dict[str, Any]:
        """Build the broker as the real bind does, and let it mount the login it is given.

        Args:
            gateway: Unused.
            settings: The deployment settings the login copy reads.
            **kwargs: What the preflight asks the broker for.

        Returns:
            The non-secret deployment identity.
        """
        broker = SandboxBroker(cast(Any, runtime), image=IMAGE, max_lifetime_seconds=kwargs["lifetime_seconds"])
        if kwargs["login_cli"] is not None:
            broker.allow_login(kwargs["login_cli"], settings)
        brokers.append(broker)
        return {"image": "image", "lifetime_seconds": kwargs["lifetime_seconds"]}

    def verify(gateway: Any, payload: dict[str, Any], *, scope: str, identity: str, unchecked: Any) -> dict[str, Any]:
        """Ask for a candidate box with a CLI login, as the removed task subscription path did.

        Args:
            gateway: Unused.
            payload: Unused.
            scope: Unused.
            identity: Unused.
            unchecked: Unused.

        Returns:
            Passed readiness checks.
        """
        with pytest.raises(ServiceError, match="cannot mount a CLI login"):
            brokers[0].parent_runtime(()).open(SandboxSpec(lifetime_seconds=60, operation_key="candidate", login=True))
        return dict(PASSED)

    monkeypatch.setattr(preflight_execution.settings, "local_mode", True)
    monkeypatch.setattr(sandbox_broker, "run_copy", _copy)
    monkeypatch.setattr(preflight_execution, "ModelGateway", _Gateway)
    monkeypatch.setattr(preflight_execution, "BudgetRuntime", lambda *args, **kwargs: object())
    monkeypatch.setattr(preflight_execution, "bind_protected_sandbox", bind)
    monkeypatch.setattr(preflight_execution, "payload_uses_token_source", lambda *args, **kwargs: False)
    monkeypatch.setattr(preflight_execution, "_verify_anything", verify)
    request = WizardPreflightRequest(
        scope="evaluation",
        workflow="anything",
        payload={"scorer": SCORER, "task_subscription_cli": "antigravity"},
        execution_budget_id="draft",
        execution_budget_revision=1,
    )

    status, _ = _perform_preflight(
        request,
        SimpleNamespace(username="alice"),
        budgets,
        SimpleNamespace(id="budget", generation=1, setup_in_total=False),
        {"id": "setup"},
        attempt=1,
        engine=object(),
    )

    assert status == "succeeded"
    assert runtime.specs == []
    brokers[0].close()
