"""Proxy one selected MCP roster without giving authored code network credentials."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import socket
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from .budgets import BudgetError
from .credential_safety import credential_fragments, redact_secret_value, safe_server_words
from .model_dispatch import ModelHTTPResult
from .runtime import UsagePendingError
from .signals import BudgetReached

# Addresses that hand out a machine's cloud credentials: AWS, Google Cloud and Azure (also over
# IPv6), the AWS container endpoint, and Alibaba Cloud.
_METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(address)
    for address in ("169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254", "fd20:ce::254")
)
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")
ALLOWED_METHODS = frozenset({"initialize", "notifications/initialized", "tools/list", "tools/call"})
# The model gateway caps each guest request with it, and the hosted proxy
# (SKY-1233) caps each body with it, so both entry points accept the same bodies.
MAX_REQUEST_BYTES = 32 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 30.0
# Without a deadline (a run's tool call), the SDK still needs a finite wait for
# each answer: an SSE stream that ends or stalls with no result sends the session
# nothing, so it would wait forever. The SDK wraps the whole wait for one answer
# in ``anyio.fail_after`` and progress does not reset it, so a run tool call
# fails after 120 s in total, progress or not. 120 s is on purpose: it is
# ``MCP_CALL_TIMEOUT_SECONDS``, the generalist agent's MCP call limit.
RESPONSE_TIMEOUT_SECONDS = 120.0
# The session DELETE runs after the deadline, so it gets its own short cap.
_END_SESSION_SECONDS = 2.0
# Where a failure of the hosted proxy comes from. The proxy puts it in each error's data, and only a
# broker to the proxy reads it, so the Mac never has to guess from a status code or a text.
ORIGIN_KEY = "skynet_origin"
NOT_SENT = "not_sent"
NO_ANSWER = "no_answer"
SERVER_ANSWERED = "server"


class EndpointResolutionError(ValueError):
    """Identify temporary endpoint DNS resolution failures."""


class McpEndpointAuthError(ValueError):
    """Report that the MCP endpoint refused the stored credential with a 401 or a 403."""

    def __init__(self, insufficient_scope: bool) -> None:
        """Keep whether the endpoint asks for a wider grant, with a token-free message.

        Args:
            insufficient_scope: True for a 403 that does not name
                ``invalid_token``, or for any ``insufficient_scope`` challenge,
                to a request with a bearer, so the user must grant more scopes;
                False when the token is no longer valid or none was sent.
        """
        super().__init__("The MCP endpoint refused the stored credential.")
        self.insufficient_scope = insufficient_scope


class McpNoAnswerError(ValueError):
    """The endpoint gave no readable answer, so a tool call that left may have run."""

    # False when the failure came before the request itself left, such as in the session's start.
    sent = True

    def __init__(self, message: str = "The selected MCP endpoint could not complete the tool request.") -> None:
        """Set the message, which by default holds no detail of the endpoint.

        Args:
            message: The message.
        """
        super().__init__(message)


class McpServerError(McpNoAnswerError):
    """The server answered with a JSON-RPC error; a tool call may still have run before it."""

    def __init__(self, words: str) -> None:
        """Keep the server's own words.

        Args:
            words: The error message, already safe to show.
        """
        super().__init__(f"The MCP server answered with an error. The last line is the server's own words:\n{words}")
        self.words = words


class McpUnknownOriginError(McpNoAnswerError):
    """The hosted proxy answered with an error that does not say where it comes from, as an older one does."""

    def __init__(self, words: str) -> None:
        """Keep the error's text.

        Args:
            words: The error message, already safe to show.
        """
        super().__init__(f"The request failed. The last line is the error text:\n{words}")
        self.words = words


class McpNotSentError(ValueError):
    """The hosted proxy failed before it sent the request, so nothing ran."""

    def __init__(self, words: str) -> None:
        """Keep the proxy's reason.

        Args:
            words: The proxy's own message.
        """
        super().__init__(f"Skynet did not send the request to the MCP server: {words}")
        self.words = words


class McpToolRefusalError(ValueError):
    """Report a JSON-RPC error whose data names why the endpoint refused the request.

    The hosted MCP proxy answers this way when a connection needs a new
    sign-in or a tool needs an approval, so the caller can tell the user.
    """

    # As in ``McpNoAnswerError``.
    sent = True

    def __init__(self, reason: str, data: Mapping[str, Any], words: str = "") -> None:
        """Keep the reason and the error data, with a token-free message.

        Args:
            reason: The refusal reason, such as ``reauthentication_required``.
            data: The JSON-RPC error data.
            words: The error message, already safe to show.
        """
        super().__init__(f"The MCP endpoint refused the request: {reason}.")
        self.reason = reason
        self.data = dict(data)
        self.words = words


class McpToolBlockedError(ValueError):
    """Block one tool call for a reason the agent reads, when no user was asked.

    A tool approval gate raises it; the broker answers the call with the
    message as a tool error and never calls the endpoint.
    """


def server_words(error: McpError, fragments: tuple[str, ...]) -> str:
    """Read what the server itself said in a JSON-RPC error.

    Args:
        error: The error that the MCP SDK raised.
        fragments: The credentials to remove.

    Returns:
        The safe words, or an empty string when the server gave no error of its own.
    """
    code, message = error.error.code, error.error.message
    # The SDK raises the same type for its own read timeout, a 404 answer and a closed stream.
    if code == httpx.codes.REQUEST_TIMEOUT or (code, message) in {
        (32600, "Session terminated"),
        (types.CONNECTION_CLOSED, "Connection closed"),
    }:
        return ""
    return safe_server_words(message, fragments)


def _origin_mark(body: Any) -> tuple[str, str] | None:
    """Read the origin that the hosted proxy put in an error answer.

    Args:
        body: A JSON-RPC error answer, or the app's coded error body.

    Returns:
        The origin and the error's text, or ``None`` when the answer has no mark.
    """
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    data, words = (
        (error.get("data"), error.get("message"))
        if isinstance(error, dict)
        else (body.get("params"), body.get("detail"))
    )
    origin = data.get(ORIGIN_KEY) if isinstance(data, dict) else None
    return (origin, words) if isinstance(origin, str) and isinstance(words, str) else None


async def call_tool_once(session: ClientSession, params: Mapping[str, Any]) -> types.CallToolResult:
    """Send one ``tools/call`` and nothing after it.

    ``ClientSession.call_tool`` lists the tools after the call to check the
    result's schema. When that request fails, for example with a 401, the result
    of a call that ran is lost and the failure looks like a refused call.

    Args:
        session: The initialized session.
        params: The call params.

    Returns:
        The tool's result.
    """
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(name=str(params["name"]), arguments=dict(params.get("arguments") or {}))
    )
    return await session.send_request(types.ClientRequest(request), types.CallToolResult)


def _rpc_method(request: httpx.Request) -> str:
    """Read the MCP method of one HTTP request of a session.

    Args:
        request: The request.

    Returns:
        The JSON-RPC method, or an empty string for a request without one, such as the event stream.
    """
    try:
        body = json.loads(request.content)
    except (ValueError, httpx.RequestNotRead):
        return ""
    return str(body.get("method") or "") if isinstance(body, dict) else ""


def address_forms(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return an address and each IPv4 address that a gateway or the system can read from it.

    Python calls the NAT64, 6to4 and IPv4-compatible forms public, whatever
    IPv4 address they hold.

    Args:
        address: A resolved address.

    Returns:
        The address without its scope, then its embedded IPv4 addresses.
    """
    if isinstance(address, ipaddress.IPv4Address):
        return [address]
    packed = address.packed
    plain = ipaddress.IPv6Address(packed)
    embedded = [plain.ipv4_mapped, plain.sixtofour]
    if plain in _NAT64 or plain in _IPV4_COMPATIBLE:
        embedded.append(ipaddress.IPv4Address(packed[12:]))
    elif plain in _NAT64_LOCAL:
        # The operator selects the prefix length here, and RFC 6052 moves the IPv4 address with
        # it. In the /48, /56 and /64 layouts the address skips the ninth octet.
        joined = packed[:8] + packed[9:]
        embedded += [ipaddress.IPv4Address(part) for part in (packed[12:], joined[6:10], joined[7:11], joined[8:12])]
    return [plain, *(part for part in embedded if part is not None)]


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether an address and each IPv4 address in it are public.

    Args:
        address: A resolved address.

    Returns:
        False when a connection to the address can reach a private network.
    """
    # Python calls most multicast addresses global, but they reach hosts on the local network.
    return all(form.is_global and not form.is_multicast for form in address_forms(address))


def is_metadata_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether an address is a cloud metadata service, also as an IPv4 address inside IPv6.

    A caller that permits private addresses has no other check that stops the embedded forms.

    Args:
        address: A resolved address.

    Returns:
        True when a connection to the address reaches a metadata service.
    """
    return not _METADATA_ADDRESSES.isdisjoint(address_forms(address))


