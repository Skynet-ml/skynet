"""Google-Drive-style sharing for agent chats.

The chat twin of :mod:`core.api.routers.dataset_share`. A viewer reads a
shared chat and can fork it into a chat of their own. A named ``editor`` can
also open the real chat, rename it and send turns in it; the chat stays its
owner's. An "anyone with the link" link grants only ``viewer``. Routes:

* ``GET    /agent/conversations/{id}/sharing`` — current sharing config (owner).
* ``PUT    /agent/conversations/{id}/sharing`` — set the general-access policy.
* ``POST   /agent/conversations/{id}/sharing/members`` — add/replace a member grant.
* ``PATCH  /agent/conversations/{id}/sharing/members/{username}`` — change a role.
* ``DELETE /agent/conversations/{id}/sharing/members/{username}`` — remove a grant.
* ``POST   /agent/conversations/{id}/sharing/transfer`` — reassign ownership to
  an existing member (the previous owner is demoted to an editor).
* ``GET    /agent/share/{token}`` — access-gated read-only chat (viewer+).
* ``GET    /agent/share/{token}/media/{media_id}`` — one file of the shared chat.
* ``POST   /agent/share/{token}/fork`` — copy the shared chat into a new chat
  owned by the caller.
* ``GET    /agent/shared-with-me`` — the chats that others shared with the caller.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, defer

from ...local import chat_worktrees
from ...service_gateway.agents.attachment_sandbox import rewrite_paths, stop_chat_runner
from ...service_gateway.agents.chat_pull_requests import others_could_write
from ...service_gateway.agents.chat_storage_hold import PaidSnapshots
from ...service_gateway.agents.chat_workspace import drop_snapshots
from ...service_gateway.agents.late_helpers import stop_late_turns
from ...storage.models import (
    AgentCodeStateModel,
    AgentConversationModel,
    AgentMessageModel,
    AgentScratchFileModel,
    ChatMediaModel,
    ChatShareGrantModel,
    ChatShareLinkModel,
    ConversationEmbeddingModel,
)
from ...storage.tree_purge import purge_chats
from ...worker.chat_schedules import pause_shared_schedules
from ..auth import AuthenticatedUser, get_authenticated_user
from ..chat_access import (
    get_active_link,
    get_grant,
    get_link_by_token,
    list_grants,
    may_continue,
    require_owner,
    resolve_share_access,
)
from ..errors import DomainError
from ..sharing_access import (
    GENERAL_ACCESS_ANYONE,
    GENERAL_ACCESS_RESTRICTED,
    LINK_GRANT_MARKER,
    MEMBER_ROLES,
    ShareRole,
)
from ._chat_window import WITHOUT_TRAINING
from ._helpers import enforce_storage_quota
from .agent_history import (
    ACTIVITY_QUESTION,
    ConversationDetail,
    ConversationSummary,
    _fetch_previews,
    _fork_metadata,
    _forked_tool_calls,
    _media_ids,
    _named_tools,
    _public_stats,
    _row_to_summary,
    conversation_detail,
    ends_on_question,
    turn_may_run,
)
from .chat_media import copy_chat_media, load_media_data, media_response

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_GENERAL_ACCESS_VALUES = (GENERAL_ACCESS_RESTRICTED, GENERAL_ACCESS_ANYONE)
# An editor continues the owner's real chat, and only a named grant allows that
# (see ``may_continue``), so a chat link grants no more than ``viewer``.
_CHAT_LINK_ROLES = (str(ShareRole.viewer),)


def _shared_fork_metadata(meta: Any, held: dict[str, str], named: list[str]) -> dict[str, Any] | None:
    """Copy one row's ``router_metadata`` for another user's fork.

    Args:
        meta: The source row's ``router_metadata``.
        held: A map from each source file id to the fork's copy of it.
        named: The tools that the chat's text names in full; the other stored names go.

    Returns:
        The copy, or ``None`` when the source row has none.
    """
    copy = _fork_metadata(meta, held)
    if copy:
        copy.pop("tools_user", None)
    if copy and copy.get("cli_tools"):
        copy["cli_tools"] = [name for name in copy["cli_tools"] if name in named]
    return copy


def _drop_unnamed_connectors(session: Session, conversation_id: str) -> None:
    """Remove the old owner's account and costs, and the connector tools that the text does not name in full.

    Args:
        session: Open DB session; the caller commits.
        conversation_id: The chat that gets a new owner.
    """
    # A turn's late labels and stats replace the same whole value, so each row stays locked until the commit.
    msgs = session.scalars(
        select(AgentMessageModel)
        .where(AgentMessageModel.conversation_id == conversation_id)
        .order_by(AgentMessageModel.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    named = _named_tools(msgs, owner=None)

    def kept(names: list[str]) -> list[str]:
        """Keep the named tools and the tools that belong to no connector.

        Args:
            names: The stored tool names of one turn.

        Returns:
            The names that the new owner may see.
        """
        return [name for name in names if "__" not in name or name in named]

    for m in msgs:
        if m.allowed_tools:
            m.allowed_tools = kept(m.allowed_tools)
        meta = m.router_metadata
        if isinstance(meta, dict) and meta.get("cli_tools"):
            meta = {**meta, "cli_tools": kept(meta["cli_tools"])}
        if isinstance(meta, dict):
            meta = {key: value for key, value in meta.items() if key not in ("tools_user", "side_cents")}
            stats = meta.get("stats")
            if isinstance(stats, dict):
                meta["stats"] = _public_stats(stats)
            compaction = meta.get("compaction")
            if isinstance(compaction, dict) and "cents" in compaction:
                meta["compaction"] = {**compaction, "cents": None}
            m.router_metadata = meta


class ChatSharingMember(BaseModel):
    """One invited member of a chat (username + tier role)."""

    username: str
    role: str


class ChatSharingState(BaseModel):
    """Owner-facing sharing config for one agent chat."""

    general_access: str
    general_role: str = "viewer"
    token: str | None = None
    share_path: str | None = None
    owner: str | None = None
    members: list[ChatSharingMember] = Field(default_factory=list)


class PutChatSharingRequest(BaseModel):
    """Request body for ``PUT /agent/conversations/{id}/sharing``."""

    general_access: str
    general_role: str | None = None


class AddChatMemberRequest(BaseModel):
    """Request body for ``POST /agent/conversations/{id}/sharing/members``."""

    username: str
    role: str


class UpdateChatMemberRequest(BaseModel):
    """Request body for ``PATCH /agent/conversations/{id}/sharing/members/{username}``."""

    role: str


class TransferChatOwnershipRequest(BaseModel):
    """Request body for ``POST /agent/conversations/{id}/sharing/transfer``."""

    username: str


class SharedChatResponse(BaseModel):
    """Envelope for ``GET /agent/share/{token}``: the read-only chat and the caller's role."""

    conversation_id: str
    role: str
    owner: str | None = None
    conversation: ConversationDetail


