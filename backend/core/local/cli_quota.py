"""Read how much of each local CLI subscription window is used.

Claude Code and Codex both report a used percent for their 5-hour and weekly
windows, and Antigravity for each of its model groups. This is the whole account's use, not only Skynet's.

- Claude: the module reads the Claude Code sign-in from
  ``~/.claude/.credentials.json`` or, on macOS, the Keychain item for the
  user's account (another item with the same service can hold only MCP
  sign-ins), and asks Claude's usage endpoint, the same source that
  Claude's ``/usage`` reads. With ``cedar_ember=1`` the same answer also
  carries the account's limit resets (``cedar_ember``), the block Claude
  Code reads for its own reset offer. :func:`use_claude_reset` claims one
  with ``POST /api/organizations/{org}/reset_rate_limits``, only when the
  user asks for it.
  An expired sign-in makes the module run ``claude -p /cost`` once. That
  local command starts no model turn, and Claude Code refreshes and stores
  its own token. Skynet never sends or writes the refresh token. When the
  refresh does not help, the read gives ``reconnect``.
- Codex: a short ``codex app-server`` session answers ``account/rateLimits/read``.
  :func:`use_codex_reset` uses one of the account's limit resets with
  ``account/rateLimitResetCredit/consume``, only when the user asks for it.
- Antigravity: ``agy usage`` in an isolated home (see
  :func:`.cli_probe.antigravity_home`). It prints one tab-separated row for
  each model group and window: group, window label, percent remaining, reset
  time. The first group gives the windows; each other group shows as a model
  limit with its tightest window, like Codex's per-model limits. Antigravity
  has limit resets too, but ``agy usage`` does not show them and only its
  interactive screen claims one, so this module reads and uses none.

No read starts a model turn, so no read uses the subscription. The
token never leaves this module and never goes into a log or an answer.
Each answer also names the signed-in account (email and plan), so the user
sees which subscription the bars belong to.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from .cli_probe import (
    CLI_IDS,
    antigravity_home,
    antigravity_signed_out,
    cli_binary,
    cli_env,
    read_cli_limits,
    write_cli_limit,
)

# ``cedar_ember=1`` adds the limit-reset block; Claude Code 2.1.332 reads it the same way.
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage?cedar_ember=1"
CLAUDE_RESET_URL = "https://api.anthropic.com/api/organizations/{org}/reset_rate_limits"
_CLAUDE_OAUTH_BETA = "oauth-2025-04-20"
_CLAUDE_RESET_PROGRAM = "cedar_ember"
# Claude Code refuses to send a grant id outside this shape, and so does this module.
_CLAUDE_GRANT_ID = re.compile(r"[a-z0-9_-]{1,40}")
_CLAUDE_RESET_TIMEOUT_SECONDS = 25.0
_CLAUDE_RESET_OUTCOMES = {"reset": "reset", "not_limited": "nothingToReset", "already_used": "alreadyRedeemed"}
_CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"
# The page where each CLI's own limit message sends the user to buy more use:
# Claude Code 2.1.332 links ``settings/usage?from=cc_cli_limit_message``; Codex
# 0.177.3 says "Visit https://chatgpt.com/settings/usage to purchase more
# credits"; agy 1.5.25 says "Upgrade to a Google AI plan for higher usage limits"
# and keeps ``https://one.google.com/ai`` next to it. agy's quota answer has an
# ``upgrade_subscription_uri``, but ``agy usage`` does not print it.
CLI_BUY_URLS = {
    "claude": "https://claude.ai/settings/usage?from=cc_cli_limit_message",
    "codex": "https://chatgpt.com/settings/usage",
    "antigravity": "https://one.google.com/ai",
}
_CLAUDE_WINDOWS = (("5h", "five_hour"), ("7d", "seven_day"))
_CODEX_WINDOWS = {300: "5h", 10080: "7d"}
_ANTIGRAVITY_WINDOWS = {"Five Hour Limit Remaining": "5h", "Weekly Limit Remaining": "7d"}
_ANTIGRAVITY_PERCENT = re.compile(r"(\d+(?:\.\d+)?)%")
# agy prints the Unix epoch when a window has no reset time, for example an unused window.
_ANTIGRAVITY_NO_RESET = "1970-01-01T00:00:00Z"
_TIMEOUT_SECONDS = 10.0
_CACHE_SECONDS = 30.0
# An ``unavailable`` read shows the last good quota only this long after
# that good read, so a Mac that was offline overnight does not show old
# numbers as current.
_GOOD_QUOTA_SECONDS = 15 * 60.0
_REFRESH_TIMEOUT_SECONDS = 60.0
# A signed-out CLI stays signed out, so the polled usage tab must not start a
# Claude Code process on each read.
_REFRESH_RETRY_SECONDS = 300.0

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
_last_refresh: dict[str, float] = {}
# A copy of ``_last_good`` on disk, with wall-clock read times. A backend
# restart (an app relaunch, or a ``--reload`` in development) empties the
# memory copy, and Claude's usage endpoint often answers 429 right after,
# so without this file the panel shows an error instead of the last numbers.
LAST_GOOD_FILENAME = "cli_quota_last_good.json"
# Set from ``local_state_dir`` on each :func:`read_cli_quotas` call, so the
# clear helpers, which take no settings, drop the disk copy too.
_last_good_path: Path | None = None
_last_good_file_lock = threading.Lock()


def _quota(
    status: str,
    windows: list[dict[str, Any]] | None = None,
    account: dict[str, str | None] | None = None,
    *,
    models: list[dict[str, Any]] | None = None,
    products: list[dict[str, Any]] | None = None,
    credits: dict[str, Any] | None = None,
    resets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one CLI's quota document. Every CLI fills the same shape.

    Args:
        status: ``ok``, ``reconnect`` (run the CLI to refresh its sign-in) or
            ``unavailable``.
        windows: ``{window, used_percent, resets_at}`` for each known window.
        account: ``{email, plan}`` of the signed-in account, or ``None``.
        models: ``{name, used_percent, resets_at}`` for each limit that covers
            only some models.
        products: ``{name, percent}``: the share of this week's use in each product.
        credits: Codex's credit balance and limit resets (see :func:`_credits`), or ``None``.
        resets: The CLI's own limit resets (see :func:`_resets`), or ``None``
            when the CLI has none or this module cannot read them.

    Returns:
        ``{status, windows, account, models, products, credits, resets}``.
    """
    return {
        "status": status,
        "windows": windows or [],
        "account": account,
        "models": models or [],
        "products": products or [],
        "credits": credits,
        "resets": resets,
    }


