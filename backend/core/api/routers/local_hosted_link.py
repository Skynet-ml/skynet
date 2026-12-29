"""Link the Mac app to a hosted Skynet account (SKY-124). [INTERNAL]

It also holds the switch and the state of the skills sync (SKY-1407), which
needs the link. Every ``/local/hosted-link/*`` and ``/local/skills-sync*`` route exists only in local mode. Hosted
deployments answer 404 and leave them out of the OpenAPI schema. The routes
never return a desktop token; only :mod:`core.local.hosted_link` reads it.
"""

from __future__ import annotations

import hashlib
import platform
import re
import subprocess
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from pydantic import BaseModel, Field

from ...config import settings
from ...local import byok_sync, hosted_link, skills_sync
from ...local.remote import policy
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]
_PLATFORM_UUID = re.compile(r'"IOPlatformUUID" = "([0-9A-Fa-f-]+)"')


# Request body of POST /local/hosted-link/start.
class HostedLinkStartRequest(BaseModel):
    device_name: str | None = Field(default=None, max_length=100)
    provider: Literal["google", "github"] | None = None
    # Asks for the scope of phone control too. Only the turn-on of phone control sends it.
    remote: bool = False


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


# One waiting version that the user agreed to: ``mac`` to send it, ``web`` to add it to this Mac.
class ApprovedSkill(BaseModel):
    # The shown name, in which each hidden character takes up to ten characters.
    name: str = Field(min_length=1, max_length=1000)
    digest: str = Field(min_length=1, max_length=64)
    side: Literal["mac", "web"]


# What one switch of the skills sync covers. ``name`` is a skill's folder name or a plugin's id, for a switch of one.
class SkillsSyncTarget(BaseModel):
    kind: skills_sync.Kind
    name: str | None = Field(default=None, min_length=1, max_length=1000)


# Request body of PUT /local/skills-sync. Without a target, it covers the whole sync.
class SkillsSyncUpdate(BaseModel):
    on: bool
    target: SkillsSyncTarget | None = None
    approved: list[ApprovedSkill] = Field(default_factory=list)


# Request body of POST /local/skills-sync/copies/{copy_id}/restore. ``approved`` is the digest of the shown version.
class SkillCopyRestore(BaseModel):
    approved: str | None = Field(default=None, max_length=64)


