"""HTTP plumbing shared by the connectors: one error mapping, capped downloads.

Every provider talks plain HTTPS through :mod:`httpx`; this module turns
transport failures and the usual status codes into the same domain errors
so the UI shows one message per situation whichever service was behind it.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..api.errors import DomainError
from ..config import settings
from .tabular import download_ceiling

PROVIDER_LABELS = {
    "huggingface": "Hugging Face",
    "github": "GitHub",
    "gitlab": "GitLab",
    "kaggle": "Kaggle",
    "google_drive": "Google Drive",
    "bigquery": "BigQuery",
    "langfuse": "Langfuse",
    "langsmith": "LangSmith",
    "notion": "Notion",
    "supabase": "Supabase",
    "mcp": "MCP",
}
API_TIMEOUT = httpx.Timeout(30.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(30.0, read=300.0)
# One pooled client for every provider: a browse fans out into many calls to
# the same host (probes, pages), and reusing the TLS connection saves a
# handshake on each of them.
CLIENT = httpx.Client(follow_redirects=True, limits=httpx.Limits(max_connections=64, max_keepalive_connections=32))


def label(provider: str) -> str:
    """Human name of a provider slug for error messages.

    Args:
        provider: The slug.

    Returns:
        The display name, or the slug itself when unknown.
    """
    return PROVIDER_LABELS.get(provider, provider)


class SecondaryLimitError(DomainError):
    """GitHub's secondary rate limit, with the code and status of a refusal, because runs steer by those."""


class BadTokenError(DomainError):
    """The host does not accept the token itself, with the code and status of a refusal, because runs steer by those."""


def _secondary_limit(response: httpx.Response) -> bool:
    """Tell whether a 403 of GitHub is its secondary rate limit, which leaves calls in the quota.

    Args:
        response: The 403.

    Returns:
        True when the ``retry-after`` header or the message says so.
    """
    if "retry-after" in response.headers:
        return True
    try:
        # A download checks the status before it reads the body.
        return b"secondary rate limit" in response.read().lower()
    except (httpx.HTTPError, httpx.StreamError):
        return False


def raise_for_status(response: httpx.Response, provider: str) -> None:
    """Map an error status to a domain error.

    Args:
        response: The provider's response.
        provider: Connector name for the message.

    Raises:
        SecondaryLimitError: GitHub's secondary rate limit, as ``rejected``.
        BadTokenError: 401, as ``rejected``.
        DomainError: 429, or 403 with no calls left, as ``rate_limited``;
            other 403 as ``rejected``, 404 as ``not_found``, anything
            else 4xx/5xx as ``provider_error``.
    """
    status = response.status_code
    if status < 400:
        return
    # GitHub answers a spent quota (60 calls an hour without a token) with 403, not 429.
    if status == 429 or (status == 403 and response.headers.get("x-ratelimit-remaining") == "0"):
        raise DomainError("connectors.rate_limited", status=429, provider=label(provider))
    if status == 403 and label(provider) == PROVIDER_LABELS["github"] and _secondary_limit(response):
        raise SecondaryLimitError("connectors.rejected", status=409, provider=label(provider))
    if status == 401:
        raise BadTokenError("connectors.rejected", status=409, provider=label(provider))
    if status == 403:
        raise DomainError("connectors.rejected", status=409, provider=label(provider))
    if status == 404:
        raise DomainError("connectors.not_found", status=404, provider=label(provider))
    raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=status)


def is_limited(error: DomainError) -> bool:
    """Tell whether a rate limit stopped a call, GitHub's secondary limit included.

    Args:
        error: What :func:`request` or :func:`download` raised.

    Returns:
        True for a rate limit.
    """
    return error.code == "connectors.rate_limited" or isinstance(error, SecondaryLimitError)


def no_answer(error: DomainError) -> bool:
    """Tell whether a failed call says nothing about the request: a rate limit, an outage or no network.

    Args:
        error: What :func:`request` or :func:`download` raised.

    Returns:
        False when the provider refused this request itself.
    """
    if is_limited(error) or error.code == "connectors.unreachable":
        return True
    return error.code == "connectors.provider_error" and not 400 <= error.params.get("status_code", 0) < 500


def _refuse_redirect(status: int, follow_redirects: bool, provider: str) -> None:
    """Fail on a redirect the caller chose not to follow.

    Args:
        status: The response status.
        follow_redirects: Whether the request followed redirects.
        provider: Connector name for the message.

    Raises:
        DomainError: 502 ``provider_error`` for an unfollowed 3xx, which would
            otherwise pass as success with an empty body.
    """
    if not follow_redirects and 300 <= status < 400:
        raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=status)


