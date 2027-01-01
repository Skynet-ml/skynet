"""Plan usage of the CLIs whose saved key Skynet reads, only after the user allows it in the Usage tab.

IBM Bob, Kimchi, Nova, Stakpak and Autohand have no command that reports the plan usage without a
terminal. Their own screens ask the vendor with the saved sign-in, so these readers send the same
request. The formats come from the source or the published package of each CLI. The rules:

* A reader never writes, renews or deletes a sign-in, and never reads a renewal token.
* A sign-in goes only to the vendor's own fixed host. A CLI that the user points at another host has
  no usage here.
* No error text and no log line holds a sign-in, an email or an answer.
* The config of the user's repository is never read, because a repository could pick the host.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import json
import platform
import re
import socket
import time
import tomllib
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
import yaml
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from requests.structures import CaseInsensitiveDict

from core.local import cli_quota, mac_credentials
from core.local.cli_login_folders import LoginFolderError
from core.local.plan_usage import (
    SignedOutError,
    _balance,
    _CallError,
    _dict,
    _iso,
    _limit,
    _provider_env,
    _quota,
    _share,
    _time,
)

_TIMEOUT_SECONDS = 10.0
_MAX_BYTES = 256 * 1024

_BOB_GATEWAY = "https://api.us-east.bob.ibm.com"
_BOB_HOST = re.compile(r"(?:[a-z0-9-]+\.)*bob\.ibm\.com")
_BOB_SECRET = re.compile(r"([0-9a-f]{32}):([0-9a-f]{32}):((?:[0-9a-f]{2})+)")
# Bob stops using a token this long before it expires.
_BOB_EARLY_SECONDS = 60
# Each team needs its own request; an account with more teams than this would hold the read for too long.
_BOB_MAX_TEAMS = 10
_NODE_ARCH = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}

_KIMCHI_GATEWAYS = {"us": "https://llm.kimchi.dev", "eu": "https://llm.eu.kimchi.dev"}
_KIMCHI_SCOPES = frozenset(
    {"API_KEY", "USER", "TEAM_PER_USER", "TEAM_POOLED", "ORGANIZATION_SOFT", "ORGANIZATION_HARD"}
)

_NOVA_URL = "https://api.compassap.ai/api/ai/usage/quota"
_NOVA_WINDOW_SECONDS = 6 * 3600

_STAKPAK_API = "https://apiv2.stakpak.dev"

_AUTOHAND_API = "https://api.autohand.ai/v1/auth"
_AUTOHAND_FILES = ("config.toml", "config.yaml", "config.yml", "config.json")


def _get(url: str, headers: dict[str, str], *, missing_ok: bool = False) -> dict[str, Any] | None:
    """Send one read to a vendor.

    Args:
        url: An address on the vendor's own host.
        headers: The headers, with the sign-in.
        missing_ok: Whether 404 is an answer.

    Returns:
        The JSON object, or ``None`` for an accepted 404.

    Raises:
        _CallError: The vendor refused the sign-in, or there is no usable answer.
    """

    def sign(request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Add the headers here, because ``requests`` lets a ``.netrc`` entry replace the sign-in.

        Args:
            request: The request.

        Returns:
            The same request with the headers.
        """
        request.headers = CaseInsensitiveDict({**(request.headers or {}), **headers})
        return request

    ends = time.monotonic() + _TIMEOUT_SECONDS
    body = b""
    try:
        with requests.get(url, auth=sign, timeout=_TIMEOUT_SECONDS, allow_redirects=False, stream=True) as response:
            status = response.status_code
            if status == HTTPStatus.OK:
                for chunk in response.iter_content(8192):
                    body += chunk
                    if len(body) > _MAX_BYTES or time.monotonic() > ends:
                        raise _CallError
        if missing_ok and status == HTTPStatus.NOT_FOUND:
            return None
        # A whole number that no float can hold becomes infinite here, which every reader refuses.
        answer = json.loads(body, parse_int=_whole) if status == HTTPStatus.OK else None
    except (requests.RequestException, ValueError, RecursionError):
        # ``from None``: the error of a header that cannot be sent holds the sign-in.
        raise _CallError from None
    if not isinstance(answer, dict):
        raise _CallError
    return answer


