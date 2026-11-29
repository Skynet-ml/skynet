"""Check that the Continue check refuses an engine that this worker image cannot run (SKY-728)."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from core.api import preflight_execution
from core.billing.budgets import BudgetInsufficientError
from core.billing.model_dispatch import ModelHTTPResult
from core.models import BlackboxRunRequest
from core.service_gateway.optimization.blackbox import native_runtime

_READY = {"autosaddler_ready": True, "shinka_ready": True}


def _request(strategy: dict[str, Any]) -> BlackboxRunRequest:
    """Build a valid repository run request with the given strategy.

    Args:
        strategy: The ``strategy`` field of the request.

    Returns:
        The validated request.
    """
    return BlackboxRunRequest.model_validate(
        {
            "recipe": "repo",
            "scorer": {"kind": "python", "metric_code": "def score(repo_path):\n    return 1.0\n"},
            "reflection_model_config": {"name": "gpt-4o"},
            "budget": {"max_evals": 10},
            "strategy": strategy,
            "target": {
                "kind": "repo",
                "repo": {"repository": "octo/hello", "branch": "main", "editable_paths": ["src/"]},
            },
        }
    )


@pytest.mark.parametrize(
    ("engine", "flag", "package"),
    [("shinka_evolve", "shinka_ready", "ShinkaEvolve"), ("autosaddler", "autosaddler_ready", "AutoSaddler")],
)
def test_a_single_run_fails_when_its_engine_interpreter_is_missing(
    engine: str, flag: str, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail the optimizer check of a single run whose engine has no interpreter in the image.

    Args:
        engine: The single engine of the run.
        flag: The readiness key that is false.
        package: The package name that the message names.
        monkeypatch: Replaces the image probe.
    """
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: {**_READY, flag: False})

    check = preflight_execution._engine_readiness(_request({"mode": "single", "engine": engine}))

    assert check["key"] == "optimizer"
    assert check["status"] == "failed"
    assert package in check["message"]


@pytest.mark.parametrize("flag", ["shinka_ready", "autosaddler_ready"])
def test_auto_passes_when_one_engine_interpreter_is_missing(flag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass Auto, which only loses that engine's lane.

    Args:
        flag: The readiness key that is false.
        monkeypatch: Replaces the image probe.
    """
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: {**_READY, flag: False})

    check = preflight_execution._engine_readiness(_request({"mode": "auto"}))

    assert (check["key"], check["status"]) == ("optimizer", "succeeded")


def test_a_wrong_gepa_commit_fails_the_optimizer_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn the image probe's GEPA commit error into a failed optimizer check.

    Args:
        monkeypatch: Replaces the installed GEPA's provenance.
    """
    wrong = SimpleNamespace(read_text=lambda _name: '{"vcs_info": {"commit_id": "0000000"}}')
    monkeypatch.setattr(native_runtime, "distribution", lambda _name: wrong)

    check = preflight_execution._engine_readiness(_request({"mode": "single", "engine": "gepa"}))

    assert check["status"] == "failed"
    assert native_runtime.GEPA_SOURCE in check["message"]


class _Gateway:
    """Answer every model route check with success."""

    def model_routes(self) -> list[dict[str, Any]]:
        """Return one optimization route.

        Returns:
            The routes of the run.
        """
        return [{"role": "optimization", "model": "fixture/model", "token": "route"}]

    def dispatch_guest(
        self, _token: str, _path: str, _body: dict[str, Any], _headers: dict[str, str], **_options: Any
    ) -> Any:
        """Answer the setup request.

        Returns:
            A successful response.
        """
        return SimpleNamespace(status=200)


def test_model_route_checks_run_before_the_engine_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the model route checks ahead of a failed engine check in the Continue result.

    Args:
        monkeypatch: Replaces the setup box and the image probe.
    """

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Return the setup box's evidence with a passed optimizer check."""
        events.put({"type": "preflight_result", "result": {"checks": [{"key": "optimizer", "status": "succeeded"}]}})

    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: {**_READY, "shinka_ready": False})
    payload = _request({"mode": "single", "engine": "shinka_evolve"}).model_dump(mode="json", by_alias=True)

    result = preflight_execution._verify_anything(_Gateway(), payload, scope="execution", identity="engine")

    assert [(check["key"], check["status"]) for check in result["checks"]] == [
        ("model.optimization", "succeeded"),
        ("optimizer", "failed"),
    ]


def test_model_route_checks_run_while_the_setup_box_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start the model route checks before the setup box ends, so Continue waits for the slower of the two.

    Args:
        monkeypatch: Replaces the setup box and the image probe.
    """
    probed = threading.Event()

    class _SignalGateway(_Gateway):
        """Record that a model route check ran."""

        def dispatch_guest(
            self, _token: str, _path: str, _body: dict[str, Any], _headers: dict[str, str], **_options: Any
        ) -> Any:
            """Answer the setup request and record it.

            Returns:
                A successful response.
            """
            probed.set()
            return SimpleNamespace(status=200)

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Wait for the model check inside the setup box, then return a passed optimizer check."""
        assert probed.wait(5)
        events.put({"type": "preflight_result", "result": {"checks": [{"key": "optimizer", "status": "succeeded"}]}})

    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: _READY)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    result = preflight_execution._verify_anything(_SignalGateway(), payload, scope="execution", identity="engine")

    assert [(check["key"], check["status"]) for check in result["checks"]] == [
        ("model.optimization", "succeeded"),
        ("optimizer", "succeeded"),
    ]


