"""Give the chat agent the account's MCP connectors as tools, for each turn (SKY-1242).

Each enabled, connected connection adds the tools its server lists, named
``<connection name>__<tool name>``, as Claude Code names a claude.ai
connector's tools ``mcp__claude_ai_<Name>__<tool>``. On hosted a tool calls
the connection's server through an in-process :class:`McpToolsBroker` with the
stored token, the path of the hosted MCP proxy. On the Mac it calls the hosted
proxy ``/v1/mcp/{connection_id}`` with the desktop token, so no provider token
reaches the Mac. The enabled servers of the Mac's own list
(:mod:`core.local.local_mcp`) join them, as in a local run: this process calls
them itself, so the chat can ask for a tool that needs a person. They stop with
the turn. An account connection keeps its name when both lists use it.

A tool runs without a question only when the policy of runs lets it run
unattended: ``auto`` mode, the connection default included, and server
annotations that mark it as safe (SKY-1253). Any other tool asks in the chat
in every trust mode, YOLO included. On the Mac, one click permits one call:
the Mac gets a one-call approval from hosted, bound to the exact arguments,
and sends it with the call (:mod:`core.billing.mcp_call_approvals`). A tool
named ``*`` never runs. A connection that needs a new sign-in gets one
``<name>__authenticate`` tool, as Claude Code gives a server that needs auth,
and a call that fails on its sign-in answers with the reconnect link.

Each connector provider whose credential this process holds (the vault on
hosted, the local ``user_connectors`` table on the Mac) gives the dataset
tools of SKY-1240 in process, named ``<provider>__dataset_browse`` and so on,
plus one ``<provider>_import`` tool that reads the item once and saves the
rows in the user's library, as the chat did before MCP. These tools do not
depend on the state of the provider's MCP connection. They follow the tool
modes of the provider's connections, read again before each call. A tool
with no stored mode takes the connection default; a new link stores ``auto``
for the read-only tools. A provider with no connection at all runs them
unasked. A turned-off connection of the provider gives none. On the Mac, when
the hosted list cannot be read, every in-process tool asks.

On the Mac, a provider that only hosted holds a credential for keeps its tools
through the hosted proxy. Its import reads one page there and refuses a
longer item: each page reads the item again, in an order that a database
source does not fix, so pages could repeat or lose rows.

When the turn has a connector tool other than a sign-in tool, it also gets ``save_as_dataset``
(SKY-1321). It saves rows that the chat took from any MCP tool result in the
user's library, through the same gate as an import.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, cast

import dspy
from mcp import ClientSession
from mcp.types import CallToolResult, Tool

from ...api.errors import DomainError
from ...api.routers.mcp_connections import _NEEDS_AUTH_CODES
from ...api.routers.mcp_proxy import reconnect_url
from ...async_tasks import log_failure
from ...billing.mcp_broker import (
    DEFAULT_TIMEOUT_SECONDS,
    McpEndpointAuthError,
    McpNoAnswerError,
    McpNotSentError,
    McpServerError,
    McpToolRefusalError,
    McpToolsBroker,
    McpUnknownOriginError,
)
from ...billing.mcp_call_approvals import APPROVAL_HEADER, CHAT_HEADER, arguments_hash
from ...billing.mcp_oauth_client import (
    DEFAULT_MODE_KEY,
    KIND_DATASET,
    KIND_REMOTE,
    LEGACY_TOOL_APPROVAL,
    STATUS_CONNECTED,
    STATUS_NEEDS_AUTH,
    McpOAuthError,
    access_token,
    connected_server_url,
    connections_engine,
    list_connections,
    tool_approval_mode,
    unattended_tool_refusal,
)
from ...billing.mcp_server_presets import PRESETS
from ...billing.model_gateway import _approval_mark, _desktop_token
from ...config import settings
from ...connectors.dataset_mcp import (
    BROWSE_TOOL,
    PROVIDERS,
    READ_MAX_ROWS,
    READ_TOOL,
    TOO_LARGE_KEY,
    TOOL_NAMES,
    UNTRUSTED_NOTE,
    DatasetCredentialError,
    DatasetToolsBroker,
    call_tool,
    dataset_provider,
    tool_definitions,
)
from ...connectors.transport import label
from ...local import hosted_link, local_mcp
from ...local.local_mcp import LocalHttpBroker, LocalStdioBroker
from .connector_tools import (
    DATASET_IMPORT_TOOLS,
    IMPORT_SUFFIX,
    SAVE_TOOL,
    import_error,
    import_item,
    linked_providers,
    save_import,
    save_rows,
)
from .github_mcp import result_text, tool_from_mcp

logger = logging.getLogger(__name__)

# The chat name of the tool whose call the user approved on its card, set by the chat's
# approval wrapper for that one call; ``None`` for a call that ran without a card.
approved_tool: ContextVar[str | None] = ContextVar("approved_tool", default=None)

SEPARATOR = "__"
AUTHENTICATE = "authenticate"
_AUTO = "auto"
# A server of this Mac's own list. Only this module uses the kind; no table stores it.
KIND_LOCAL = "local"
# Model providers accept only these characters in a tool name, up to 64 of them.
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_NAME = 64
# The hosted proxy's reasons for a connection the user must sign in to again.
_AUTH_REASONS = frozenset({"reauthentication_required", "missing_link", "oauth_upgrade_required"})
# Hosted's codes for a connection that takes no calls.
_OFF_CODES = frozenset({"mcp_connection.disabled", "mcp_connection.not_found"})
# Each turn lists every server before the model starts, so a slow server must not hold the turn long.
_LIST_SECONDS = 8.0
# The connection read plus every server listing, queue time included; a late part is skipped for the turn.
_LIST_TOTAL_SECONDS = _LIST_SECONDS + 2.0
# Connector work runs on its own small pool, as the hosted MCP proxy does, so a slow
# server cannot starve the shared default thread pool. Each account holds at most
# ``_PER_ACCOUNT`` of its threads, so one account cannot starve the others.
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="chat-connectors")
_PER_ACCOUNT = 4
# An account's slot lives only while its jobs hold it, so the map does not grow.
_SLOTS: weakref.WeakValueDictionary[str, asyncio.Semaphore] = weakref.WeakValueDictionary()


@dataclass(frozen=True)
class Connection:
    """One of the account's MCP connections, as the chat sees it: no token."""

    id: str
    name: str
    enabled: bool
    status: str
    tool_approvals: dict[str, str] = field(default_factory=dict)
    # The Mac's hosted list has no kind or preset: ``_connections`` infers both from the name and server URL.
    kind: str = KIND_REMOTE
    preset: str | None = None
    # Only tells which server of this Mac is the same one; the chat never shows it.
    server_url: str = field(default="", repr=False)
    # The user turned this server of the Mac on for the chat, so the switch of the Mac's list does not count.
    switched_on: bool = False

    @property
    def through_proxy(self) -> bool:
        """Tell whether the hosted proxy runs the calls: on the Mac, for every connection but its own servers."""
        return settings.local_mode and self.kind != KIND_LOCAL


