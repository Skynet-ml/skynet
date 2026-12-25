"""Tests for the worker count of ``pytest -n auto``."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

import auto_workers
from auto_workers import WORKER_BYTES, bounded_workers, meminfo_available, vm_stat_available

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


def test_hook_lowers_auto_and_keeps_the_environment_value(
    pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy machine gets one worker, but an explicit environment value wins."""
    if not pytestconfig.pluginmanager.hasplugin("xdist"):
        pytest.skip("this run turned xdist off")
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setattr(os, "getloadavg", lambda: (1000.0, 0.0, 0.0))
    monkeypatch.setattr(auto_workers, "available_memory", lambda: None)
    assert _resolve(pytestconfig) == 1
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "7")
    assert _resolve(pytestconfig) == 7
