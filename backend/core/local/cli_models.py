"""Read the models that each CLI subscription offers, for the proposer's model picker (SKY-1190).

The CLI lists its own models in a helper VM on its master login
(:func:`.cli_login_folders.read_with_login`), so no CLI runs on the host
(SKY-1219) and Skynet calls no vendor endpoint itself. Codex lists them with
``codex debug models`` and Antigravity with ``agy models``. Claude Code names
its models in its answer to the ``initialize`` message of its stream protocol,
which starts no model call. A read that fails gives the ``CLI_LABELS`` table.
"""

from __future__ import annotations

import shlex
import threading
import time
from collections.abc import Callable
from typing import Any, get_args

from ..config import Settings
from .cli_catalog import (
    CLAUDE_INITIALIZE,
    CLAUDE_LIST_ARGS,
    CliProvider,
    claude_list_pairs,
    parse_agy_models,
    parse_codex_models,
    static_cli_models,
)
from .cli_login_folders import LoginFolderError, login_change_listeners, read_with_login

# A fresh folder, so the CLI reads no project settings file.
_IN_TEMP_DIR = 'cd "$(mktemp -d)" && '
# agy fetches its list from Google, so it can take longer than a local read.
_TIMEOUT_SECONDS = 20.0
# Claude Code can need 10 s or more only to start on a busy Mac.
_CLAUDE_TIMEOUT_SECONDS = 45.0
# Each read boots a helper VM, and a CLI's models change only with a CLI update.
_CACHE_SECONDS = 30 * 60.0
# A failed read keeps the static list only this long, so the CLI's own list comes back soon.
_FALLBACK_CACHE_SECONDS = 2 * 60.0

# Claude Code can stop at the end of its input before it answers, so the input stays open until the answer is there.
_CLAUDE_COMMAND = (
    f"{_IN_TEMP_DIR}mkfifo in && {{ claude {shlex.join(CLAUDE_LIST_ARGS)} <in >out 2>/dev/null & }} && pid=$! && "
    f"exec 3>in && printf '%s\\n' {shlex.quote(CLAUDE_INITIALIZE)} >&3; "
    "n=0; while [ $n -lt 80 ] && kill -0 $pid 2>/dev/null && ! grep -q '\"control_response\".*}$' out; "
    "do sleep 0.5; n=$((n+1)); done; kill $pid 2>/dev/null; cat out"
)

# The command, the parser and the time limit of each CLI's read.
_READERS: dict[str, tuple[str, Callable[[str], list[tuple[str, str]]], float]] = {
    "codex": (f"{_IN_TEMP_DIR}codex debug models", parse_codex_models, _TIMEOUT_SECONDS),
    "claude": (_CLAUDE_COMMAND, claude_list_pairs, _CLAUDE_TIMEOUT_SECONDS),
    "antigravity": (f"{_IN_TEMP_DIR}agy models </dev/null", parse_agy_models, _TIMEOUT_SECONDS),
}

# Held while one CLI's read runs, so a second request for that CLI waits and takes the cached list
# instead of booting another VM. The login listener never takes it: the bridge loop runs the listener
# while a read waits on that loop, so a shared lock deadlocks both.
_read_locks: dict[str, threading.Lock] = {cli: threading.Lock() for cli in get_args(CliProvider)}
# Guards only _cache and _cache_generation, and is never held during a read.
_cache_lock = threading.Lock()
# The monotonic expiry time and the list of each CLI.
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
# Goes up on each login change, so a read that started before the change does not cache its list.
_cache_generation = 0


def _document(source: str, models: list[tuple[str, str]]) -> dict[str, Any]:
    """Build the model list document.

    Args:
        source: ``cli`` when the CLI listed the models, else ``static``.
        models: ``(--model argument, label)`` pairs.

    Returns:
        ``{source, models: [{id, label}]}``.
    """
    return {"source": source, "models": [{"id": arg, "label": label} for arg, label in models]}


def _read(cli: CliProvider, settings: Settings) -> dict[str, Any]:
    """Read the CLI's model list in the helper VM, or give the static list.

    Args:
        cli: The CLI.
        settings: Settings with the image and state folder.

    Returns:
        The model list document.
    """
    reader = _READERS.get(cli)
    if reader is not None:
        command, parse, seconds = reader
        try:
            result = read_with_login(cli, settings, command, seconds=seconds)
        except LoginFolderError:
            result = None
        # The output can hold account details, so it is parsed and never logged.
        listed = parse(result.stdout) if result is not None and result.ok else []
        if listed:
            return _document("cli", listed)
    return _document("static", static_cli_models(cli))


def read_cli_models(cli: CliProvider, settings: Settings) -> dict[str, Any]:
    """Return the CLI's model list, from the cache or from one read.

    Args:
        cli: The CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{source, models: [{id, label}]}``: ``id`` is the CLI's own
        ``--model`` argument, and the models are in the CLI's picker order.
    """
    with _read_locks[cli]:
        with _cache_lock:
            cached = _cache.get(cli)
            generation = _cache_generation
        if cached is not None and time.monotonic() < cached[0]:
            return cached[1]
        listed = _read(cli, settings)
        failed = listed["source"] == "static" and cli in _READERS
        with _cache_lock:
            if generation == _cache_generation:
                _cache[cli] = (time.monotonic() + (_FALLBACK_CACHE_SECONDS if failed else _CACHE_SECONDS), listed)
        return listed


def clear_model_cache() -> None:
    """Forget every cached model list, so the next request reads it again."""
    global _cache_generation
    with _cache_lock:
        _cache.clear()
        _cache_generation += 1


login_change_listeners.append(clear_model_cache)
