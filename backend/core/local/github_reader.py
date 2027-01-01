"""Read GitHub's API with the Mac's own ``gh`` login, for the pull requests that a local chat watches.

``gh`` keeps its token to itself: Skynet runs ``gh api`` and never sees it.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from ..api.errors import DomainError
from ..connectors.github import API_URL, PROVIDER
from ..connectors.github_follow_up import GitHubReader
from ..connectors.github_repo import RepoFetchError
from ..connectors.transport import label
from .git_access import _require_gh, _run

_TIMEOUT_SECONDS = 60.0
_STATUS = re.compile(r"\(HTTP (\d{3})\)")
# ``gh`` ends with this code when nobody signed in.
_NOT_SIGNED_IN = 4


def _refused(status: int) -> DomainError:
    """Build the error of a refused read, as the web's own reader raises it.

    Args:
        status: GitHub's HTTP status.

    Returns:
        The error.
    """
    return DomainError("connectors.provider_error", status=502, provider=label(PROVIDER), status_code=status)


def _unreachable() -> DomainError:
    """Build the error of a read that says nothing about the request, so a later check tries again.

    Returns:
        The error.
    """
    return DomainError("connectors.unreachable", status=502, provider=label(PROVIDER))


def _api(url: str, params: dict[str, Any] | None = None) -> str:
    """Read one address of GitHub's API.

    Args:
        url: The address under :data:`API_URL`.
        params: The query.

    Returns:
        The answer's text.

    Raises:
        DomainError: When ``gh`` is missing or signed out, or GitHub refuses or does not answer.
    """
    fields = [part for name, value in (params or {}).items() for part in ("-f", f"{name}={value}")]
    try:
        # The method is fixed: with a field and no method, ``gh`` would send a POST.
        argv = [_require_gh(), "api", "--hostname", "github.com", "--method", "GET", url.removeprefix(f"{API_URL}/")]
        result = _run([*argv, *fields], _TIMEOUT_SECONDS)
    except RepoFetchError as error:
        raise _refused(401) from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _unreachable() from error
    if result.returncode == 0:
        return result.stdout
    if result.returncode == _NOT_SIGNED_IN:
        raise _refused(401)
    status = _STATUS.search(result.stderr)
    # GitHub answers a rate limit with 403 too, and that one ends by itself.
    if status is None or status[1] == "429" or "rate limit" in result.stderr.lower():
        raise _unreachable()
    raise _refused(int(status[1]))


def _document(url: str, params: dict[str, Any] | None) -> Any:
    """Read one JSON document.

    Args:
        url: The address.
        params: The query.

    Returns:
        The document.

    Raises:
        DomainError: As in :func:`_api`, and for an answer that is not JSON.
    """
    text = _api(url, params)
    try:
        return json.loads(text)
    except ValueError as error:
        raise _unreachable() from error


GH_READER = GitHubReader(json=_document, file=lambda url: (_api(url).encode(), False))
