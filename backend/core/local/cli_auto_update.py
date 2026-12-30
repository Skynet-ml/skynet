"""Update the host CLIs by themselves, when the user turned that on.

The rules come from T3 Code (MIT License, Copyright (c) 2026 T3 Tools Inc.): a newest version waits one day after
Skynet first saw it, a CLI that works in a chat is left alone, and a version gets two tries at most. The update
itself is :func:`.cli_update.start_update`, the same as after a click.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from ..async_tasks import log_failure
from ..config import settings
from . import cli_update

logger = logging.getLogger(__name__)

# Off: a program that updates itself is the user's choice. It applies until the user changes the setting.
ENABLED_BY_DEFAULT = False

_VERSIONS_SECONDS = 20.0
_FIRST_PASS_SECONDS = 5 * 60.0
_PASS_SECONDS = 30 * 60.0
_WAIT_SECONDS = 24 * 3600.0
_TRIES = 2
_POLL_SECONDS = 1.0

_lock = threading.Lock()


def _state_path() -> Path | None:
    """Return the file with the setting and the waiting versions.

    Returns:
        The path, or ``None`` when the app has no state folder.
    """
    return Path(settings.local_state_dir).absolute() / "cli-auto-update.json" if settings.local_state_dir else None


def _read() -> dict[str, Any]:
    """Read the state file.

    Returns:
        ``{enabled, clis}``, with the default for a part that is missing or not valid.
    """
    path = _state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    enabled, clis = state.get("enabled"), state.get("clis")
    return {
        "enabled": enabled if isinstance(enabled, bool) else ENABLED_BY_DEFAULT,
        "clis": {key: value for key, value in clis.items() if _is_record(value)} if isinstance(clis, dict) else {},
    }


def _is_record(value: Any) -> bool:
    """Tell whether a value of the file is the record of one CLI.

    Args:
        value: The value.

    Returns:
        Whether it has a version, a time and a number of tries.
    """
    return (
        isinstance(value, dict)
        and isinstance(value.get("version"), str)
        and isinstance(value.get("install_at"), int | float)
        and isinstance(value.get("tries"), int)
    )


def _write(part: str, value: Any) -> None:
    """Change one part of the state file.

    Args:
        part: ``enabled`` or ``clis``.
        value: Its new value.

    Raises:
        OSError: When the app has no state folder, or the file cannot be written.
    """
    path = _state_path()
    if path is None:
        raise OSError("the app has no state folder")
    with _lock:
        state = _read()
        if part == "clis" and state["clis"] == value:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps({**state, part: value}), encoding="utf-8")
        new.replace(path)


def enabled() -> bool:
    """Tell whether the CLIs update by themselves.

    Returns:
        The user's choice, or :data:`ENABLED_BY_DEFAULT`.
    """
    return _read()["enabled"]


def set_enabled(on: bool) -> None:
    """Store the user's choice.

    Args:
        on: Whether the CLIs update by themselves.

    Raises:
        OSError: When the choice cannot be stored.
    """
    _write("enabled", on)


async def _install(provider_id: str) -> bool:
    """Update one CLI and wait for the end.

    Args:
        provider_id: The provider.

    Returns:
        Whether a try took place; ``False`` when the CLI works in a chat.
    """
    progress = await cli_update.start_update(provider_id)
    if progress["status"] == "busy":
        return False
    while progress["status"] == "running":
        await asyncio.sleep(_POLL_SECONDS)
        progress = cli_update.read_update(provider_id)
    logger.info("The automatic update of %s ended with %s", provider_id, progress["status"])
    return True


async def run_pass() -> None:
    """Look once at every CLI, and update those whose newest version waited long enough."""
    if not await asyncio.to_thread(enabled):
        return
    records = (await asyncio.to_thread(_read))["clis"]
    for entry in await cli_update.read_updates():
        provider_id, latest = entry["id"], entry["latest"]
        if entry["status"] != "available" or not entry["automatic"]:
            continue
        record = records.get(provider_id)
        if record is None or record["version"] != latest:
            records[provider_id] = {"version": latest, "install_at": time.time() + _WAIT_SECONDS, "tries": 0}
            continue
        if record["tries"] >= _TRIES or time.time() < record["install_at"]:
            continue
        # An update can take minutes, so the user can turn the setting off between two CLIs.
        if not await asyncio.to_thread(enabled):
            break
        if await _install(provider_id):
            records[provider_id] = {
                "version": latest,
                "install_at": time.time() + _WAIT_SECONDS,
                "tries": record["tries"] + 1,
            }
            # Stored at once: the app can close before the next CLI is done.
            await asyncio.to_thread(_write, "clis", records)
    await asyncio.to_thread(_write, "clis", records)


class CliAutoUpdater:
    """The background task of the Mac app that reads the CLI versions and runs the passes."""

    def __init__(self) -> None:
        """Make the updater. It does nothing before :meth:`start`."""
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the task on the running event loop."""
        self._task = asyncio.create_task(self._run())
        self._task.add_done_callback(log_failure)

    def stop(self) -> None:
        """Stop the task. :func:`.cli_update.stop_updates` ends an update that runs."""
        if self._task is not None:
            self._task.cancel()

    async def _run(self) -> None:
        """Read the versions soon after the start, then run a pass every half hour."""
        await asyncio.sleep(_VERSIONS_SECONDS)
        await asyncio.to_thread(cli_update.read_versions)
        await asyncio.sleep(_FIRST_PASS_SECONDS - _VERSIONS_SECONDS)
        while True:
            try:
                await run_pass()
            except Exception:
                logger.warning("An automatic update pass of the CLIs failed", exc_info=True)
            await asyncio.sleep(_PASS_SECONDS)
