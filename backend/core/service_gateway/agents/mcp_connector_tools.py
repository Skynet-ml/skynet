"""Give the chat agent the account's MCP connectors as tools, for each turn (SKY-1242).

Each enabled, connected connection adds the tools its server lists, named
``<connection name>__<tool name>``, as Claude Code names a claude.ai
connector's tools ``mcp__claude_ai_<Name>__<tool>``. On hosted a tool calls
the connection's server through an in-process :class:`McpToolsBroker` with the
stored token, the path of the hosted MCP proxy. On the Mac it calls the hosted
proxy ``/v1/mcp/{connection_id}`` with the desktop token, so no provider token
reaches the Mac.

A tool runs without a question only in ``auto`` mode. A ``prompt`` or
``approve`` tool asks in the chat in every trust mode, YOLO included. A
connection that needs a new sign-in gets one ``<name>__authenticate`` tool, as
Claude Code gives a server that needs auth, and a call that fails on its
sign-in answers with the reconnect link.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

import dspy
from mcp import ClientSession
from mcp.types import CallToolResult, Tool

from ...api.errors import DomainError
from ...api.routers.mcp_proxy import reconnect_url
from ...billing.mcp_broker import (
    DEFAULT_TIMEOUT_SECONDS,
    McpEndpointAuthError,
    McpToolRefusalError,
    McpToolsBroker,
)
from ...billing.mcp_oauth_client import (
    DEFAULT_TOOL_APPROVAL,
    STATUS_CONNECTED,
    STATUS_NEEDS_AUTH,
    McpOAuthError,
    access_token,
    connected_server_url,
    list_connections,
)
from ...config import settings
from ...local import hosted_link
from .github_mcp import result_text, tool_from_mcp

logger = logging.getLogger(__name__)

SEPARATOR = "__"
AUTHENTICATE = "authenticate"
_AUTO = "auto"
# Model providers accept only these characters in a tool name, up to 64 of them.
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_NAME = 64
# The hosted proxy's reasons for a connection the user must sign in to again.
_AUTH_REASONS = frozenset({"reauthentication_required", "missing_link", "oauth_upgrade_required"})


@dataclass(frozen=True)
class Connection:
    """One of the account's MCP connections, as the chat sees it: no token, no server URL."""

    id: str
    name: str
    enabled: bool
    status: str
    tool_approvals: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ConnectorToolset:
    """The turn's connector tools and the approval mode of each one."""

    tools: list[dspy.Tool] = field(default_factory=list)
    approvals: dict[str, str] = field(default_factory=dict)

    def needs_approval(self, tool_name: str, trust_mode: str) -> bool:
        """Ask for each tool that is not in ``auto`` mode, in every trust mode.

        Args:
            tool_name: The chat tool name, ``<connection name>__<tool name>``.
            trust_mode: The caller's trust level; the connection's mode wins over it.

        Returns:
            True when the call must wait for the user's approval.
        """
        return self.approvals.get(tool_name, _AUTO) != _AUTO


def tool_name(connection: str, tool: str) -> str:
    """Return the chat name of one connection tool.

    Args:
        connection: The connection name.
        tool: The tool name on the server.

    Returns:
        ``<connection>__<tool>``, with each character a model refuses as ``_``, cut to 64 characters.
    """
    return _UNSAFE.sub("_", f"{connection}{SEPARATOR}{tool}")[:_MAX_NAME]


def _connections(engine: Any, username: str) -> list[Connection]:
    """Read the account's MCP connections: from hosted on the Mac, from the local table on hosted.

    Args:
        engine: The local database engine.
        username: The account.

    Returns:
        The connections; empty when the list cannot be read.
    """
    if settings.local_mode:
        try:
            rows = hosted_link.mcp_connections(engine, username)
        except DomainError as error:
            logger.warning("The chat cannot read the hosted connector list: %s", error.code)
            return []
        return [
            Connection(
                id=str(row.get("id") or ""),
                name=row["name"],
                enabled=row.get("enabled") is not False,
                status=str(row.get("status") or ""),
                tool_approvals=dict(row["tool_approvals"]) if isinstance(row.get("tool_approvals"), dict) else {},
            )
            for row in rows
            if isinstance(row.get("name"), str)
        ]
    try:
        views = list_connections(username)
    except RuntimeError:
        # A process that never bound the connection table has no connections.
        return []
    return [Connection(view.id, view.name, view.enabled, view.status, dict(view.tool_approvals)) for view in views]


