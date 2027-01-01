"""Integration tests for ``create_app()``.

Covers lifespan startup, ``/health``, ``/queue``, cache-control middleware, the
SIGTERM handler, and ``/openapi.public.json``. These tests use the real
``create_app()`` factory but stub out every external dependency (Postgres, the
background worker, the service registry) so the suite runs without any I/O.
"""

from __future__ import annotations

import contextlib
import gzip
import os
import signal
import sys
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi._compat import v2 as fastapi_models
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from fastmcp import FastMCP

import fast_test_setup

from ...config import settings as app_settings
from ...exceptions import AppError
from ...local import app_terminal
from ...models.constants import HEALTH_STATUS_OK
from ...registry.core import ServiceRegistry
from ...service_gateway.agents import command_groups
from ...service_gateway.agents.generalist import get_approval_registry
from ...service_gateway.agents.local_command_runner import LocalCommandRunner, allow_commands
from ...service_gateway.agents.steering import get_steer_store
from ...service_gateway.agents.subagents import get_subagent_stops
from ..app import _SCALAR_PUBLIC_PATHS, create_app
from ..mcp_mount import AGENT_TAG, mount_mcp_on_app
from ..remote_mcp_routes import build_route_server


def _set_worker_state(w: MagicMock, *, threads_alive: bool = True, stale_seconds: float | None = 0.0) -> None:
    """Set every worker answer that /health and /queue read.

    Args:
        w: The worker mock to change.
        threads_alive: Value returned by ``threads_alive``.
        stale_seconds: Value returned by ``seconds_since_last_activity``.
    """
    w.threads_alive.return_value = threads_alive
    w.seconds_since_last_activity.return_value = stale_seconds
    w.queue_size.return_value = 2
    w.active_jobs.return_value = 1
    w.thread_count.return_value = 2


def _make_mock_worker(*, threads_alive: bool = True, stale_seconds: float | None = 0.0):
    """Build a ``MagicMock`` worker pre-configured for /health and /queue.

    Args:
        threads_alive: Value returned by ``threads_alive``.
        stale_seconds: Value returned by ``seconds_since_last_activity``.

    Returns:
        A ``MagicMock`` with the worker interface stubbed out.
    """
    w = MagicMock()
    _set_worker_state(w, threads_alive=threads_alive, stale_seconds=stale_seconds)
    return w


def _make_mock_job_store(*, pending_ids: list[str] | None = None):
    """Build a ``MagicMock`` job store covering the lifespan recovery paths.

    Args:
        pending_ids: Identifiers returned by ``recover_pending_jobs``.

    Returns:
        A ``MagicMock`` job store with recovery hooks stubbed out.
    """
    js = MagicMock()
    js.recover_orphaned_jobs.return_value = 0
    js.recover_pending_jobs.return_value = pending_ids or []
    return js


@pytest.fixture
def mock_worker():
    """Provide a default healthy worker mock for app integration tests.

    Returns:
        The mock built by ``_make_mock_worker``.
    """
    return _make_mock_worker()


@pytest.fixture
def mock_job_store():
    """Provide a default job store mock for app integration tests.

    Returns:
        The mock built by ``_make_mock_job_store``.
    """
    return _make_mock_job_store()


# test_cors_preflight.py imports this fixture: it changes the CORS setting, which the app reads when it is built.
@pytest.fixture
def app_client(mock_worker, mock_job_store):
    """Build a ``TestClient`` around the real app with patched dependencies.

    Args:
        mock_worker: Worker mock injected via ``get_worker``.
        mock_job_store: Job store mock injected via ``get_job_store``.

    Yields:
        A 3-tuple of ``(client, worker, job_store)`` so individual tests can
        adjust the underlying mocks before issuing requests.
    """
    registry = ServiceRegistry()

    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
    ):
        application = create_app(registry=registry)
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, mock_worker, mock_job_store


