"""Local-only routes for the automatic CLI updates and the warnings about this Mac.

``GET`` and ``PUT /local/cli-auto-update`` read and change the one setting of the automatic updates.
``GET /local/host-warnings`` measures the free disk space and the memory.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ...local import cli_auto_update, host_warnings
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def create_local_host_status_router() -> APIRouter:
    """Build the router.

    Returns:
        The router with ``GET`` and ``PUT /local/cli-auto-update`` and ``GET /local/host-warnings``.
    """
    router = APIRouter()

    @router.get("/local/cli-auto-update", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def read_auto_update(user: AuthenticatedUserDep) -> dict[str, bool]:
        """Tell whether the CLIs update by themselves.

        Args:
            user: The signed-in local user.

        Returns:
            ``{enabled}``.
        """
        del user
        return {"enabled": await asyncio.to_thread(cli_auto_update.enabled)}

    @router.put("/local/cli-auto-update", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def change_auto_update(
        enabled: Annotated[bool, Body(embed=True)], user: AuthenticatedUserDep
    ) -> dict[str, bool]:
        """Turn the automatic updates on or off.

        Args:
            enabled: The user's choice.
            user: The signed-in local user.

        Returns:
            ``{enabled}``.

        Raises:
            HTTPException: 500 when the choice cannot be stored.
        """
        del user
        try:
            await asyncio.to_thread(cli_auto_update.set_enabled, enabled)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="the setting could not be stored") from exc
        return {"enabled": enabled}

    @router.get("/local/host-warnings", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def read_host_warnings(user: AuthenticatedUserDep) -> dict[str, list[dict[str, Any]]]:
        """Measure the disk and the memory of this Mac.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"warnings": [...]}`` from :func:`host_warnings.read_warnings`.
        """
        del user
        return {"warnings": await asyncio.to_thread(host_warnings.read_warnings)}

    return router
