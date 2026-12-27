"""Tests for the worker count of ``pytest -n auto``."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest
from xdist import plugin as xdist_plugin

import pytest_auto_workers
from pytest_auto_workers import WORKER_BYTES, bounded_workers, meminfo_available, vm_stat_available

_VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                              100.
Pages active:                           5000.
Pages inactive:                          200.
Pages speculative:                        30.
Pages throttled:                           0.
Pages wired down:                       7000.
"""


@pytest.mark.parametrize(
    ("default", "cpus", "load", "gib", "expected"),
    [
        (18, 18, 0.4, 40, 18),
        (18, 18, 10.0, 40, 8),
        (18, 18, 105.0, 40, 1),
        (18, 18, 0.0, 6, 6),
        (18, 18, 0.0, 0, 1),
        (18, 18, 3.0, None, 15),
        (2, 64, 10.0, 40, 2),
    ],
    ids=["idle", "busy", "overloaded", "low memory", "no memory", "unknown memory", "small CPU affinity"],
)
def test_count_fits_the_free_cpus_and_memory(
    default: int, cpus: int, load: float, gib: int | None, expected: int
) -> None:
    """The count is the smallest bound, and never less than 1."""
    available = None if gib is None else gib * WORKER_BYTES
    assert bounded_workers(default, cpus, load, available) == expected


def test_available_memory_parsers() -> None:
    """Each parser returns bytes, or ``None`` for text that it does not know."""
    assert meminfo_available("MemTotal: 900 kB\nMemFree: 1 kB\nMemAvailable:    300 kB\n") == 300 * 1024
    assert vm_stat_available(_VM_STAT) == 330 * 16384
    assert meminfo_available("") is None
    assert vm_stat_available("") is None


def _resolve(pytestconfig: pytest.Config) -> int:
    """Call the hook as xdist does for ``-n auto``.

    Args:
        pytestconfig: The configuration of this run.

    Returns:
        The worker count.
    """
    config = SimpleNamespace(option=SimpleNamespace(numprocesses="auto"))
    return pytestconfig.hook.pytest_xdist_auto_num_workers(config=config)


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        ({}, 1),
        ({"PYTEST_XDIST_AUTO_NUM_WORKERS": "7"}, 7),
        ({"CI": "true"}, None),
    ],
    ids=["busy", "explicit count", "CI"],
)
def test_hook_lowers_only_an_automatic_local_count(
    pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], expected: int | None
) -> None:
    """A busy machine gets one worker. An explicit count and CI keep the count of xdist (``None`` here)."""
    if not pytestconfig.pluginmanager.hasplugin("xdist"):
        pytest.skip("this run turned xdist off")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setattr(os, "getloadavg", lambda: (1000.0, 0.0, 0.0))
    monkeypatch.setattr(pytest_auto_workers, "available_memory", lambda: None)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    if expected is None:
        config: Any = SimpleNamespace(option=SimpleNamespace(numprocesses="auto"))
        expected = xdist_plugin.pytest_xdist_auto_num_workers(config)
    assert _resolve(pytestconfig) == expected


@pytest.mark.filterwarnings("ignore:PYTEST_XDIST_AUTO_NUM_WORKERS is not a number")
def test_hook_bounds_the_count_when_the_environment_value_is_not_a_number(
    pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """xdist ignores a value that is not an integer, so the bound still applies."""
    if not pytestconfig.pluginmanager.hasplugin("xdist"):
        pytest.skip("this run turned xdist off")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "many")
    monkeypatch.setattr(os, "getloadavg", lambda: (1000.0, 0.0, 0.0))
    monkeypatch.setattr(pytest_auto_workers, "available_memory", lambda: None)
    assert _resolve(pytestconfig) == 1
