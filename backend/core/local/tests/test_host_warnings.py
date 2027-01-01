"""Tests for the warnings about the disk and the memory of this Mac."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from .. import host_warnings

_GIB = 1024**3


class _Mac:
    """The fake Mac: a clock, a disk and the memory."""

    def __init__(self) -> None:
        """Start with enough of everything."""
        self.now = 1_000_000.0
        self.free = 100 * _GIB
        self.total = 500 * _GIB
        self.pressure = 1
        self.used = 20 * _GIB

    def look(self) -> list[tuple[str, float, int]]:
        """Read the warnings ten seconds later.

        Returns:
            Each warning's kind, start and bytes.
        """
        self.now += 10
        return [(item["kind"], item["since"], item["bytes"]) for item in host_warnings.read_warnings()]


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> _Mac:
    """Replace every measurement.

    Args:
        monkeypatch: Replaces them.

    Returns:
        The fake Mac.
    """
    mac = _Mac()
    monkeypatch.setattr(host_warnings, "_open", {})
    monkeypatch.setattr(host_warnings, "_asked_at", 0.0)
    monkeypatch.setattr(host_warnings.time, "time", lambda: mac.now)
    monkeypatch.setattr(host_warnings, "_disk", lambda: (mac.free, mac.total))
    monkeypatch.setattr(host_warnings, "_pressure", lambda: mac.pressure)
    monkeypatch.setattr(host_warnings, "_used_memory", lambda _pid: mac.used)
    return mac


def test_the_disk_warning_ends_well_above_its_limit(mac: _Mac) -> None:
    """It starts below 5 GiB, stays the same warning up to 6.25 GiB, and a later one is new."""
    mac.free = 5 * _GIB
    assert mac.look() == []
    mac.free = 4 * _GIB
    [(kind, since, free)] = mac.look()
    assert (kind, free) == ("disk", 4 * _GIB)
    mac.free = 6 * _GIB
    assert mac.look() == [("disk", since, 6 * _GIB)]
    mac.free = 7 * _GIB
    assert mac.look() == []
    mac.free = 4 * _GIB
    assert mac.look()[0][1] > since


def test_a_small_disk_uses_a_share(mac: _Mac) -> None:
    """On a disk of 20 GiB the limit is 5 percent, which is 1 GiB."""
    mac.total = 20 * _GIB
    mac.free = 2 * _GIB
    assert mac.look() == []
    mac.free = _GIB - 1
    assert [item[0] for item in mac.look()] == ["disk"]


def test_memory_needs_pressure_and_much_use(mac: _Mac) -> None:
    """The pressure alone or the use alone gives no warning, and one normal look does not end it."""
    assert mac.look() == []
    mac.pressure, mac.used = 2, 8 * _GIB
    assert mac.look() == []
    mac.used = 9 * _GIB
    [(kind, since, used)] = mac.look()
    assert (kind, used) == ("memory", 9 * _GIB)
    mac.pressure = 1
    assert mac.look() == [("memory", since, 9 * _GIB)]
    mac.pressure = 2
    assert mac.look()[0][1] == since
    mac.pressure = 1
    mac.look()
    assert mac.look() == []


def test_critical_memory_and_a_long_gap_start_a_new_warning(mac: _Mac) -> None:
    """A warning that the user hid shows again when it gets worse, or after nobody looked for a time."""
    mac.pressure, mac.used = 2, 9 * _GIB
    first = mac.look()[0][1]
    mac.pressure = 4
    second = mac.look()[0][1]
    assert second > first
    assert mac.look()[0][1] == second
    mac.now += 1000
    assert mac.look()[0][1] > second


@pytest.mark.skipif(sys.platform != "darwin", reason="reads macOS counters")
def test_the_real_counters_answer() -> None:
    """The memory covers child processes, and the other two answers are possible values."""
    alone = host_warnings._used_memory(os.getpid())
    child = subprocess.Popen(
        [sys.executable, "-c", "x = bytearray(b'1' * 60_000_000); print('up', flush=True); input()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert child.stdout is not None
        child.stdout.readline()
        assert host_warnings._used_memory(os.getpid()) - alone > 40_000_000
    finally:
        child.kill()
        child.communicate()
    assert host_warnings._pressure() in (1, 2, 4)
    disk = host_warnings._disk()
    assert disk is not None
    assert 0 <= disk[0] <= disk[1]
