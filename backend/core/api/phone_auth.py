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

from anyio import from_thread
from fastapi import Request
from sqlalchemy.orm import Session

from ..storage.models import AiConsentModel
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
        ("GET", "/optimizations/generalist-agent/turns/{turn_id}/events"),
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
        # Models and engines.
        ("GET", "/models"),
        ("GET", "/models/logos/{slug}"),
        ("GET", "/models/for-agent"),
        ("GET", "/optimizers"),
        ("GET", "/blackbox/engines"),
        # Provider keys, masked. The replace, order, routing and OpenRouter sign-in routes stay closed (SKY-1735).
        ("GET", "/billing/byok/keys"),
        ("GET", "/billing/byok/models"),
        ("POST", "/billing/byok/keys"),
        ("POST", "/billing/byok/keys/{key_id}/verify"),
        ("DELETE", "/billing/byok/keys/{key_id}"),
        # Run setup (SKY-1718). ``phone_setup`` limits what a phone reads from a draft and writes to it.
        ("GET", "/wizard/setup-draft"),
        ("PUT", "/wizard/setup-draft"),
        ("POST", "/wizard/setup-draft/lock"),
        ("GET", "/wizard/setup-draft/review"),
        ("POST", "/wizard/setup-draft/submit"),
        ("POST", "/agent/optimization/start"),
        # The setup agent's write tool. The chat's turn saves its patch in the draft (``phone_turn``).
        ("POST", "/wizard/update"),
        # A phone gets only the person's own datasets.
        ("GET", "/datasets/library"),
        ("GET", "/datasets/library/{dataset_id}"),
        ("GET", "/datasets/library/{dataset_id}/rows"),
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
        ("POST", "/optimizations/{optimization_id}/restart"),
        # Inbox.
        ("GET", "/notifications"),
        ("GET", "/notifications/unread-count"),
        ("POST", "/notifications/read-all"),
        ("POST", "/notifications/{notification_id}/read"),
        ("DELETE", "/notifications/{notification_id}"),
        ("DELETE", "/notifications"),
        # The phone registers itself for push (SKY-1737).
        ("PUT", "/notifications/push/devices"),
        ("DELETE", "/notifications/push/devices"),
        ("GET", "/account/notification-preferences"),
        ("PATCH", "/account/notification-preferences"),
        # Account. The delete also needs a fresh email code and the second factor.
        ("POST", "/account/export/start"),
        ("GET", "/account/export/status"),
        ("POST", "/account/export/link"),
        ("POST", "/account/delete"),
        # The consent to outside AI, and the report of a bad answer (SKY-1740).
        ("GET", "/ai-consent"),
        ("PUT", "/ai-consent"),
        ("DELETE", "/ai-consent"),
        ("POST", "/content-reports"),
        # GitHub (SKY-1704). PHONE_FIXED_PARAMS closes the other providers.
        ("GET", "/connectors"),
        ("POST", "/connectors/{provider}/oauth/start"),
        ("POST", "/connectors/{provider}/oauth/finish"),
        ("DELETE", "/connectors/{provider}"),
        ("GET", "/connectors/github/repos"),
        ("GET", "/connectors/github/branches"),
        # A phone gets a short view with no script, variable or image.
        ("GET", "/agent/environments"),
        # Phone control (SKY-1736): the computers of the account and their removal, and the end of the phone's own pairing.
        ("GET", "/remote-control/computers"),
        ("DELETE", "/remote-control/phones/{pairing_id}"),
        ("DELETE", "/remote-control/computers/{removal_id}"),
        # The relay (SKY-1700): pair, read the answers of a computer and send it commands.
        ("GET", "/remote-control/pairing"),
        ("GET", "/remote-control/computers/{computer_id}/events"),
        ("POST", "/remote-control/computers/{computer_id}/commands"),
    }
)

# The version of the consent text that the app must show (SKY-1740). Raise it when the text gets a new meaning, for
# example a new kind of data or a new receiver; each person is then asked again.
AI_CONSENT_TEXT_VERSION = 1

