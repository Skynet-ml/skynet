"""The switch of the Mac app's CLI-control MCP server, and its connected agents. [INTERNAL]

Every ``/local/cli-mcp*`` route exists only in local mode. Hosted deployments
answer 404 and leave them out of the OpenAPI schema.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...local import cli_mcp_state
from ...storage.models import McpGrantModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..cli_mcp_tunnel import public_base, set_tunnel_enabled, tunnel_status
from ..errors import DomainError
from ..mcp_oauth import cli_resource, grant_is_live, require_resource_url, revoke_grant, split_scopes
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]


# Request body of the two switches.
class CliMcpSwitchRequest(BaseModel):
    enabled: bool


def _view() -> dict[str, Any]:
    """Describe the server for the settings page.

    Returns:
        The switch, the addresses of both servers, and the state of the public address.
    """
    base = public_base()
    return {
        "enabled": cli_mcp_state.is_enabled(),
        "url": cli_resource().url,
        "optimization_url": require_resource_url(),
        "public_url": cli_resource(base).url if base else None,
        "tunnel": tunnel_status(),
    }


def _iso(moment: datetime | None) -> str | None:
    """Return a stored time as ISO text in UTC.

    Args:
        moment: The time. SQLite gives it back without a zone.

    Returns:
        The text, or ``None`` for no time.
    """
    if moment is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()


def create_local_cli_mcp_router(*, job_store: Any) -> APIRouter:
    """Build the routes of the CLI-control server's settings.

    Args:
        job_store: Store whose ORM engine holds the MCP sign-ins.

    Returns:
        The router.
    """
    router = APIRouter()

    # These are plain functions: the tunnel's state can take some seconds to read.
    @router.get("/local/cli-mcp", dependencies=_LOCAL_ONLY, include_in_schema=False)
    def read_cli_mcp(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the switch and the addresses."""
        return _view()

    @router.put("/local/cli-mcp", dependencies=_LOCAL_ONLY, include_in_schema=False)
    def switch_cli_mcp(body: CliMcpSwitchRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Turn the server on or off. Off refuses every call at once, closes the tunnel and keeps the sign-ins."""
        cli_mcp_state.set_enabled(body.enabled)
        if not body.enabled:
            set_tunnel_enabled(False)
        return _view()

    @router.put("/local/cli-mcp/tunnel", dependencies=_LOCAL_ONLY, include_in_schema=False)
    def switch_tunnel(body: CliMcpSwitchRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Turn the public address on or off. It needs the server itself to be on."""
        if body.enabled and not cli_mcp_state.is_enabled():
            raise DomainError("mcp.cli_disabled", status=409)
        set_tunnel_enabled(body.enabled)
        return _view()

    @router.get("/local/cli-mcp/clients", dependencies=_LOCAL_ONLY, include_in_schema=False)
    def list_clients(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the live sign-ins of the user's agents, for both MCP servers."""
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            grants = session.scalars(
                select(McpGrantModel)
                .where(McpGrantModel.username == user.username, McpGrantModel.revoked_at.is_(None))
                .order_by(McpGrantModel.created_at.desc())
            )
            clients = []
            for grant in grants:
                if not grant_is_live(grant, now):
                    continue
                scopes, mode = split_scopes(grant.scopes)
                clients.append(
                    {
                        "id": grant.id,
                        "name": grant.client_name,
                        "server": "cli" if any(scope.startswith("chats:") for scope in scopes) else "optimization",
                        "scopes": scopes,
                        "permission_mode": mode,
                        "created_at": _iso(grant.created_at),
                        "last_used_at": _iso(grant.last_used_at),
                        "expires_at": _iso(grant.absolute_expires_at),
                    }
                )
        return {"clients": clients}

    @router.delete(
        "/local/cli-mcp/clients/{grant_id}", status_code=204, dependencies=_LOCAL_ONLY, include_in_schema=False
    )
    def remove_client(grant_id: str, user: AuthenticatedUserDep) -> None:
        """End an agent's sign-in at once."""
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            grant = session.get(McpGrantModel, grant_id)
            if grant is None or grant.username != user.username or not grant_is_live(grant, now):
                raise DomainError("mcp.client_not_found", status=404)
            revoke_grant(session, grant_id, now)
            session.commit()

    return router
