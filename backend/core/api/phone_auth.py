"""The closed route list of a phone link (SKY-1709).

A phone link is a desktop link row whose ``client_kind`` is not ``desktop``.
The server sets the kind when it issues the link code, from the client id, and
later reads it only from the link row. A phone token opens only the calls in
:data:`PHONE_ROUTES`. Each other route answers 403
``auth.phone_route_not_allowed``, so a new route is closed until someone adds
its line here.

A leaf module: :mod:`core.api.desktop_auth` and :mod:`core.api.auth` import it.
"""

from __future__ import annotations

from fastapi import Request

from .errors import DomainError

CLIENT_KIND_DESKTOP = "desktop"
CLIENT_KIND_PHONE = "phone"

# The scope that opens the session routes of the list, as ``sync`` does for the Mac.
PHONE_SCOPE = "phone"
PHONE_SCOPES: tuple[str, ...] = ("identity", "balance:read", PHONE_SCOPE)

# One line for each (method, route template). To open a route, add its line and
# a test in ``tests/test_phone_auth.py`` that no answer holds a raw credential.
PHONE_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        # Sign-in, refresh and revoke. They take their proof in the body, so an old bearer must not stop them.
        ("POST", "/desktop/link/email/start"),
        ("POST", "/desktop/link/email/verify"),
        ("POST", "/desktop/link/token"),
        ("POST", "/desktop/link/revoke"),
        # Identity and balance.
        ("GET", "/desktop/v1/whoami"),
        ("GET", "/desktop/v1/balance"),
        ("GET", "/billing/wallet"),
        # Cloud chat.
        ("POST", "/optimizations/generalist-agent"),
        ("POST", "/optimizations/generalist-agent/compact"),
        ("POST", "/optimizations/generalist-agent/confirm"),
        ("POST", "/optimizations/generalist-agent/input"),
        ("POST", "/optimizations/generalist-agent/stop"),
        ("POST", "/optimizations/generalist-agent/subagent-stop"),
        ("POST", "/optimizations/agent-steer"),
        ("POST", "/optimizations/agent-steer/withdraw"),
        ("GET", "/agent/conversations"),
        ("GET", "/agent/conversations/{conversation_id}"),
        ("PATCH", "/agent/conversations/{conversation_id}"),
        ("DELETE", "/agent/conversations/{conversation_id}"),
        ("POST", "/agent/conversations/{conversation_id}/seen"),
        ("DELETE", "/agent/conversations/{conversation_id}/seen"),
        ("POST", "/agent/media"),
        ("GET", "/agent/media/{media_id}"),
        ("DELETE", "/agent/media/{media_id}"),
        # Models.
        ("GET", "/models"),
        ("GET", "/models/logos/{slug}"),
        # Runs.
        ("GET", "/optimizations"),
        ("GET", "/optimizations/counts"),
        ("GET", "/optimizations/stream"),
        ("GET", "/optimizations/{optimization_id}"),
        ("GET", "/optimizations/{optimization_id}/summary"),
        ("GET", "/optimizations/{optimization_id}/candidates"),
        ("GET", "/optimizations/{optimization_id}/stream"),
        ("GET", "/optimizations/{optimization_id}/logs"),
        ("GET", "/optimizations/{optimization_id}/logs/stream"),
        ("GET", "/optimizations/{optimization_id}/usage"),
        # The run's repository at its fixed commit, and its setup chat, as the web shows them to the same person.
        ("GET", "/optimizations/{optimization_id}/repository/tree"),
        ("GET", "/optimizations/{optimization_id}/repository/file"),
        ("GET", "/optimizations/{optimization_id}/chat"),
        ("POST", "/optimizations/{optimization_id}/cancel"),
        ("POST", "/optimizations/{optimization_id}/pause"),
        ("POST", "/optimizations/{optimization_id}/resume"),
        # Inbox.
        ("GET", "/notifications"),
        ("GET", "/notifications/unread-count"),
        ("POST", "/notifications/read-all"),
        ("POST", "/notifications/{notification_id}/read"),
        ("DELETE", "/notifications/{notification_id}"),
        ("DELETE", "/notifications"),
        ("GET", "/account/notification-preferences"),
        ("PATCH", "/account/notification-preferences"),
        # Account. The delete also needs a fresh email code and the second factor.
        ("GET", "/account/export"),
        ("POST", "/account/delete"),
    }
)


def is_phone(client_kind: str | None) -> bool:
    """Return whether a link of ``client_kind`` gets the phone rules.

    Args:
        client_kind: The kind from the link row, or ``None`` when there is no link.

    Returns:
        True for each kind but ``desktop``, so an unknown kind gets the closed list.
    """
    return client_kind is not None and client_kind != CLIENT_KIND_DESKTOP


def phone_route_allowed(request: Request) -> bool:
    """Return whether the phone list holds the matched route of ``request``.

    Args:
        request: Incoming request. Its route template decides, never the raw
            URL, so a path parameter cannot change the answer.

    Returns:
        True when the list holds the method and the template.
    """
    path = getattr(request.scope.get("route"), "path", None)
    return (request.scope.get("method"), path) in PHONE_ROUTES


def require_phone_route(request: Request) -> None:
    """Refuse a phone on a route that is not in the list.

    Args:
        request: Incoming request.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` off the list.
    """
    if not phone_route_allowed(request):
        raise DomainError("auth.phone_route_not_allowed", status=403)