@dataclass(frozen=True)
class ConnectorToolset:
    """The turn's connector tools and the approval mode of each one."""

    tools: list[dspy.Tool] = field(default_factory=list)
    # The turn's listing; a call that finds a newer mode writes it here, so the next call asks.
    approvals: dict[str, str] = field(default_factory=dict)
    # The brokers of this Mac's own servers; each may hold a process that must stop with the turn.
    local_brokers: list[LocalStdioBroker | LocalHttpBroker] = field(default_factory=list)
    # The tools whose names come from our directory, so their token counts are saved for every
    # account (SKY-1456). A name that the user typed must never be here.
    shared_names: set[str] = field(default_factory=set)

    def close(self) -> None:
        """Stop the processes of this Mac's own servers, without a wait: a stop can wait for a slow start."""
        for broker in self.local_brokers:
            _POOL.submit(broker.close)

    def needs_approval(self, tool_name: str, trust_mode: str) -> bool:
        """Ask for each tool that is not in ``auto`` mode, in every trust mode.

        Args:
            tool_name: The chat tool name, ``<connection name>__<tool name>`` or ``<provider>_import``.
            trust_mode: The caller's trust level; the connection's mode wins over it.

        Returns:
            True when the call must wait for the user's approval.
        """
        # An import saves a dataset, so it also asks in Supervised mode, as a safe mutation does (SKY-1151).
        if tool_name in DATASET_IMPORT_TOOLS and trust_mode == "supervised":
            return True
        # The gate runs on the event loop, so it reads only the turn's listing, never the database.
        return self.approvals.get(tool_name, _AUTO) != _AUTO


def _current_mode(username: str, connection_name: str, tool: str) -> str | None:
    """Read a tool's approval mode now, as the hosted proxy does before each call.

    Args:
        username: The account.
        connection_name: The connection name.
        tool: The tool name on the server.

    Returns:
        The mode, or ``None`` when the connection is gone or off.
    """
    try:
        views = list_connections(username)
    except RuntimeError:
        return None
    view = next((view for view in views if view.name == connection_name and view.enabled), None)
    if view is None:
        return None
    return tool_approval_mode(view.tool_approvals, tool)


async def _in_pool(username: str, func: Callable[..., Any], *args: Any) -> Any:
    """Run a blocking connector function on the connector pool, in one of the account's slots.

    Args:
        username: The account.
        func: The function.
        *args: Its arguments.

    Returns:
        The function's result.
    """
    slot = _SLOTS.get(username)
    if slot is None:
        slot = _SLOTS[username] = asyncio.Semaphore(_PER_ACCOUNT)
    await slot.acquire()
    loop = asyncio.get_running_loop()
    job = _POOL.submit(func, *args)
    # The slot frees when the thread ends, not when a caller stops waiting, so a
    # skipped slow server still counts against its account; a queued job that the
    # caller cancels never runs.
    job.add_done_callback(lambda _: loop.is_closed() or loop.call_soon_threadsafe(slot.release))
    return await asyncio.wrap_future(job)


def tool_name(connection: str, tool: str) -> str:
    """Return the chat name of one connection tool.

    Args:
        connection: The connection name.
        tool: The tool name on the server.

    Returns:
        ``<connection>__<tool>``, with each character a model refuses as ``_``, cut to 64 characters.
    """
    return _UNSAFE.sub("_", f"{connection}{SEPARATOR}{tool}")[:_MAX_NAME]


def _connections(engine: Any, username: str) -> list[Connection] | None:
    """Read the account's MCP connections: from hosted on the Mac, from the local table on hosted.

    Args:
        engine: The local database engine.
        username: The account.

    Returns:
        The connections; empty on a Mac that is not linked to a hosted
        account, ``None`` when the linked account's list cannot be read.
    """
    if settings.local_mode:
        try:
            rows = hosted_link.mcp_connections(engine, username)
        except DomainError as error:
            if error.code == "hosted_link.not_linked":
                return []
            logger.warning("The chat cannot read the hosted connector list: %s", error.code)
            return None
        return [
            Connection(
                id=str(row.get("id") or ""),
                name=row["name"],
                enabled=row.get("enabled") is not False,
                status=str(row.get("status") or ""),
                tool_approvals=dict(row["tool_approvals"]) if isinstance(row.get("tool_approvals"), dict) else {},
                kind=_hosted_kind(row),
                preset=_hosted_preset(row),
                server_url=str(row.get("server_url") or ""),
            )
            for row in rows
            if isinstance(row.get("name"), str)
        ]
    try:
        views = list_connections(username)
    except RuntimeError:
        # A process that never bound the connection table has no connections.
        return []
    return [
        Connection(
            view.id,
            view.name,
            view.enabled,
            view.status,
            dict(view.tool_approvals),
            kind=view.kind,
            preset=view.preset,
        )
        for view in views
    ]


def _local_servers(
    account: Sequence[Connection],
    plugins: bool = True,
    cli: tuple[str, Mapping[str, str]] | None = None,
    project: Path | None = None,
    engine_mode: str | None = None,
    switches: Mapping[str, bool] | None = None,
) -> list[Connection]:
    """Read the enabled servers of this Mac's own list.

    Args:
        account: The account's connections, which win over a local server with the same name or,
            once connected, the same URL.
        plugins: False to leave out the servers of the CLIs' plugins.
        cli: The provider and the account variables of the CLI whose own servers stay out.
        project: The chat's folder, whose servers that CLI can load too.
        engine_mode: The local engine's permission mode of the chat, or ``None`` outside that engine.
        switches: The servers that the user turned on or off for this chat, by name.

    Returns:
        The servers; empty on hosted, and when the list cannot be read.
    """
    if not settings.local_mode or not settings.local_state_dir:
        return []
    chosen = switches or {}
    try:
        manager = local_mcp.get_manager()
        return [
            Connection(
                "",
                name,
                True,
                STATUS_CONNECTED,
                manager.tool_approvals(name),
                kind=KIND_LOCAL,
                switched_on=chosen.get(name, False),
            )
            for name in _local_names(manager, account, plugins, cli, project, engine_mode, chosen)
        ]
    except Exception:
        logger.warning("The chat cannot read the MCP servers of this Mac", exc_info=True)
        return []


