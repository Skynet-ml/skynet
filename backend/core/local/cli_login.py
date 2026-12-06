"""Start a local CLI's own sign-in from the Skynet app.

``claude auth login`` and ``codex login`` open the browser and print the
sign-in URL. The CLI stores its own sign-in when the user finishes it, so
Skynet never sees a token. The module returns the printed URL, so the app
can show it when the browser does not open, and it drops the cached quotas
when the CLI exits, so the next read shows the new sign-in.

``agy`` has no sign-in command, and its sign-in screen needs a real terminal,
so the app tells the user to run ``agy`` in a terminal instead.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any

from ..config import Settings
from .cli_catalog import CliProvider
from .cli_probe import cli_binary, cli_env
from .cli_quota import clear_quota_cache

LOGIN_ARGS: dict[CliProvider, list[str]] = {"claude": ["auth", "login"], "codex": ["login"]}

# A sign-in that nobody finishes stops after this time, so no CLI waits forever.
_LOGIN_SECONDS = 600.0
_URL_WAIT_SECONDS = 15.0
_STOP_GRACE_SECONDS = 5.0
_URL = re.compile(r"https://\S+")

_lock = threading.Lock()
_logins: dict[str, tuple[subprocess.Popen[str], dict[str, Any]]] = {}


def _watch(
    process: subprocess.Popen[str], state: dict[str, Any], found: threading.Event, done: threading.Event
) -> None:
    """Read the CLI's output for the sign-in URL, then clear the quota cache when it exits.

    Args:
        process: The running sign-in command.
        state: Gets ``url`` when the CLI prints one.
        found: Set when the URL is known or the output ends.
        done: Set after the CLI exits and the quota cache is clear.
    """
    for line in process.stdout or ():
        match = _URL.search(line)
        if match and state["url"] is None:
            state["url"] = match.group(0)
            found.set()
    found.set()
    process.wait()
    clear_quota_cache()
    done.set()


def _signal_group(process: subprocess.Popen[str], sig: signal.Signals) -> None:
    """Send ``sig`` to the sign-in's whole process group.

    Args:
        process: The sign-in command, which leads its own process group.
        sig: The signal to send.
    """
    # macOS answers EPERM, not ESRCH, for a group whose processes all exited
    # but are not reaped yet.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)


def _stop(process: subprocess.Popen[str], done: threading.Event) -> None:
    """Stop a sign-in that nobody finished, with every process it started.

    The npm ``codex`` wrapper starts the real binary as a child that shares
    its output pipe. A signal to the wrapper only leaves that child alive, and
    the pipe never closes, so the whole group gets the signal.

    Args:
        process: The sign-in command.
        done: Set when every process closed the output and the cache is clear.
    """
    if done.is_set():
        return
    _signal_group(process, signal.SIGTERM)
    if not done.wait(_STOP_GRACE_SECONDS):
        _signal_group(process, signal.SIGKILL)


def _started(state: dict[str, Any]) -> dict[str, Any]:
    """Return the answer for a sign-in that runs.

    Args:
        state: The sign-in's ``url`` and ``ends`` (monotonic stop time).

    Returns:
        ``{status, url, seconds_left}`` with ``status`` ``started``.
    """
    return {"status": "started", "url": state["url"], "seconds_left": max(0.0, state["ends"] - time.monotonic())}


def start_cli_login(cli: CliProvider, settings: Settings, *, url_wait: float = _URL_WAIT_SECONDS) -> dict[str, Any]:
    """Start the CLI's sign-in, or return the one that already runs.

    Args:
        cli: The CLI to sign in.
        settings: Settings with the ``*_bin`` overrides.
        url_wait: How long to wait for the CLI to print its URL.

    Returns:
        ``{status, url, seconds_left}``. ``status`` is ``started``, or
        ``error`` when the CLI did not start, or exited before it printed
        a sign-in page, whatever its exit code. ``url`` is the
        sign-in page, or ``None`` when the CLI printed none. ``seconds_left``
        is the time until Skynet stops this sign-in, or ``None`` on ``error``.
        A second call while the first sign-in runs gets that sign-in's time
        left, so the app never waits past the real stop.
    """
    if cli not in LOGIN_ARGS:
        return {"status": "error", "url": None, "seconds_left": None}
    with _lock:
        running = _logins.get(cli)
        if running is not None and running[0].poll() is None:
            return _started(running[1])
        try:
            process = subprocess.Popen(
                [cli_binary(cli, settings), *LOGIN_ARGS[cli]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=tempfile.gettempdir(),
                env=cli_env(),
                start_new_session=True,
            )
        except OSError:
            return {"status": "error", "url": None, "seconds_left": None}
        state: dict[str, Any] = {"url": None, "ends": time.monotonic() + _LOGIN_SECONDS}
        _logins[cli] = (process, state)
    found = threading.Event()
    done = threading.Event()
    threading.Thread(target=_watch, args=(process, state, found, done), daemon=True, name=f"{cli}-login").start()
    timer = threading.Timer(_LOGIN_SECONDS, _stop, args=(process, done))
    timer.daemon = True
    timer.start()
    found.wait(url_wait)
    if state["url"] is None:
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        else:
            # Exit 0 can mean "already signed in"; ``_watch`` clears the quota
            # cache either way, so the next read shows the real state.
            return {"status": "error", "url": None, "seconds_left": None}
    return _started(state)
