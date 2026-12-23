"""Read how much of each local CLI subscription window is used.

Claude Code and Codex both report a used percent for their 5-hour and weekly
windows, and Antigravity for each of its model groups. This is the whole account's use, not only Skynet's.

Every read runs the CLI from its login folder in a helper VM (see
:func:`.cli_login_folders.read_with_login`). No CLI runs on the host (SKY-1219).

- Claude: a one-word Haiku call reports the used percent of each window in
  its ``rate_limit_event`` (see :func:`parse_claude_usage`), because the
  setup-token's ``/usage`` has no plan numbers. The VM gets the setup-token
  only as an environment variable; Skynet never logs it and never calls an
  Anthropic endpoint itself (SKY-1209). Claude has no limit reset here.
- Codex: a short ``codex app-server`` session answers ``account/rateLimits/read``.
  :func:`use_codex_reset` uses one of the account's limit resets with
  ``account/rateLimitResetCredit/consume``, only when the user asks for it.
- Antigravity: ``agy usage`` prints one tab-separated row for each model
  group and window: group, window label, percent remaining, reset time. The
  first group gives the windows; each other group shows as a model limit
  with its tightest window, like Codex's per-model limits.

Only the Claude read starts a model turn, the smallest one. Each answer
also names the signed-in account (email and plan) when the CLI gives it, so
the user sees which subscription the bars belong to.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, wait
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..config import Settings
from .cli_login_folders import (
    LoginFolderError,
    login_change_listeners,
    read_login_file,
    read_with_login,
    uses_login_folder,
)
from .cli_probe import CLI_IDS, antigravity_signed_out
from .codex_cli import codex_env, find_codex

_CLAUDE_USAGE_LINE = re.compile(
    r"Current (session|week)(?:\s*\(([^)]*)\))?\s*:\s*(\d+(?:\.\d+)?)\s*%\s*used(.*)", re.IGNORECASE
)
_CLAUDE_RESET = re.compile(
    r"(?:([A-Za-z]{3,9})\s+(\d{1,2})(?:,\s*(\d{4}))?(?:,?\s*at)?\s+)?"
    r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)(?:\s*\(([^)]+)\))?",
    re.IGNORECASE,
)
_CLAUDE_SIGNED_OUT = re.compile(r"not logged in|please run /login|invalid api key|log in to|/login\b", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CODEX_WINDOWS = {300: "5h", 10080: "7d"}
_ANTIGRAVITY_WINDOWS = {"Five Hour Limit Remaining": "5h", "Weekly Limit Remaining": "7d"}
_ANTIGRAVITY_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
# agy prints the Unix epoch when a window has no reset time, for example an unused window.
_ANTIGRAVITY_NO_RESET = "1970-01-01T00:00:00Z"
# agy has no command that prints the account; only its log names it, so the
# read keeps that one line of this run's own log.
_ANTIGRAVITY_READ = (
    'd=$(mktemp -d) && cd "$d" && { agy --log-file "$d/agy.log" usage </dev/null; rc=$?; '
    "grep -ahoE 'authenticated successfully as [^ ]+' \"$d/agy.log\"; (exit $rc); }"
)
_ANTIGRAVITY_ACCOUNT = re.compile(r"^authenticated successfully as (\S+@\S+)$", re.MULTILINE)
_TIMEOUT_SECONDS = 10.0
# Claude Code 2.1 can take about 10 s of CPU to start on a busy Mac.
_CLAUDE_USAGE_TIMEOUT_SECONDS = 75.0
_CLAUDE_FLAGS = "--no-session-persistence --setting-sources project --strict-mcp-config"
# The read always signs in with the setup-token, which cannot read the
# account's plan, so ``/usage`` prints only this session's cost. Claude Code
# still reports the plan windows in the ``rate_limit_event`` of a model call,
# so the read makes only the smallest possible call. A ``/usage`` run first
# only added one more Claude Code start to every read.
_CLAUDE_READ = (
    f"claude -p ok --model haiku --output-format stream-json --verbose {_CLAUDE_FLAGS}"
    ' --tools "" --system-prompt "Reply ok" </dev/null 2>&1'
)
_CLAUDE_WINDOWS = {"five_hour": "5h", "seven_day": "7d"}
# Each read boots a helper VM, so the polled usage tab must not boot one
# every 30 s. A weekly bar moves slowly.
_CACHE_SECONDS = 180.0
# A fresh folder, so ``--setting-sources project`` loads no settings file.
_IN_TEMP_DIR = 'cd "$(mktemp -d)" && '
# An ``unavailable`` read shows the last good quota only this long after
# that good read, so a Mac that was offline overnight does not show old
# numbers as current.
_GOOD_QUOTA_SECONDS = 15 * 60.0

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
# The last ``ok`` read of each CLI, with the monotonic time of that read.
_last_good: dict[str, tuple[float, dict[str, Any]]] = {}
# Grows on each clear, so a read that started before a clear does not store
# its old answer after it.
_cache_generation = 0
# Held while a CLI's read runs, so a second request waits for that read and
# takes its cached answer instead of starting another CLI process.
_read_locks: dict[str, threading.Lock] = {cli: threading.Lock() for cli in CLI_IDS}
# How long a usage request waits for the reads. A cached quota answers in
# well under this; a helper VM read takes seconds and goes on in the background.
_WAIT_SECONDS = 0.2
# The running or last background read of each CLI, so a poll during a read does not queue another.
_reads: dict[str, Future[dict[str, Any]]] = {}


def _quota(
    status: str,
    windows: list[dict[str, Any]] | None = None,
    account: dict[str, str | None] | None = None,
    *,
    models: list[dict[str, Any]] | None = None,
    credits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one CLI's quota document. Every CLI fills the same shape.

    Args:
        status: ``ok``, ``reconnect`` (run the CLI to refresh its sign-in),
            ``unavailable`` (the CLI did not answer) or ``unknown`` (the CLI
            answered in a format this module cannot read).
        windows: ``{window, used_percent, resets_at}`` for each known window.
        account: ``{email, plan}`` of the signed-in account, or ``None``.
        models: ``{name, used_percent, resets_at}`` for each limit that covers
            only some models.
        credits: Codex's credit balance and limit resets (see :func:`_credits`), or ``None``.

    Returns:
        ``{status, windows, account, models, credits}``.
    """
    return {
        "status": status,
        "windows": windows or [],
        "account": account,
        "models": models or [],
        "credits": credits,
    }