def _pinned_address(url: str, allow_private: bool, *, label: str = "MCP endpoint") -> str:
    """Apply endpoint-discovery policy once and pin its permitted destination address.

    Args:
        url: User-selected MCP endpoint retained by the trusted parent.
        allow_private: Existing deployment opt-in for private endpoint discovery.
        label: Endpoint category used in safe validation messages.

    Returns:
        A verified IP literal used for every connection to this endpoint.

    Raises:
        EndpointResolutionError: When DNS cannot resolve the hostname.
        ValueError: When the endpoint or resolved address is unsafe.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(f"The {label} must be an HTTP or HTTPS URL without embedded credentials.")
    if parsed.fragment:
        raise ValueError(f"The {label} cannot contain a URL fragment.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError) as error:
        raise EndpointResolutionError(f"The {label} hostname could not be resolved.") from error
    if not infos:
        raise EndpointResolutionError(f"The {label} hostname has no resolved addresses.")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if is_metadata_address(address):
            raise ValueError(f"The {label} resolves to a blocked metadata-service address.")
        if not allow_private and not is_public_address(address):
            raise ValueError(f"This deployment does not permit a private {label}.")
    return str(infos[0][4][0])


class _PinnedTransport(httpx.AsyncBaseTransport, httpx.BaseTransport):
    """Keep DNS resolution and redirects from expanding the selected MCP destination."""

    def __init__(self, url: str, address: str) -> None:
        """Bind the verified origin and a transport with no connection retries."""
        self.origin = httpx.URL(url)
        self.address = address
        self.transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        self.sync_transport: httpx.HTTPTransport | None = None

    def _pin_request(self, request: httpx.Request) -> httpx.Request:
        """Retain the original authority while selecting the verified address.

        Args:
            request: Request addressed to the registered origin.

        Returns:
            A request addressed to the pinned IP with the original Host and SNI.

        Raises:
            ValueError: When the request targets a different origin.
        """
        if (request.url.scheme, request.url.host, request.url.port) != (
            self.origin.scheme,
            self.origin.host,
            self.origin.port,
        ):
            raise ValueError("The MCP connection attempted to leave its registered origin.")
        return httpx.Request(
            request.method,
            request.url.copy_with(host=self.address),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": self.origin.host},
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Dial only the pinned address while verifying TLS against its original hostname."""
        return await self.transport.handle_async_request(self._pin_request(request))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Use the same origin and TLS pin for synchronous model requests.

        Args:
            request: Request addressed to the registered origin.

        Returns:
            The upstream response.

        Raises:
            ValueError: When the request targets a different origin.
        """
        if self.sync_transport is None:
            self.sync_transport = httpx.HTTPTransport(retries=0, trust_env=False)
        return self.sync_transport.handle_request(self._pin_request(request))

    def close(self) -> None:
        """Release synchronous connections to the pinned endpoint."""
        if self.sync_transport is not None:
            self.sync_transport.close()

    async def aclose(self) -> None:
        """Release the selected endpoint's connection resources."""
        await self.transport.aclose()
        self.close()


