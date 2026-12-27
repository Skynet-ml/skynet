"""Broker optimizer model calls through a trusted, account-scoped parent process."""

from __future__ import annotations

import copy
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, cast
from urllib.parse import unquote, urlsplit

import httpx

from ..api.errors import DomainError
from ..api.routers.mcp_proxy import (
    AUTH_REASONS,
    connector_auth_failure,
    connector_title,
    reconnect_url,
    tool_annotations,
)
from ..config import VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS, app_env, settings
from ..connectors.dataset_mcp import DatasetCredentialError, DatasetToolsBroker, dataset_provider, is_linked
from ..exceptions import DETERMINISTIC_FAILURE, INFRASTRUCTURE_INTERRUPTION, InfrastructureInterruptionError
from ..i18n_en import t_en
from ..local import hosted_link, local_mcp
from ..models.common import ProviderRouting
from ..storage.run_call_store import call_candidate_key
from .budgets import BudgetError, BudgetInsufficientError, settled_charges
from .byok_bridge import BYOK_ROUTES_KEY, ByokRoutes
from .byok_upstreams import (
    OPENROUTER,
    ProviderUpstream,
    byok_model_prefix,
    resolve_upstream,
    validate_byok_novelty,
    validate_custom_base,
)
from .credential_safety import credential_fragments, scrub_model_config
from .data_policy import data_policy_for
from .dependency_lock import verify_dependency_lock
from .env_connectors import CONNECTOR_ROUTES_KEY, CONNECTORS_KEY
from .guest_model_proxy import MCP_PATH, METHOD_HEADER, SERVICE_PATH
from .mcp_broker import (
    MAX_REQUEST_BYTES,
    McpEndpointAuthError,
    McpToolBlockedError,
    McpToolRefusalError,
    McpToolsBroker,
    _pinned_address,
    _PinnedTransport,
)
from .mcp_oauth_client import (
    KIND_DATASET,
    KIND_REMOTE,
    SKYNET_META_KEY,
    STATUS_CONNECTED,
    STATUS_NEEDS_AUTH,
    ConnectorToolsBroker,
    McpOAuthError,
    access_token,
    auto_would_run,
    connected_server_url,
    connections_engine,
    list_connections,
    unattended_tool_refusal,
)
from .mcp_server_presets import DATASET_TOOL_NAMES
from .model_batch import BatchCollector
from .model_dispatch import MODEL_ATTEMPT_HEADER, ModelHTTPResult, OpenRouterDispatcher
from .openrouter_quotes import resolve_model_slug
from .operation_pricing import ChargePolicy, UnpricedOperationError
from .package_broker import PackageBroker
from .protected_credentials import (
    MCP_CREDENTIAL_REF_FIELD,
    MCP_CREDENTIAL_REVISION_FIELD,
    MCP_URL_REF_FIELD,
    MCP_URL_REVISION_FIELD,
    SCORER_CREDENTIAL_REF_FIELD,
    SCORER_CREDENTIAL_REVISION_FIELD,
    SCORER_URL_REF_FIELD,
    SCORER_URL_REVISION_FIELD,
)
from .provider_routing import provider_body
from .remote_evaluator import RemoteEvaluatorBroker, RemoteEvaluatorTransportError
from .runtime import BudgetRuntime, ProviderFailedError, UsagePendingError
from .signals import STOP_CAUSE, BudgetReached
from .usage_tags import LANE_KEY, USAGE_TAGS_HEADERS, header_tags, usage_scope

if TYPE_CHECKING:
    # Type-only: the worker relay imports billing modules, so a runtime import could cycle.
    from ..local.cli_model_route import CliModelRoute
    from ..worker.scoped_relay import CallRecorder

logger = logging.getLogger(__name__)

ROUTE_KEY = "_skynet_budget_route"
# Payload key of the route a role box's MCP servers go through (``bind_mcp_relay``).
MCP_RELAY_ROUTE_KEY = "_skynet_mcp_route"
# Key, inside a model config's ``extra``, of that model's own economy choice.
ECONOMY_KEY = "economy_mode"
# Key, inside the first optimization model's route, of the embeddings route
# ShinkaEvolve's duplicate rejection uses; it bills like the model beside it.
EMBEDDING_ROUTE_KEY = "embedding"
# Cheap, widely served OpenRouter embeddings model with published endpoint prices.
SHINKA_EMBEDDING_MODEL = "openai/text-embedding-3-small"
# Descriptor key naming the hosts a parent-owned repository scoring box may
# reach; when present, that box is funded alongside the outer sandbox.
PARENT_HOSTS_KEY = "parent_allowed_hosts"
_BUILTIN_PATHS = frozenset({"/v1/_sandbox", "/v1/_mcp", "/v1/_evaluator", "/v1/_packages", "/v1/_budget/state"})
# The state read travels the sandbox mailbox relay, which can lag for seconds
# under load; one slow reply must not discard a finished run's result.
_BUDGET_STATE_ATTEMPTS = 3
_BUDGET_STATE_TIMEOUT_SECONDS = 30
_BUDGET_STATE_RETRY_DELAY_SECONDS = 2
_MODEL_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_TRANSIENT_SANDBOX_ERROR_TYPES = frozenset(
    {
        "SandboxResponseError",
        "SandboxStreamError",
        "SandboxTimeoutError",
    }
)


def _tool_target(server: str, url: str, body: Mapping[str, Any]) -> str:
    """Name the server and the tool a JSON-RPC tool request calls, for its run-call target.

    Two servers can expose a tool of the same name, even on one host, so the
    server label and host come first (E49 item 4). Only the host and port are
    kept: a server path or query can hold a key.

    Args:
        server: The connector name, or ``roster`` for the run's tool roster.
        url: The MCP endpoint the broker sends to.
        body: The MCP JSON-RPC request.

    Returns:
        ``server@host/tool`` for ``tools/call``, otherwise ``server@host/method``.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    params = body.get("params")
    if body.get("method") == "tools/call" and isinstance(params, Mapping) and params.get("name"):
        return f"{server}@{host}/{params['name']}"
    return f"{server}@{host}/{body.get('method') or ''}"


def _call_cost(route: OpenRouterDispatcher | None, charges: Mapping[str, Decimal]) -> float | None:
    """Return what one model call cost the run, in dollars, for its run-call record (E28).

    Args:
        route: The model route, or None for a tool or evaluator call.
        charges: The charge each operation of the call settled, in cents.

    Returns:
        The settled total, or None for a tool or evaluator call, a BYOK call
        that only the user's key answered (the provider bills that key) and a
        call that settled nothing.
    """
    # A tool or evaluator call settles the nested model calls it makes, which have records of their own.
    if route is None or not charges:
        return None
    total = sum(charges.values(), Decimal(0))
    # A BYOK route's managed candidate (SKY-959) settles a real charge.
    if route.policy.kind == "byok_model" and total == 0:
        return None
    return float(total / 100)


def _unbound_capability(path: str, capabilities: Mapping[str, Any]) -> bool:
    """Return whether ``path`` names a gateway capability that this gateway does not serve.

    Args:
        path: The request path.
        capabilities: The paths bound with ``bind_capability``.

    Returns:
        True for a ``/v1/_`` path that is neither built in nor bound.
    """
    return path.startswith("/v1/_") and path not in _BUILTIN_PATHS and path not in capabilities


def _sandbox_failure_kind(error: BaseException) -> str:
    """Classify trusted sandbox failures from their exception types and causes.

    Args:
        error: Exception raised by the parent-owned sandbox implementation.

    Returns:
        A stable failure kind for the sandbox child protocol.
    """
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, InfrastructureInterruptionError | httpx.TransportError):
            return INFRASTRUCTURE_INTERRUPTION
        if type(current).__name__ in _TRANSIENT_SANDBOX_ERROR_TYPES:
            return INFRASTRUCTURE_INTERRUPTION
        pending.extend(
            nested
            for nested in (current.__cause__, current.__context__, getattr(current, "cause", None))
            if isinstance(nested, BaseException)
        )
    return DETERMINISTIC_FAILURE


def _sandbox_error_frame(error: BaseException) -> dict[str, Any]:
    """Build the error frame that the sandbox child reads.

    Args:
        error: Exception raised by the parent-owned sandbox implementation.

    Returns:
        The frame. A budget stop with another true cause also names that cause.
    """
    frame = {
        "type": "error",
        "error_type": type(error).__name__,
        "failure_kind": _sandbox_failure_kind(error),
        "message": str(error),
    }
    if isinstance(error, BudgetReached) and error.stop_cause:
        frame[STOP_CAUSE] = error.stop_cause
    return frame


def _model_attempt_key(headers: Mapping[str, str]) -> str | None:
    """Validate a supervisor-issued physical model attempt identity.

    Args:
        headers: Normalized request headers crossing the protected relay.

    Returns:
        A durable operation key, or None for trusted direct setup probes.

    Raises:
        UnpricedOperationError: When an alleged mailbox identity is malformed.
    """
    identity = headers.get(MODEL_ATTEMPT_HEADER)
    if identity is None:
        return None
    if _MODEL_ATTEMPT_ID.fullmatch(identity) is None:
        raise UnpricedOperationError("The model attempt identity is invalid.")
    return f"model-attempt:{identity}"


class RouteCandidate(NamedTuple):
    """One later candidate of a model route (SKY-959): a BYOK key or the managed route."""

    model: str
    api_key: str
    policy: ChargePolicy
    upstream: ProviderUpstream


class EvaluatorEndpoint(Protocol):
    """Answer guest scoring requests without importing optimizer code."""

    def dispatch(self, body: Mapping[str, Any]) -> ModelHTTPResult:
        """Score one candidate the guest posted."""
        ...


class McpRelayEndpoint(Protocol):
    """Send a role box's MCP requests to its own servers; ``scoped_relay.McpRelay`` is the real one."""

    def dispatch(
        self, name: str, method: str, body: bytes, headers: Mapping[str, str], recorder: CallRecorder | None
    ) -> ModelHTTPResult:
        """Send one MCP request and return the masked answer."""
        ...

    def service(
        self,
        name: str,
        path: str,
        method: str,
        body: bytes,
        headers: Mapping[str, str],
        recorder: CallRecorder | None,
    ) -> ModelHTTPResult:
        """Send one request to a service the role lists and return the masked answer."""
        ...

    def record_secrets(self) -> Collection[str]:
        """Return the role box's tokens, which each call record must mask."""
        ...


