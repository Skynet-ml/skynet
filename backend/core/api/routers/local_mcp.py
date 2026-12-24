"""Manage the Mac app's own MCP servers (SKY-1237). [INTERNAL]

Every ``/local/mcp/servers`` route exists only in local mode. Hosted
deployments answer 404 and leave them out of the OpenAPI schema. No route
returns a token or a client secret.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Response
from fastapi.concurrency import run_in_threadpool

from ...billing.mcp_oauth_client import McpOAuthError
from ...local import local_mcp, server_icons
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
ServerBody = Annotated[dict[str, Any], Body()]
Host = Annotated[str, Query(max_length=253, pattern=r"^[A-Za-z0-9.-]+$")]


async def _call(action: Any, *args: Any) -> Any:
    """Run one manager action off the event loop and map its error.

    A probe starts a process or calls a server, so it must not block the loop.

    Args:
        action: The manager method.
        *args: Its arguments.

    Returns:
        The action's result.

    Raises:
        DomainError: The action's ``mcp_connection`` code and status.
    """
    try:
        return await run_in_threadpool(action, *args)
    except McpOAuthError as error:
        raise DomainError(error.code, status=error.status, params=error.params) from error


def create_local_mcp_router() -> APIRouter:
    """Build the local MCP server router.

    Returns:
        A FastAPI ``APIRouter`` with list, add, edit, remove, connect and logout.
    """
    router = APIRouter(dependencies=[Depends(require_local_mode)], include_in_schema=False)

    @router.get("/local/mcp/servers")
    async def list_servers(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the servers, and probe each one with no known state.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"servers": [...]}``.
        """
        return {"servers": await _call(local_mcp.get_manager().list_servers)}

    @router.get("/local/mcp/servers/{name}/icon")
    async def server_icon(user: AuthenticatedUserDep, name: str) -> dict[str, str | None]:
        """Return the logo of one server on this Mac.

        Args:
            user: The signed-in local user.
            name: The server name.

        Returns:
            ``{"icon": <data URL or null>}``.

        Raises:
            DomainError: No server has this name.
        """
        find = local_mcp.get_manager().server_icon
        try:
            return {"icon": await asyncio.get_running_loop().run_in_executor(server_icons.POOL, find, name)}
        except McpOAuthError as error:
            raise DomainError(error.code, status=error.status, params=error.params) from error

    @router.get("/local/mcp/icon")
    async def host_icon(user: AuthenticatedUserDep, host: Host) -> dict[str, str | None]:
        """Return the logo of an account server.

        Args:
            user: The signed-in local user.
            host: The server's host.

        Returns:
            ``{"icon": <data URL or null>}``.
        """
        find = local_mcp.get_manager().host_icon
        return {"icon": await asyncio.get_running_loop().run_in_executor(server_icons.POOL, find, host)}

    @router.post("/local/mcp/servers", status_code=201)
    async def add_server(user: AuthenticatedUserDep, body: ServerBody) -> dict[str, Any]:
        """Add one server.

        Args:
            user: The signed-in local user.
            body: The server fields.

        Returns:
            The server view.
        """
        return await _call(local_mcp.get_manager().add_server, body)

    @router.patch("/local/mcp/servers/{name}")
    async def update_server(user: AuthenticatedUserDep, name: str, body: ServerBody) -> dict[str, Any]:
        """Change some fields of one server, such as ``enabled``.

        Args:
            user: The signed-in local user.
            name: The server name.
            body: The fields to replace.

        Returns:
            The server view.
        """
        return await _call(local_mcp.get_manager().update_server, name, body)

    @router.delete("/local/mcp/servers/{name}", status_code=204)
    async def remove_server(user: AuthenticatedUserDep, name: str) -> Response:
        """Remove one server and its stored secrets.

        Args:
            user: The signed-in local user.
            name: The server name.

        Returns:
            An empty 204 answer.
        """
        await _call(local_mcp.get_manager().remove_server, name)
        return Response(status_code=204)

    @router.post("/local/mcp/servers/{name}/connect")
    async def connect(user: AuthenticatedUserDep, name: str) -> dict[str, Any]:
        """Reconnect a server, and open the browser sign-in when it needs one.

        Args:
            user: The signed-in local user.
            name: The server name.

        Returns:
            The server view.
        """
        return await _call(local_mcp.get_manager().connect, name)

    @router.post("/local/mcp/servers/{name}/logout")
    async def logout(user: AuthenticatedUserDep, name: str) -> dict[str, Any]:
        """Sign out of a server: delete its stored tokens.

        Args:
            user: The signed-in local user.
            name: The server name.

        Returns:
            The server view.
        """
        return await _call(local_mcp.get_manager().logout, name)

    return router