def _local_names(
    manager: local_mcp.LocalMcpManager,
    account: Sequence[Connection],
    plugins: bool,
    cli: tuple[str, Mapping[str, str]] | None,
    project: Path | None,
    engine_mode: str | None,
    switches: Mapping[str, bool],
) -> list[str]:
    """Name this Mac's own servers that a chat gets.

    Args:
        manager: The Mac's list.
        account: The account's connections.
        plugins: False to leave out the servers of the CLIs' plugins.
        cli: The provider and the account variables of the CLI whose own servers stay out.
        project: The chat's folder.
        engine_mode: The local engine's permission mode of the chat.
        switches: The servers that the user turned on or off, by name.

    Returns:
        The names.
    """
    taken = {connection.name for connection in account}
    urls = [connection.server_url for connection in account if connection.status == STATUS_CONNECTED]
    names = manager.run_server_names(
        plugins=plugins, account_urls=urls, cli=cli, project=project, engine_mode=engine_mode, switches=switches
    )
    return [name for name in names if name not in taken]


def switchable_servers(
    engine: Any, username: str, *, cli: tuple[str, Mapping[str, str]], project: Path | None, engine_mode: str
) -> dict[str, bool]:
    """Return this Mac's own servers that the user can turn on or off for one engine chat.

    A server that the CLI loads itself is not one of them, because Skynet does not start it.

    Args:
        engine: The local database engine.
        username: The account.
        cli: The provider and the account variables of the chat's CLI.
        project: The chat's folder.
        engine_mode: The engine's permission mode of the chat.

    Returns:
        Whether each server is on in the Mac's list, by name.
    """
    manager = local_mcp.get_manager()
    account = _connections(engine, username) or []
    listed = {server.name: server.enabled for server in manager.store.read()}
    names = _local_names(manager, account, False, cli, project, engine_mode, dict.fromkeys(listed, True))
    return {name: listed[name] for name in names if name in listed}


def _hosted_kind(row: Mapping[str, Any]) -> str:
    """Infer the kind of a connection in the hosted list, which does not send it.

    Args:
        row: One item of the hosted connection list.

    Returns:
        ``dataset`` for a connection with an empty server URL: only a dataset
        connection has one, since a remote server needs an HTTPS URL.
    """
    return KIND_DATASET if row.get("server_url") == "" else KIND_REMOTE


def _hosted_preset(row: Mapping[str, Any]) -> str | None:
    """Infer the provider preset of a connection in the hosted list, which does not send it.

    A custom server that the user named after a provider has another server
    URL, so it gets no preset and never saves under that provider's source.

    Args:
        row: One item of the hosted connection list.

    Returns:
        The provider slug for a dataset connection of a provider, or for a
        remote connection at the provider's preset URL; else ``None``.
    """
    name, url = row.get("name"), row.get("server_url")
    if name not in PROVIDERS:
        return None
    if url == "":
        return name
    preset = PRESETS.get(name)
    return name if preset is not None and url == preset.url else None


def _provider(connection: Connection) -> str | None:
    """Return the connector provider whose dataset tools a connection serves.

    Args:
        connection: The connection.

    Returns:
        The provider slug, or ``None``.
    """
    return dataset_provider(connection.kind, connection.preset)


def _proxy_broker(
    engine: Any,
    username: str,
    connection: Connection,
    deadline_seconds: float,
    headers: Mapping[str, str] | None = None,
) -> McpToolsBroker:
    """Open a broker to the hosted proxy for one connection of the account.

    Args:
        engine: The local database engine.
        username: The account.
        connection: The connection.
        deadline_seconds: The total deadline of one dispatch.
        headers: The approval headers of one approved call, or ``None``.

    Returns:
        The broker.

    Raises:
        DomainError: When the build has no hosted API URL.
    """
    return McpToolsBroker(
        hosted_link.mcp_proxy_url(connection.id),
        check_admission=lambda: None,
        token_source=lambda: _desktop_token(engine, username),
        allow_private=settings.discover_allow_private,
        deadline_seconds=deadline_seconds,
        headers=headers,
        hosted_proxy=True,
    )


