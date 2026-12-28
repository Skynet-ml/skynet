"""Usage of the providers the user added in Add provider, for the Mac app's Usage tab.

Claude Code, Codex and Antigravity have their own quota reads in :mod:`core.local.cli_quota`. Every
other added provider gets an entry here: its token log key, when Skynet reads its logs, and its plan
limits, when the provider has a plan with limits and a way to read them:

* OpenCode Zen/Go: the usage endpoint, with OpenCode's own stored key. Skynet reads that key only
  after the user allows it in the Usage tab (stored in ``usage-access.json``).
* Cursor: the dashboard usage endpoint, with ``CURSOR_AUTH_TOKEN`` or ``CURSOR_API_KEY``. Skynet sends
  that token only after the user allows it in the Usage tab, as for OpenCode.
* Muse: the last ``usage/changed`` push of a Muse chat in this backend process.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from core.config import settings
from core.local import cli_accounts, cli_quota, cli_settings
from core.local.chat_providers import muse, provider_choices, registry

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
    "acp:grok-build": "grok",
}
_OPENCODE_IDS = frozenset({"opencode", "acp:opencode", "acp:opencode-v2"})
_CURSOR_IDS = frozenset({"acp:cursor"})
_MUSE_IDS = frozenset({"muse"})
# These readers send a credential that the user gave another program, so they need the user's allow.
_NEEDS_ACCESS = _OPENCODE_IDS | _CURSOR_IDS

_OPENCODE_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
_OPENCODE_CONSOLE = "https://opencode.ai/console"
_OPENCODE_AUTH_KEYS = ("opencode-go", "opencode")
_CURSOR_ENDPOINT = "https://api2.cursor.sh"
_OPENCODE_TIMEOUT_SECONDS = 5.0
_CURSOR_TIMEOUT_SECONDS = 10.0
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
    """Collect OpenCode's own keys, in the order OpenCode prefers them.

    Returns:
        The distinct keys from the environment, ``auth.json`` and ``opencode.db``.
    """
    keys: list[str] = []
    # Skynet starts OpenCode with the variables that the user saved for it.
    env = {**os.environ, **cli_settings.user_env("opencode")}
    if env.get("OPENCODE_API_KEY"):
        keys.append(env["OPENCODE_API_KEY"])
    data_dir = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode"
    auth_text = env.get("OPENCODE_AUTH_CONTENT")
    try:
        auth = json.loads(auth_text or (data_dir / "auth.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        auth = None
    if isinstance(auth, dict):
        for name in _OPENCODE_AUTH_KEYS:
            entry = auth.get(name)
            if isinstance(entry, dict) and entry.get("type") == "api" and isinstance(entry.get("key"), str):
                keys.append(entry["key"])
    # OpenCode reads a relative path from its data folder; an absolute one replaces it.
    db = data_dir / (env.get("OPENCODE_DB") or "opencode.db")
    if db.is_file():
        keys.extend(_opencode_db_keys(db))
    return list(dict.fromkeys(key for key in keys if key))


def _opencode_db_keys(db: Path) -> list[str]:
    """Read the active console keys from OpenCode's database, read-only.

    Args:
        db: The ``opencode.db`` file.

    Returns:
        The keys whose server is the OpenCode console.
    """
    keys: list[str] = []
    try:
        with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=1.0) as conn:
            for name in _OPENCODE_AUTH_KEYS:
                row = conn.execute(
                    "SELECT value FROM credential WHERE integration_id = ? AND active IS NOT 0 "
                    "ORDER BY active DESC, time_created DESC, id DESC LIMIT 1",
                    (name,),
                ).fetchone()
                value = json.loads(row[0]) if row and isinstance(row[0], str) else None
                # A key for another server would leak to opencode.ai if Skynet sent it there.
                if (
                    isinstance(value, dict)
                    and isinstance(value.get("key"), str)
                    and (value.get("metadata") or {}).get("server") == _OPENCODE_CONSOLE
                ):
                    keys.append(value["key"])
    except (sqlite3.Error, ValueError, AttributeError):
        return keys
    return keys


def _opencode_quota() -> dict[str, Any]:
    """Read OpenCode Go's rolling, weekly and monthly limits.

    Returns:
        The quota; ``none`` with no key or no Go plan.
    """
    keys = _opencode_keys()
    for key in keys:
        try:
            response = requests.get(
                _OPENCODE_USAGE_URL,
                headers={"Authorization": f"Bearer {key}"},
                timeout=_OPENCODE_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            return _quota("unavailable")
        if response.status_code == 401:
            continue
        if response.status_code == 403:
            return _quota("none")
        if not response.ok:
            return _quota("unavailable")
        try:
            usage = (response.json() or {}).get("usage") or {}
        except ValueError:
            return _quota("unavailable")
        windows = [
            cli_quota._window(name, (usage.get(part) or {}).get("percent"), (usage.get(part) or {}).get("resetsAt"))
            for name, part in (("5h", "rolling"), ("7d", "weekly"), ("month", "monthly"))
        ]
        return _quota("ok", windows)
    return _quota("none")


def _cursor_token() -> str | None:
    """Return a Cursor access token from the environment.

    Returns:
        ``CURSOR_AUTH_TOKEN``, or ``CURSOR_API_KEY`` exchanged for a token, or ``None``.

    Raises:
        requests.RequestException: The key exchange failed.
    """
    if os.environ.get("CURSOR_AUTH_TOKEN"):
        return os.environ["CURSOR_AUTH_TOKEN"]
    api_key = os.environ.get("CURSOR_API_KEY")
    if not api_key:
        return None
    response = requests.post(
        f"{_CURSOR_ENDPOINT}/auth/exchange_user_api_key",
        headers={"Authorization": f"Bearer {api_key}"},
        json={},
        timeout=_CURSOR_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    token = (response.json() or {}).get("accessToken")
    return token if isinstance(token, str) and token else None


def _cursor_quota() -> dict[str, Any]:
    """Read Cursor's plan use in the current billing cycle.

    Returns:
        The quota: the total as a monthly window, and the Auto and API parts as model rows.
    """
    try:
        token = _cursor_token()
        if token is None:
            return _quota("none")
        response = requests.post(
            f"{_CURSOR_ENDPOINT}/aiserver.v1.DashboardService/GetCurrentPeriodUsage",
            headers={
                "Authorization": f"Bearer {token}",
                "connect-protocol-version": "1",
                "x-cursor-client-type": "cli",
            },
            json={},
            timeout=_CURSOR_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json() or {}
    except (requests.RequestException, ValueError):
        return _quota("unavailable")
    plan = data.get("planUsage") or {}
    resets = _ms_iso(data.get("billingCycleEnd"))
    window = cli_quota._window("month", plan.get("totalPercentUsed"), resets)
    models = [
        {"name": name, "used_percent": item["used_percent"], "resets_at": resets}
        for name, key in (("Auto", "autoPercentUsed"), ("API", "apiPercentUsed"))
        if (item := cli_quota._window("month", plan.get(key), resets))
    ]
    return _quota("ok", [window], models=models) if window else _quota("none")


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
    return None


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
        The quota; ``none`` when Skynet reads no limits for it.
    """
    reader = _reader(provider_id)
    if reader is None:
        return _quota("none")
    if provider_id in _NEEDS_ACCESS and provider_id not in access:
        return _quota("needs_access")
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
        ``{id, name, usage_key, needs_access, accounts}`` for each, in the Add provider order. The limits are
        read apart (:func:`read_quotas`), because they can take seconds.
    """
    entries = await registry.provider_list()
    return [
        {
            "id": entry["id"],
            "name": entry["label"] or entry["name"],
            "usage_key": _USAGE_KEYS.get(entry["id"]),
            "needs_access": entry["id"] in _NEEDS_ACCESS,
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
        The quota of each id.
    """
    access = allowed()
    return {provider_id: quota(provider_id, access) for provider_id in provider_ids}
