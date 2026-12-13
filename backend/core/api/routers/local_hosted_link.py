"""Link the Mac app to a hosted Skynet account (SKY-124). [INTERNAL]

Every ``/local/hosted-link/*`` route exists only in local mode. Hosted
deployments answer 404 and leave them out of the OpenAPI schema. The routes
never return a desktop token; only :mod:`core.local.hosted_link` reads it.
"""

from __future__ import annotations

import platform
import subprocess
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ...connectors.vault import ConnectorVault
from ...local import connector_relay, hosted_link
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .connectors import RELAY_PROVIDERS
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]


# Request body of POST /local/hosted-link/start.
class HostedLinkStartRequest(BaseModel):
    device_name: str | None = Field(default=None, max_length=100)
    provider: Literal["google", "github"] | None = None


# Request body of POST /local/hosted-link/finish: the values the skynet:// URL carried.
class HostedLinkFinishRequest(BaseModel):
    code: str = Field(min_length=1, max_length=256)
    state: str = Field(min_length=1, max_length=4096)


# Request body of POST /local/hosted-link/email/start.
class HostedEmailStartRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)


# Request body of POST /local/hosted-link/email/verify.
class HostedEmailVerifyRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(min_length=6, max_length=12)
    totp_code: str = Field(default="", max_length=12)
    recovery_code: str = Field(default="", max_length=64)


def _mac_name() -> str:
    """Return the name of this Mac that people know from System Settings.

    ``platform.node()`` is the network host name (``Gilads-MacBook-Pro.local``),
    so it is only the fallback when the Computer Name cannot be read.

    Returns:
        The Computer Name, else the host name without ``.local``, else ``"Mac"``.
    """
    # scutil writes UTF-8, but the app passes the login shell's LANG on, and an
    # ASCII locale would fail on the default name's curly apostrophe.
    try:
        name = subprocess.run(
            ["/usr/sbin/scutil", "--get", "ComputerName"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return (name or platform.node().removesuffix(".local") or "Mac")[:100]


def create_local_hosted_link_router(*, job_store: Any) -> APIRouter:
    """Build the local hosted-link router.

    Args:
        job_store: Storage backend whose ``engine`` holds ``user_connectors``.

    Returns:
        A FastAPI ``APIRouter`` with start, finish, email sign-in, status, whoami,
        balance, connector relay and unlink.
    """
    router = APIRouter()
    engine = job_store.engine
    vault = ConnectorVault(engine)

    @router.post("/local/hosted-link/start", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def start(user: AuthenticatedUserDep, body: HostedLinkStartRequest | None = None) -> dict[str, str]:
        """Return the hosted consent URL for the Mac UI to open in the browser.

        Args:
            user: The signed-in local user.
            body: Optional Mac name, and the sign-in provider (Google or
                GitHub) the browser goes to.

        Returns:
            ``{"authorize_url": ...}``.
        """
        device_name = (body.device_name if body else None) or _mac_name()
        provider = body.provider if body else None
        return {"authorize_url": hosted_link.start_link(user.username, device_name=device_name, provider=provider)}

    @router.post("/local/hosted-link/finish", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def finish(user: AuthenticatedUserDep, body: HostedLinkFinishRequest) -> dict[str, Any]:
        """Finish the link from the ``skynet://`` URL the Mac app received.

        Args:
            user: The signed-in local user (the Mac app).
            body: The code and state from the URL.

        Returns:
            ``{"linked": true, "account_email": ...}``.
        """
        view = hosted_link.finish_link(engine, code=body.code, state=body.state)
        return {"linked": True, "account_email": view.account_label}

    @router.post("/local/hosted-link/email/start", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def email_start(_user: AuthenticatedUserDep, body: HostedEmailStartRequest) -> dict[str, int]:
        """Ask hosted to email a one-time sign-in code for the Mac app.

        Args:
            _user: The signed-in local user (the Mac app).
            body: The address to sign in with.

        Returns:
            ``{"expires_in": seconds}``.
        """
        return {"expires_in": hosted_link.start_email_sign_in(body.email)}

    @router.post("/local/hosted-link/email/verify", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def email_verify(user: AuthenticatedUserDep, body: HostedEmailVerifyRequest) -> dict[str, Any]:
        """Sign the Mac in with the emailed code and any second factor.

        Args:
            user: The signed-in local user (the Mac app).
            body: The address, its code, and an authenticator or recovery code.

        Returns:
            ``{"linked": true, "account_email": ...}``.
        """
        view = hosted_link.verify_email_sign_in(
            engine,
            user.username,
            email=body.email,
            code=body.code,
            device_name=_mac_name(),
            totp_code=body.totp_code,
            recovery_code=body.recovery_code,
        )
        return {"linked": True, "account_email": view.account_label}

    @router.get("/local/hosted-link/status", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report whether the Mac is linked, without calling hosted.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"linked": false}`` or the account email, scopes and link time.
        """
        view = hosted_link.link_status(engine, user.username)
        if view is None:
            return {"linked": False}
        return {
            "linked": True,
            "account_email": view.account_label,
            "scopes": (view.scopes or "").split(),
            "linked_at": view.connected_at.isoformat(),
            "status": view.status,
        }

    @router.get("/local/hosted-link/whoami", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def whoami(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the linked hosted account from hosted ``/desktop/v1/whoami``.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"email", "name", "image", "link_id", "scopes", "device_name"}``.
        """
        who = hosted_link.hosted_get(engine, user.username, "/desktop/v1/whoami")
        return {key: who.get(key) for key in ("email", "name", "image", "link_id", "scopes", "device_name")}

    @router.get("/local/hosted-link/balance", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def balance(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the hosted credit balance from hosted ``/desktop/v1/balance``.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"available_cents", "currency", "low_balance"}``.
        """
        result = hosted_link.hosted_get(engine, user.username, "/desktop/v1/balance")
        return {key: result.get(key) for key in ("available_cents", "currency", "low_balance")}

    @router.post("/local/hosted-link/connectors/{provider}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def relay_connector(provider: str, user: AuthenticatedUserDep) -> dict[str, bool]:
        """Copy the hosted OAuth connection of ``provider`` into the local vault.

        Args:
            provider: Provider slug.
            user: The signed-in local user.

        Returns:
            ``{"connected": bool}``; false means the user must connect the
            provider on hosted first.

        Raises:
            DomainError: 404 for a provider without OAuth, plus the errors of
                :func:`hosted_link.hosted_request`.
        """
        if provider not in RELAY_PROVIDERS:
            raise DomainError("connectors.unknown_provider", status=404, provider=provider)
        return {"connected": connector_relay.pull(vault, user.username, provider) is not None}

    @router.post("/local/hosted-link/unlink", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def unlink(user: AuthenticatedUserDep) -> dict[str, bool]:
        """Revoke the link on hosted (best effort) and delete the local link data.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"hosted_revoked": bool}``; false means hosted was not told (the Mac
            was offline or the stored link cannot be read).
        """
        return {"hosted_revoked": hosted_link.unlink(engine, user.username)}

    return router
