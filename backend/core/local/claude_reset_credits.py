"""Read and use the limit resets of a Claude subscription, as T3 Code does.

The rules follow T3 Code (``claudeResetCredits.ts`` and ``resetCreditCoordinator.ts``),
MIT License, Copyright (c) 2026 T3 Tools Inc.

Claude Code has no command for the resets, so this module asks Claude's own service with the
sign-in token of the account's Claude Code folder. The token stays in memory. It goes only to
``api.anthropic.com`` over HTTPS, and no request follows a redirect. This module never renews
the token and never writes it.

On a Mac, Claude Code keeps its sign-in in the keychain and not in a file. T3 Code does not read
it there, and this module does the same, so a Mac shows no Claude resets.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from requests.structures import CaseInsensitiveDict

_API_BASE = "https://api.anthropic.com"
_PROGRAM = "cedar_ember"
_GRANT_ID = re.compile(r"[a-z0-9_-]{1,40}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", re.ASCII)
_READ_SECONDS = 10.0
_CLAIM_SECONDS = 25.0
_SUCCESS = range(200, 300)
_ON_MAC = sys.platform == "darwin"
# The order in which the panel lists the kinds.
_KINDS = ("session", "weekly", "fable", "full")
_OUTCOMES = {
    "reset": "reset",
    "not_limited": "nothingToReset",
    "already_used": "alreadyRedeemed",
    "ineligible": "noCredit",
}
# After these, Claude can still have used the reset, so the next try must name the same request.
_UNANSWERED = frozenset({"requestFailed", "unconfirmed"})


class ClaudeResetError(Exception):
    """A reset that Claude did not confirm, with a code that is safe to show."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: ``malformedCredit``, ``loginUnreadable``, ``accountUnreadable``, ``signedOut``,
                ``rateLimited``, ``coolingDown``, ``unconfirmed`` or ``requestFailed``.
        """
        super().__init__(reason)
        self.reason = reason


class ResetRequests:
    """Run one reset at a time for each account, and keep its request id until the service answers."""

    def __init__(self) -> None:
        """Start with no request."""
        self._locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._pending: dict[str, str] = {}

    def redeem(self, key: str, claim: Callable[[str], str], settled: Callable[[str], bool]) -> str:
        """Use one reset.

        Args:
            key: Names the account.
            claim: Sends the request with the given id and gives the answer.
            settled: Tells whether an answer ends the request.

        Returns:
            The answer of ``claim``.

        Raises:
            ClaudeResetError: When ``claim`` raises it.
        """
        with self._locks[key]:
            request_id = self._pending.setdefault(key, str(uuid.uuid4()))
            try:
                answer = claim(request_id)
            except ClaudeResetError as error:
                if error.reason not in _UNANSWERED:
                    del self._pending[key]
                raise
            if settled(answer):
                del self._pending[key]
            return answer


def config_dir(env: Mapping[str, str]) -> Path:
    """Return the folder where Claude Code keeps an account's sign-in.

    Args:
        env: The environment that the account's ``claude`` gets.

    Returns:
        The folder.
    """
    folder = env.get("CLAUDE_CONFIG_DIR")
    return Path(folder) if folder else Path.home() / ".claude"


def _account_file(env: Mapping[str, str]) -> Path:
    """Return the file where Claude Code names the signed-in account.

    Args:
        env: The environment that the account's ``claude`` gets.

    Returns:
        The file: in the account's own folder, or in the home folder when there is none.
    """
    return Path(env.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"


def _text_in(path: Path, group: str, name: str) -> str | None:
    """Read one text value from a JSON file.

    Args:
        path: The file.
        group: The object that holds the value.
        name: The value's name.

    Returns:
        The value without outer spaces, or ``None`` when the file or the value is not there.

    Raises:
        TypeError: When the file has another shape.
        ValueError: When the file is not JSON.
        OSError: When the file cannot be read.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    entry = data.get(group, {}) if isinstance(data, dict) else None
    value = entry.get(name, "") if isinstance(entry, dict) else None
    if not isinstance(value, str):
        raise TypeError("unexpected shape")
    return value.strip() or None