def _broker(engine: Any, username: str, connection: Connection, deadline_seconds: float) -> McpToolsBroker | None:
    """Open the broker for one connection: the hosted proxy on the Mac, the server itself on hosted.

    On hosted a dataset connection runs its tools in process, and a remote
    connection of a linked dataset provider adds them, as the hosted proxy does.

    Args:
        engine: The local database engine.
        username: The account.
        connection: The connection.
        deadline_seconds: The total deadline of one dispatch.

    Returns:
        The broker, or ``None`` when hosted has no usable connection by that name.
        A remote connection gets no dataset tools here: the in-process tools of
        :func:`_vault_tools` serve a provider whose credential hosted holds.

    Raises:
        McpOAuthError: a code in ``_NEEDS_AUTH_CODES`` when the user must sign in again.
        DomainError: When the build has no hosted API URL.
    """
    if settings.local_mode:
        return _proxy_broker(engine, username, connection, deadline_seconds)
    provider = _provider(connection)
    if connection.kind == KIND_DATASET:
        if provider is None:
            return None
        # A dead connector credential raises DatasetCredentialError, so the chat can give the reconnect link.
        return DatasetToolsBroker(
            connections_engine(),
            username,
            provider,
            check_admission=lambda: None,
            deadline_seconds=deadline_seconds,
            reconnect_errors=True,
        )
    server_url = connected_server_url(username, connection.name)
    if server_url is None:
        return None
    return McpToolsBroker(
        server_url,
        check_admission=lambda: None,
        token_source=lambda: access_token(username, connection.name, server_url),
        allow_private=settings.discover_allow_private,
        deadline_seconds=deadline_seconds,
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
    if connection.kind == KIND_DATASET:
        return _credential_message(connection.name)
    if connection.kind == KIND_LOCAL:
        return (
            f"reauthentication_required: sign in to the connector {connection.name} again on the Connectors page "
            "of this desktop app, then ask again."
        )
    return (
        f"reauthentication_required: sign in to the connector {connection.name} again at "
        f"{_reconnect_link(connection)} then ask again."
    )


def _credential_message(name: str) -> str:
    """Build the chat's reconnect message for a dataset connector whose stored credential died.

    Args:
        name: The connection or provider name.

    Returns:
        English text with the connectors page URL, for the agent to pass on.
    """
    # A dataset connection has no sign-in of its own; only the connectors page renews the credential, as on the proxy.
    page = reconnect_url("", settings.hosted_app_url if settings.local_mode else None)
    return (
        f"reauthentication_required: the stored credential of the connector {name} no longer works. "
        f"Reconnect it at {page} then ask again."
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


def _check_mode(approvals: dict[str, str], gate: str, mode: str, connector: str, tool: str) -> None:
    """Stop a call that ran without a card when its tool now needs one.

    Every cause comes here: the user or the server changed something, or the
    modes cannot be read. The text names no cause, because no caller knows it.

    Args:
        approvals: The turn's approval modes, by chat tool name.
        gate: The chat tool whose approval covers the call.
        mode: The mode that applies now.
        connector: The connector name.
        tool: The tool name on the server.

    Raises:
        RuntimeError: When the call must ask first; the agent calls the tool
            again and the chat then asks.
    """
    if mode == _AUTO or approvals.get(gate, _AUTO) != _AUTO:
        return
    approvals[gate] = mode
    raise RuntimeError(
        f"approval_required: the tool {tool} of the connector {connector} now asks first. "
        "Call it again to ask the user."
    )


def _server_error(connection: Connection, name: str, words: str, sent: bool) -> str:
    """Quote the error a server answered a call with.

    Args:
        connection: The connection.
        name: The tool name on the server.
        words: The server's own words, already safe to show.
        sent: The call itself left, so the server can have failed half-way.

    Returns:
        The error text. The words are one line and come last, so no character in them can end them.
    """
    what = (
        f"answered the tool {name} with an error. The call may have run. Check what changed before you call it again."
        if sent
        else f"failed before Skynet sent it the call of the tool {name}. Nothing ran."
    )
    return f"The connector {connection.name} {what} The last line is the server's own words, not Skynet's:\n{words}"


def _off(connection: Connection) -> str:
    """Tell the agent that a connection takes no calls.

    Args:
        connection: The connection.

    Returns:
        The error text.
    """
    return f"The connector {connection.name} is off or removed. Do not call its tools."


@dataclass(frozen=True)
class _ProxyChat:
    """What a call through the hosted proxy needs to send the user's approval with it."""

    engine: Any
    username: str
    conversation_id: str

    def approved_broker(
        self, broker: McpToolsBroker, connection: Connection, name: str, arguments: dict[str, Any]
    ) -> McpToolsBroker:
        """Get a one-call approval from hosted and open a broker that sends it.

        Args:
            broker: The connection's broker, which knows the tool names.
            connection: The connection.
            name: The tool name on the server.
            arguments: The exact arguments that the user approved.

        Returns:
            A broker for this one call. Its headers count as credentials, so it
            redacts them from the result.

        Raises:
            RuntimeError: When hosted gives no approval; nothing ran.
        """
        try:
            answer = hosted_link.hosted_request(
                self.engine,
                self.username,
                "POST",
                f"/desktop/v1/connectors/{connection.id}/approvals",
                {
                    "conversation_id": self.conversation_id,
                    "tool": name,
                    "arguments_hash": arguments_hash(arguments),
                },
            )
            headers = {APPROVAL_HEADER: str(answer["approval"]), CHAT_HEADER: self.conversation_id}
        # ``ValueError`` is a 2xx answer that is not JSON, such as a proxy's HTML page.
        except (DomainError, KeyError, TypeError, ValueError) as error:
            # An older hosted API without this route also answers 404, so only the code tells.
            if isinstance(error, DomainError) and error.params.get("hosted_code") in _OFF_CODES:
                raise RuntimeError(f"{_off(connection)} Nothing ran.") from error
            raise RuntimeError(
                f"The user approved the tool {name} of the connector {connection.name}, but the Skynet account "
                "did not take the approval. Nothing ran. Try again later."
            ) from error
        approved = _proxy_broker(self.engine, self.username, connection, DEFAULT_TIMEOUT_SECONDS, headers)
        # The turn already listed the tools, so this broker does not list them again.
        approved._tool_names = broker._tool_names
        return approved


def _check_local_mode(connection: Connection, name: str, approvals: dict[str, str]) -> None:
    """Read a Mac server's switch and tool mode again before a call, because the listing is as old as the turn.

    Args:
        connection: The server.
        name: The tool name on the server.
        approvals: The turn's approval modes, by chat tool name.

    Raises:
        RuntimeError: When the server is off or gone, or its tool now asks first.
    """
    manager = local_mcp.get_manager()
    switches = {connection.name: True} if connection.switched_on else {}
    if connection.name not in manager.run_server_names(switches=switches):
        raise RuntimeError(_off(connection))
    mode = tool_approval_mode(manager.tool_approvals(connection.name), name)
    _check_mode(approvals, tool_name(connection.name, name), mode, connection.name, name)


def _call_result(
    broker: McpToolsBroker,
    connection: Connection,
    name: str,
    approvals: dict[str, str],
    username: str,
    arguments: dict[str, Any],
    gate: str | None = None,
    chat: _ProxyChat | None = None,
) -> dict[str, Any]:
    """Run one tool through the broker and return its raw MCP result.

    Args:
        broker: The connection's broker.
        connection: The connection.
        name: The tool name on the server.
        approvals: The turn's approval modes, by chat tool name.
        username: The account.
        arguments: The tool arguments.
        gate: The chat tool whose approval covers this call; by default the tool's own chat name.
        chat: The chat, when the user approved this call on its card and hosted runs it.

    Returns:
        The ``tools/call`` result, uncapped.

    Raises:
        RuntimeError: When the call fails; the message tells the user what to do,
            with the reconnect URL for a sign-in failure.
    """
    chat_name = gate or tool_name(connection.name, name)
    if not settings.local_mode:
        # The listing is as old as the turn, so hosted reads the mode again, as the proxy does.
        mode = _current_mode(username, connection.name, name)
        if mode is None:
            raise RuntimeError(_off(connection))
        _check_mode(approvals, chat_name, mode, connection.name, name)
    if connection.kind == KIND_LOCAL:
        _check_local_mode(connection, name, approvals)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    if chat is not None:
        broker = chat.approved_broker(broker, connection, name, arguments)
    try:
        answer = broker.dispatch(body)
    except McpToolRefusalError as error:
        if error.reason in _AUTH_REASONS:
            raise RuntimeError(_reconnect_message(connection)) from error
        if connection.through_proxy:
            raise RuntimeError(f"The connector {connection.name} refused the call: {error.reason}.") from error
        # Only the hosted proxy refuses before the tool runs; another server can name any reason after it.
        raise RuntimeError(_server_error(connection, name, error.words or error.reason, error.sent)) from error
    except DatasetCredentialError as error:
        raise RuntimeError(_credential_message(connection.name)) from error
    except McpEndpointAuthError as error:
        if connection.through_proxy:
            raise RuntimeError(
                f"The chat could not reach the connector {connection.name} through your Skynet account: the "
                "account refused this computer's link. Check the account link in Settings."
            ) from error
        raise RuntimeError(_reconnect_message(connection)) from error
    except McpOAuthError as error:
        if error.code in _NEEDS_AUTH_CODES:
            raise RuntimeError(_reconnect_message(connection)) from error
        raise RuntimeError(error.message) from error
    except McpServerError as error:
        raise RuntimeError(_server_error(connection, name, error.words, error.sent)) from error
    except McpNotSentError as error:
        raise RuntimeError(
            f"Skynet did not send the call to the connector {connection.name}: {error.words} Nothing ran."
        ) from error
    except McpNoAnswerError as error:
        if not error.sent:
            text = f"The connector {connection.name} failed before Skynet sent it the call of the tool {name}. Nothing ran."
        elif isinstance(error, McpUnknownOriginError):
            text = (
                f"The call of the tool {name} of the connector {connection.name} failed. It is not known if the call "
                f"ran. Check what changed before you call it again. The last line is the error text:\n{error.words}"
            )
        else:
            text = (
                f"The connector {connection.name} gave no readable answer for the tool {name}. The call may have run, "
                "so its result is unknown. Check what changed before you call it again."
            )
        raise RuntimeError(text) from error
    # Only a proxy call trusts the mark: a server that this process calls itself could forge it.
    if connection.through_proxy and (mark := _approval_mark(answer.body)) is not None:
        if chat is not None:
            raise RuntimeError(
                f"approval_required: the Skynet account did not accept the approval for the tool {name} of the "
                f"connector {connection.name}. Nothing ran. Call it again to ask the user."
            )
        # The proxy did not run the call, so it must ask now, whatever mode the turn listed.
        approvals.pop(chat_name, None)
        _check_mode(approvals, chat_name, mark[1] if mark[1] != _AUTO else LEGACY_TOOL_APPROVAL, connection.name, name)
    result = json.loads(answer.body).get("result") or {}
    if _auth_failure(result) is not None:
        raise RuntimeError(_reconnect_message(connection))
    return result


def _call(
    broker: McpToolsBroker,
    connection: Connection,
    name: str,
    approvals: dict[str, str],
    username: str,
    arguments: dict[str, Any],
    chat: _ProxyChat | None = None,
) -> str:
    """Run one tool through the broker and return its text for the agent.

    Args:
        broker: The connection's broker.
        connection: The connection.
        name: The tool name on the server.
        approvals: The turn's approval modes, by chat tool name.
        username: The account.
        arguments: The tool arguments.
        chat: The chat, when the user approved this call and hosted runs it.

    Returns:
        The tool's text, capped.

    Raises:
        RuntimeError: When the call fails, as :func:`_call_result` says.
    """
    return result_text(
        CallToolResult.model_validate(_call_result(broker, connection, name, approvals, username, arguments, chat=chat))
    )


def _read_payload(result: Mapping[str, Any]) -> Any:
    """Parse the JSON text of a ``dataset_read`` result.

    Args:
        result: The ``tools/call`` result.

    Returns:
        The parsed payload, or ``None`` when the result holds no JSON text.
    """
    for item in result.get("content") or []:
        if isinstance(item, Mapping) and item.get("type") == "text" and isinstance(item.get("text"), str):
            try:
                return json.loads(item["text"])
            except ValueError:
                return None
    return None


def _proxy_import(
    engine: Any,
    broker: McpToolsBroker,
    connection: Connection,
    provider: str,
    approvals: dict[str, str],
    username: str,
    ref: str,
    name: str,
    chat: _ProxyChat | None = None,
) -> dict[str, Any]:
    """Import an item of one ``dataset_read`` page through the hosted proxy, and refuse a longer one.

    The Mac reaches this path only for a provider whose credential only hosted
    holds. Each page of ``dataset_read`` reads the item again, and a database
    source sets no row order, so a paged import could repeat or lose rows. One
    call is the whole read, so there is no loop to bound.

    Args:
        engine: The chat's database engine, which holds the dataset library.
        broker: The connection's broker.
        connection: The connection.
        provider: The provider slug.
        approvals: The turn's approval modes, by chat tool name.
        username: The account.
        ref: The item ref from ``dataset_browse``.
        name: The dataset name; empty for ``<Provider> · <ref>``.
        chat: The chat, when the user approved this import on its card.

    Returns:
        The queued result with the Data tab request, or a typed error.

    Raises:
        RuntimeError: When the read call fails, as :func:`_call_result` says.
    """
    title = label(provider)
    fault = import_error(provider, "connectors.provider_error", f"{title} sent a read result Skynet cannot use.")
    arguments = {"ref": ref, "offset": 0, "limit": READ_MAX_ROWS}
    result = _call_result(broker, connection, READ_TOOL, approvals, username, arguments, provider + IMPORT_SUFFIX, chat)
    payload = _read_payload(result)
    if not isinstance(payload, dict):
        return fault
    if result.get("isError"):
        return import_error(
            provider,
            str(payload.get("code") or "connectors.provider_error"),
            str(payload.get("message") or ""),
            reconnect=payload.get("reconnect") is True,
        )
    rows, column_schema, total = payload.get("rows"), payload.get("column_schema"), payload.get("num_rows_total")
    if (
        not isinstance(rows, list)
        or not all(isinstance(row, dict) for row in rows)
        or not isinstance(column_schema, dict)
        or type(total) is not int
    ):
        return fault
    if total != len(rows) or payload.get("next_offset") is not None:
        return import_error(
            provider,
            "dataset.import.too_many_rows",
            f"This {title} item has more rows than one read page holds. From this computer the chat imports only "
            f"items of at most {READ_MAX_ROWS} rows through the Skynet account. Ask the user to import it in "
            f"the Data tab, or to link {title} on this computer.",
        )
    if any(TOO_LARGE_KEY in row for row in rows):
        # The read tool sends a placeholder for a row too wide for the model; saving it would lose the row.
        return import_error(
            provider, "dataset.import.row_too_large", "A row of this item is too large to import from the chat."
        )
    return save_import(engine, username, provider, name or f"{title} · {ref}", rows, column_schema)


def _approved(
    chat: _ProxyChat, connection: Connection, chat_name: str, approvals: Mapping[str, str]
) -> _ProxyChat | None:
    """Tell whether the running call must send the user's approval to the hosted proxy.

    Call it on the event loop: the connector pool's threads do not see the turn's context.

    Args:
        chat: The chat.
        connection: The connection.
        chat_name: The chat name of the tool that runs.
        approvals: The turn's approval modes, by chat tool name.

    Returns:
        The chat when the user approved this call and the proxy would refuse it
        without the approval, else ``None``.
    """
    asks = approvals.get(chat_name, _AUTO) != _AUTO
    return chat if connection.through_proxy and asks and approved_tool.get() == chat_name else None


def _tool_func(
    broker: McpToolsBroker,
    connection: Connection,
    name: str,
    approvals: dict[str, str],
    username: str,
    chat: _ProxyChat,
) -> Callable[..., Any]:
    """Build the function of one connection tool.

    Args:
        broker: The connection's broker.
        connection: The connection.
        name: The tool name on the server.
        approvals: The turn's approval modes, by chat tool name.
        username: The account.
        chat: The chat that sends the user's approval.

    Returns:
        An async function that runs the tool on the connector pool, because the broker blocks.
    """

    async def func(**kwargs: Any) -> str:
        """Call the connection's tool.

        Args:
            **kwargs: The tool arguments.

        Returns:
            The tool's text.
        """
        approved = _approved(chat, connection, tool_name(connection.name, name), approvals)
        return await _in_pool(username, _call, broker, connection, name, approvals, username, kwargs, approved)

    return func


def _import_tool(provider: str, browse: str, run: Callable[[str, str], Awaitable[dict[str, Any]]]) -> dspy.Tool:
    """Build ``<provider>_import``, which saves one item as a library dataset.

    Args:
        provider: The provider slug.
        browse: The chat name of the browse tool whose refs it takes.
        run: Reads and saves one item, from ``(ref, name)``.

    Returns:
        The import tool.
    """
    title = label(provider)

    async def import_ref(ref: str, name: str = "") -> dict[str, Any]:
        """Save one item as a dataset in the user's library and open it in the Data tab.

        Args:
            ref: A file ref from the browse tool.
            name: Optional dataset name.

        Returns:
            The queued result with the Data tab request, or a typed error.
        """
        return await run(ref or "", name or "")

    return dspy.Tool(
        import_ref,
        name=provider + IMPORT_SUFFIX,
        desc=(
            f"Save one {title} file as a dataset in the user's library. The chat then opens the dataset in the "
            'Data tab as a preview. It returns {status: "queued", tab, dataset_id, name, provider, row_count, '
            'deduplicated, untrusted}, or {status: "error", code, provider, message, reconnect}. '
            f"{UNTRUSTED_NOTE}"
        ),
        arg_desc={"ref": f"A file ref from {browse}.", "name": "Optional dataset name."},
    )


def _save_tool(engine: Any, username: str) -> dspy.Tool:
    """Build ``save_as_dataset``, which saves rows from any MCP tool result as a library dataset.

    Args:
        engine: The database engine that holds the dataset library.
        username: The account.

    Returns:
        The save tool.
    """

    async def save_as_dataset(rows: list[dict[str, Any]], name: str = "") -> dict[str, Any]:
        """Save rows as a dataset in the user's library and open it in the Data tab.

        Args:
            rows: The rows, one JSON object for each row.
            name: Optional dataset name.

        Returns:
            The queued result with the Data tab request, or a typed error.
        """
        return await _in_pool(username, save_rows, engine, username, name or "", rows)

    return dspy.Tool(
        save_as_dataset,
        name=SAVE_TOOL,
        desc=(
            "Save rows from the result of any connector (MCP) tool as a dataset in the user's library. Use it "
            "when the user asks to keep, save or import data that a connector tool returned. Send the rows as a "
            "list of flat JSON objects, one for each record, with the same keys. The chat then opens the dataset "
            'in the Data tab as a preview. It returns {status: "queued", tab, dataset_id, name, provider, '
            'row_count, deduplicated, untrusted}, or {status: "error", code, provider, message, reconnect}. '
            f"{UNTRUSTED_NOTE}"
        ),
        arg_desc={
            "rows": "The rows to save: a list of JSON objects, one for each record.",
            "name": "Optional dataset name.",
        },
    )


def _proxy_run(
    engine: Any,
    broker: McpToolsBroker,
    connection: Connection,
    provider: str,
    approvals: dict[str, str],
    username: str,
    chat: _ProxyChat,
) -> Callable[[str, str], Awaitable[dict[str, Any]]]:
    """Bind :func:`_proxy_import` to one connection.

    Args:
        engine: The chat's database engine.
        broker: The connection's broker.
        connection: The connection.
        provider: The provider slug.
        approvals: The turn's approval modes, by chat tool name.
        username: The account.
        chat: The chat that sends the user's approval.

    Returns:
        An async function of ``(ref, name)`` that runs the import on the connector pool.
    """

    async def run(ref: str, name: str) -> dict[str, Any]:
        """Import one item through the hosted proxy.

        Args:
            ref: The item ref.
            name: The dataset name.

        Returns:
            The import result.
        """
        approved = _approved(chat, connection, provider + IMPORT_SUFFIX, approvals)
        return await _in_pool(
            username, _proxy_import, engine, broker, connection, provider, approvals, username, ref, name, approved
        )

    return run


def _provider_modes(connections: list[Connection] | None, provider: str) -> dict[str, str] | None:
    """Work out the dataset tool modes of one provider from the account's connections.

    Args:
        connections: Every connection of the account, off ones included, or
            ``None`` when the Mac cannot read the hosted list.
        provider: The provider slug.

    Returns:
        The mode of each dataset tool, or ``None`` when a connection of the
        provider, of any kind, is off. A missing mode is the connection default,
        else ``prompt``, as the settings and the proxy read it; a non-``auto`` mode on any connection
        wins. A provider with no connection runs every tool in ``auto``.
    """
    if connections is None:
        # The modes are unknown, so every tool asks until the list can be read again.
        return dict.fromkeys(TOOL_NAMES, LEGACY_TOOL_APPROVAL)
    own = [connection for connection in connections if _provider(connection) == provider]
    if any(not connection.enabled for connection in own):
        return None
    return {
        tool: next(
            (mode for mode in (tool_approval_mode(c.tool_approvals, tool) for c in own) if mode != _AUTO),
            _AUTO,
        )
        for tool in TOOL_NAMES
    }


def _vault_gate(
    engine: Any, username: str, provider: str, tool: str, gate: str, listed: bool, approvals: dict[str, str]
) -> None:
    """Read the provider's connections again before an in-process call, as the hosted proxy does.

    Args:
        engine: The local database engine.
        username: The account.
        provider: The provider slug.
        tool: The dataset tool whose mode decides.
        gate: The chat tool whose approval covers the call.
        listed: Whether the provider had a connection when the turn listed its tools.
        approvals: The turn's approval modes, by chat tool name.

    Raises:
        RuntimeError: When a connection of the provider is now off or removed,
            or when the tool asks now but the turn ran it unasked.
    """
    connections = _connections(engine, username)
    modes = _provider_modes(connections, provider)
    removed = listed and connections is not None and not any(_provider(c) == provider for c in connections)
    if modes is None or removed:
        raise RuntimeError(f"The connector {provider} is off or removed. Do not call its tools.")
    _check_mode(approvals, gate, modes[tool], provider, tool)


def _vault_call(
    engine: Any,
    username: str,
    provider: str,
    name: str,
    arguments: dict[str, Any],
    listed: bool,
    approvals: dict[str, str],
) -> str:
    """Run one dataset tool in process with this process's stored credential.

    Args:
        engine: The database engine that holds ``user_connectors``.
        username: The account.
        provider: The provider slug.
        name: The dataset tool name.
        arguments: The tool arguments.
        listed: Whether the provider had a connection when the turn listed its tools.
        approvals: The turn's approval modes, by chat tool name.

    Returns:
        The tool's text, capped.

    Raises:
        RuntimeError: When the gate refuses the call, or the tool answers an
            error, with its code and message; a dead credential marks the
            dataset connection ``needs_auth`` and answers the reconnect message.
    """
    _vault_gate(engine, username, provider, name, tool_name(provider, name), listed, approvals)
    try:
        result = call_tool(engine, username, provider, name, arguments, reconnect_errors=True)
    except DatasetCredentialError as error:
        raise RuntimeError(_credential_message(provider)) from error
    return result_text(CallToolResult.model_validate(result))


def _vault_import(
    engine: Any, username: str, provider: str, ref: str, name: str, listed: bool, approvals: dict[str, str]
) -> dict[str, Any]:
    """Read and save one item in process, after the gate of ``dataset_read``.

    Args:
        engine: The database engine that holds ``user_connectors`` and the dataset library.
        username: The account.
        provider: The provider slug.
        ref: The item ref.
        name: The dataset name.
        listed: Whether the provider had a connection when the turn listed its tools.
        approvals: The turn's approval modes, by chat tool name.

    Returns:
        The import result.

    Raises:
        RuntimeError: When the gate refuses the import.
    """
    _vault_gate(engine, username, provider, READ_TOOL, provider + IMPORT_SUFFIX, listed, approvals)
    return import_item(engine, username, provider, ref, name)


def _vault_func(
    engine: Any, username: str, provider: str, name: str, listed: bool, approvals: dict[str, str]
) -> Callable[..., Any]:
    """Build the function of one in-process dataset tool.

    Args:
        engine: The database engine that holds ``user_connectors``.
        username: The account.
        provider: The provider slug.
        name: The dataset tool name.
        listed: Whether the provider had a connection when the turn listed its tools.
        approvals: The turn's approval modes, by chat tool name.

    Returns:
        An async function that runs the tool on the connector pool, because the provider calls block.
    """

    async def func(**kwargs: Any) -> str:
        """Call the dataset tool in process.

        Args:
            **kwargs: The tool arguments.

        Returns:
            The tool's text.
        """
        return await _in_pool(username, _vault_call, engine, username, provider, name, kwargs, listed, approvals)

    return func


def _vault_tools(
    engine: Any,
    username: str,
    provider: str,
    modes: Mapping[str, str],
    listed: bool,
    turn_approvals: dict[str, str],
) -> ConnectorToolset:
    """Build the in-process dataset tools and the import tool of one provider whose credential this process holds.

    They need no MCP connection, so a connection that needs a new sign-in,
    fails its listing or lost its name to another server leaves them working.

    Args:
        engine: The database engine that holds ``user_connectors`` and the dataset library.
        username: The account.
        provider: The provider slug.
        modes: The dataset tool modes from :func:`_provider_modes`.
        listed: Whether the provider has a connection now.
        turn_approvals: The turn's approval modes, which each call's gate updates.

    Returns:
        The tools and their modes. The import follows ``dataset_read``.
    """
    tools: list[dspy.Tool] = []
    approvals: dict[str, str] = {}
    for entry in tool_definitions(provider):
        spec = Tool.model_validate(entry)
        tool = tool_from_mcp(cast(ClientSession, None), spec)
        tool.name = tool_name(provider, spec.name)
        tool.func = _vault_func(engine, username, provider, spec.name, listed, turn_approvals)
        tools.append(tool)
        approvals[tool.name] = modes[spec.name]

    async def run(ref: str, name: str) -> dict[str, Any]:
        """Read and save one item on the connector pool.

        Args:
            ref: The item ref.
            name: The dataset name.

        Returns:
            The import result.
        """
        return await _in_pool(username, _vault_import, engine, username, provider, ref, name, listed, turn_approvals)

    tools.append(_import_tool(provider, tool_name(provider, BROWSE_TOOL), run))
    approvals[provider + IMPORT_SUFFIX] = modes[READ_TOOL]
    return ConnectorToolset(tools, approvals, shared_names={str(tool.name) for tool in tools})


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


def _connection_tools(
    engine: Any,
    username: str,
    connection: Connection,
    turn_approvals: dict[str, str],
    served: frozenset[str],
    local_brokers: list[LocalStdioBroker | LocalHttpBroker],
    conversation_id: str,
) -> ConnectorToolset:
    """List one connection's tools, or its authenticate tool when it needs a new sign-in.

    Args:
        engine: The local database engine.
        username: The account.
        connection: An enabled connection that is connected or needs a new sign-in.
        turn_approvals: The turn's approval modes, which each tool's call updates.
        served: The providers whose dataset tools run in process, so the connection's copies are left out.
        local_brokers: Takes the broker of a server on this Mac.
        conversation_id: The chat.

    Returns:
        The connection's tools and their approval modes; empty when its server cannot list them.
    """
    if connection.status == STATUS_NEEDS_AUTH:
        return ConnectorToolset([_authenticate_tool(connection)])
    try:
        if connection.kind == KIND_LOCAL:
            # The approval wrapper of the chat asks before the call, so the broker needs no gate of its own.
            broker = local_mcp.get_manager().run_broker(
                connection.name,
                check_admission=lambda: None,
                authorize_tool=None,
                switched_on=connection.switched_on,
            )
            # Added before the server starts, so a start that is too slow for the turn still stops with it.
            local_brokers.append(broker)
        else:
            broker = _broker(engine, username, connection, _LIST_SECONDS)
        if broker is None:
            return ConnectorToolset()
        # The broker keeps this listing's roster, so its first call does not list the server again.
        listing = json.loads(broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).body)
        # A server on this Mac keeps the tool timeout that the user set for it.
        if connection.kind != KIND_LOCAL:
            broker.deadline_seconds = DEFAULT_TIMEOUT_SECONDS
    except McpToolRefusalError as error:
        if error.reason in _AUTH_REASONS:
            return ConnectorToolset([_authenticate_tool(connection)])
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, error.reason)
        return ConnectorToolset()
    except McpOAuthError as error:
        if error.code in _NEEDS_AUTH_CODES:
            return ConnectorToolset([_authenticate_tool(connection)])
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, error.code)
        return ConnectorToolset()
    except McpEndpointAuthError:
        if connection.through_proxy:
            logger.warning("The hosted MCP proxy refused this Mac's link for connector %s.", connection.name)
            return ConnectorToolset()
        return ConnectorToolset([_authenticate_tool(connection)])
    except (ValueError, DomainError) as error:
        # A slow or broken server must not stop the turn; the chat goes on without its tools.
        logger.warning("The chat cannot list the tools of connector %s: %s", connection.name, type(error).__name__)
        return ConnectorToolset()
    tools: list[dspy.Tool] = []
    approvals: dict[str, str] = {}
    chat = _ProxyChat(engine, username, conversation_id)
    provider = _provider(connection)
    for entry in (listing.get("result") or {}).get("tools") or []:
        spec = Tool.model_validate(entry)
        name = tool_name(connection.name, spec.name)
        # A tool named ``*`` would read the connection default as its own mode.
        if spec.name == DEFAULT_MODE_KEY or name in approvals or (provider in served and spec.name in TOOL_NAMES):
            continue
        # The broker, not an MCP session, serves each call, so the session argument is never used.
        tool = tool_from_mcp(cast(ClientSession, None), spec)
        # Skynet's own dataset tools only browse and read, and carry no annotations, as the proxy reads them.
        own = (
            provider is not None
            and spec.name in TOOL_NAMES
            and (settings.local_mode or connection.kind == KIND_DATASET)
        )
        annotations = {"readOnlyHint": True} if own else entry.get("annotations")
        policy = unattended_tool_refusal(connection.tool_approvals, connection.name, spec.name, annotations)
        # The runs' policy decides; a person can approve here, so a tool it refuses asks instead.
        mode = _AUTO if policy is None else policy[0] if policy[0] != _AUTO else LEGACY_TOOL_APPROVAL
        tool.name = name
        tool.func = _tool_func(broker, connection, spec.name, turn_approvals, username, chat)
        tools.append(tool)
        approvals[name] = mode
        # Hosted holds every credential that its connections use, so only the Mac imports through a connection.
        if settings.local_mode and provider is not None and spec.name == READ_TOOL:
            imports = provider + IMPORT_SUFFIX
            tools.append(
                _import_tool(
                    provider,
                    tool_name(connection.name, BROWSE_TOOL),
                    _proxy_run(engine, broker, connection, provider, turn_approvals, username, chat),
                )
            )
            # The import runs ``dataset_read``, so that tool's mode decides whether it asks.
            approvals[imports] = mode
    return ConnectorToolset(tools, approvals)


