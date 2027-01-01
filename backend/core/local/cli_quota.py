"""Read how much of each local CLI subscription window is used.

Claude Code and Codex both report a used percent for their 5-hour and weekly
windows, and Antigravity for each of its model groups. This is the whole account's use, not only Skynet's.

The bars of the first account follow the sign-in that its chats use. In the Mac app that is the
Mac's own sign-in when it has one, which can be another account than the one signed in to Skynet.
So these reads run on the host, with the user's own CLI: Claude Code and Codex when the Mac's CLI
is signed in, and every account that the user added (:func:`read_account_quotas`), because its
login exists only in its own folder on this Mac. Antigravity also runs on the host, on a private copy
of the sign-in that its chats use (see :mod:`.antigravity_usage`). All other reads of
:func:`read_cli_quotas` run the CLI from its login folder in a helper VM
(see :func:`.cli_login_folders.read_with_login`).

- Claude: a short session of the user's own ``claude`` answers ``get_usage``, as in T3 Code
  (see :func:`_ask_claude`). A running chat also reports each window that it uses
  (see :func:`note_claude_limit`). With only Skynet's setup-token, a one-word Haiku call
  reports the used percent of each window in its ``rate_limit_event`` (see
  :func:`parse_claude_usage`), because that token cannot read the plan. The VM gets the setup-token
  only as an environment variable, and Skynet never logs it. The limit resets come from
  Claude's own service, with the sign-in of the account's folder (see :mod:`.claude_reset_credits`).
- Codex: a short ``codex app-server`` session answers ``account/rateLimits/read``.
  :func:`use_codex_reset` uses one of the account's limit resets with
  ``account/rateLimitResetCredit/consume``, only when the user asks for it.
- Antigravity: ``agy usage --json`` gives the buckets of each model group.
  The Gemini buckets are the windows; each bucket of another group is a model
  limit of its own. The rules follow T3 Code (``antigravityUsageLimits.ts``),
  MIT License, Copyright (c) 2026 T3 Tools Inc.
- Factory Droid: a request to Factory's own service with the account's sign-in (see :mod:`.droid_usage`).
  It starts no CLI, and it never renews the sign-in.

Only the Claude read in the helper VM starts a model turn, the smallest one. Each answer
also names the signed-in account (email and plan) when the CLI gives it, so
the user sees which subscription the bars belong to.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import re
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future, wait
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from ..config import Settings
from ..platform_compat import kill_tree, new_group_kwargs
from . import (
    antigravity_usage,
    claude_reset_credits,
    cli_accounts,
    cli_settings,
    droid_credentials,
    droid_usage,
    wsl_engine,
)
from .claude_chrome import mac_signed_in, sign_in_unanswered
from .claude_code import claude_env, cli_argv
from .cli_accounts import AccountError, CliAccount
from .cli_catalog import CLAUDE_INITIALIZE, CLAUDE_LIST_ARGS
from .cli_login_folders import (
    LoginFolderError,
    login_change_listeners,
    read_login_file,
    read_with_login,
    uses_login_folder,
)
from .cli_probe import CLI_IDS, cli_folder_env
from .codex_cli import codex_env, find_codex

logger = logging.getLogger(__name__)

_CLAUDE_SIGNED_OUT = re.compile(r"not logged in|please run /login|invalid api key|log in to|/login\b", re.IGNORECASE)
_WINDOW_ORDER = ("5h", "7d", "month")
_WEEK_MINUTES = 7 * 24 * 60
_MONTH_MINUTES = 30 * 24 * 60
# Codex leaves the length out for some plans. These two plans have one monthly window.
_CODEX_MONTHLY_PLANS = frozenset({"free", "go"})
_CODEX_LIMITS = ("primary", "secondary", "individualLimit")
_ANTIGRAVITY_WINDOWS = {"5h": ("5h", "session"), "weekly": ("7d", "weekly")}
_ANTIGRAVITY_FAMILY = re.compile(r"^(gemini|claude and gpt)\s+models$", re.IGNORECASE)
# Google gives a managed account this text in place of its quota.
_ANTIGRAVITY_MANAGED = re.compile(r"contact your administrator for usage details", re.IGNORECASE)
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
# ``skip_behaviors`` leaves out the scan of the local transcripts, which can take longer than the time limit.
_CLAUDE_GET_USAGE = json.dumps(
    {"type": "control_request", "request_id": "usage", "request": {"subtype": "get_usage", "skip_behaviors": True}}
)
# The usage answer has its own limit, which starts when Claude Code is ready.
_CLAUDE_ANSWER_SECONDS = 15.0
# The providers that can have added accounts, by the CLI id of this module.
_ACCOUNT_PROVIDERS = {"claude": "claude-code", "codex": "codex-cli", "droid": cli_accounts.DROID}
# The name of the limit row for the money that the account spends after its plan limits.
MONTHLY_SPEND = "Monthly spend"
MONTHLY_CREDITS = "Monthly credit limit"
_CLAUDE_WINDOWS = {"five_hour": "5h", "seven_day": "7d"}
# Factory's name of each window, with this module's name and the word in the row of the Droid Core pool.
_DROID_WINDOWS = (("fiveHour", "5h", "session"), ("weekly", "7d", "weekly"), ("monthly", "month", "monthly"))
# Each read boots a helper VM, so the polled usage tab must not boot one
# every 30 s. A weekly bar moves slowly.
_CACHE_SECONDS = 180.0
# A fresh folder, so ``--setting-sources project`` loads no settings file.
_IN_TEMP_DIR = 'cd "$(mktemp -d)" && '
# The keys of the dicts below are a CLI id for the CLI's first account, and
# ``<provider id>@<account id>`` for an added account (see :func:`_account_key`).
_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
# The last ``ok`` read of each CLI, with the monotonic time of that read.
_last_good: dict[str, tuple[float, dict[str, Any]]] = {}
# Grows on each clear, so a read that started before a clear does not store
# its old answer after it.
_cache_generation = 0
# Held while a CLI's read runs, so a second request waits for that read and
# takes its cached answer instead of starting another CLI process.
_read_locks: dict[str, threading.Lock] = {}
# The newest limit of each window that a running chat reported, with its monotonic time. A read
# that started before the report does not replace it.
_chat_limits: dict[str, dict[tuple[str, str], tuple[float, dict[str, Any]]]] = {}
# How long a usage request waits for the reads. A cached quota answers in
# well under this; a helper VM read takes seconds and goes on in the background.
_WAIT_SECONDS = 0.2
# The running or last background read of each CLI, so a poll during a read does not queue another.
_reads: dict[str, Future[dict[str, Any]]] = {}
# The CLIs that read an added account now, so a sign-out can stop them all before the login goes.
_account_processes: dict[str, set[subprocess.Popen[str]]] = {}
# The reads that a sign-out stopped. A killed process has no negative exit code on Windows.
_stopped_reads: weakref.WeakSet[subprocess.Popen[str]] = weakref.WeakSet()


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
        credits: The account's limit resets (see :func:`_credits` and
            :func:`.claude_reset_credits.parse_credits`), or ``None``.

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


def _credits(*, resets_available: Any, resets_expire_at: str | None) -> dict[str, Any] | None:
    """Build a Codex credits entry, or ``None`` when no field has a value.

    Args:
        resets_available: How many limit resets the account has.
        resets_expire_at: The ISO UTC time the first of them expires.

    Returns:
        ``{resets_available, resets_expire_at}`` or ``None``.
    """
    is_count = isinstance(resets_available, int) and not isinstance(resets_available, bool)
    count = max(0, resets_available) if is_count else None
    entry = {"resets_available": count, "resets_expire_at": resets_expire_at}
    return entry if any(value is not None for value in entry.values()) else None


def _iso(seconds: Any) -> str | None:
    """Turn epoch seconds into an ISO UTC time.

    Args:
        seconds: The epoch seconds.

    Returns:
        The ISO time, or ``None`` when it is not a time after the epoch; a CLI sends 0 for "no reset".
    """
    if not isinstance(seconds, int | float) or isinstance(seconds, bool) or not seconds > 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC).isoformat()
    except (OverflowError, ValueError, OSError):
        return None


def _account(email: Any, plan: Any) -> dict[str, str | None] | None:
    """Build an account entry, or ``None`` when there is no email.

    Args:
        email: The account email.
        plan: The plan name, for example ``Max`` or ``pro``.

    Returns:
        ``{email, plan}`` or ``None``. The plan starts with a capital letter for every CLI.
    """
    if not isinstance(email, str) or not email:
        return None
    return {"email": email, "plan": plan[0].upper() + plan[1:] if isinstance(plan, str) and plan else None}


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
    return _mac_claude_account()


def _mac_claude_account() -> dict[str, str | None] | None:
    """Read the account that the Mac's own Claude Code config file names.

    Returns:
        ``{email, plan}``, or ``None`` when the file names none.
    """
    try:
        # Claude Code keeps the file in CLAUDE_CONFIG_DIR when the user set it.
        folder = Path(cli_folder_env("CLAUDE_CONFIG_DIR").get("CLAUDE_CONFIG_DIR") or Path.home())
        return _parse_claude_account((folder / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _window(window: str, used: Any, resets_at: str | None) -> dict[str, Any] | None:
    """Build one window entry, or ``None`` when the percent is not a number.

    Args:
        window: ``5h``, ``7d`` or ``month``.
        used: The used percent, 0 to 100.
        resets_at: The ISO UTC reset time, or ``None``.

    Returns:
        ``{window, used_percent, resets_at}`` or ``None``.
    """
    if not isinstance(used, int | float) or isinstance(used, bool) or not math.isfinite(used):
        return None
    return {"window": window, "used_percent": max(0.0, min(100.0, float(used))), "resets_at": resets_at}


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
        elif isinstance(info, dict) and isinstance(info.get("rateLimitType"), str):
            # An event without the full list names the one window that it is about.
            found[info["rateLimitType"]] = info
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


def parse_claude_usage(text: str) -> dict[str, Any]:
    """Read the used percent of each window from the ``rate_limit_event`` of a model call.

    Args:
        text: Claude Code's stdout and stderr.

    Returns:
        ``{status, windows, models}``. ``status`` is ``ok`` when an event names a window,
        ``reconnect`` when Claude Code asks for a sign-in, and ``unknown`` for any other
        output. It never raises.
    """
    limits = _parse_claude_rate_limits(text)
    if limits is not None:
        return limits
    status = "reconnect" if _CLAUDE_SIGNED_OUT.search(text) else "unknown"
    return {"status": status, "windows": [], "models": []}


def _iso_time(value: Any) -> str | None:
    """Read an ISO time.

    Args:
        value: The JSON value.

    Returns:
        The ISO UTC time, or ``None`` when it is not a time.
    """
    try:
        return datetime.fromisoformat(value).astimezone(UTC).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _finite(value: Any) -> float | None:
    """Read a finite JSON number.

    Args:
        value: The JSON value.

    Returns:
        The number, or ``None``.
    """
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _limit(name: str, used: float, resets_at: str | None) -> dict[str, Any]:
    """Build the entry of a limit that has its own name.

    Args:
        name: The name to show.
        used: The used percent.
        resets_at: The ISO UTC reset time, or ``None``.

    Returns:
        ``{name, used_percent, resets_at}``.
    """
    return {"name": name, "used_percent": max(0.0, min(100.0, used)), "resets_at": resets_at}


def _claude_spend(limits: dict[str, Any]) -> float | None:
    """Read how much of the monthly spend limit is used.

    Args:
        limits: The ``rate_limits`` of a ``get_usage`` answer.

    Returns:
        The used percent, or ``None`` when the account has no spend limit.
    """
    spend = limits.get("spend")
    if isinstance(spend, dict) and spend.get("enabled") is True:
        used, cap = spend.get("used"), spend.get("limit")
        if isinstance(used, dict) and isinstance(cap, dict):
            currency = used.get("currency")
            amount, most = _finite(used.get("amount_minor")), _finite(cap.get("amount_minor"))
            same_unit = (
                isinstance(currency, str)
                and currency.strip()
                and isinstance(cap.get("currency"), str)
                and currency.strip() == cap["currency"].strip()
                and used.get("exponent") == cap.get("exponent")
            )
            if same_unit and amount is not None and amount >= 0 and most is not None and most > 0:
                return amount / most * 100
    extra = limits.get("extra_usage")
    if not isinstance(extra, dict) or extra.get("is_enabled") is not True:
        return None
    used_credits, monthly_limit = _finite(extra.get("used_credits")), _finite(extra.get("monthly_limit"))
    if used_credits is not None and used_credits >= 0 and monthly_limit is not None and monthly_limit > 0:
        return used_credits / monthly_limit * 100
    utilization = _finite(extra.get("utilization"))
    return utilization if utilization is not None and utilization >= 0 else None


def parse_claude_limits(usage: Any) -> dict[str, Any]:
    """Read the limits from a ``get_usage`` answer (T3 ``claudeUsageResponseToLimits``).

    Args:
        usage: The answer's ``response``, or ``None`` when Claude Code gave none.

    Returns:
        The quota document with no account: ``unavailable`` when the read of the plan failed, and
        ``ok`` with no windows when the sign-in has no plan limits, for example an API key.
    """
    if not isinstance(usage, dict):
        return _quota("unavailable")
    limits = usage.get("rate_limits")
    if not usage.get("rate_limits_available"):
        return _quota("ok")
    if not isinstance(limits, dict):
        return _quota("unavailable")
    windows: list[dict[str, Any]] = []
    for key, window in _CLAUDE_WINDOWS.items():
        value = limits.get(key)
        used = _finite(value.get("utilization")) if isinstance(value, dict) else None
        if used is not None:
            windows.append(
                {
                    "window": window,
                    "used_percent": max(0.0, min(100.0, used)),
                    "resets_at": _iso_time(value.get("resets_at")),
                }
            )
    models: list[dict[str, Any]] = []
    scoped = limits.get("model_scoped")
    for value in scoped if isinstance(scoped, list) else []:
        used = _finite(value.get("utilization")) if isinstance(value, dict) else None
        if used is not None and isinstance(value.get("display_name"), str):
            models.append(_limit(value["display_name"], used, _iso_time(value.get("resets_at"))))
    spent = _claude_spend(limits)
    if spent is not None:
        models.append(_limit(MONTHLY_SPEND, spent, None))
    return _quota("ok", windows, models=models)


def read_claude_quota(settings: Settings) -> dict[str, Any]:
    """Read Claude Code's used percent for each window, for the sign-in that chats use.

    Chats in the Mac app use the Mac's own sign-in first, so that ``claude`` gives the numbers. A
    failed read never falls back to Skynet's token, which can belong to another account.
    A setup-token cannot read the plan, so the rate-limit event of a one-word Haiku call
    gives its numbers.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        The quota document: ``reconnect`` when Claude Code has no token or is
        signed out, ``unavailable`` when it cannot run, and ``unknown`` when it
        prints output this module cannot read.
    """
    if settings.local_mode:
        if mac_signed_in():
            return _read_claude_host()
        if sign_in_unanswered():
            # Claude Code did not say whether the Mac has its own sign-in, so the read itself finds out.
            quota = _read_claude_host()
            if quota["status"] != "reconnect":
                return quota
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
        process: A process started with ``new_group_kwargs``.
    """
    kill_tree(process)