def _access_token(env: Mapping[str, str]) -> str | None:
    """Read the sign-in token of an account.

    Args:
        env: The environment that the account's ``claude`` gets.

    Returns:
        The token, or ``None`` when there is no saved sign-in, and always on a Mac.
    """
    if _ON_MAC:
        return None
    return _text_in(config_dir(env) / ".credentials.json", "claudeAiOauth", "accessToken")


def _send(
    method: str, path: str, token: str, version: str, seconds: float, body: dict[str, str] | None = None
) -> requests.Response:
    """Send one request to Claude's service.

    Args:
        method: The HTTP method.
        path: The path and query.
        token: The sign-in token.
        version: The version of the installed Claude Code.
        seconds: The time limit.
        body: The JSON body, if any.

    Returns:
        The response.
    """

    def sign(request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Add the token here, because ``requests`` lets a ``.netrc`` entry replace the header."""
        request.headers = CaseInsensitiveDict({**(request.headers or {}), "Authorization": f"Bearer {token}"})
        return request

    return requests.request(
        method,
        f"{_API_BASE}{path}",
        headers={"anthropic-beta": "oauth-2025-04-20", "User-Agent": f"claude-cli/{version} (external, cli)"},
        json=body,
        auth=sign,
        timeout=seconds,
        allow_redirects=False,
    )


def _time(value: Any) -> datetime | None:
    """Read a complete ISO time.

    Args:
        value: The JSON value.

    Returns:
        The time in UTC, or ``None`` when it is not complete or not in the calendar.
    """
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _is_grant(grant: Any) -> bool:
    """Tell whether an entry has the shape of a grant.

    Args:
        grant: The JSON value.

    Returns:
        Whether each known field has its type.
    """
    if not isinstance(grant, dict):
        return False
    left, ends_at = grant.get("resets_left"), grant.get("ends_at")
    return (
        isinstance(grant.get("id"), str)
        and _GRANT_ID.fullmatch(grant["id"]) is not None
        and isinstance(left, int)
        and not isinstance(left, bool)
        and left >= 0
        and (ends_at is None or isinstance(ends_at, str))
        and all(isinstance(grant.get(name, False), bool) for name in ("paused", "usable_now", "gives_back_weekly"))
        and isinstance(grant.get("clears", []), list)
    )


def _is_live(grant: dict[str, Any], now: datetime) -> bool:
    """Tell whether the user can use a grant now.

    Args:
        grant: A grant with a valid shape.
        now: The current time.

    Returns:
        Whether it is usable, not paused and not expired.
    """
    if grant.get("paused") or not grant.get("usable_now"):
        return False
    if grant.get("ends_at") is None:
        return True
    ends_at = _time(grant["ends_at"])
    return ends_at is not None and ends_at > now


def _kind(grant: dict[str, Any]) -> str:
    """Name what a grant refills, with Claude Code's own grouping.

    Args:
        grant: A grant with a valid shape.

    Returns:
        One of :data:`_KINDS`.
    """
    if grant.get("gives_back_weekly"):
        return "fable"
    if grant.get("type") in ("session", "weekly", "full"):
        return grant["type"]
    clears = grant.get("clears", [])
    session, other = "five_hour" in clears, any(limit != "five_hour" for limit in clears)
    if session == other:
        return "full"
    return "session" if session else "weekly"


def _expiry(grant: dict[str, Any] | None) -> str | None:
    """Return when a grant ends.

    Args:
        grant: The grant, if any.

    Returns:
        The ISO UTC time, or ``None``.
    """
    ends_at = _time((grant or {}).get("ends_at"))
    return ends_at.isoformat() if ends_at else None


def parse_credits(block: Any, now: datetime) -> dict[str, Any] | None:
    """Read the resets that Claude offers.

    Args:
        block: The ``cedar_ember`` object of the usage answer.
        now: The current time.

    Returns:
        ``{resets_available, resets_expire_at, next_id, options}``, or ``None`` when the account can
        have none or the block has another shape. Each option is ``{id, kind, count, expires_at}``.
        A grant that is not valid does not hide the others.
    """
    if not isinstance(block, dict) or block.get("eligible") is not True:
        return None
    grants, next_id = block.get("grants", []), block.get("next_grant_id")
    if not isinstance(grants, list) or not (next_id is None or isinstance(next_id, str)):
        return None
    live = [grant for grant in grants if _is_grant(grant) and _is_live(grant, now)]
    upcoming = next((grant for grant in live if grant["id"] == next_id), None)
    if upcoming is None:
        return {"resets_available": 0, "resets_expire_at": None, "next_id": None, "options": []}
    options = []
    for kind in _KINDS:
        same = [grant for grant in live if grant["resets_left"] and _kind(grant) == kind]
        if same:
            count = sum(grant["resets_left"] for grant in same)
            options.append({"id": same[0]["id"], "kind": kind, "count": count, "expires_at": _expiry(same[0])})
    return {
        "resets_available": sum(grant["resets_left"] for grant in live),
        "resets_expire_at": _expiry(upcoming),
        "next_id": upcoming["id"],
        "options": options,
    }


def read_credits(env: Mapping[str, str], version: Callable[[], str | None]) -> dict[str, Any] | None:
    """Ask Claude which resets an account has.

    Args:
        env: The environment that the account's ``claude`` gets.
        version: Reads the version of the installed Claude Code. It runs only when there is a token.

    Returns:
        The document from :func:`parse_credits`, or ``None`` after any failure, so the limits still show.
    """
    try:
        token = _access_token(env)
        number = version() if token else None
        if not token or not number:
            return None
        response = _send("GET", f"/api/oauth/usage?{_PROGRAM}=1&skip_spend=1", token, number, _READ_SECONDS)
        body = response.json() if response.status_code in _SUCCESS else None
    except (OSError, TypeError, ValueError):
        return None
    return parse_credits(body.get(_PROGRAM), datetime.now(UTC)) if isinstance(body, dict) else None


def claim_reset(env: Mapping[str, str], version: str, grant_id: str, request_id: str) -> str:
    """Use one reset of an account.

    Args:
        env: The environment that the account's ``claude`` gets.
        version: The version of the installed Claude Code.
        grant_id: The grant to use.
        request_id: The id of this request. Claude counts two requests with one id as one.

    Returns:
        ``reset``, ``nothingToReset``, ``alreadyRedeemed`` or ``noCredit``.

    Raises:
        ClaudeResetError: When Claude did not confirm the reset.
    """
    if not _GRANT_ID.fullmatch(grant_id) or not _REQUEST_ID.fullmatch(request_id):
        raise ClaudeResetError("malformedCredit")
    try:
        token = _access_token(env)
    except (OSError, TypeError, ValueError):
        raise ClaudeResetError("loginUnreadable") from None
    try:
        organization = _text_in(_account_file(env), "oauthAccount", "organizationUuid")
    except (OSError, TypeError, ValueError):
        raise ClaudeResetError("accountUnreadable") from None
    if not token or not organization:
        raise ClaudeResetError("signedOut")
    path = f"/api/organizations/{quote(organization, safe='')}/reset_rate_limits"
    claim = {"program": _PROGRAM, "grant_id": grant_id, "request_id": request_id}
    try:
        response = _send("POST", path, token, version, _CLAIM_SECONDS, claim)
        if response.status_code == 429:
            raise ClaudeResetError("rateLimited")
        if response.status_code in (401, 403):
            raise ClaudeResetError("signedOut")
        body = response.json() if response.status_code in _SUCCESS else None
    except (OSError, ValueError):
        raise ClaudeResetError("requestFailed") from None
    result = body.get("result") if isinstance(body, dict) else None
    if result == "cooldown":
        raise ClaudeResetError("coolingDown")
    if result == "unavailable":
        raise ClaudeResetError("unconfirmed")
    outcome = _OUTCOMES.get(result) if isinstance(result, str) else None
    if outcome is None:
        raise ClaudeResetError("requestFailed")
    return outcome
