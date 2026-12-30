"""Upkeep of the desktop app: the storage and its cleanup, and the continuation of chats after a restart.

* ``GET|PUT /local/upkeep/storage-cleanup`` — whether the cleanup runs by itself. It is off at first.
* ``POST    /local/upkeep/storage-cleanup/run`` — one cleanup now, because the user asked for it.
* ``GET     /local/upkeep/storage`` — how much space each part of the app's data uses. It only reads.
* ``GET|PUT /local/upkeep/chat-restart`` — whether a turn that a restart cut continues by itself.
"""

from __future__ import annotations

from typing import Any

from anyio import from_thread
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ...local import storage_cleanup, storage_sizes
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...worker import chat_restart
from ..auth import get_authenticated_user
from .local_runtime import require_local_mode


class UpkeepSwitch(BaseModel):
    enabled: bool


# A worktree that stays, and the code of the reason.
class KeptWorktree(BaseModel):
    path: str
    reason: str


class StorageCleanupReport(BaseModel):
    worktrees: list[str]
    kept: list[KeptWorktree]


# The bytes of each part. Null means that the part does not exist here or did not answer.
class StorageSizesResponse(BaseModel):
    worktrees: int
    engine_files: int
    engine_database: int | None
    engine_database_free: int | None
    app_files: int
    app_database: int | None


async def _engine_database() -> dict[str, int] | None:
    """Ask the chat engine for the size of its database.

    Returns:
        ``bytes`` and ``freeBytes``, or None when the engine is off or does not say it.
    """
    try:
        return await get_engine().client().call("storage", "database")
    except T3EngineError:
        return None


def create_local_upkeep_router(*, job_store: Any) -> APIRouter:
    """Build the router of the upkeep settings.

    Args:
        job_store: The store with the chat database's engine.

    Returns:
        The router.
    """
    router = APIRouter(
        prefix="/local/upkeep",
        dependencies=[Depends(require_local_mode), Depends(get_authenticated_user)],
        include_in_schema=False,
    )

    @router.get("/storage-cleanup")
    def get_storage_cleanup() -> UpkeepSwitch:
        """Read the switch of the storage cleanup.

        Returns:
            The switch.
        """
        return UpkeepSwitch(enabled=storage_cleanup.is_enabled())

    @router.put("/storage-cleanup")
    def put_storage_cleanup(req: UpkeepSwitch) -> UpkeepSwitch:
        """Store the switch of the storage cleanup.

        Args:
            req: The switch.

        Returns:
            The stored switch.
        """
        storage_cleanup.set_enabled(req.enabled)
        return req

    @router.post("/storage-cleanup/run")
    def run_storage_cleanup() -> StorageCleanupReport:
        """Clean up once now.

        Returns:
            What the run removed and what it kept.
        """
        return StorageCleanupReport.model_validate(storage_cleanup.run(job_store.engine))

    @router.get("/storage")
    def get_storage() -> StorageSizesResponse:
        """Measure how much space each part of the app's data uses.

        Returns:
            The sizes.
        """
        database = from_thread.run(_engine_database) or {}
        return StorageSizesResponse(
            **storage_sizes.measure(job_store.engine),
            engine_database=database.get("bytes"),
            engine_database_free=database.get("freeBytes"),
        )

    @router.get("/chat-restart")
    def get_chat_restart() -> UpkeepSwitch:
        """Read the switch of the continuation after a restart.

        Returns:
            The switch.
        """
        return UpkeepSwitch(enabled=chat_restart.is_enabled())

    @router.put("/chat-restart")
    def put_chat_restart(req: UpkeepSwitch) -> UpkeepSwitch:
        """Store the switch of the continuation after a restart.

        Args:
            req: The switch.

        Returns:
            The stored switch.
        """
        chat_restart.set_enabled(req.enabled)
        return req

    return router
