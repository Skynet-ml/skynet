"""Usage of the providers the user added in Add provider, for the Mac app's Usage tab.

Claude Code, Codex and Antigravity have their own quota reads in :mod:`core.local.cli_quota`. Every
other added provider gets an entry here: its token log key, when Skynet reads its logs, and its plan
limits, when the provider has a plan with limits and a way to read them:

* OpenCode Zen/Go: the usage endpoint, with OpenCode's own stored key. Skynet reads that key only
  after the user allows it in the Usage tab (stored in ``usage-access.json``).
* Cursor: the dashboard usage endpoint, with ``CURSOR_AUTH_TOKEN`` or ``CURSOR_API_KEY``. Skynet sends
  that token only after the user allows it in the Usage tab, as for OpenCode.
* Copilot: the quota that its CLI's headless server reports, with the CLI's own sign-in.
* Muse: the last ``usage/changed`` push of a Muse chat in this backend process.
* Every CLI in :data:`core.local.plan_usage.READERS`: the usage that the CLI itself reports.
* Every CLI in :data:`core.local.plan_usage_oauth.READERS` and :data:`core.local.plan_usage_keys.READERS`:
  the vendor's usage endpoint, with the CLI's own saved sign-in. Skynet reads that sign-in only after the
  user allows it in the Usage tab. Kilo is in two tables: its balance needs no allow, its Kilo Pass does.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, cast

import requests

from core.config import settings
from core.local import cli_accounts, cli_quota, cli_settings, plan_usage, plan_usage_keys, plan_usage_oauth, wsl_engine
from core.local.chat_providers import muse, provider_choices, registry
from core.local.claude_code import cli_argv, find_cli, search_path
from core.local.cli_probe import cli_env
from core.platform_compat import kill_tree, new_group_kwargs

logger = logging.getLogger(__name__)

# These have their own quota reads and their own slider options.
_QUOTA_CLIS = frozenset({"claude-code", "codex-cli", "antigravity"})
# The provider key in the local token report (``cli_token_usage.PROVIDERS``) of each provider id.
_USAGE_KEYS = {
    "opencode": "opencode",
    "acp:opencode": "opencode",
    "acp:opencode-v2": "opencode",
    "pi": "pi",
    "acp:pi-acp": "pi",
    "muse": "muse",
    # The Cursor agent is Grok Build, whose own logs are in ``~/.grok``.
    "acp:cursor": "grok",
}
_OPENCODE_IDS = frozenset({"opencode", "acp:opencode", "acp:opencode-v2"})
_CURSOR_IDS = frozenset({"acp:cursor"})
_MUSE_IDS = frozenset({"muse"})
_COPILOT_IDS = frozenset({"copilot"})
_SIGN_IN_READERS = {**plan_usage_oauth.READERS, **plan_usage_keys.READERS}
# These CLIs renew their saved sign-in when they run. The other ones have a fixed key or a session that only ends.
_RENEWED_BY_CLI = frozenset(plan_usage_oauth.READERS) | {"acp:bob"}
# These readers send a credential that the user gave another program, so they need the user's allow.
_NEEDS_ACCESS = _OPENCODE_IDS | _CURSOR_IDS | frozenset(_SIGN_IN_READERS)

_OPENCODE_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
_OPENCODE_CONSOLE = "https://opencode.ai/console"
_CURSOR_ENDPOINT = "https://api2.cursor.sh"
_OPENCODE_TIMEOUT_SECONDS = 5.0
_CURSOR_TIMEOUT_SECONDS = 10.0
_COPILOT_TIMEOUT_SECONDS = 20.0
# The row of Copilot's chat quota; the interface translates this name.
COPILOT_CHAT = "Monthly chat"
_CACHE_SECONDS = 180.0
_ACCESS_FILE = "usage-access.json"

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_read_locks: dict[str, threading.Lock] = {}
_access_lock = threading.Lock()


def _quota(status: str, windows: list[dict[str, Any] | None] | None = None, **extra: Any) -> dict[str, Any]:
    """Build a provider quota in the same shape as a CLI quota.

    Args:
        status: ``ok``, ``none`` (no limits to show), ``needs_access`` (the user must allow the read)
            or ``unavailable`` (the read failed).
        windows: The limit windows; ``None`` entries are left out.
        **extra: ``models`` for limits that cover only part of the plan.

    Returns:
        ``{status, windows, account, models, credits}``.
    """
    return cli_quota._quota(status, [w for w in windows or [] if w], None, models=extra.get("models"))


def _ms_iso(value: Any) -> str | None:
    """Turn epoch milliseconds into an ISO UTC time.

    Args:
        value: Milliseconds, as a number or a numeric string.

    Returns:
        The ISO time, or ``None`` when the value is not a number.
    """
    try:
        return cli_quota._iso(float(value) / 1000)
    except (TypeError, ValueError):
        return None


def _access_path() -> Path | None:
    """Return the usage-access file next to the provider choices.

    Returns:
        The file, or ``None`` outside the Mac app.
    """
    if not settings.local_state_dir:
        return None
    return provider_choices.choices_path(settings.local_state_dir).parent / _ACCESS_FILE


def allowed() -> set[str]:
    """Return the provider ids whose usage read the user allowed.

    Returns:
        The ids; empty when the file is missing or unreadable.
    """
    path = _access_path()
    if path is None:
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    ids = data.get("allowed") if isinstance(data, dict) else None
    return {item for item in ids if isinstance(item, str)} if isinstance(ids, list) else set()


def allow(provider_id: str) -> bool:
    """Record that the user allows the usage read of one provider.

    Args:
        provider_id: The provider id.

    Returns:
        ``False`` when the provider needs no allow or the app has no state folder.
    """
    path = _access_path()
    if path is None or provider_id not in _NEEDS_ACCESS:
        return False
    with _access_lock:
        ids = allowed() | {provider_id}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"allowed": sorted(ids)}), encoding="utf-8")
        tmp.replace(path)
    with _cache_lock:
        _cache.pop(provider_id, None)
    return True


def _opencode_keys() -> list[str]:
    """Collect the keys that can hold a Go plan, in the order OpenCode prefers them (T3 ``readOpenCodeGoUsageLimits``).

    Returns:
        The distinct keys: the Console key, the environment key when OpenCode connects Go through it,
        the stored Go key, then the Go key of ``auth.json`` or else the environment key.

    Raises:
        OSError: ``auth.json`` exists but cannot be read.
        ValueError: ``auth.json`` or ``OPENCODE_AUTH_CONTENT`` is no JSON.
        TypeError: It is JSON, but no object.
    """
    # Skynet starts OpenCode with the variables that the user saved for it.
    env = {**cli_env(), **cli_settings.user_env("opencode")}
    data_dir = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode"
    inline = env.get("OPENCODE_AUTH_CONTENT")
    try:
        auth = json.loads(inline or (data_dir / "auth.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        auth = {}
    if not isinstance(auth, dict):
        raise TypeError("auth.json holds no object")
    env_key = env.get("OPENCODE_API_KEY", "").strip()
    entry = auth.get("opencode-go")
    has_go = isinstance(entry, dict) and entry.get("type") == "api" and isinstance(entry.get("key"), str)
    go_key = entry["key"].strip() if has_go else env_key
    # Inline sign-in data replaces the local credentials, also the Console connection.
    file = env.get("OPENCODE_DB") or "opencode.db"
    reads_db = not inline and file != ":memory:"
    # OpenCode reads a relative path from its data folder; an absolute one replaces it.
    console = _opencode_db_key(data_dir / file, "opencode") if reads_db else ""
    stored_go = _opencode_db_key(data_dir / file, "opencode-go") if reads_db else ""
    # Any Console row, even an inactive one, stops OpenCode from using the environment key there.
    first_env = env_key if stored_go and console is None else ""
    return list(dict.fromkeys(key for key in (console, first_env, stored_go, go_key) if key))


def _opencode_db_key(db: Path, integration: str) -> str | None:
    """Read the selected key of one integration from OpenCode's database, read-only.

    Args:
        db: The ``opencode.db`` file.
        integration: ``opencode`` (the Console) or ``opencode-go``.

    Returns:
        The key, ``None`` with no row, or ``""`` when the row or the file gives no usable key. The
        row is selected before its value is read, so a sign-in of another kind or for another server
        never falls through to an older account.
    """
    try:
        with contextlib.closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.1)) as conn:
            row = conn.execute(
                "SELECT value, active FROM credential WHERE integration_id = ? "
                "ORDER BY active IS NOT 0 DESC, active DESC, time_created DESC, id DESC LIMIT 1",
                (integration,),
            ).fetchone()
        if row is None:
            return None
        value = json.loads(row[0]) if row[1] != 0 and isinstance(row[0], str) else None
    except (sqlite3.Error, ValueError):
        return ""
    if not isinstance(value, dict) or value.get("type") != "key" or not isinstance(value.get("key"), str):
        return ""
    metadata = value.get("metadata")
    server = metadata.get("server") if isinstance(metadata, dict) else None
    # A key for another server would leak to opencode.ai if Skynet sent it there.
    if isinstance(server, str) and server.rstrip("/") != _OPENCODE_CONSOLE:
        return ""
    return value["key"].strip()


def _opencode_quota() -> dict[str, Any]:
    """Read OpenCode Go's rolling, weekly and monthly limits.

    Returns:
        The quota; ``none`` with no key or no Go plan.
    """
    try:
        keys = _opencode_keys()
    except (OSError, ValueError, TypeError):
        return _quota("unavailable")
    if not keys:
        return _quota("none")
    deadline = time.monotonic() + _OPENCODE_TIMEOUT_SECONDS
    try:
        for key in keys:
            response = requests.get(
                _OPENCODE_USAGE_URL,
                headers={"Authorization": f"Bearer {key}"},
                timeout=max(0.1, deadline - time.monotonic()),
            )
            if response.status_code not in (401, 403):
                break
        # A valid Zen key can exist without a Go plan.
        if response.status_code == 403:
            return _quota("none")
        if not response.ok:
            return _quota("unavailable")
        usage = response.json()["usage"]
        windows = [
            cli_quota._window(name, usage[part]["percent"], cli_quota._iso(_epoch(usage[part]["resetsAt"])))
            for name, part in (("5h", "rolling"), ("7d", "weekly"), ("month", "monthly"))
        ]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return _quota("unavailable")
    return _quota("ok", windows) if all(windows) else _quota("unavailable")


def _epoch(text: Any) -> float:
    """Turn an ISO time into epoch seconds.

    Args:
        text: The ISO time; one without a zone is UTC.

    Returns:
        The seconds.

    Raises:
        ValueError: The text is no time.
        TypeError: The value is no text.
    """
    moment = datetime.fromisoformat(text)
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _cursor_token(env: Mapping[str, str], endpoint: str) -> str | None:
    """Return a Cursor access token from the environment.

    Args:
        env: The variables that Cursor starts with.
        endpoint: The Cursor endpoint in use.

    Returns:
        ``CURSOR_AUTH_TOKEN``, or ``CURSOR_API_KEY`` exchanged for a token, or ``None``. The exchange
        works only with Cursor's own endpoint.

    Raises:
        requests.RequestException: The key exchange failed.
        ValueError: The exchange gave no token.
    """
    if token := env.get("CURSOR_AUTH_TOKEN", "").strip():
        return token
    api_key = env.get("CURSOR_API_KEY", "").strip()
    if not api_key or endpoint != _CURSOR_ENDPOINT:
        return None
    response = requests.post(
        f"{_CURSOR_ENDPOINT}/auth/exchange_user_api_key",
        headers={"Authorization": f"Bearer {api_key}"},
        json={},
        timeout=_CURSOR_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    token = (response.json() or {}).get("accessToken")
    if not isinstance(token, str) or not token:
        raise ValueError("no access token")
    return token


def _cursor_quota() -> dict[str, Any]:
    """Read Cursor's plan use in the current billing cycle.

    Returns:
        The quota: the total as a monthly window, and the Auto and API parts as model rows. A part
        shows also when Cursor sends no total.
    """
    # Skynet starts Grok Build with its sign-in key and the variables that the user saved for it.
    env = {
        **cli_env(),
        **cli_settings.keys_env("acp:cursor"),
        **cli_settings.user_env("acp:cursor"),
    }
    endpoint = (env.get("CURSOR_API_ENDPOINT", "").strip() or _CURSOR_ENDPOINT).removesuffix("/")
    deadline = time.monotonic() + _CURSOR_TIMEOUT_SECONDS
    try:
        token = _cursor_token(env, endpoint)
        if token is None:
            return _quota("none")
        response = requests.post(
            f"{endpoint}/aiserver.v1.DashboardService/GetCurrentPeriodUsage",
            headers={
                "Authorization": f"Bearer {token}",
                "connect-protocol-version": "1",
                "x-cursor-client-type": "cli",
            },
            json={},
            timeout=max(0.1, deadline - time.monotonic()),
        )
        response.raise_for_status()
        data = response.json() or {}
        plan = data.get("planUsage") or {}
        resets = _ms_iso(data.get("billingCycleEnd"))
        window = cli_quota._window("month", plan.get("totalPercentUsed"), resets)
        models = [
            {"name": name, "used_percent": item["used_percent"], "resets_at": resets}
            for name, key in (("Auto", "autoPercentUsed"), ("API", "apiPercentUsed"))
            if (item := cli_quota._window("month", plan.get(key), resets))
        ]
    except (requests.RequestException, ValueError, AttributeError):
        return _quota("unavailable")
    return _quota("ok", [window], models=models) if window or models else _quota("none")


def _copilot_answers() -> dict[int, Any]:
    """Ask the Copilot CLI's headless server for the account's quota, as T3 does through Copilot's SDK.

    The CLI uses its own sign-in, so Skynet reads no credential.

    Returns:
        The ``result`` by request id: 2 is ``account.getQuota``, 3 is ``account.getCurrentAuth``. An
        answer that failed or came too late is missing.

    Raises:
        OSError: The CLI did not start.
    """
    env = {**cli_env(), **cli_settings.user_env("copilot"), "PATH": search_path()}
    program = cli_settings.own_program("copilot") or find_cli("copilot")
    if program is None:
        return {}
    answers: dict[int, Any] = {}
    process = subprocess.Popen(
        [*cli_argv(program), "--headless", "--no-auto-update", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        cwd=Path.home(),
        **new_group_kwargs(),
    )
    stdin, stdout = cast("IO[bytes]", process.stdin), cast("IO[bytes]", process.stdout)
    timer = threading.Timer(_COPILOT_TIMEOUT_SECONDS, kill_tree, (process,))
    timer.daemon = True
    timer.start()
    try:
        for batch in (((1, "connect"),), ((2, "account.getQuota"), (3, "account.getCurrentAuth"))):
            for request_id, method in batch:
                body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": {}}).encode()
                stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
            stdin.flush()
            waiting = {request_id for request_id, _ in batch}
            while waiting:
                message = _read_frame(stdout)
                if message is None:
                    return answers
                # A request of the server can have the same id as one of ours.
                if "method" in message or message.get("id") not in waiting:
                    continue
                waiting.discard(message["id"])
                if "result" in message:
                    answers[message["id"]] = message["result"]
    except (BrokenPipeError, ValueError, TypeError):
        logger.info("The Copilot usage read ended early")
    finally:
        timer.cancel()
        # A collected process can give its id to another program.
        if process.returncode is None:
            kill_tree(process)
            process.wait()
        for pipe in (stdin, stdout):
            with contextlib.suppress(OSError):
                pipe.close()
    return answers


def _read_frame(stream: IO[bytes]) -> dict[str, Any] | None:
    """Read one ``Content-Length`` framed JSON-RPC message.

    Args:
        stream: The CLI's output.

    Returns:
        The message, or ``None`` at the end of the output.

    Raises:
        ValueError: The output is no such message.
        TypeError: The message is no object.
    """
    length = None
    while (line := stream.readline()) not in (b"\r\n", b"\n"):
        if not line:
            return None
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    if length is None:
        raise ValueError("a message without a length")
    message = json.loads(stream.read(length))
    if not isinstance(message, dict):
        raise TypeError("a message that is no object")
    return message


def _copilot_quota() -> dict[str, Any]:
    """Read Copilot's monthly premium and chat limits (T3 ``copilotUsageLimits``).

    Returns:
        The quota; ``none`` when the plan has no limit, and when Copilot gives no quota.
    """
    try:
        answers = _copilot_answers()
    except OSError:
        return _quota("none")
    snapshots = _dict(_dict(answers.get(2)).get("quotaSnapshots"))
    user = _dict(_dict(_dict(answers.get(3)).get("authInfo")).get("copilotUser"))
    account_reset = user.get("quota_reset_date_utc") or user.get("quota_reset_date")
    rows: dict[str, dict[str, Any] | None] = {}
    for name in ("premium_interactions", "chat"):
        found = _dict(snapshots.get(name))
        left = found.get("remainingPercentage")
        # A plan that includes none of these would show as used up.
        if (
            not isinstance(left, int | float)
            or found.get("isUnlimitedEntitlement")
            or found.get("entitlementRequests") == 0
        ):
            continue
        # Older CLIs put the time of the read in resetDate.
        resets = next((iso for iso in map(_later_iso, (found.get("resetDate"), account_reset)) if iso), None)
        rows[name] = cli_quota._window("month", 100 - left, resets)
    if not any(rows.values()):
        return _quota("none")
    chat = rows.get("chat")
    models = [{"name": COPILOT_CHAT, **{key: chat[key] for key in ("used_percent", "resets_at")}}] if chat else []
    return _quota("ok", [rows.get("premium_interactions")], models=models)


def _dict(value: Any) -> dict[str, Any]:
    """Return a JSON object, or an empty one for another value.

    Args:
        value: The value.

    Returns:
        The object.
    """
    return value if isinstance(value, dict) else {}


def _later_iso(text: Any) -> str | None:
    """Return an ISO time that is still to come.

    Args:
        text: The ISO time or date.

    Returns:
        The ISO UTC time, or ``None`` for a past time and for no time.
    """
    try:
        seconds = _epoch(text)
    except (TypeError, ValueError):
        return None
    return cli_quota._iso(seconds) if seconds > time.time() else None


def _muse_quota() -> dict[str, Any]:
    """Read the limits of Muse's last ``usage/changed`` push.

    Returns:
        The quota; ``none`` before Muse pushed any.
    """
    usage = muse.last_usage()
    if not usage:
        return _quota("none")
    windows = [
        cli_quota._window(name, part.get("usedPercent"), _ms_iso(part.get("resetsAtMs")))
        for name, key in (("5h", "window"), ("7d", "weekly"))
        if isinstance(part := usage.get(key), dict)
    ]
    return _quota("ok", windows) if any(windows) else _quota("none")


def _reader(provider_id: str) -> Callable[[], dict[str, Any]] | None:
    """Pick the limit reader of one provider.

    Args:
        provider_id: The provider id.

    Returns:
        The reader, or ``None`` when Skynet reads no limits for it.
    """
    if provider_id in _OPENCODE_IDS:
        return _opencode_quota
    if provider_id in _CURSOR_IDS:
        return _cursor_quota
    if provider_id in _MUSE_IDS:
        return _muse_quota
    if provider_id in _COPILOT_IDS:
        return _copilot_quota
    return plan_usage.reader(provider_id, _SIGN_IN_READERS) or plan_usage.reader(provider_id)


def _cached(provider_id: str, reader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Return a cached quota, or read it once; one read runs per provider at a time.

    Args:
        provider_id: The provider id.
        reader: Reads its quota.

    Returns:
        The quota.
    """
    with _cache_lock:
        lock = _read_locks.setdefault(provider_id, threading.Lock())
    with lock:
        with _cache_lock:
            cached = _cache.get(provider_id)
        if cached is not None and time.monotonic() - cached[0] < _CACHE_SECONDS:
            return cached[1]
        quota = reader()
        with _cache_lock:
            _cache[provider_id] = (time.monotonic(), quota)
        return quota