def _number(value: Any) -> float | None:
    """Read a JSON number or a numeric string, or give ``None``.

    Args:
        value: The JSON value.

    Returns:
        The number, or ``None``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _credits(*, balance: Any, resets_available: Any, resets_expire_at: str | None) -> dict[str, Any] | None:
    """Build a Codex credits entry, or ``None`` when no field has a value.

    Args:
        balance: The credits left, which Codex uses after a plan limit.
        resets_available: How many limit resets the account has.
        resets_expire_at: The ISO UTC time the first of them expires.

    Returns:
        ``{balance, resets_available, resets_expire_at}`` or ``None``.
    """
    count = resets_available if isinstance(resets_available, int) and not isinstance(resets_available, bool) else None
    entry = {"balance": _number(balance), "resets_available": count, "resets_expire_at": resets_expire_at}
    return entry if any(value is not None for value in entry.values()) else None


def _iso(seconds: Any) -> str | None:
    """Turn epoch seconds into an ISO UTC time.

    Args:
        seconds: The epoch seconds.

    Returns:
        The ISO time, or ``None`` when it is not a number.
    """
    if not isinstance(seconds, int | float) or isinstance(seconds, bool):
        return None
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _account(email: Any, plan: Any) -> dict[str, str | None] | None:
    """Build an account entry, or ``None`` when there is no email.

    Args:
        email: The account email.
        plan: The plan name, for example ``Max`` or ``pro``.

    Returns:
        ``{email, plan}`` or ``None``.
    """
    if not isinstance(email, str) or not email:
        return None
    return {"email": email, "plan": plan if isinstance(plan, str) and plan else None}


def _parse_claude_account(text: str | None) -> dict[str, str | None] | None:
    """Read the account from the text of a Claude Code config file.

    Args:
        text: The text of a ``.claude.json``, or ``None``.

    Returns:
        ``{email, plan}``, or ``None`` when the text has no account.
    """
    try:
        account = json.loads(text).get("oauthAccount") if text else None
    except (ValueError, AttributeError):
        return None
    if not isinstance(account, dict):
        return None
    return _account(account.get("emailAddress"), account.get("planDisplayName"))


def claude_account(settings: Settings) -> dict[str, str | None] | None:
    """Read the account that Claude Code is signed in as.

    The setup-token cannot read the profile, so its login folder names no
    account. The Mac's own config file names the Mac's sign-in, which can be
    another account than the one signed in to Skynet, so it is read only when
    Skynet has no Claude Code sign-in of its own.

    Args:
        settings: Settings with the state folder.

    Returns:
        ``{email, plan}``, or ``None`` when no config file names the account.
    """
    account = _parse_claude_account(read_login_file("claude", settings, ".claude.json"))
    if account is not None or not settings.local_mode or uses_login_folder("claude", settings):
        return account
    try:
        # Claude Code keeps the file in CLAUDE_CONFIG_DIR when the user set it.
        folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
        return _parse_claude_account((folder / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _window(window: str, used: Any, resets_at: str | None) -> dict[str, Any] | None:
    """Build one window entry, or ``None`` when the percent is not a number.

    Args:
        window: ``5h`` or ``7d``.
        used: The used percent, 0 to 100.
        resets_at: The ISO UTC reset time, or ``None``.

    Returns:
        ``{window, used_percent, resets_at}`` or ``None``.
    """
    if not isinstance(used, int | float) or isinstance(used, bool):
        return None
    return {"window": window, "used_percent": max(0.0, min(100.0, float(used))), "resets_at": resets_at}


def _claude_reset_at(text: str, now: datetime) -> str | None:
    """Read a ``/usage`` reset time, such as ``Dec 17 at 10am (America/New_York)``.

    Args:
        text: The text after ``resets``.
        now: The current time, for a reset with no date or no year.

    Returns:
        The ISO UTC reset time, or ``None`` when the text has another shape.
    """
    match = _CLAUDE_RESET.fullmatch(text.strip())
    if match is None:
        return None
    month, day, year, hour, minute, meridiem, zone = match.groups()
    try:
        tz = ZoneInfo(zone) if zone else now.astimezone().tzinfo
        local_now = now.astimezone(tz)
        clock_hour = int(hour) % 12 + (12 if meridiem.lower() == "pm" else 0)
        clock_minute = int(minute or 0)
        if month is None:
            reset = local_now.replace(hour=clock_hour, minute=clock_minute, second=0, microsecond=0)
            if reset <= local_now:
                reset += timedelta(days=1)
        else:
            number = datetime.strptime(month[:3].title(), "%b").month
            reset = local_now.replace(
                year=int(year or local_now.year),
                month=number,
                day=int(day),
                hour=clock_hour,
                minute=clock_minute,
                second=0,
                microsecond=0,
            )
            # ``/usage`` prints no year; a date well in the past is next year's.
            if year is None and reset < local_now - timedelta(days=1):
                reset = reset.replace(year=reset.year + 1)
        return reset.astimezone(UTC).isoformat()
    except (ValueError, KeyError, OverflowError):
        # KeyError covers ZoneInfoNotFoundError for a zone name this machine
        # does not know. OverflowError covers a year at the datetime limits.
        return None


def _parse_claude_rate_limits(text: str) -> dict[str, Any] | None:
    """Read the plan windows from the ``rate_limit_event`` of a ``stream-json`` run.

    Args:
        text: Claude Code's output.

    Returns:
        ``{status, windows, models}``, or ``None`` when no event names a window.
    """
    found: dict[str, Any] = {}
    for line in text.splitlines():
        if not line.startswith("{") or "rate_limit_event" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
        unified = info.get("unifiedWindows") if isinstance(info, dict) else None
        if isinstance(unified, dict):
            found.update(unified)
    windows: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    for key, value in found.items():
        used = _number(value.get("utilization")) if isinstance(value, dict) else None
        if used is None:
            continue
        percent = max(0.0, min(100.0, round(used * 100, 1)))
        resets_at = _iso(value.get("resetsAt"))
        if key in _CLAUDE_WINDOWS:
            entry = _window(_CLAUDE_WINDOWS[key], percent, resets_at)
            if entry is not None:
                windows.append(entry)
        elif key.startswith("seven_day_"):
            name = key.removeprefix("seven_day_").replace("_", " ").title()
            models.append({"name": name, "used_percent": percent, "resets_at": resets_at})
    if not windows and not models:
        return None
    windows.sort(key=lambda item: item["window"] != "5h")
    return {"status": "ok", "windows": windows, "models": models}


def parse_claude_usage(text: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Read the used percent of each window from ``claude -p /usage`` output.

    Claude Code 2.1 prints lines such as
    ``Current week (all models): 73% used · day 4 of 7 · resets Dec 17 at 10am (America/New_York)``.
    ``Current session`` is the 5-hour window and ``Current week (all models)``
    the weekly one. Each other ``Current week (<name>)`` line is a model limit.

    Args:
        text: Claude Code's stdout and stderr.
        now: The current time, for reset times with no year; tests pass it.

    Returns:
        ``{status, windows, models}``. ``status`` is ``ok`` when at least one
        line matched, ``reconnect`` when Claude Code asks for a sign-in, and
        ``unknown`` for any other output. It never raises.
    """
    limits = _parse_claude_rate_limits(text)
    if limits is not None:
        return limits
    current = now or datetime.now(UTC)
    windows: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    for line in _ANSI.sub("", text).splitlines():
        match = _CLAUDE_USAGE_LINE.match(line.strip())
        if match is None:
            continue
        kind, name, used, rest = match.groups()
        parts = re.split(r"resets", rest, maxsplit=1, flags=re.IGNORECASE)
        reset_text = parts[1] if len(parts) > 1 else ""
        resets_at = _claude_reset_at(reset_text, current) if reset_text else None
        session = kind.lower() == "session"
        if session or name is None or name.strip().lower() == "all models":
            entry = _window("5h" if session else "7d", float(used), resets_at)
            if entry is not None:
                windows.append(entry)
        else:
            percent = max(0.0, min(100.0, float(used)))
            models.append({"name": name.strip(), "used_percent": percent, "resets_at": resets_at})
    if windows or models:
        windows.sort(key=lambda item: item["window"] != "5h")
        return {"status": "ok", "windows": windows, "models": models}
    status = "reconnect" if _CLAUDE_SIGNED_OUT.search(text) else "unknown"
    return {"status": status, "windows": [], "models": []}


