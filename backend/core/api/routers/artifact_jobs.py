"""Routes for the background jobs an artifact starts (SKY-1046). [INTERNAL]

An empty skeleton. A later artifact issue adds the routes, so the issues that
build on it in parallel do not all edit ``app.py``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter


def create_artifact_jobs_router(*, job_store: Any) -> APIRouter:
    """Build the artifact jobs routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.

    Returns:
        The router; it has no routes yet.
    """
    del job_store
    return APIRouter()
