"""Probe the Apple container runtime that local Mac app runs use (SKY-877).

Local mode can run job boxes in Apple container VMs instead of Docker. This
module answers whether that runtime can start a box: the network modes
that local jobs need, an Apple silicon Mac, the ``container`` CLI, a running
system service and the loaded job image.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time

from ....config import Settings
from ....i18n import t
from ....sandbox import NetworkMode
from ....sandbox.providers.apple_container import AppleContainerEnvironment

# The catalog has no container-specific string yet, so this reason is plain
# English, like the cloud sandbox reasons in ``sandbox.py``.
CONTAINER_UNAVAILABLE = "The local container runtime is not running. Restart the app to start it."
# Local run boxes ask for no network or an allowlist (repository workspaces,
# the sandbox broker). The provider enforces both (SKY-878): no network
# attachment, or a host-only network whose only way out is an egress proxy on
# the Mac. It has no open mode, so ``AsyncBridgeRuntime.open`` refuses an
# artifact app that asks for open egress. If the provider ever loses one of
# the two modes, the runtime reports not ready and ``open`` refuses every box
# on it, also for callers that never ask for availability (see
# ``container_jobs_refused_reason``). The local sweep (``sweep.py``) stops
# these boxes when a run ends and removes orphans when a worker starts
# (SKY-1128).
LOCAL_JOB_NETWORK_MODES = frozenset({NetworkMode.DENY_ALL, NetworkMode.ALLOWLIST})
CONTAINER_NETWORK_UNSUPPORTED = (
    "The local container sandbox cannot run jobs. It needs the deny-all and allowlist network modes."
)
_PROBE_TIMEOUT_SECONDS = 10.0
# One catalog request asks for availability several times; a short-lived answer
# keeps a stalled service from costing one probe timeout per question.
_PROBE_CACHE_SECONDS = 5.0
_probe_cache: dict[tuple[str, str], tuple[float, str | None]] = {}
_probe_cache_lock = threading.Lock()


def forget_container_probe() -> None:
    """Drop the kept answers, so the next availability check asks the service again."""
    global _probe_cache
    with _probe_cache_lock:
        # A new dict, not clear: a probe that still runs then keeps its old answer in the old one.
        _probe_cache = {}


def container_jobs_refused_reason() -> str | None:
    """Return a refusal when the provider lacks a network mode of local jobs.

    It makes no CLI call, so a box open and an availability check can both
    use it.

    Returns:
        ``CONTAINER_NETWORK_UNSUPPORTED``, or ``None`` when the provider has
        the deny-all and allowlist network modes.
    """
    if AppleContainerEnvironment.capabilities.network_modes >= LOCAL_JOB_NETWORK_MODES:
        return None
    return CONTAINER_NETWORK_UNSUPPORTED


def container_sandbox_unavailable_reason(settings: Settings) -> str | None:
    """Explain why local Apple container boxes cannot start, or return ``None``.

    The answer is reused for a few seconds per CLI and image. A provider
    that lacks a network mode of local jobs is refused with no CLI call, so a
    run fails at submit, not at its first box.

    Args:
        settings: The backend settings with the ``container`` CLI and the local image.

    Returns:
        A user-facing reason, or ``None`` when the provider supports the
        local job network modes, the service runs and the image exists.
    """
    refused = container_jobs_refused_reason()
    if refused is not None:
        return refused
    key = (settings.container_bin, settings.local_sandbox_image or "")
    now = time.monotonic()
    with _probe_cache_lock:
        cache = _probe_cache
        cached = cache.get(key)
    if cached is not None and now - cached[0] < _PROBE_CACHE_SECONDS:
        return cached[1]
    reason = _probe_container(settings)
    with _probe_cache_lock:
        cache[key] = (time.monotonic(), reason)
    return reason


def container_status(settings: Settings) -> tuple[bool, str | None]:
    """Return whether the container runtime can start a box, and the reason if not.

    Args:
        settings: The backend settings.

    Returns:
        ``(True, None)`` when boxes can start, else ``(False, reason)``.
    """
    reason = container_sandbox_unavailable_reason(settings)
    return reason is None, reason


def _probe_container(settings: Settings) -> str | None:
    """Check the host, the ``container`` CLI, its service and the local image once.

    Args:
        settings: The backend settings with the ``container`` CLI and the local image.

    Returns:
        A user-facing reason, or ``None`` when the service runs and the image exists.
    """
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        return CONTAINER_UNAVAILABLE
    container_bin = shutil.which(settings.container_bin)
    if container_bin is None or not _succeeds([container_bin, "system", "status"]):
        return CONTAINER_UNAVAILABLE
    image = settings.local_sandbox_image
    if not image or not _succeeds([container_bin, "image", "inspect", image]):
        return t("sandbox.docker_image_missing")
    return None


def _succeeds(command: list[str]) -> bool:
    """Run one short CLI command and return whether it exits with 0.

    Args:
        command: The binary and its arguments.

    Returns:
        True when the command ran and exited with 0.
    """
    try:
        result = subprocess.run(command, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
