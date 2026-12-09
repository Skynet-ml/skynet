"""Access control for sharing library artifacts.

The artifact-library twin of :mod:`core.api.dataset_access`. It reuses the
role vocabulary of :mod:`core.api.sharing_access`, so an artifact grants the
same tiers as an optimization and a dataset:

* ``viewer`` — open the artifact; Save makes the caller's own copy.
* ``editor`` — viewer + save new versions into the owner's entry.
* ``owner`` — editor + rename + delete + manage sharing + transfer.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..storage.artifacts import ArtifactLibraryStore
from ..storage.models import (
    ArtifactLibraryEntryModel,
    ArtifactLibraryShareGrantModel,
    ArtifactLibraryShareLinkModel,
)
from .auth import AuthenticatedUser, is_admin
from .errors import DomainError
from .sharing_access import GENERAL_ACCESS_ANYONE, LINK_ROLES, ShareRole, _normalize_username, role_rank


def get_active_link(session: Session, entry_id: str) -> ArtifactLibraryShareLinkModel | None:
    """Return the entry's live (not revoked) share link, if any.

    Args:
        session: Open DB session.
        entry_id: Library entry to look up.

    Returns:
        The newest active link row, or ``None``.
    """
    return session.scalars(
        select(ArtifactLibraryShareLinkModel)
        .where(
            ArtifactLibraryShareLinkModel.entry_id == entry_id,
            ArtifactLibraryShareLinkModel.revoked_at.is_(None),
        )
        .order_by(ArtifactLibraryShareLinkModel.created_at.desc())
    ).first()


def get_link_by_token(session: Session, token: str) -> ArtifactLibraryShareLinkModel | None:
    """Return the active share link for a public ``token``, if any.

    Args:
        session: Open DB session.
        token: The token from an ``/artifacts/share/<token>`` URL.

    Returns:
        The active link row, or ``None`` when the token is unknown or revoked.
    """
    return session.scalars(
        select(ArtifactLibraryShareLinkModel).where(
            ArtifactLibraryShareLinkModel.token == token,
            ArtifactLibraryShareLinkModel.revoked_at.is_(None),
        )
    ).first()


def list_grants(session: Session, entry_id: str) -> list[ArtifactLibraryShareGrantModel]:
    """Return all member grants of an entry, ordered by username.

    Args:
        session: Open DB session.
        entry_id: Library entry whose grants are listed.

    Returns:
        The grant rows, possibly empty.
    """
    return list(
        session.scalars(
            select(ArtifactLibraryShareGrantModel)
            .where(ArtifactLibraryShareGrantModel.entry_id == entry_id)
            .order_by(ArtifactLibraryShareGrantModel.grantee_username)
        )
    )


def get_grant(session: Session, entry_id: str, username: str) -> ArtifactLibraryShareGrantModel | None:
    """Return one user's grant on an entry, if it exists.

    Args:
        session: Open DB session.
        entry_id: Library entry to look up.
        username: Grantee username (compared case-insensitively).

    Returns:
        The grant row, or ``None``.
    """
    return session.get(ArtifactLibraryShareGrantModel, (entry_id, _normalize_username(username)))


def entry_owner(session: Session, entry_id: str) -> str | None:
    """Return the normalized owner username of an entry.

    Args:
        session: Open DB session.
        entry_id: Library entry whose owner is resolved.

    Returns:
        The owner's lowercased username, or ``None`` when the entry is unknown.
    """
    row = session.get(ArtifactLibraryEntryModel, entry_id)
    return _normalize_username(row.username) if row is not None else None


def resolve_effective_role(session: Session, entry_id: str, user: AuthenticatedUser) -> ShareRole | None:
    """Resolve a signed-in caller's role on an entry, without a token.

    Args:
        session: Open DB session.
        entry_id: Library entry to resolve access on.
        user: Authenticated caller.

    Returns:
        ``owner`` for the owner or an admin, the grant's role for a member, or
        ``None`` without access.
    """
    row = session.get(ArtifactLibraryEntryModel, entry_id)
    if row is None:
        return None
    if is_admin(user):
        return ShareRole.owner
    role = ArtifactLibraryStore.entry_role(session, user.username, row)
    return ShareRole(role) if role is not None else None


def resolve_share_access(session: Session, token: str, user: AuthenticatedUser) -> ShareRole | None:
    """Resolve the role a caller has on a shared entry through its link.

    The caller gets the highest tier of their own role and, under an
    ``anyone`` link, the link's ``general_role``. Access needs a signed-in
    caller, so a bare URL never gives access on its own.

    Args:
        session: Open DB session.
        token: The token from the ``/artifacts/share/<token>`` URL.
        user: Authenticated caller.

    Returns:
        The caller's effective role, or ``None`` when the token is invalid or
        the caller has no access.
    """
    link = get_link_by_token(session, token)
    if link is None:
        return None
    candidates: list[ShareRole] = []
    resolved = resolve_effective_role(session, link.entry_id, user)
    if resolved is not None:
        candidates.append(resolved)
    if link.general_access == GENERAL_ACCESS_ANYONE:
        link_role = link.general_role if link.general_role in LINK_ROLES else ShareRole.viewer
        candidates.append(ShareRole(link_role))
    if not candidates:
        return None
    return max(candidates, key=role_rank)


def require_role(session: Session, entry_id: str, user: AuthenticatedUser, minimum: ShareRole) -> ShareRole:
    """Resolve and enforce a minimum role on an entry.

    A caller with no access gets 404, so the entry's existence never leaks. A
    caller with a lower tier than ``minimum`` gets 403.

    Args:
        session: Open DB session.
        entry_id: Library entry being acted on.
        user: Authenticated caller.
        minimum: Lowest role the route requires.

    Returns:
        The caller's effective role (at least ``minimum``).

    Raises:
        DomainError: 404 without access; 403 when the tier is too low.
    """
    role = resolve_effective_role(session, entry_id, user)
    if role is None:
        raise DomainError("artifacts.not_found", status=404)
    if role_rank(role) < role_rank(minimum):
        raise DomainError("artifacts.forbidden", status=403)
    return role