class _BudgetGateway(_Gateway):
    """Act like the real gateway on a budget refusal: record it unless asked not to, then raise it."""

    def __init__(self, refuse: frozenset[bool] = frozenset({True, False})) -> None:
        """Start with no recorded refusal.

        Args:
            refuse: The ``record_refusal`` values whose calls the budget refuses.
        """
        self.budget_refusal: BudgetInsufficientError | None = None
        self.refuse = refuse
        self.calls: list[str] = []
        self.refused = threading.Event()

    def dispatch_guest(
        self, _token: str, _path: str, _body: dict[str, Any], _headers: dict[str, str], *, record_refusal: bool = True
    ) -> Any:
        """Refuse the setup request for budget, or answer it.

        Args:
            _token: Route token, not used.
            _path: Protocol path, not used.
            _body: Chat request, not used.
            _headers: Protocol headers, not used.
            record_refusal: Whether the refusal goes into ``budget_refusal``.

        Returns:
            A successful response when the budget does not refuse this call.

        Raises:
            BudgetInsufficientError: When the budget refuses this call.
        """
        self.calls.append(f"route record={record_refusal}")
        if record_refusal not in self.refuse:
            return SimpleNamespace(status=200)
        error = BudgetInsufficientError("The model check needs up to 5 cents.")
        if record_refusal:
            self.budget_refusal = error
        self.refused.set()
        raise error


def test_an_evaluation_check_starts_no_model_route_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Call no model route check at all when the check covers only the evaluation, even when the box fails.

    Args:
        monkeypatch: Replaces the setup box and the model route check.
    """
    calls: list[bool] = []

    def routes(_gateway: Any, *, native: bool, record_refusal: bool = True) -> list[dict[str, Any]]:
        """Record a model route check.

        Args:
            _gateway: The model gateway, not used.
            native: Whether the check uses the native engines, not used.
            record_refusal: Whether the gateway records a budget refusal.

        Returns:
            No checks.
        """
        calls.append(record_refusal)
        return []

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Report a setup error."""
        events.put({"type": "error", "error": "setup broke"})

    monkeypatch.setattr(preflight_execution, "_verify_model_routes", routes)
    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    with pytest.raises(ValueError, match="setup broke"):
        preflight_execution._verify_anything(_BudgetGateway(), payload, scope="evaluation", identity="engine")

    assert calls == []


def test_a_model_check_budget_refusal_does_not_replace_the_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise the setup box's own error when the model check beside it gets a budget refusal (SKY-1037).

    Args:
        monkeypatch: Replaces the setup box.
    """
    gateway = _BudgetGateway()

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Wait for the model check's refusal, then report a setup error."""
        assert gateway.refused.wait(5)
        events.put({"type": "error", "error": "pip install failed"})

    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    with pytest.raises(ValueError, match="pip install failed"):
        preflight_execution._verify_anything(gateway, payload, scope="execution", identity="engine")


def test_a_model_check_budget_refusal_runs_the_checks_again_after_the_box(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the models again alone when the overlapping holds made the budget refuse them (SKY-1037).

    Args:
        monkeypatch: Replaces the setup box and the image probe.
    """
    gateway = _BudgetGateway(refuse=frozenset({False}))

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Wait for the model check's refusal, then return a passed optimizer check."""
        assert gateway.refused.wait(5)
        gateway.calls.append("box")
        events.put({"type": "preflight_result", "result": {"checks": [{"key": "optimizer", "status": "succeeded"}]}})

    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: _READY)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    result = preflight_execution._verify_anything(gateway, payload, scope="execution", identity="engine")

    assert gateway.calls == ["route record=False", "box", "route record=True"]
    assert [(check["key"], check["status"]) for check in result["checks"]] == [
        ("model.optimization", "succeeded"),
        ("optimizer", "succeeded"),
    ]


class _SecondRouteBudgetGateway(_BudgetGateway):
    """Pass the first route, and refuse the second route for budget in the calls that ``refuse`` names."""

    def model_routes(self) -> list[dict[str, Any]]:
        """Return an optimization route and a reflection route.

        Returns:
            The routes of the run, in their check order.
        """
        return [
            {"role": "optimization", "model": "fixture/model", "token": "first"},
            {"role": "reflection", "model": "fixture/model", "token": "second"},
        ]

    def dispatch_guest(
        self, token: str, path: str, body: dict[str, Any], headers: dict[str, str], *, record_refusal: bool = True
    ) -> Any:
        """Answer the first route, and send the second route to the budget check.

        Args:
            token: Route token that names the route.
            path: Protocol path.
            body: Chat request.
            headers: Protocol headers.
            record_refusal: Whether the refusal goes into ``budget_refusal``.

        Returns:
            A successful response when the budget does not refuse this call.
        """
        if token == "first":
            self.calls.append(f"first record={record_refusal}")
            return SimpleNamespace(status=200)
        return super().dispatch_guest(token, path, body, headers, record_refusal=record_refusal)


