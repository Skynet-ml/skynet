"""Ask Factory how much of a Droid subscription is used.

The request is the one of Droid's own ``/limits`` screen. Factory does not document it, so the caller must
accept only what it can read. No error text and no log line holds the token or the answer.
"""

from __future__ import annotations

import json
import time
from http import HTTPStatus
from typing import Any

import requests
from requests.structures import CaseInsensitiveDict

_LIMITS_URL = "https://api.factory.ai/api/billing/limits"
_TIMEOUT_SECONDS = 10.0
_MAX_BYTES = 256 * 1024


class DroidSignInRefusedError(RuntimeError):
    """Factory did not accept the token, so the user must open Droid to renew it."""


def read_limits(token: str) -> dict[str, Any] | None:
    """Read the limits of the account that a token belongs to.

    Args:
        token: The access token.

    Returns:
        The JSON answer, or ``None`` when there is no usable one.

    Raises:
        DroidSignInRefusedError: Factory refused the token.
    """

    def sign(request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Add the token here, because ``requests`` lets a ``.netrc`` entry replace the header."""
        request.headers = CaseInsensitiveDict({**(request.headers or {}), "Authorization": f"Bearer {token}"})
        return request

    ends = time.monotonic() + _TIMEOUT_SECONDS
    body = b""
    try:
        with requests.get(
            _LIMITS_URL, auth=sign, timeout=_TIMEOUT_SECONDS, allow_redirects=False, stream=True
        ) as response:
            status = response.status_code
            if status == HTTPStatus.OK:
                for chunk in response.iter_content(8192):
                    body += chunk
                    if len(body) > _MAX_BYTES or time.monotonic() > ends:
                        return None
    except (requests.RequestException, ValueError):
        # ``ValueError``: a token with a character that no header can hold.
        return None
    if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        raise DroidSignInRefusedError
    if status != HTTPStatus.OK:
        return None
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, dict) else None