def quota(provider_id: str, access: set[str]) -> dict[str, Any]:
    """Read one provider's limits.

    Muse is not cached: its push is already in memory, and a cache would hide a new push.

    Args:
        provider_id: The provider id.
        access: The ids whose usage read the user allowed.

    Returns:
        The quota; ``none`` when Skynet reads no limits for it. ``partial`` holds the status of a part that
        does not show, such as ``needs_access``.
    """
    reader = _reader(provider_id)
    if reader is None:
        return _quota("none")
    # Without that variable, the read could show the limits of another sign-in.
    try:
        cli_accounts.check_env_secrets("opencode" if provider_id in _OPENCODE_IDS else provider_id)
    except cli_accounts.AccountError:
        return _quota("unavailable")
    if provider_id in _NEEDS_ACCESS and provider_id not in access:
        own = plan_usage.reader(provider_id)
        if own is None:
            return _quota("needs_access")
        # The CLI reports a part itself. Its cache entry is apart, so it never hides the full read after the allow.
        part = _cached(f"{provider_id} without access", own)
        return {**part, "partial": "needs_access"} if part["status"] == "ok" else part
    return reader() if provider_id in _MUSE_IDS else _cached(provider_id, reader)


def clear_cache() -> None:
    """Forget every cached provider quota, so the next request reads again."""
    with _cache_lock:
        _cache.clear()