# The calls that start or continue model work, so a phone needs the person's consent to outside AI for them. A test
# in ``tests/test_phone_auth.py`` fails for an open route that is neither here nor among the routes with no model work.
AI_CONSENT_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/optimizations/generalist-agent"),
        ("POST", "/optimizations/generalist-agent/compact"),
        ("POST", "/optimizations/generalist-agent/input"),
        ("POST", "/optimizations/agent-steer"),
        ("POST", "/optimizations/{optimization_id}/resume"),
        ("POST", "/agent/optimization/start"),
        ("POST", "/optimizations/{optimization_id}/restart"),
        ("POST", "/wizard/setup-draft/submit"),
    }
)

# The body fields that a phone may send to a listed route, where the route takes
# more than a phone may set: a custom endpoint, extra parameters, the off state.
_PHONE_BODY_FIELDS: dict[tuple[str, str], frozenset[str]] = {
    ("POST", "/billing/byok/keys"): frozenset({"provider", "secret", "label"}),
}

# A line of the list opens only for these exact values of its path parameters.
PHONE_FIXED_PARAMS: dict[tuple[str, str], dict[str, str]] = {
    ("POST", "/connectors/{provider}/oauth/start"): {"provider": "github"},
    ("POST", "/connectors/{provider}/oauth/finish"): {"provider": "github"},
    ("DELETE", "/connectors/{provider}"): {"provider": "github"},
}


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
            URL. A path parameter can only close a route, through
            :data:`PHONE_FIXED_PARAMS`.

    Returns:
        True when the list holds the method and the template, and each fixed
        path parameter has its value.
    """
    call = (request.scope.get("method"), getattr(request.scope.get("route"), "path", None))
    if call not in PHONE_ROUTES:
        return False
    params = request.scope.get("path_params", {})
    return all(params.get(name) == value for name, value in PHONE_FIXED_PARAMS.get(call, {}).items())


def _has_closed_field(request: Request) -> bool:
    """Return whether the body of a listed route sets a field that is closed to a phone.

    Args:
        request: Incoming request on a listed route.

    Returns:
        True when the body is an object with a field off the route's field list.
    """
    call = (request.scope["method"], request.scope["route"].path)
    allowed = _PHONE_BODY_FIELDS.get(call)
    if allowed is None:
        return False
    try:
        # The sign-in checks run in a worker thread. FastAPI read the body before them, so this is its kept copy.
        body = from_thread.run(request.json)
    except ValueError:
        # Not JSON, so it sets no field. The route answers 422 itself.
        return False
    return isinstance(body, dict) and not allowed.issuperset(body)


def require_phone_route(request: Request) -> None:
    """Refuse a phone on a route that is not in the list, or with a closed body field.

    Args:
        request: Incoming request.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed`` off the list, or for a closed field.
    """
    if not phone_route_allowed(request) or _has_closed_field(request):
        raise DomainError("auth.phone_route_not_allowed", status=403)


def require_ai_consent(request: Request, username: str) -> None:
    """Refuse a phone whose person did not accept the present consent text.

    Args:
        request: Incoming request, used to reach ``app.state.job_store``.
        username: The account of the phone.

    Raises:
        DomainError: 403 ``ai_consent.required`` without the consent.
    """
    with Session(request.app.state.job_store.engine) as session:
        consent = session.get(AiConsentModel, username)
    if consent is None or consent.text_version != AI_CONSENT_TEXT_VERSION:
        raise DomainError("ai_consent.required", status=403)


def require_route_consent(request: Request, username: str) -> None:
    """Refuse a phone on a route of :data:`AI_CONSENT_ROUTES` without the consent.

    The token check calls it, so a refused request makes no model call, no hold
    and no charge.

    Args:
        request: Incoming request, after the route matched.
        username: The account of the phone.

    Raises:
        DomainError: 403 ``ai_consent.required`` without the consent.
    """
    path = getattr(request.scope.get("route"), "path", None)
    if (request.scope.get("method"), path) in AI_CONSENT_ROUTES:
        require_ai_consent(request, username)
