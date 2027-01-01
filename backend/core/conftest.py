"""Shared fixtures and file sharding for the core test suite.

Regenerate measured durations with
``SKYNET_TEST_DURATIONS_OUT=core/test_durations.json uv run pytest core/ -q -n auto``.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import statistics
import sys
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

import fast_test_setup
from core.config import app_env
from core.local import cli_token_pricing
from core.local.chat_providers import acp_registry

_DURATION_FILE = Path(__file__).with_name("test_durations.json")
# xdist reports reach the controller, so only it may write the shared artifacts.
_is_controller = False
_dispatched_nodeids: list[str] = []
_file_durations: dict[str, float] = {}


def _load_test_durations(path: Path = _DURATION_FILE) -> dict[str, float] | None:
    """Load valid per-file test durations.

    Args:
        path: JSON file that maps test file prefixes to seconds.

    Returns:
        Valid durations, or ``None`` when the file cannot be used.
    """
    try:
        values: Any = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(values, dict):
        return None
    durations: dict[str, float] = {}
    invalid = 0
    for name, seconds in values.items():
        if not isinstance(name, str) or not name or isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            invalid += 1
            continue
        try:
            duration = float(seconds)
        except OverflowError:
            invalid += 1
            continue
        if not math.isfinite(duration) or duration < 0:
            invalid += 1
            continue
        durations[name] = duration
    if invalid:
        print(f"warning: ignored {invalid} invalid test duration entr{'y' if invalid == 1 else 'ies'}", file=sys.stderr)
    return durations


def _duration_for_path(path: str, durations: dict[str, float]) -> float:
    """Return a file's measured duration or the median duration.

    Args:
        path: Test file nodeid prefix.
        durations: Measured durations keyed by test file prefix.

    Returns:
        The measured duration or median fallback.
    """
    return durations.get(path, statistics.median(durations.values()) if durations else 1.0)


def _assign_test_files(paths: list[str], shard_count: int, durations: dict[str, float] | None) -> dict[str, int]:
    """Assign each test file to one deterministic shard.

    Args:
        paths: Test file nodeid prefixes.
        shard_count: Number of shards.
        durations: Valid durations, or ``None`` to use CRC32 fallback.

    Returns:
        A mapping from each file prefix to its shard index.
    """
    files = sorted(set(paths))
    if durations is None:
        return {path: zlib.crc32(path.encode()) % shard_count for path in files}

    loads = [0.0] * shard_count
    assignments: dict[str, int] = {}
    for path in sorted(files, key=lambda file: (-_duration_for_path(file, durations), file)):
        shard = min(range(shard_count), key=lambda index: (loads[index], index))
        assignments[path] = shard
        loads[shard] += _duration_for_path(path, durations)
    return assignments


def pytest_configure(config: pytest.Config) -> None:
    """Reset dispatched-test tracking on the controller process.

    Args:
        config: Pytest configuration for this process.
    """
    global _is_controller
    _is_controller = not hasattr(config, "workerinput")
    if _is_controller:
        _dispatched_nodeids.clear()
        _file_durations.clear()


def pytest_pycollect_makemodule(module_path: Path) -> None:
    """Load ``core.storage`` before a telemetry test, because ``core.telemetry`` cannot be the first import.

    ``core.telemetry`` needs ``core.storage``, which needs ``core.billing``, which needs ``core.telemetry``.

    Args:
        module_path: The test file that pytest will import.
    """
    if module_path.is_relative_to(Path(__file__).with_name("telemetry")):
        importlib.import_module("core.storage")


def pytest_collection_finish(session: pytest.Session) -> None:
    """Write collected nodeids from the controller.

    Args:
        session: The active pytest session.
    """
    collected_out = os.environ.get("SKYNET_TEST_COLLECTED_OUT")
    if _is_controller and collected_out:
        Path(collected_out).write_text(
            "".join(f"{item.nodeid}\n" for item in session.items),
            encoding="utf-8",
        )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Record dispatched tests and their per-file phase durations on the controller.

    Args:
        report: A test report for one execution phase.
    """
    if not _is_controller:
        return
    if report.when == "setup":
        _dispatched_nodeids.append(report.nodeid)
    path = report.nodeid.split("::", 1)[0]
    _file_durations[path] = _file_durations.get(path, 0.0) + report.duration


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Write optional dispatch and duration reports after the controller session.

    Args:
        session: The pytest session that is finishing.
    """
    if not _is_controller:
        return
    dispatched_out = os.environ.get("SKYNET_TEST_DISPATCHED_OUT")
    if dispatched_out:
        Path(dispatched_out).write_text(
            "".join(f"{nodeid}\n" for nodeid in sorted(_dispatched_nodeids)),
            encoding="utf-8",
        )
    durations_out = os.environ.get("SKYNET_TEST_DURATIONS_OUT")
    if durations_out:
        Path(durations_out).write_text(
            json.dumps(dict(sorted(_file_durations.items())), indent=2) + "\n",
            encoding="utf-8",
        )


@pytest.fixture(autouse=True)
def _offline_openrouter_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pricing off the network so charges come from the static table or fallback.

    Args:
        monkeypatch: Pytest's patch fixture, which restores the flag afterwards.
    """
    openrouter_prices = fast_test_setup.guarded_module("core.billing.openrouter_prices")
    if openrouter_prices is not None:
        openrouter_prices.reset()
        monkeypatch.setattr(openrouter_prices, "fetch_enabled", False)
    cli_token_pricing.reset()
    monkeypatch.setattr(cli_token_pricing, "fetch_enabled", False)