def _resets(left: int, expires_at: str | None, can_use: bool) -> dict[str, Any] | None:
    """Build a limit-resets entry, or ``None`` when the account has no reset left.

    Args:
        left: How many resets the account can still use.
        expires_at: The ISO UTC time the next reset expires, or ``None``.
        can_use: Whether a reset can clear a limit now. A reset can be
            unusable while no limit is reached, or in a cool-down.

    Returns:
        ``{left, expires_at, can_use}`` or ``None``.
    """
    if left <= 0:
        return None
    return {"left": left, "expires_at": expires_at, "can_use": can_use}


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


def _tier_plan(plan: str | None, tier: Any) -> str | None:
    """Add Claude's rate-limit tier to the plan name, for example ``Max · Max 20x``.

    Args:
        plan: The plan display name from the config file.
        tier: ``rateLimitTier`` from the sign-in, for example ``default_claude_max_20x``.

    Returns:
        The plan name with the tier, or ``plan`` when the tier says nothing more.
    """
    if not isinstance(tier, str):
        return plan
    match = re.fullmatch(r"(?:default_)?claude_([a-z]+)(?:_(\d+x))?", tier)
    if match is None:
        return plan
    label = " ".join(part for part in (match.group(1).capitalize(), match.group(2)) if part)
    if plan is None:
        return label
    return plan if label.lower() == plan.lower() else f"{plan} · {label}"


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


def _claude_oauth_account() -> dict[str, Any] | None:
    """Read Claude Code's ``oauthAccount`` object from its config file.

    Returns:
        The object, or ``None`` when the file has no account.
    """
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    path = Path(config_dir) / ".claude.json" if config_dir else Path.home() / ".claude.json"
    try:
        account = json.loads(path.read_text(encoding="utf-8")).get("oauthAccount")
    except (OSError, ValueError, AttributeError):
        return None
    return account if isinstance(account, dict) else None


