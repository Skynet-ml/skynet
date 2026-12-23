"""Look mods: named color looks that the assistant saves for the account. [INTERNAL]

A mod keeps one look (the same anchor colors as ``set_app_theme``). The app has
one custom theme slot, and a mod is on while that slot names the mod. A new
theme or Remove colors replaces the slot, so it turns the mod off. Turning a mod
on writes its look into the slot; turning it off clears the slot.

The mods live where the theme lives. A linked Mac app sends each call to the
same route of the hosted account, so one request changes the mod and the theme.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...storage.models import AppThemePreferenceModel, UserModModel
from ..app_theme import LABEL_MAX, ThemeRefusedError, derive_theme
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .app_theme import ThemeMode, ThemeRoles, ThemeSlot, lock_look, put_theme

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

MOD_LIMIT = 20
NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,39}$"

ModName = Annotated[
    str,
    Field(pattern=NAME_PATTERN, description="The mod's id: lowercase letters, digits and dashes, such as ocean-night."),
]


# The look a mod applies. Same fields as set_app_theme.
class ModLook(BaseModel):
    label: str | None = Field(default=None, max_length=LABEL_MAX, description="A short name shown for the colors.")
    light: ThemeMode | None = Field(default=None, description="The light mode colors.")
    dark: ThemeMode | None = Field(default=None, description="The dark mode colors.")
    roles: ThemeRoles | None = Field(default=None, description="Role colors for both modes.")
    only: Literal["light", "dark"] | None = Field(
        default=None, description="A one-mode look: the app switches to this mode and the other mode is ignored."
    )
    contrast: Literal["normal", "more"] = Field(default="normal", description="'more' gives stronger borders.")


# The write_mod tool input. No class docstring: it would change the OpenAPI schema.
class WriteModRequest(BaseModel):
    name: ModName
    version: str = Field(default="1.0.0", max_length=32, description="The mod's version, such as 1.0.0.")
    description: str = Field(default="", max_length=200, description="One sentence on what the mod does.")
    look: ModLook = Field(description="The colors the mod applies.")
    enable: bool = Field(default=True, description="True turns the mod on now, replacing the current colors.")


# The set_mod_enabled tool input. No class docstring: it would change the OpenAPI schema.
class ModEnabledRequest(BaseModel):
    name: ModName
    enabled: bool = Field(description="True turns the mod on; false turns it off.")


# The delete_mod tool input. No class docstring: it would change the OpenAPI schema.
class ModNameRequest(BaseModel):
    name: ModName


def _summary(row: UserModModel, on: bool) -> dict[str, Any]:
    """Describe one mod for the assistant and the Mods tab.

    Args:
        row: The stored mod.
        on: Whether the slot names this mod.

    Returns:
        The mod's name, version, description, look label, on state and update time.
    """
    return {
        "name": row.name,
        "version": row.version,
        "description": row.description,
        "label": row.derived_look.get("label"),
        "on": on,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def create_mods_router(*, job_store: Any) -> APIRouter:
    """Build the look mod tools.

    Args:
        job_store: Storage backend whose ``engine`` holds the mods, the theme
            rows and the Mac app's hosted link.

    Returns:
        A router with the ``list_mods``, ``write_mod``, ``set_mod_enabled`` and
        ``delete_mod`` agent tools.
    """
    router = APIRouter()
    slot = ThemeSlot(job_store)

    def _hosted(username: str, method: str, path: str, body: BaseModel | None = None) -> dict[str, Any] | None:
        """Send the call to the hosted account of a linked Mac app.

        Args:
            username: The caller.
            method: The HTTP verb.
            path: The route, which is the same on hosted.
            body: The request, or ``None``.

        Returns:
            The hosted reply, or ``None`` when this app's own database holds the mods.

        Raises:
            DomainError: 404 ``agent_settings.invalid_value`` when the hosted
                account has no such mod, or the hosted link errors.
        """
        handled, reply = slot.hosted(
            username,
            method,
            body.model_dump(exclude_none=True) if body else None,
            path=path,
            absent_code="agent_settings.invalid_value",
        )
        if handled and reply is None:
            raise DomainError("agent_settings.invalid_value", status=404, field="name")
        return reply

    def _find(session: Session, username: str, name: str) -> UserModModel:
        """Load one of the caller's mods.

        Args:
            session: An open session.
            username: The caller.
            name: The mod's name.

        Returns:
            The mod.

        Raises:
            DomainError: 404 ``agent_settings.invalid_value`` when the caller has no mod with this name.
        """
        row = session.scalars(
            select(UserModModel).where(UserModModel.username == username, UserModModel.name == name)
        ).first()
        if row is None:
            raise DomainError("agent_settings.invalid_value", status=404, field="name")
        return row

    def _turn_off(session: Session, username: str, name: str) -> bool:
        """Clear the theme slot when it names this mod.

        Args:
            session: The open transaction; the caller commits.
            username: The caller.
            name: The mod's name.

        Returns:
            Whether the mod was on.
        """
        theme = session.get(AppThemePreferenceModel, username)
        if theme is None or theme.mod_name != name:
            return False
        session.delete(theme)
        return True

    @router.get(
        "/agent/mods",
        operation_id="list_mods",
        summary="List the look mods of the signed-in account and which one is on",
        tags=["agent"],
    )
    def list_mods(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the caller's mods, newest change first.

        Args:
            user: Authenticated caller.

        Returns:
            ``{"mods": [...], "limit": 20}``.
        """
        hosted = _hosted(user.username, "GET", "/agent/mods")
        if hosted is not None:
            return hosted
        with Session(job_store.engine) as session:
            theme = session.get(AppThemePreferenceModel, user.username)
            on = theme.mod_name if theme is not None else None
            rows = session.scalars(
                select(UserModModel)
                .where(UserModModel.username == user.username)
                .order_by(UserModModel.updated_at.desc())
            ).all()
            return {"mods": [_summary(row, row.name == on) for row in rows], "limit": MOD_LIMIT}

    @router.post(
        "/agent/mods",
        operation_id="write_mod",
        summary="Create or update a look mod for the signed-in account",
        tags=["agent"],
    )
    def write_mod(req: WriteModRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Save a mod; a mod that is on, or ``enable``, applies the new look.

        A save under an existing name replaces that mod. The result then holds
        the old mod, so a second call can restore it.

        Args:
            req: The mod's name, version, description and look.
            user: Authenticated caller.

        Returns:
            ``{"ok": True, "mod": {...}, "problems": [...]}``, plus
            ``client_patch.custom_theme`` when the app's colors change, and
            ``replaced`` (version, description and look) when a mod had this name.

        Raises:
            DomainError: 422 ``agent_settings.invalid_value`` when the look is
                refused (``field`` names the pair) or the account already has
                20 mods.
        """
        look = req.look
        try:
            derived = derive_theme(
                label=look.label or req.name,
                light=look.light.model_dump() if look.light else None,
                dark=look.dark.model_dump() if look.dark else None,
                roles=look.roles.model_dump() if look.roles else None,
                only=look.only,
                contrast_level=look.contrast,
            )
        except ThemeRefusedError as exc:
            raise DomainError("agent_settings.invalid_value", status=422, field=exc.field) from exc
        try:
            hosted = _hosted(user.username, "POST", "/agent/mods", req)
        except DomainError as exc:
            # The look passed the same check above, so the mod limit is the only refusal left.
            if exc.code == "hosted_link.failed" and exc.status_code == 422:
                raise DomainError("agent_settings.invalid_value", status=422, field="mod_limit") from exc
            raise
        if hosted is not None:
            return hosted
        result: dict[str, Any] = {"ok": True}
        with Session(job_store.engine) as session:
            lock_look(session, user.username)
            row = session.scalars(
                select(UserModModel).where(UserModModel.username == user.username, UserModModel.name == req.name)
            ).first()
            theme = session.get(AppThemePreferenceModel, user.username)
            on = req.enable or (theme is not None and theme.mod_name == req.name)
            if row is not None:
                result["replaced"] = {
                    "version": row.version,
                    "description": row.description,
                    "look": row.manifest["look"],
                }
            else:
                count = session.scalar(
                    select(func.count()).select_from(UserModModel).where(UserModModel.username == user.username)
                )
                if (count or 0) >= MOD_LIMIT:
                    raise DomainError("agent_settings.invalid_value", status=422, field="mod_limit")
                row = UserModModel(username=user.username, name=req.name)
                session.add(row)
            row.version = req.version
            row.description = req.description
            row.manifest = {"look": look.model_dump(exclude_none=True)}
            row.derived_look = derived.theme
            row.updated_at = datetime.now(UTC)
            if on:
                put_theme(session, user.username, derived.theme, req.name)
                result["client_patch"] = {"custom_theme": derived.theme}
            result |= {"mod": _summary(row, on), "problems": derived.problems}
            session.commit()
        return result

    @router.post(
        "/agent/mods/enabled",
        operation_id="set_mod_enabled",
        summary="Turn a look mod on or off for the signed-in account",
        tags=["agent"],
    )
    def set_mod_enabled(req: ModEnabledRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Apply a mod's look, or clear the colors when this mod is on.

        Args:
            req: The mod's name and the wanted state.
            user: Authenticated caller.

        Returns:
            ``{"ok": True, "mod": {...}}``, plus ``client_patch.custom_theme``
            when the app's colors change.
        """
        hosted = _hosted(user.username, "POST", "/agent/mods/enabled", req)
        if hosted is not None:
            return hosted
        with Session(job_store.engine) as session:
            lock_look(session, user.username)
            row = _find(session, user.username, req.name)
            result: dict[str, Any] = {"ok": True, "mod": _summary(row, req.enabled)}
            if req.enabled:
                put_theme(session, user.username, row.derived_look, req.name)
                result["client_patch"] = {"custom_theme": row.derived_look}
            elif _turn_off(session, user.username, req.name):
                result["client_patch"] = {"custom_theme": None}
            session.commit()
        return result

    @router.post(
        "/agent/mods/delete",
        operation_id="delete_mod",
        summary="Delete a look mod of the signed-in account",
        tags=["agent"],
    )
    def delete_mod(req: ModNameRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Delete a mod; when it is on, the app's own colors come back.

        Args:
            req: The mod's name.
            user: Authenticated caller.

        Returns:
            ``{"ok": True}``, plus ``client_patch.custom_theme`` when the app's colors change.
        """
        hosted = _hosted(user.username, "POST", "/agent/mods/delete", req)
        if hosted is not None:
            return hosted
        result: dict[str, Any] = {"ok": True}
        with Session(job_store.engine) as session:
            lock_look(session, user.username)
            session.delete(_find(session, user.username, req.name))
            if _turn_off(session, user.username, req.name):
                result["client_patch"] = {"custom_theme": None}
            session.commit()
        return result

    return router