def _whole(digits: str) -> float:
    """Read a whole JSON number of any length.

    Args:
        digits: The number's text.

    Returns:
        The number.
    """
    return int(digits) if len(digits) < 20 else float(digits)


def _answer(url: str, headers: dict[str, str]) -> dict[str, Any]:
    """Send one read whose answer must be there.

    Args:
        url: An address on the vendor's own host.
        headers: The headers, with the sign-in.

    Returns:
        The JSON object.
    """
    return _get(url, headers) or {}


def _text(value: Any) -> str | None:
    """Accept a text that is not blank.

    Args:
        value: Any value.

    Returns:
        The text without outer blanks, or ``None``.
    """
    return (value.strip() or None) if isinstance(value, str) else None


def _amount(value: Any) -> float | None:
    """Accept a finite JSON number that is not negative.

    Args:
        value: Any value.

    Returns:
        The number, or ``None``.
    """
    number = None if isinstance(value, str) else cli_quota._finite(value)
    return number if number is not None and number >= 0 else None


def _needed(value: float | None) -> float:
    """Require a number that the plan usage cannot do without.

    Args:
        value: The number, or ``None``.

    Returns:
        The number.

    Raises:
        ValueError: There is none.
    """
    if value is None:
        raise ValueError("The answer has no usable number.")
    return value


def _home(env: dict[str, str]) -> Path:
    """Return the home folder that the CLI sees.

    Args:
        env: The CLI's environment.

    Returns:
        The folder.
    """
    return Path(env.get("HOME") or Path.home())


def _folder(text: str) -> Path:
    """Accept a folder or file from the CLI's environment.

    Args:
        text: Its path.

    Returns:
        The path.

    Raises:
        ValueError: It is relative. The CLI starts it at the user's repository, which is not read.
    """
    path = Path(text)
    if not path.is_absolute():
        raise ValueError("The path is relative.")
    return path