def claude_account() -> dict[str, str | None] | None:
    """Read the account that Claude Code is signed in as, from its config file.

    Returns:
        ``{email, plan}``, or ``None`` when the file has no account.
    """
    account = _claude_oauth_account()
    if account is None:
        return None
    return _account(account.get("emailAddress"), account.get("planDisplayName"))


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


def _claude_credentials() -> dict[str, Any] | None:
    """Read Claude Code's stored OAuth sign-in.

    Returns:
        The ``claudeAiOauth`` object, or ``None`` when Claude Code is not signed in.
    """
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        return _oauth((config_dir / ".credentials.json").read_text(encoding="utf-8"))
    except OSError:
        pass
    if sys.platform != "darwin":
        return None
    # Claude Code stores its sign-in under the user's account name. Other
    # writers can leave a same-named item (account "unknown", MCP sign-ins
    # only), and a lookup without ``-a`` may return that one first.
    for account in (["-a", getpass.getuser()], []):
        try:
            result = subprocess.run(
                ["security", "find-generic-password", "-s", _CLAUDE_KEYCHAIN_SERVICE, *account, "-w"],
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        oauth = _oauth(result.stdout) if result.returncode == 0 else None
        if oauth is not None:
            return oauth
    return None


def _oauth(text: str) -> dict[str, Any] | None:
    """Take the ``claudeAiOauth`` object out of a stored sign-in document.

    Args:
        text: The JSON text from the credentials file or the Keychain.

    Returns:
        The object when it has an access token, else ``None``.
    """
    try:
        oauth = json.loads(text).get("claudeAiOauth")
    except (ValueError, AttributeError):
        return None
    return oauth if isinstance(oauth, dict) and isinstance(oauth.get("accessToken"), str) else None


def refresh_claude_sign_in(settings: Settings) -> bool:
    """Let Claude Code refresh its own sign-in, at most once in each retry period.

    ``/cost`` is a local command, so it uses no tokens. Claude Code checks
    its token when it starts and refreshes an expired one with its own lock
    and store, so a Claude Code session that runs at the same time keeps working.

    Args:
        settings: Settings with ``claude_bin``.

    Returns:
        ``True`` when the command ran and exited with 0.
    """
    now = time.monotonic()
    with _cache_lock:
        last = _last_refresh.get("claude")
        if last is not None and now - last < _REFRESH_RETRY_SECONDS:
            return False
        _last_refresh["claude"] = now
    command = [
        cli_binary("claude", settings),
        "-p",
        "/cost",
        "--no-session-persistence",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
    ]
    with tempfile.TemporaryDirectory(prefix="skynet-claude-refresh-") as cwd:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=cwd,
                env=cli_env(),
            )
        except OSError:
            return False
        try:
            process.communicate(timeout=_REFRESH_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return False
    return process.returncode == 0


def read_claude_quota(
    *,
    http_get: Callable[..., httpx.Response] = httpx.get,
    refresh: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Read Claude Code's used percent for each window, its model limits and product share.

    Args:
        http_get: The HTTP GET function; tests replace it.
        refresh: Refreshes the sign-in and tells if it ran; ``None`` never refreshes.

    Returns:
        The quota document. ``reconnect`` when there is no sign-in, or it
        expired, or the endpoint refuses it, and a refresh did not fix that.
    """
    quota = _read_claude_once(http_get)
    if quota["status"] == "reconnect" and refresh is not None and refresh():
        quota = _read_claude_once(http_get)
    tier = quota.pop("tier", None)
    account = claude_account()
    if account is not None:
        account["plan"] = _tier_plan(account["plan"], tier)
    quota["account"] = account
    return quota


def _claude_token() -> str | None:
    """Return Claude Code's stored access token while it is still valid.

    Returns:
        The token, or ``None`` when there is no sign-in or it expired.
    """
    oauth = _claude_credentials()
    if oauth is None:
        return None
    expires_at = oauth.get("expiresAt")
    if isinstance(expires_at, int | float) and expires_at / 1000 <= time.time():
        return None
    return oauth["accessToken"]


def _claude_headers(token: str) -> dict[str, str]:
    """Build the headers for Claude's OAuth endpoints.

    Args:
        token: The access token.

    Returns:
        The headers.
    """
    return {"Authorization": f"Bearer {token}", "anthropic-beta": _CLAUDE_OAUTH_BETA}


def _claude_usage_body(http_get: Callable[..., httpx.Response]) -> tuple[str, Any, dict[str, Any] | None]:
    """Ask Claude's usage endpoint once, with the stored sign-in.

    Args:
        http_get: The HTTP GET function.

    Returns:
        The status (``ok``, ``reconnect`` or ``unavailable``), the JSON body
        (``None`` unless ``ok``), and the stored ``claudeAiOauth`` object.
    """
    oauth = _claude_credentials()
    token = _claude_token() if oauth is not None else None
    if oauth is None or token is None:
        return "reconnect", None, oauth
    try:
        response = http_get(CLAUDE_USAGE_URL, headers=_claude_headers(token), timeout=_TIMEOUT_SECONDS)
    except httpx.HTTPError:
        return "unavailable", None, oauth
    if response.status_code in (401, 403):
        return "reconnect", None, oauth
    if response.status_code != 200:
        return "unavailable", None, oauth
    try:
        return "ok", response.json(), oauth
    except ValueError:
        return "unavailable", None, oauth


def _read_claude_once(http_get: Callable[..., httpx.Response]) -> dict[str, Any]:
    """Read Claude Code's used percent once, with the stored sign-in.

    Args:
        http_get: The HTTP GET function.

    Returns:
        The quota document.
    """
    status, body, oauth = _claude_usage_body(http_get)
    if status != "ok" or oauth is None:
        return _quota(status)
    windows = []
    for window, key in _CLAUDE_WINDOWS:
        entry = body.get(key) if isinstance(body, dict) else None
        if isinstance(entry, dict):
            resets_at = entry.get("resets_at")
            item = _window(window, entry.get("utilization"), resets_at if isinstance(resets_at, str) else None)
            if item is not None:
                windows.append(item)
    quota = _quota("ok", windows, **(_claude_extras(body) if isinstance(body, dict) else {}))
    quota["resets"] = _claude_resets(body)
    quota["tier"] = oauth.get("rateLimitTier")
    return quota


def _claude_grants(body: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    """Read the reset grants from Claude's usage answer.

    Args:
        body: The usage endpoint's JSON body.

    Returns:
        The ``cedar_ember`` block (``None`` when the account is not
        eligible), the grants that still hold a reset, and the id of the
        grant to claim next. Claude Code counts a grant only when it has a
        reset left, is not paused and has not ended.
    """
    block = body.get(_CLAUDE_RESET_PROGRAM) if isinstance(body, dict) else None
    if not isinstance(block, dict) or block.get("eligible") is not True:
        return None, [], None
    now = datetime.now(UTC)
    grants = []
    for grant in block.get("grants") or []:
        if not isinstance(grant, dict) or not isinstance(grant.get("id"), str):
            continue
        left = grant.get("resets_left")
        if not isinstance(left, int) or isinstance(left, bool) or left <= 0 or grant.get("paused") is True:
            continue
        ends_at = grant.get("ends_at")
        try:
            if isinstance(ends_at, str) and datetime.fromisoformat(ends_at) <= now:
                continue
        except (ValueError, TypeError):
            pass
        grants.append(grant)
    ids = {grant["id"] for grant in grants}
    # Claude refuses a claim on any grant but the next one (reason ``not_next_grant``).
    next_id = block.get("next_grant_id")
    next_id = next_id if isinstance(next_id, str) and next_id in ids else None
    if next_id is None:
        next_id = next((grant["id"] for grant in grants if grant.get("usable_now") is True), None)
    return block, grants, next_id


def _claude_resets(body: Any) -> dict[str, Any] | None:
    """Build Claude's limit-resets entry from its usage answer.

    Args:
        body: The usage endpoint's JSON body.

    Returns:
        The entry from :func:`_resets`, or ``None``.
    """
    _, grants, next_id = _claude_grants(body)
    grant = next((grant for grant in grants if grant["id"] == next_id), grants[0] if grants else None)
    if grant is None:
        return None
    ends_at = grant.get("ends_at")
    return _resets(
        sum(grant["resets_left"] for grant in grants),
        ends_at if isinstance(ends_at, str) else None,
        next_id is not None and grant.get("usable_now") is True,
    )


def use_claude_reset(
    *,
    http_get: Callable[..., httpx.Response] = httpx.get,
    http_post: Callable[..., httpx.Response] = httpx.post,
) -> str:
    """Use one of the Claude account's limit resets.

    The module reads the grants again first, so it claims the grant that
    Claude names as the next one now, and never a stale one.

    Args:
        http_get: The HTTP GET function; tests replace it.
        http_post: The HTTP POST function; tests replace it.

    Returns:
        ``reset``, ``nothingToReset`` (no limit needs a reset; the reset is
        kept), ``noCredit`` (no usable reset), ``alreadyRedeemed``, or
        ``error`` when Claude gave no clear answer.
    """
    status, body, _ = _claude_usage_body(http_get)
    if status != "ok":
        return "error"
    _, _, grant_id = _claude_grants(body)
    account = _claude_oauth_account()
    org = account.get("organizationUuid") if account else None
    token = _claude_token()
    if grant_id is None:
        return "noCredit"
    if not isinstance(org, str) or not org or token is None or not _CLAUDE_GRANT_ID.fullmatch(grant_id):
        return "error"
    try:
        response = http_post(
            CLAUDE_RESET_URL.format(org=org),
            headers={**_claude_headers(token), "Content-Type": "application/json"},
            json={"program": _CLAUDE_RESET_PROGRAM, "grant_id": grant_id, "request_id": str(uuid.uuid4())},
            timeout=_CLAUDE_RESET_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError:
        return "error"
    finally:
        _forget_quota("claude")
    if response.status_code != 200:
        return "error"
    try:
        result = response.json().get("result")
    except (ValueError, AttributeError):
        return "error"
    return _CLAUDE_RESET_OUTCOMES.get(result, "error") if isinstance(result, str) else "error"


def use_cli_reset(cli: str, settings: Settings) -> str:
    """Use one of a CLI account's own limit resets.

    Args:
        cli: The CLI id.
        settings: Application settings.

    Returns:
        The outcome from :func:`use_claude_reset` or :func:`use_codex_reset`,
        or ``error`` for a CLI whose resets this module cannot use.
    """
    if cli == "claude":
        outcome = use_claude_reset()
    elif cli == "codex":
        outcome = use_codex_reset(settings)
    else:
        return "error"
    if outcome in ("reset", "alreadyRedeemed") and cli in read_cli_limits(settings):
        # The dispatcher skips a CLI until its saved cap ends; a cap that ends
        # now lets the retried turn run on the refilled limits. An
        # ``alreadyRedeemed`` reset also refilled them, so the card retries.
        with contextlib.suppress(OSError, ValueError):
            write_cli_limit(settings, cli, datetime.now(UTC), "")  # type: ignore[arg-type]
    return outcome


def _forget_quota(cli: str) -> None:
    """Drop one CLI's cached quota, so the next read shows the refilled limits.

    Args:
        cli: The CLI id.
    """
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _cache.pop(cli, None)
        _last_good.pop(cli, None)
    _store_last_good(cli, None)


def _claude_extras(body: dict[str, Any]) -> dict[str, Any]:
    """Read the model limits and product share from Claude's usage answer.

    The answer also has the paid usage spend; the panel does not show it.

    Args:
        body: The usage endpoint's JSON object.

    Returns:
        The ``models`` and ``products`` arguments of :func:`_quota`.
    """
    models = []
    for limit in body.get("limits") or []:
        if not isinstance(limit, dict) or limit.get("kind") != "weekly_scoped":
            continue
        scope = limit.get("scope") if isinstance(limit.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        name = model.get("display_name")
        used = _number(limit.get("percent"))
        resets_at = limit.get("resets_at")
        if isinstance(name, str) and name and used is not None:
            models.append(
                {
                    "name": name,
                    "used_percent": max(0.0, min(100.0, used)),
                    "resets_at": resets_at if isinstance(resets_at, str) else None,
                }
            )
    breakdown = body.get("seven_day_breakdown")
    rows = breakdown.get("rows") if isinstance(breakdown, dict) else None
    products = [
        {"name": row["display_name"], "percent": max(0.0, min(100.0, percent))}
        for row in rows or []
        if isinstance(row, dict)
        and isinstance(row.get("display_name"), str)
        and (percent := _number(row.get("percent"))) is not None
    ]
    return {"models": models, "products": products}


def _codex_requests(settings: Settings, requests: list[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Send requests to a short ``codex app-server`` session and collect the answers.

    Codex can answer in any order, so the session ends only when every
    request has an answer, or at the timeout.

    Args:
        settings: Settings with ``codex_bin``.
        requests: JSON-RPC requests, each with an ``id`` other than 1.

    Returns:
        ``{id: message}`` for each answer that came in. A message has a
        ``result`` or an ``error``.
    """
    messages = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "skynet", "version": "1"}}},
        {"method": "initialized"},
        *requests,
    ]
    wanted = {request["id"] for request in requests}
    answers: dict[Any, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="skynet-codex-quota-") as cwd:
        try:
            process = subprocess.Popen(
                [cli_binary("codex", settings), "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                cwd=cwd,
                env=cli_env(),
            )
        except OSError:
            return answers
        timer = threading.Timer(_TIMEOUT_SECONDS, process.kill)
        timer.start()
        try:
            if process.stdin is None or process.stdout is None:
                return answers
            process.stdin.write("".join(json.dumps(message) + "\n" for message in messages))
            process.stdin.flush()
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") in wanted:
                    answers[message["id"]] = message
                    if wanted <= answers.keys():
                        break
        except OSError:
            pass
        finally:
            timer.cancel()
            process.kill()
            process.wait()
    return answers


def _codex_rate_limits(settings: Settings) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    """Ask Codex for the account and its rate limits.

    Args:
        settings: Settings with ``codex_bin``.

    Returns:
        The rate-limit read's ``result`` object and the ``account`` object,
        each ``None`` when its read fails, and whether Codex is signed out.
        An older codex answers the account read with an error, which only
        loses the account.
    """
    answers = _codex_requests(
        settings,
        [{"id": 3, "method": "account/read", "params": {}}, {"id": 2, "method": "account/rateLimits/read"}],
    )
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
        settings: Settings with ``codex_bin``.

    Returns:
        ``reset``, ``nothingToReset`` (no limit needs a reset; the reset is
        kept), ``noCredit``, ``alreadyRedeemed``, or ``error`` when Codex
        gave no clear answer.
    """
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
    _forget_quota("codex")
    result = answers.get(2, {}).get("result")
    outcome = result.get("outcome") if isinstance(result, dict) else None
    return outcome if outcome in _CODEX_RESET_OUTCOMES else "error"


def read_codex_quota(settings: Settings) -> dict[str, Any]:
    """Read Codex's used percent for each window, its model limits and its credits.

    Args:
        settings: Settings with ``codex_bin``.

    Returns:
        The quota document; ``reconnect`` when Codex is signed out, and
        ``unavailable`` when codex cannot answer.
    """
    result, account_info, signed_out = _codex_rate_limits(settings)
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
    raw_resets = result.get("rateLimitResetCredits") if result else None
    resets: dict[str, Any] = raw_resets if isinstance(raw_resets, dict) else {}
    expiries = [
        credit["expiresAt"]
        for credit in resets.get("credits") or []
        if isinstance(credit, dict) and credit.get("status") == "available" and _iso(credit.get("expiresAt"))
    ]
    expire_at = _iso(min(expiries)) if expiries else None
    count = resets.get("availableCount")
    credits = _credits(
        balance=None if balance.get("unlimited") else balance.get("balance"),
        resets_available=count,
        resets_expire_at=expire_at,
    )
    # Codex reports no usable flag; a consume with no limit reached keeps the reset (``nothingToReset``).
    left = count if isinstance(count, int) and not isinstance(count, bool) else 0
    return _quota("ok", windows, account, models=models, credits=credits, resets=_resets(left, expire_at, True))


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
        settings: Settings with ``antigravity_bin``.

    Returns:
        The quota document; ``reconnect`` when agy asks for a sign-in, and
        ``unavailable`` when agy cannot answer or prints no known row.
    """
    with antigravity_home(os.environ) as env:
        try:
            result = subprocess.run(
                [cli_binary("antigravity", settings), "usage"],
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
                env=env,
                cwd=env["HOME"],
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return _quota("unavailable")
    if antigravity_signed_out(result.stdout + result.stderr):
        return _quota("reconnect")
    parsed = parse_antigravity_usage(result.stdout) if result.returncode == 0 else {"windows": [], "models": []}
    if not parsed["windows"]:
        return _quota("unavailable")
    return _quota("ok", parsed["windows"], models=parsed["models"])


def _cached_quota(cli: str, reader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Return one CLI's cached quota, or read it once and cache it.

    An ``unavailable`` read keeps the last good quota. Claude's usage
    endpoint answers 429 for minutes after a burst of reads, and old
    numbers help the user more than an empty panel. The good quota stays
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
        read = quota = reader()
        stored = _load_last_good(cli) if quota["status"] == "unavailable" and cli not in _last_good else None
        now = time.monotonic()
        with _cache_lock:
            if generation != _cache_generation:
                return quota
            if quota["status"] == "ok":
                _last_good[cli] = (now, quota)
            elif quota["status"] == "reconnect":
                _last_good.pop(cli, None)
            else:
                good = _last_good.get(cli) or stored
                if good is not None and now - good[0] < _GOOD_QUOTA_SECONDS and not _reset_passed(good[1]):
                    _last_good[cli] = good
                    quota = good[1]
            _cache[cli] = (now, quota)
            # Inside the lock, so a clear that bumps the generation cannot
            # run between the check above and this write.
            if read["status"] in ("ok", "reconnect"):
                _store_last_good(cli, read if read["status"] == "ok" else None)
        return quota


def _load_last_good(cli: str) -> tuple[float, dict[str, Any]] | None:
    """Read one CLI's last good quota from the disk copy.

    Args:
        cli: The CLI id.

    Returns:
        ``(monotonic read time, quota)``, with the read time moved back by
        the quota's wall-clock age, or ``None`` when the file has no usable
        entry for ``cli``.
    """
    path = _last_good_path
    if path is None:
        return None
    try:
        entry = json.loads(path.read_text(encoding="utf-8")).get(cli)
        read_at, quota = entry["read_at"], entry["quota"]
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None
    if not isinstance(read_at, (int, float)) or not isinstance(quota, dict) or quota.get("status") != "ok":
        return None
    age = time.time() - read_at
    if age < 0:
        return None
    return time.monotonic() - age, quota


def _store_last_good(cli: str, quota: dict[str, Any] | None) -> None:
    """Write or drop one CLI's last good quota in the disk copy.

    The file is replaced atomically. A failed write only loses the copy, so
    it never fails the read.

    Args:
        cli: The CLI id.
        quota: The good quota, or ``None`` to drop the entry.
    """
    path = _last_good_path
    if path is None:
        return
    with _last_good_file_lock:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if quota is None:
            if cli not in payload:
                return
            payload.pop(cli)
        else:
            payload[cli] = {"read_at": time.time(), "quota": quota}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".cli_quota.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle)
                Path(tmp_name).replace(path)
            except BaseException:
                Path(tmp_name).unlink(missing_ok=True)
                raise
        except OSError:
            return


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


def read_cli_quotas(settings: Settings) -> dict[str, dict[str, Any]]:
    """Read every CLI's quota, cached for a short time.

    A failed read is cached too, so a page refresh never starts a burst of
    CLI processes or Keychain reads. The CLIs are read in parallel, so the
    slowest read, not the sum of all reads, sets the response time.

    Args:
        settings: Application settings.

    Returns:
        ``{cli: {status, windows}}`` for each CLI in :data:`CLI_IDS`.
    """
    global _last_good_path
    _last_good_path = Path(settings.local_state_dir) / LAST_GOOD_FILENAME if settings.local_state_dir else None
    readers: dict[str, Callable[[], dict[str, Any]]] = {
        "claude": lambda: read_claude_quota(refresh=lambda: refresh_claude_sign_in(settings)),
        "codex": lambda: read_codex_quota(settings),
        "antigravity": lambda: read_antigravity_quota(settings),
    }
    with ThreadPoolExecutor(max_workers=len(CLI_IDS), thread_name_prefix="cli-quota") as pool:
        futures = {cli: pool.submit(_cached_quota, cli, readers[cli]) for cli in CLI_IDS}
        return {cli: future.result() for cli, future in futures.items()}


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
    """Forget the cached quotas, their disk copy and the refresh tries, so the next read asks the CLIs again."""
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _cache.clear()
        _last_good.clear()
        _last_refresh.clear()
    path = _last_good_path
    if path is not None:
        with _last_good_file_lock, contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