class SharedChatItem(BaseModel):
    """One chat that another user shared with the caller."""

    token: str
    conversation_id: str
    title: str
    owner: str
    role: str
    updated_at: datetime


def create_chat_share_router(*, job_store) -> APIRouter:
    """Build the Google-Drive-style chat sharing router.

    Args:
        job_store: Storage backend whose ``engine`` holds the chat and chat-share tables.

    Returns:
        A FastAPI ``APIRouter`` with the owner-gated management routes and the
        access-gated read and fork routes.
    """
    router = APIRouter()

    def _sharing_state(session: Session, conversation_id: str, owner: str | None) -> ChatSharingState:
        """Assemble the current :class:`ChatSharingState` for a chat.

        Args:
            session: Open DB session.
            conversation_id: Chat to describe.
            owner: The chat owner username (shown to the manager).

        Returns:
            The populated :class:`ChatSharingState`.
        """
        link = get_active_link(session, conversation_id)
        token = link.token if link is not None else None
        return ChatSharingState(
            general_access=link.general_access if link is not None else GENERAL_ACCESS_RESTRICTED,
            general_role=link.general_role if link is not None else str(ShareRole.viewer),
            token=token,
            share_path=f"/chat/share/{token}" if token else None,
            owner=owner,
            members=[
                ChatSharingMember(username=g.grantee_username, role=g.role)
                for g in list_grants(session, conversation_id)
                if g.created_by != LINK_GRANT_MARKER
            ],
        )

    def _locked_owner(
        session: Session, conversation_id: str, user: AuthenticatedUser, *, full: bool = False
    ) -> str | None:
        """Check that the caller manages the chat, lock it for a sharing change, then check again.

        Two calls at once (a double click) then cannot mint two active links, and a
        call that waited for a delete or a transfer sees its result. The first check
        refuses a stranger without a wait, so the time of a 404 does not tell that
        the chat exists.

        Args:
            session: Open DB session.
            conversation_id: Chat to change.
            user: Authenticated caller.
            full: Take the full row lock, for a change that also purges the chat's data.

        Returns:
            The chat owner's username.
        """
        require_owner(session, conversation_id, user)
        session.execute(
            select(AgentConversationModel.id)
            .where(AgentConversationModel.id == conversation_id)
            .with_for_update(key_share=not full)
        )
        return require_owner(session, conversation_id, user)

    def _ensure_link(
        session: Session, conversation_id: str, created_by: str, *, lock: bool = False
    ) -> ChatShareLinkModel:
        """Return the active link, minting one if none exists; the caller holds the chat's lock.

        Args:
            session: Open DB session (caller commits).
            conversation_id: Chat the link belongs to.
            created_by: Username recorded as the link creator.
            lock: Lock the link, for a caller that then writes it. The account delete of
                the link's creator holds it while the image registry works, so a caller
                that only needs a link must not wait for it.

        Returns:
            The active :class:`ChatShareLinkModel`.
        """
        link = get_active_link(session, conversation_id, lock=lock)
        if link is None:
            link = ChatShareLinkModel(
                token=secrets.token_urlsafe(24),
                conversation_id=conversation_id,
                created_by=created_by,
                created_at=datetime.now(UTC),
                general_access=GENERAL_ACCESS_RESTRICTED,
                general_role=str(ShareRole.viewer),
            )
            session.add(link)
        return link

    def _mark_other_writer(session: Session, conversation_id: str, role: str) -> None:
        """Record for good that another person can write in the chat, when the role gives that.

        Args:
            session: The open session; the caller commits it.
            conversation_id: The chat.
            role: The role that the person gets.
        """
        if role == ShareRole.editor.value:
            # A direct write takes the chat's row before the grant's row, as a transfer does, so the two never deadlock.
            session.execute(
                update(AgentConversationModel)
                .where(AgentConversationModel.id == conversation_id)
                .values(had_other_writers=True)
            )

    def _check_member_role(role: str) -> None:
        """Reject a role that a member grant cannot hold.

        Args:
            role: The requested tier role.

        Raises:
            DomainError: 400 when ``role`` is not a member role.
        """
        if role not in MEMBER_ROLES:
            raise DomainError("share.invalid_role", status=400, role=role, allowed=", ".join(sorted(MEMBER_ROLES)))

    @router.get(
        "/agent/conversations/{conversation_id}/sharing",
        response_model=ChatSharingState,
        summary="Get the sharing config (general access + members) for a chat",
    )
    def get_sharing(conversation_id: str, current_user: AuthenticatedUserDep) -> ChatSharingState:
        """Return the chat's sharing config for its owner.

        Args:
            conversation_id: Chat to inspect.
            current_user: Authenticated owner/admin.

        Returns:
            The current :class:`ChatSharingState`.
        """
        with Session(job_store.engine) as session:
            owner = require_owner(session, conversation_id, current_user)
            return _sharing_state(session, conversation_id, owner)

    @router.put(
        "/agent/conversations/{conversation_id}/sharing",
        response_model=ChatSharingState,
        summary="Set the general-access policy (restricted vs anyone-with-link)",
    )
    def put_sharing(
        conversation_id: str, req: PutChatSharingRequest, current_user: AuthenticatedUserDep
    ) -> ChatSharingState:
        """Set the link's general-access policy and tier, minting a link if needed.

        Args:
            conversation_id: Chat to update.
            req: The new ``general_access`` policy and optional ``general_role``.
            current_user: Authenticated owner/admin.

        Returns:
            The updated :class:`ChatSharingState`.

        Raises:
            DomainError: 400 when ``general_access`` or ``general_role`` is invalid;
                a chat link may grant only ``viewer``.
        """
        if req.general_access not in _GENERAL_ACCESS_VALUES:
            raise DomainError("share.invalid_general_access", status=400, allowed=", ".join(_GENERAL_ACCESS_VALUES))
        if req.general_role is not None and req.general_role not in _CHAT_LINK_ROLES:
            raise DomainError(
                "share.invalid_role", status=400, role=req.general_role, allowed=", ".join(_CHAT_LINK_ROLES)
            )
        with Session(job_store.engine) as session:
            owner = _locked_owner(session, conversation_id, current_user)
            link = _ensure_link(session, conversation_id, current_user.username)
            same_role = req.general_role in (None, link.general_role)
            if link.general_access != req.general_access or not same_role:
                link = _ensure_link(session, conversation_id, current_user.username, lock=True)
                link.general_access = req.general_access
                if req.general_role is not None:
                    link.general_role = req.general_role
            session.commit()
            return _sharing_state(session, conversation_id, owner)

    @router.post(
        "/agent/conversations/{conversation_id}/sharing/members",
        response_model=ChatSharingState,
        summary="Invite a user (add or replace a member grant)",
    )
    def add_member(
        conversation_id: str, req: AddChatMemberRequest, current_user: AuthenticatedUserDep
    ) -> ChatSharingState:
        """Add or replace a member grant on the chat.

        Args:
            conversation_id: Chat to share.
            req: The grantee ``username`` and tier ``role``.
            current_user: Authenticated owner/admin.

        Returns:
            The updated :class:`ChatSharingState`.

        Raises:
            DomainError: 400 when the role is invalid or the grantee is the owner.
        """
        _check_member_role(req.role)
        grantee = req.username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _locked_owner(session, conversation_id, current_user)
            if owner is not None and grantee == owner:
                raise DomainError("chat.share.cannot_grant_self", status=400)
            if req.role == ShareRole.editor:
                pause_shared_schedules(session, conversation_id, datetime.now(UTC))
            _mark_other_writer(session, conversation_id, req.role)
            # A member opens the chat through its link, so an invite mints one.
            _ensure_link(session, conversation_id, current_user.username)
            existing = get_grant(session, conversation_id, grantee, lock=True)
            if existing is not None:
                existing.role = req.role
                existing.created_by = current_user.username
            else:
                session.add(
                    ChatShareGrantModel(
                        conversation_id=conversation_id,
                        grantee_username=grantee,
                        role=req.role,
                        created_by=current_user.username,
                        created_at=datetime.now(UTC),
                    )
                )
            session.commit()
            return _sharing_state(session, conversation_id, owner)

    @router.patch(
        "/agent/conversations/{conversation_id}/sharing/members/{username}",
        response_model=ChatSharingState,
        summary="Change an existing member's role",
    )
    def update_member(
        conversation_id: str,
        username: str,
        req: UpdateChatMemberRequest,
        current_user: AuthenticatedUserDep,
    ) -> ChatSharingState:
        """Change an existing member's tier role.

        Args:
            conversation_id: Chat to update.
            username: Grantee whose role changes.
            req: The new ``role``.
            current_user: Authenticated owner/admin.

        Returns:
            The updated :class:`ChatSharingState`.

        Raises:
            DomainError: 404 when the member has no grant; 400 when the role is
                invalid or the caller targets their own grant.
        """
        _check_member_role(req.role)
        grantee = username.strip().lower()
        with Session(job_store.engine) as session:
            owner = _locked_owner(session, conversation_id, current_user)
            if grantee == current_user.username.strip().lower():
                raise DomainError("chat.share.cannot_modify_self", status=400)
            if req.role == ShareRole.editor:
                pause_shared_schedules(session, conversation_id, datetime.now(UTC))
            grant = get_grant(session, conversation_id, grantee, lock=True)
            if grant is None:
                raise DomainError("chat.share.member_not_found", status=404, username=grantee)
            _mark_other_writer(session, conversation_id, req.role)
            grant.role = req.role
            session.commit()
            if req.role != ShareRole.editor.value:
                stop_late_turns(conversation_id, grantee)
            return _sharing_state(session, conversation_id, owner)

    @router.delete(
        "/agent/conversations/{conversation_id}/sharing/members/{username}",
        response_model=ChatSharingState,
        summary="Remove a member's grant",
    )
    def remove_member(conversation_id: str, username: str, current_user: AuthenticatedUserDep) -> ChatSharingState:
        """Remove a member's grant from the chat.

        Args:
            conversation_id: Chat to update.
            username: Grantee whose grant is removed.
            current_user: Authenticated owner/admin.

        Returns:
            The updated :class:`ChatSharingState`.

        Raises:
            DomainError: 404 when the member has no grant; 400 when the caller
                targets their own grant.
        """
        grantee = username.strip().lower()
        with Session(job_store.engine) as session:
            owner = require_owner(session, conversation_id, current_user)
            if grantee == current_user.username.strip().lower():
                raise DomainError("chat.share.cannot_modify_self", status=400)
            grant = get_grant(session, conversation_id, grantee, lock=True)
            if grant is None:
                raise DomainError("chat.share.member_not_found", status=404, username=grantee)
            session.delete(grant)
            session.commit()
            stop_late_turns(conversation_id, grantee)
            return _sharing_state(session, conversation_id, owner)

    @router.post(
        "/agent/conversations/{conversation_id}/sharing/transfer",
        response_model=ChatSharingState,
        summary="Transfer ownership to an existing member (old owner becomes an editor)",
    )
    def transfer_ownership(
        conversation_id: str, req: TransferChatOwnershipRequest, current_user: AuthenticatedUserDep
    ) -> ChatSharingState:
        """Hand a chat's ownership to an existing member.

        The chat's ``username`` moves to the new owner, the previous owner
        becomes an ``editor`` grant, and the new owner's grant is dropped.
        The previous owner's environment stays private: the transfer clears
        the repository or local-folder binding and the pane tabs, deletes
        the chat's scratch files and saved repository files with their
        sandbox images, removes the connector tools that the text does not
        name, and stops the chat's sandbox on the previous owner's account.

        Args:
            conversation_id: Chat whose ownership moves.
            req: The new owner ``username`` (an existing member).
            current_user: Authenticated current owner/admin.

        Returns:
            The updated :class:`ChatSharingState`.

        Raises:
            DomainError: 400 when transferring to the current owner; 404 when
                the target is not a member; 409 while a turn of the chat runs.
        """
        new_owner = req.username.strip().lower()
        with Session(job_store.engine) as session:
            # A turn reads the owner and marks the row ``working`` under this
            # same lock (generalist_agent._turn_owner). So the busy check below
            # sees every turn that read the old owner and whose heartbeat is
            # not stale, and a turn that starts later waits for the commit and
            # reads the new owner. Each running turn rewrites the mark at each
            # beat, and a turn that overlapped another one ends with a future
            # ``activity_at``, so an earlier end never clears a running turn.
            # purge_chats below needs the full lock; to raise a weaker one
            # could deadlock with a delete of the chat.
            owner = _locked_owner(session, conversation_id, current_user, full=True)
            if owner is not None and new_owner == owner:
                raise DomainError("chat.share.cannot_grant_self", status=400)
            pause_shared_schedules(session, conversation_id, datetime.now(UTC))
            grant = get_grant(session, conversation_id, new_owner, lock=True)
            if grant is None:
                raise DomainError("chat.share.member_not_found", status=404, username=new_owner)
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            # A running turn could write scratch files after the delete below.
            # A question also reads as not idle, but the turn that asked has ended.
            if turn_may_run(row):
                raise DomainError("chat.share.transfer_busy", status=409)
            previous_owner = row.username
            row.username = new_owner
            row.had_other_writers = True
            # The binding, the tabs, the scratch files and the script state are the old owner's
            # environment; the new owner's next turn must not load them.
            row.repo_provider = None
            row.repository = None
            row.repo_path = None
            row.repo_branch = None
            chat_worktrees.bind(session, conversation_id, previous_owner, None)
            row.environment_id = None
            row.extra_repositories = None
            row.pane_tabs = None
            session.execute(
                delete(AgentScratchFileModel).where(AgentScratchFileModel.conversation_id == conversation_id)
            )
            session.execute(delete(AgentCodeStateModel).where(AgentCodeStateModel.conversation_id == conversation_id))
            # An owner's own chat also matches a connector's tool by its short name.
            _drop_unnamed_connectors(session, conversation_id)
            _, _, snapshots = purge_chats(session, [conversation_id])
            # The history search filters on this copy of the owner.
            session.execute(
                update(ConversationEmbeddingModel)
                .where(ConversationEmbeddingModel.conversation_id == conversation_id)
                .values(username=new_owner)
            )
            session.delete(grant)
            if owner is not None:
                session.add(
                    ChatShareGrantModel(
                        conversation_id=conversation_id,
                        grantee_username=owner,
                        role=str(ShareRole.editor),
                        created_by=current_user.username,
                        created_at=datetime.now(UTC),
                    )
                )
            session.commit()
            # The cached sandbox holds the old owner's files. It stops only
            # after the commit, so a failed transfer keeps the old owner's box.
            # A new owner's turn that runs before this stop closes the old box
            # and caches its own, which this stop leaves running.
            stop_chat_runner(conversation_id, previous_owner)
            # Another API task stops its own ones at their next store, which reads the owner again.
            stop_late_turns(conversation_id, previous_owner)
            drop_snapshots(snapshots, PaidSnapshots(job_store.engine, previous_owner))
            return _sharing_state(session, conversation_id, new_owner)

    def _shared_row(session: Session, token: str, user: AuthenticatedUser) -> tuple[AgentConversationModel, ShareRole]:
        """Resolve a share token to its chat row and the caller's role.

        Args:
            session: Open DB session.
            token: The share token from the URL.
            user: Authenticated caller.

        Returns:
            The chat row and the caller's effective role.

        Raises:
            DomainError: 404 when the token is unknown or revoked, the chat is
                gone, or the caller has no access.
        """
        role = resolve_share_access(session, token, user)
        link = get_link_by_token(session, token)
        row = session.get(AgentConversationModel, link.conversation_id) if link is not None else None
        if role is None or row is None:
            raise DomainError("chat.share.not_found", status=404)
        return row, role

    @router.get(
        "/agent/share/{token}",
        response_model=SharedChatResponse,
        summary="Access-gated read-only view of a shared chat (viewer+)",
    )
    def get_shared_chat(token: str, current_user: AuthenticatedUserDep) -> SharedChatResponse:
        """Return the shared chat's turns for a read-only view.

        The owner's workspace binding, environment and pane tabs stay private. The reported
        role is ``owner`` or ``editor`` only when the caller may open the real
        chat (:func:`may_continue`); an admin or a link visitor gets ``viewer``,
        so the page shows the read-only view and not a chat that answers 403.

        Args:
            token: The share token from the URL.
            current_user: Authenticated caller.

        Returns:
            The :class:`SharedChatResponse`.
        """
        with Session(job_store.engine) as session:
            row, _access = _shared_row(session, token, current_user)
            if row.username == current_user.username:
                role = ShareRole.owner
            elif may_continue(session, row, current_user.username):
                role = ShareRole.editor
            else:
                role = ShareRole.viewer
            detail = conversation_detail(session, row, reader=None, own=role is ShareRole.owner)
            return SharedChatResponse(
                conversation_id=row.id, role=role.value, owner=row.username.strip().lower(), conversation=detail
            )

    @router.get(
        "/agent/share/{token}/media/{media_id}",
        summary="Read one file of a shared chat (viewer+)",
    )
    def read_shared_media(token: str, media_id: str, current_user: AuthenticatedUserDep) -> Response:
        """Return the bytes of one file that the shared chat holds.

        Args:
            token: The share token from the URL.
            media_id: The file id that a turn of the chat names.
            current_user: Authenticated caller.

        Returns:
            The file bytes with the sniffed content type.

        Raises:
            HTTPException: 404 when the chat does not hold the file.
        """
        with Session(job_store.engine) as session:
            chat, _role = _shared_row(session, token, current_user)
            row = session.scalars(
                select(ChatMediaModel)
                .options(defer(ChatMediaModel.data))
                .where(ChatMediaModel.id == media_id, ChatMediaModel.conversation_id == chat.id)
            ).first()
            if row is None:
                raise HTTPException(status_code=404, detail="Attachment not found.")
            session.expunge(row)
        data = load_media_data(job_store.engine, [row.id]).get(row.id)
        if data is None:
            raise HTTPException(status_code=404, detail="Attachment not found.")
        return media_response(row, data)

    @router.post(
        "/agent/share/{token}/fork",
        response_model=ConversationSummary,
        summary="Copy a shared chat into a new chat owned by the caller",
    )
    def fork_shared_chat(token: str, current_user: AuthenticatedUserDep) -> ConversationSummary:
        """Copy every turn of a shared chat into a new chat.

        The copy drops the owner's repository binding and the owner's scratch
        files, which the shared view does not show. It gets its own copies of
        the files that the turns attach, which the caller owns.

        Args:
            token: The share token from the URL.
            current_user: Authenticated caller; becomes the copy's owner.

        Returns:
            The new chat projected as ``ConversationSummary``.

        Raises:
            DomainError: 409 ``user.storage.quota_exceeded`` when the file
                copies would go over the caller's storage quota.
        """
        with Session(job_store.engine) as session:
            source, _role = _shared_row(session, token, current_user)
            msgs = session.scalars(
                select(AgentMessageModel)
                .options(*WITHOUT_TRAINING)
                .where(AgentMessageModel.conversation_id == source.id)
                .order_by(AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
            ).all()
            media_ids = [media_id for m in msgs for media_id in _media_ids(m)]
            # The quota measure sweeps in its own transaction, so it runs
            # before the fork writes anything.
            copied = sum(
                session.scalars(
                    select(ChatMediaModel.byte_size).where(
                        ChatMediaModel.id.in_(media_ids), ChatMediaModel.conversation_id == source.id
                    )
                )
            )
            if copied:
                enforce_storage_quota(job_store, current_user.username, copied)
            now = datetime.now(UTC)
            row = AgentConversationModel(
                id=str(uuid4()),
                username=current_user.username,
                title=source.title,
                pinned=False,
                archived_at=None,
                had_other_writers=source.username != current_user.username or others_could_write(session, source.id),
                had_variables=source.had_variables,
                # The app shows the question of a last copied reply that asks one.
                activity=ACTIVITY_QUESTION if msgs and ends_on_question(msgs[-1].role, msgs[-1].tool_calls) else None,
                created_at=now,
                updated_at=now,
                last_seen_at=now,
            )
            session.add(row)
            session.flush()
            held = copy_chat_media(session, source.id, media_ids, current_user.username, row.id)
            # The copy's owner must not learn the source owner's connectors from the stored tool lists.
            named = _named_tools(msgs, owner=None)
            session.add_all(
                AgentMessageModel(
                    conversation_id=row.id,
                    role=m.role,
                    content=rewrite_paths(m.content, held),
                    tool_calls=calls,
                    model=m.model,
                    router_metadata=_shared_fork_metadata(m.router_metadata, held, named),
                    created_at=m.created_at,
                )
                for m, calls in zip(msgs, _forked_tool_calls(source.id, msgs, held), strict=True)
            )
            session.commit()
            session.refresh(row)
            return _row_to_summary(row, _fetch_previews(session, [row.id]).get(row.id), current_user.username)

    @router.get(
        "/agent/shared-with-me",
        response_model=list[SharedChatItem],
        summary="List the chats that other users shared with the caller",
    )
    def list_shared_chats(current_user: AuthenticatedUserDep) -> list[SharedChatItem]:
        """List the chats that name the caller in a member grant, newest first.

        Args:
            current_user: Authenticated caller.

        Returns:
            One item for each shared chat that has a live link; a chat with
            more than one live link appears once.
        """
        with Session(job_store.engine) as session:
            rows = session.execute(
                select(ChatShareLinkModel.token, AgentConversationModel, ChatShareGrantModel.role)
                .join(ChatShareGrantModel, ChatShareGrantModel.conversation_id == ChatShareLinkModel.conversation_id)
                .join(AgentConversationModel, AgentConversationModel.id == ChatShareLinkModel.conversation_id)
                .where(
                    ChatShareGrantModel.grantee_username == current_user.username.strip().lower(),
                    ChatShareGrantModel.role.in_(MEMBER_ROLES),
                    ChatShareLinkModel.revoked_at.is_(None),
                )
                # The newest live link wins when a chat has two.
                .order_by(AgentConversationModel.updated_at.desc(), ChatShareLinkModel.created_at.desc())
            ).all()
            items: dict[str, SharedChatItem] = {}
            for token, chat, role in rows:
                items.setdefault(
                    chat.id,
                    SharedChatItem(
                        token=token,
                        conversation_id=chat.id,
                        title=chat.title,
                        owner=chat.username.strip().lower(),
                        role=role,
                        updated_at=chat.updated_at,
                    ),
                )
            return list(items.values())

    return router
