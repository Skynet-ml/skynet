"""Start a local CLI's own sign-in from the Skynet app.

``claude auth login`` and ``codex login`` open the browser and print the
sign-in URL. The CLI stores its own sign-in when the user finishes it, so
Skynet never sees a token. The module returns the printed URL, so the app
can show it when the browser does not open, and it drops the cached quotas
when the CLI exits, so the next read shows the new sign-in.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import threading
from typing import Any

from ..config import Settings
from .cli_catalog import CliProvider
from .cli_probe import cli_binary, cli_env
from .cli_quota import clear_quota_cache

LOGIN_ARGS: dict[CliProvider, list[str]] = {"claude": ["auth", "login"], "codex": ["login"]}

# A sign-in that nobody finishes stops after this time, so no CLI waits forever.
_LOGIN_SECONDS = 600.0
_URL_WAIT_SECONDS = 15.0
_URL = re.compile(r"https://\S+")

_lock = threading.Lock()
_logins: dict[str, tuple[subprocess.Popen[str], dict[str, Any]]] = {}


def _watch(process: subprocess.Popen[str], state: dict[str, Any], found: threading.Event) -> None:
    """Read the CLI's output for the sign-in URL, then clear the quota cache when it exits.

    Args:
        process: The running sign-in command.
        state: Gets ``url`` when the CLI prints one.
        found: Set when the URL is known or the output ends.
    """
    for line in process.stdout or ():
        match = _URL.search(line)
        if match and state["url"] is None:
            state["url"] = match.group(0)
            found.set()
    found.set()
    process.wait()
    clear_quota_cache()


def start_cli_login(cli: CliProvider, settings: Settings, *, url_wait: float = _URL_WAIT_SECONDS) -> dict[str, Any]:
    """Start the CLI's sign-in, or return the one that already runs.

    Args:
        cli: The CLI to sign in.
        settings: Settings with the ``*_bin`` overrides.
        url_wait: How long to wait for the CLI to print its URL.

    Returns:
        ``{status, url}``. ``status`` is ``started``, or ``error`` when the
        CLI did not start or exited at once. ``url`` is the sign-in page, or
        ``None`` when the CLI printed none.
    """
    with _lock:
        running = _logins.get(cli)
        if running is not None and running[0].poll() is None:
            return {"status": "started", "url": running[1]["url"]}
        try:
            process = subprocess.Popen(
                [cli_binary(cli, settings), *LOGIN_ARGS[cli]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=tempfile.gettempdir(),
                env=cli_env(),
            )
        except OSError:
            return {"status": "error", "url": None}
        state: dict[str, Any] = {"url": None}
        _logins[cli] = (process, state)
    found = threading.Event()
    threading.Thread(target=_watch, args=(process, state, found), daemon=True, name=f"{cli}-login").start()
    timer = threading.Timer(_LOGIN_SECONDS, process.kill)
    timer.daemon = True
    timer.start()
    found.wait(url_wait)
    if state["url"] is None:
        try:
            code = process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            code = None
        if code not in (None, 0):
            return {"status": "error", "url": None}
    return {"status": "started", "url": state["url"]}