def _desktop_token(engine: Any, username: str) -> str:
    """Return the Mac's desktop token for the hosted MCP proxy.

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
        raise McpOAuthError(error.code, error.status_code, **{k: str(v) for k, v in error.params.items()}) from error


def _broker(engine: Any, username: str, connection: Connection) -> McpToolsBroker | None:
    """Open the broker for one connection: the hosted proxy on the Mac, the server itself on hosted.

    Args:
        engine: The local database engine.
        username: The account.
        connection: The connection.

    Returns:
        The broker, or ``None`` when hosted has no usable connection by that name.

    Raises:
        McpOAuthError: ``reauth_required`` when the user must sign in again.
        DomainError: When the build has no hosted API URL.
    """
    if settings.local_mode:
        url = hosted_link.mcp_proxy_url(connection.id)
        token_source: Callable[[], str] = lambda: _desktop_token(engine, username)  # noqa: E731
    else:
        server_url = connected_server_url(username, connection.name)
        if server_url is None:
            return None
        url = server_url
        token_source = lambda: access_token(username, connection.name, server_url)  # noqa: E731
    return McpToolsBroker(
        url,
        check_admission=lambda: None,
        token_source=token_source,
        allow_private=settings.discover_allow_private,
        deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
    )


def _reconnect_link(connection: Connection) -> str:
    """Return the page where the user signs in to the connection again.

    Args:
        connection: The connection.

    Returns:
        The reconnect URL on the web app.
    """
    # Never a server-given URL: a hostile MCP server could plant a phishing sign-in link.
    # The Mac has no web connectors page; the user reconnects on the hosted app.
    return reconnect_url(connection.id, settings.hosted_app_url if settings.local_mode else None)


def _reconnect_message(connection: Connection) -> str:
    """Build the chat's reconnect message for a connection.

    Args:
        connection: The connection.

    Returns:
        English text with the reconnect URL, for the agent to pass on.
    """
    return (
        f"reauthentication_required: sign in to the connector {connection.name} again at "
        f"{_reconnect_link(connection)} then ask again."
    )


def _auth_failure(result: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Find a Codex-style connector auth failure in a tool result.

    Args:
        result: The ``tools/call`` result.

    Returns:
        The ``_meta._codex_apps.connector_auth_failure`` object, or ``None``.
    """
    meta = result.get("_meta")
    apps = meta.get("_codex_apps") if isinstance(meta, Mapping) else None
    failure = apps.get("connector_auth_failure") if isinstance(apps, Mapping) else None
    return failure if isinstance(failure, Mapping) else None


def _call(broker: McpToolsBroker, connection: Connection, name: str, arguments: dict[str, Any]) -> str:
    """Run one tool through the broker and return its text for the agent.

    Args:
        broker: The connection's broker.
        connection: The connection.
        name: The tool name on the server.
        arguments: The tool arguments.

    Returns:
        The tool's text, capped.

    Raises:
        RuntimeError: When the call fails; the message tells the user what to do,
            with the reconnect URL for a sign-in failure.
    """
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    try:
        answer = broker.dispatch(body)
    except McpToolRefusalError as error:
        if error.reason in _AUTH_REASONS:
            raise RuntimeError(_reconnect_message(connection)) from error
        if error.reason == "approval_required":
            # The hosted proxy runs only ``auto`` tools: no approval reaches it from the Mac yet.
            raise RuntimeError(
                f"approval_required: the tool {name} of the connector {connection.name} runs from this Mac only "
                "in auto mode. Set it to run automatically in the connector settings."
            ) from error
        raise RuntimeError(f"The connector {connection.name} refused the call: {error.reason}.") from error
    except McpEndpointAuthError as error:
        if settings.local_mode:
            raise RuntimeError(
                f"The chat could not reach the connector {connection.name} through your Skynet account: the "
                "account refused this Mac's link. Check the account link in Settings."
            ) from error
        raise RuntimeError(_reconnect_message(connection)) from error
    except McpOAuthError as error:
        if error.code == "mcp_connection.reauth_required":
            raise RuntimeError(_reconnect_message(connection)) from error
        raise RuntimeError(error.message) from error
    result = json.loads(answer.body).get("result") or {}
    if _auth_failure(result) is not None:
        raise RuntimeError(_reconnect_message(connection))
    return result_text(CallToolResult.model_validate(result))


def _tool_func(broker: McpToolsBroker, connection: Connection, name: str) -> Callable[..., Any]:
    """Build the function of one connection tool.

    Args:
        broker: The connection's broker.
        connection: The connection.
        name: The tool name on the server.

    Returns:
        An async function that runs the tool in a worker thread, because the broker blocks.
    """

    async def func(**kwargs: Any) -> str:
        """Call the connection's tool.

        Args:
            **kwargs: The tool arguments.

        Returns:
            The tool's text.
        """
        return await asyncio.to_thread(_call, broker, connection, name, kwargs)

    return func