@pytest.fixture(autouse=True)
def _offline_interview_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the interview-model pick from fetching OpenRouter stats in a background thread.

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    interview_model = fast_test_setup.guarded_module("core.api.interview_model")
    if interview_model is not None:
        monkeypatch.setattr(interview_model, "_kick_refresh", lambda: None)


@pytest.fixture(autouse=True)
def _temporary_account_files(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep skill archives and exports out of the home folder.

    Args:
        monkeypatch: Pytest's patch fixture.
        tmp_path_factory: Pytest's factory of temporary folders.
    """
    account_files = fast_test_setup.guarded_module("core.storage.account_files")
    if account_files is not None:
        monkeypatch.setattr(account_files, "DEV_ROOT", tmp_path_factory.getbasetemp() / f"objects-{uuid4()}")


@pytest.fixture(autouse=True)
def _no_real_cli_plugins(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the plugins of this computer's CLIs out of the shared MCP manager.

    The manager binds the real home folder and copies each plugin's servers into
    its list and their values into the real Keychain. It also outlives a test.

    Args:
        monkeypatch: Pytest's patch fixture.

    Yields:
        Control to the test.
    """
    local_mcp = fast_test_setup.guarded_module("core.local.local_mcp")
    if local_mcp is not None:
        monkeypatch.setattr(local_mcp, "_manager", None)
        monkeypatch.setattr(local_mcp.LocalMcpManager, "_sync_plugins", lambda _self, confirmed=None: None)
    yield
    # The lookup runs after the test, so it also finds a module that the test itself loaded.
    if loaded := sys.modules.get("core.local.local_mcp"):
        loaded._manager = None  # ty: ignore[invalid-assignment]


@pytest.fixture(autouse=True)
def _unbind_mcp_connections() -> Iterator[None]:
    """Unbind the MCP connection engine after each test.

    ``create_app()`` binds the module-level engine, often to a mock store's
    engine, and nothing else unbinds it, so a later test would see it (SKY-445).

    Yields:
        Control to the test.
    """
    yield
    # The lookup runs after the test, so it also finds a module that the test itself loaded.
    if mcp_oauth_client := sys.modules.get("core.billing.mcp_oauth_client"):
        mcp_oauth_client.configure_mcp_connections(None)


@pytest.fixture(autouse=True)
def _unbind_turn_registries() -> Iterator[None]:
    """Unbind the process-wide approval, steer and stop registries after each test.

    The generalist router binds them to its store's engine, often a mock. A later
    test in the same process would then read mock rows: an approval loses its
    comment, and a subagent fails before a stop reaches it (SKY-1390).

    Yields:
        Control to the test.
    """
    yield
    if generalist := sys.modules.get("core.service_gateway.agents.generalist"):
        generalist.get_approval_registry().bind_engine(None)
    if steering := sys.modules.get("core.service_gateway.agents.steering"):
        steering.get_steer_store().bind_engine(None)
    if subagents := sys.modules.get("core.service_gateway.agents.subagents"):
        subagents.get_subagent_stops().bind_engine(None)


@pytest.fixture(autouse=True)
def _offline_registry_agents(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the public ACP registry out of the tests, and its agents out of the next test.

    A listing of the models fetches the registry, saves it in the state folder
    and adds its agents to the process-wide ``PROVIDERS``. A later test that
    reads the built-in providers would then see them too.

    Args:
        monkeypatch: Replaces the fetch of a catalog that has no fake transport.

    Yields:
        Control to the test.
    """
    fetch = acp_registry.Catalog._fetch

    async def offline(self: acp_registry.Catalog) -> bytes:
        """Fetch only through a fake transport.

        Args:
            self: The catalog.

        Returns:
            The index.
        """
        if self._transport is None:
            raise httpx.ConnectError("Tests do not fetch the public ACP registry.")
        return await fetch(self)

    monkeypatch.setattr(acp_registry.Catalog, "_fetch", offline)
    yield
    if registry := sys.modules.get("core.local.chat_providers.registry"):
        factory = registry.acp_registry.RegistryProviderFactory
        for name in [name for name, provider in registry.PROVIDERS.items() if isinstance(provider, factory)]:
            del registry.PROVIDERS[name]


@pytest.fixture(autouse=True)
def _clear_server_stop_flags() -> None:
    """Clear the flags that say this server stops, before each test.

    A real process ends after its stop, so nothing clears them. A test that
    stops an app would leave them set, and each later detached turn ends at
    once. The clear comes before the test, because an app that a whole module
    shares stops after its last test.
    """
    if chat_stop := sys.modules.get("core.service_gateway.agents.chat_stop"):
        chat_stop.allow_detached_turns()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only this CI shard's test files when ``APP_TEST_SHARD`` is set.

    CI splits ``core/`` across parallel jobs with ``APP_TEST_SHARD=i/n``
    (``SKYNET_TEST_SHARD`` is still read).
    Whole files land on one shard so module fixtures still run once per file.

    Args:
        config: The pytest config, used to report deselected tests.
        items: The collected tests, filtered in place.
    """
    spec = app_env("APP_TEST_SHARD")
    if not spec:
        return
    index, total = (int(part) for part in spec.split("/"))
    paths = [item.nodeid.split("::")[0] for item in items]
    assignments = _assign_test_files(paths, total, _load_test_durations())
    keep, drop = [], []
    for item in items:
        bucket = assignments[item.nodeid.split("::")[0]]
        (keep if bucket == index else drop).append(item)
    items[:] = keep
    config.hook.pytest_deselected(items=drop)
