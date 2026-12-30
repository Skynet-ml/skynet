"""Plan usage of the CLIs whose saved sign-in Skynet reads, only after the user allows it in the Usage tab.

:data:`READERS` maps a provider id to its reader, as :data:`core.local.plan_usage.READERS` does. A reader takes
the token from the CLI's own file, in the folder that the provider's process uses, and asks the vendor's own
service. It never writes, renews or deletes a sign-in: a token that the CLI itself would renew first is not sent.
A token that belongs to another server is not sent either. No error text and no log line holds a token or an answer.
"""

from __future__ import annotations

import base64
import json
import math
import re
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from requests.structures import CaseInsensitiveDict

from core.local import cli_quota, plan_usage

_TIMEOUT_SECONDS = 10.0
_MAX_BYTES = 256 * 1024

_KIMI_URL = "https://api.kimi.com/coding/v1"
_KIMI_AUTH_URL = "https://auth.kimi.com"
_KIMI_EXPIRY_SECONDS = 60
_KIMI_WINDOWS = {"5h": "limit_5h", "7d": "limit_7d", "month": "limit_month_total"}
# The wallet counts in millionths of a cent.
_KIMI_UNITS_PER_CENT = 1_000_000

_CLINE_URL = "https://api.cline.bot"
_CLINE_EXPIRY_SECONDS = 300
_CLINE_TOKEN_PREFIX = "workos:"
_CLINE_WINDOWS = {"five_hour": "5h", "weekly": "7d", "monthly": "month"}
_CLINE_UNITS_PER_USD = 1_000_000

_KILO_URL = "https://api.kilo.ai"
_KILO_LIVE = frozenset({"active", "past_due", "trialing"})
# A Kilo token can start with the address of its own server.
_KILO_TOKEN_WITH_SERVER = re.compile(r"https?://[^:]+(?::\d+)?(?:/[^:]*)?:")

_QWEN_URL = "https://api.qwen.ai/api/v1/usage"
_QWEN_CLIENT = {"baseUrl": "https://auth.qwen.ai", "clientId": "qwen-code-cli"}
_QWEN_EXPIRY_SECONDS = 30


