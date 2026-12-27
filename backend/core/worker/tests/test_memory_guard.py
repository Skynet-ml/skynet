"""Tests for the cgroup memory probe and the worker's admission deferral.

The probe must read whichever cgroup layout the container runs (v2 first,
v1 fallback) and, critically, report ``None`` — never a guess — when no
limit is readable, because ``None`` is what keeps the gate inert on dev
machines and unlimited pods.
"""

import http.client
import io
import json
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest

from core.config import settings
from core.worker import memory_guard
from core.worker.engine import BackgroundWorker
from core.worker.memory_guard import container_memory, memory_usage_fraction


def _paths(tmp_path: Path, **files: str) -> dict[str, Path]:
    """Write the given cgroup files into ``tmp_path`` and return all four probe paths.

    Args:
        tmp_path: Test-scoped directory to hold the fake cgroup files.
        **files: ``name → content`` for the files that should exist; the four
            probe kwargs always point into ``tmp_path`` so unnamed ones read
            as missing.

    Returns:
        Kwargs for :func:`memory_usage_fraction`.
    """
    for name, content in files.items():
        (tmp_path / name).write_text(content)
    return {
        "current_path": tmp_path / "current",
        "max_path": tmp_path / "max",
        "v1_usage_path": tmp_path / "v1_usage",
        "v1_limit_path": tmp_path / "v1_limit",
    }


def test_cgroup_v2_fraction(tmp_path):
    """v2 usage/limit produces the plain ratio."""
    kwargs = _paths(tmp_path, current="1073741824", max="4294967296")
    assert memory_usage_fraction(**kwargs) == pytest.approx(0.25)


def test_cgroup_v2_unlimited_falls_back_to_v1(tmp_path):
    """A v2 'max' token means unlimited there; v1 files still apply."""
    kwargs = _paths(tmp_path, current="1", max="max", v1_usage="500", v1_limit="1000")
    assert memory_usage_fraction(**kwargs) == pytest.approx(0.5)


def test_cgroup_v1_unlimited_sentinel_reads_as_none(tmp_path):
    """v1's huge no-limit sentinel must not be treated as a real limit."""
    kwargs = _paths(tmp_path, v1_usage="500", v1_limit=str(1 << 62))
    assert memory_usage_fraction(**kwargs) is None


def test_missing_files_read_as_none(tmp_path):
    """No cgroup files at all (dev machine) → None, keeping the gate inert."""
    assert memory_usage_fraction(**_paths(tmp_path)) is None


def test_garbage_content_reads_as_none(tmp_path):
    """Unparseable file contents must not crash or produce a fraction."""
    kwargs = _paths(tmp_path, current="not-a-number", max="4096")
    assert memory_usage_fraction(**kwargs) is None


class _StubWorker:
    """Bare object carrying just the state ``_defer_for_memory_pressure`` uses."""

    def __init__(self) -> None:
        """Initialize the admission-log state the real worker holds."""
        self._admission_last_log = 0.0
        self._activity_lock = threading.Lock()


def test_defer_for_memory_pressure_gates_on_threshold(monkeypatch):
    """Above the threshold the claim defers; below it (or unknown) it proceeds."""
    stub = _StubWorker()
    defer = BackgroundWorker._defer_for_memory_pressure

    monkeypatch.setattr(settings, "job_admission_max_memory_fraction", 0.85)
    monkeypatch.setattr("core.worker.engine.memory_usage_fraction", lambda: 0.9)
    assert defer(stub) is True

    monkeypatch.setattr("core.worker.engine.memory_usage_fraction", lambda: 0.5)
    assert defer(stub) is False

    monkeypatch.setattr("core.worker.engine.memory_usage_fraction", lambda: None)
    assert defer(stub) is False

    monkeypatch.setattr(settings, "job_admission_max_memory_fraction", 0.0)
    monkeypatch.setattr("core.worker.engine.memory_usage_fraction", lambda: 0.99)
    assert defer(stub) is False


def _container(tmp_path: Path, **files: str) -> tuple[int, int] | None:
    """Read the container's memory from fake cgroup files.

    Args:
        tmp_path: Holds the files.
        **files: ``name -> content`` of the files that exist.

    Returns:
        The used bytes and the limit.
    """
    kwargs = _paths(tmp_path, **files)
    return container_memory(**kwargs, stat_path=tmp_path / "stat", v1_stat_path=tmp_path / "v1_stat")


class _Ecs:
    """The task metadata address: gives its answers in order, and can keep a caller waiting."""

    def __init__(self) -> None:
        """Start with no answer, and hold nobody."""
        self.answers: list[Any] = []
        self.calls = 0
        self.open = threading.Event()
        self.open.set()

    def urlopen(self, url: str, timeout: float) -> io.BytesIO:
        """Give the next answer: raise an error, send bytes as they are, or send the limit in an answer."""
        assert url == "http://169.254.170.2/v4/x/task"
        assert timeout <= 2
        self.calls += 1
        assert self.open.wait(10)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps({"Limits": {"Memory": answer}}).encode())


def _settle() -> None:
    """Wait until no read of the task's limit runs."""
    end = time.monotonic() + 10
    while memory_guard._TASK_LIMIT._reading:
        assert time.monotonic() < end
        time.sleep(0.005)


@pytest.fixture
def ecs(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Ecs]:
    """Run in an ECS task that asked for no limit yet."""
    made = _Ecs()
    monkeypatch.setattr(memory_guard, "_TASK_LIMIT", memory_guard._TaskLimit())
    monkeypatch.setenv("ECS_CONTAINER_METADATA_URI_V4", "http://169.254.170.2/v4/x")
    monkeypatch.setattr(urllib.request, "urlopen", made.urlopen)
    yield made
    made.open.set()
    _settle()