def _mac_name() -> str:
    """Return the name of this Mac that people know from System Settings.

    ``platform.node()`` is the network host name (``Gilads-MacBook-Pro.local``),
    so it is only the fallback when the Computer Name cannot be read.

    Returns:
        The Computer Name, else the host name without ``.local``, else ``"Computer"``.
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
    return (name or platform.node().removesuffix(".local") or "Computer")[:100]


def _device_hash() -> str | None:
    """Return the hashed hardware id of this Mac, or None when it cannot be read.

    Hosted keeps one live link per hash (SKY-1302). Only the salted SHA-256
    leaves this function: the raw IOPlatformUUID is never sent or logged.

    Returns:
        The SHA-256 hex digest of ``"skynet-desktop:" + IOPlatformUUID``, or
        None off macOS or when ``ioreg`` fails.
    """
    try:
        out = subprocess.run(
            ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = _PLATFORM_UUID.search(out)
    if found is None:
        return None
    return hashlib.sha256(f"skynet-desktop:{found.group(1)}".encode()).hexdigest()


def create_local_hosted_link_router(*, job_store: Any) -> APIRouter:
    """Build the local hosted-link router.

    Args:
        job_store: Storage backend whose ``engine`` holds ``user_connectors``.

    Returns:
        A FastAPI ``APIRouter`` with start, finish, email sign-in, status, whoami,
        balance and unlink.
    """
    router = APIRouter()
    engine = job_store.engine
    if settings.local_mode:
        hosted_link.drop_old_mac_tokens(engine)

    @router.post("/local/hosted-link/start", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def start(user: AuthenticatedUserDep, body: HostedLinkStartRequest | None = None) -> dict[str, str]:
        """Return the hosted consent URL for the desktop app's UI to open in the browser.

        Args:
            user: The signed-in local user.
            body: Optional computer name, the sign-in provider (Google or
                GitHub) the browser goes to, and whether phone control needs its scope.

        Returns:
            ``{"authorize_url": ...}``.
        """
        device_name = (body.device_name if body else None) or _mac_name()
        provider = body.provider if body else None
        # A new sign-in while phone control is on needs the scope again.
        # An approval keeps the account. Without a link it is a normal sign-in.
        link = hosted_link.link_status(engine, user.username) if body is not None and body.remote else None
        remote = (body is not None and body.remote) or policy.read_limits(engine, user.username).enabled
        url = hosted_link.start_link(
            user.username,
            device_name=device_name,
            device_hash=_device_hash(),
            provider=provider,
            remote=remote,
            account=link.account_label if link is not None else None,
        )
        return {"authorize_url": url}

    @router.post("/local/hosted-link/finish", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def finish(user: AuthenticatedUserDep, body: HostedLinkFinishRequest, tasks: BackgroundTasks) -> dict[str, Any]:
        """Finish the link from the ``skynet://`` URL the desktop app received.

        Args:
            user: The signed-in local user (the desktop app).
            body: The code and state from the URL.
            tasks: Background tasks; the provider keys sync after the answer (SKY-1363).

        Returns:
            ``{"linked": true, "account_email": ...}``.
        """
        view = hosted_link.finish_link(engine, code=body.code, state=body.state)
        tasks.add_task(byok_sync.sync_keys, engine, user.username)
        return {"linked": True, "account_email": view.account_label}

    @router.post("/local/hosted-link/email/start", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def email_start(_user: AuthenticatedUserDep, body: HostedEmailStartRequest) -> dict[str, int]:
        """Ask hosted to email a one-time sign-in code for the desktop app.

        Args:
            _user: The signed-in local user (the desktop app).
            body: The address to sign in with.

        Returns:
            ``{"expires_in": seconds}``.
        """
        return {"expires_in": hosted_link.start_email_sign_in(body.email)}

    @router.post("/local/hosted-link/email/verify", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def email_verify(
        user: AuthenticatedUserDep, body: HostedEmailVerifyRequest, tasks: BackgroundTasks
    ) -> dict[str, Any]:
        """Sign the computer in with the emailed code and any second factor.

        Args:
            user: The signed-in local user (the desktop app).
            body: The address, its code, and an authenticator or recovery code.
            tasks: Background tasks; the provider keys sync after the answer (SKY-1363).

        Returns:
            ``{"linked": true, "account_email": ...}``.
        """
        view = hosted_link.verify_email_sign_in(
            engine,
            user.username,
            email=body.email,
            code=body.code,
            device_name=_mac_name(),
            device_hash=_device_hash(),
            totp_code=body.totp_code,
            recovery_code=body.recovery_code,
        )
        tasks.add_task(byok_sync.sync_keys, engine, user.username)
        return {"linked": True, "account_email": view.account_label}

    @router.get("/local/hosted-link/status", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report whether the computer is linked, without calling hosted.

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

    @router.post("/local/hosted-link/unlink", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def unlink(user: AuthenticatedUserDep) -> dict[str, bool]:
        """Revoke the link on hosted (best effort) and delete the local link data.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"hosted_revoked": bool}``; false means hosted was not told (the computer
            was offline or the stored link cannot be read).
        """
        return {"hosted_revoked": hosted_link.unlink(engine, user.username)}

    @router.get("/local/skills-sync", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def skills_sync_status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Describe the skills sync.

        Only kept copies without a link that proves their account make it ask hosted.

        Args:
            user: The signed-in local user.

        Returns:
            The answer of :func:`core.local.skills_sync.status`.
        """
        return skills_sync.status(engine, user.username)

    @router.get("/local/skills-sync/preview", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def skills_sync_preview(
        user: AuthenticatedUserDep, kind: skills_sync.Kind | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """List the skills that a switch sends to the account.

        Args:
            user: The signed-in local user.
            kind: What the switch covers.
            name: The skill's folder name or the plugin's id, for a switch of one.

        Returns:
            The answer of :func:`core.local.skills_sync.preview`.
        """
        return skills_sync.preview(engine, user.username, kind, name)

    @router.get("/local/skills-sync/files/{version_id}", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def skills_sync_files(
        version_id: str, digest: str, user: AuthenticatedUserDep, response: Response
    ) -> dict[str, Any]:
        """Show the files of a version that needs an approval, as a difference from this computer.

        Args:
            version_id: The id of the version.
            digest: The digest that the user would approve.
            user: The signed-in local user.
            response: The answer, marked as not cacheable.

        Returns:
            The answer of :func:`core.local.skills_sync.version_files`.
        """
        response.headers["Cache-Control"] = "no-store"
        return skills_sync.version_files(engine, user.username, version_id, digest)

    @router.put("/local/skills-sync", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def update_skills_sync(
        user: AuthenticatedUserDep, body: SkillsSyncUpdate, tasks: BackgroundTasks
    ) -> dict[str, Any]:
        """Turn the skills sync on or off, for all or for one skill or plugin, or approve skills that wait.

        Args:
            user: The signed-in local user.
            body: The switch, what it covers and the approved skills.
            tasks: Background tasks; the first sync runs after the answer.

        Returns:
            The new state.
        """
        approved = [skill.model_dump() for skill in body.approved]
        if body.target is not None:
            target = body.target
            skills_sync.switch(engine, user.username, target.kind, target.name, on=body.on, approved=approved)
            tasks.add_task(skills_sync.sync_skills, engine, user.username)
        elif body.on:
            skills_sync.turn_on(engine, user.username, approved)
            tasks.add_task(skills_sync.sync_skills, engine, user.username)
        else:
            skills_sync.turn_off(engine, user.username)
        return skills_sync.status(engine, user.username)

    @router.post("/local/skills-sync/copies/{copy_id}/restore", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def restore_skill_copy(
        copy_id: str, user: AuthenticatedUserDep, tasks: BackgroundTasks, body: SkillCopyRestore | None = None
    ) -> dict[str, Any]:
        """Put a kept copy of a skill back, then sync it.

        Args:
            copy_id: The copy's id.
            user: The signed-in local user.
            tasks: Background tasks; the sync runs after the answer.
            body: The approval of the files, for a copy that came from another device.

        Returns:
            The new state.
        """
        skills_sync.restore(engine, user.username, copy_id, body.approved if body else None)
        tasks.add_task(skills_sync.sync_skills, engine, user.username)
        return skills_sync.status(engine, user.username)

    return router