def read_claude_quota(settings: Settings) -> dict[str, Any]:
    """Read Claude Code's used percent for each window from a one-word Haiku call.

    With a setup-token ``/usage`` has no plan numbers, so the call's
    rate-limit event gives them.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        The quota document: ``reconnect`` when Claude Code has no token or is
        signed out, ``unavailable`` when it cannot run, and ``unknown`` when it
        prints output this module cannot read.
    """
    command = f"{_IN_TEMP_DIR}{_CLAUDE_READ}"
    try:
        result = read_with_login("claude", settings, command, seconds=_CLAUDE_USAGE_TIMEOUT_SECONDS)
    except LoginFolderError:
        return _quota("reconnect")
    if result is None:
        return _quota("unavailable", account=claude_account(settings))
    parsed = parse_claude_usage(result.stdout + "\n" + result.stderr)
    if parsed["status"] == "reconnect":
        return _quota("reconnect")
    return _quota(parsed["status"], parsed["windows"], claude_account(settings), models=parsed["models"])


def _codex_rpc(requests: list[dict[str, Any]]) -> str:
    """Build the input of one ``codex app-server`` session.

    Args:
        requests: JSON-RPC requests, each with an ``id`` other than 1.

    Returns:
        The handshake and the requests, one JSON message on each line.
    """
    messages = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "skynet", "version": "1"}}},
        {"method": "initialized"},
        *requests,
    ]
    return "".join(json.dumps(message) + "\n" for message in messages)