def _get(url: str, token: str, params: dict[str, str] | None = None) -> Any:
    """Ask a vendor's service, and follow no redirect.

    Args:
        url: The fixed address.
        token: The bearer token.
        params: The query.

    Returns:
        The JSON answer.

    Raises:
        requests.RequestException: The request failed.
        ValueError: The service refused the token, or gave no usable answer.
    """

    def sign(request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Add the token here, because ``requests`` lets a ``.netrc`` entry replace the header."""
        request.headers = CaseInsensitiveDict({**(request.headers or {}), "Authorization": f"Bearer {token}"})
        return request

    ends = time.monotonic() + _TIMEOUT_SECONDS
    body = b""
    with requests.get(
        url,
        params=params,
        headers={"Accept": "application/json"},
        auth=sign,
        timeout=_TIMEOUT_SECONDS,
        allow_redirects=False,
        stream=True,
    ) as response:
        if response.status_code != HTTPStatus.OK:
            raise ValueError("The service gave no usage")
        for chunk in response.iter_content(8192):
            body += chunk
            if len(body) > _MAX_BYTES or time.monotonic() > ends:
                raise ValueError("The answer is too long or too slow")
    return _json(body)


def _json(text: str | bytes) -> Any:
    """Read JSON; a text that nests too deep is a ``ValueError`` like any other bad text.

    Args:
        text: The text.

    Returns:
        The value.

    Raises:
        ValueError: The text is not usable JSON.
    """
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("The JSON nests too deep") from None


def _saved(path: Path) -> dict[str, Any]:
    """Read a CLI's sign-in file.

    Args:
        path: The file.

    Returns:
        Its object; empty when there is no file.

    Raises:
        OSError: The file cannot be read.
        TypeError: The file holds no object.
        ValueError: The file is not JSON.
    """
    try:
        value = _json(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise TypeError("The file holds no object")
    return value


def _object(value: Any) -> dict[str, Any]:
    """Return a JSON object of an answer.

    Args:
        value: The JSON value.

    Returns:
        The object.

    Raises:
        TypeError: The value is not an object, so the format is not the known one.
    """
    if not isinstance(value, dict):
        raise TypeError("The answer has another format")
    return value


def _text(value: Any) -> str:
    """Return a trimmed text, or an empty one for any other value.

    Args:
        value: The value.

    Returns:
        The text.
    """
    return value.strip() if isinstance(value, str) else ""


def _folder(env: dict[str, str], name: str, *default: str) -> Path:
    """Find a CLI's own folder.

    Args:
        env: The environment of the provider's process.
        name: The variable that moves the folder.
        *default: The folder under the home folder.

    Returns:
        The folder.
    """
    return Path(_text(env.get(name)) or Path(env.get("HOME") or Path.home()).joinpath(*default))


def _only(address: Any, *known: str) -> None:
    """Refuse a sign-in that belongs to another server.

    Args:
        address: The server that the user or the CLI set; empty means the vendor's own.
        *known: The vendor's own addresses.

    Raises:
        ValueError: The server is another one.
    """
    if address and _text(address).rstrip("/") not in known:
        raise ValueError("The sign-in belongs to another server")


def _require_fresh(expires_at: float | None, margin: float) -> None:
    """Refuse a token that the CLI itself would renew before its next request.

    Args:
        expires_at: The epoch seconds of its end.
        margin: How many seconds before the end the CLI renews it.

    Raises:
        ValueError: The token is too old, or its end is not known.
    """
    # Written this way round so that NaN counts as too old.
    if expires_at is None or not expires_at > time.time() + margin:
        raise ValueError("The sign-in is too old")


def _finite(value: Any) -> float | None:
    """Read a finite number or numeric string.

    Args:
        value: The JSON value.

    Returns:
        The number, or ``None``.
    """
    number = cli_quota._number(value)
    return number if number is not None and math.isfinite(number) else None


def _shown(
    windows: list[dict[str, Any] | None],
    models: list[dict[str, Any] | None] | None = None,
    balance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the quota of an answer, or ``none`` when the answer has no number.

    Args:
        windows: The plan windows; ``None`` entries are dropped.
        models: The limits with a name of their own; ``None`` entries are dropped.
        balance: The balance.

    Returns:
        The quota.
    """
    if any(windows) or any(models or []) or balance:
        return plan_usage._quota(windows, models, balance)
    return plan_usage._quota(status="none")


def _kimi_balance(wallet: Any) -> dict[str, Any] | None:
    """Read the extra credit of a Kimi account, by the rules of the CLI's own usage screen.

    Args:
        wallet: The ``boosterWallet`` of the answer.

    Returns:
        The balance, or ``None`` without a wallet in US dollars.
    """
    wallet = plan_usage._dict(wallet)
    balance = plan_usage._dict(wallet.get("balance"))
    if balance.get("type") != "BOOSTER" or (_finite(balance.get("amount")) or 0) < 1:
        return None
    currency = "USD"
    for part in (plan_usage._dict(wallet.get(key)) for key in ("monthlyChargeLimit", "monthlyUsed")):
        if _finite(part.get("priceInCents")) is not None and _text(part.get("currency")):
            currency = part["currency"]
            break
    if currency != "USD":
        # The interface has no unit for another currency.
        return None
    cents = (_finite(balance.get("amountLeft")) or 0) / _KIMI_UNITS_PER_CENT
    return plan_usage._balance((1 if 0 < cents < 1 else math.floor(cents + 0.5)) / 100, "usd")


def _kimi(provider_id: str) -> dict[str, Any]:
    """Read the windows and the extra credit of a Kimi Code plan.

    Args:
        provider_id: The provider id.

    Returns:
        The quota.

    Raises:
        SignedOutError: The CLI has no sign-in.
        ValueError: The sign-in is too old or belongs to another server, or the read failed.
    """
    env = plan_usage._provider_env(provider_id)
    _only(env.get("KIMI_CODE_BASE_URL"), _KIMI_URL)
    _only(env.get("KIMI_CODE_OAUTH_HOST"), _KIMI_AUTH_URL)
    _only(env.get("KIMI_OAUTH_HOST"), _KIMI_AUTH_URL)
    folder = _folder(env, "KIMI_CODE_HOME", ".kimi-code") / "credentials"
    saved = _saved(folder / "kimi-code.json")
    token = _text(saved.get("access_token"))
    if not token:
        if any(folder.glob("kimi-code-env-*.json")):
            # The CLI names the file this way when the sign-in is for another server.
            raise ValueError("The sign-in belongs to another server")
        raise plan_usage.SignedOutError
    _require_fresh(_finite(saved.get("expires_at")), _KIMI_EXPIRY_SECONDS)
    answer = _object(_get(f"{_KIMI_URL}/usages", token))
    usages = _object(answer.get("usages"))

    def used(key: str) -> tuple[float | None, str | None]:
        """Return the used percent and the reset time of one limit."""
        limit = plan_usage._dict(usages.get(key))
        ratio = _finite(limit.get("used_ratio"))
        return (None if ratio is None else ratio * 100), plan_usage._iso(limit.get("reset_time"))

    return _shown(
        [cli_quota._window(window, *used(key)) for window, key in _KIMI_WINDOWS.items()],
        [plan_usage._limit("Code monthly", *used("limit_month_code"))],
        _kimi_balance(answer.get("boosterWallet")),
    )


def _jwt_end(token: str) -> float | None:
    """Read when a JWT ends, without a check of its signature.

    Args:
        token: The token.

    Returns:
        The epoch seconds, or ``None`` when the token does not say it.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        claims = _json(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return None
    return _finite(plan_usage._dict(claims).get("exp"))


def _cline_token(env: dict[str, str]) -> str:
    """Take Cline's token in the order that the CLI uses.

    Args:
        env: The environment of the provider's process.

    Returns:
        The token.

    Raises:
        SignedOutError: The CLI has no sign-in.
        ValueError: The sign-in is too old, or belongs to another server.
    """
    _only(env.get("CLINE_API_BASE_URL"), _CLINE_URL)
    for name in ("CLINE_ENVIRONMENT_OVERRIDE", "CLINE_ENVIRONMENT"):
        if _text(env.get(name)).lower() in ("staging", "local"):
            raise ValueError("The sign-in belongs to another server")
    own_file = _text(env.get("CLINE_PROVIDER_SETTINGS_PATH"))
    data = _text(env.get("CLINE_DATA_DIR")) or _folder(env, "CLINE_DIR", ".cline") / "data"
    saved = _saved(Path(own_file) if own_file else Path(data) / "settings" / "providers.json")
    cline = plan_usage._dict(plan_usage._dict(saved.get("providers")).get("cline"))
    settings = plan_usage._dict(cline.get("settings"))
    auth = plan_usage._dict(settings.get("auth"))
    _only(settings.get("baseUrl"), _CLINE_URL, f"{_CLINE_URL}/api/v1")
    if token := _text(auth.get("accessToken")):
        has_prefix = token.lower().startswith(_CLINE_TOKEN_PREFIX)
        ends = _finite(auth.get("expiresAt"))
        jwt = token[len(_CLINE_TOKEN_PREFIX) :] if has_prefix else token
        _require_fresh(_jwt_end(jwt) if ends is None else ends / 1000, _CLINE_EXPIRY_SECONDS)
        return token if has_prefix else f"{_CLINE_TOKEN_PREFIX}{token}"
    key = _text(settings.get("apiKey")) or _text(auth.get("apiKey")) or _text(env.get("CLINE_API_KEY"))
    if not key:
        raise plan_usage.SignedOutError
    return key


def _cline_get(path: str, token: str) -> dict[str, Any]:
    """Ask Cline's service.

    Args:
        path: The path under ``/api/v1``.
        token: The token.

    Returns:
        The ``data`` of the answer.

    Raises:
        TypeError: The answer has no ``data`` object.
        ValueError: The service reported a failure.
    """
    answer = _object(_get(f"{_CLINE_URL}/api/v1/{path}", token))
    if answer.get("success") is False:
        raise ValueError("The service reported a failure")
    return _object(answer.get("data"))


def _cline_windows(token: str) -> list[dict[str, Any] | None]:
    """Read the ClinePass windows.

    Args:
        token: The token.

    Returns:
        The windows; empty when the account has no ClinePass, or the service gives no limits.
    """
    try:
        limits = _cline_get("users/me/plan/usage-limits", token).get("limits")
    except (OSError, TypeError, ValueError):
        # The CLI itself does not use this address, so its failure must not hide the balance.
        return []
    return [
        cli_quota._window(window, _finite(item.get("percentUsed")), plan_usage._iso(item.get("resetsAt")))
        for item in map(plan_usage._dict, limits if isinstance(limits, list) else [])
        if (window := _CLINE_WINDOWS.get(_text(item.get("type"))))
    ]


def _cline(provider_id: str) -> dict[str, Any]:
    """Read the credit balance of the active Cline account, and its ClinePass windows.

    Args:
        provider_id: The provider id.

    Returns:
        The quota.

    Raises:
        SignedOutError: The CLI has no sign-in.
        ValueError: The sign-in is not usable, or the read failed.
    """
    token = _cline_token(plan_usage._provider_env(provider_id))
    user = _cline_get("users/me", token)
    organizations = user.get("organizations")
    active = [
        item.get("organizationId")
        for item in map(plan_usage._dict, organizations if isinstance(organizations, list) else [])
        if item.get("active") is True
    ]
    kind, owner = ("organizations", active[0]) if active else ("users", user.get("id"))
    if not _text(owner):
        raise ValueError("The answer names no account")
    amount = _finite(_cline_get(f"{kind}/{quote(_text(owner), safe='')}/balance", token).get("balance"))
    if amount is None:
        raise ValueError("The answer has no balance")
    balance = plan_usage._balance(amount / _CLINE_UNITS_PER_USD, "usd")
    return plan_usage._quota(_cline_windows(token), balance=balance)


def _kilo_token(env: dict[str, str]) -> str:
    """Take the token that Kilo's CLI uses.

    Args:
        env: The environment of the provider's process.

    Returns:
        The token.

    Raises:
        SignedOutError: The CLI has no sign-in.
        ValueError: The sign-in belongs to another server.
    """
    _only(env.get("KILO_API_URL"), _KILO_URL)
    saved = None
    if content := env.get("KILO_AUTH_CONTENT"):
        try:
            saved = _json(content)
        except ValueError:
            # The CLI falls back to its file here too.
            saved = None
    if saved is None:
        saved = _saved(_folder(env, "XDG_DATA_HOME", ".local", "share") / "kilo" / "auth.json")
    entry = plan_usage._dict(plan_usage._dict(saved).get("kilo"))
    token = _text(entry.get({"oauth": "access", "api": "key"}.get(_text(entry.get("type")), "")))
    token = token or _text(env.get("KILO_API_KEY"))
    if not token:
        raise plan_usage.SignedOutError
    if _KILO_TOKEN_WITH_SERVER.match(token):
        raise ValueError("The sign-in belongs to another server")
    return token


def _kilo_pass(provider_id: str) -> dict[str, Any]:
    """Read the month of a Kilo Pass: the used part of its base and bonus credits.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` without a live pass.

    Raises:
        SignedOutError: The CLI has no sign-in.
        TypeError: The answer has another format.
        ValueError: The sign-in is not usable, or the read failed.
    """
    token = _kilo_token(plan_usage._provider_env(provider_id))
    query = {"batch": "1", "input": json.dumps({"0": None}, separators=(",", ":"))}
    answer = _get(f"{_KILO_URL}/api/trpc/kiloPass.getState", token, query)
    item = answer[0] if isinstance(answer, list) and answer else answer
    data = _object(_object(_object(item).get("result")).get("data"))
    state = _object(data["json"]) if "json" in data else data
    if "subscription" not in state:
        raise ValueError("The answer has another format")
    if state["subscription"] is None:
        return plan_usage._quota(status="none")
    subscription = _object(state["subscription"])
    status = subscription.get("status")
    if isinstance(status, str) and status not in _KILO_LIVE:
        return plan_usage._quota(status="none")
    base, usage, bonus = (
        _finite(subscription.get(f"currentPeriod{part}Usd")) for part in ("BaseCredits", "Usage", "BonusCredits")
    )
    if base is None and usage is None:
        return plan_usage._quota(status="none")
    used = plan_usage._share(usage or 0, (base or 0) + (bonus or 0))
    resets_at = plan_usage._iso(subscription.get("nextBillingAt") or subscription.get("nextRenewalAt"))
    return _shown([cli_quota._window("month", used, resets_at)])


def _kilo(provider_id: str) -> dict[str, Any]:
    """Read the balance that Kilo's CLI reports, and add the Kilo Pass.

    Args:
        provider_id: The provider id.

    Returns:
        The quota. ``partial`` holds the status of a Kilo Pass read that failed, so the balance still shows.
    """
    quota = plan_usage._kilo(provider_id)
    kilo_pass = plan_usage._guarded(provider_id, _kilo_pass)
    if kilo_pass["status"] == "ok":
        return {**quota, "windows": kilo_pass["windows"]}
    return quota if kilo_pass["status"] == "none" else {**quota, "partial": kilo_pass["status"]}


def _qwen(provider_id: str) -> dict[str, Any]:
    """Read the week of a Qwen Subscription. The service gives what is left, not what is used.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the service gives no number.

    Raises:
        SignedOutError: The CLI has no Qwen Subscription sign-in.
        ValueError: The sign-in is not usable, or the read failed.
    """
    env = plan_usage._provider_env(provider_id)
    saved = _saved(_folder(env, "QWEN_HOME", ".qwen") / "subscription_credentials.json")
    tokens = plan_usage._dict(saved.get("tokens"))
    token = _text(tokens.get("access_token"))
    if not token:
        raise plan_usage.SignedOutError
    if any(saved.get(key) != value for key, value in _QWEN_CLIENT.items()):
        raise ValueError("The sign-in belongs to another server")
    ends = _finite(tokens.get("expiresAt"))
    _require_fresh(None if ends is None else ends / 1000, _QWEN_EXPIRY_SECONDS)
    answer = _object(_get(_QWEN_URL, token))
    left = answer.get("remainingPercent")
    if left is None:
        return plan_usage._quota(status="none")
    if isinstance(left, bool) or not isinstance(left, int) or not 0 <= left <= 100:
        raise ValueError("The answer has another format")
    resets_at = _finite(answer.get("resetAt"))
    return _shown([cli_quota._window("7d", 100 - left, cli_quota._iso(resets_at / 1000) if resets_at else None)])


READERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "acp:kimi-code": _kimi,
    "acp:cline": _cline,
    "acp:kilo": _kilo,
    "acp:qwen-code": _qwen,
}
