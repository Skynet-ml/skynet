"""Container memory-usage probe for job admission control.

Reads the cgroup accounting the OOM killer actually enforces (v2 first, v1
fallback) so the worker can stop claiming new jobs when the pod is near its
memory limit — the job then waits in the Postgres queue for this pod (or a
peer) to free up, instead of the whole container being OOM-killed mid-run.
The API's line of waiting subagents (``start_line``) reads the same numbers.
"""

from __future__ import annotations

import json
import os
import urllib.request
from functools import lru_cache
from pathlib import Path

_CGROUP_V2_CURRENT = Path("/sys/fs/cgroup/memory.current")
_CGROUP_V2_MAX = Path("/sys/fs/cgroup/memory.max")
_CGROUP_V1_USAGE = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
_CGROUP_V1_LIMIT = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
_CGROUP_V2_STAT = Path("/sys/fs/cgroup/memory.stat")
_CGROUP_V1_STAT = Path("/sys/fs/cgroup/memory/memory.stat")
_TASK_METADATA_ENV = "ECS_CONTAINER_METADATA_URI_V4"
_TASK_METADATA_TIMEOUT_SECONDS = 2.0

# cgroup v1 reports "no limit" as a huge page-aligned sentinel rather than a
# token; anything this large means the container is effectively unlimited.
_V1_UNLIMITED_FLOOR = 1 << 60


def _read_bytes(path: Path) -> int | None:
    """Parse one cgroup byte-count file; ``None`` for missing/`max`/garbage."""
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    if text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def memory_usage_fraction(
    current_path: Path = _CGROUP_V2_CURRENT,
    max_path: Path = _CGROUP_V2_MAX,
    v1_usage_path: Path = _CGROUP_V1_USAGE,
    v1_limit_path: Path = _CGROUP_V1_LIMIT,
) -> float | None:
    """Return the container's memory usage as a fraction of its limit.

    Args:
        current_path: cgroup v2 usage file (overridable for tests).
        max_path: cgroup v2 limit file.
        v1_usage_path: cgroup v1 usage file, tried when v2 is absent.
        v1_limit_path: cgroup v1 limit file.

    Returns:
        ``usage / limit`` in [0, ∞), or ``None`` when no readable limit exists
        (unlimited cgroup, or a non-Linux dev machine) — callers must treat
        ``None`` as "no admission gating possible".
    """
    current = _read_bytes(current_path)
    limit = _read_bytes(max_path)
    if current is None or limit is None:
        current = _read_bytes(v1_usage_path)
        limit = _read_bytes(v1_limit_path)
        if limit is not None and limit >= _V1_UNLIMITED_FLOOR:
            return None
    if current is None or limit is None or limit <= 0:
        return None
    return current / limit


def _idle_file_bytes(path: Path, key: str) -> int:
    """Read how much file cache the kernel can drop at once.

    Args:
        path: The cgroup's ``memory.stat`` file.
        key: The field that holds it.

    Returns:
        The bytes; 0 when the file does not say.
    """
    try:
        fields = dict(line.split(maxsplit=1) for line in path.read_text().splitlines() if " " in line)
        return int(fields.get(key, 0))
    except (OSError, ValueError):
        return 0


@lru_cache(maxsize=4)
def _task_limit(url: str) -> int:
    """Ask ECS for the memory limit of this task.

    Args:
        url: The task metadata address that ECS gives to the container.

    Returns:
        The limit in bytes. Only an answer is cached, because the limit never changes.

    Raises:
        OSError: When the address does not answer.
        ValueError: When the answer is not JSON.
        KeyError: When the task has no limit.
        TypeError: When the answer has another shape.
    """
    with urllib.request.urlopen(f"{url}/task", timeout=_TASK_METADATA_TIMEOUT_SECONDS) as answer:
        return int(json.load(answer)["Limits"]["Memory"]) * 1024 * 1024


def _ecs_task_limit() -> int | None:
    """Return the ECS task's memory limit, for a container that has no limit of its own.

    Returns:
        The limit in bytes, or ``None`` outside ECS or when ECS does not say.
    """
    url = os.environ.get(_TASK_METADATA_ENV)
    if not url:
        return None
    try:
        return _task_limit(url)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def container_memory(
    current_path: Path = _CGROUP_V2_CURRENT,
    max_path: Path = _CGROUP_V2_MAX,
    stat_path: Path = _CGROUP_V2_STAT,
    v1_usage_path: Path = _CGROUP_V1_USAGE,
    v1_limit_path: Path = _CGROUP_V1_LIMIT,
    v1_stat_path: Path = _CGROUP_V1_STAT,
) -> tuple[int, int] | None:
    """Return the memory that the container uses and its limit, never the host's.

    Args:
        current_path: cgroup v2 usage file (overridable for tests).
        max_path: cgroup v2 limit file.
        stat_path: cgroup v2 statistics file.
        v1_usage_path: cgroup v1 usage file, tried when v2 is absent.
        v1_limit_path: cgroup v1 limit file.
        v1_stat_path: cgroup v1 statistics file.

    Returns:
        The used bytes, without the file cache that the kernel can drop at once,
        and the limit in bytes. ``None`` when one of them cannot be read.
    """
    used, limit = _read_bytes(current_path), _read_bytes(max_path)
    idle = _idle_file_bytes(stat_path, "inactive_file")
    if used is None:
        used, limit = _read_bytes(v1_usage_path), _read_bytes(v1_limit_path)
        idle = _idle_file_bytes(v1_stat_path, "total_inactive_file")
        if limit is not None and limit >= _V1_UNLIMITED_FLOOR:
            limit = None
    if used is None:
        return None
    # On Fargate only the task has a limit. The container's own files then say "no limit".
    limit = limit or _ecs_task_limit()
    return (max(0, used - idle), limit) if limit else None
