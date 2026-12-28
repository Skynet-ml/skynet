"""Public start configuration of the iPhone app (SKY-1741).

An installed app lives for years. It reads this route at start, before the
person signs in, and compares its own version with the minimum. The route
needs no account and holds no user data.
"""

from __future__ import annotations

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from ...config import settings


# Installed apps read this shape for years: only add fields, never rename or remove one.
class MobileConfigResponse(BaseModel):
    minimum_version: str | None = Field(
        description="Oldest app version that can start, as MAJOR.MINOR.PATCH. Null refuses no version."
    )


def create_mobile_config_router() -> APIRouter:
    """Build the router of the iPhone app start configuration.

    Returns:
        The router with the public configuration endpoint.
    """
    router = APIRouter()

    @router.get(
        "/mobile/config",
        response_model=MobileConfigResponse,
        summary="Start configuration of the iPhone app",
    )
    def mobile_config(response: Response) -> MobileConfigResponse:
        """Return the oldest app version that can still start.

        Args:
            response: The answer, marked as not cacheable so that a changed minimum applies at the next start.

        Returns:
            The minimum version, or null when none is set.
        """
        response.headers["Cache-Control"] = "no-store"
        return MobileConfigResponse(minimum_version=settings.mobile_min_app_version or None)

    return router