def test_the_container_memory_leaves_out_idle_file_cache(tmp_path, monkeypatch):
    """The kernel drops idle cache before it kills, in both cgroup layouts."""
    monkeypatch.delenv("ECS_CONTAINER_METADATA_URI_V4", raising=False)
    v2 = {"current": "900", "max": "1000", "stat": "anon 5\ninactive_file 300\n"}
    assert _container(tmp_path, **v2) == (600, 1000)
    v1 = tmp_path / "v1"
    v1.mkdir()
    files = {"v1_usage": "900", "v1_limit": "2000", "v1_stat": "inactive_file 1\ntotal_inactive_file 200\n"}
    assert _container(v1, **files) == (700, 2000)


_NO_LIMIT = {"current": "100", "max": "max"}


def test_a_container_without_a_limit_uses_the_ecs_tasks_limit(tmp_path, ecs):
    """Fargate can limit only the task. A good answer is kept."""
    ecs.answers = [3072]
    assert _container(tmp_path, **_NO_LIMIT) is None
    _settle()
    assert _container(tmp_path, **_NO_LIMIT) == (100, 3072 * 1024 * 1024)
    v1 = tmp_path / "v1"
    v1.mkdir()
    assert _container(v1, v1_usage="50", v1_limit=str(1 << 62)) == (50, 3072 * 1024 * 1024)
    assert ecs.calls == 1


def test_nobody_waits_for_ecs_and_all_share_one_read(tmp_path, ecs):
    """While ECS does not answer, the limit is unknown, and nothing asks a second time."""
    ecs.open.clear()
    ecs.answers = [3072]
    start = time.monotonic()
    assert [_container(tmp_path, **_NO_LIMIT) for _ in range(20)] == [None] * 20
    assert time.monotonic() - start < 1
    ecs.open.set()
    _settle()
    assert _container(tmp_path, **_NO_LIMIT) == (100, 3072 * 1024 * 1024)
    assert ecs.calls == 1


def test_a_failed_read_is_tried_again_only_after_a_while(tmp_path, ecs, monkeypatch):
    """One early failure neither asks at every start nor turns the guard off for good."""
    ecs.answers = [OSError("no answer"), 3072]
    for _ in range(5):
        assert _container(tmp_path, **_NO_LIMIT) is None
        _settle()
    assert ecs.calls == 1
    clock = time.monotonic
    monkeypatch.setattr(memory_guard.time, "monotonic", lambda: clock() + 61)
    assert _container(tmp_path, **_NO_LIMIT) is None
    _settle()
    assert _container(tmp_path, **_NO_LIMIT) == (100, 3072 * 1024 * 1024)


def test_a_process_with_no_thread_left_knows_no_limit(tmp_path, ecs, monkeypatch):
    """The start goes on, and a later one asks again."""

    def refuse(_thread: threading.Thread) -> None:
        """Fail as the system does."""
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert _container(tmp_path, **_NO_LIMIT) is None
    assert not memory_guard._TASK_LIMIT._reading


@pytest.mark.parametrize(
    "answer",
    [
        URLError("refused"),
        TimeoutError("late"),
        ConnectionResetError("cut"),
        http.client.BadStatusLine("x"),
        http.client.IncompleteRead(b"{"),
        ValueError("unknown url type"),
        b"",
        b'{"Limits": {"Memory": 30',
        b"\xff\xfe",
        b"[" * 100_000,
        b"null",
        b"[]",
        b'"text"',
        b"{}",
        b'{"Limits": null}',
        b'{"Limits": []}',
        b'{"Limits": {"CPU": 0.5}}',
        b'{"Limits": {"Memory": Infinity}}',
        b'{"Limits": {"Memory": -Infinity}}',
        b'{"Limits": {"Memory": NaN}}',
        b'{"Limits": {"Memory": 1e999}}',
        0,
        0.0,
        0.5,
        -5,
        "3072",
        True,
        None,
        [3072],
        {"MiB": 3072},
    ],
    ids=lambda answer: repr(answer)[:40],
)
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_bad_ecs_answer_means_no_known_limit(tmp_path, ecs, monkeypatch, answer):
    """No start fails or waits because of it, and a good answer later still counts."""
    ecs.answers = [answer, 3072]
    assert _container(tmp_path, **_NO_LIMIT) is None
    _settle()
    assert ecs.calls == 1
    assert _container(tmp_path, **_NO_LIMIT) is None
    monkeypatch.setattr(memory_guard._TASK_LIMIT, "_next_read", 0.0)
    _container(tmp_path, **_NO_LIMIT)
    _settle()
    assert _container(tmp_path, **_NO_LIMIT) == (100, 3072 * 1024 * 1024)


@pytest.mark.parametrize(("answer", "mib"), [(512, 512), (3072.0, 3072), (30720, 30720)])
def test_a_good_ecs_answer_is_the_limit(tmp_path, ecs, answer, mib):
    """ECS gives MiB."""
    ecs.answers = [answer]
    _container(tmp_path, **_NO_LIMIT)
    _settle()
    assert _container(tmp_path, **_NO_LIMIT) == (100, mib * 1024 * 1024)


def test_the_containers_own_limit_wins_over_the_tasks(tmp_path, ecs):
    """ECS is not asked at all then."""
    assert _container(tmp_path, current="100", max="1000") == (100, 1000)
    assert ecs.calls == 0


def test_unknown_container_memory_reads_as_none(tmp_path, monkeypatch):
    """No limit anywhere, or no usage: never a guess, and never the host's memory."""
    monkeypatch.delenv("ECS_CONTAINER_METADATA_URI_V4", raising=False)
    assert _container(tmp_path) is None
    assert _container(tmp_path, current="100", max="max") is None
