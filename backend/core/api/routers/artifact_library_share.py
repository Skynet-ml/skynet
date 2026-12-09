"""Google-Drive-style sharing for library artifacts.

The artifact twin of :mod:`core.api.routers.dataset_share` and
:mod:`core.api.routers.share`. It uses the same tiers, link policies and
member grants, so every shared object in the app follows one model:

* ``GET    /artifact-library/{id}/sharing`` — current sharing config (owner).
* ``PUT    /artifact-library/{id}/sharing`` — set the general-access policy.
* ``POST   /artifact-library/{id}/sharing/members`` — add or replace a grant.
* ``PATCH  /artifact-library/{id}/sharing/members/{username}`` — change a role.
* ``DELETE /artifact-library/{id}/sharing/members/{username}`` — remove a grant.
* ``POST   /artifact-library/{id}/sharing/transfer`` — give ownership to a
  member; the previous owner becomes an editor.
* ``GET    /artifact-library/share/{token}`` — access-gated read of one entry.
* ``POST   /artifact-library/share/{token}/claim`` — redeem an ``anyone`` link.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...storage.artifacts import ArtifactLibraryStore, normalize_username
from ...storage.models import (
    ArtifactLibraryEntryModel,
    ArtifactLibraryShareGrantModel,
    ArtifactLibraryShareLinkModel,
)
from ..artifact_library_access import (
    entry_owner,
    get_active_link,
    get_grant,
    get_link_by_token,
    list_grants,
    require_role,
    resolve_share_access,
)
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..sharing_access import (
    GENERAL_ACCESS_ANYONE,
    GENERAL_ACCESS_RESTRICTED,
    LINK_GRANT_MARKER,
    LINK_ROLES,
    MEMBER_ROLES,
    ShareRole,
)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_GENERAL_ACCESS_VALUES = (GENERAL_ACCESS_RESTRICTED, GENERAL_ACCESS_ANYONE)
_LINK_ROLE_VALUES = tuple(sorted(LINK_ROLES))


# One invited member of a library artifact.
class ArtifactSharingMember(BaseModel):
    username: str
    role: str


# The owner's view of the sharing config of one library artifact.
class ArtifactSharingState(BaseModel):
    general_access: str
    general_role: str = "viewer"
    token: str | None = None
    share_path: str | None = None
    owner: str | None = None
    members: list[ArtifactSharingMember] = Field(default_factory=list)


# The body of ``PUT /artifact-library/{id}/sharing``.
class PutArtifactSharingRequest(BaseModel):
    general_access: str
    general_role: str | None = None


# The body of ``POST /artifact-library/{id}/sharing/members``.
class AddArtifactMemberRequest(BaseModel):
    username: str
    role: str


# The body of ``PATCH /artifact-library/{id}/sharing/members/{username}``.
class UpdateArtifactMemberRequest(BaseModel):
    role: str


# The body of ``POST /artifact-library/{id}/sharing/transfer``.
class TransferArtifactOwnershipRequest(BaseModel):
    username: str


# The answer of ``POST /artifact-library/share/{token}/claim``.
class ClaimArtifactResponse(BaseModel):
    entry_id: str
    role: str


def create_artifact_library_share_router(*, job_store) -> APIRouter:
    """Build the Google-Drive-style library artifact sharing router.

    Args:
        job_store: Storage backend whose ``engine`` holds the library tables.

    Returns:
        A FastAPI ``APIRouter`` with the owner-gated management routes and the
        access-gated link routes.
    """
    router = APIRouter()

    def _require_manage(session: Session, entry_id: str, user: AuthenticatedUser) -> str | None:
        """Make sure ``user`` may manage sharing of ``entry_id``, and return its owner.

        Args:
            session: Open DB session.
            entry_id: Library entry being managed.
            user: Authenticated caller.

        Returns:
            The owner's lowercased username.

        Raises:
            DomainError: 404 without access; 403 for a member who is not the owner.
        """
        require_role(session, entry_id, user, ShareRole.owner)
        return entry_owner(session, entry_id)

    def _sharing_state(session: Session, entry_id: str, owner: str | None) -> ArtifactSharingState:
        """Assemble the sharing config of one entry.

        Args:
            session: Open DB session.
            entry_id: Library entry to describe.
            owner: The owner username.

        Returns:
            The populated sharing config.
        """
        link = get_active_link(session, entry_id)
        token = link.token if link is not None else None
        return ArtifactSharingState(
            general_access=link.general_access if link is not None else GENERAL_ACCESS_RESTRICTED,
            general_role=link.general_role if link is not None else str(ShareRole.viewer),
            token=token,
            share_path=f"/artifacts/share/{token}" if token else None,
            owner=owner,
            members=[
                ArtifactSharingMember(username=g.grantee_username, role=g.role)
                for g in list_grants(session, entry_id)
                if g.created_by != LINK_GRANT_MARKER
            ],
        )

    def _ensure_link(session: Session, entry_id: str, created_by: str) -> ArtifactLibraryShareLinkModel:
        """Return the active link, and make one if none exists.

        Args:
            session: Open DB session (the caller commits).
            entry_id: Library entry the link belongs to.
            created_by: Username recorded as the link creator.

        Returns:
            The active link row.
        """
        # Lock the entry row first, so two concurrent calls (a double click)
        # cannot both see no link and mint two active links.
        session.execute(
            select(ArtifactLibraryEntryModel.id).where(ArtifactLibraryEntryModel.id == entry_id).with_for_update()
        )
        link = get_active_link(session, entry_id)
        if link is None:
            link = ArtifactLibraryShareLinkModel(
                token=secrets.token_urlsafe(24),
                entry_id=entry_id,
                created_by=created_by,
                created_at=datetime.now(UTC),
                general_access=GENERAL_ACCESS_RESTRICTED,
                general_role=str(ShareRole.viewer),
            )
            session.add(link)
        return link

    def _claim_role(
        session: Session, link: ArtifactLibraryShareLinkModel, entry: ArtifactLibraryEntryModel, username: str
    ) -> str | None:
        """Return the role that a claim of ``link`` gives ``username`` in the library.

        It reads the rule of :func:`claim_shared_entry` and writes nothing.

        Args:
            session: Open DB session.
            link: The active link.
            entry: The link's entry.
            username: The caller's normalized username.

        Returns:
            ``owner``, ``editor`` or ``viewer``, or None when the claim gives no access.
        """
        if (
            normalize_username(entry.username) != username
            and link.general_access == GENERAL_ACCESS_ANYONE
            and link.general_role in MEMBER_ROLES
        ):
            existing = get_grant(session, entry.id, username)
            if existing is None or existing.created_by == LINK_GRANT_MARKER:
                return link.general_role
        return ArtifactLibraryStore.entry_role(session, username, entry)

    def _sync_link_memberships(session: Session, entry_id: str, link: ArtifactLibraryShareLinkModel) -> None:
        """Align link memberships with the link's current policy.

        An ``anyone`` link moves every link membership to its current tier. A
        ``restricted`` link deletes them. Named invites stay. The caller commits.

        Args:
            session: Open DB session.
            entry_id: Library entry whose link memberships change.
            link: The updated active link row.
        """
        markers = session.scalars(
            select(ArtifactLibraryShareGrantModel).where(
                ArtifactLibraryShareGrantModel.entry_id == entry_id,
                ArtifactLibraryShareGrantModel.created_by == LINK_GRANT_MARKER,
            )
        )
        if link.general_access == GENERAL_ACCESS_ANYONE and link.general_role in MEMBER_ROLES:
            for grant in markers:
                grant.role = link.general_role
        else:
            for grant in markers:
                session.delete(grant)

    @router.get(
        "/artifact-library/{entry_id}/sharing",
        response_model=ArtifactSharingState,
        summary="Get the sharing config (general access + members) of a saved UI",
    )
    def get_sharing(entry_id: str, current_user: AuthenticatedUserDep) -> ArtifactSharingState:
        """Return the entry's sharing config to its owner.

        Args:
            entry_id: Library entry to inspect.
            current_user: Authenticated owner or admin.

        Returns:
            The current sharing config.
        """
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            return _sharing_state(session, entry_id, owner)

    @router.put(
        "/artifact-library/{entry_id}/sharing",
        response_model=ArtifactSharingState,
        summary="Set the general-access policy (restricted vs anyone-with-link)",
    )
    def put_sharing(
        entry_id: str, req: PutArtifactSharingRequest, current_user: AuthenticatedUserDep
    ) -> ArtifactSharingState:
        """Set the link policy and tier, and make a link if none exists.

        Args:
            entry_id: Library entry to update.
            req: The new ``general_access`` and optional ``general_role``.
            current_user: Authenticated owner or admin.

        Returns:
            The updated sharing config.

        Raises:
            DomainError: 400 when ``general_access`` or ``general_role`` is invalid.
        """
        if req.general_access not in _GENERAL_ACCESS_VALUES:
            raise DomainError("share.invalid_general_access", status=400, allowed=", ".join(_GENERAL_ACCESS_VALUES))
        if req.general_role is not None and req.general_role not in LINK_ROLES:
            raise DomainError(
                "share.invalid_role", status=400, role=req.general_role, allowed=", ".join(_LINK_ROLE_VALUES)
            )
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            link = _ensure_link(session, entry_id, current_user.username)
            link.general_access = req.general_access
            if req.general_role is not None:
                link.general_role = req.general_role
            _sync_link_memberships(session, entry_id, link)
            session.commit()
            return _sharing_state(session, entry_id, owner)

    @router.post(
        "/artifact-library/{entry_id}/sharing/members",
        response_model=ArtifactSharingState,
        summary="Invite a user (add or replace a member grant)",
    )
    def add_member(
        entry_id: str, req: AddArtifactMemberRequest, current_user: AuthenticatedUserDep
    ) -> ArtifactSharingState:
        """Add or replace a member grant on the entry.

        Args:
            entry_id: Library entry to share.
            req: The grantee ``username`` and tier ``role``.
            current_user: Authenticated owner or admin.

        Returns:
            The updated sharing config.

        Raises:
            DomainError: 400 for an invalid role or an invite to the owner.
        """
        if req.role not in MEMBER_ROLES:
            raise DomainError("share.invalid_role", status=400, role=req.role, allowed=", ".join(sorted(MEMBER_ROLES)))
        grantee = req.username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            if owner is not None and grantee == owner:
                raise DomainError("artifacts.share.cannot_grant_self", status=400)
            existing = get_grant(session, entry_id, grantee)
            if existing is not None:
                existing.role = req.role
                # A named invite no longer follows or ends with the link.
                existing.created_by = current_user.username
                existing.hidden_at = None
            else:
                session.add(
                    ArtifactLibraryShareGrantModel(
                        entry_id=entry_id,
                        grantee_username=grantee,
                        role=req.role,
                        created_by=current_user.username,
                        created_at=datetime.now(UTC),
                    )
                )
            session.commit()
            return _sharing_state(session, entry_id, owner)

    @router.patch(
        "/artifact-library/{entry_id}/sharing/members/{username}",
        response_model=ArtifactSharingState,
        summary="Change an existing member's role",
    )
    def update_member(
        entry_id: str,
        username: str,
        req: UpdateArtifactMemberRequest,
        current_user: AuthenticatedUserDep,
    ) -> ArtifactSharingState:
        """Change the tier of an existing member.

        Args:
            entry_id: Library entry to update.
            username: Grantee whose role changes.
            req: The new ``role``.
            current_user: Authenticated owner or admin.

        Returns:
            The updated sharing config.

        Raises:
            DomainError: 404 when the member has no grant; 400 for an invalid
                role or a change to the caller's own grant.
        """
        if req.role not in MEMBER_ROLES:
            raise DomainError("share.invalid_role", status=400, role=req.role, allowed=", ".join(sorted(MEMBER_ROLES)))
        grantee = username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            if grantee == current_user.username.strip().lower():
                raise DomainError("artifacts.share.cannot_modify_self", status=400)
            grant = get_grant(session, entry_id, grantee)
            if grant is None:
                raise DomainError("artifacts.share.member_not_found", status=404, username=grantee)
            grant.role = req.role
            session.commit()
            return _sharing_state(session, entry_id, owner)

    @router.delete(
        "/artifact-library/{entry_id}/sharing/members/{username}",
        response_model=ArtifactSharingState,
        summary="Remove a member's grant",
    )
    def remove_member(entry_id: str, username: str, current_user: AuthenticatedUserDep) -> ArtifactSharingState:
        """Remove a member's grant from the entry.

        Args:
            entry_id: Library entry to update.
            username: Grantee whose grant goes.
            current_user: Authenticated owner or admin.

        Returns:
            The updated sharing config.

        Raises:
            DomainError: 404 when the member has no grant; 400 for the caller's
                own grant.
        """
        grantee = username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            if grantee == current_user.username.strip().lower():
                raise DomainError("artifacts.share.cannot_modify_self", status=400)
            grant = get_grant(session, entry_id, grantee)
            if grant is None:
                raise DomainError("artifacts.share.member_not_found", status=404, username=grantee)
            session.delete(grant)
            session.commit()
            return _sharing_state(session, entry_id, owner)

    @router.post(
        "/artifact-library/{entry_id}/sharing/transfer",
        response_model=ArtifactSharingState,
        summary="Transfer ownership to an existing member (old owner becomes an editor)",
    )
    def transfer_ownership(
        entry_id: str, req: TransferArtifactOwnershipRequest, current_user: AuthenticatedUserDep
    ) -> ArtifactSharingState:
        """Give the entry to an existing member.

        The entry's ``username`` moves to the new owner, the new owner's grant
        goes, and the previous owner gets an ``editor`` grant.

        Args:
            entry_id: Library entry whose ownership moves.
            req: The new owner ``username`` (an existing member).
            current_user: Authenticated current owner or admin.

        Returns:
            The updated sharing config.

        Raises:
            DomainError: 400 for a transfer to the current owner; 404 when the
                target is not a member.
        """
        new_owner = req.username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _require_manage(session, entry_id, current_user)
            if owner is not None and new_owner == owner:
                raise DomainError("artifacts.share.cannot_grant_self", status=400)
            grant = get_grant(session, entry_id, new_owner)
            if grant is None:
                raise DomainError("artifacts.share.member_not_found", status=404, username=new_owner)
            row = session.get(ArtifactLibraryEntryModel, entry_id)
            if row is None:
                raise DomainError("artifacts.not_found", status=404)
            row.username = new_owner
            # A share accepted by email named its sender; the new owner did not receive it.
            row.shared_by = None
            session.delete(grant)
            if owner is not None:
                demoted = get_grant(session, entry_id, owner)
                if demoted is not None:
                    demoted.role = str(ShareRole.editor)
                else:
                    session.add(
                        ArtifactLibraryShareGrantModel(
                            entry_id=entry_id,
                            grantee_username=owner,
                            role=str(ShareRole.editor),
                            created_by=current_user.username,
                            created_at=datetime.now(UTC),
                        )
                    )
            session.commit()
            return _sharing_state(session, entry_id, new_owner)

    @router.get(
        "/artifact-library/share/{token}",
        summary="Access-gated summary of a shared UI (viewer+)",
    )
    def get_shared_entry(token: str, current_user: AuthenticatedUserDep) -> dict[str, Any]:
        """Return the summary of a shared entry to a signed-in caller.

        Args:
            token: The share token from the URL.
            current_user: Authenticated caller.

        Returns:
            ``{entry_id, role, owner, title, kind, latest_version, updated_at}``.
            ``role`` is the role that a claim of the link gives the caller.

        Raises:
            DomainError: 404 when the token is unknown or revoked, or the
                caller has no access; the same callers get 404 from the claim.
        """
        with Session(job_store.engine) as session:
            access = resolve_share_access(session, token, current_user)
            link = get_link_by_token(session, token) if access is not None else None
            row = session.get(ArtifactLibraryEntryModel, link.entry_id) if link is not None else None
            # The admin tier does not reach the library, so the summary uses
            # the claim's rule and not the share-access role.
            role = None
            if link is not None and row is not None:
                role = _claim_role(session, link, row, normalize_username(current_user.username))
            if role is None or row is None:
                raise DomainError("artifacts.share.not_found", status=404)
            return {
                "entry_id": row.id,
                "role": role,
                "owner": row.username,
                "title": row.title,
                "kind": row.kind,
                "latest_version": row.latest_version,
                "updated_at": row.updated_at,
            }

    @router.post(
        "/artifact-library/share/{token}/claim",
        response_model=ClaimArtifactResponse,
        summary="Redeem a share link: record a link membership and return the entry",
    )
    def claim_shared_entry(token: str, current_user: AuthenticatedUserDep) -> ClaimArtifactResponse:
        """Redeem a share link, so the entry lists in the caller's library.

        Under an ``anyone`` link the caller gets a link membership at the
        link's tier. It follows later link changes. A ``restricted`` link adds
        nothing: the caller must be the owner or a named member, else 404.
        An admin claims as any other account: the admin tier does not reach
        the library.

        Args:
            token: The share token from the URL.
            current_user: Authenticated caller.

        Returns:
            The target ``entry_id`` and the role the library applies to the
            caller (:meth:`ArtifactLibraryStore.entry_role`).

        Raises:
            DomainError: 404 when the token is unknown or revoked, the entry is
                gone, or the caller has no access.
        """
        with Session(job_store.engine) as session:
            role = resolve_share_access(session, token, current_user)
            link = get_link_by_token(session, token) if role is not None else None
            entry = session.get(ArtifactLibraryEntryModel, link.entry_id) if link is not None else None
            if role is None or link is None or entry is None:
                raise DomainError("artifacts.share.not_found", status=404)
            entry_id = link.entry_id
            username = normalize_username(current_user.username)
            if (
                normalize_username(entry.username) != username
                and link.general_access == GENERAL_ACCESS_ANYONE
                and link.general_role in MEMBER_ROLES
            ):
                existing = get_grant(session, entry_id, username)
                if existing is None:
                    session.add(
                        ArtifactLibraryShareGrantModel(
                            entry_id=entry_id,
                            grantee_username=username,
                            role=link.general_role,
                            created_by=LINK_GRANT_MARKER,
                            created_at=datetime.now(UTC),
                        )
                    )
                else:
                    if existing.created_by == LINK_GRANT_MARKER:
                        existing.role = link.general_role
                    # Opening the link again brings a hidden entry back.
                    existing.hidden_at = None
                session.commit()
            else:
                existing = get_grant(session, entry_id, current_user.username)
                if existing is not None and existing.hidden_at is not None:
                    existing.hidden_at = None
                    session.commit()
            # The library reads the owner or a member grant, never the link
            # tier or the admin tier, so the answer names that role.
            applied = ArtifactLibraryStore.entry_role(session, username, entry)
            if applied is None:
                raise DomainError("artifacts.share.not_found", status=404)
        return ClaimArtifactResponse(entry_id=entry_id, role=applied)

    return router
