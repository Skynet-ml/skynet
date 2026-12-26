"""The account's custom color theme: the assistant tool and the account routes. [INTERNAL]

The assistant calls ``set_app_theme`` to set or remove one custom color theme.
The theme belongs to the signed-in account, so the hosted web app and a linked
Mac app show the same colors. A Mac app with a linked hosted account reads and
writes the hosted account's theme; an unlinked Mac app keeps the theme in its
own database. There is one slot and no history.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ...config import settings
from ...local import hosted_link
from ...storage.models import AppThemePreferenceModel
from ..app_theme import HEX_PATTERN, LABEL_MAX, ThemeRefusedError, derive_theme, validate_stored_theme
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_HOSTED_PATH = "/account/app-theme"

Hex = Annotated[str, Field(pattern=HEX_PATTERN, description="A 6-digit hex color, such as #1f2a44.")]


# Optional diff colors for one mode; omitted ones follow the success and danger roles.
class ThemeGit(BaseModel):
    added: Hex | None = None
    removed: Hex | None = None


# The anchor colors of one color scheme. surface_0 is the page; surface_1 the
# cards; surface_2 the panels, inputs and muted areas; surface_3 the menus and
# hover fills. Omitted surfaces and text colors are derived from the others.
class ThemeMode(BaseModel):
    surface_0: Hex = Field(description="The page background. Required.")
    surface_1: Hex | None = Field(default=None, description="Cards.")
    surface_2: Hex | None = Field(default=None, description="Panels, inputs and muted areas.")
    surface_3: Hex | None = Field(default=None, description="Menus, popovers and hover fills.")
    text_primary: Hex = Field(description="Main text. Required; needs at least 3:1 on every surface, aim for 7:1.")
    text_secondary: Hex | None = Field(default=None, description="Secondary text.")
    text_muted: Hex | None = Field(default=None, description="Hints and captions; aim for 4.5:1 on surface_0.")
    git: ThemeGit | None = Field(default=None, description="Diff colors.")


# Role colors shared by both modes. The app keeps each hue and adjusts its
# lightness per mode so it reads on the page. Omitted roles keep the app's own.
class ThemeRoles(BaseModel):
    accent: Hex | None = Field(default=None, description="Buttons, links, focus rings and code keywords.")
    danger: Hex | None = Field(default=None, description="Errors and removals; keep it red.")
    success: Hex | None = Field(default=None, description="Success and additions; keep it green.")
    warning: Hex | None = Field(default=None, description="Warnings; keep it amber.")
    pro: Hex | None = Field(default=None, description="Information and code numbers.")


# The set_app_theme tool input. No class docstring: it would change the OpenAPI schema.
class AppThemeRequest(BaseModel):
    clear: bool = Field(
        default=False,
        description="True removes the custom theme and brings back the app's own colors. Other fields are ignored.",
    )
    label: str | None = Field(default=None, max_length=LABEL_MAX, description="A short name for the theme.")
    light: ThemeMode | None = Field(default=None, description="The light mode colors.")
    dark: ThemeMode | None = Field(default=None, description="The dark mode colors.")
    roles: ThemeRoles | None = Field(default=None, description="Role colors for both modes.")
    only: Literal["light", "dark"] | None = Field(
        default=None, description="A one-mode look: the app switches to this mode and the other mode is ignored."
    )
    contrast: Literal["normal", "more"] = Field(default="normal", description="'more' gives stronger borders.")


def lock_look(session: Session, username: str) -> None:
    """Serialize one user's theme and mod changes until the transaction ends.

    Each change reads and then inserts, so two at once could both insert the
    same row or both pass the mod limit. SQLite writes one at a time already.

    Args:
        session: The open transaction of the change.
        username: The user whose changes to serialize.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"app-look:{username}"}
        )


def put_theme(session: Session, username: str, theme: dict[str, Any], mod_name: str | None = None) -> None:
    """Replace the stored theme inside a transaction that holds :func:`lock_look`.

    Args:
        session: The open transaction; the caller commits.
        username: The owner.
        theme: A checked theme.
        mod_name: The look mod that sets the theme, or ``None``.
    """
    row = session.get(AppThemePreferenceModel, username)
    if row is None:
        row = AppThemePreferenceModel(username=username)
        session.add(row)
    row.theme = theme
    row.mod_name = mod_name
    row.updated_at = datetime.now(UTC)


