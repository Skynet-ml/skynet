"""``POST /local/pasted-secrets`` — save a pasted API key in a private file, so the chat holds only its path."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ...local import pasted_secrets
from ..auth import get_authenticated_user
from .local_runtime import require_local_mode


class PastedSecret(BaseModel):
    value: str = Field(min_length=1, max_length=4096)


class PastedSecretFile(BaseModel):
    file: str


def create_local_pasted_secrets_router() -> APIRouter:
    """Build the router of the pasted keys.

    Returns:
        The router.
    """
    router = APIRouter(
        prefix="/local/pasted-secrets",
        dependencies=[Depends(require_local_mode), Depends(get_authenticated_user)],
        include_in_schema=False,
    )

    @router.post("")
    def store_pasted_secret(req: PastedSecret) -> PastedSecretFile:
        """Save one key.

        Args:
            req: The key.

        Returns:
            The file that holds it.
        """
        return PastedSecretFile(file=str(pasted_secrets.store(req.value)))

    return router