def _authenticate_tool(connection: Connection) -> dspy.Tool:
    """Build the one tool of a connection that needs a new sign-in.

    Args:
        connection: The connection.

    Returns:
        A tool that answers with the reconnect message.
    """

    async def authenticate() -> str:
        """Return the reconnect message; async because the approval wrapper awaits every tool.

        Returns:
            The message with the reconnect URL.
        """
        return _reconnect_message(connection)

    return dspy.Tool(
        func=authenticate,
        name=tool_name(connection.name, AUTHENTICATE),
        desc=(
            f"The connector {connection.name} needs a new sign-in, so its tools are not available. "
            "Call this tool to get the reconnect link for the user."
        ),
        args={},
        arg_types={},
        arg_desc={},
    )


def _connection_tools(engine: Any, username: str, connection: Connection) -> ConnectorToolset:
    """List one connection's tools, or its authenticate tool when it needs a new sign-in.

    Args:
        engine: The local database engine.
        username: The account.
        connection: An enabled connection that is connected or needs a new sign-in.

    Returns:
        The connection's tools and their approval modes; empty when its server cannot list them.
    """
    if connection.status == STATUS_NEEDS_AUTH:
        return ConnectorToolset([_authenticate_tool(connection)])
    try:
        broker = _broker(engine, username, connection)
        if broker is None:
            return ConnectorToolset()
        listing = json.loads(broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).body)
    except McpToolRefusalError as error:
        if error.reason in _AUTH_REASONS:
            return ConnectorToolset([_authenticate_tool(connection)])
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, error.reason)
        return ConnectorToolset()
    except McpOAuthError as error:
        if error.code == "mcp_connection.reauth_required":
            return ConnectorToolset([_authenticate_tool(connection)])
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, error.code)
        return ConnectorToolset()
    except McpEndpointAuthError:
        if settings.local_mode:
            logger.warning("The hosted MCP proxy refused this Mac's link for connector %s.", connection.name)
            return ConnectorToolset()
        return ConnectorToolset([_authenticate_tool(connection)])
    except (ValueError, DomainError) as error:
        # A slow or broken server must not stop the turn; the chat goes on without its tools.
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, type(error).__name__)
        return ConnectorToolset()
    tools: list[dspy.Tool] = []
    approvals: dict[str, str] = {}
    for entry in (listing.get("result") or {}).get("tools") or []:
        spec = Tool.model_validate(entry)
        name = tool_name(connection.name, spec.name)
        if name in approvals:
            continue
        # The broker, not an MCP session, serves each call, so the session argument is never used.
        tool = tool_from_mcp(cast(ClientSession, None), spec)
        tool.name = name
        tool.func = _tool_func(broker, connection, spec.name)
        tools.append(tool)
        approvals[name] = connection.tool_approvals.get(spec.name, DEFAULT_TOOL_APPROVAL)
    return ConnectorToolset(tools, approvals)


async def account_connector_tools(engine: Any, username: str) -> ConnectorToolset:
    """Build the turn's tools from the account's enabled connections, each server listed at the same time.

    Args:
        engine: The local database engine.
        username: The account.

    Returns:
        Every tool of every enabled connection that is connected, plus one
        authenticate tool for each that needs a new sign-in, with the approval modes.
    """
    # A connector failure never breaks the chat turn: Claude Code and Codex skip a failing server too.
    try:
        listed = await asyncio.to_thread(_connections, engine, username)
    except Exception:
        logger.warning("The chat cannot read the account's connectors", exc_info=True)
        return ConnectorToolset()
    connections = [
        connection
        for connection in listed
        if connection.enabled and connection.status in (STATUS_CONNECTED, STATUS_NEEDS_AUTH)
    ]
    parts = await asyncio.gather(
        *(asyncio.to_thread(_connection_tools, engine, username, connection) for connection in connections),
        return_exceptions=True,
    )
    tools: list[dspy.Tool] = []
    approvals: dict[str, str] = {}
    seen: set[str] = set()
    for connection, part in zip(connections, parts, strict=True):
        if isinstance(part, BaseException):
            logger.warning("The chat skips the connector %s", connection.name, exc_info=part)
            continue
        for tool in part.tools:
            name = str(tool.name)
            # Two names can meet after the cut to 64 characters; the first one keeps it.
            if name in seen:
                continue
            seen.add(name)
            tools.append(tool)
            if name in part.approvals:
                approvals[name] = part.approvals[name]
    return ConnectorToolset(tools, approvals)