def _account(engine: Any, username: str) -> tuple[list[Connection] | None, frozenset[str]]:
    """Read the account's connections and the providers whose credential this process holds.

    Args:
        engine: The local database engine.
        username: The account.

    Returns:
        The connections, ``None`` when the Mac cannot read the hosted list, and
        the linked providers; no providers when the credential table cannot be read.
    """
    connections = _connections(engine, username)
    try:
        linked = linked_providers(engine, username)
    except Exception:
        logger.warning("The chat cannot read the linked connector providers", exc_info=True)
        linked = frozenset()
    return connections, linked


async def account_connector_tools(
    engine: Any,
    username: str,
    conversation_id: str,
    *,
    plugins: bool = True,
    cli: tuple[str, Mapping[str, str]] | None = None,
    project: Path | None = None,
    engine_mode: str | None = None,
    switches: Mapping[str, bool] | None = None,
) -> ConnectorToolset:
    """Build the turn's tools: the in-process dataset tools, then each enabled connection's tools, listed at once.

    Args:
        engine: The local database engine.
        username: The account.
        conversation_id: The chat, to which hosted binds the approvals of a Mac.
        plugins: False for a turn on the user's CLI, which loads the servers of its plugins itself.
        cli: The provider and the account variables of that CLI, which also loads the servers of its own config.
        project: The chat's folder, whose servers that CLI can load too.
        engine_mode: The local engine's permission mode of the chat, or ``None`` outside that engine.
        switches: This Mac's own servers that the user turned on or off for this chat, by name.

    Returns:
        The dataset and import tools of each provider whose credential this
        process holds, every tool of every enabled connection that is
        connected, and one authenticate tool for each that needs a new sign-in,
        with the approval modes.
    """
    # A connector failure never breaks the chat turn: Claude Code and Codex skip a failing server too.
    loop = asyncio.get_running_loop()
    # The connection read and the server listing share one deadline.
    ends = loop.time() + _LIST_TOTAL_SECONDS
    try:
        # Off the connector pool, so this read never waits behind slow servers.
        listed, linked = await asyncio.wait_for(asyncio.to_thread(_account, engine, username), _LIST_TOTAL_SECONDS)
    except Exception:
        logger.warning("The chat cannot read the account's connectors", exc_info=True)
        return ConnectorToolset()
    approvals: dict[str, str] = {}
    served: dict[str, dict[str, str]] = {}
    for provider in sorted(linked):
        modes = _provider_modes(listed, provider)
        if modes is not None:
            served[provider] = modes
    parts = [
        _vault_tools(
            engine,
            username,
            provider,
            modes,
            any(_provider(connection) == provider for connection in listed or []),
            approvals,
        )
        for provider, modes in served.items()
    ]
    # Read off the event loop: the list is a file.
    own_servers = await asyncio.to_thread(_local_servers, listed or [], plugins, cli, project, engine_mode, switches)
    local_brokers: list[LocalStdioBroker | LocalHttpBroker] = []
    connections = [
        connection
        for connection in [*(listed or []), *own_servers]
        if connection.enabled
        and connection.status in (STATUS_CONNECTED, STATUS_NEEDS_AUTH)
        # The in-process tools serve a linked provider's dataset connection, whatever its state, and an
        # off connection of the provider stops its dataset tools on every path.
        and not (
            connection.kind == KIND_DATASET
            and (_provider(connection) in linked or _provider_modes(listed, str(_provider(connection))) is None)
        )
    ]
    listings = [
        asyncio.ensure_future(
            _in_pool(
                username,
                _connection_tools,
                engine,
                username,
                connection,
                approvals,
                frozenset(served),
                local_brokers,
                conversation_id,
            )
        )
        for connection in connections
    ]
    late: set[asyncio.Task[Any]] = set()
    if listings:
        try:
            _, late = await asyncio.wait(listings, timeout=max(0.0, ends - loop.time()))
        except asyncio.CancelledError:
            # A stop here ends the turn: nobody reads the listings, and the caller never gets the
            # toolset, so nothing else would stop these processes.
            for listing in listings:
                listing.add_done_callback(partial(log_failure, level=logging.WARNING))
                listing.cancel()
            ConnectorToolset(local_brokers=local_brokers).close()
            raise
    for listing in late:
        listing.cancel()
    for connection, listing in zip(connections, listings, strict=True):
        if listing in late:
            logger.warning("The chat skips the connector %s: its listing missed the deadline", connection.name)
            continue
        if (error := listing.exception()) is not None:
            logger.warning("The chat skips the connector %s", connection.name, exc_info=error)
            continue
        part = listing.result()
        if connection.preset in PRESETS and connection.name == connection.preset:
            part.shared_names.update(str(tool.name) for tool in part.tools)
        parts.append(part)
    tools: list[dspy.Tool] = []
    seen: set[str] = set()
    shared: set[str] = set()
    for part in parts:
        for tool in part.tools:
            name = str(tool.name)
            # Two names can meet after the cut to 64 characters; the first one keeps it.
            if name in seen:
                continue
            seen.add(name)
            tools.append(tool)
            if name in part.shared_names:
                shared.add(name)
            if name in part.approvals:
                approvals[name] = part.approvals[name]
    # A turn with only sign-in tools has no tool result to save.
    if any(not str(tool.name).endswith(f"__{AUTHENTICATE}") for tool in tools):
        save = _save_tool(engine, username)
        tools.append(save)
        shared.add(str(save.name))
    return ConnectorToolset(tools, approvals, local_brokers, shared)
