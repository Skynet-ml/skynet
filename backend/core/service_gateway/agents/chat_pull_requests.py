"""The pull requests that a web chat opened, and the user's choice to follow them up (SKY-1409).

Follow-up is off until the user turns it on. Then the server gives failed
checks and review comments to the agent, and the agent may push fixes to that
one branch. ``worker/pull_request_follow_up`` reads GitHub and starts the turns.

In the Mac app the agent of a local chat watches a pull request with the same
rows, through ``pull_request_watch``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ...config import settings
from ...connectors.github import PROVIDER
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    ChatPullRequestModel,
    ChatShareGrantModel,
)

if TYPE_CHECKING:
    from ...connectors.github_follow_up import WatchedPull
    from ...connectors.github_publish import PublishedChange
    from .chat_repo_publish import PreparedChange

logger = logging.getLogger(__name__)

CHECK_INTERVAL = timedelta(minutes=2)
# A fix that fails the same check again would go on until the wallet is empty.
MAX_FOLLOW_UP_TURNS = 5


@dataclass(frozen=True)
class FollowedPull:
    """One pull request with follow-up on, as the last read of the database found it."""

    id: str
    username: str
    conversation_id: str
    repository: str
    ref: str
    commit: str
    number: int
    branch: str
    head_sha: str
    seen: frozenset[str]
    options: dict[str, Any]
    # The chat's newest message at that read, and the message of the turn that started from it.
    last_message: int = 0
    message: str = ""


def record_pull_request(engine: Any, change: PreparedChange, pull: PublishedChange, head_sha: str) -> None:
    """Remember a pull request that the chat opened. A failure is only logged, because the pull request is there.

    Args:
        engine: The SQLAlchemy engine.
        change: The change that the user approved.
        pull: The pull request.
        head_sha: The commit that Skynet pushed to its branch.
    """
    try:
        with Session(engine) as session:
            row = session.scalars(
                select(ChatPullRequestModel).where(
                    ChatPullRequestModel.conversation_id == change.conversation_id,
                    ChatPullRequestModel.repository == change.repository,
                    ChatPullRequestModel.number == pull.number,
                )
            ).first()
            if row is None:
                session.add(
                    ChatPullRequestModel(
                        id=str(uuid4()),
                        conversation_id=change.conversation_id,
                        repository=change.repository,
                        ref=change.ref,
                        commit=change.commit,
                        number=pull.number,
                        url=pull.url,
                        branch=change.branch,
                        base=change.base,
                        head_sha=head_sha,
                    )
                )
            else:
                row.head_sha = head_sha
            session.commit()
    except SQLAlchemyError as error:
        logger.warning("Could not remember a chat's pull request: %s", type(error).__name__)


def others_could_write(session: Session, conversation_id: str) -> bool:
    """Tell whether another person can write in the chat, or could at any time before.

    That person's messages stay in the chat, and would steer pushes that only the owner approved.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        True for a chat that has or had another writer.
    """
    if session.scalar(
        select(AgentConversationModel.had_other_writers).where(AgentConversationModel.id == conversation_id)
    ):
        return True
    editor = select(ChatShareGrantModel.grantee_username).where(
        ChatShareGrantModel.conversation_id == conversation_id, ChatShareGrantModel.role == "editor"
    )
    return session.scalars(editor.limit(1)).first() is not None


def watch(engine: Any, conversation_id: str, pull: WatchedPull, options: dict[str, Any]) -> bool:
    """Watch a pull request for a local chat from now on; what GitHub lists on it already wakes nobody.

    A conflict that GitHub still works out is not listed, so it wakes the agent when GitHub knows it. The agent
    could not handle it before: the tool told it ``None``.

    Args:
        engine: The SQLAlchemy engine.
        conversation_id: The chat.
        pull: The pull request as GitHub has it now.
        options: The model, the effort, the language and the permission mode of the turns.

    Returns:
        False when the chat is gone, or another person can write in it.
    """
    with Session(engine) as session:
        # Locked, so two calls of one chat never add the same row twice.
        chat = session.get(AgentConversationModel, conversation_id, with_for_update=True)
        if chat is None or others_could_write(session, conversation_id):
            return False
        row = session.scalars(
            select(ChatPullRequestModel).where(
                ChatPullRequestModel.conversation_id == conversation_id,
                ChatPullRequestModel.repository == pull.repository,
                ChatPullRequestModel.number == pull.number,
            )
        ).first()
        if row is None:
            # The chat's own folder is the copy, so there is no stored one to name.
            row = ChatPullRequestModel(
                id=str(uuid4()),
                conversation_id=conversation_id,
                repository=pull.repository,
                ref="",
                commit="",
                number=pull.number,
            )
            session.add(row)
        row.url, row.branch, row.base, row.head_sha = pull.url, pull.branch, pull.base, pull.head_sha
        row.seen = sorted(event.key for event in pull.events)
        turn_on(session, row, options)
        session.commit()
    return True


def unwatch(engine: Any, conversation_id: str, repository: str, number: int) -> bool:
    """Stop the watch of a local chat's pull request.

    Args:
        engine: The SQLAlchemy engine.
        conversation_id: The chat.
        repository: ``owner/name``, in any case.
        number: The pull request.

    Returns:
        False when the chat did not watch it.
    """
    with Session(engine) as session:
        stopped = session.execute(
            update(ChatPullRequestModel)
            .where(
                ChatPullRequestModel.conversation_id == conversation_id,
                func.lower(ChatPullRequestModel.repository) == repository.lower(),
                ChatPullRequestModel.number == number,
                ChatPullRequestModel.follow_up.is_(True),
            )
            .values(follow_up=False, stopped=None)
            .returning(ChatPullRequestModel.id)
        ).first()
        session.commit()
        return stopped is not None


def turn_on(session: Session, row: ChatPullRequestModel, options: dict[str, Any]) -> None:
    """Follow a pull request up from now on, on the web in place of the chat's other one in the same repository.

    A web chat has one copy of a repository, so its edits can belong to one pull request only. A local agent
    works with the user's own ``git``, on as many branches as it needs.

    Args:
        session: The open session; the caller commits it.
        row: The pull request.
        options: The model, the effort and the language of the follow-up turns, and a local chat's permission mode.
    """
    if not settings.local_mode:
        session.execute(
            update(ChatPullRequestModel)
            .where(
                ChatPullRequestModel.conversation_id == row.conversation_id,
                ChatPullRequestModel.repository == row.repository,
                ChatPullRequestModel.id != row.id,
            )
            .values(follow_up=False)
        )
    row.follow_up = True
    row.stopped = None
    row.turns = 0
    row.options = options
    row.next_check_at = datetime.now(UTC)


def due_pulls(engine: Any, now: datetime, limit: int) -> list[str]:
    """List the pull requests whose next check is due, the oldest first.

    Args:
        engine: The SQLAlchemy engine.
        now: The current time.
        limit: The most to return.

    Returns:
        Their ids.
    """
    with Session(engine) as session:
        return list(
            session.scalars(
                select(ChatPullRequestModel.id)
                .where(ChatPullRequestModel.follow_up.is_(True), ChatPullRequestModel.next_check_at <= now)
                .order_by(ChatPullRequestModel.next_check_at)
                .limit(limit)
            )
        )


def _holds(chat: AgentConversationModel, row: ChatPullRequestModel) -> bool:
    """Tell whether the chat still works on the repository and branch that the pull request came from.

    Args:
        chat: The chat.
        row: The pull request.

    Returns:
        False when the user chose another repository or branch.
    """
    chosen = [{"repository": chat.repository, "repo_branch": chat.repo_branch}, *(chat.extra_repositories or [])]
    return chat.repo_provider == PROVIDER and any(
        str(item["repository"] or "").lower() == row.repository.lower() and (item.get("repo_branch") or "") == row.ref
        for item in chosen
    )


def take_check(
    engine: Any, pull_id: str, now: datetime, busy: Callable[[AgentConversationModel], bool]
) -> FollowedPull | None:
    """Take one due check, so no other server makes it too, and stop a follow-up that the chat no longer allows.

    Args:
        engine: The SQLAlchemy engine.
        pull_id: The pull request.
        now: The current time.
        busy: Tells whether a turn of the chat may run; then a later check reads GitHub.

    Returns:
        The pull request to check, or None when there is nothing to do.
    """
    with Session(engine) as session:
        # Read before ``busy``: a turn that starts later stores a newer message.
        last_message = session.scalar(
            select(func.max(AgentMessageModel.id))
            .join(ChatPullRequestModel, ChatPullRequestModel.conversation_id == AgentMessageModel.conversation_id)
            .where(ChatPullRequestModel.id == pull_id)
        )
        # One statement decides: with two servers only one of them changes the row.
        taken = session.execute(
            update(ChatPullRequestModel)
            .where(
                ChatPullRequestModel.id == pull_id,
                ChatPullRequestModel.follow_up.is_(True),
                ChatPullRequestModel.next_check_at <= now,
            )
            .values(next_check_at=now + CHECK_INTERVAL)
            .returning(ChatPullRequestModel.id)
        ).first()
        session.commit()
        if taken is None:
            return None
        row = session.get(ChatPullRequestModel, pull_id)
        chat = session.get(AgentConversationModel, row.conversation_id) if row is not None else None
        if row is None or chat is None:
            return None
        reason = None
        if others_could_write(session, chat.id):
            reason = "shared"
        # A local chat works in a folder of the Mac, and its agent named the pull request itself.
        elif not settings.local_mode and not _holds(chat, row):
            reason = "workspace"
        if reason is not None:
            row.follow_up, row.stopped = False, reason
            session.commit()
            return None
        if busy(chat):
            return None
        return FollowedPull(
            id=row.id,
            username=chat.username,
            conversation_id=chat.id,
            repository=row.repository,
            ref=row.ref,
            commit=row.commit,
            number=row.number,
            branch=row.branch,
            head_sha=row.head_sha,
            seen=frozenset(row.seen),
            options=dict(row.options),
            last_message=last_message or 0,
        )


def stop(engine: Any, pull: FollowedPull, reason: str) -> None:
    """Turn a follow-up off and keep the reason for the user.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request as the check read it. A ``moved`` one stays on when Skynet itself pushed
            to it since then.
        reason: Why, as the app names it.
    """
    with Session(engine) as session:
        change = (
            update(ChatPullRequestModel)
            .where(ChatPullRequestModel.id == pull.id, ChatPullRequestModel.follow_up.is_(True))
            .values(follow_up=False, stopped=reason)
        )
        if reason == "moved":
            change = change.where(ChatPullRequestModel.head_sha == pull.head_sha)
        session.execute(change)
        session.commit()


def take_events(
    engine: Any,
    pull: FollowedPull,
    visible: Iterable[str],
    keys: Iterable[str],
    *,
    turn: bool,
    notice: str | None = None,
) -> frozenset[str]:
    """Mark events as used before their turn starts, so the same event never starts two turns.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request.
        visible: The keys of all events that GitHub lists now. An older one cannot come back, so it is forgotten.
        keys: The events to mark.
        turn: Whether they start a turn, which counts against the limit.
        notice: What the owner reads about new events that start no turn; follow-up stays on.

    Returns:
        The events that nobody used before; empty when follow-up is off or its turns are used up.
    """
    with Session(engine) as session:
        row = session.get(ChatPullRequestModel, pull.id, with_for_update=True)
        if row is None or not row.follow_up:
            return frozenset()
        seen = set(row.seen)
        new = frozenset(keys) - seen
        if turn and new:
            if row.turns >= MAX_FOLLOW_UP_TURNS:
                row.follow_up, row.stopped = False, "limit"
                session.commit()
                return frozenset()
            row.turns += 1
        if notice and new:
            row.stopped = notice
        row.seen = sorted((seen | new) & {*visible, *new})
        session.commit()
        return new


def give_back(engine: Any, pull: FollowedPull, keys: Iterable[str]) -> None:
    """Take back the marks of events whose turn did not start, so a later check starts it.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request.
        keys: The marked events.
    """
    with Session(engine) as session:
        row = session.get(ChatPullRequestModel, pull.id, with_for_update=True)
        if row is not None:
            row.seen = sorted(set(row.seen) - set(keys))
            row.turns = max(0, row.turns - 1)
            session.commit()


def _allowed(session: Session, pull: FollowedPull) -> ChatPullRequestModel | None:
    """Read the pull request when its chat still belongs to the user alone.

    Args:
        session: The open session.
        pull: The pull request of the turn.

    Returns:
        The row, or None when it or the chat is gone, or the chat has another owner or an editor now.
    """
    row = session.get(ChatPullRequestModel, pull.id)
    chat = session.get(AgentConversationModel, pull.conversation_id)
    if row is None or chat is None or chat.username != pull.username or others_could_write(session, chat.id):
        return None
    return row


def approved_head(engine: Any, pull: FollowedPull) -> str | None:
    """Tell whether the user's approval for a push still holds.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request of the turn.

    Returns:
        The commit that Skynet pushed last to the branch, or None when follow-up is off, the chat is gone,
        or it has another owner or an editor now.
    """
    with Session(engine) as session:
        row = _allowed(session, pull)
        return row.head_sha if row is not None and row.follow_up else None


def may_go_on(engine: Any, pull: FollowedPull) -> bool:
    """Tell whether a running follow-up turn may continue.

    A push that the turn's own CI change stopped turns follow-up off too. That turn goes on, so the agent
    can tell the user why, but it cannot push any more.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request of the turn.

    Returns:
        False when the user withdrew the approval, or wrote in the chat after the stopped push.
    """
    with Session(engine) as session:
        row = _allowed(session, pull)
        if row is None or row.follow_up:
            return row is not None
        refused = row.stopped == "ci_files"
    return refused and is_only_turn(engine, pull)


def is_only_turn(engine: Any, pull: FollowedPull) -> bool:
    """Tell whether no other turn of the chat started since the follow-up read the chat's saved files.

    The user can send a message while a follow-up turn runs. Both turns edit the same files, so nobody can
    tell their edits apart.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request of the turn.

    Returns:
        True when the turn's own message is the only new one.
    """
    with Session(engine) as session:
        new = session.scalars(
            select(AgentMessageModel.content).where(
                AgentMessageModel.conversation_id == pull.conversation_id,
                AgentMessageModel.role == "user",
                AgentMessageModel.id > pull.last_message,
            )
        )
        return list(new) == [pull.message]


def record_push(engine: Any, pull: FollowedPull, head_sha: str) -> None:
    """Keep the commit of a follow-up push, so the next check knows that the branch is still Skynet's.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request.
        head_sha: The commit.
    """
    with Session(engine) as session:
        session.execute(
            update(ChatPullRequestModel)
            .where(ChatPullRequestModel.id == pull.id)
            # GitHub can show the old commit for a short time after a push.
            .values(head_sha=head_sha, next_check_at=datetime.now(UTC) + CHECK_INTERVAL)
        )
        session.commit()