class ThemeSlot:
    """The caller's one custom theme slot, in the hosted account or the local database.

    A Mac app with a linked hosted account reads and writes the hosted
    account's theme; otherwise the theme stays in this app's database. Look
    mods live in the same place and use :meth:`hosted` for their own routes.
    """

    def __init__(self, job_store: Any) -> None:
        """Keep the storage backend.

        Args:
            job_store: Storage backend whose ``engine`` holds the theme rows
                and the Mac app's hosted link.
        """
        self._engine = job_store.engine

    def _linked(self, username: str) -> bool:
        """Tell whether this Mac app reads the theme from the hosted account.

        Args:
            username: The caller.

        Returns:
            True only in local mode with a linked hosted account.
        """
        return settings.local_mode and hosted_link.link_status(self._engine, username) is not None

    def hosted(
        self, username: str, method: str, body: Any = None, *, path: str = _HOSTED_PATH, absent_code: str | None = None
    ) -> tuple[bool, Any]:
        """Call the hosted theme or mod route for a linked Mac app.

        A hosted site that has no such route yet answers 404. The Mac app
        then uses its own database, so the picker still works.

        Args:
            username: The caller.
            method: The HTTP verb.
            body: The JSON body, or ``None``.
            path: The hosted route.
            absent_code: The 404 error code of a route that exists but found
                nothing; the reply is then ``None``.

        Returns:
            ``(True, reply)`` when hosted handled the call, ``(False, None)``
            when the Mac app is not linked or hosted has no such route.
        """
        if not self._linked(username):
            return False, None
        try:
            return True, hosted_link.hosted_request(
                self._engine, username, method, path, body, absent_code=absent_code, keep_client_status=True
            )
        except DomainError as exc:
            if exc.code == "hosted_link.failed" and exc.status_code == 404:
                return False, None
            raise

    def read(self, username: str) -> dict[str, Any] | None:
        """Return the caller's stored theme.

        Args:
            username: The caller.

        Returns:
            The checked theme, or ``None`` when there is none or it is not valid.
        """
        handled, reply = self.hosted(username, "GET")
        if handled:
            return validate_stored_theme((reply or {}).get("custom_theme"))
        with Session(self._engine) as session:
            row = session.get(AppThemePreferenceModel, username)
            return validate_stored_theme(row.theme) if row is not None else None

    def write(self, username: str, theme: dict[str, Any]) -> None:
        """Replace the caller's theme.

        Args:
            username: The caller.
            theme: A checked theme.
        """
        if self.hosted(username, "PUT", theme)[0]:
            return
        with Session(self._engine) as session:
            lock_look(session, username)
            put_theme(session, username, theme)
            session.commit()

    def remove(self, username: str) -> None:
        """Delete the caller's theme; a missing theme is not an error.

        Args:
            username: The caller.
        """
        if self.hosted(username, "DELETE")[0]:
            return
        with Session(self._engine) as session:
            lock_look(session, username)
            row = session.get(AppThemePreferenceModel, username)
            if row is not None:
                session.delete(row)
                session.commit()


def create_app_theme_router(*, job_store: Any) -> APIRouter:
    """Build the custom theme routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the theme rows and
            the Mac app's hosted link.

    Returns:
        A router with the ``set_app_theme`` agent tool and the account routes.
    """
    router = APIRouter()
    slot = ThemeSlot(job_store)

    @router.post(
        "/agent/app-theme",
        operation_id="set_app_theme",
        summary="Set or remove the custom color theme of this app for the signed-in account",
        tags=["agent"],
    )
    def set_app_theme(req: AppThemeRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Derive, store and return a custom theme, or remove it.

        A new theme replaces the old one. Nothing changes when the theme is
        refused.

        Args:
            req: The anchor colors, or ``clear``.
            user: Authenticated caller.

        Returns:
            ``{"ok": True, "client_patch": {"custom_theme": ...}, "problems": [...]}``;
            ``custom_theme`` is ``None`` after a clear.

        Raises:
            DomainError: 422 ``agent_settings.invalid_value`` when a mode is
                missing or text reads under 3:1; ``field`` names the pair.
        """
        if req.clear:
            slot.remove(user.username)
            return {"ok": True, "client_patch": {"custom_theme": None}, "problems": []}
        try:
            derived = derive_theme(
                label=req.label,
                light=req.light.model_dump() if req.light else None,
                dark=req.dark.model_dump() if req.dark else None,
                roles=req.roles.model_dump() if req.roles else None,
                only=req.only,
                contrast_level=req.contrast,
            )
        except ThemeRefusedError as exc:
            raise DomainError("agent_settings.invalid_value", status=422, field=exc.field) from exc
        slot.write(user.username, derived.theme)
        return {"ok": True, "client_patch": {"custom_theme": derived.theme}, "problems": derived.problems}

    @router.get("/account/app-theme", summary="Read the caller's custom color theme")
    def get_app_theme(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the caller's custom theme.

        Args:
            user: Authenticated caller.

        Returns:
            ``{"custom_theme": ...}``, ``None`` when the app's own colors apply.
        """
        return {"custom_theme": slot.read(user.username)}

    @router.put("/account/app-theme", summary="Replace the caller's custom color theme")
    def put_app_theme(user: AuthenticatedUserDep, theme: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        """Store an already derived theme; a linked desktop app writes through this route.

        Args:
            user: Authenticated caller.
            theme: The derived theme, as ``set_app_theme`` returns it.

        Returns:
            ``{"custom_theme": ...}`` with the stored theme.

        Raises:
            DomainError: 422 ``agent_settings.invalid_value`` when the theme
                has an unknown variable, a bad color, or unreadable text.
        """
        clean = validate_stored_theme(theme)
        if clean is None:
            raise DomainError("agent_settings.invalid_value", status=422, field="custom_theme")
        slot.write(user.username, clean)
        return {"custom_theme": clean}

    @router.delete("/account/app-theme", summary="Remove the caller's custom color theme")
    def delete_app_theme(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Remove the custom theme, so the app's own colors apply again.

        Args:
            user: Authenticated caller.

        Returns:
            ``{"custom_theme": None}``.
        """
        slot.remove(user.username)
        return {"custom_theme": None}

    return router
