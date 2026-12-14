"""Start a local CLI's own sign-in or sign-out from the Skynet app.

``claude auth login`` and ``codex login`` open the browser and print the
sign-in URL. The CLI stores its own sign-in when the user finishes it, so
Skynet never sees a token. The module returns the printed URL, so the app
can show it when the browser does not open, and it drops the cached quotas
when the CLI exits, so the next read shows the new sign-in.

On the host, the module signs agy in through its ACP server (``agy acp``),
which also works on agy versions before 1.5.28 that have no ``agy login``
command, and needs no real terminal. ``authenticate`` asks for the Google
sign-in, which agy opens in the browser. The answer to ``authenticate`` ends
that sign-in.

On the host, sign-out runs ``claude auth logout``, ``codex logout``, or the
ACP ``logout`` method of ``agy acp`` (agy advertises it as
``agentCapabilities.auth.logout``).

When the Mac app runs its boxes as Apple container VMs and the CLI is
installed in its own login folder ("helper VM mode"), ``cli_login_folders``
does the work instead, and never touches the host CLI's login (SKY-1215).
Sign-in runs ``claude setup-token``, ``codex login --device-auth`` or ``agy
login --no-browser`` in a helper VM on that folder. Nothing opens a browser on
the host: the app opens the returned URL. Sign-out runs no command for Claude
Code: the host deletes its token files, and the token stays valid at Anthropic
until the user revokes it there. Codex and Antigravity sign out in a helper VM.
In each case a check after the sign-out decides the result.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any

from ..config import Settings
from . import cli_login_folders
from .cli_catalog import CliProvider
from .cli_probe import cli_binary, cli_env
from .cli_quota import clear_quota_cache

LOGIN_ARGS: dict[CliProvider, list[str]] = {
    "claude": ["auth", "login"],
    "codex": ["login"],
    "antigravity": ["acp"],
}

# JSON-RPC lines that ``agy acp`` reads on stdin: "oauth-personal" is its
# "Log in with Google" method, the one ``agy`` itself offers first.
_AGY_INIT_ID = 1
_AGY_AUTH_ID = 2
_AGY_REQUESTS = (
    {
        "jsonrpc": "2.0",
        "id": _AGY_INIT_ID,
        "method": "initialize",
        "params": {"protocolVersion": 1, "clientCapabilities": {}},
    },
    {"jsonrpc": "2.0", "id": _AGY_AUTH_ID, "method": "authenticate", "params": {"methodId": "oauth-personal"}},
)

LOGOUT_ARGS: dict[CliProvider, list[str]] = {
    "claude": ["auth", "logout"],
    "codex": ["logout"],
    "antigravity": ["acp"],
}

_AGY_LOGOUT_ID = 3
_AGY_LOGOUT_REQUESTS = (
    _AGY_REQUESTS[0],
    {"jsonrpc": "2.0", "id": _AGY_LOGOUT_ID, "method": "logout", "params": {}},
)
_LOGOUT_SECONDS = 20.0

# A sign-in that nobody finishes stops after this time, so no CLI waits forever.
_LOGIN_SECONDS = 600.0
_URL_WAIT_SECONDS = 15.0
_STOP_GRACE_SECONDS = 5.0
_URL = re.compile(r"https://\S+")

_lock = threading.Lock()
_logins: dict[str, tuple[subprocess.Popen[str], dict[str, Any]]] = {}
# A sign-in that starts while a sign-out runs would undo that sign-out.
_signing_out: set[str] = set()


def _acp_answer(line: str, request_id: int = _AGY_AUTH_ID) -> dict[str, Any] | None:
    """Return the JSON-RPC answer to one request in one ``agy acp`` line.

    Args:
        line: One line of agy's output.
        request_id: The id of the request whose answer to find.

    Returns:
        The answer, or ``None`` when the line is something else.
    """
    try:
        message = json.loads(line)
    except ValueError:
        return None
    if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
        return message
    return None


def _watch(
    process: subprocess.Popen[str], state: dict[str, Any], found: threading.Event, done: threading.Event
) -> None:
    """Read the CLI's output for the sign-in URL, then clear the quota cache when it exits.

    For ``agy acp`` the answer to ``authenticate`` ends the sign-in: the
    module then stops agy, which would otherwise wait for more requests.

    Args:
        process: The running sign-in command.
        state: Gets ``url`` when the CLI prints one. ``signed_in`` becomes
            ``True`` or ``False`` when agy answers ``authenticate`` with a
            result or an error; it stays ``None`` before an answer.
        found: Set when the URL is known, agy answers, or the output ends.
        done: Set after the CLI exits and the quota cache is clear.
    """
    for line in process.stdout or ():
        answer = _acp_answer(line) if state["acp"] else None
        if answer is not None:
            state["signed_in"] = "result" in answer
            found.set()
            _signal_group(process, signal.SIGTERM)
            continue
        # JSON-RPC lines hold links that are not the sign-in page.
        if state["acp"] and line.lstrip().startswith("{"):
            continue
        match = _URL.search(line)
        if match and state["url"] is None:
            state["url"] = match.group(0)
            found.set()
    found.set()
    process.wait()
    if process.stdin is not None:
        with contextlib.suppress(OSError):
            process.stdin.close()
    clear_quota_cache()
    done.set()


def _signal_group(process: subprocess.Popen[str], sig: signal.Signals) -> None:
    """Send ``sig`` to the CLI command's whole process group.

    Args:
        process: The sign-in or sign-out command, which leads its own process group.
        sig: The signal to send.
    """
    # macOS answers EPERM, not ESRCH, for a group whose processes all exited
    # but are not reaped yet.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)


def _stop(process: subprocess.Popen[str], done: threading.Event) -> None:
    """Stop a sign-in that nobody finished or that the CLI refused, with every process it started.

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

    In host mode, the host CLI opens the browser. In helper VM mode, nothing
    opens a browser on the host, and the app must open the returned ``url``.

    Args:
        cli: The CLI to sign in.
        settings: Settings with the ``*_bin`` overrides, the sandbox provider and the state folder.
        url_wait: How long to wait for the CLI to print its URL.

    Returns:
        In host mode, ``{status, url, seconds_left}``. ``status`` is ``started``, or
        ``error`` when the CLI did not start, or exited before it printed
        a sign-in page, whatever its exit code. agy that answers
        ``authenticate`` with a result is ``started`` even when it exited,
        so the app reads the quota again and shows the sign-in. ``url`` is the
        sign-in page, or ``None`` when the CLI printed none. ``seconds_left``
        is the time until Skynet stops this sign-in, or ``None`` on ``error``.
        A second call while the first sign-in runs gets that sign-in's time
        left, so the app never waits past the real stop. A sign-in that agy
        refused does not run: the next call starts a new one. In helper VM
        mode, the answer of ``cli_login_folders.start_login``, which also has ``user_code``.
    """
    if cli_login_folders.uses_login_folder(cli, settings):
        return cli_login_folders.start_login(cli, settings, url_wait=url_wait)
    if cli not in LOGIN_ARGS:
        return {"status": "error", "url": None, "seconds_left": None}
    with _lock:
        if cli in _signing_out:
            return {"status": "error", "url": None, "seconds_left": None}
        running = _logins.get(cli)
        # A sign-in that agy refused is over, even while agy still exits.
        if running is not None and running[0].poll() is None and running[1]["signed_in"] is not False:
            return _started(running[1])
        acp = cli == "antigravity"
        try:
            process = subprocess.Popen(
                [cli_binary(cli, settings), *LOGIN_ARGS[cli]],
                stdin=subprocess.PIPE if acp else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=tempfile.gettempdir(),
                env=cli_env(),
                start_new_session=True,
            )
        except OSError:
            return {"status": "error", "url": None, "seconds_left": None}
        if acp and process.stdin is not None:
            try:
                process.stdin.write("".join(json.dumps(request) + "\n" for request in _AGY_REQUESTS))
                process.stdin.flush()
            except OSError:
                # agy exited at once; ``_watch`` sees the closed output.
                pass
        state: dict[str, Any] = {
            "url": None,
            "ends": time.monotonic() + _LOGIN_SECONDS,
            "acp": acp,
            "signed_in": None,
        }
        _logins[cli] = (process, state)
    found = threading.Event()
    done = threading.Event()
    threading.Thread(target=_watch, args=(process, state, found, done), daemon=True, name=f"{cli}-login").start()
    timer = threading.Timer(_LOGIN_SECONDS, _stop, args=(process, done))
    timer.daemon = True
    timer.start()
    found.wait(url_wait)
    # The watch thread writes the answer; a plain subscript reads as the
    # literal ``None`` set above to the type checker.
    signed_in = state.get("signed_in")
    if signed_in:
        return _started(state)
    # agy refused the sign-in. It can take longer than the wait below to exit
    # on SIGTERM, so its exit cannot decide the answer. Stop it in the
    # background, so a refused agy does not run until the sign-in timer ends.
    if signed_in is False:
        with _lock:
            if cli in _logins and _logins[cli][0] is process:
                del _logins[cli]
        timer.cancel()
        threading.Thread(target=_stop, args=(process, done), daemon=True, name=f"{cli}-login-stop").start()
        return {"status": "error", "url": None, "seconds_left": None}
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


def _agy_logout(process: subprocess.Popen[str]) -> tuple[bool, threading.Thread | None]:
    """Send the ACP ``logout`` to ``agy acp`` and wait for its answer.

    Args:
        process: The running ``agy acp``, with stdin and stdout pipes.

    Returns:
        ``True`` when agy answers ``logout`` with a result in time, and the thread
        that reads agy's output (``None`` when none started).
    """
    answer: dict[str, Any] = {}

    def read() -> None:
        """Keep the first answer to ``logout`` from agy's output."""
        for line in process.stdout or ():
            found = _acp_answer(line, _AGY_LOGOUT_ID)
            if found is not None:
                answer.update(found)
                return

    if process.stdin is None:
        return False, None
    reader = threading.Thread(target=read, daemon=True, name="antigravity-logout")
    reader.start()
    try:
        process.stdin.write("".join(json.dumps(request) + "\n" for request in _AGY_LOGOUT_REQUESTS))
        process.stdin.flush()
    except OSError:
        return False, reader
    reader.join(_LOGOUT_SECONDS)
    return "result" in answer, reader