def _account_key(provider_id: str, account_id: str) -> str:
    """Name an account in the caches of this module.

    Args:
        provider_id: The provider, such as ``codex-cli``.
        account_id: The account.

    Returns:
        The CLI id for the first account, such as ``codex``, else ``<provider id>@<account id>``.
    """
    if account_id == cli_accounts.FIRST:
        return next((cli for cli, provider in _ACCOUNT_PROVIDERS.items() if provider == provider_id), provider_id)
    return f"{provider_id}@{account_id}"


def _has_references(key: str) -> bool:
    """Tell whether only the chat engine can read one of a CLI's variables.

    Without that variable, a read could show the limits of another sign-in, and a reset could use its credit.

    Args:
        key: The account's name from :func:`_account_key`.

    Returns:
        Whether a variable of the CLI is in the user's password manager.
    """
    return bool(cli_settings.env_references(_ACCOUNT_PROVIDERS.get(key, key.partition("@")[0])))


@contextlib.contextmanager
def _account_process(account: CliAccount | None, process: subprocess.Popen[str], generation: int) -> Generator[None]:
    """Let a sign-out of an added account stop a CLI that reads it.

    Args:
        account: The added account, or ``None`` for the first account.
        process: The running CLI, which leads its own process group.
        generation: The account's ``sign_in_generation`` from before the CLI started.

    Yields:
        Nothing.
    """
    if account is None:
        yield
        return
    key = _account_key(account.provider_id, account.id)
    with _cache_lock:
        _account_processes.setdefault(key, set()).add(process)
    # A sign-out that began, or even ended, before the line above did not see this process.
    if (
        cli_accounts.is_leaving(account.provider_id, account.id)
        or cli_accounts.sign_in_generation(account.provider_id, account.id) != generation
    ):
        _stopped_reads.add(process)
        _kill_group(process)
    try:
        yield
    finally:
        with _cache_lock:
            running = _account_processes[key]
            running.discard(process)
            if not running:
                del _account_processes[key]