def _accounts(provider_id: str) -> list[dict[str, str]]:
    """List the accounts of a provider whose CLI can have several.

    Args:
        provider_id: The provider id.

    Returns:
        ``{id, name}`` for each account in the user's order; empty for another provider and for a list
        that cannot be read, so the provider still shows.
    """
    if provider_id not in cli_accounts.VENDORS:
        return []
    try:
        rows = cli_accounts.accounts(provider_id)
    except cli_accounts.AccountError as error:
        logger.warning("The accounts of a provider do not show in the usage: %s", error.reason)
        return []
    return [{"id": row.id, "name": cli_quota.account_name(row)} for row in rows]


async def providers() -> list[dict[str, Any]]:
    """List the added, enabled providers that the Usage tab shows next to the quota CLIs.

    Returns:
        ``{id, name, usage_key, needs_access, renews_sign_in, accounts}`` for each, in the Add provider order.
        ``renews_sign_in``: the CLI renews the sign-in that Skynet reads when the user opens it.
        The limits are read apart (:func:`read_quotas`), because they can take seconds.
    """
    entries = await registry.provider_list()
    return [
        {
            "id": entry["id"],
            "name": entry["label"] or entry["name"],
            "usage_key": _USAGE_KEYS.get(entry["id"]),
            "needs_access": entry["id"] in _NEEDS_ACCESS,
            "renews_sign_in": entry["id"] in _RENEWED_BY_CLI,
            "accounts": _accounts(entry["id"]),
        }
        for entry in entries
        # A built-in CLI the user never saved still shows in the composer once it is installed.
        if entry["enabled"]
        and entry["own_plan"]
        and (entry["added"] or entry["installed"])
        and entry["id"] not in _QUOTA_CLIS
    ]


def read_quotas(provider_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Read the limits of several providers; each network read has its own timeout.

    Args:
        provider_ids: The provider ids.

    Returns:
        The quota of each id. With the engine in WSL, only the engine knows the sign-ins that the chats use, so
        a quota that Skynet reads in Windows is ``unavailable``.
    """
    if wsl_engine.is_on():
        return {provider_id: _quota("unavailable" if _reader(provider_id) else "none") for provider_id in provider_ids}
    access = allowed()
    return {provider_id: quota(provider_id, access) for provider_id in provider_ids}