class ToolCall:
    """Run one metered tool request and record whether it reached the provider."""

    def __init__(self, run: Callable[[ToolCall], dict[str, Any]]) -> None:
        """Bind the physical request that receives this call's progress record.

        Args:
            run: The broker request; it sets ``sent`` when bytes of the remote tool call can have left.
        """
        self.run = run
        self.sent = False

    def __call__(self) -> dict[str, Any]:
        """Run the request once.

        Returns:
            The provider's tool result.
        """
        return self.run(self)


class McpToolsBroker:
    """Expose only one parent-authorized MCP roster through a scoped guest capability."""

    def __init__(
        self,
        url: str,
        *,
        check_admission: Callable[[], None],
        auth_header: str | None = None,
        tool_filter: list[str] | None = None,
        allow_private: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None = None,
        headers: Mapping[str, str] | None = None,
        meter: Callable[[str, Mapping[str, Any], ToolCall], dict[str, Any]] | None = None,
        token_source: Callable[[], str] | None = None,
        deadline_seconds: float | None = None,
        hosted_proxy: bool = False,
    ) -> None:
        """Retain endpoint credentials and resolve a permitted destination outside the guest.

        Args:
            url: Fixed MCP endpoint selected by the authenticated owner.
            check_admission: Parent generation and cancellation guard before physical work.
            auth_header: Optional endpoint credential never passed to authored code.
            tool_filter: Selected tool names, or None for the endpoint's exposed roster.
            allow_private: Deployment's existing private-discovery policy.
            timeout_seconds: Per-request timeout without tool-call retries.
            authorize_tool: Optional blocking approval gate for a live chat call.
            headers: Optional parent-held credential headers, such as a provider API key header.
            meter: Optional hook that pays for one tool call; it gets the tool name, the
                arguments and the physical call, and returns the call's result. The call's
                ``sent`` flag tells the hook whether the provider could have run the tool.
            token_source: Optional parent-side source of a current OAuth access token. The
                broker asks it before each request, so a refreshed token takes effect at
                once, and adds it as a bearer header that the guest never sees.
            deadline_seconds: Optional total deadline for one ``dispatch``, over
                all its upstream sessions (a ``tools/call`` can first list the
                roster), and the wait for each MCP answer. ``None`` keeps no
                dispatch deadline, but each answer then waits at most
                ``RESPONSE_TIMEOUT_SECONDS`` (120 s) in total, so a run tool
                call fails after 120 s even when it streams progress.
            hosted_proxy: The endpoint is Skynet's own hosted proxy, so the origin marks
                in its errors count. Any other server could forge them.
        """
        self.url = url
        self.hosted_proxy = hosted_proxy
        self.address = _pinned_address(url, allow_private)
        merged = {**({"Authorization": auth_header} if auth_header else {}), **dict(headers or {})}
        self.headers = merged or None
        fragments = set(credential_fragments(auth_header, endpoint=url))
        for value in (headers or {}).values():
            fragments.update(credential_fragments(value))
        self._redactions = tuple(sorted(fragments, key=len, reverse=True))
        self.meter = meter
        self.token_source = token_source
        self.tool_filter = tuple(tool_filter) if tool_filter else None
        self.check_admission = check_admission
        self.timeout_seconds = timeout_seconds
        self.deadline_seconds = deadline_seconds
        self.authorize_tool = authorize_tool
        self._tool_names: set[str] | None = None
        self._roster_lock = threading.Lock()

    def _client_factory(
        self,
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        """Create the MCP SDK transport with fixed-origin routing and redirects disabled."""
        return httpx.AsyncClient(
            headers=headers,
            timeout=timeout or self.timeout_seconds,
            auth=auth,
            follow_redirects=False,
            trust_env=False,
            transport=_PinnedTransport(self.url, self.address),
        )

    def _credentials(self) -> tuple[dict[str, str] | None, tuple[str, ...]]:
        """Return the headers and redactions for one request, with a current OAuth token.

        Returns:
            The request headers and the secret fragments to redact from its result.
        """
        if self.token_source is None:
            return self.headers, self._redactions
        token = self.token_source()
        # An empty token is a connection that needs no sign-in: send no bearer at all.
        if not token:
            return self.headers, self._redactions
        headers = {**(self.headers or {}), "Authorization": f"Bearer {token}"}
        fragments = set(self._redactions) | set(credential_fragments(token))
        return headers, tuple(sorted(fragments, key=len, reverse=True))

    async def _request(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None = None,
        credentials: tuple[dict[str, str] | None, tuple[str, ...]] | None = None,
        expires: float | None = None,
        refusals: list[httpx.Response] | None = None,
        posted: set[str] | None = None,
        marks: list[tuple[str, tuple[str, str]]] | None = None,
    ) -> dict[str, Any]:
        """Execute an original MCP operation over the same fresh-session semantics as ReAct.

        Args:
            method: Selected remote MCP operation.
            params: Original call arguments with its already authorized tool name.
            call: Optional metered call whose ``sent`` flag marks the remote tool request.
            credentials: Request headers and redactions; defaults to the fixed ones.
            expires: The ``time.monotonic()`` end of the dispatch's total deadline, or ``None``.
            refusals: A list that collects every 401 or 403 answer to a POST request of the session.
            posted: A set that collects the MCP method of every request that can have left.
            marks: A list that collects the MCP method and the origin mark of every
                other HTTP error of a POST request, which the SDK raises without its body.

        Returns:
            The redacted protocol result.

        Raises:
            TimeoutError: When the session passes the dispatch's total deadline.
        """
        headers, redactions = credentials or (self.headers, self._redactions)
        self.check_admission()
        client = self._client_factory(
            headers=headers, timeout=httpx.Timeout(self.timeout_seconds, read=self.timeout_seconds)
        )
        if refusals is not None:

            async def record(response: httpx.Response) -> None:
                """Keep a POST request's 401 or 403 answer, or the origin mark of its other HTTP error.

                Args:
                    response: One answer of the session.
                """
                # The event stream is optional and has its own answer, so it never explains why a request failed.
                if response.request.method != "POST":
                    return
                if response.status_code in (401, 403):
                    refusals.append(response)
                elif marks is not None and response.is_error:
                    with contextlib.suppress(ValueError):
                        mark = _origin_mark(json.loads(await response.aread()))
                        if mark is not None:
                            marks.append((_rpc_method(response.request), mark))

            # The SDK logs and drops a refused notification POST, such as a
            # 401 to ``notifications/initialized`` after an anonymous
            # ``initialize``; only the broken stream reaches the caller.
            client.event_hooks["response"].append(record)
        if posted is not None:

            async def leave(request: httpx.Request) -> None:
                """Keep the method of a request that is about to leave, but not while its connection opens.

                Args:
                    request: One request of the session.
                """
                rpc = _rpc_method(request)

                def mark(left: bool) -> None:
                    """Record if bytes of the request can have left.

                    Args:
                        left: Whether they can.
                    """
                    (posted.add if left else posted.discard)(rpc)
                    if call is not None and rpc == method:
                        call.sent = left

                async def trace(event: str, _info: Mapping[str, Any]) -> None:
                    """Follow the request's transport.

                    Args:
                        event: The httpcore event; ``connection.`` events are the TCP and TLS
                            connection, and the later ones are the request itself.
                        _info: The event's details.
                    """
                    mark(not event.startswith("connection."))

                # A reused connection has no ``connection.`` event, so the request counts as sent from here.
                mark(True)
                request.extensions["trace"] = trace

            client.event_hooks["request"].append(leave)
        # The httpx timeout is per read, so a server that drips bytes could hold
        # the caller's thread without end; the optional total deadline stops it
        # (SKY-1233). With a deadline, the SDK's own close-time DELETE would run
        # outside it, so the broker sends it itself, under its own short cap,
        # and only after a success.
        deadline = None if expires is None else max(expires - time.monotonic(), 0.0)
        read_timeout = timedelta(seconds=deadline if deadline is not None else RESPONSE_TIMEOUT_SECONDS)
        async with client:
            async with (
                asyncio.timeout(deadline),
                streamable_http_client(self.url, http_client=client, terminate_on_close=deadline is None) as (
                    read,
                    write,
                    sid,
                ),
                ClientSession(read, write, read_timeout_seconds=read_timeout) as session,
            ):
                initialized = await session.initialize()
                self.check_admission()
                if method == "tools/list":
                    result = await session.list_tools()
                else:
                    result = await call_tool_once(session, params)
                session_id = sid() if deadline is not None else None
            await self._end_session(client, session_id, str(initialized.protocolVersion))
        return redact_secret_value(
            result.model_dump(mode="json", by_alias=True, exclude_none=True),
            redactions,
        )

    async def _end_session(self, client: httpx.AsyncClient, session_id: str | None, version: str) -> None:
        """Ask the server to end its session, as the SDK does on close, and give up after a short cap.

        Args:
            client: The open pinned client, with the request's credential headers.
            session_id: The server's ``mcp-session-id``, or ``None`` when it set none.
            version: The negotiated MCP protocol version.
        """
        if session_id is None:
            return
        headers = {"mcp-session-id": session_id, "mcp-protocol-version": version}
        # Ending the session is a courtesy: a failure or a slow answer must not fail the call.
        with contextlib.suppress(Exception):
            async with asyncio.timeout(_END_SESSION_SECONDS):
                await client.delete(self.url, headers=headers)

    def _list(self, expires: float | None = None) -> dict[str, Any]:
        """Record exactly the exposed roster and enforce the owner's optional name filter.

        Args:
            expires: The ``time.monotonic()`` end of the dispatch's total deadline, or ``None``.

        Returns:
            The roster as the ``tools/list`` result.
        """
        with self._roster_lock:
            result = self._run_request("tools/list", {}, expires=expires)
            available = {tool["name"]: tool for tool in result["tools"]}
            if self.tool_filter is not None:
                missing = set(self.tool_filter).difference(available)
                if missing:
                    raise ValueError("The selected MCP roster contains unavailable tool names.")
                result["tools"] = [available[name] for name in self.tool_filter]
            self._tool_names = {tool["name"] for tool in result["tools"]}
            result.pop("nextCursor", None)
            return result

    def _run_request(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None = None,
        expires: float | None = None,
    ) -> dict[str, Any]:
        """Preserve typed admission stops through the MCP SDK's task-group cleanup.

        Args:
            method: Selected remote MCP operation.
            params: Original call arguments with its already authorized tool name.
            call: Optional metered call whose ``sent`` flag marks the remote tool request.
            expires: The ``time.monotonic()`` end of the dispatch's total deadline, or ``None``.

        Returns:
            The actual protocol result from the selected endpoint.

        Raises:
            McpEndpointAuthError: When the endpoint answers 401 or 403, so the
                caller can ask the user to sign in again.
            McpToolRefusalError: When a JSON-RPC error names its reason.
            McpServerError: When the server answers with any other JSON-RPC error.
            McpNotSentError: When the hosted proxy failed before it sent the request.
            McpUnknownOriginError: When an error of the hosted proxy names no origin.
        """
        posted: set[str] = set()
        try:
            return self._run_session(method, params, call, expires, posted)
        except (McpNoAnswerError, McpToolRefusalError) as error:
            error.sent = method in posted
            raise

    def _run_session(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None,
        expires: float | None,
        posted: set[str],
    ) -> dict[str, Any]:
        """Run one session for :meth:`_run_request` and turn its failure into one typed error.

        Args:
            method: Selected remote MCP operation.
            params: Original call arguments with its already authorized tool name.
            call: Optional metered call whose ``sent`` flag marks the remote tool request.
            expires: The ``time.monotonic()`` end of the dispatch's total deadline, or ``None``.
            posted: A set that collects the MCP method of every request that can have left.

        Returns:
            The actual protocol result from the selected endpoint.
        """
        # The token lookup runs before the event loop so a refresh or reauth
        # error keeps its own safe message instead of the generic one below.
        credentials = self._credentials()
        refusals: list[httpx.Response] = []
        marks: list[tuple[str, tuple[str, str]]] | None = [] if self.hosted_proxy else None
        try:
            return asyncio.run(self._request(method, params, call, credentials, expires, refusals, posted, marks))
        except TimeoutError as error:
            raise McpNoAnswerError from error
        except BaseExceptionGroup as error:
            pending: list[BaseException] = [error]
            leaves = []
            while pending:
                current = pending.pop()
                if isinstance(current, BaseExceptionGroup):
                    pending.extend(current.exceptions)
                else:
                    leaves.append(current)
            if all(isinstance(item, BudgetReached | BudgetError | UsagePendingError) for item in leaves):
                raise leaves[0] from error
            answers = [item for item in leaves if isinstance(item, McpError)]
            for item in answers:
                data = item.error.data
                if isinstance(data, dict) and isinstance(data.get("reason"), str):
                    reason = safe_server_words(data["reason"], credentials[1])
                    raise McpToolRefusalError(reason, data, server_words(item, credentials[1])) from error
            failed = [item.response for item in leaves if isinstance(item, httpx.HTTPStatusError)]
            # Once the tool call left, only a refusal of the call itself proves that it did not run. The
            # session's other requests, such as its event stream, can get a 401 while the tool runs.
            left = "tools/call" in posted
            # A recorded refusal explains the failure only when no request failed with its own HTTP error.
            refusal = next(
                (
                    response
                    for response in failed or refusals
                    if response.status_code in (401, 403)
                    and (not left or _rpc_method(response.request) == "tools/call")
                ),
                None,
            )
            if refusal is not None:
                challenge = refusal.headers.get("www-authenticate", "")
                # A 403 that names ``invalid_token`` refuses the token, as the Settings tools list reads it.
                # A request with no bearer has no grant to widen, so every refusal asks for a sign-in.
                insufficient_scope = "Authorization" in (credentials[0] or {}) and (
                    (refusal.status_code == 403 and "invalid_token" not in challenge)
                    or "insufficient_scope" in challenge
                )
                raise McpEndpointAuthError(insufficient_scope) from error
            if self.hosted_proxy:
                marked = [_origin_mark({"error": item.error.model_dump()}) for item in answers]
                marked += [mark for rpc, mark in marks or [] if not left or rpc == "tools/call"]
                origin, text = next(filter(None, marked), ("", ""))
                text = safe_server_words(text, credentials[1])
                if origin == NOT_SENT:
                    raise McpNotSentError(text) from error
                if origin == SERVER_ANSWERED and text:
                    raise McpServerError(text) from error
                if origin in (SERVER_ANSWERED, NO_ANSWER):
                    raise McpNoAnswerError from error
            words = next(filter(None, (server_words(item, credentials[1]) for item in answers)), "")
            if words:
                raise (McpUnknownOriginError if self.hosted_proxy else McpServerError)(words) from error
            raise McpNoAnswerError from error

    def dispatch(self, body: Mapping[str, Any]) -> ModelHTTPResult:
        """Serve a restricted MCP JSON-RPC request without accepting a guest-selected URL.

        Args:
            body: Original MCP SDK request through the scoped mailbox token.

        Returns:
            A standard MCP JSON-RPC response with the actual remote result.
        """
        method, identity = body.get("method"), body.get("id")
        params = body.get("params") or {}
        if body.get("jsonrpc") != "2.0" or not isinstance(params, Mapping):
            raise ValueError("The tool relay requires an MCP JSON-RPC request.")
        if not isinstance(method, str) or method not in ALLOWED_METHODS:
            raise ValueError("The scoped tool relay does not permit this MCP method.")
        self.check_admission()
        # One clock for the whole dispatch: a tools/call that lists the roster
        # first opens two sessions, and the caller's thread bound must hold.
        expires = None if self.deadline_seconds is None else time.monotonic() + self.deadline_seconds
        if method == "notifications/initialized":
            return ModelHTTPResult(202, "application/json", b"")
        if method == "initialize":
            result = {
                "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "app-scoped-tools", "version": "1"},
            }
        elif method == "tools/list":
            result = self._list(expires)
        else:
            if self._tool_names is None:
                try:
                    self._list(expires)
                except (McpNoAnswerError, McpToolRefusalError) as error:
                    # The listing left, but the call did not.
                    error.sent = False
                    raise
            tool_name = str(params.get("name") or "")
            if tool_name not in (self._tool_names or set()):
                raise ValueError("The requested MCP tool is outside the selected roster.")
            if not isinstance(params.get("arguments") or {}, Mapping):
                raise ValueError("MCP tool arguments must be a JSON object.")
            arguments = dict(params.get("arguments") or {})
            call_id = uuid.uuid4().hex[:12]
            declined = "User declined"
            try:
                approved = self.authorize_tool is None or self.authorize_tool(call_id, tool_name, arguments)
            except McpToolBlockedError as error:
                approved, declined = False, str(error)
            if approved:
                if self.meter is None:
                    result = self._run_request(method, params, expires=expires)
                else:
                    result = self.meter(
                        tool_name, arguments, ToolCall(lambda call: self._run_request(method, params, call, expires))
                    )
            else:
                result = {"content": [{"type": "text", "text": declined}], "isError": True}
        return ModelHTTPResult(
            200, "application/json", json.dumps({"jsonrpc": "2.0", "id": identity, "result": result}).encode()
        )