def _host_codex_requests(
    binary: str, requests: list[dict[str, Any]], account: CliAccount | None = None
) -> dict[Any, dict[str, Any]]:
    """Send requests to a short ``codex app-server`` session of the user's own ``codex``.

    codex uses its own sign-in from HOME, or from the folder of an added account, as it
    does for a Local chat turn. Skynet reads no credential file.

    Args:
        binary: The host ``codex`` binary.
        requests: JSON-RPC requests, each with an ``id`` other than 1.
        account: The added account to ask, or ``None`` for the first account.

    Returns:
        ``{id: message}`` for each answer that came in within the time limit.

    Raises:
        AccountError: ``removed`` when the folder of the added account is gone.
    """
    generation = cli_accounts.sign_in_generation(account.provider_id, account.id) if account else 0
    folder = cli_accounts.folder_env(account.provider_id, account.id) if account else {}
    wanted = {request["id"] for request in requests}
    answers: dict[Any, dict[str, Any]] = {}
    try:
        process = subprocess.Popen(
            [*cli_argv(binary), "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**codex_env(), **folder},
            **new_group_kwargs(),
        )
    except OSError:
        return answers
    # The npm ``codex`` is a launcher whose child holds stdout, so only a kill of the group ends the read below.
    timer = threading.Timer(_TIMEOUT_SECONDS, _kill_group, (process,))
    timer.start()
    try:
        assert process.stdin is not None
        assert process.stdout is not None
        with _account_process(account, process, generation):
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
_VERSION = re.compile(r"\d+\.\d+\.\d+[\w.-]*")
# The seconds before each new read of the limits, when Claude does not give them after a reset.
_REFRESH_DELAYS = (1.0, 2.0, 4.0)
_reset_requests = claude_reset_credits.ResetRequests()


def _forget_quota(key: str) -> None:
    """Forget one account's cached quota, because a reset changed its limits.

    Args:
        key: The account from :func:`_account_key`.
    """
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        for kept in (_cache, _last_good, _reads):
            kept.pop(key, None)


def forget_quota(provider_id: str, account_id: str) -> None:
    """Forget one account's cached quota, because the chat engine used a reset for it.

    Args:
        provider_id: The provider, such as ``codex-cli``.
        account_id: The account.
    """
    _forget_quota(_account_key(provider_id, account_id))


def use_codex_reset(settings: Settings) -> str:
    """Use one of the Codex account's limit resets.

    Codex picks the next available reset. The next quota read asks Codex
    again, so the panel shows the refilled limits. After no clear answer, the
    next try has the same idempotency key, so it cannot use a second reset.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        ``reset``, ``nothingToReset`` (no limit needs a reset; the reset is
        kept), ``noCredit``, ``alreadyRedeemed``, or ``error`` when Codex
        gave no clear answer.
    """

    def claim(request_id: str) -> str:
        """Send one consume request and read its outcome."""
        params = {"idempotencyKey": request_id}
        answers = _codex_requests(
            settings, [{"id": 2, "method": "account/rateLimitResetCredit/consume", "params": params}]
        )
        result = answers.get(2, {}).get("result")
        outcome = result.get("outcome") if isinstance(result, dict) else None
        return outcome if outcome in _CODEX_RESET_OUTCOMES else "error"

    outcome = _reset_requests.redeem("codex", claim, lambda answer: answer != "error")
    _forget_quota("codex")
    return outcome


def _claude_version(binary: str) -> str | None:
    """Read the version of the installed Claude Code, which its service wants in each request.

    Args:
        binary: The ``claude`` binary.

    Returns:
        The version, or ``None`` when it cannot be read.
    """
    try:
        result = subprocess.run(
            [*cli_argv(binary), "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_SECONDS,
            env=claude_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    found = _VERSION.search(result.stdout) if result.returncode == 0 else None
    return found.group() if found else None


def _claude_account_env(account_id: str) -> dict[str, str]:
    """Return the environment that the ``claude`` of one account gets.

    Args:
        account_id: The account.

    Returns:
        The environment.

    Raises:
        AccountError: ``removed`` when the folder of an added account is gone.
    """
    return {**claude_env(), **cli_accounts.folder_env("claude-code", account_id)}


def _use_claude_reset(settings: Settings, account_id: str, credit_id: str | None) -> dict[str, str]:
    """Use one of a Claude account's limit resets, then read its limits again.

    Args:
        settings: Settings with the image and state folder.
        account_id: The account.
        credit_id: The reset that the user picked, or ``None`` for the next one.

    Returns:
        ``{outcome}``, with a ``reason`` when Claude did not confirm the reset or the new limits.
    """
    key = _account_key("claude-code", account_id)
    try:
        account = None if account_id == cli_accounts.FIRST else cli_accounts.find("claude-code", account_id)
        env = _claude_account_env(account_id)
    except AccountError:
        return {"outcome": "noCredit"}

    def read() -> dict[str, Any]:
        """Read the account's quota, or take it from the cache."""
        return _cached_quota(key, lambda: _read_account("claude", account) if account else read_claude_quota(settings))

    credits = read()["credits"] or {}
    # Only a reset that this account shows now, because the page can be older than its sign-in.
    shown = [credits.get("next_id"), *(option["id"] for option in credits.get("options", []))]
    grant_id = credit_id or credits.get("next_id")
    binary = cli_accounts.find_cli("claude")
    version = _claude_version(binary) if binary and grant_id in shown else None
    if not grant_id or not version:
        return {"outcome": "noCredit"}
    try:
        outcome = _reset_requests.redeem(
            str(claude_reset_credits.config_dir(env)),
            lambda request_id: claude_reset_credits.claim_reset(env, version, str(grant_id), request_id),
            lambda _answer: True,
        )
    except claude_reset_credits.ClaudeResetError as error:
        return {"outcome": "error", "reason": error.reason}
    for delay in (0, *_REFRESH_DELAYS):
        time.sleep(delay)
        _forget_quota(key)
        if read()["status"] == "ok" or outcome != "reset":
            return {"outcome": outcome}
    return {"outcome": outcome, "reason": "limitsUnconfirmed"}


def use_cli_reset(
    cli: str, settings: Settings, account_id: str = cli_accounts.FIRST, credit_id: str | None = None
) -> dict[str, str]:
    """Use one of a CLI account's own limit resets.

    Args:
        cli: The CLI id.
        settings: Application settings.
        account_id: The account. Codex offers its resets only for the first one.
        credit_id: The reset that the user picked. Only Claude has more than one kind.

    Returns:
        ``{outcome}``: the outcome from :func:`use_codex_reset`, or ``unsupported`` for a CLI
        without resets and with the engine in WSL, whose resets only the engine can use. Claude also gives a
        ``reason`` (see :func:`_use_claude_reset`).
    """
    if wsl_engine.is_on():
        return {"outcome": "unsupported"}
    if _has_references(cli):
        return {"outcome": "noCredit"}
    if cli == "claude":
        answer = _use_claude_reset(settings, account_id, credit_id)
    elif cli == "codex":
        # The reset runs with the login folder's sign-in, which is the first account.
        answer = {"outcome": use_codex_reset(settings) if account_id == cli_accounts.FIRST else "noCredit"}
    else:
        return {"outcome": "unsupported"}
    if answer["outcome"] == "reset":
        cli_accounts.clear_limit(_ACCOUNT_PROVIDERS[cli], account_id)
    return answer


def read_codex_quota(settings: Settings) -> dict[str, Any]:
    """Read Codex's used percent for each window and its limit resets.

    Local chats use the Mac's own ``codex`` sign-in, so its numbers win over those of the
    account in Skynet's login folder when the two differ.

    Args:
        settings: Settings with the image and state folder.

    Returns:
        The quota document; ``reconnect`` when Codex is signed out, and
        ``unavailable`` when codex cannot answer. A document from the user's own
        ``codex`` has ``host: true``: Local chat can use that sign-in, and runs cannot.
    """
    vm = _codex_quota(*_codex_rate_limits(lambda requests: _codex_requests(settings, requests)))
    binary = find_codex()
    if binary is None:
        return vm
    host = _codex_quota(*_codex_rate_limits(lambda requests: _host_codex_requests(binary, requests)))
    if host["account"]:
        _refresh_codex_account(host["account"]["email"])
    if vm["status"] == "ok" and vm["account"] == host["account"]:
        return vm
    if host["status"] != "ok" and not host["account"]:
        return vm
    # The reset button acts on the login folder's account, so a host read offers none.
    return {**host, "credits": None, "host": True}


def _refresh_codex_account(email: str | None) -> None:
    """Save who is signed in to the Mac's own ``codex`` when that changed outside Skynet, such as in a terminal.

    The token history counts a session by the saved vendor id, so an old id hides the new account's use.

    Args:
        email: The email that the last read gave.
    """
    try:
        account = cli_accounts.find("codex-cli", cli_accounts.FIRST)
        if email and account.email != email and (account.email or account.vendor_id):
            keep_codex_email(account)
    except AccountError as error:
        logger.warning("The Codex account was not refreshed: %s", error.reason)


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
    result = result or {}
    by_id = result.get("rateLimitsByLimitId")
    by_id = by_id if isinstance(by_id, dict) else {}
    # ``rateLimits`` can be the snapshot of one model; the plan's own one has the id "codex".
    limits = by_id.get("codex") or result.get("rateLimits")
    if not isinstance(limits, dict):
        return _quota("unavailable", account=account)
    plan = limits.get("planType") or (account or {}).get("plan")
    windows = _codex_windows(limits, plan)
    models = _codex_credit_limit(limits)
    if not windows and not models and _is_codex_plan(limits) and any(limits.get(key) for key in _CODEX_LIMITS):
        # Codex sent limits that this module cannot read, so an empty "ok" would look like no use.
        return _quota("unknown", account=account)
    resets = result.get("rateLimitResetCredits") if isinstance(result.get("rateLimitResetCredits"), dict) else {}
    expiries = [
        credit["expiresAt"]
        for credit in resets.get("credits") or []
        if isinstance(credit, dict) and credit.get("status") == "available" and _iso(credit.get("expiresAt"))
    ]
    credits = _credits(
        resets_available=resets.get("availableCount"),
        resets_expire_at=_iso(min(expiries)) if expiries else None,
    )
    return _quota("ok", windows, account, models=models, credits=credits)


def _codex_windows(limits: dict[str, Any], plan: Any) -> list[dict[str, Any]]:
    """Map the windows of one Codex limit snapshot, whatever their length is.

    Args:
        limits: The snapshot, with ``primary`` and ``secondary``.
        plan: The account's plan, such as ``plus``.

    Returns:
        One entry for each window name, the most used one when two share a name.
    """
    if not _is_codex_plan(limits):
        return []
    monthly = isinstance(plan, str) and plan.lower() in _CODEX_MONTHLY_PLANS
    found: dict[str, dict[str, Any]] = {}
    for key, usual in (("primary", _MONTH_MINUTES if monthly else 300), ("secondary", _WEEK_MINUTES)):
        entry = limits.get(key)
        if not isinstance(entry, dict):
            continue
        minutes = _number(entry.get("windowDurationMins")) or usual
        name = "month" if minutes >= _MONTH_MINUTES else "7d" if minutes >= _WEEK_MINUTES else "5h"
        _keep_tightest(found, _window(name, entry.get("usedPercent"), _iso(entry.get("resetsAt"))))
    return sorted(found.values(), key=lambda item: _WINDOW_ORDER.index(item["window"]))


def _is_codex_plan(limits: dict[str, Any]) -> bool:
    """Say whether a snapshot is the plan's own one, not the limit of one model.

    Args:
        limits: The snapshot; older Codex versions send no ``limitId``.

    Returns:
        Whether its windows are the plan's windows.
    """
    return limits.get("limitId") in (None, "", "codex")


def _codex_credit_limit(limits: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the monthly credit limit that a workspace gives each member.

    Args:
        limits: The snapshot, with ``individualLimit``.

    Returns:
        One ``models`` entry, because it is not a window of the plan, or none.
    """
    own = limits.get("individualLimit")
    if not _is_codex_plan(limits) or not isinstance(own, dict):
        return []
    remaining = _finite(own.get("remainingPercent"))
    return [] if remaining is None else [_limit(MONTHLY_CREDITS, 100 - remaining, _iso(own.get("resetsAt")))]


def merge_codex_limits(previous: dict[str, Any] | None, update: dict[str, Any]) -> dict[str, Any] | None:
    """Merge a live, partial Codex limit snapshot (T3 ``mergeCodexRateLimits``).

    Args:
        previous: The chat's merged snapshot, or ``None``.
        update: The ``rateLimits`` of ``account/rateLimits/updated``.

    Returns:
        The merged snapshot. The limit of one model never changes the plan's own one.
    """
    if not _is_codex_plan(update):
        return previous
    return {
        **(previous or {}),
        **{key: update[key] for key in ("limitId", "planType", *_CODEX_LIMITS) if key in update},
    }


def _keep_tightest(found: dict[str, dict[str, Any]], entry: dict[str, Any] | None) -> None:
    """Keep a window entry when no entry of its name is more used.

    Args:
        found: The entries by window name; it gets the entry.
        entry: The entry, or ``None``.
    """
    if entry is not None and (
        entry["window"] not in found or entry["used_percent"] > found[entry["window"]]["used_percent"]
    ):
        found[entry["window"]] = entry


def _antigravity_reset(text: Any) -> str | None:
    """Read the reset time of one Antigravity bucket.

    Args:
        text: The ISO time.

    Returns:
        The ISO UTC time, or ``None`` for no time and for the Unix epoch, which agy gives an unused bucket.
    """
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return _iso((found if found.tzinfo else found.replace(tzinfo=UTC)).timestamp())


def parse_antigravity_usage(text: str) -> dict[str, list[dict[str, Any]]] | None:
    """Read the used percent of each bucket from ``agy usage --json`` output.

    Args:
        text: agy's stdout. Text after the JSON object is ignored.

    Returns:
        ``{"windows": [...], "models": [...]}``. The windows come from the Gemini group; each bucket of
        another group is a model limit, such as ``Claude and GPT weekly``. Both lists are empty for a managed
        account, whose limits Google does not report. ``None`` when the output has no usable limit.
    """
    try:
        output, _ = json.JSONDecoder().raw_decode(text.lstrip())
        if output["status"] != "SUCCESS" or output["command"]["name"] != "usage":
            return None
        groups = output["command"]["data"]["groups"]
        if all(group.get("buckets") == [] for group in groups) and any(
            _ANTIGRAVITY_MANAGED.search(str(group.get("description"))) for group in groups
        ):
            return {"windows": [], "models": []}
        windows: dict[str, dict[str, Any]] = {}
        models = []
        for group in groups:
            name = _ANTIGRAVITY_FAMILY.sub(r"\1", (group.get("name") or "").strip())
            for bucket in group.get("buckets") or []:
                family = name or _antigravity_family(bucket["id"])
                window, kind = _ANTIGRAVITY_WINDOWS.get(bucket.get("window"), (None, None))
                left = bucket.get("remaining_fraction")
                if not isinstance(left, int | float):
                    continue
                entry = _window(window or "", (1 - left) * 100, _antigravity_reset(bucket.get("reset_time")))
                if entry is None:
                    continue
                if window and family.lower() == "gemini":
                    _keep_tightest(windows, entry)
                    continue
                label = f"{family} {kind or (bucket.get('name') or '').strip() or 'quota'}"
                rank = {"gemini": 0, "claude and gpt": 1}.get(family.lower(), 2)
                order = (rank, {"session": 0, "weekly": 1}.get(kind or "", 2), str(bucket.get("id")))
                models.append((order, _limit(label, entry["used_percent"], entry["resets_at"])))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not windows and not models:
        return None
    return {
        "windows": sorted(windows.values(), key=lambda item: _WINDOW_ORDER.index(item["window"])),
        "models": [model for _, model in sorted(models, key=lambda item: item[0])],
    }


def _antigravity_family(bucket_id: str) -> str:
    """Name the model family of a bucket whose group has no name.

    Args:
        bucket_id: The bucket's id, such as ``gemini-5h``.

    Returns:
        The family.
    """
    if bucket_id.startswith("gemini-"):
        return "Gemini"
    return "Claude and GPT" if bucket_id.startswith("3p-") else "Antigravity"


def read_antigravity_quota(settings: Settings) -> dict[str, Any]:
    """Read Antigravity's used percent for each window from ``agy usage --json``.

    Args:
        settings: Settings with the state folder, which holds the sign-in of the chats.

    Returns:
        The quota document; ``reconnect`` when no Google account is signed in, ``unknown`` when agy is too old for
        the command, and ``unavailable`` when agy cannot answer or gives no usable limit.
    """
    # An API key and a Cloud project have no account quota.
    if cli_settings.value_for("antigravity", "signInType") not in (None, "oauth-personal", "oauth-business"):
        return _quota("unavailable")
    if not settings.local_state_dir:
        return _quota("unavailable")
    result = antigravity_usage.read_usage(Path(settings.local_state_dir))
    account = _account(result.email, None)
    if result.state != "ok":
        status = {"sign_in": "reconnect", "update": "unknown"}.get(result.state, "unavailable")
        return _quota(status, account=account)
    parsed = parse_antigravity_usage(result.stdout)
    if parsed is None:
        return _quota("unavailable", account=account)
    return _quota("ok", parsed["windows"], account, models=parsed["models"])


def _read_codex_account(account: CliAccount) -> dict[str, Any]:
    """Read the limits of an added Codex account with the user's own ``codex``.

    Args:
        account: The added account.

    Returns:
        The quota document. It has no credits, because the reset acts on the first account.
    """
    binary = find_codex()
    if binary is None:
        return _quota("unavailable")
    generation = cli_accounts.sign_in_generation(account.provider_id, account.id)
    quota = _codex_quota(*_codex_rate_limits(lambda requests: _host_codex_requests(binary, requests, account)))
    if quota.get("account"):
        cli_accounts.keep_email(account.provider_id, account.id, quota["account"]["email"], generation)
    return {**quota, "credits": None}


def _codex_vendor_id(read: dict[str, Any]) -> str:
    """Read OpenAI's id of the signed-in account, which each Codex session file also names.

    Args:
        read: The ``account/read`` result.

    Returns:
        The id, or an empty string when Codex gives none.
    """
    routing = read.get("workspaceRouting")
    vendor_id = routing.get("chatgptAccountId") if isinstance(routing, dict) else None
    return vendor_id if isinstance(vendor_id, str) else ""


def keep_codex_email(account: CliAccount) -> None:
    """Ask the user's own ``codex`` for the email and the id of a signed-in account, and save them with the account.

    ``codex login status`` tells only whether the account is signed in.

    Args:
        account: The account.

    Raises:
        AccountError: ``removed`` when the folder of an added account is gone.
    """
    binary = cli_accounts.find_cli("codex")
    if binary is None:
        return
    added = None if account.id == cli_accounts.FIRST else account
    answers, generation = cli_accounts.read_sign_in(
        account.provider_id,
        account.id,
        lambda: _host_codex_requests(binary, [{"id": 2, "method": "account/read", "params": {}}], added),
    )
    read = answers.get(2, {}).get("result")
    if not isinstance(read, dict):
        # No answer, or a codex too old for this request: the saved email stays.
        return
    info = read.get("account")
    known = _account(info.get("email"), None) if isinstance(info, dict) else None
    email = (known or {}).get("email") or ""
    if vendor_id := _codex_vendor_id(read):
        cli_accounts.keep_vendor_id(account.provider_id, account.id, vendor_id, generation)
    elif email != account.email:
        # Another sign-in without an id must not count under the id of the earlier one.
        cli_accounts.keep_vendor_id(account.provider_id, account.id, "", generation)
    cli_accounts.keep_email(account.provider_id, account.id, email, generation)


def _read_claude_host() -> dict[str, Any]:
    """Read the limits of the Mac's own Claude Code sign-in.

    Returns:
        The quota document, which names the Mac's account also when the read fails.
    """
    quota = _read_claude_account(None)
    if quota["status"] == "reconnect" or quota["account"]:
        return quota
    return {**quota, "account": _mac_claude_account()}


def _ask_claude(process: subprocess.Popen[str], request: str, request_id: str, seconds: float) -> dict[str, Any] | None:
    """Send one control request to a running ``claude`` and wait for its answer.

    Args:
        process: The process, which reads ``stream-json``.
        request: The request line.
        request_id: The ``request_id`` of the request.
        seconds: How long to wait. The process ends when no answer came in that time.

    Returns:
        The answer, or ``None`` for an error or no answer.
    """
    assert process.stdin is not None
    assert process.stdout is not None
    timer = threading.Timer(seconds, _kill_group, (process,))
    timer.start()
    try:
        process.stdin.write(f"{request}\n")
        process.stdin.flush()
        for line in process.stdout:
            if '"control_response"' not in line:
                continue
            try:
                body = json.loads(line).get("response")
            except (ValueError, AttributeError):
                continue
            if isinstance(body, dict) and body.get("request_id") == request_id:
                answer = body.get("response")
                return answer if body.get("subtype") == "success" and isinstance(answer, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        timer.cancel()
    return None


def _claude_probe_account(info: Any) -> tuple[dict[str, str | None] | None, bool]:
    """Read who Claude Code is signed in as from its ``initialize`` answer.

    Args:
        info: The answer's ``account``.

    Returns:
        ``({email, plan} or None, whether Claude Code named any sign-in)``.
    """
    if not isinstance(info, dict):
        return None, False
    plan = info.get("subscriptionType")
    if isinstance(plan, str):
        plan = re.sub(r"^claude\s+", "", plan.strip(), flags=re.IGNORECASE)
    sources = (info.get("tokenSource"), info.get("apiKeySource"))
    provider = info.get("apiProvider")
    named = any(source and source != "none" for source in sources) or provider not in (None, "firstParty")
    account = _account(info.get("email"), plan)
    return account, account is not None or named


def _has_saved_plan(info: Any, env: dict[str, str]) -> bool:
    """Tell whether ``claude`` runs on a subscription whose sign-in is in its folder.

    An API key or a token in the environment is another account than the one in the folder.

    Args:
        info: The ``account`` object of the answer.
        env: The environment of the process.

    Returns:
        Whether the folder's sign-in is the one in use.
    """
    if not isinstance(info, dict) or env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return False
    return bool(info.get("subscriptionType")) and info.get("apiKeySource") in (None, "", "none")


def _read_claude_account(account: CliAccount | None) -> dict[str, Any]:
    """Ask the user's own ``claude`` for the limits of one sign-in, as T3 Code does.

    The session gets no prompt, so it starts no model call. It runs in the environment of a chat,
    so the numbers are those of the account that the chats use. Skynet's own Claude token never
    goes to this process: it would show that token's limits under this account's name.

    Args:
        account: The added account, or ``None`` for the Mac's own sign-in.

    Returns:
        The quota document. It names the account also when only the usage answer fails.
    """
    binary = cli_accounts.find_cli("claude")
    if binary is None:
        return _quota("unavailable")
    account_id = account.id if account else cli_accounts.FIRST
    generation = cli_accounts.sign_in_generation("claude-code", account_id)
    env = _claude_account_env(account_id)
    # An empty folder, so no project setting changes the answer.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        try:
            process = subprocess.Popen(
                [*cli_argv(binary), *CLAUDE_LIST_ARGS],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=folder,
                env=env,
                **new_group_kwargs(),
            )
        except OSError:
            return _quota("unavailable")
        usage = None
        with _account_process(account, process, generation):
            try:
                ready = _ask_claude(process, CLAUDE_INITIALIZE, "models", _CLAUDE_USAGE_TIMEOUT_SECONDS)
                if ready is not None:
                    usage = _ask_claude(process, _CLAUDE_GET_USAGE, "usage", _CLAUDE_ANSWER_SECONDS)
            finally:
                _kill_group(process)
                with contextlib.suppress(OSError):
                    process.communicate()
    # A sign-out stopped this read, so no other command may touch the folder now.
    if process in _stopped_reads:
        return _quota("unavailable")
    info = ready.get("account") if ready else None
    who, signed_in = _claude_probe_account(info)
    quota = {**parse_claude_limits(usage), "account": who}
    if quota["windows"] or quota["models"]:
        if _has_saved_plan(info, env):
            quota["credits"] = claude_reset_credits.read_credits(env, lambda: _claude_version(binary))
        return quota
    if signed_in or (account is None and ready is None):
        return quota
    # An added account has its own sign-in check, and only its clear answer asks for a new sign-in.
    if account is None or cli_accounts.signed_in("claude-code", account_id) is False:
        return _quota("reconnect")
    return _quota("unavailable")


def parse_droid_limits(answer: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the windows from Factory's answer. The service is not documented, so a part that does not parse is left out.

    Args:
        answer: The JSON answer.

    Returns:
        The windows of the plan, and one row for each window of the cheaper Droid Core pool. A full Droid
        Core pool does not stop the other models, so it must not be one of the windows.
    """
    limits = answer.get("limits") if isinstance(answer, dict) else None
    pools = limits if isinstance(limits, dict) else {}
    windows: list[dict[str, Any]] = []
    core: list[dict[str, Any]] = []
    for key, window, word in _DROID_WINDOWS:
        for pool in ("standard", "core"):
            entries = pools.get(pool)
            entry = entries.get(key) if isinstance(entries, dict) else None
            if not isinstance(entry, dict) or (used := _finite(entry.get("usedPercent"))) is None:
                continue
            # No end time: the window starts with the next message.
            resets_at = _iso_time(entry.get("windowEnd"))
            if pool == "core":
                core.append(_limit(f"Droid Core {word}", used, resets_at))
            elif (row := _window(window, used, resets_at)) is not None:
                windows.append(row)
    return windows, core


def _read_droid(account_id: str) -> dict[str, Any]:
    """Read the limits of one Droid account with its own sign-in.

    Args:
        account_id: The account.

    Returns:
        The quota document: ``reconnect`` without a sign-in, and ``unavailable`` when the sign-in is too old,
        as only Droid can renew it.

    Raises:
        AccountError: ``removed`` when the folder of an added account is gone.
    """
    first = account_id == cli_accounts.FIRST
    home = Path.home() if first else cli_accounts.folder(cli_accounts.DROID, account_id)
    generation = cli_accounts.sign_in_generation(cli_accounts.DROID, account_id)
    try:
        sign_in = droid_credentials.read_sign_in(home)
    except LoginFolderError:
        return _quota("unavailable")
    if sign_in is None:
        return _quota("reconnect")
    account = _account(sign_in.email, None)
    if account:
        cli_accounts.keep_email(cli_accounts.DROID, account_id, sign_in.email, generation)
    if sign_in.expires_at is not None and sign_in.expires_at <= time.time():
        return _quota("unavailable", account=account)
    try:
        windows, core = parse_droid_limits(droid_usage.read_limits(sign_in.access_token))
    except droid_usage.DroidSignInRefusedError:
        return _quota("unavailable", account=account)
    return _quota("ok" if windows else "unavailable", windows, account, models=core if windows else None)


def read_droid_quota(settings: Settings) -> dict[str, Any]:
    """Read the limits of the first Droid account, which is the user's own sign-in.

    Args:
        settings: Application settings, which this read does not need.

    Returns:
        The quota document.
    """
    del settings
    return _read_droid(cli_accounts.FIRST)


def _read_account(cli: str, account: CliAccount) -> dict[str, Any]:
    """Read the limits of one added account.

    Args:
        cli: ``claude``, ``codex`` or ``droid``.
        account: The added account.

    Returns:
        The quota document; ``unavailable`` when the account went away during the read.
    """
    try:
        if cli == "droid":
            return _read_droid(account.id)
        return _read_claude_account(account) if cli == "claude" else _read_codex_account(account)
    except AccountError:
        return _quota("unavailable")


def _cached_quota(cli: str, reader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Return one CLI's cached quota, or read it once and cache it.

    An ``unavailable`` or ``unknown`` read keeps the last good quota of the same account, as
    T3 Code does: a CLI that fails one read often answers the next. The limits that passed
    their reset time go away, because their numbers are no longer true.

    Args:
        cli: The CLI id.
        reader: Reads that CLI's quota.

    Returns:
        The quota document.
    """
    with _read_locks.setdefault(cli, threading.Lock()):
        with _cache_lock:
            cached = _cache.get(cli)
            generation = _cache_generation
        if cached is not None and time.monotonic() - cached[0] < _CACHE_SECONDS:
            return cached[1]
        started = time.monotonic()
        quota = reader()
        now = time.monotonic()
        with _cache_lock:
            if generation != _cache_generation:
                return quota
            if quota["status"] == "ok":
                newer = [entry for at, entry in _chat_limits.pop(cli, {}).values() if at > started]
                quota = _with_limits(quota, newer)
                _last_good[cli] = (now, quota)
            elif quota["status"] == "reconnect":
                _last_good.pop(cli, None)
            else:
                good = _last_good.get(cli)
                if good is not None and _same_account(quota, good[1]):
                    kept = _without_passed(good[1])
                    if kept["windows"] or kept["models"]:
                        quota = kept
                        _last_good[cli] = (good[0], kept)
                else:
                    _last_good.pop(cli, None)
            _cache[cli] = (now, quota)
        return quota


def _same_account(quota: dict[str, Any], good: dict[str, Any]) -> bool:
    """Tell whether a failed read can be of the same account as the last good one.

    The user can sign in to another account outside Skynet.

    Args:
        quota: The quota of the failed read.
        good: The last good quota.

    Returns:
        ``False`` only when both name an account and the emails differ.
    """
    now, then = quota.get("account"), good.get("account")
    return not now or not then or now["email"] == then["email"]


def _without_passed(quota: dict[str, Any]) -> dict[str, Any]:
    """Remove the windows and model limits that passed their reset time.

    Args:
        quota: A quota document.

    Returns:
        The same document when no reset time passed, else a copy with the other limits.
    """
    now = datetime.now(UTC)

    def current(item: dict[str, Any]) -> bool:
        """Tell whether a limit has no reset time or one that is still to come."""
        try:
            return item.get("resets_at") is None or datetime.fromisoformat(item["resets_at"]) > now
        except (ValueError, TypeError):
            # TypeError: a reset time with no time zone cannot be compared with an aware ``now``.
            return True

    kept = {key: [item for item in quota.get(key, []) if current(item)] for key in ("windows", "models")}
    if all(len(kept[key]) == len(quota.get(key, [])) for key in kept):
        return quota
    return {**quota, **kept}


def _with_limits(quota: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Put newer limits into a quota (T3 ``applyUsageLimitsUpdate``).

    Args:
        quota: A quota document.
        entries: ``windows`` or ``models`` entries; one with no reset time keeps the old time.

    Returns:
        The quota with the entries, or the same document when nothing changed.
    """
    # A sign-in with no plan limits has none to update.
    if not entries or (quota["status"] == "ok" and not quota["windows"] and not quota["models"]):
        return quota
    merged = {key: list(quota[key]) for key in ("windows", "models")}
    for entry in entries:
        key, name = ("windows", "window") if "window" in entry else ("models", "name")
        rows = merged[key]
        at = next((index for index, row in enumerate(rows) if row[name] == entry[name]), None)
        if at is None:
            rows.append(entry)
        else:
            rows[at] = {**entry, "resets_at": entry["resets_at"] or rows[at]["resets_at"]}
    merged["windows"].sort(key=lambda row: _WINDOW_ORDER.index(row["window"]))
    if merged["windows"] == quota["windows"] and merged["models"] == quota["models"]:
        return quota
    return {**quota, **merged, "status": "ok"}


def note_claude_limit(account_id: str, info: dict[str, Any], overage_model: str | None) -> None:
    """Show the limit that a running chat reported in the usage bars at once.

    Args:
        account_id: The account that the chat uses.
        info: The ``rate_limit_info`` of a ``rate_limit_event``.
        overage_model: The model that the ``seven_day_overage_included`` window counts, when known.
    """
    kind, used = info.get("rateLimitType"), _finite(info.get("utilization"))
    if used is None:
        return
    resets = _finite(info.get("resetsAt"))
    resets_at = _iso(resets) if resets is not None and resets > 0 else None
    entry = _limit(overage_model or "", used * 100, resets_at)
    if kind in _CLAUDE_WINDOWS:
        del entry["name"]
        entry = {"window": _CLAUDE_WINDOWS[kind], **entry}
    elif kind != "seven_day_overage_included" or not overage_model:
        return
    _note_limits("claude-code", account_id, [entry])


def note_claude_usage(account_id: str, usage: dict[str, Any]) -> None:
    """Show the limits that a chat's own ``get_usage`` answer gave in the usage bars at once.

    Args:
        account_id: The account that the chat uses.
        usage: The answer's ``response``.
    """
    quota = parse_claude_limits(usage)
    _note_limits("claude-code", account_id, [*quota["windows"], *quota["models"]])


def note_codex_limits(account_id: str, snapshot: dict[str, Any], previous: dict[str, Any] | None) -> None:
    """Show the limits that a running Codex chat reported in the usage bars at once.

    Args:
        account_id: The account that the chat uses.
        snapshot: The chat's merged snapshot (:func:`merge_codex_limits`).
        previous: The merged snapshot before this one. Codex repeats old limits with each
            message, so only a limit that changed can replace a newer read.
    """

    def entries(limits: dict[str, Any]) -> list[dict[str, Any]]:
        """List the limits of one snapshot.

        Args:
            limits: The snapshot.

        Returns:
            Its ``windows`` and ``models`` entries.
        """
        return [*_codex_windows(limits, limits.get("planType")), *_codex_credit_limit(limits)]

    old = entries(previous) if previous else []
    _note_limits("codex-cli", account_id, [entry for entry in entries(snapshot) if entry not in old])


def _note_limits(provider_id: str, account_id: str, entries: list[dict[str, Any]]) -> None:
    """Keep the limits of a chat for the bars, and for a read that runs now.

    Args:
        provider_id: The chat's provider.
        account_id: The account that the chat uses.
        entries: ``windows`` or ``models`` entries.
    """
    key = _account_key(provider_id, account_id)
    with _cache_lock:
        now = time.monotonic()
        for entry in entries:
            name = ("window", entry["window"]) if "window" in entry else ("name", entry["name"])
            _chat_limits.setdefault(key, {})[name] = (now, entry)
        cached = _cache.get(key)
        if cached is None or cached[1]["status"] == "reconnect":
            return
        quota = _with_limits(cached[1], entries)
        if quota is not cached[1]:
            good = _last_good.get(key)
            _cache[key] = (cached[0], quota)
            _last_good[key] = (good[0] if good and good[1] is cached[1] else now, quota)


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


def _read_all(readers: Mapping[str, Callable[[], dict[str, Any]]], wait_seconds: float) -> dict[str, dict[str, Any]]:
    """Read several quotas at the same time, at most one read for each key.

    Args:
        readers: The read of each cache key.
        wait_seconds: How long to wait for the reads before an answer.

    Returns:
        The quota of each key. A read that still runs gives the last served quota, or
        ``loading`` when there is none, with ``refreshing: true``. A CLI with a variable in the
        user's password manager gives ``unavailable``.
    """
    hidden = {key for key in readers if _has_references(key)}
    futures: dict[str, Future[dict[str, Any]]] = {}
    with _cache_lock:
        for key, reader in readers.items():
            if key in hidden:
                continue
            future = _reads.get(key)
            if future is None or future.done():
                future = _start_read(key, reader)
                _reads[key] = future
            futures[key] = future
    wait(futures.values(), timeout=wait_seconds)
    quotas = {key: _quota("unavailable") for key in hidden}
    for key, future in futures.items():
        if future.done():
            quotas[key] = future.result()
            continue
        with _cache_lock:
            cached = _cache.get(key)
        quotas[key] = {**(cached[1] if cached is not None else _quota("loading")), "refreshing": True}
    return quotas


def _read_shown(readers: Mapping[str, Callable[[], dict[str, Any]]], wait_seconds: float) -> dict[str, dict[str, Any]]:
    """Read the quotas that the usage page shows.

    With the engine in WSL the chats use the CLIs of the Linux system, and these readers ask those of Windows.
    The page then fills the quotas from the engine.

    Args:
        readers: The reader of each quota by its cache key.
        wait_seconds: How long to wait for the reads before an answer.

    Returns:
        The quotas by cache key; ``unavailable`` with the engine in WSL.
    """
    if wsl_engine.is_on():
        return {key: _quota("unavailable") for key in readers}
    return _read_all(readers, wait_seconds)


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
    return _read_shown({cli: readers[cli] for cli in CLI_IDS}, wait_seconds)


def read_first_droid_quota(settings: Settings, *, wait_seconds: float = _WAIT_SECONDS) -> dict[str, Any]:
    """Read the limits of the first Droid account, with the caching of :func:`read_cli_quotas`.

    Droid is an agent that the user adds, so it is not one of :data:`CLI_IDS`.

    Args:
        settings: Application settings.
        wait_seconds: How long to wait for the read before an answer.

    Returns:
        The quota document.
    """
    return _read_shown({"droid": partial(read_droid_quota, settings)}, wait_seconds)["droid"]


def read_account_quotas(*, wait_seconds: float = _WAIT_SECONDS) -> dict[str, dict[str, Any]]:
    """Read the limits of every account that the user added, with the caching of :func:`read_cli_quotas`.

    :func:`read_cli_quotas` has the limits of each CLI's first account, so the answer has only its label.

    Args:
        wait_seconds: How long to wait for the reads before an answer.

    Returns:
        ``{account_name, order, accounts: [{id, name, quota}]}`` for ``claude``, ``codex`` and ``droid``.
        ``order`` has the ids of all accounts in the order of the account list. ``account_name`` and ``name`` come
        from :func:`account_name`. A list that cannot be read gives no accounts, so the first account
        still shows.
    """
    try:
        ordered = {cli: cli_accounts.accounts(provider_id) for cli, provider_id in _ACCOUNT_PROVIDERS.items()}
    except AccountError as error:
        logger.warning("The usage of the added accounts does not show: %s", error.reason)
        return {cli: {"account_name": "", "order": [], "accounts": []} for cli in _ACCOUNT_PROVIDERS}
    # The first account leads here, as the caller reads its quota apart from the added ones.
    listed = {cli: sorted(rows, key=lambda row: row.id != cli_accounts.FIRST) for cli, rows in ordered.items()}
    quotas = _read_shown(
        {
            _account_key(account.provider_id, account.id): partial(_read_account, cli, account)
            for cli, (_, *added) in listed.items()
            for account in added
        },
        wait_seconds,
    )
    return {
        cli: {
            "account_name": account_name(first),
            "order": [account.id for account in ordered[cli]],
            "accounts": [
                {
                    "id": account.id,
                    "name": account_name(account),
                    "quota": quotas[_account_key(account.provider_id, account.id)],
                }
                for account in added
            ],
        }
        for cli, (first, *added) in listed.items()
    }


def _used_up(quota: dict[str, Any]) -> bool | None:
    """Tell whether a quota has nothing left for any model.

    Args:
        quota: A quota document.

    Returns:
        ``True`` when a window of the whole plan is full and no monthly spend can carry on, ``False``
        when usage is left, and ``None`` when the quota does not say.
    """
    if quota["status"] != "ok":
        return None
    current = _without_passed(quota)
    if not current["windows"]:
        # A window that passed its reset time is empty again, and a sign-in with no plan limits has none.
        return False
    if all(row["used_percent"] < 100 for row in current["windows"]):
        return False
    return not any(row["name"] == MONTHLY_SPEND and row["used_percent"] < 100 for row in current["models"])


def used_up_accounts(
    settings: Settings, accounts: list[CliAccount], *, wait_seconds: float = _WAIT_SECONDS
) -> dict[str, bool | None]:
    """Tell which accounts of one CLI have no quota left, with the caching of :func:`read_cli_quotas`.

    A message waits for this, so a read that is not done answers from the last served quota.

    Args:
        settings: Application settings.
        accounts: The accounts to read, all of one CLI.
        wait_seconds: How long to wait for the reads before an answer.

    Returns:
        For each account id whether its quota is used up, or ``None`` when that is not known.
        Skynet cannot read the quota of Pi, OpenCode and fx, so theirs is never known. The same is true of
        Antigravity: ``agy usage`` ignores the account's folder, so its answer is never about an added account.
    """
    clis = {provider_id: cli for cli, provider_id in _ACCOUNT_PROVIDERS.items()}
    first = {"claude": read_claude_quota, "codex": read_codex_quota, "droid": read_droid_quota}
    readers: dict[str, Callable[[], dict[str, Any]]] = {}
    for account in accounts:
        cli = clis.get(account.provider_id)
        if cli is not None:
            readers[_account_key(account.provider_id, account.id)] = (
                partial(first[cli], settings)
                if account.id == cli_accounts.FIRST
                else partial(_read_account, cli, account)
            )
    try:
        quotas = _read_all(readers, wait_seconds) if readers else {}
    except Exception:
        # The check only helps a message, so a failed read must not stop it.
        logger.exception("Could not read the quota of the CLI accounts")
        quotas = {}
    answers: dict[str, bool | None] = {}
    for account in accounts:
        quota = quotas.get(_account_key(account.provider_id, account.id))
        answers[account.id] = None if quota is None else _used_up(quota)
    return answers


def cached_account(provider_id: str, account_id: str) -> dict[str, str | None] | None:
    """Return a CLI account's email and plan from its last quota read, without starting a CLI.

    Args:
        provider_id: The CLI's chat provider.
        account_id: The account.

    Returns:
        ``{email, plan}``, or ``None`` when no read gave them.
    """
    key = _account_key(provider_id, account_id)
    with _cache_lock:
        for cache in (_cache, _last_good):
            kept = cache.get(key)
            if kept is not None and kept[1].get("account"):
                return kept[1]["account"]
    return None


def account_name(account: CliAccount) -> str:
    """Return what the app shows for an account, in Settings and in the usage panel.

    Args:
        account: The account.

    Returns:
        The email of its sign-in, else a name from an older Skynet, else an empty string.
    """
    if not account.email and account.provider_id == "claude-code" and account.id == cli_accounts.FIRST:
        # The sign-in made in Skynet: only the read of its limits names its email.
        known = cached_account(account.provider_id, account.id) or {}
        return known.get("email") or account.name
    return account.label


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
        _chat_limits.clear()
        _reads.clear()


# cli_login_folders cannot import this module (it is imported here), so it calls this hook instead.
login_change_listeners.append(clear_quota_cache)


def _forget_account(provider_id: str, account_id: str) -> None:
    """Forget an account's quota and stop each read of an added account, because the sign-in changes.

    Args:
        provider_id: The provider.
        account_id: The account.
    """
    global _cache_generation
    key = _account_key(provider_id, account_id)
    with _cache_lock:
        _cache_generation += 1
        for kept in (_cache, _last_good, _chat_limits, _reads):
            kept.pop(key, None)
        for process in _account_processes.get(key, ()):
            if process.returncode is None:
                _stopped_reads.add(process)
                _kill_group(process)


cli_accounts.login_change_listeners.append(_forget_account)