class SandboxControl(Protocol):
    """Describe the parent-owned sandbox boundary without importing optimizer code."""

    def handle(self, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Perform a non-streaming action on an owned sandbox."""
        ...

    def run(self, payload: Mapping[str, Any], on_output: Any = None) -> Any:
        """Execute an owned guest command and return its terminal result."""
        ...

    def parent_runtime(self, allowed_hosts: tuple[str, ...]) -> Any:
        """Return a runtime for the parent's own boxes, never reachable by the guest."""
        ...

    def allow_guest_hosts(self, allowed_hosts: tuple[str, ...]) -> None:
        """Set the most a guest-opened box may reach besides the relay."""
        ...

    def close(self) -> None:
        """Stop every owned sandbox and settle its confirmed usage."""
        ...


def raise_gateway_stop(route: Mapping[str, Any]) -> None:
    """Restore the typed control signal after a native CLI reports a gateway failure.

    Args:
        route: Scoped endpoint and opaque credential supplied by the trusted parent.

    Raises:
        BudgetReached: When the authoritative parent stopped admission for budget.
        UsagePendingError: When the authority is closed for another accounting reason.
    """
    url = f"{app_env('APP_BUDGET_RELAY_URL', str(route['url'])).rstrip('/')}/_budget/state"
    for attempt in range(_BUDGET_STATE_ATTEMPTS):
        try:
            response = httpx.get(
                url,
                headers={"Authorization": f"Bearer {route['token']}"},
                timeout=_BUDGET_STATE_TIMEOUT_SECONDS,
                trust_env=False,
            )
            break
        except httpx.TransportError as error:
            if attempt == _BUDGET_STATE_ATTEMPTS - 1:
                raise InfrastructureInterruptionError("The trusted parent model transport was interrupted.") from error
            time.sleep(_BUDGET_STATE_RETRY_DELAY_SECONDS)
    response.raise_for_status()
    budget = response.json()
    if budget.get("blocked_reason") == "budget_reached":
        raise BudgetReached()
    if budget.get("blocked_reason"):
        raise UsagePendingError("The spending authority is awaiting reconciliation.")


class AccountConnector(NamedTuple):
    """One of the account's MCP connections, as the run sees it: no token."""

    id: str
    enabled: bool
    status: str
    tool_approvals: dict[str, str]
    title: str = ""
    kind: str = KIND_REMOTE
    preset: str | None = None
    # Only tells which server of this Mac is the same one; the run never gets it.
    server_url: str = ""


# The hosted MCP proxy's reasons for a connection the user must sign in to again.
_REAUTH_REASONS = frozenset({"reauthentication_required", "missing_link", "oauth_upgrade_required"})


def _desktop_token(engine: Any, username: str) -> str:
    """Return the Mac's desktop token for the hosted MCP proxy, as a tool error when it fails.

    ``hosted_link`` raises an HTTP ``DomainError``, which the guest paths do
    not answer; a ``ValueError`` gives the agent a tool error instead of
    ending its step.

    Args:
        engine: The local database engine.
        username: The account.

    Returns:
        The desktop token.

    Raises:
        McpOAuthError: When the Mac is not linked, the token cannot refresh, or hosted is unreachable.
    """
    try:
        return hosted_link.access_token(engine, username)
    except DomainError as error:
        params = {key: str(value) for key, value in error.params.items()}
        raise McpOAuthError(error.code, error.status_code, **params) from error


def _auth_failure_reason(body: bytes) -> str | None:
    """Read the ``auth_reason`` of a Codex ``connector_auth_failure`` tool result.

    The hosted MCP proxy answers a ``tools/call`` auth failure this way (SKY-1253).

    Args:
        body: The JSON-RPC answer body.

    Returns:
        The reason, or ``None`` when the body is not a tool error with an auth failure.
    """
    try:
        result = json.loads(body).get("result")
        failure = result["_meta"]["_codex_apps"]["connector_auth_failure"]
    except (ValueError, RecursionError, AttributeError, KeyError, TypeError):
        return None
    if result.get("isError") is not True or not isinstance(failure, dict) or failure.get("is_auth_failure") is not True:
        return None
    reason = failure.get("auth_reason")
    return reason if isinstance(reason, str) else None


def _approval_mark(body: bytes) -> tuple[str, str, bool | None] | None:
    """Read the hosted proxy's ``approval_required`` mark of a refused tool result.

    Args:
        body: The JSON-RPC answer body.

    Returns:
        The tool, its mode and whether Auto would let it run, or ``None`` when
        the body has no such mark.
    """
    try:
        result = json.loads(body).get("result")
        mark = result["_meta"][SKYNET_META_KEY]["approval_required"]
    except (ValueError, RecursionError, AttributeError, KeyError, TypeError):
        return None
    if result.get("isError") is not True or not isinstance(mark, dict):
        return None
    tool, mode, safe = mark.get("tool"), mark.get("approval"), mark.get("auto_would_run")
    if not isinstance(tool, str) or not isinstance(mode, str):
        return None
    return tool, mode, safe if isinstance(safe, bool) else None


def _listed_annotations(broker: McpToolsBroker, dataset_tools: bool, tool: str) -> Any:
    """Return the MCP annotations of one connector tool for the run's approval gate.

    Args:
        broker: The connector's broker, after it listed the tools.
        dataset_tools: The hosted proxy serves Skynet's dataset tools under
            this connector, as on the Mac.
        tool: The MCP tool name.

    Returns:
        The ``annotations`` object, or ``None`` when the listing had none.
    """
    if dataset_tools and tool in DATASET_TOOL_NAMES:
        # Skynet's dataset tools only browse and read.
        return {"readOnlyHint": True}
    return tool_annotations(broker, tool)


def _local_annotations(tool: str) -> Any:
    """Return annotations that let a local MCP server's ``auto`` tool run, as before SKY-1253.

    A local server's broker (``local_mcp``) keeps no annotations, so only the
    tool's own mode decides for it.

    Args:
        tool: The MCP tool name.

    Returns:
        A read-only mark, so the shared policy refuses only a mode that is not ``auto``.
    """
    return {"readOnlyHint": True}


class ModelGateway:
    """Keep upstream credentials and dispatch authority outside the optimizer child."""

    def __init__(
        self,
        runtime: BudgetRuntime,
        *,
        timeout: float = 600,
    ) -> None:
        """Start a loopback-only service for one setup or run authority.

        Args:
            runtime: Owner-bound, generation-fenced spending context.
            timeout: Physical provider request timeout, excluding hidden retries.
        """
        self.runtime = runtime
        # The guest only sees a 402 for a call the budget could not cover, so the
        # parent keeps the refusal to tell a spent budget from a code failure,
        # and its type to tell the limit from the account balance.
        self.budget_refusal: BudgetInsufficientError | None = None
        self._client = httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
        self._provider_clients: list[httpx.Client] = []
        self._routes: dict[str, OpenRouterDispatcher] = {}
        self._capabilities: dict[str, Callable[[bytes, dict[str, str]], ModelHTTPResult]] = {}
        self._capability_tokens: dict[str, str] = {}
        self._observers: dict[str, list[Callable[[Mapping[str, Any]], None]]] = {}
        self._parent_only: set[str] = set()
        self._sandbox: SandboxControl | None = None
        self._tools: McpToolsBroker | None = None
        # Catalog connectors: each holds its own broker behind its own scoped token.
        self._connectors: dict[str, McpToolsBroker] = {}
        self._connector_tokens: dict[str, str] = {}
        self._account: dict[str, AccountConnector] | None = None
        # Set by the worker, so connector notices reach the run's own log:
        # called with the event name, an English message and safe fields.
        self.run_log: Callable[[str, str, dict[str, Any]], None] | None = None
        self._evaluator: EvaluatorEndpoint | None = None
        self._mcp_relays: dict[str, McpRelayEndpoint] = {}
        # The account connectors each relay token also opens (SKY-1236).
        self._relay_connectors: dict[str, frozenset[str]] = {}
        self._noticed: set[tuple[str, str, str]] = set()
        self._notice_lock = threading.Lock()
        self._account_lock = threading.Lock()
        self._packages: PackageBroker | None = None
        self._package_token = secrets.token_urlsafe(32)
        self._evaluator_token = secrets.token_urlsafe(32)
        self._tool_token = secrets.token_urlsafe(32)
        self._control_token = secrets.token_urlsafe(32)
        self._descriptor: dict[str, Any] | None = None
        # Set once the job's event queue exists, so an economy batch's polling
        # keeps the stall watchdog from mistaking a long wait for a hang.
        self.heartbeat: Callable[[], None] | None = None
        # Set by the run's sandbox bind; setup work keeps it None and writes no run calls (E28).
        self.recorder: CallRecorder | None = None
        # Every credential a route may send, so a run-call record redacts the
        # fallback keys too (SKY-959).
        self._route_keys: dict[str, tuple[str, ...]] = {}
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            """Serve only registered model roles and their own budget state."""

            def log_message(self, format: str, *args: Any) -> None:
                """Avoid logging guest requests or scoped credentials."""

            def _route(self) -> OpenRouterDispatcher | None:
                """Resolve a short-lived role token without accepting provider credentials."""
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if not token:
                    token = self.headers.get("x-api-key", "")
                return gateway._routes.get(token)

            def _reply(self, response: ModelHTTPResult) -> None:
                """Write a bounded protocol response with no credential-bearing headers."""
                self.send_response(response.status)
                self.send_header("Content-Type", response.content_type)
                for name, value in response.headers:
                    self.send_header(name, value)
                if response.stream is None:
                    self.send_header("Content-Length", str(len(response.body)))
                    self.end_headers()
                    self.wfile.write(response.body)
                    return
                # An MCP event stream has no length; it ends when the connection closes.
                self.close_connection = True
                self.end_headers()
                try:
                    self.wfile.write(response.body)
                    self.wfile.flush()
                    for chunk in response.stream:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except OSError:
                    pass  # The reader closed its event stream.
                except Exception as error:
                    # A quiet or broken upstream ends the stream; only the type, as a message could hold a body.
                    logger.warning("An MCP event stream ended early in the gateway: %s", type(error).__name__)
                finally:
                    response.stream.close()

            def _error(self, status: int, code: str, message: str) -> None:
                """Report a machine-readable admission result to every guest protocol."""
                self._reply(
                    ModelHTTPResult(
                        status,
                        "application/json",
                        json.dumps({"error": {"type": code, "code": code, "message": message}}).encode(),
                    )
                )

            def _unpriced(self, error: Exception, route: OpenRouterDispatcher | None = None) -> None:
                """Map known route refusals to stable localized error keys.

                Args:
                    error: The route refusal to report.
                    route: Scoped model route, if this request used one.

                Returns:
                    None, after sending the error response.
                """
                message = str(error)
                known = {
                    "submission.byok_route_unsupported",
                    "submission.byok_embeddings_unsupported",
                    "submission.byok_provider_unsupported",
                }
                code = error.code if isinstance(error, UnpricedOperationError) else None
                if route is None or route.policy.kind != "byok_model" or code not in known:
                    code = None
                self._error(422, code or "unpriced_operation", t_en(code) if code else message)

            def do_GET(self) -> None:
                """Return state only to a token already bound to this spending authority."""
                if self.path.startswith((MCP_PATH, SERVICE_PATH)):
                    self._mcp_request()
                    return
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if self._route() is None and not (
                    gateway._tool_broker(token) is not None
                    or (gateway._evaluator is not None and secrets.compare_digest(token, gateway._evaluator_token))
                ):
                    self._error(401, "unauthorized", "Unknown scoped model route.")
                    return
                if self.path != "/v1/_budget/state":
                    self._error(404, "not_found", "Unknown protected endpoint.")
                    return
                body = gateway._budget_state()
                self._reply(ModelHTTPResult(200, "application/json", json.dumps(body, default=str).encode()))

            def do_DELETE(self) -> None:
                """End an MCP session, or relay a service DELETE; no other path takes DELETE."""
                if not self.path.startswith((MCP_PATH, SERVICE_PATH)):
                    self._error(405, "method_not_allowed", "Only an MCP or service relay path takes DELETE.")
                    return
                self._mcp_request()

            def do_PUT(self) -> None:
                """Relay a service PUT; no other path takes PUT."""
                self._service_request()

            def do_PATCH(self) -> None:
                """Relay a service PATCH; no other path takes PATCH."""
                self._service_request()

            def _service_request(self) -> None:
                """Relay a request whose method only a service relay path takes."""
                if not self.path.startswith(SERVICE_PATH):
                    self._error(405, "method_not_allowed", f"Only a service relay path takes {self.command}.")
                    return
                self._mcp_request()

            def _mcp_request(self) -> None:
                """Send one MCP or service request of a role box through its bound relay."""
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if gateway._mcp_relay(token) is None:
                    self._error(401, "unauthorized", "Unknown scoped MCP relay route.")
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= MAX_REQUEST_BYTES:
                    self._error(413, "request_too_large", "The MCP request exceeds the supported size.")
                    return
                headers = {name.lower(): value for name, value in self.headers.items()}
                # The real method wins over any header a caller set.
                headers[METHOD_HEADER] = self.command
                try:
                    body = self.rfile.read(length) if length else b""
                    self._reply(gateway.dispatch_guest(token, self.path, body, headers))
                except BudgetReached:
                    self._error(402, "budget_reached", "The remaining budget cannot cover the next operation.")
                except BudgetInsufficientError:
                    self._error(402, "budget_insufficient", "Increase the total budget or add funds to continue.")
                except (UsagePendingError, BudgetError):
                    self._error(424, "usage_pending", "Previous work must settle before another attempt is admitted.")
                except (UnpricedOperationError, ValueError, TypeError) as error:
                    self._unpriced(error)

            def do_POST(self) -> None:
                """Admit the fully resolved SDK body before forwarding any provider request."""
                if self.path.startswith((MCP_PATH, SERVICE_PATH)):
                    self._mcp_request()
                    return
                if self.path == "/v1/_sandbox":
                    self._sandbox_request()
                    return
                route = self._route()
                if self.path in gateway._capabilities:
                    token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                    if not token:
                        token = self.headers.get("x-api-key", "")
                    self._capability_request(gateway._capability_refusal(self.path, token))
                    return
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                tools = gateway._tool_broker(token) if self.path == "/v1/_mcp" else None
                is_tools = tools is not None
                is_evaluator = (
                    self.path == "/v1/_evaluator"
                    and gateway._evaluator is not None
                    and secrets.compare_digest(token, gateway._evaluator_token)
                )
                is_packages = (
                    self.path == "/v1/_packages"
                    and gateway._packages is not None
                    and secrets.compare_digest(token, gateway._package_token)
                )
                if route is None and not is_tools and not is_evaluator and not is_packages:
                    self._error(401, "unauthorized", "Unknown scoped model route.")
                    return
                if _unbound_capability(self.path, gateway._capabilities):
                    self._error(404, "not_found", "Unknown protected endpoint.")
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_REQUEST_BYTES:
                        self._error(413, "request_too_large", "The model request exceeds the supported size.")
                        return
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise TypeError("A JSON object is required.")
                    response = (
                        gateway._packages.dispatch(body)
                        if is_packages
                        else gateway._recorded(
                            token, None, body, lambda: gateway._evaluate(body, self.headers), headers=self.headers
                        )
                        if is_evaluator
                        else gateway._recorded(
                            token, None, body, lambda: tools.dispatch(body), tools=tools, headers=self.headers
                        )
                        if tools is not None
                        else gateway._recorded(
                            token or self.headers.get("x-api-key", ""),
                            route,
                            body,
                            lambda: route.dispatch(
                                self.path.removeprefix("/v1"),
                                body,
                                operation_key=_model_attempt_key(
                                    {name.lower(): value for name, value in self.headers.items()}
                                ),
                                protocol_headers={
                                    name: value
                                    for name, value in self.headers.items()
                                    if name.lower() in {"anthropic-version", "anthropic-beta"} | USAGE_TAGS_HEADERS
                                },
                            ),
                            headers=self.headers,
                        )
                    )
                    self._reply(response)
                    if route is not None and not (is_tools or is_evaluator or is_packages):
                        gateway._observe(route, body, response)
                except BudgetReached:
                    self._error(402, "budget_reached", "The remaining budget cannot cover the next operation.")
                except BudgetInsufficientError:
                    self._error(402, "budget_insufficient", "Increase the total budget or add funds to continue.")
                except ProviderFailedError as error:
                    # Only this attempt's bill is open; a 5xx lets the harness retry with a fresh attempt.
                    self._error(502, "provider_failed", str(error))
                except (UsagePendingError, BudgetError):
                    self._error(424, "usage_pending", "Previous work must settle before another attempt is admitted.")
                except (UnpricedOperationError, ValueError, TypeError) as error:
                    self._unpriced(error, route if not (is_tools or is_evaluator or is_packages) else None)
                except httpx.HTTPError:
                    self._error(
                        502,
                        "provider_transport_interruption",
                        "The model provider transport could not complete this request.",
                    )
                except RemoteEvaluatorTransportError:
                    self._error(
                        502, "evaluator_unavailable", "The configured evaluator could not complete this request."
                    )

            def _capability_request(self, refusal: ModelHTTPResult | None) -> None:
                """Pass a bound capability's raw request to its parent-side handler.

                Args:
                    refusal: The answer for a caller without the capability's
                        token, or ``None`` when the caller may use it.
                """
                if refusal is not None:
                    self._reply(refusal)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_REQUEST_BYTES:
                        self._error(413, "request_too_large", "The request exceeds the supported size.")
                        return
                    body = self.rfile.read(length)
                    headers = {name.lower(): value for name, value in self.headers.items()}
                    self._reply(gateway._capabilities[self.path](body, headers))
                except BudgetReached:
                    self._error(402, "budget_reached", "The remaining budget cannot cover the next operation.")
                except (UsagePendingError, BudgetError):
                    self._error(424, "usage_pending", "Previous work must settle before another attempt is admitted.")
                except (UnpricedOperationError, ValueError, TypeError) as error:
                    self._unpriced(error)

            def _sandbox_request(self) -> None:
                """Serve guest control with a separate capability and streamed command output."""
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if not secrets.compare_digest(token, gateway._control_token) or gateway._sandbox is None:
                    self._error(401, "unauthorized", "Unknown sandbox control capability.")
                    return
                streaming = False
                write_lock = threading.Lock()

                def frame(value: dict[str, Any]) -> None:
                    """Flush one NDJSON frame without interleaving parallel output callbacks."""
                    with write_lock:
                        self.wfile.write(json.dumps(value).encode() + b"\n")
                        self.wfile.flush()

                def output(stream: str, data: str) -> None:
                    """Forward ordinary guest output after trusted model interception."""
                    frame({"type": "output", "stream": stream, "data": data})

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_REQUEST_BYTES:
                        raise ValueError("Sandbox request exceeds the supported size.")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict) or not isinstance(body.get("payload"), dict):
                        raise TypeError("Sandbox control requires a JSON action and payload.")
                    action, payload = body.get("action"), body["payload"]
                    if action == "run":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson")
                        self.end_headers()
                        streaming = True
                        result = gateway._sandbox.run(payload, on_output=output)
                        frame({"type": "result", **asdict(result)})
                    else:
                        value = gateway._sandbox.handle(action, payload)
                        self._reply(ModelHTTPResult(200, "application/json", json.dumps(value).encode()))
                except BaseException as error:
                    value = _sandbox_error_frame(error)
                    if streaming:
                        frame(value)
                    else:
                        self._reply(ModelHTTPResult(422, "application/json", json.dumps(value).encode()))

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = False
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="budget-model-gateway")
        self._thread.start()

    @property
    def url(self) -> str:
        """Return the loopback endpoint passed to the authorized optimizer child."""
        return f"http://127.0.0.1:{self._server.server_port}/v1"

    def register(
        self,
        *,
        model: str,
        api_key: str,
        role: str,
        policy: ChargePolicy,
        batch: bool = False,
        embeddings: bool = False,
        parent_only: bool = False,
        upstream: ProviderUpstream = OPENROUTER,
        fallbacks: Sequence[RouteCandidate] = (),
        provider_routing: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Register one fixed role without exposing its provider credential.

        Args:
            model: Exact permitted OpenRouter model slug.
            api_key: Provider credential retained only in the trusted parent.
            role: Task, judge, or optimization usage attribution.
            policy: Approved conversion policy for this particular model source.
            batch: Send this role's chat calls through half-price OpenRouter batches.
            embeddings: Serve only ``/embeddings`` for an embeddings model instead of chat.
            parent_only: Only the parent calls this route, so readiness probes skip it.
            upstream: Fixed provider endpoint and permitted protocols.
            fallbacks: The role's next candidates, tried in order when this
                route refuses a call (SKY-959). A candidate that cannot be
                built is left out.
            provider_routing: The owner's OpenRouter ``provider`` body for this
                model. Each OpenRouter candidate gets it, the managed fallback
                too; a direct-provider fallback never does.

        Returns:
            Scoped guest route containing no upstream credential.
        """
        dispatcher = self._dispatcher(
            model=model,
            api_key=api_key,
            role=role,
            policy=policy,
            batch=batch,
            embeddings=embeddings,
            upstream=upstream,
            provider_routing=provider_routing,
        )
        candidates = []
        for candidate in fallbacks:
            try:
                candidates.append(
                    self._dispatcher(
                        role=role,
                        embeddings=embeddings,
                        provider_routing=provider_routing if candidate.upstream == OPENROUTER else None,
                        **candidate._asdict(),
                    )
                )
            except UnpricedOperationError as error:
                logger.warning("Leaving a %s route candidate out of the %s route: %s", role, model, error)
        dispatcher.fallbacks = tuple(candidates)
        token = secrets.token_urlsafe(32)
        self._routes[token] = dispatcher
        if parent_only:
            self._parent_only.add(token)
        self._route_keys[token] = (api_key, *(candidate.api_key for candidate in fallbacks))
        return {"url": self.url, "token": token, "model": dispatcher.model, "role": role}

    def register_cli_route(self, route: CliModelRoute) -> dict[str, str]:
        """Register the route of a local run whose metric model is the user's own CLI.

        Args:
            route: Answers the calls. It needs no provider key and reserves no money.

        Returns:
            Scoped route for the parent's boxes. Readiness probes skip it, so a probe costs no CLI turn.
        """
        token = secrets.token_urlsafe(32)
        # The gateway reads only the names that both classes have.
        self._routes[token] = cast("OpenRouterDispatcher", route)
        self._parent_only.add(token)
        self._route_keys[token] = ()
        return {"url": self.url, "token": token, "model": route.model, "role": route.role}

    def _dispatcher(
        self,
        *,
        model: str,
        api_key: str,
        role: str,
        policy: ChargePolicy,
        upstream: ProviderUpstream,
        batch: bool = False,
        embeddings: bool = False,
        provider_routing: dict[str, Any] | None = None,
    ) -> OpenRouterDispatcher:
        """Build the dispatcher for one route candidate.

        Args:
            model: Exact permitted model slug.
            api_key: Provider credential retained only in the trusted parent.
            role: Task, judge, or optimization usage attribution.
            policy: Approved conversion policy for this model source.
            upstream: Fixed provider endpoint and permitted protocols.
            batch: Send chat calls through half-price OpenRouter batches.
            embeddings: Serve only ``/embeddings`` instead of chat.
            provider_routing: The owner's OpenRouter ``provider`` body (SKY-961).

        Returns:
            The dispatcher, not yet registered under a token.

        Raises:
            UnpricedOperationError: When the provider or endpoint cannot serve the route.
        """
        if embeddings and not upstream.embeddings:
            raise UnpricedOperationError(
                "This provider does not support embeddings on this route.",
                code="submission.byok_embeddings_unsupported",
            )
        if upstream == OPENROUTER:
            model = resolve_model_slug(model, client=self._client)
        elif byok_model_prefix(model, upstream.slug, custom=upstream.slug == "custom"):
            model = model.split("/", 1)[-1]
        client = self._client
        if upstream.slug == "custom":
            try:
                validate_custom_base(upstream.base_url)
                address = _pinned_address(upstream.base_url, settings.local_mode, label="custom provider endpoint")
            except ValueError as error:
                raise UnpricedOperationError(str(error)) from error
            client = httpx.Client(
                transport=_PinnedTransport(upstream.base_url, address),
                timeout=self._client.timeout,
                follow_redirects=False,
                trust_env=False,
            )
            self._provider_clients.append(client)
        # BYOK traffic follows the selected provider's own data policy.
        data_policy = (
            data_policy_for(self.runtime.username)
            if policy.kind == "managed_model" and upstream == OPENROUTER
            else None
        )
        return OpenRouterDispatcher(
            self.runtime,
            api_key=api_key,
            model=model,
            role=role,
            policy=policy,
            client=client,
            data_policy=data_policy,
            batch=(
                BatchCollector(api_key=api_key, model=model, client=self._client, heartbeat=self._beat)
                if batch and upstream == OPENROUTER
                else None
            ),
            embeddings=embeddings,
            upstream=upstream,
            provider_routing=provider_routing,
        )

    def bind_capability(
        self,
        path: str,
        handler: Callable[[bytes, dict[str, str]], ModelHTTPResult],
        *,
        token: str | None = None,
    ) -> None:
        """Serve a parent-side endpoint to callers that hold its token.

        Args:
            path: A ``/v1/_`` gateway path that no built-in endpoint uses.
            handler: Takes the raw request body and lower-cased headers.
            token: The only bearer that reaches the handler; a model route token
                then gets 403. ``None`` admits any registered route token. The
                token is not a model route: model paths still answer 401 for it.

        Raises:
            ValueError: When ``path`` is already bound or would shadow a built-in endpoint.
        """
        if path in self._capabilities or path in _BUILTIN_PATHS:
            raise ValueError(f"The gateway path {path!r} is already bound.")
        self._capabilities[path] = handler
        if token is not None:
            self._capability_tokens[path] = token

    def _capability_refusal(self, path: str, token: str) -> ModelHTTPResult | None:
        """Return the refusal for a caller of a bound capability, or ``None`` to admit it.

        Args:
            path: A bound capability path.
            token: The caller's bearer token.

        Returns:
            ``None`` for the capability's own token (or, without one, any
            registered route token); otherwise a 403 or 401 error response.
        """
        dedicated = self._capability_tokens.get(path)
        if dedicated is not None:
            # Bytes, because compare_digest refuses non-ASCII str from a hostile header.
            if secrets.compare_digest(token.encode(), dedicated.encode()):
                return None
            code, status, message = "forbidden", 403, "This capability needs its own token."
        elif token in self._routes:
            return None
        else:
            code, status, message = "unauthorized", 401, "Unknown scoped model route."
        error = {"error": {"type": code, "code": code, "message": message}}
        return ModelHTTPResult(status, "application/json", json.dumps(error).encode())

    def _beat(self) -> None:
        """Report that an economy batch is still being awaited."""
        if self.heartbeat is not None:
            self.heartbeat()

    def batches(self, token: str) -> bool:
        """Tell whether a route's chat calls wait on half-price batches.

        Args:
            token: The route token.

        Returns:
            True for an economy route.
        """
        return getattr(self._routes.get(token), "_batch", None) is not None

    def model_routes(self) -> list[dict[str, str]]:
        """Return only capabilities registered by this trusted parent for readiness probes."""
        # Callers send chat requests to these routes; an embeddings route
        # refuses them, which would fail every novelty run's setup.
        return [
            {"url": self.url, "token": token, "model": route.model, "role": route.role}
            for token, route in self._routes.items()
            if not route.embeddings and token not in self._parent_only
        ]

    def bind_evaluator(self, evaluator: EvaluatorEndpoint) -> dict[str, str]:
        """Serve the guest's scoring requests from a parent-owned evaluator.

        Args:
            evaluator: Scores each candidate the guest posts, in the parent.

        Returns:
            The opaque route the guest posts its candidates to.

        Raises:
            ValueError: When the gateway already owns an evaluator endpoint.
        """
        if self._evaluator is not None:
            raise ValueError("This gateway already owns an evaluator endpoint.")
        self._evaluator = evaluator
        return {"url": self.url, "token": self._evaluator_token}

    def bind_mcp_relay(self, relay: McpRelayEndpoint, connectors: Collection[str] = ()) -> dict[str, str]:
        """Serve one role box's MCP servers at ``/v1/mcp/<name>`` and services at ``/v1/service/<name>/``.

        Both sit behind one token. Write the box's ``.mcp.json`` with
        ``repo_services.box_mcp_config`` and the box's relay url; the box's
        proxy adds the token to each request and gives the command each
        service's url (SKY-612).

        Args:
            relay: Sends the role's MCP requests to its own servers.
            connectors: Account connector names the same token opens at
                ``/v1/mcp/<name>``. Their brokers stay in this process, so no
                provider token or desktop token goes to the box (SKY-1236).

        Returns:
            The opaque route: this gateway's url and the relay's token.
        """
        token = secrets.token_urlsafe(32)
        self._mcp_relays[token] = relay
        self._relay_connectors[token] = frozenset(connectors)
        return {"url": self.url, "token": token}

    def _mcp_relay(self, token: str) -> McpRelayEndpoint | None:
        """Find the MCP relay a scoped token opens.

        Args:
            token: Bearer token from the guest request.

        Returns:
            The relay this gateway bound to that token, or None. A token from
            another run's gateway opens nothing here.
        """
        for relay_token, relay in list(self._mcp_relays.items()):
            # Bytes, because compare_digest refuses non-ASCII str from a hostile header.
            if secrets.compare_digest(token.encode(), relay_token.encode()):
                return relay
        return None

    def _mcp_relay_call(
        self, token: str, path: str, body: Mapping[str, Any] | bytes, headers: Mapping[str, str]
    ) -> ModelHTTPResult:
        """Send one MCP or service relay request and write it under this run and the candidate its usage tags name.

        Args:
            token: The MCP relay token.
            path: ``/v1/mcp/<name>`` or ``/v1/service/<name>/<path>``, with the name percent-encoded.
            body: The client's raw body; a mapping from an in-process caller.
            headers: The request headers, with the HTTP method in ``METHOD_HEADER``.

        Returns:
            The relay's answer.

        Raises:
            ValueError: When the token opens no MCP relay of this gateway.
        """
        relay = self._mcp_relay(token)
        if relay is None:
            raise ValueError("Unknown scoped MCP relay route.")
        lowered = {name.lower(): value for name, value in headers.items()}
        recorder = self.recorder
        candidate = header_tags(lowered).get("candidate")
        if recorder is not None and candidate:
            recorder = recorder.bind(candidate_id=call_candidate_key(candidate, header_tags(lowered).get(LANE_KEY)))
        method = lowered.get(METHOD_HEADER, "POST").upper()
        raw = body if isinstance(body, bytes) else json.dumps(dict(body)).encode()
        if path.startswith(SERVICE_PATH):
            name, _, rest = path[len(SERVICE_PATH) :].partition("/")
            return relay.service(unquote(name), rest, method, raw, lowered, recorder)
        name = unquote(path[len(MCP_PATH) :].partition("?")[0])
        if name in self._token_connectors(token):
            # Box code can put any token it holds into a call, as on the repo relay (SKY-640).
            return self._account_connector_call(name, method, raw, lowered, (token, *relay.record_secrets()))
        return relay.dispatch(name, method, raw, lowered, recorder)

    def _token_connectors(self, token: str) -> frozenset[str]:
        """Return the account connector names a relay token opens.

        Args:
            token: The MCP relay token.

        Returns:
            The names, or an empty set for a token that opens none.
        """
        for relay_token, names in list(self._relay_connectors.items()):
            if secrets.compare_digest(token.encode(), relay_token.encode()):
                return names
        return frozenset()

    def _account_connector_call(
        self, name: str, method: str, raw: bytes, headers: Mapping[str, str], box_secrets: Collection[str]
    ) -> ModelHTTPResult:
        """Serve one relayed MCP request with the connector's broker in this process.

        The broker is stateless and answers one JSON-RPC request with one
        answer, so a GET event stream or a DELETE gets a 405.

        Args:
            name: The connector name.
            method: The HTTP method.
            raw: The request body.
            headers: The lowered request headers, read for the usage tags.
            box_secrets: The box's relay token and route tokens, which the record masks.

        Returns:
            The broker's answer, written as a run call.
        """
        connector_token = self._connector_tokens.get(name, "")
        broker = self._connectors.get(connector_token)
        if broker is None:
            message = {"error": {"type": "not_found", "code": "not_found", "message": "Unknown connector."}}
            return ModelHTTPResult(404, "application/json", json.dumps(message).encode())
        if method != "POST":
            message = {"error": {"type": "method_not_allowed", "code": "method_not_allowed", "message": "POST only."}}
            return ModelHTTPResult(405, "application/json", json.dumps(message).encode())
        try:
            request = json.loads(raw or b"null")
        except ValueError:
            request = None
        if not isinstance(request, dict):
            message = {
                "error": {"type": "invalid_request", "code": "invalid_request", "message": "One JSON-RPC request."}
            }
            return ModelHTTPResult(400, "application/json", json.dumps(message).encode())
        return self._recorded(
            connector_token,
            None,
            request,
            lambda: broker.dispatch(request),
            tools=broker,
            headers=headers,
            record_secrets=box_secrets,
        )

    def bind_sandbox(
        self, broker: SandboxControl, *, image: str, lifetime_seconds: float, allowed_hosts: tuple[str, ...] = ()
    ) -> None:
        """Bind the trusted runtime before passing a scoped descriptor to its child.

        Args:
            broker: Parent-owned sandbox credentials and cost accounting.
            image: Immutable deployment profile used for this workload.
            lifetime_seconds: Maximum already bounded by the configured runtime profile.
            allowed_hosts: Hosts the broker lets this run's boxes reach, which
                recovery must fund too.
        """
        if self._sandbox is not None:
            raise ValueError("This gateway already owns a sandbox broker.")
        self._sandbox = broker
        self._descriptor = {
            "url": self.url,
            "control_token": self._control_token,
            "image": image,
            "lifetime_seconds": lifetime_seconds,
            **({"allowed_hosts": sorted(allowed_hosts)} if allowed_hosts else {}),
        }

    def detach_sandbox(self) -> SandboxControl | None:
        """Take the bound sandbox broker out of this gateway, so ``close`` does not stop its boxes.

        The caller then owns the broker and must close it, which stops the
        boxes and settles their usage.

        Returns:
            The bound broker, or ``None`` when no broker is bound.
        """
        broker, self._sandbox = self._sandbox, None
        return broker

    def fund_parent_sandbox(self, allowed_hosts: tuple[str, ...]) -> None:
        """Count one more parent-owned box reaching ``allowed_hosts`` in this run's recovery bound.

        Args:
            allowed_hosts: Hosts the parent's box may reach before it goes offline.

        Raises:
            ValueError: When no sandbox broker is bound yet.
        """
        if self._descriptor is None:
            raise ValueError("This gateway has no sandbox broker to open a parent box with.")
        self._descriptor[PARENT_HOSTS_KEY] = sorted(set(allowed_hosts))

    def allow_guest_hosts(self, allowed_hosts: tuple[str, ...]) -> None:
        """Let the guest's boxes reach ``allowed_hosts``, such as the proposer's registries.

        The guest asks for these hosts when it opens a box; the broker refuses
        any host outside this grant, so the guest can never widen it.

        Args:
            allowed_hosts: Named hosts; empty keeps every guest box offline.

        Raises:
            ValueError: When no sandbox broker is bound yet.
        """
        if self._sandbox is None:
            raise ValueError("This gateway has no sandbox broker to grant hosts on.")
        self._sandbox.allow_guest_hosts(tuple(sorted(set(allowed_hosts))))

    def parent_sandbox_runtime(self) -> Any:
        """Return the runtime the parent opens its own scoring box with.

        Returns:
            A runtime limited to the hosts :meth:`fund_parent_sandbox` recorded.

        Raises:
            ValueError: When the parent box was never funded.
        """
        hosts = (self._descriptor or {}).get(PARENT_HOSTS_KEY)
        if self._sandbox is None or hosts is None:
            raise ValueError("Fund the parent's box before opening it.")
        return self._sandbox.parent_runtime(tuple(hosts))

    def dispatch_guest(
        self,
        token: str,
        path: str,
        body: Mapping[str, Any] | bytes,
        headers: Mapping[str, str],
        *,
        record_refusal: bool = True,
    ) -> ModelHTTPResult:
        """Serve a sandbox mailbox request under its original fixed model role.

        Args:
            token: Short-lived scoped role credential registered by this parent.
            path: Supported model protocol path, own-budget state endpoint, or MCP or service relay path.
            body: Exact model request emitted by the guest SDK; raw bytes for an MCP or service relay path.
            headers: Permitted protocol headers, never upstream credentials.
            record_refusal: Whether a budget refusal goes into ``budget_refusal``. A trusted call that runs
                beside the box passes False, so its refusal is never read as the box's own (SKY-1037).

        Returns:
            Model response after authoritative admission and settlement.

        Raises:
            TypeError: When a path other than an MCP or service relay path gets raw bytes.
        """
        if path.startswith((MCP_PATH, SERVICE_PATH)):
            return self._mcp_relay_call(token, path, body, headers)
        if isinstance(body, bytes):
            raise TypeError("A JSON object is required.")
        route = self._routes.get(token)
        if path in self._capabilities:
            refusal = self._capability_refusal(path, token)
            if refusal is not None and path not in self._capability_tokens:
                raise ValueError("Unknown scoped model route.")
            if refusal is not None:
                return refusal
            body_bytes = json.dumps(dict(body)).encode()
            return self._capabilities[path](body_bytes, {name.lower(): value for name, value in headers.items()})
        tools = self._tool_broker(token)
        is_tools = tools is not None
        is_evaluator = self._evaluator is not None and secrets.compare_digest(token, self._evaluator_token)
        is_packages = self._packages is not None and secrets.compare_digest(token, self._package_token)
        if route is None and not is_tools and not is_evaluator and not is_packages:
            raise ValueError("Unknown scoped model route.")
        if _unbound_capability(path, self._capabilities):
            message = {"error": {"type": "not_found", "code": "not_found", "message": "Unknown protected endpoint."}}
            return ModelHTTPResult(404, "application/json", json.dumps(message).encode())
        if path == "/v1/_budget/state":
            snapshot = self._budget_state()
            return ModelHTTPResult(200, "application/json", json.dumps(snapshot, default=str).encode())
        if is_packages:
            if path != "/v1/_packages":
                raise ValueError("The package capability can only fetch its registered artifacts.")
            return self._packages.dispatch(body)
        if is_evaluator:
            if path != "/v1/_evaluator":
                raise ValueError("The evaluator capability cannot dispatch models, tools, or sandbox commands.")
            return self._recorded(token, None, body, lambda: self._evaluate(body, headers), headers=headers)
        if is_tools:
            if path != "/v1/_mcp":
                raise ValueError("The tool capability cannot dispatch models or sandbox commands.")
            return self._recorded(token, None, body, lambda: tools.dispatch(body), tools=tools, headers=headers)
        try:
            response = self._recorded(
                token,
                route,
                body,
                lambda: route.dispatch(
                    path.removeprefix("/v1"),
                    body,
                    operation_key=_model_attempt_key(headers),
                    protocol_headers=headers,
                ),
                headers=headers,
            )
        except BudgetInsufficientError as error:
            if record_refusal:
                self.budget_refusal = error
            raise
        self._observe(route, body, response)
        return response

    def dispatch_route(
        self, token: str, path: str, body: Mapping[str, Any], headers: Mapping[str, str]
    ) -> ModelHTTPResult:
        """Serve a model request from a parent box, which may reach only its model routes.

        The parent's own boxes run untrusted repository code, so they get no
        evaluator, package, tool, control or other capability, even when that
        code learns one of their tokens. Refusing here, before the evaluator,
        also keeps a version from calling back into the scorer that runs it.

        Args:
            token: Scoped model route credential registered by this parent.
            path: Model protocol path.
            body: Exact model request emitted by the box's SDK.
            headers: Permitted protocol headers.

        Returns:
            Model response after authoritative admission and settlement.

        Raises:
            ValueError: When the token is not a model route or the path is a capability.
        """
        if token not in self._routes or path.startswith("/v1/_") or path in self._capabilities:
            raise ValueError("A parent box reaches only its scoped model route.")
        return self.dispatch_guest(token, path, body, headers)

    def observe_role(self, role: str, observer: Callable[[Mapping[str, Any]], None]) -> None:
        """Show every answered model call of one role to a parent-side observer.

        Args:
            role: The route role to watch, such as ``optimization``.
            observer: Receives each answered request body; it must return quickly.
        """
        self._observers.setdefault(role, []).append(observer)

    def _observe(self, route: OpenRouterDispatcher, body: Mapping[str, Any], response: ModelHTTPResult) -> None:
        """Pass one answered model call to its role's observers.

        Args:
            route: The route that served the call.
            body: The model request.
            response: The reply the caller received.
        """
        if not 200 <= response.status < 300:
            return
        for observer in self._observers.get(route.role, ()):
            try:
                observer(body)
            except Exception:  # isolation boundary: an observer must never fail the model call it watched
                logger.warning("A model-call observer failed.", exc_info=True)

    def _evaluate(self, body: Mapping[str, Any], headers: Mapping[str, str]) -> ModelHTTPResult:
        """Score one guest version under the candidate and lane its usage tags name.

        The scorer's relayed service and MCP calls read the candidate from the
        open usage scope, and the guest's tags header is the only place it is.

        Args:
            body: The guest's scoring request.
            headers: The request headers, read only for the usage tags.

        Returns:
            The evaluator's answer, unchanged.
        """
        with usage_scope(**header_tags(headers)):
            return self._evaluator.dispatch(body)

    def _recorded(
        self,
        token: str,
        route: OpenRouterDispatcher | None,
        body: Mapping[str, Any],
        dispatch: Callable[[], ModelHTTPResult],
        *,
        tools: McpToolsBroker | None = None,
        headers: Mapping[str, str] | None = None,
        record_secrets: Collection[str] = (),
    ) -> ModelHTTPResult:
        """Run one model, tool or evaluator call and write it as a run call.

        The call is written under the candidate its usage tags name: the
        request's tags header from a box, or the parent's open usage scope for
        an in-process call. A call that serves no candidate, such as a
        proposer call, goes to the recorder fallback, ``NO_CANDIDATE_ID``.

        Args:
            token: The scoped token the caller sent; it is a secret for the record.
            route: The model route, or None for a tool or evaluator call.
            body: The request body.
            dispatch: Serves the call.
            tools: The tool broker the call goes to, whose bound header and
                URL query values are secrets for the record.
            headers: The request headers, read only for the usage tags.
            record_secrets: More values the record masks, such as the calling box's tokens.

        Returns:
            The call's answer, unchanged.
        """
        if tools is not None:
            dispatch = partial(self._notice_reauthentication, token, body, dispatch)
        recorder = self.recorder
        if recorder is None:
            return dispatch()
        tags = header_tags(headers)
        candidate = tags.get("candidate")
        if candidate:
            recorder = recorder.bind(candidate_id=call_candidate_key(candidate, tags.get(LANE_KEY)))
        secret_values = [token, *self._route_keys.get(token, ()), *record_secrets]
        if route is not None:
            kind, target, recorder = "model", route.model, recorder.bind(role=route.role)
        elif tools is not None:
            server = next((name for name, value in self._connector_tokens.items() if value == token), "roster")
            kind, target = "mcp", _tool_target(server, tools.url, body)
            # A bound header is often "Bearer <key>", and a tool may echo the bare key.
            for value in (tools.headers or {}).values():
                secret_values += credential_fragments(value)
            secret_values += credential_fragments(None, endpoint=tools.url)
            # A tool that echoes its request line shows the query values still percent-encoded.
            secret_values += [part.partition("=")[2] for part in urlsplit(tools.url).query.split("&")]
        else:
            kind, target = "evaluator", "evaluator"
        request = json.dumps(dict(body), default=str)
        started = recorder.start()
        with settled_charges() as charges:
            try:
                response = dispatch()
            except (BudgetReached, BudgetInsufficientError) as error:
                recorder.record(
                    started,
                    kind=kind,
                    target=target,
                    status="refused",
                    request=request,
                    failure_reason=type(error).__name__,
                    cost_usd=_call_cost(route, charges),
                    secrets=secret_values,
                )
                raise
            except BaseException as error:  # a worker stop or cancel must still leave the call in the record
                recorder.record(
                    started,
                    kind=kind,
                    target=target,
                    status="failed",
                    request=request,
                    failure_reason=f"{type(error).__name__}: {error}",
                    cost_usd=_call_cost(route, charges),
                    secrets=secret_values,
                )
                raise
        ok = 200 <= response.status < 300
        recorder.record(
            started,
            kind=kind,
            target=target,
            status="ok" if ok else str(response.status),
            request=request,
            response=response.body,
            failure_reason=None if ok else f"HTTP {response.status}",
            cost_usd=_call_cost(route, charges),
            secrets=secret_values,
        )
        return response

    def _tool_broker(self, token: str) -> McpToolsBroker | None:
        """Find the tool roster a scoped token opens.

        Args:
            token: Bearer token from the guest request.

        Returns:
            The live MCP or connector broker for that token, or None.
        """
        if self._tools is not None and secrets.compare_digest(token, self._tool_token):
            return self._tools
        for connector_token, broker in list(self._connectors.items()):
            if secrets.compare_digest(token, connector_token):
                return broker
        return None

    def _notice_reauthentication(
        self, token: str, body: Mapping[str, Any], dispatch: Callable[[], ModelHTTPResult]
    ) -> ModelHTTPResult:
        """Serve one tool call, and tell the run log when its connector needs a new sign-in.

        Args:
            token: The scoped token the caller sent.
            body: The JSON-RPC request.
            dispatch: Serves the call.

        Returns:
            The call's answer. On the Mac, a tool result with the hosted
            proxy's Codex ``connector_auth_failure`` also writes the notice, and
            one with its ``approval_required`` mark writes that notice. On
            hosted, a connector ``tools/call`` whose sign-in is not usable
            answers that same tool result, as the hosted proxy does.

        Raises:
            McpOAuthError: The broker's sign-in error, after the run log notice.
            McpEndpointAuthError: The endpoint refused the credential, after the notice.
            McpToolRefusalError: The hosted proxy refused the call, after the notice.
        """
        try:
            answer = dispatch()
        except McpToolRefusalError as error:
            name = next((name for name, value in self._connector_tokens.items() if value == token), None)
            # Only the hosted proxy, which the Mac calls, sends these reasons;
            # another endpoint's error data is not trusted for a notice.
            if name is not None and settings.local_mode:
                if error.reason in _REAUTH_REASONS:
                    self._reauthentication_required(name)
                elif error.reason == "approval_required":
                    # A hosted proxy from before SKY-1253 refuses a tool with this
                    # error; the current proxy answers a tool result instead.
                    self._approval_required(
                        name, str(error.data.get("tool") or ""), str(error.data.get("approval") or ""), None
                    )
            raise
        except (McpOAuthError, McpEndpointAuthError) as error:
            # On the Mac a refused credential is the desktop token, not the
            # connector's sign-in, so only hosted turns it into a reconnect notice.
            reauth = (
                error.code == "mcp_connection.reauth_required"
                if isinstance(error, McpOAuthError)
                else not error.insufficient_scope and not settings.local_mode
            )
            name = next((name for name, value in self._connector_tokens.items() if value == token), None)
            if reauth and name is not None:
                self._reauthentication_required(name)
            elif name is not None and settings.local_mode and isinstance(error, McpEndpointAuthError):
                # The hosted proxy refused the desktop token, as after the Mac's link is revoked.
                self._notify_run(
                    "connector.hosted_link_failed",
                    f"The run could not reach the connector {name} through your Skynet account: the account "
                    "refused this computer's link. Check the account link in Settings, then start the run again.",
                    {"connector": name, "reason": "hosted_link.refused"},
                )
            elif isinstance(error, McpOAuthError) and error.code.startswith("hosted_link.") and name is not None:
                self._notify_run(
                    "connector.hosted_link_failed",
                    f"The run could not reach the connector {name} through your Skynet account: {error.message} "
                    "Check the account link in Settings, then start the run again.",
                    {"connector": name, "reason": error.code},
                )
            result = self._auth_failure_result(name, body, error)
            if result is None:
                raise
            return result
        if settings.local_mode:
            name = next((name for name, value in self._connector_tokens.items() if value == token), None)
            mark = _approval_mark(answer.body)
            if name is not None and _auth_failure_reason(answer.body) in _REAUTH_REASONS:
                self._reauthentication_required(name)
            elif name is not None and mark is not None:
                # The run's own gate let the call through; the proxy refused it,
                # as after a mode change in Settings during the run.
                self._approval_required(name, *mark)
        return answer

    def _auth_failure_result(
        self, name: str | None, body: Mapping[str, Any], error: McpOAuthError | McpEndpointAuthError
    ) -> ModelHTTPResult | None:
        """Build the hosted proxy's ``connector_auth_failure`` tool result for a hosted connector call.

        Args:
            name: The connector name, or ``None`` for another roster.
            body: The JSON-RPC request.
            error: The sign-in or endpoint error.

        Returns:
            The JSON-RPC answer, or ``None`` on the Mac, for another method,
            another roster, or a sign-in error that is not about the connector.
        """
        if name is None or settings.local_mode or body.get("method") != "tools/call":
            return None
        record = self._account_connectors().get(name)
        if record is None:
            return None
        url = None
        if isinstance(error, McpOAuthError):
            reason = AUTH_REASONS.get(error.code)
            if reason is None:
                return None
            error_code, message = error.code, error.message
        elif isinstance(error, DatasetCredentialError):
            # Only the connectors page renews a connector credential, as on the hosted proxy.
            reason, error_code, message = "reauthentication_required", "dataset.credential_invalid", str(error)
            url = reconnect_url("")
        elif error.insufficient_scope:
            reason, error_code, message = "oauth_upgrade_required", "mcp_endpoint.insufficient_scope", str(error)
        else:
            reason, error_code, message = "reauthentication_required", "mcp_endpoint.unauthorized", str(error)
        title = connector_title(record.title, name)
        result = connector_auth_failure(record.id, title, reason, message, error_code, url=url)
        answer = {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
        return ModelHTTPResult(200, "application/json", json.dumps(answer).encode())

    def _notify_run(self, event: str, message: str, fields: dict[str, Any]) -> None:
        """Write one connector notice to the run log, or to the process log without a run.

        Args:
            event: Stable event name, such as ``connector.approval_required``.
            message: English text for the user.
            fields: Token-free details.
        """
        # A tool the agent calls again and again would fill the run log.
        key = (event, str(fields.get("connector")), str(fields.get("tool")))
        with self._notice_lock:
            if key in self._noticed:
                return
            self._noticed.add(key)
        if self.run_log is None:
            logger.warning("%s %s", message, fields)
        else:
            self.run_log(event, message, fields)

    def _approval_required(self, name: str, tool: str, mode: str, safe: bool | None) -> None:
        """Tell the run log that a connector tool needs an approval, so the run did not call it.

        Args:
            name: Connector name.
            tool: Tool name.
            mode: The tool's approval mode.
            safe: Whether Auto would let the tool run, or ``None`` when not known.
        """
        if safe is False:
            fix = "Its server does not mark it as safe to run without a person."
        elif safe is True:
            fix = "Set the tool to run automatically to let runs use it."
        else:
            fix = (
                "Runs can use it only when it is set to run automatically and its server marks it "
                "as safe to run without a person."
            )
        self._notify_run(
            "connector.approval_required",
            f"approval_required: the tool {tool} of the connector {name} needs an approval, "
            f"so the run did not call it. {fix}",
            {"connector": name, "tool": tool, "approval": mode, "reason": "approval_required"},
        )

    def _reauthentication_required(self, name: str) -> None:
        """Tell the run log that a connector needs a new sign-in, and where to do it.

        Args:
            name: Connector name.
        """
        record = self._account_connectors().get(name)
        # The Mac has no web connectors page; the user reconnects on the hosted app.
        base = settings.hosted_app_url if settings.local_mode else None
        self._notify_run(
            "connector.reauthentication_required",
            f"Sign in to the connector {name} again. Open the reconnect link, then start the run again.",
            {
                "connector": name,
                "reason": "reauthentication_required",
                "reconnect_url": reconnect_url(record.id if record else "", base),
            },
        )

    def _local_server_failed(self, name: str, error: Exception) -> None:
        """Tell the run log that a local MCP server on this Mac could not join the run.

        Args:
            name: The local server name.
            error: Why its broker did not open.
        """
        reason = error.code if isinstance(error, McpOAuthError) else "mcp_connection.tools_unavailable"
        self._notify_run(
            "connector.local_server_failed",
            f"The run could not open the local MCP server {name}, so it runs without it. "
            "Check the server in Settings, then start the run again.",
            {"connector": name, "reason": reason},
        )

    def _account_connectors(self) -> dict[str, AccountConnector]:
        """Read the account's MCP connections once for this gateway.

        Returns:
            Each connection by name; empty when the list cannot be read.
        """
        # The gateway serves calls on many threads; the lock gives one read.
        with self._account_lock:
            if self._account is None:
                self._account = self._read_account_connectors()
            return self._account

    def _read_account_connectors(self) -> dict[str, AccountConnector]:
        """Read the account's MCP connections.

        On the Mac they come from hosted, which keeps every provider token; on
        hosted they come from the local table.

        Returns:
            Each connection by name; empty when the list cannot be read.
        """
        username = self.runtime.username
        if settings.local_mode:
            try:
                rows = hosted_link.mcp_connections(self.runtime.service.engine, username)
            except DomainError as error:
                logger.warning("The run cannot read the hosted connector list: %s", error.code)
                rows = []
            return {
                row["name"]: AccountConnector(
                    id=str(row.get("id") or ""),
                    enabled=row.get("enabled") is not False,
                    status=str(row.get("status") or ""),
                    tool_approvals=dict(row["tool_approvals"]) if isinstance(row.get("tool_approvals"), dict) else {},
                    title=str(row.get("title") or ""),
                    kind=str(row.get("kind") or KIND_REMOTE),
                    preset=row["preset"] if isinstance(row.get("preset"), str) else None,
                    server_url=str(row.get("server_url") or ""),
                )
                for row in rows
                if isinstance(row.get("name"), str)
            }
        try:
            views = list_connections(username)
        except RuntimeError:
            # A process that never bound the connection table has no connections.
            views = []
        return {
            view.name: AccountConnector(
                view.id, view.enabled, view.status, dict(view.tool_approvals), view.title, view.kind, view.preset
            )
            for view in views
        }

    def account_connector_names(self) -> list[str]:
        """Return the account's connectors a run should get.

        A connection that needs a new sign-in stays in the list, so the run log
        tells the user how to reconnect it.

        Returns:
            Names of the enabled connections that are connected or need a new
            sign-in, then on the Mac the enabled local MCP servers (SKY-1237).
        """
        account = self._account_connectors()
        names = [
            name
            for name, record in account.items()
            if record.enabled and record.status in (STATUS_CONNECTED, STATUS_NEEDS_AUTH)
        ]
        if settings.local_mode:
            # An account connection wins over a local server with the same name or, once connected, the same URL.
            urls = [record.server_url for record in account.values() if record.status == STATUS_CONNECTED]
            local_names = local_mcp.get_manager().run_server_names(account_urls=urls)
            names += [name for name in local_names if name not in account]
        return names

    def _approval_gate(
        self,
        name: str,
        title: str,
        approvals: Mapping[str, str],
        annotations: Callable[[str], Any],
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None,
    ) -> Callable[[str, str, dict[str, Any]], bool]:
        """Apply the connection's tool approvals before any other gate.

        No person can approve a connector tool during a run, so the gate
        refuses each tool that the shared policy does not let run unattended.

        Args:
            name: Connector name.
            title: The connector title the user sees.
            approvals: The connection's ``tool_approvals``.
            annotations: Returns a tool's MCP annotations from the broker's listing.
            authorize_tool: Optional blocking approval gate for protected chat tools.

        Returns:
            A gate that refuses a tool that needs an approval, then asks the other gate.
        """

        def gate(call_id: str, tool: str, arguments: dict[str, Any]) -> bool:
            """Apply the shared approval policy, then ask the other gate.

            Args:
                call_id: The tool call id.
                tool: Tool name.
                arguments: The tool arguments.

            Returns:
                Whether the tool may run.

            Raises:
                McpToolBlockedError: When the tool needs an approval. No user is
                    asked, so the agent must not read the answer as a decline.
            """
            listed = annotations(tool)
            refusal = unattended_tool_refusal(approvals, title, tool, listed)
            if refusal is not None:
                self._approval_required(name, tool, refusal[0], auto_would_run(listed))
                raise McpToolBlockedError(refusal[1])
            return authorize_tool is None or authorize_tool(call_id, tool, arguments)

        return gate

    def _connector_routes(
        self,
        names: Any,
        *,
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None,
        allow_private: bool = False,
    ) -> dict[str, dict[str, str]]:
        """Open one parent-keyed broker for each of the owner's OAuth MCP connections.

        Each name must be the owner's OAuth MCP server connection; its broker
        adds the owner's token on the parent and has no meter, because the
        owner's account pays the service, as for BYOK. Catalog hosts get no
        route here: a role reaches them only through its own ``.mcp.json`` and
        a ``managed`` secret binding (E49/E50). On the Mac each broker calls
        the hosted MCP proxy with the desktop token, so no provider token
        reaches the Mac (SKY-1236). A disabled connection gets no route, and
        one that needs a new sign-in gets a run log notice instead of a route.
        On hosted a dataset connection's broker runs the dataset tools in
        process, and a Notion or Hugging Face connection also gets the dataset
        tools of its linked provider (SKY-1240). On the Mac a name with no
        account connection may be an enabled local MCP server; its broker runs
        on this Mac with the same tool approvals (SKY-1237). A local server
        whose broker does not open gets a run log notice instead of a route.

        Args:
            names: OAuth connection names from the run's tool list.
            authorize_tool: Optional blocking approval gate for protected chat tools.
            allow_private: Deployment opt-in for private MCP destinations.

        Returns:
            Each connector's scoped route: this gateway's URL and its own token.

        Raises:
            ValueError: When the list is malformed.
            McpOAuthError: When a name is not one of the owner's connections.
        """
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ValueError("The connector list must be a list of connector names.")
        account = self._account_connectors()
        username = self.runtime.username
        brokers: dict[str, tuple[str | None, Callable[[], str] | None, AccountConnector | None, str | None]] = {}
        local_names: list[str] = []
        local_servers = local_mcp.get_manager().run_server_names() if settings.local_mode else []
        for name in dict.fromkeys(names):
            record = account.get(name)
            if record is None and name in local_servers:
                local_names.append(name)
                continue
            if record is not None and not record.enabled:
                logger.info("The connector %s is off, so the run gets no route to it.", name)
                continue
            if record is not None and record.status == STATUS_NEEDS_AUTH:
                self._reauthentication_required(name)
                continue
            if settings.local_mode:
                if record is None or record.status != STATUS_CONNECTED:
                    raise McpOAuthError("mcp_connection.unknown_connector", 404, name=name)
                engine = self.runtime.service.engine
                brokers[name] = (
                    hosted_link.mcp_proxy_url(record.id),
                    partial(_desktop_token, engine, username),
                    record,
                    None,
                )
                continue
            provider = dataset_provider(record.kind, record.preset) if record is not None else None
            if record is not None and record.kind == KIND_DATASET:
                if provider is None or record.status != STATUS_CONNECTED:
                    raise McpOAuthError("mcp_connection.unknown_connector", 404, name=name)
                brokers[name] = (None, None, record, provider)
                continue
            try:
                url = connected_server_url(username, name)
            except McpOAuthError as error:
                if error.code != "mcp_connection.reauth_required":
                    raise
                self._reauthentication_required(name)
                continue
            if url is None:
                raise McpOAuthError("mcp_connection.unknown_connector", 404, name=name)
            brokers[name] = (
                url,
                lambda name=name, url=url: access_token(username, name, url),
                record,
                provider,
            )
        routes: dict[str, dict[str, str]] = {}
        for name, (url, token_source, record, provider) in brokers.items():
            token = self._connector_tokens.get(name)
            if token is None:
                token = secrets.token_urlsafe(32)
                approvals = record.tool_approvals if record is not None else {}
                title = connector_title(record.title if record is not None else "", name)
                # The gate reads annotations from the broker it guards, which
                # exists only after the gate, so it reads the broker late.
                chosen: list[tuple[McpToolsBroker, bool]] = []
                gate = self._approval_gate(
                    name,
                    title,
                    approvals,
                    lambda tool, chosen=chosen: _listed_annotations(chosen[0][0], chosen[0][1], tool),
                    authorize_tool,
                )
                remote = None
                if url is not None:
                    remote = ConnectorToolsBroker(
                        url,
                        token_source=token_source,
                        allow_private=allow_private,
                        check_admission=self.runtime.check_admission,
                        # On the Mac every account connector goes through Skynet's
                        # hosted proxy, whose auth-failure result the Mac must read.
                        trust_codex_meta=settings.local_mode,
                        hosted_proxy=settings.local_mode,
                        authorize_tool=gate,
                    )
                broker: McpToolsBroker
                in_process = provider is not None and (
                    remote is None or is_linked(connections_engine(), username, provider)
                )
                if in_process:
                    # Only a dataset connection raises on a dead credential, so
                    # the run log asks the user to reconnect it. A shared row
                    # keeps its working remote sign-in, so there it stays a
                    # tool error.
                    broker = DatasetToolsBroker(
                        connections_engine(),
                        username,
                        provider,
                        check_admission=self.runtime.check_admission,
                        remote=remote,
                        authorize_tool=gate,
                        reconnect_errors=remote is None,
                    )
                elif remote is not None:
                    broker = remote
                else:
                    raise McpOAuthError("mcp_connection.unknown_connector", 404, name=name)
                # Skynet's dataset tools run in process here, or on the Mac in the
                # hosted proxy, which lists them with no annotations and checks
                # every call again with the real roster.
                dataset_tools = in_process or (
                    settings.local_mode
                    and record is not None
                    and dataset_provider(record.kind, record.preset) is not None
                )
                chosen.append((broker, dataset_tools))
                self._connectors[token] = broker
                self._connector_tokens[name] = token
            routes[name] = {"url": self.url, "token": token}
        for name in local_names:
            token = self._connector_tokens.get(name)
            if token is None:
                manager = local_mcp.get_manager()
                # One broken server on this Mac must not stop a run that uses other connectors.
                try:
                    broker = manager.run_broker(
                        name,
                        check_admission=self.runtime.check_admission,
                        authorize_tool=self._approval_gate(
                            name, name, manager.tool_approvals(name), _local_annotations, authorize_tool
                        ),
                    )
                except Exception as error:
                    self._local_server_failed(name, error)
                    continue
                token = secrets.token_urlsafe(32)
                self._connectors[token] = broker
                self._connector_tokens[name] = token
            routes[name] = {"url": self.url, "token": token}
        return routes

    def _budget_state(self) -> dict[str, Any]:
        """Expose only the owning run's state and mark replaced capabilities as fenced."""
        snapshot = asdict(self.runtime.service.get(self.runtime.budget_id, self.runtime.username))
        snapshot.pop("username", None)
        snapshot.pop("account_available_cents", None)
        if snapshot["generation"] != self.runtime.generation:
            snapshot["blocked_reason"] = "generation_fenced"
        return snapshot

    def cost_ceiling_cents(self) -> int:
        """Return the cents a guest may plan its own spending against.

        Returns:
            The budget's total, or for a budget without a limit whatever the
            account can still fund; never below one cent so the guest's
            ceiling stays a valid request field.
        """
        snapshot = self.runtime.service.get(self.runtime.budget_id, self.runtime.username)
        ceiling = snapshot.available_cents if snapshot.uncapped else snapshot.total_cents
        return max(1, int(ceiling))

    def protect_payload(
        self,
        payload: dict[str, Any],
        *,
        managed_key: str,
        allow_private_tools: bool = False,
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None = None,
        allow_batch: bool = True,
        account_connectors: bool = False,
    ) -> dict[str, Any]:
        """Replace resolved provider credentials with fixed, metered model-role routes.

        Args:
            payload: In-memory submission after account-owned credentials are resolved.
            managed_key: Platform OpenRouter credential used only for managed roles.
            allow_private_tools: Explicit deployment opt-in for private MCP destinations.
            authorize_tool: Optional blocking approval gate for protected chat tools.
            allow_batch: Whether economy choices may route managed models through batches.
            account_connectors: Add the account's enabled connectors to the
                payload's connector list first, as for a repo run (SKY-1236).

        Returns:
            A copied payload carrying opaque role routes and no model provider keys.

        Raises:
            UnpricedOperationError: When a configured external route cannot be verified.
        """
        result = copy.deepcopy(payload)
        for key in (
            "_skynet_tools_route",
            CONNECTOR_ROUTES_KEY,
            "_skynet_evaluator_route",
            "_skynet_packages_route",
            "_budget_gateway_descriptor",
        ):
            result.pop(key, None)
        source = result.get("tool_source")
        if isinstance(source, dict) and source.get("kind") == "live_mcp":
            if any(
                field in source
                for field in (
                    MCP_CREDENTIAL_REF_FIELD,
                    MCP_CREDENTIAL_REVISION_FIELD,
                    MCP_URL_REF_FIELD,
                    MCP_URL_REVISION_FIELD,
                )
            ):
                raise ValueError("The MCP credential reference must be resolved by the trusted parent.")
            if self._tools is not None:
                raise ValueError("This gateway already owns a tool roster.")
            self._tools = McpToolsBroker(
                str(source.get("mcp_url") or ""),
                auth_header=source.pop("mcp_auth_header", None),
                tool_filter=source.get("tool_filter"),
                allow_private=allow_private_tools,
                check_admission=self.runtime.check_admission,
                authorize_tool=authorize_tool,
            )
            source["mcp_url"] = "https://scoped-tools.invalid/mcp"
            result["_skynet_tools_route"] = {"url": self.url, "token": self._tool_token}
        listed = result.get(CONNECTORS_KEY) or []
        if account_connectors and isinstance(listed, list):
            # A malformed name stays in the list, so _connector_routes rejects it.
            result[CONNECTORS_KEY] = [
                *listed,
                *(name for name in self.account_connector_names() if name not in listed),
            ]
        if result.get(CONNECTORS_KEY):
            result[CONNECTOR_ROUTES_KEY] = self._connector_routes(
                result[CONNECTORS_KEY],
                authorize_tool=authorize_tool,
                allow_private=allow_private_tools,
            )
        if self._descriptor is not None:
            result["_budget_gateway_descriptor"] = {
                key: value for key, value in self._descriptor.items() if key != PARENT_HOSTS_KEY
            }
        models = []
        for key, role in (
            ("model_config", "task"),
            ("reflection_model_config", "optimization"),
            ("task_model_config", "task"),
        ):
            if isinstance(result.get(key), dict):
                models.append((result[key], role))
        scorer = result.get("scorer")
        if isinstance(scorer, dict) and scorer.get("kind", "python") == "python":
            lock_document = scorer.get("dependency_lock")
            registry = result.pop("dependency_registry", None)
            if lock_document is not None:
                if self._descriptor is None:
                    raise ValueError("Package installation requires the protected sandbox profile.")
                lock = verify_dependency_lock(
                    lock_document,
                    image=self._descriptor["image"],
                    code=str(scorer.get("metric_code") or ""),
                )
                registry = lock.registry_url
                artifacts = [wheel.model_dump(mode="json") for wheel in lock.artifacts]
            else:
                artifacts = None
            if registry is not None:
                self._packages = PackageBroker(
                    registry,
                    check_admission=self.runtime.check_admission,
                    allow_private=allow_private_tools,
                    artifacts=artifacts,
                )
                result["_skynet_packages_route"] = {"url": self.url, "token": self._package_token}
        if isinstance(scorer, dict) and scorer.get("kind") == "remote":
            if any(
                field in scorer
                for field in (
                    SCORER_CREDENTIAL_REF_FIELD,
                    SCORER_CREDENTIAL_REVISION_FIELD,
                    SCORER_URL_REF_FIELD,
                    SCORER_URL_REVISION_FIELD,
                )
            ):
                raise ValueError("The evaluator credential reference must be resolved by the trusted parent.")
            if self._evaluator is not None:
                raise ValueError("This gateway already owns an evaluator endpoint.")
            self._evaluator = RemoteEvaluatorBroker(
                str(scorer.get("url") or ""),
                secret=scorer.pop("secret", None),
                timeout_seconds=float(scorer.get("timeout_seconds", 60)),
                check_admission=self.runtime.check_admission,
                allow_private=allow_private_tools,
            )
            scorer["url"] = "https://scoped-evaluator.invalid/score"
            # Remote evaluators never use the optional Python scorer model or its credentials.
            scorer.pop("model", None)
            result["_skynet_evaluator_route"] = {"url": self.url, "token": self._evaluator_token}
        elif isinstance(scorer, dict) and isinstance(scorer.get("model"), dict):
            models.append((scorer["model"], "judge"))
        for key, role in (
            ("generation_models", "task"),
            ("reflection_models", "optimization"),
            ("extra_reflection_model_configs", "optimization"),
        ):
            models.extend((config, role) for config in result.get(key, []) if isinstance(config, dict))
        economy = bool(result.get("economy_mode"))
        shinka = result.get("shinka")
        novelty = isinstance(shinka, dict) and bool(shinka.get("novelty"))
        reflection = result.get("reflection_model_config")
        if isinstance(reflection, dict):
            validate_byok_novelty(
                {**reflection, "token_source": reflection.get("token_source") or result.get("token_source")}, novelty
            )
        for config, role in models:
            source = config.get("token_source") or result.get("token_source") or "managed"
            extra = config.get("extra") or {}
            # A model's own economy choice rides in ``extra`` so the sandbox
            # request shape stays fixed. Batching is decided here, so the flag
            # never reaches the guest, whose model calls pass ``extra`` on.
            economy_model = bool(extra.pop(ECONOMY_KEY, False))
            # Popped before the scrub: the candidates carry keys the guest must
            # never see, and the scrub would leave the list's other fields.
            routes = extra.pop(BYOK_ROUTES_KEY, None)
            routing = config.get("provider_routing")
            # The route forces the routing onto every call; guest bodies never carry it (SKY-961).
            provider = provider_body(ProviderRouting.model_validate(routing)) if isinstance(routing, dict) else {}
            if source not in ("managed", "byok"):
                # A run saved before SKY-1208 can still name the removed CLI subscription source.
                raise UnpricedOperationError(f"Unknown token source {source!r}.")
            endpoint = extra.get("api_base") or extra.get("base_url") or config.get("base_url")
            upstream = resolve_upstream(config) if source == "byok" else OPENROUTER
            if source == "managed" and endpoint and urlsplit(str(endpoint)).hostname != "openrouter.ai":
                raise UnpricedOperationError("An explicit custom endpoint cannot be silently rerouted.")
            model = str(extra.get("model") or config.get("name", "")).removeprefix("openrouter/")
            policy = ChargePolicy("byok_model" if source == "byok" else "managed_model")
            if source == "byok" and isinstance(routes, ByokRoutes):
                candidates = self._route_candidates(config, model, routes, managed_key=managed_key)
            else:
                key = extra.get("api_key") if source == "byok" else managed_key
                candidates = [RouteCandidate(model, str(key), policy, upstream)] if key else []
            if not candidates:
                raise UnpricedOperationError("This model role has no available provider credential.")
            primary = candidates[0]
            model, key, policy, upstream = primary
            # The run-level flag is the older form and still means every model.
            batched = allow_batch and (economy or economy_model) and source == "managed"
            route = self.register(
                model=model,
                api_key=key,
                role=role,
                policy=policy,
                batch=batched,
                upstream=upstream,
                fallbacks=candidates[1:],
                provider_routing=provider,
            )
            if upstream.slug == "custom":
                route["byok_custom_endpoint"] = True
            cleaned = scrub_model_config(config)
            config.clear()
            config.update(cleaned)
            config["extra"] = dict(config.get("extra") or {})
            if novelty and config is result.get("reflection_model_config"):
                route = {
                    **route,
                    EMBEDDING_ROUTE_KEY: self.register(
                        model=SHINKA_EMBEDDING_MODEL,
                        api_key=key,
                        role=role,
                        policy=policy,
                        embeddings=True,
                        upstream=upstream,
                    ),
                }
            config["extra"][ROUTE_KEY] = route
            if batched:
                # A batch can outlast any per-call timeout; a guest that gave up
                # would retry as a second paid request while the first still runs.
                config["extra"]["timeout"] = VERCEL_SANDBOX_LIFETIME_CEILING_SECONDS
            config.pop("base_url", None)
        return result

    @staticmethod
    def _route_candidates(
        config: Mapping[str, Any], model: str, routes: ByokRoutes, *, managed_key: str
    ) -> list[RouteCandidate]:
        """Turn the bridge's candidate list into the route's candidates, in order.

        Args:
            config: The BYOK model config the list came with.
            model: The config's model slug.
            routes: The bridge's list: key entries and one managed entry.
            managed_key: Skynet's managed credential; empty leaves the managed
                entry out.

        Returns:
            The usable candidates. A key whose endpoint the gateway cannot
            serve is left out.
        """
        extra = config.get("extra") or {}
        model_extra = {"model": extra["model"]} if extra.get("model") else {}
        candidates = []
        for entry in routes:
            if not isinstance(entry, Mapping):
                continue
            if entry.get("managed"):
                if managed_key and entry.get("model"):
                    candidates.append(
                        RouteCandidate(str(entry["model"]), managed_key, ChargePolicy("managed_model"), OPENROUTER)
                    )
                continue
            if not entry.get("api_key"):
                continue
            try:
                upstream = resolve_upstream({**config, "extra": model_extra, "base_url": entry.get("base_url")})
            except UnpricedOperationError as error:
                logger.warning("Leaving a BYOK key out of the %s route: %s", model, error)
                continue
            candidates.append(RouteCandidate(model, str(entry["api_key"]), ChargePolicy("byok_model"), upstream))
        return candidates

    def close(self) -> None:
        """Finish covered requests before releasing the trusted transport and route tokens."""
        for route in self._routes.values():
            route.stop_batch()
        try:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=2)
            if self._sandbox is not None:
                self._sandbox.close()
        finally:
            self._client.close()
            for client in self._provider_clients:
                client.close()
            self._provider_clients.clear()
            self._routes.clear()
            self._capabilities.clear()
            self._tools = None
            for broker in self._connectors.values():
                # A local stdio server is a process this run started; it stops with the run.
                if isinstance(broker, local_mcp.LocalStdioBroker | local_mcp.LocalHttpBroker):
                    broker.close()
            self._connectors.clear()
            self._connector_tokens.clear()
            self._evaluator = None
            self._packages = None