def sign_out_cli(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Sign the CLI out, and stop a sign-in of that CLI that still runs.

    Args:
        cli: The CLI to sign out.
        settings: Settings with the ``*_bin`` overrides, the sandbox provider and the state folder.

    Returns:
        ``{status}``: ``signed_out`` or ``error``. In host mode, ``signed_out``
        when the CLI's sign-out command confirms it. In helper VM mode, the
        answer of ``cli_login_folders.sign_out``: for Claude Code, ``signed_out``
        when the token file is gone; for Codex and Antigravity, when a status
        check in a separate helper VM finds no login.
    """
    if cli_login_folders.uses_login_folder(cli, settings):
        return cli_login_folders.sign_out(cli, settings)
    if cli not in LOGOUT_ARGS:
        return {"status": "error"}
    with _lock:
        if cli in _signing_out:
            return {"status": "error"}
        _signing_out.add(cli)
        running = _logins.pop(cli, None)
    try:
        return _sign_out(cli, settings, running)
    finally:
        with _lock:
            _signing_out.discard(cli)


def _sign_out(
    cli: CliProvider,
    settings: Settings,
    running: tuple[subprocess.Popen[str], dict[str, Any]] | None,
) -> dict[str, str]:
    """Stop the old sign-in to its end, then run the CLI's sign-out command.

    Args:
        cli: The CLI to sign out.
        settings: Settings with the ``*_bin`` overrides.
        running: The sign-in of this CLI that ``sign_out_cli`` took over, if any.

    Returns:
        ``{status}``: ``signed_out`` when the CLI confirms it, else ``error``.
    """
    if running is not None and running[0].poll() is None:
        # A sign-in still alive after the logout could save new credentials.
        _signal_group(running[0], signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            running[0].wait(timeout=_STOP_GRACE_SECONDS)
        if running[0].poll() is None:
            _signal_group(running[0], signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                running[0].wait(timeout=_STOP_GRACE_SECONDS)
    acp = cli == "antigravity"
    try:
        process = subprocess.Popen(
            [cli_binary(cli, settings), *LOGOUT_ARGS[cli]],
            stdin=subprocess.PIPE if acp else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if acp else subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=tempfile.gettempdir(),
            env=cli_env(),
            start_new_session=True,
        )
    except OSError:
        return {"status": "error"}
    reader: threading.Thread | None = None
    try:
        if acp:
            ok, reader = _agy_logout(process)
        else:
            process.communicate(timeout=_LOGOUT_SECONDS)
            ok = process.returncode == 0
    except subprocess.TimeoutExpired:
        ok = False
    finally:
        _signal_group(process, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_STOP_GRACE_SECONDS)
        if process.poll() is None:
            _signal_group(process, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=_STOP_GRACE_SECONDS)
        if reader is not None:
            reader.join(_STOP_GRACE_SECONDS)
        # The agy path skips communicate(), which is what closes the pipes for the others.
        # A reader that still runs keeps stdout: closing it under a read can raise in the
        # thread or block here, and the daemon thread ends when the pipe does.
        alive = reader is not None and reader.is_alive()
        for pipe in (process.stdin, None if alive else process.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
        clear_quota_cache()
    return {"status": "signed_out" if ok else "error"}