def _codex_answer(line: str, wanted: set[Any], answers: dict[Any, dict[str, Any]]) -> None:
    """Keep one output line of ``codex app-server`` when it answers a wanted request.

    Args:
        line: One line of codex output.
        wanted: The request ids to keep.
        answers: Gets the message under its id.
    """
    try:
        message = json.loads(line)
    except ValueError:
        return
    if isinstance(message, dict) and message.get("id") in wanted:
        answers[message["id"]] = message


def _kill_group(process: subprocess.Popen[str]) -> None:
    """Kill a process that leads its own process group, with its children.

    Args:
        process: A process started with ``start_new_session=True``.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _host_codex_requests(binary: str, requests: list[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Send requests to a short ``codex app-server`` session of the user's own ``codex``.

    codex uses its own sign-in from HOME, as it does for a Local chat turn.
    Skynet reads no credential file.

    Args:
        binary: The host ``codex`` binary.
        requests: JSON-RPC requests, each with an ``id`` other than 1.

    Returns:
        ``{id: message}`` for each answer that came in within the time limit.
    """
    wanted = {request["id"] for request in requests}
    answers: dict[Any, dict[str, Any]] = {}
    try:
        process = subprocess.Popen(
            [binary, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=codex_env(),
            start_new_session=True,
        )
    except OSError:
        return answers
    # The npm ``codex`` is a launcher whose child holds stdout, so only a kill of the group ends the read below.
    timer = threading.Timer(_TIMEOUT_SECONDS, _kill_group, (process,))
    timer.start()
    try:
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write(_codex_rpc(requests))
        process.stdin.flush()
        for line in process.stdout:
            _codex_answer(line, wanted, answers)
            if len(answers) == len(wanted):
                break
    except OSError:
        pass
    finally:
        timer.cancel()
        _kill_group(process)
        process.communicate()
    return answers


def _codex_requests(settings: Settings, requests: list[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Send requests to a short ``codex app-server`` session in a helper VM and collect the answers.

    The requests go in through an environment variable, which the provider
    sends on stdin. codex stops at end of input, so stdin stays open until
    codex wrote an answer line for each request, or until ``_TIMEOUT_SECONDS``.
    A fixed wait to the time limit made every read last 10 s.

    Args:
        settings: Settings with the image and state folder.
        requests: JSON-RPC requests, each with an ``id`` other than 1.

    Returns:
        ``{id: message}`` for each answer that came in. A message has a
        ``result`` or an ``error``.
    """
    wanted = {request["id"] for request in requests}
    answers: dict[Any, dict[str, Any]] = {}
    seconds = int(_TIMEOUT_SECONDS)
    # codex writes one JSON message on each line.
    answered = "|".join(str(request["id"]) for request in requests)
    command = (
        f"{_IN_TEMP_DIR}: > out; {{ printf '%s' \"$SKYNET_CODEX_RPC\"; i=0; "
        f"while [ $i -lt {seconds * 10} ] && "
        f'[ "$(grep -cE \'"id": ?({answered})[,}}]\' out)" -lt {len(requests)} ]; do sleep 0.1; i=$((i+1)); done; }}'
        f" | timeout {seconds} codex app-server >out 2>/dev/null; cat out"
    )
    result = read_with_login(
        "codex", settings, command, seconds=_TIMEOUT_SECONDS + 5, env={"SKYNET_CODEX_RPC": _codex_rpc(requests)}
    )
    for line in (result.stdout if result is not None else "").splitlines():
        _codex_answer(line, wanted, answers)
    return answers


def _codex_rate_limits(
    send: Callable[[list[dict[str, Any]]], dict[Any, dict[str, Any]]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    """Ask Codex for the account and its rate limits.

    Args:
        send: Sends requests to a ``codex app-server`` session and returns the answers.

    Returns:
        The rate-limit read's ``result`` object and the ``account`` object,
        each ``None`` when its read fails, and whether Codex is signed out.
        An older codex answers the account read with an error, which only
        loses the account.
    """
    answers = send([{"id": 3, "method": "account/read", "params": {}}, {"id": 2, "method": "account/rateLimits/read"}])
    limits = answers.get(2, {}).get("result")
    error = answers.get(2, {}).get("error")
    message = error.get("message") if isinstance(error, dict) else None
    read = answers.get(3, {}).get("result")
    account = read.get("account") if isinstance(read, dict) else None
    # codex-cli 0.163.0 signed out: account/read gives ``account: null`` with
    # ``requiresOpenaiAuth: true``, and the rate-limit read fails with
    # "codex account authentication required to read rate limits".
    # An API-key sign-in gets "chatgpt authentication required ...", which is
    # not signed out, so only the exact Codex text counts.
    signed_out = (isinstance(read, dict) and account is None and read.get("requiresOpenaiAuth") is True) or (
        isinstance(message, str) and "codex account authentication required" in message
    )
    return (
        limits if isinstance(limits, dict) else None,
        account if isinstance(account, dict) else None,
        signed_out,
    )


_CODEX_RESET_OUTCOMES = frozenset({"reset", "nothingToReset", "noCredit", "alreadyRedeemed"})


def use_codex_reset(settings: Settings) -> str:
    """Use one of the Codex account's limit resets.

    Codex picks the next available reset. The next quota read asks Codex
    again, so the panel shows the refilled limits.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        ``reset``, ``nothingToReset`` (no limit needs a reset; the reset is
        kept), ``noCredit``, ``alreadyRedeemed``, or ``error`` when Codex
        gave no clear answer.
    """
    global _cache_generation
    answers = _codex_requests(
        settings,
        [
            {
                "id": 2,
                "method": "account/rateLimitResetCredit/consume",
                "params": {"idempotencyKey": str(uuid.uuid4())},
            }
        ],
    )
    with _cache_lock:
        _cache_generation += 1
        _cache.pop("codex", None)
        _last_good.pop("codex", None)
        _reads.pop("codex", None)
    result = answers.get(2, {}).get("result")
    outcome = result.get("outcome") if isinstance(result, dict) else None
    return outcome if outcome in _CODEX_RESET_OUTCOMES else "error"


def use_cli_reset(cli: str, settings: Settings) -> str:
    """Use one of a CLI account's own limit resets.

    Only Codex has a reset that Skynet can use. Claude's reset would need its
    sign-in token, which Skynet does not read (SKY-1209).

    Args:
        cli: The CLI id.
        settings: Application settings.

    Returns:
        The outcome from :func:`use_codex_reset`, or ``unsupported`` for
        another CLI.
    """
    if cli != "codex":
        return "unsupported"
    return use_codex_reset(settings)


def read_codex_quota(settings: Settings) -> dict[str, Any]:
    """Read Codex's used percent for each window, its model limits and its credits.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        The quota document; ``reconnect`` when Codex is signed out, and
        ``unavailable`` when codex cannot answer. When only the user's own
        ``codex`` is signed in, the document comes from it and has
        ``host: true``: Local chat can use that sign-in, and runs cannot.
    """
    vm = _codex_quota(*_codex_rate_limits(lambda requests: _codex_requests(settings, requests)))
    binary = find_codex() if vm["status"] != "ok" else None
    if binary is None:
        return vm
    host = _codex_quota(*_codex_rate_limits(lambda requests: _host_codex_requests(binary, requests)))
    if host["status"] != "ok":
        return vm
    # The reset button acts on the login folder's account, so a host read offers none.
    return {**host, "credits": None, "host": True}


def _codex_quota(
    result: dict[str, Any] | None, account_info: dict[str, Any] | None, signed_out: bool
) -> dict[str, Any]:
    """Build Codex's quota document from one ``codex app-server`` read.

    Args:
        result: The rate-limit read's ``result`` object, or ``None``.
        account_info: The ``account`` object, or ``None``.
        signed_out: Whether Codex answered that it is signed out.

    Returns:
        The quota document.
    """
    if signed_out:
        return _quota("reconnect")
    account = _account(account_info.get("email"), account_info.get("planType")) if account_info else None
    limits = result.get("rateLimits") if result else None
    if not isinstance(limits, dict):
        return _quota("unavailable", account=account)
    windows = [item for item in (_codex_window(limits.get(key)) for key in ("primary", "secondary")) if item]
    windows.sort(key=lambda item: item["window"] != "5h")
    models = []
    by_id = result.get("rateLimitsByLimitId")
    for limit_id, other in (by_id if isinstance(by_id, dict) else {}).items():
        if not isinstance(other, dict) or limit_id == limits.get("limitId"):
            continue
        name = other.get("limitName") or limit_id
        # A model limit shows its tightest window, like Claude's one weekly model limit.
        tightest = max(
            (item for item in (_codex_window(other.get(key)) for key in ("primary", "secondary")) if item),
            key=lambda item: item["used_percent"],
            default=None,
        )
        if tightest is not None:
            models.append(
                {"name": str(name), "used_percent": tightest["used_percent"], "resets_at": tightest["resets_at"]}
            )
    balance = limits.get("credits") if isinstance(limits.get("credits"), dict) else {}
    resets = result.get("rateLimitResetCredits") if isinstance(result.get("rateLimitResetCredits"), dict) else {}
    expiries = [
        credit["expiresAt"]
        for credit in resets.get("credits") or []
        if isinstance(credit, dict) and credit.get("status") == "available" and _iso(credit.get("expiresAt"))
    ]
    credits = _credits(
        balance=None if balance.get("unlimited") else balance.get("balance"),
        resets_available=resets.get("availableCount"),
        resets_expire_at=_iso(min(expiries)) if expiries else None,
    )
    return _quota("ok", windows, account, models=models, credits=credits)


def _codex_window(entry: Any) -> dict[str, Any] | None:
    """Map one Codex limit window to a window entry.

    Args:
        entry: A ``primary`` or ``secondary`` object.

    Returns:
        The window entry, or ``None`` for an unknown length or a bad percent.
    """
    if not isinstance(entry, dict):
        return None
    window = _CODEX_WINDOWS.get(entry.get("windowDurationMins"))  # type: ignore[arg-type]
    return _window(window, entry.get("usedPercent"), _iso(entry.get("resetsAt"))) if window else None


def parse_antigravity_usage(text: str) -> dict[str, list[dict[str, Any]]]:
    """Read the used percent of each window from ``agy usage`` output.

    Args:
        text: agy's stdout, such as
            ``Gemini Models\tFive Hour Limit Remaining\t98%\t2026-12-06T01:37:58Z``.

    Returns:
        ``{"windows": [...], "models": [...]}``. The windows come from the
        first group; each other group gives one model limit named after the
        group, at its tightest window. Rows of another shape are skipped, so
        both lists are empty when no row matches.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.split("\t")]
        if len(cells) != 4:
            continue
        group, label, remaining, resets_at = cells
        window = _ANTIGRAVITY_WINDOWS.get(label)
        percent = _ANTIGRAVITY_PERCENT.fullmatch(remaining)
        if not group or window is None or percent is None:
            continue
        reset = None if resets_at == _ANTIGRAVITY_NO_RESET or not resets_at else resets_at
        entry = _window(window, 100.0 - float(percent.group(1)), reset)
        if entry is not None:
            groups.setdefault(group, []).append(entry)
    if not groups:
        return {"windows": [], "models": []}
    (_, first), *others = groups.items()
    windows = sorted(first, key=lambda item: item["window"] != "5h")
    models = []
    for name, entries in others:
        tightest = max(entries, key=lambda item: item["used_percent"])
        models.append({"name": name, "used_percent": tightest["used_percent"], "resets_at": tightest["resets_at"]})
    return {"windows": windows, "models": models}


def read_antigravity_quota(settings: Settings) -> dict[str, Any]:
    """Read Antigravity's used percent for each window from ``agy usage``.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        The quota document; ``reconnect`` when agy asks for a sign-in, and
        ``unavailable`` when agy cannot answer or prints no known row.
    """
    result = read_with_login("antigravity", settings, _ANTIGRAVITY_READ, seconds=_TIMEOUT_SECONDS)
    if result is None:
        return _quota("unavailable")
    if antigravity_signed_out(result.stdout + result.stderr):
        return _quota("reconnect")
    found = _ANTIGRAVITY_ACCOUNT.findall(result.stdout)
    account = _account(found[-1] if found else None, None)
    parsed = parse_antigravity_usage(result.stdout) if result.ok else {"windows": [], "models": []}
    if not parsed["windows"]:
        return _quota("unavailable", account=account)
    return _quota("ok", parsed["windows"], account, models=parsed["models"])


def _cached_quota(cli: str, reader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Return one CLI's cached quota, or read it once and cache it.

    An ``unavailable`` or ``unknown`` read keeps the last good quota: a CLI
    that fails one read often answers the next, and old numbers help the
    user more than an empty panel. The good quota stays
    only for ``_GOOD_QUOTA_SECONDS`` after its own read, and only while
    none of its limits passed its reset time.

    Args:
        cli: The CLI id.
        reader: Reads that CLI's quota.

    Returns:
        The quota document.
    """
    with _read_locks[cli]:
        with _cache_lock:
            cached = _cache.get(cli)
            generation = _cache_generation
        if cached is not None and time.monotonic() - cached[0] < _CACHE_SECONDS:
            return cached[1]
        quota = reader()
        now = time.monotonic()
        with _cache_lock:
            if generation != _cache_generation:
                return quota
            if quota["status"] == "ok":
                _last_good[cli] = (now, quota)
            elif quota["status"] == "reconnect":
                _last_good.pop(cli, None)
            else:
                good = _last_good.get(cli)
                if good is not None and now - good[0] < _GOOD_QUOTA_SECONDS and not _reset_passed(good[1]):
                    quota = good[1]
            _cache[cli] = (now, quota)
        return quota


def _reset_passed(quota: dict[str, Any]) -> bool:
    """Tell whether a window or model limit of a quota passed its reset time.

    Args:
        quota: A quota document.

    Returns:
        ``True`` when at least one ``resets_at`` is in the past.
    """
    now = datetime.now(UTC)
    for item in (*quota["windows"], *quota.get("models", [])):
        try:
            resets_at = item.get("resets_at")
            if resets_at is not None and datetime.fromisoformat(resets_at) <= now:
                return True
        except (ValueError, TypeError):
            # TypeError: a reset time with no time zone cannot be compared with an aware ``now``.
            continue
    return False


def _start_read(cli: str, reader: Callable[[], dict[str, Any]]) -> Future[dict[str, Any]]:
    """Start one CLI's cached read in a background thread.

    The thread is a daemon, so a long Claude read never holds the backend's
    exit.

    Args:
        cli: The CLI id.
        reader: Reads that CLI's quota.

    Returns:
        The future of :func:`_cached_quota`.
    """
    future: Future[dict[str, Any]] = Future()
    future.set_running_or_notify_cancel()

    def run() -> None:
        """Run the read and settle the future."""
        try:
            future.set_result(_cached_quota(cli, reader))
        except BaseException as error:
            future.set_exception(error)

    threading.Thread(target=run, name=f"cli-quota-{cli}", daemon=True).start()
    return future


def read_cli_quotas(settings: Settings, *, wait_seconds: float = _WAIT_SECONDS) -> dict[str, dict[str, Any]]:
    """Read every CLI's quota, cached for a short time, without waiting for a helper VM.

    A failed read is cached too, so a page refresh never starts a burst of
    helper VMs. Each CLI read runs in the background, at most one per CLI. A
    read that does not end within ``wait_seconds`` gives the last served
    quota, or ``loading`` when there is none, with ``refreshing: true``; the
    next request gets the new answer. A helper VM read takes 2 to 10 s, so
    the usage tab must not wait for it.

    Args:
        settings: Application settings.
        wait_seconds: How long to wait for the reads before an answer.

    Returns:
        ``{cli: {status, windows, ...}}`` for each CLI in :data:`CLI_IDS`.
    """
    readers: dict[str, Callable[[], dict[str, Any]]] = {
        "claude": lambda: read_claude_quota(settings),
        "codex": lambda: read_codex_quota(settings),
        "antigravity": lambda: read_antigravity_quota(settings),
    }
    futures: dict[str, Future[dict[str, Any]]] = {}
    with _cache_lock:
        for cli in CLI_IDS:
            future = _reads.get(cli)
            if future is None or future.done():
                future = _start_read(cli, readers[cli])
                _reads[cli] = future
            futures[cli] = future
    wait(futures.values(), timeout=wait_seconds)
    quotas: dict[str, dict[str, Any]] = {}
    for cli, future in futures.items():
        if future.done():
            quotas[cli] = future.result()
            continue
        with _cache_lock:
            cached = _cache.get(cli)
        quotas[cli] = {**(cached[1] if cached is not None else _quota("loading")), "refreshing": True}
    return quotas


def quota_age(cli: str, quota: dict[str, Any]) -> float | None:
    """Return how many seconds ago a served ``ok`` quota was read from the CLI.

    A failed read serves the last good quota again, so the age counts from
    that good read, not from the reuse.

    Args:
        cli: The CLI id.
        quota: A quota that :func:`read_cli_quotas` served for that CLI.

    Returns:
        The age in seconds, or ``None`` when ``quota`` is not the CLI's last good read.
    """
    with _cache_lock:
        good = _last_good.get(cli)
    if good is None or good[1] is not quota:
        return None
    return time.monotonic() - good[0]


def clear_quota_cache() -> None:
    """Forget the cached quotas, so the next read asks the CLIs again."""
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _cache.clear()
        _last_good.clear()
        _reads.clear()


# cli_login_folders cannot import this module (it is imported here), so it calls this hook instead.
login_change_listeners.append(clear_quota_cache)