def _config(path: Path) -> dict[str, Any]:
    """Read one of the CLI's own files.

    Args:
        path: A JSON, TOML or YAML file.

    Returns:
        Its content; empty when there is no file.

    Raises:
        ValueError: The file has another format.
        TypeError: The file holds no settings.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    try:
        if path.suffix == ".toml":
            data: Any = tomllib.loads(text)
        elif path.suffix in (".yaml", ".yml"):
            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
    except (ValueError, RecursionError, yaml.YAMLError):
        raise ValueError("The file is not readable.") from None
    if not isinstance(data, dict):
        raise TypeError("The file has no settings.")
    return data


def _keychain(service: str, account: str, name: str) -> str | None:
    """Read one Keychain item of a CLI.

    Args:
        service: The item's service name.
        account: The item's account name.
        name: The CLI's name.

    Returns:
        The item, or ``None`` when there is none.

    Raises:
        ValueError: The user or macOS refused the read, or it took too long.
    """
    try:
        return mac_credentials.keychain(service, account, name)
    except LoginFolderError:
        raise ValueError("The Keychain read did not work.") from None


def _only(url: str, official: str) -> None:
    """Stop before a sign-in goes to a host that is not the vendor's.

    Args:
        url: The address that the CLI is set to use.
        official: The vendor's own address.

    Raises:
        ValueError: The addresses differ.
    """
    if url.strip().rstrip("/") != official:
        raise ValueError("The CLI uses another host.")


def _bob_file_key(home: Path) -> bytes:
    """Build the key of the file that Bob uses when it has no Keychain.

    Args:
        home: The user's home folder.

    Returns:
        The 32-byte key.
    """
    # Bob runs on Node, whose names for the machine differ from Python's.
    machine = platform.machine()
    parts = (str(home), _NODE_ARCH.get(machine.lower(), machine), platform.system(), socket.gethostname())
    salt = "+".join((*parts, getpass.getuser())) + "-bob"
    return hashlib.scrypt(b"IBM Bob", salt=salt.encode(), n=16384, r=8, p=1, dklen=32)


def _bob_secrets(env: dict[str, str]) -> dict[str, Any]:
    """Open the store in which Bob keeps its sign-in.

    Args:
        env: Bob's environment.

    Returns:
        Bob's secrets by name; empty when it has none.

    Raises:
        ValueError: The store cannot be opened.
    """
    home = _home(env)
    folder = home / ".bob" / "settings"
    with_keychain, without = folder / "kr_secrets.enc", folder / "secrets.enc"
    if not with_keychain.exists() and not without.exists():
        return {}
    saved = None
    if env.get("BOB_FORCE_FILE_STORAGE") != "true":
        saved = _keychain("IBM Bob", "__encryption_key__", "IBM Bob")
    # Bob uses only the store that belongs to the key it has, also when the other file is still there.
    path = with_keychain if saved else without
    if not path.exists():
        return {}
    match = _BOB_SECRET.fullmatch(path.read_text(encoding="utf-8").strip())
    if match is None:
        raise ValueError("Bob's sign-in file has another format.")
    key = base64.b64decode(saved, validate=True) if saved else _bob_file_key(home)
    iv, tag, body = (bytes.fromhex(part) for part in match.groups())
    try:
        data = json.loads(AESGCM(key).decrypt(iv, body + tag, None))
    except (ValueError, InvalidTag):
        raise ValueError("Bob's sign-in file cannot be opened.") from None
    return _dict(data)


def _bob_authorization(env: dict[str, str]) -> str:
    """Find Bob's sign-in for the official gateway.

    Args:
        env: Bob's environment.

    Returns:
        The ``Authorization`` header.

    Raises:
        SignedOutError: There is no sign-in.
        ValueError: The sign-in expired, or Bob uses another gateway.
    """
    settings = _config(_home(env) / ".bob" / "settings" / "settings.json")
    _only(env.get("BOB_GATEWAY_URL", _text(settings.get("gatewayUrl")) or _BOB_GATEWAY), _BOB_GATEWAY)
    keys = {key for name in ("BOB_API_KEY", "BOBSHELL_API_KEY") if (key := _text(env.get(name)))}
    if len(keys) > 1:
        raise ValueError("Bob has two different keys.")
    if keys:
        key = keys.pop()
        return f"{'Bearer' if _is_jwt(key) else 'Apikey'} {key}"
    saved = _bob_secrets(env).get(f"bob.auth.tokens-{_BOB_GATEWAY}")
    if not saved:
        raise SignedOutError
    tokens = _dict(json.loads(saved) if isinstance(saved, str) else saved)
    token, expires = _text(tokens.get("token")), _amount(tokens.get("expiresAt"))
    if token is None:
        raise SignedOutError
    if expires is None or expires - _BOB_EARLY_SECONDS <= time.time():
        raise ValueError("Bob must renew its sign-in.")
    return f"Bearer {token}"


def _is_jwt(key: str) -> bool:
    """Tell a signed web token from a plain API key.

    Args:
        key: The key.

    Returns:
        Whether it has three parts with a JSON object in the middle.
    """
    parts = key.split(".")
    if len(parts) != 3:
        return False
    try:
        return isinstance(json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))), dict)
    except ValueError:
        return False


def _bob_region(domain: Any) -> str:
    """Pick the host of one Bob instance.

    Args:
        domain: The instance's ``region_domain``.

    Returns:
        The base address.

    Raises:
        ValueError: The domain is not IBM Bob's.
    """
    name = _text(domain)
    if name is None:
        return _BOB_GATEWAY
    if not _BOB_HOST.fullmatch(name):
        raise ValueError("The instance is on another host.")
    return f"https://{name if name.startswith('api.') else f'api.{name}'}"


def _bob(provider_id: str) -> dict[str, Any]:
    """Read the monthly budget that Bob gives the user in each team.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when no team has a limit.

    Raises:
        ValueError: The answer has another format.
    """
    signed = {"Authorization": _bob_authorization(_provider_env(provider_id))}
    instances = _answer(f"{_BOB_GATEWAY}/admin/v1/profile", signed)["instances"]
    teams = [(_dict(instance), _dict(team)) for instance in instances for team in _dict(instance).get("teams") or []]
    if len(teams) > _BOB_MAX_TEAMS:
        raise ValueError("The account has too many teams.")
    limits: list[tuple[str, float | None, str | None]] = []
    for instance, team in teams:
        ids = [_text(value) for value in (instance["instance_id"], team["id"], instance["user_id"])]
        if None in ids:
            raise ValueError("A team has no id.")
        instance_id, team_id, user_id = (str(value) for value in ids)
        used = _answer(
            f"{_bob_region(instance.get('region_domain'))}/admin/v1/teams/{quote(team_id, safe='')}"
            f"/users/{quote(user_id, safe='')}",
            {**signed, "x-instance-id": instance_id, "x-team-id": team_id},
        )
        # Bob treats a limit of null or 0 as no limit.
        if used["budget_limit"] is None or not (limit := _needed(_amount(used["budget_limit"]))):
            continue
        renews = instance.get("refresh_at")
        resets_at = _iso(renews) if isinstance(renews, str) else cli_quota._iso(renews)
        limits.append((_text(team.get("name")) or "Bob", _share(_needed(_amount(used["usage"])), limit), resets_at))
    if not limits:
        return _quota(status="none")
    if len(limits) == 1:
        return _quota([cli_quota._window("month", *limits[0][1:])])
    return _quota(models=[_limit(f"{name} monthly", share, resets_at) for name, share, resets_at in limits])


def _kimchi_gateway(env: dict[str, str], config: dict[str, Any]) -> str:
    """Pick the gateway that Kimchi uses.

    Args:
        env: Kimchi's environment.
        config: The user's own Kimchi config.

    Returns:
        The base address.

    Raises:
        ValueError: The gateway is not one of Kimchi's own.
    """
    custom = (env.get("KIMCHI_BASE_URL") or "").strip().rstrip("/")
    # Kimchi ignores a value that is not a web address.
    if not re.match(r"https?://[^/]", custom):
        custom = str(config.get("llmEndpoint") or "").rstrip("/")
    regions = (*_KIMCHI_GATEWAYS, "self-hosted")
    region = next((name for name in (env.get("KIMCHI_REGION"), config.get("region")) if name in regions), "us")
    gateway = custom.removesuffix("/openai/v1") or _KIMCHI_GATEWAYS.get(region)
    if gateway is None or gateway not in _KIMCHI_GATEWAYS.values():
        raise ValueError("Kimchi uses another host.")
    return gateway


def _kimchi_headers(env: dict[str, str], config: dict[str, Any]) -> dict[str, str]:
    """Find Kimchi's sign-in in the order that Kimchi uses.

    Args:
        env: Kimchi's environment.
        config: The user's own Kimchi config.

    Returns:
        The headers.

    Raises:
        SignedOutError: There is no sign-in.
    """
    key = _text(env.get("KIMCHI_API_KEY")) or _text(config.get("apiKey")) or _text(config.get("api_key"))
    if key:
        return {"Authorization": f"Bearer {key}"}
    folders = [_home(env) / ".config" / "kimchi" / "harness"]
    if env.get("KIMCHI_CODING_AGENT_DIR"):
        folders.insert(0, _folder(env["KIMCHI_CODING_AGENT_DIR"]))
    for folder in folders:
        entry = _dict(_config(folder / "auth.json").get("kimchi-dev"))
        if entry.get("type") == "oauth" and (token := _text(entry.get("access"))):
            organization = _text(entry.get("orgId"))
            return {
                "Authorization": f"Bearer {token}",
                **({"X-CastAi-Organization-Id": organization} if organization else {}),
            }
        if entry.get("type") == "api_key" and (token := _text(entry.get("key"))):
            return {"Authorization": f"Bearer {token}"}
    raise SignedOutError


def _dollars(value: Any) -> float:
    """Read an amount such as ``12.5`` or ``$12.50``.

    Args:
        value: The number or text.

    Returns:
        The amount.

    Raises:
        ValueError: It is not an amount.
    """
    if isinstance(value, str):
        value = float("".join(value.lower().split()).replace("$", "").replace("usd", "").replace(",", ".", 1))
    return _needed(_amount(value))


def _kimchi(provider_id: str) -> dict[str, Any]:
    """Read Kimchi's credit balance and the budget that is closest to its limit.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the account has no balance and no limit.

    Raises:
        ValueError: An answer has another format.
    """
    env = _provider_env(provider_id)
    config = _config(_home(env) / ".config" / "kimchi" / "config.json")
    gateway, headers = _kimchi_gateway(env, config), _kimchi_headers(env, config)
    credits = _answer(f"{gateway}/v1/credits", headers)
    fields = {"serverless", "tier", "is_paid_tier", "isPaidTier", "remaining", "billing_status", "billingStatus"}
    if not (fields | {"has_credits", "hasCredits"}) & credits.keys():
        raise ValueError("The credits answer has another format.")
    left = None if credits.get("serverless") is False else credits.get("remaining")
    balance = None if left in (None, "") else _balance(_dollars(left), "usd")

    shares = []
    starts_at = ends_at = None
    budget = _get(f"{gateway}/v1/budget", headers, missing_ok=True)
    if budget is not None:
        starts_at, ends_at = (_time(_dict(budget["period"])[name]) for name in ("startTime", "endTime"))
        for entry in budget.get("budgets") or []:
            if entry["scope"] not in _KIMCHI_SCOPES:
                raise ValueError("The budget has another format.")
            limit, spent = _dollars(entry["budgetLimitUsd"]), _dollars(entry["totalSpendUsd"])
            if limit > 0:
                shares.append(spent / limit * 100)
    if not shares:
        return _quota(balance=balance) if balance else _quota(status="none")
    # Kimchi's own status line shows only the budget that is closest to its limit.
    share, resets_at = max(shares), _iso(ends_at.isoformat()) if ends_at else None
    if starts_at and ends_at and 27 <= (ends_at - starts_at).days <= 32:
        return _quota([cli_quota._window("month", share, resets_at)], balance=balance)
    return _quota(models=[_limit("Budget", share, resets_at)], balance=balance)


def _either(data: dict[str, Any], camel: str) -> Any:
    """Read a field that Nova's service writes in one of two styles.

    Args:
        data: The object.
        camel: The camel-case name.

    Returns:
        The value, or ``None``.
    """
    value = data.get(camel)
    return data.get(re.sub(r"([A-Z])", r"_\1", camel).lower()) if value is None else value


def _nova_key(env: dict[str, str]) -> str:
    """Find Nova's key.

    Nova can also keep it in ``credentials.enc``. How it builds that file's key is not clear from the
    published package, so such a sign-in has no usage here.

    Args:
        env: Nova's environment.

    Returns:
        The key.

    Raises:
        SignedOutError: There is no key.
        ValueError: The key is only in the file, or is of the kind with which Nova reads no usage.
    """
    key = _keychain("compass-cli", "compass-api-key", "Nova") or _text(env.get("COMPASS_API_KEY"))
    if key is None:
        home = _home(env)
        if any((home / folder / "credentials.enc").exists() for folder in (".nova", ".compass")):
            raise ValueError("Nova keeps its key in a file that cannot be opened.")
        raise SignedOutError
    if key.startswith("ncp1_"):
        raise ValueError("Nova reads no usage with this kind of key.")
    return key


def _nova(provider_id: str) -> dict[str, Any]:
    """Read Nova's monthly share and its token window.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the plan reports no limit.

    Raises:
        ValueError: The answer has another format.
    """
    headers = {"X-API-Key": _nova_key(_provider_env(provider_id)), "Content-Type": "application/json"}
    answer = _answer(_NOVA_URL, headers)
    if not isinstance(answer.get("allowed"), bool) or answer.get("success") is False:
        raise ValueError("The answer has another format.")
    quota = _dict(answer.get("quota"))

    def pick(name: str) -> Any:
        """Read a field from the answer, or else from its quota.

        Args:
            name: The camel-case name.

        Returns:
            The value, or ``None``.
        """
        value = _either(answer, name)
        return _either(quota, name) if value is None else value

    windows = []
    if (monthly := pick("monthlyAmountUsagePercentage")) is not None:
        windows.append(cli_quota._window("month", _needed(_amount(monthly)), _iso(pick("monthlyAmountResetAt"))))
    models = []
    limit = _amount(_either(_dict(quota.get("limits")) or quota, "generalLimit"))
    if limit:
        usage = _dict(quota.get("usage"))
        left = _amount(_either(quota, "remainingGeneral"))
        if left is None:
            left = _amount(_either(quota, "generalRemaining"))
        used = limit - left if left is not None else _amount(_either(usage, "totalTokens"))
        if used is None:
            used = _amount(_either(usage, "generalUsed"))
        if used is not None:
            hours = (_amount(_either(quota, "windowSeconds")) or _NOVA_WINDOW_SECONDS) / 3600
            resets_at = pick("quotaResetAt") or _either(quota, "windowEnd")
            if resets_at is None and not windows:
                resets_at = pick("nextResetAt")
            models.append(_limit(f"{hours:g}h session", _share(max(used, 0), limit), _iso(resets_at)))
    if windows or models:
        return _quota(windows, models)
    if not quota:
        raise ValueError("The answer has no quota.")
    return _quota(status="none")


def _stakpak_profile(home: Path, name: str) -> dict[str, Any]:
    """Read one Stakpak profile, with the values that it takes from the ``all`` profile.

    Args:
        home: The user's home folder.
        name: The profile name.

    Returns:
        The profile; empty when the file has none.
    """
    profiles = _dict(_config(home / ".stakpak" / "config.toml").get("profiles"))
    shared, own = _dict(profiles.get("all")), _dict(profiles.get(name))
    return {**shared, **own, "providers": {**_dict(shared.get("providers")), **_dict(own.get("providers"))}}


def _stakpak_key(env: dict[str, str], home: Path, name: str, profile: dict[str, Any]) -> str:
    """Find Stakpak's key in the order that Stakpak uses.

    Args:
        env: Stakpak's environment.
        home: The user's home folder.
        name: The profile name.
        profile: The profile.

    Returns:
        The key.

    Raises:
        SignedOutError: There is no key.
    """
    provider = _dict(profile["providers"].get("stakpak"))
    # An environment value replaces the profile's key, also when it is empty.
    found = [env.get("STAKPAK_API_KEY", profile.get("api_key")), _dict(provider.get("auth")).get("key")]
    found.append(provider.get("api_key"))
    key = next((text for value in found if (text := _text(value))), None)
    if key is None:
        older = _config(home / ".stakpak" / "auth.toml")
        entries = (_dict(_dict(older.get(group)).get("stakpak")) for group in (name, "all"))
        key = next((text for entry in entries if (text := _text(entry.get("key")))), None)
    if key is None:
        raise SignedOutError
    return key


def _stakpak(provider_id: str) -> dict[str, Any]:
    """Read Stakpak's credit balance in US dollars.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the account has no credits feature or no limit.

    Raises:
        ValueError: An answer has another format, or Stakpak uses another host.
    """
    env = _provider_env(provider_id)
    home, name = _home(env), env.get("STAKPAK_PROFILE") or "default"
    if name == "all":
        raise ValueError("Stakpak refuses this profile name.")
    profile = _stakpak_profile(home, name)
    key = _stakpak_key(env, home, name, profile)
    _only(str(env.get("STAKPAK_API_ENDPOINT", profile.get("api_endpoint", _STAKPAK_API))), _STAKPAK_API)
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "Stakpak"}
    account = _answer(f"{_STAKPAK_API}/v1/account", headers)
    owner = _text(_dict(account.get("scope")).get("name")) or _text(account.get("username"))
    if owner is None or owner in (".", ".."):
        raise ValueError("The account has no name.")
    features = _answer(f"{_STAKPAK_API}/v2/{quote(owner, safe='')}/billing", headers)["features"]
    if not isinstance(features, dict):
        raise TypeError("The billing answer has another format.")
    credits = _dict(features.get("credits"))
    if credits.get("unlimited") is True or credits.get("balance") is None:
        return _quota(status="none")
    return _quota(balance=_balance(_needed(cli_quota._finite(credits["balance"])), "usd"))


def _autohand_expired(value: Any) -> bool:
    """Apply Autohand's own rule for a saved session.

    Args:
        value: ``auth.expiresAt``.

    Returns:
        Whether it is over; Autohand uses a session with no readable end.
    """
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value / 1000 < time.time()
    ends = value if isinstance(value, datetime) else _time(value)
    return ends is not None and ends.timestamp() < time.time()


def _autohand_token(env: dict[str, str], config: dict[str, Any]) -> str:
    """Pick the sign-in whose plan Autohand itself reports.

    Args:
        env: Autohand's environment.
        config: The user's Autohand config.

    Returns:
        The token.

    Raises:
        SignedOutError: There is no sign-in.
        ValueError: The session is over, or the key is for another host.
    """
    auth, cloud = _dict(config.get("auth")), _dict(config.get("autohandai"))
    given, login = _text(env.get("AUTOHAND_API_KEY")), _text(auth.get("token"))
    on_cloud = config.get("provider") == "autohandai" and cloud.get("plan") != "local"
    by_account = cloud.get("authMode") == "account"
    host = _text(cloud.get("baseUrl"))
    official = host is None or re.match(r"https://(?:[a-z0-9-]+\.)*autohand\.ai(?:/|$)", host) is not None
    if given and on_cloud and by_account and official:
        return given
    own = _text(cloud.get("accountToken" if by_account else "apiKey")) if on_cloud else None
    # An account session wins over the older account token; a plan key wins over the session.
    if own and own != "replace-me" and not (by_account and login):
        if not official:
            raise ValueError("Autohand uses another host.")
        return own
    if login is None:
        if given is None:
            raise SignedOutError
        return given
    if not login.startswith("ahc_") and _autohand_expired(auth.get("expiresAt")):
        raise ValueError("The Autohand session is over.")
    return login


def _autohand_window(value: Any) -> tuple[float, str | None] | None:
    """Read one of Autohand's limits.

    Args:
        value: ``{used, remaining, limit, resetAt}``, or ``None``.

    Returns:
        The used percent and the reset time, or ``None`` when there is no limit.

    Raises:
        ValueError: It has another format.
    """
    if value is None:
        return None
    window = _dict(value)
    used = _needed(_amount(window["used"]))
    if window["limit"] is None:
        return None
    limit = _needed(_amount(window["limit"]))
    if window["remaining"] is not None:
        used = limit - _needed(_amount(window["remaining"]))
    # Autohand shows nothing left for a limit of 0.
    return max(used, 0) / limit * 100 if limit else 100.0, _iso(window["resetAt"])


def _autohand(provider_id: str) -> dict[str, Any]:
    """Read the time windows of the Autohand plan.

    Args:
        provider_id: The provider id.

    Returns:
        The quota; ``none`` when the plan has no limit.

    Raises:
        ValueError: The answer has another format, or Autohand cannot report the usage now.
    """
    env = _provider_env(provider_id)
    _only(_text(env.get("AUTOHAND_AUTH_API_URL")) or _AUTOHAND_API, _AUTOHAND_API)
    if env.get("AUTOHAND_CONFIG"):
        path = _folder(env["AUTOHAND_CONFIG"])
    else:
        named = _text(env.get("AUTOHAND_HOME"))
        folder = _folder(named) if named else _home(env) / ".autohand"
        path = next((folder / name for name in _AUTOHAND_FILES if (folder / name).exists()), folder / "config.json")
    config = _config(path)
    token = _autohand_token(env, config)
    headers = {"Authorization": f"Bearer {token}", "Cookie": f"auth_session={token}"}
    account = _text(env.get("AUTOHAND_ACCOUNT_ID")) or _text(_dict(config.get("api")).get("accountId"))
    if account:
        headers["X-Autohand-Account-Id"] = account
    plan = _dict(_answer(f"{_AUTOHAND_API}/me", headers)["entitlement"])
    if not isinstance(plan["tier"], str):
        raise TypeError("The answer has no plan.")
    if plan.get("quota") is None:
        return _quota(status="none")
    quota = _dict(plan["quota"])
    if quota.get("available") is not True or quota["window5h"] is None or quota["week"] is None:
        raise ValueError("Autohand cannot report the usage now.")
    found = {name: _autohand_window(quota.get(name)) for name in ("window5h", "window24h", "week", "month")}
    names = (("5h", "window5h"), ("7d", "week"), ("month", "month"))
    windows = [cli_quota._window(name, *limit) for name, key in names if (limit := found[key])]
    day = found["window24h"]
    models = [_limit("24h session", *day)] if day else []
    return _quota(windows, models) if windows or models else _quota(status="none")


READERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "acp:autohand": _autohand,
    "acp:bob": _bob,
    "acp:kimchi": _kimchi,
    "acp:nova": _nova,
    "acp:stakpak": _stakpak,
}
