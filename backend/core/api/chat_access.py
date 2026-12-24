"""Access-control foundation for sharing agent chats.

The agent-chat twin of :mod:`core.api.dataset_access`. It reuses the
effective-role vocabulary of :mod:`core.api.sharing_access`, so a chat grants
the same tiers as an optimization run and a dataset. A chat's owner is the
``agent_conversations.username`` column.

A ``viewer`` can read a shared chat and fork it into a chat of their own. An
``editor`` can also open the real chat, rename it and send new turns in it;
the chat stays its owner's (see :func:`may_continue`).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..storage.models import AgentConversationModel, ChatShareGrantModel, ChatShareLinkModel
from .auth import AuthenticatedUser, is_admin
from .errors import DomainError
from .sharing_access import (
    GENERAL_ACCESS_ANYONE,
    LINK_ROLES,
    MEMBER_ROLES,
    ShareRole,
    _normalize_username,
    role_rank,
)


def get_active_link(session: Session, conversation_id: str, *, lock: bool = False) -> ChatShareLinkModel | None:
    """Return the chat's live (non-revoked) sharing row, if any.

    Args:
        session: Open DB session.
        conversation_id: Chat to look up.
        lock: Lock the row, for a caller that then writes it.

    Returns:
        The newest active :class:`ChatShareLinkModel`, or ``None``.
    """
    query = (
        select(ChatShareLinkModel)
        .where(
            ChatShareLinkModel.conversation_id == conversation_id,
            ChatShareLinkModel.revoked_at.is_(None),
        )
        .order_by(ChatShareLinkModel.created_at.desc())
    )
    return session.scalars(query.with_for_update() if lock else query).first()


def get_link_by_token(session: Session, token: str) -> ChatShareLinkModel | None:
    """Return the active sharing row for a public ``token``, if any.

    Args:
        session: Open DB session.
        token: The share token from a ``/chat/share/<token>`` URL.

    Returns:
        The active :class:`ChatShareLinkModel`, or ``None`` when the token is
        unknown or revoked.
    """
    return session.scalars(
        select(ChatShareLinkModel).where(
            ChatShareLinkModel.token == token,
            ChatShareLinkModel.revoked_at.is_(None),
        )
    ).first()


def list_grants(session: Session, conversation_id: str) -> list[ChatShareGrantModel]:
    """Return all member grants for a chat, ordered by username.

    Args:
        session: Open DB session.
        conversation_id: Chat whose grants are listed.

    Returns:
        The chat's :class:`ChatShareGrantModel` rows, possibly empty.
    """
    return list(
        session.scalars(
            select(ChatShareGrantModel)
            .where(ChatShareGrantModel.conversation_id == conversation_id)
            .order_by(ChatShareGrantModel.grantee_username)
        )
    )


def get_grant(
    session: Session, conversation_id: str, username: str, *, lock: bool = False
) -> ChatShareGrantModel | None:
    """Return one user's grant on a chat, if one exists.

    Args:
        session: Open DB session.
        conversation_id: Chat to look up.
        username: Grantee username (compared case-insensitively).
        lock: Lock the row, for a caller that then writes or deletes it. An
            account delete removes a grant without a lock on the chat.

    Returns:
        The matching :class:`ChatShareGrantModel`, or ``None``.
    """
    return session.get(
        ChatShareGrantModel,
        {"conversation_id": conversation_id, "grantee_username": _normalize_username(username)},
        populate_existing=lock,
        with_for_update=True if lock else None,
    )


def chat_owner(session: Session, conversation_id: str) -> str | None:
    """Return the normalized owner username of a chat.

    Args:
        session: Open DB session.
        conversation_id: Chat whose owner is resolved.

    Returns:
        The owner's lowercased username, or ``None`` when the chat is unknown.
    """
    owner = session.scalars(
        select(AgentConversationModel.username).where(AgentConversationModel.id == conversation_id)
    ).first()
    return _normalize_username(owner) if owner is not None else None


def resolve_effective_role(session: Session, conversation_id: str, user: AuthenticatedUser) -> ShareRole | None:
    """Resolve a caller's role on a chat from ownership, admin status and grants.

    Args:
        session: Open DB session.
        conversation_id: Chat to resolve access on.
        user: Authenticated caller.

    Returns:
        :attr:`ShareRole.owner` for the owner or an admin, the grant's role for
        an invited member, or ``None``.
    """
    owner = chat_owner(session, conversation_id)
    if owner is None:
        return None
    if owner == _normalize_username(user.username) or is_admin(user):
        return ShareRole.owner
    grant = get_grant(session, conversation_id, user.username)
    if grant is not None and grant.role in MEMBER_ROLES:
        return ShareRole(grant.role)
    return None


def resolve_share_access(session: Session, token: str, user: AuthenticatedUser) -> ShareRole | None:
    """Resolve the highest role a caller has on the chat behind ``token``.

    Args:
        session: Open DB session.
        token: The share token from the ``/chat/share/<token>`` URL.
        user: Authenticated caller.

    Returns:
        The caller's effective :class:`ShareRole`, or ``None`` when the token is
        invalid or no rule grants access.
    """
    link = get_link_by_token(session, token)
    if link is None:
        return None
    candidates: list[ShareRole] = []
    resolved = resolve_effective_role(session, link.conversation_id, user)
    if resolved is not None:
        candidates.append(resolved)
    if link.general_access == GENERAL_ACCESS_ANYONE and chat_owner(session, link.conversation_id) is not None:
        link_role = link.general_role if link.general_role in LINK_ROLES else ShareRole.viewer
        candidates.append(ShareRole(link_role))
    if not candidates:
        return None
    return max(candidates, key=role_rank)


def require_owner(session: Session, conversation_id: str, user: AuthenticatedUser) -> str | None:
    """Enforce that ``user`` may manage sharing for a chat.

    Args:
        session: Open DB session.
        conversation_id: Chat being managed.
        user: Authenticated caller.

    Returns:
        The chat owner's lowercased username.

    Raises:
        DomainError: 404 when the caller has no access; 403 when the caller is a
            member but not the owner or an admin.
    """
    role = resolve_effective_role(session, conversation_id, user)
    if role is None:
        raise DomainError("agent.conversation.not_found", status=404)
    if role != ShareRole.owner:
        raise DomainError("agent.conversation.forbidden", status=403)
    return chat_owner(session, conversation_id)


def may_continue(session: Session, row: AgentConversationModel, username: str) -> bool:
    """Return whether ``username`` may open, rename and send turns in a chat.

    Args:
        session: Open DB session.
        row: The chat.
        username: The caller's username.

    Returns:
        True for the chat's owner and for a member with the ``editor`` grant.
    """
    if row.username == username:
        return True
    grant = get_grant(session, row.id, username)
    return grant is not None and grant.role == ShareRole.editor.value