def test_create_app_accepts_each_model_with_the_model_search_of_fastapi(
    mock_worker: MagicMock, mock_job_store: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app builds as in production, where FastAPI refuses a model that it cannot validate.

    Args:
        mock_worker: Worker mock.
        mock_job_store: Job store mock.
        monkeypatch: Puts FastAPI's own model search back, which the other tests replace.
    """
    search = MagicMock(wraps=fast_test_setup.real_flat_models_from_model)
    monkeypatch.setattr(fastapi_models, "get_flat_models_from_model", search)
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
    ):
        application = create_app(registry=ServiceRegistry())
    # The full document holds each model, and the start does not have to build it.
    application.openapi_schema = None
    application.openapi()
    search.assert_called()


def _start_app(stack: contextlib.ExitStack, job_store: MagicMock, get_worker: MagicMock) -> TestClient:
    """Start the real app for the tests of this module that only send requests.

    Args:
        stack: Stops the app when it closes.
        job_store: Job store mock injected via ``get_job_store``.
        get_worker: Replacement for ``get_worker``.

    Returns:
        A client whose app runs until ``stack`` closes.
    """
    # The stop blocks commands for the whole process, and it comes after the last per-test reset in conftest.
    stack.callback(allow_commands)
    with (
        patch("core.api.app.get_job_store", return_value=job_store),
        patch("core.api.app.get_worker", get_worker),
        # A module fixture starts before the per-test offline guards, so the catalog probe would use the network.
        patch("core.api.app.prewarm_catalog"),
    ):
        application = create_app(registry=ServiceRegistry())
        client = stack.enter_context(TestClient(application, raise_server_exceptions=False))
    # The per-test guards save and restore the engine that they find, so a bound mock would reach later test files.
    for registry in (get_approval_registry(), get_steer_store(), get_subagent_stops()):
        registry.bind_engine(None)
    return client


@pytest.fixture(scope="module")
def _shared_app() -> Iterator[tuple[TestClient, MagicMock]]:
    """Run one app with a worker mock for all request-only tests, because each start takes seconds.

    Yields:
        The client and the worker mock. Tests use ``shared_client``, which resets the mock.
    """
    worker = _make_mock_worker()
    with contextlib.ExitStack() as stack:
        yield _start_app(stack, _make_mock_job_store(), MagicMock(return_value=worker)), worker


@pytest.fixture
def shared_client(_shared_app: tuple[TestClient, MagicMock]) -> tuple[TestClient, MagicMock]:
    """Give a test the shared app with a healthy worker, whatever an earlier test set on the mock.

    Args:
        _shared_app: The running app and its worker mock.

    Returns:
        A 2-tuple of ``(client, worker)`` so individual tests can adjust the
        worker mock before issuing requests.
    """
    client, worker = _shared_app
    _set_worker_state(worker)
    return client, worker


def test_the_mac_app_clears_its_crash_records_after_the_sweep(mock_worker, mock_job_store, monkeypatch, tmp_path):
    """The start first ends the work of a crashed app, and then removes the records that no chat needs."""
    order = []
    monkeypatch.setattr(app_settings, "local_state_dir", str(tmp_path))
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
        patch("core.api.app.start_tree_compactor"),
        patch("core.api.app.sweep_stale_copies"),
        patch("core.api.app.sweep_crashed", side_effect=lambda: order.append("sweep")),
        patch("core.api.app.clear_crash_records", side_effect=order.append),
        # A real read keeps the PATH of the login shell for each later test in this process.
        patch("core.api.app.login_env.start"),
    ):
        # The app reads the mode when it is built; the store of these tests is a mock, which the local app cannot use.
        application = create_app(registry=ServiceRegistry())
        monkeypatch.setattr(app_settings, "local_mode", True)
        with TestClient(application, raise_server_exceptions=False):
            assert order == ["sweep", mock_job_store.engine]


@pytest.mark.parametrize("local_mode", [False, True])
def test_only_the_hosted_app_runs_the_tokenizer_job(mock_worker, mock_job_store, monkeypatch, tmp_path, local_mode):
    """The Mac app asks no other site for a tokenizer, and the hosted app stops its job at the end."""
    monkeypatch.setattr(app_settings, "local_state_dir", str(tmp_path))
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
        patch("core.api.app.start_tree_compactor"),
        patch("core.api.app.sweep_stale_copies"),
        patch("core.api.app.sweep_crashed"),
        patch("core.api.app.clear_crash_records"),
        # A real read keeps the PATH of the login shell for each later test in this process.
        patch("core.api.app.login_env.start"),
        patch("core.api.app.start_tokenizer_job") as start,
    ):
        # The app reads the mode when it is built; the store of these tests is a mock, which the local app cannot use.
        application = create_app(registry=ServiceRegistry())
        monkeypatch.setattr(app_settings, "local_mode", local_mode)
        with TestClient(application, raise_server_exceptions=False):
            assert start.called is not local_mode
    assert start.return_value.stop.called is not local_mode


def test_lifespan_drains_judge_scores_before_it_stops_the_worker(mock_worker, mock_job_store):
    """Shutdown waits for the background judge scores before it stops the worker."""
    order: list[str] = []
    mock_worker.stop.side_effect = lambda **_limit: order.append("stop")
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
        patch("core.api.app.drain_judge_scores", side_effect=lambda _waited: order.append("drain") or 0),
        TestClient(create_app(registry=ServiceRegistry()), raise_server_exceptions=False),
    ):
        pass
    assert order == ["drain", "stop"]


def test_lifespan_shutdown_ends_every_terminal_shell(mock_worker, mock_job_store, monkeypatch, tmp_path):
    """Shutdown ends each app terminal, and a foreground job that ignores the hangup too."""
    monkeypatch.setenv("SHELL", "/bin/sh")
    pid_file = tmp_path / "pid"
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
        TestClient(create_app(registry=ServiceRegistry()), raise_server_exceptions=False),
    ):
        shells = [app_terminal.ensure("chat-exit"), app_terminal.ensure("draft-exit", draft_owner="u")]
        shells[0].write(f"sh -c 'trap \"\" HUP; echo $$ > {pid_file}; exec sleep 300'\r")
        deadline = time.monotonic() + 10.0
        while not pid_file.exists() or not pid_file.read_text().strip():
            assert time.monotonic() < deadline
            time.sleep(0.05)
    job = int(pid_file.read_text())
    try:
        assert all(shell.proc is not None and shell.proc.poll() is not None for shell in shells)
        deadline = time.monotonic() + 5.0
        with pytest.raises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(job, 0)
                time.sleep(0.05)
        assert app_terminal.get("chat-exit") is None
    finally:
        app_terminal.close("chat-exit")
        app_terminal.close("draft-exit")
        with contextlib.suppress(ProcessLookupError):
            os.kill(job, signal.SIGKILL)


@pytest.mark.skipif(sys.platform != "darwin", reason="the local shells run in the Mac app only")
def test_lifespan_shutdown_ends_the_agents_commands_and_keeps_the_workspace(
    mock_worker, mock_job_store, monkeypatch, tmp_path
):
    """Quit ends a command and its child, keeps the CLI's session folder, and a new start runs commands again."""
    monkeypatch.setattr(app_settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(app_settings, "local_mode", True)
    monkeypatch.setattr(command_groups, "_own_folder", None)
    workspace = tmp_path / "chat"
    workspace.mkdir()
    (workspace / "session.json").write_text("{}")
    runner = LocalCommandRunner(workspace)
    pid_file = workspace / "pid"
    # The app reads the mode when it is built; these tests build the hosted app, whose store is a mock.
    with (
        patch("core.api.app.get_job_store", return_value=mock_job_store),
        patch("core.api.app.get_worker", return_value=mock_worker),
        patch.object(app_settings, "local_mode", False),
        TestClient(create_app(registry=ServiceRegistry()), raise_server_exceptions=False),
    ):
        runner.exec_command("sleep 300 > /dev/null 2>&1 & echo $! > pid; wait", yield_time_ms=10)
        deadline = time.monotonic() + 10.0
        while not pid_file.exists() or not pid_file.read_text().strip():
            assert time.monotonic() < deadline
            time.sleep(0.05)
    child = int(pid_file.read_text())
    try:
        deadline = time.monotonic() + 5.0
        with pytest.raises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(child, 0)
                time.sleep(0.05)
        assert (workspace / "session.json").exists()
    finally:
        allow_commands()
        runner.close()
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


def test_lifespan_recovers_jobs_and_gets_one_worker(mock_worker):
    """Startup recovers orphans once, and gets one worker that receives the store's pending jobs."""
    pending = ["job-aaa", "job-bbb"]
    mock_js = _make_mock_job_store(pending_ids=pending)
    registry = ServiceRegistry()
    with (
        patch("core.api.app.get_job_store", return_value=mock_js),
        patch("core.api.app.get_worker", return_value=mock_worker) as gw_mock,
    ):
        application = create_app(registry=registry)
        with TestClient(application, raise_server_exceptions=False):
            mock_js.recover_orphaned_jobs.assert_called_once()
            gw_mock.assert_called_once()
            _, kwargs = gw_mock.call_args
            assert kwargs.get("pending_optimization_ids") == pending


def test_health_live_worker_returns_200(shared_client):
    """A live, recently-active worker yields a 200 from ``/health``."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = True
    mock_worker.seconds_since_last_activity.return_value = 0.0

    resp = client.get("/health")

    assert resp.status_code == 200


def test_health_live_worker_returns_expected_shape(shared_client):
    """``/health`` returns the standard status and registered-assets payload."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = True
    mock_worker.seconds_since_last_activity.return_value = 0.0

    body = client.get("/health").json()

    assert body["status"] == HEALTH_STATUS_OK
    assert "registered_assets" in body


def test_health_reports_deployed_commit(shared_client, monkeypatch):
    """``/health`` names the deployed commit, so the uptime monitor can spot a stale deploy."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = True
    mock_worker.seconds_since_last_activity.return_value = 0.0

    monkeypatch.setattr(app_settings, "app_git_sha", "0f5104ee" * 5)
    assert client.get("/health").json()["commit"] == "0f5104ee" * 5

    monkeypatch.setattr(app_settings, "app_git_sha", "")
    assert client.get("/health").json()["commit"] is None


def test_coded_error_type_uri_uses_owned_api_domain(shared_client):
    """A coded problem response points its ``type`` URI at the owned API domain, never skynet.app."""
    client, _ = shared_client

    async def _raise_coded_error() -> None:
        """Raise a coded ``AppError`` so the real handler renders it.

        Raises:
            AppError: Always, with an i18n ``code``.
        """
        raise AppError("Not found", status_code=404, error_code="NOT_FOUND", code="optimization.not_found")

    routes = client.app.router.routes
    routes_before = list(routes)
    # Other tests read the schema and the routes of the same app.
    client.app.add_api_route("/__problem_type_probe", _raise_coded_error, include_in_schema=False)
    try:
        body = client.get("/__problem_type_probe").json()
    finally:
        routes[:] = routes_before

    assert body["type"] == "https://api.skynetml.com/errors/optimization.not_found"


def test_health_stale_worker_returns_503(shared_client):
    """An idle worker past the staleness threshold returns 503."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = True
    # 601 s > default threshold of 600 s
    mock_worker.seconds_since_last_activity.return_value = 601.0

    resp = client.get("/health")

    assert resp.status_code == 503


@pytest.mark.parametrize("stale_seconds", [0.0, None])
def test_health_dead_worker_returns_503(shared_client, stale_seconds):
    """A worker reporting ``threads_alive=False`` returns 503, also when it never had any activity."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = False
    mock_worker.seconds_since_last_activity.return_value = stale_seconds

    resp = client.get("/health")

    assert resp.status_code == 503


def test_queue_with_worker_returns_200(shared_client):
    """``/queue`` reports 200 whenever a worker is wired in."""
    client, _ = shared_client
    resp = client.get("/queue")
    assert resp.status_code == 200


def test_queue_with_worker_returns_correct_shape(shared_client):
    """``/queue`` propagates the worker's queue and thread counters."""
    client, mock_worker = shared_client
    mock_worker.queue_size.return_value = 3
    mock_worker.active_jobs.return_value = 1
    mock_worker.thread_count.return_value = 2
    mock_worker.threads_alive.return_value = True

    body = client.get("/queue").json()

    assert body["pending_jobs"] == 3
    assert body["active_jobs"] == 1
    assert body["worker_threads"] == 2
    assert body["workers_alive"] is True


def test_app_without_worker_reports_zero_queue_and_unhealthy():
    """Without a worker, ``/queue`` returns zeroed counters and 200, and ``/health`` returns 503."""
    registry = ServiceRegistry()
    mock_js = _make_mock_job_store()

    with (
        patch("core.api.app.get_job_store", return_value=mock_js),
        patch("core.api.app.get_worker", return_value=None),
    ):
        application = create_app(registry=registry)
        with TestClient(application, raise_server_exceptions=False) as client:
            resp = client.get("/queue")
            health = client.get("/health")

    assert health.status_code == 503
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_jobs"] == 0
    assert body["workers_alive"] is False


def test_cache_headers_health_no_cache(shared_client):
    """``/health`` responses must declare ``no-cache``."""
    client, _ = shared_client
    resp = client.get("/health")
    cc = resp.headers.get("cache-control", "")
    assert "no-cache" in cc


def test_cache_headers_queue_private(shared_client):
    """``/queue`` declares a short private cache window."""
    client, _ = shared_client
    resp = client.get("/queue")
    cc = resp.headers.get("cache-control", "")
    assert "private" in cc
    assert "max-age=5" in cc


def test_cache_headers_models_public(shared_client):
    """``/models`` declares the long public cache window."""
    client, _ = shared_client
    resp = client.get("/models")
    cc = resp.headers.get("cache-control", "")
    assert "public" in cc
    assert "max-age=300" in cc


def test_cache_headers_health_differs_from_models(shared_client):
    """Per-route cache policies are not collapsed into a single value."""
    client, mock_worker = shared_client
    mock_worker.threads_alive.return_value = True
    mock_worker.seconds_since_last_activity.return_value = 0.0

    health_cc = client.get("/health").headers.get("cache-control", "")
    models_cc = client.get("/models").headers.get("cache-control", "")

    assert health_cc != models_cc


def test_sigterm_handler_calls_worker_stop() -> None:
    """SIGTERM triggers a clean worker shutdown via ``worker.stop``."""
    registry = ServiceRegistry()
    mock_js = _make_mock_job_store()
    mock_w = _make_mock_worker()

    captured_handler: dict = {}

    def fake_signal(signum, handler):
        """Capture the SIGTERM handler so the test can invoke it manually."""
        if signum == signal.SIGTERM:
            captured_handler["fn"] = handler

    with (
        patch("core.api.app.get_job_store", return_value=mock_js),
        patch("core.api.app.get_worker", return_value=mock_w),
        patch("core.api.app.signal.signal", side_effect=fake_signal),
        patch("core.api.app.threading.current_thread", return_value=__import__("threading").main_thread()),
    ):
        application = create_app(registry=registry)
        with TestClient(application, raise_server_exceptions=False):
            # Handler is registered during lifespan startup
            assert "fn" in captured_handler, "SIGTERM handler was never registered"
            # Invoke it directly as if the OS sent SIGTERM
            try:
                captured_handler["fn"](signal.SIGTERM, None)
            finally:
                allow_commands()
            mock_w.stop.assert_called()


def test_openapi_public_returns_200(shared_client):
    """The public OpenAPI spec endpoint serves a 200."""
    client, _ = shared_client
    resp = client.get("/openapi.public.json")
    assert resp.status_code == 200


def test_openapi_public_returns_valid_json(shared_client):
    """The public OpenAPI spec endpoint returns a JSON document with paths."""
    client, _ = shared_client
    resp = client.get("/openapi.public.json")
    body = resp.json()
    assert isinstance(body, dict)
    assert "paths" in body


def test_openapi_public_only_exposes_allowlisted_paths(shared_client):
    """Every path in the public spec is on the public allowlist."""
    client, _ = shared_client
    paths = client.get("/openapi.public.json").json().get("paths", {})
    leaked = set(paths.keys()) - _SCALAR_PUBLIC_PATHS
    assert not leaked, f"Non-public paths leaked into public spec: {sorted(leaked)}"


def test_openapi_public_allowlist_names_live_routes(shared_client) -> None:
    """Every allowlisted path is a live route, so the public reference never silently drops one."""
    client, _ = shared_client
    paths = client.get("/openapi.json").json().get("paths", {})
    missing = _SCALAR_PUBLIC_PATHS - set(paths)
    assert not missing, f"Public allowlist names routes that do not exist: {sorted(missing)}"


def test_openapi_public_removes_empty_tag_groups(shared_client) -> None:
    """Tags with no remaining operations are pruned from the public spec."""
    client, _ = shared_client
    body = client.get("/openapi.public.json").json()
    paths = body.get("paths", {})
    tags_in_paths: set[str] = set()
    for methods in paths.values():
        if not isinstance(methods, dict):
            continue
        for op in methods.values():
            if isinstance(op, dict):
                for tag in op.get("tags", []):
                    tags_in_paths.add(tag)

    for tag_obj in body.get("tags", []):
        tag_name = tag_obj.get("name")
        assert tag_name in tags_in_paths, f"Tag {tag_name!r} is still in spec['tags'] but has no operations"


def test_openapi_public_retains_public_paths(shared_client):
    """Public-facing paths remain in the public spec after filtering."""
    client, _ = shared_client
    paths = client.get("/openapi.public.json").json().get("paths", {})
    assert "/health" in paths
    assert "/queue" in paths


def test_openapi_public_declares_bearer_security(shared_client) -> None:
    """The public spec declares a bearer security scheme and a global requirement."""
    client, _ = shared_client
    body = client.get("/openapi.public.json").json()
    schemes = body.get("components", {}).get("securitySchemes", {})
    assert any(s.get("type") == "http" and s.get("scheme") == "bearer" for s in schemes.values())
    assert body.get("security")


def test_openapi_public_strips_internal_agent_tag(shared_client) -> None:
    """The internal ``agent`` MCP marker never leaks into the public spec."""
    client, _ = shared_client
    body = client.get("/openapi.public.json").json()
    assert all(t.get("name") != "agent" for t in body.get("tags", []))
    for methods in body.get("paths", {}).values():
        if not isinstance(methods, dict):
            continue
        for op in methods.values():
            if isinstance(op, dict):
                assert "agent" not in op.get("tags", [])


@pytest.fixture(scope="module")
def _shared_api_only_app() -> Iterator[tuple[TestClient, MagicMock]]:
    """Run one API-only app (``WORKER_ENABLED=0``) for the tests that only send requests to it.

    Yields:
        The client and the job store mock. Tests use ``worker_disabled_client``, which resets the mock.
    """
    job_store = _make_mock_job_store()
    no_worker = MagicMock(side_effect=AssertionError("An API-only pod must not build a worker."))
    with contextlib.ExitStack() as stack:
        with patch.object(app_settings, "worker_enabled", False):
            client = _start_app(stack, job_store, no_worker)
        yield client, job_store


@pytest.fixture
def worker_disabled_client(_shared_api_only_app, monkeypatch):
    """Give a test the API-only app with an empty queue, whatever an earlier test set on the store.

    The in-process worker is never constructed, so ``/health`` and ``/queue``
    must answer from the store alone.

    Args:
        _shared_api_only_app: The running app and its job store mock.
        monkeypatch: Turns the worker off for the requests, which read the setting again.

    Returns:
        A 2-tuple of ``(client, job_store)``.
    """
    client, job_store = _shared_api_only_app
    monkeypatch.setattr(app_settings, "worker_enabled", False)
    job_store.get_queue_metrics.return_value = (0, 0.0)
    job_store.count_jobs_by_status.return_value = {}
    return client, job_store


def test_health_worker_disabled_returns_200(worker_disabled_client):
    """An API-only pod is healthy without an in-process worker."""
    client, _ = worker_disabled_client
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == HEALTH_STATUS_OK


def test_queue_worker_disabled_reports_store_counts(worker_disabled_client):
    """Queue status comes from the shared store, and a fresh queue reads alive."""
    client, store = worker_disabled_client
    store.get_queue_metrics.return_value = (2, 30.0)
    store.count_jobs_by_status.return_value = {"running": 1, "validating": 1, "pending": 2}
    body = client.get("/queue").json()
    assert body["pending_jobs"] == 2
    assert body["active_jobs"] == 2
    assert body["worker_threads"] == 0
    assert body["workers_alive"] is True


def test_queue_worker_disabled_flags_stalled_queue(worker_disabled_client):
    """Pending work nobody claims past the stale threshold reads as not alive."""
    client, store = worker_disabled_client
    store.get_queue_metrics.return_value = (3, 100_000.0)
    body = client.get("/queue").json()
    assert body["workers_alive"] is False


def test_the_agent_tools_do_not_include_the_call_approval_route(shared_client):
    """The agent's MCP tools come from the routes tagged ``agent``; the approval route has no such tag."""
    client, _ = shared_client
    path = "/desktop/v1/connectors/{connection_id}/approvals"

    [operation] = client.app.openapi()["paths"][path].values()

    assert AGENT_TAG not in operation["tags"]


async def _mcp_tools(app: FastAPI) -> list[list[dict[str, Any]]]:
    """List the tools that both MCP servers offer for ``app``, in their order.

    Args:
        app: The app to project.

    Returns:
        The tools of the in-app server and of the remote platform server, as a client gets them.
    """
    servers: list[FastMCP] = []
    real = FastMCP.from_openapi

    def record(**kwargs: Any) -> FastMCP:
        """Keep the server that a caller builds."""
        servers.append(real(**kwargs))
        return servers[-1]

    with patch.object(FastMCP, "from_openapi", record):
        mount_mcp_on_app(app)
        build_route_server(app)
    return [[tool.to_mcp_tool().model_dump() for tool in await server.list_tools()] for server in servers]


async def test_mcp_tools_match_the_full_openapi_document(app_client) -> None:
    """The small MCP document gives the same tools, in the same order, as the document of all routes."""
    app = app_client[0].app
    # A stored document here means that the start built the full one, or that /openapi.json would serve the small one.
    assert app.openapi_schema is None
    small = await _mcp_tools(app)
    assert app.openapi_schema is None

    def full_document(full_app: FastAPI) -> dict[str, Any]:
        """Return the document of all routes."""
        return full_app.openapi()

    with (
        patch("core.api.mcp_mount.agent_openapi", full_document),
        patch("core.api.remote_mcp_routes.agent_openapi", full_document),
    ):
        full = await _mcp_tools(app)

    tagged = [
        operation["operationId"]
        for path in app.openapi()["paths"].values()
        for operation in path.values()
        if AGENT_TAG in operation["tags"]
    ]
    assert len(small) == 2
    assert len(small[0]) == len(tagged) > len(small[1]) > 0
    for small_tools, full_tools in zip(small, full, strict=True):
        assert [tool["name"] for tool in small_tools] == [tool["name"] for tool in full_tools]
        assert small_tools == full_tools


def test_large_answer_is_gzipped_at_level_6(app_client):
    """A large answer decodes, and its size on the wire is the size that gzip level 6 gives."""
    client, _, _ = app_client
    plain = client.get("/openapi.public.json", headers={"Accept-Encoding": "identity"})
    packed = client.get("/openapi.public.json", headers={"Accept-Encoding": "gzip"})

    assert "content-encoding" not in plain.headers
    assert packed.headers["content-encoding"] == "gzip"
    assert packed.content == plain.content
    assert int(packed.headers["content-length"]) == len(gzip.compress(plain.content, 6))


def test_event_stream_is_not_gzipped(app_client):
    """A large event stream keeps its raw bytes, so each event reaches the browser at once."""
    client, _, _ = app_client
    event = "data: " + "x" * 2000 + "\n\n"
    client.app.add_api_route("/probe-stream", lambda: StreamingResponse(iter([event]), media_type="text/event-stream"))

    response = client.get("/probe-stream", headers={"Accept-Encoding": "gzip"})

    assert "content-encoding" not in response.headers
    assert response.text == event
