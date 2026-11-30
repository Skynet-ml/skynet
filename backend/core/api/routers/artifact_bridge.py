"""Routes for the bridge between a running artifact page and Skynet (SKY-1046). [INTERNAL]

An empty skeleton. A later artifact issue adds the routes, so the issues that
build on it in parallel do not all edit ``app.py``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter


def create_artifact_bridge_router(*, job_store: Any) -> APIRouter:
    """Build the artifact bridge routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.

    Returns:
        The router; it has no routes yet.
    """
    del job_store
    return APIRouter()