def _passed_optimizer(gateway: _BudgetGateway) -> Any:
    """Build a setup box that waits for the model check's refusal, then passes its optimizer check.

    Args:
        gateway: The gateway whose refusal the box waits for.

    Returns:
        The fake setup box.
    """

    def execute(_payload: dict[str, Any], _artifact_id: str, events: Any, _start_method: str) -> None:
        """Wait for the model check's refusal, then return a passed optimizer check."""
        assert gateway.refused.wait(5)
        gateway.calls.append("box")
        events.put({"type": "preflight_result", "result": {"checks": [{"key": "optimizer", "status": "succeeded"}]}})

    return execute


def test_a_budget_refusal_checks_again_only_the_routes_that_did_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never call a passed route again after the budget refused a later route (SKY-1037).

    Args:
        monkeypatch: Replaces the setup box and the image probe.
    """
    gateway = _SecondRouteBudgetGateway(refuse=frozenset({False}))
    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", _passed_optimizer(gateway))
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: _READY)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    result = preflight_execution._verify_anything(gateway, payload, scope="execution", identity="engine")

    assert gateway.calls == ["first record=False", "route record=False", "box", "route record=True"]
    assert [(check["key"], check["status"]) for check in result["checks"]] == [
        ("model.optimization", "succeeded"),
        ("model.reflection", "succeeded"),
        ("optimizer", "succeeded"),
    ]


def test_a_second_budget_refusal_reaches_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise and record the refusal when the budget refuses the route again after the box (SKY-1037).

    Args:
        monkeypatch: Replaces the setup box and the image probe.
    """
    gateway = _SecondRouteBudgetGateway()
    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", _passed_optimizer(gateway))
    monkeypatch.setattr(preflight_execution, "check_native_runtime", lambda: _READY)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    with pytest.raises(BudgetInsufficientError):
        preflight_execution._verify_anything(gateway, payload, scope="execution", identity="engine")

    assert gateway.calls == ["first record=False", "route record=False", "box", "route record=True"]
    assert gateway.budget_refusal is not None


def test_a_failed_box_joins_the_model_check_and_keeps_its_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wait for the model check to end when the box fails, and drop its error for the box's (SKY-1037).

    Args:
        monkeypatch: Replaces the setup box.
    """
    released, finished = threading.Event(), threading.Event()

    class _SlowGateway(_Gateway):
        """Fail the model check only after the box failed."""

        def dispatch_guest(
            self, _token: str, _path: str, _body: dict[str, Any], _headers: dict[str, str], **_options: Any
        ) -> Any:
            """Wait for the box to fail, then fail the setup request.

            Raises:
                RuntimeError: Always.
            """
            assert released.wait(5)
            # A short wait leaves the box's error time to escape if the thread were not joined.
            finished.wait(0.2)
            finished.set()
            raise RuntimeError("the model check broke")

    def execute(_payload: dict[str, Any], _artifact_id: str, _events: Any, _start_method: str) -> None:
        """Release the model check and fail the setup box.

        Raises:
            ValueError: Always.
        """
        released.set()
        raise ValueError("the setup box broke")

    monkeypatch.setattr(preflight_execution, "run_vercel_dspy", execute)
    payload = _request({"mode": "single", "engine": "gepa"}).model_dump(mode="json", by_alias=True)

    with pytest.raises(ValueError, match="the setup box broke"):
        preflight_execution._verify_anything(_SlowGateway(), payload, scope="execution", identity="engine")

    assert finished.is_set()


_ROUTE_TOKEN = "route-token-for-the-check"


class _RateLimitedGateway(_Gateway):
    """Answer every model route check with OpenRouter's rate limit refusal."""

    def model_routes(self) -> list[dict[str, str]]:
        """Return one route whose token the refusal echoes.

        Returns:
            The optimization route.
        """
        return [{"role": "optimization", "model": "fixture/model", "token": _ROUTE_TOKEN}]

    def dispatch_guest(
        self, _token: str, _path: str, _body: dict[str, Any], _headers: dict[str, str], **_options: Any
    ) -> Any:
        """Refuse the setup request as OpenRouter does, with a message over two lines that echoes the token.

        Returns:
            A 429 response with the provider's message.
        """
        message = f"Rate limit exceeded:\n  free-models-per-min ({_ROUTE_TOKEN})"
        body = json.dumps({"error": {"message": message, "code": 429}}).encode()
        return ModelHTTPResult(status=429, content_type="application/json", body=body)


def test_a_model_route_refusal_shows_the_provider_message() -> None:
    """The setup refusal reads the provider's own reason from the body, on one line and with no token (SKY-924)."""
    [check] = preflight_execution._verify_model_routes(_RateLimitedGateway(), native=False)

    assert check["status"] == "failed"
    assert "(HTTP 429: Rate limit exceeded: free-models-per-min ([key]))." in check["message"]
    assert _ROUTE_TOKEN not in check["message"]