def request(
    method: str,
    url: str,
    *,
    provider: str,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    data: dict[str, str] | None = None,
    json: Any = None,
    follow_redirects: bool = True,
) -> httpx.Response:
    """Perform one API call and map failures to domain errors.

    Args:
        method: HTTP method.
        url: Absolute URL.
        provider: Connector name for error messages.
        headers: Request headers.
        params: Query parameters.
        data: Form body, if any.
        json: JSON body, if any.
        follow_redirects: ``False`` for a user-supplied host, so a redirect
            cannot steer the request at an internal address.

    Returns:
        A successful response.

    Raises:
        DomainError: 502 ``unreachable`` on transport failure, or whatever
            :func:`raise_for_status` maps the status to.
    """
    try:
        response = CLIENT.request(
            method,
            url,
            headers=headers,
            params=params,
            data=data,
            json=json,
            timeout=API_TIMEOUT,
            follow_redirects=follow_redirects,
        )
    except httpx.HTTPError as exc:
        raise DomainError("connectors.unreachable", status=502, provider=label(provider)) from exc
    _refuse_redirect(response.status_code, follow_redirects, provider)
    raise_for_status(response, provider)
    return response


def get_json(
    url: str,
    *,
    provider: str,
    headers: dict[str, str],
    params: dict[str, Any] | None = None,
    follow_redirects: bool = True,
) -> Any:
    """GET a JSON document.

    Args:
        url: Absolute URL.
        provider: Connector name for error messages.
        headers: Request headers.
        params: Query parameters.
        follow_redirects: Passed through to :func:`request`.

    Returns:
        The decoded body.

    Raises:
        DomainError: 502 ``provider_error`` when the body is not JSON.
    """
    response = request(
        "GET", url, provider=label(provider), headers=headers, params=params, follow_redirects=follow_redirects
    )
    try:
        return response.json()
    except ValueError as exc:
        raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=200) from exc


def post_json(
    url: str, *, provider: str, headers: dict[str, str], body: Any, params: dict[str, Any] | None = None
) -> Any:
    """POST a JSON body and decode the JSON reply.

    Args:
        url: Absolute URL.
        provider: Connector name for error messages.
        headers: Request headers.
        body: The JSON body.
        params: Query parameters.

    Returns:
        The decoded reply.

    Raises:
        DomainError: 502 ``provider_error`` when the reply is not JSON.
    """
    response = request("POST", url, provider=provider, headers=headers, params=params, json=body)
    try:
        return response.json()
    except ValueError as exc:
        raise DomainError("connectors.provider_error", status=502, provider=label(provider), status_code=200) from exc


def download(
    url: str,
    *,
    provider: str,
    headers: dict[str, str],
    max_bytes: int | None = None,
    params: dict[str, Any] | None = None,
    follow_redirects: bool = True,
) -> tuple[bytes, bool]:
    """Stream a file, stopping early at ``max_bytes`` or refusing past the ceiling.

    Args:
        url: Absolute URL.
        provider: Connector name for error messages.
        headers: Request headers (a ``Range`` header is fine; a 206 is accepted).
        max_bytes: Stop reading after this many bytes and report truncation.
            ``None`` reads everything up to the import ceiling.
        params: Query parameters.
        follow_redirects: Passed through to the client; ``False`` for a
            user-supplied host.

    Returns:
        ``(content, truncated)``.

    Raises:
        DomainError: 413 ``import_too_large`` when a full download crosses the
            ceiling; 502 on transport failure.
    """
    limit = max_bytes if max_bytes is not None else download_ceiling()
    chunks: list[bytes] = []
    received = 0
    truncated = False
    try:
        with CLIENT.stream(
            "GET", url, headers=headers, params=params, timeout=DOWNLOAD_TIMEOUT, follow_redirects=follow_redirects
        ) as response:
            _refuse_redirect(response.status_code, follow_redirects, provider)
            raise_for_status(response, provider)
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                received += len(chunk)
                if received > limit:
                    truncated = True
                    break
    except httpx.HTTPError as exc:
        raise DomainError("connectors.unreachable", status=502, provider=label(provider)) from exc
    if truncated and max_bytes is None:
        raise DomainError(
            "connectors.import_too_large",
            status=413,
            max_mb=round(settings.dataset_max_file_bytes / (1024 * 1024), 1),
        )
    content = b"".join(chunks)
    return content[:limit] if truncated else content, truncated
