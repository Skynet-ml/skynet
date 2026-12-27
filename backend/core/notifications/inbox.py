"""Inbox reads, read-state writes and removal over the ``notifications`` table."""

from __future__ import annotations

import base64
import binascii
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import CursorResult, and_, func, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ..storage.models import NotificationModel
from .catalog import CHAT_EVENTS, EVENT_TYPES, FOCUSED_EVENTS, PRODUCT_NEWS, SECURITY_EVENTS
from .news import live_news_keys

InboxTab = Literal["focused", "everything"]


def _tab_filter(username: str, tab: InboxTab, chat_events: bool = True) -> list[ColumnElement[bool]]:
    """Return the WHERE clauses selecting one user's visible items on a tab.

    Args:
        username: Inbox owner.
        tab: ``focused`` or ``everything``.
        chat_events: False leaves out ``CHAT_EVENTS`` and ``SECURITY_EVENTS``, which an old Mac app cannot show.
            An app that knows the chat events shows a plain line for any other new type.

    Returns:
        SQL conditions to AND together. Product news shows only while its
        file is shipped and not expired.
    """
    clauses: list[ColumnElement[bool]] = [
        NotificationModel.username == username,
        NotificationModel.in_inbox.is_(True),
        # Rows of a retired event type (``needs_input``, SKY-677) stay stored but hidden.
        NotificationModel.event_type.in_(EVENT_TYPES),
        or_(NotificationModel.event_type != PRODUCT_NEWS, NotificationModel.dedupe_key.in_(live_news_keys())),
    ]
    if not chat_events:
        clauses.append(NotificationModel.event_type.not_in(sorted(CHAT_EVENTS | SECURITY_EVENTS)))
    if tab == "focused":
        clauses.append(NotificationModel.event_type.in_(sorted(FOCUSED_EVENTS)))
    return clauses


def _withdrawn(row: NotificationModel) -> bool:
    """Tell whether a row is product news whose file is gone or expired.

    Args:
        row: The item.

    Returns:
        Whether the inbox hides the row; see :func:`_tab_filter`.
    """
    return row.event_type == PRODUCT_NEWS and row.dedupe_key not in live_news_keys()


def encode_cursor(row: NotificationModel) -> str:
    """Encode a row's position as an opaque pagination cursor.

    Args:
        row: The last row of a page.

    Returns:
        A URL-safe cursor string.
    """
    raw = f"{row.created_at.isoformat()}|{row.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str] | None:
    """Decode a cursor from :func:`encode_cursor`.

    Args:
        cursor: The opaque cursor.

    Returns:
        ``(created_at, id)``, or ``None`` when the cursor is malformed.
    """
    try:
        created, _, row_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        parsed = datetime.fromisoformat(created)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    if not row_id:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)), row_id


def list_page(
    session: Session, username: str, tab: InboxTab, cursor: str | None, limit: int, *, chat_events: bool = True
) -> tuple[list[NotificationModel], str | None]:
    """Return one page of a tab, newest first.

    Args:
        session: Open session.
        username: Inbox owner.
        tab: ``focused`` or ``everything``.
        cursor: Cursor from the previous page, or ``None`` for the first page.
        limit: Page size.
        chat_events: As in :func:`_tab_filter`.

    Returns:
        ``(rows, next_cursor)``; ``next_cursor`` is ``None`` on the last page.
    """
    query = select(NotificationModel).where(*_tab_filter(username, tab, chat_events))
    position = decode_cursor(cursor) if cursor else None
    if position is not None:
        created, row_id = position
        query = query.where(
            or_(
                NotificationModel.created_at < created,
                and_(NotificationModel.created_at == created, NotificationModel.id < row_id),
            )
        )
    rows = list(
        session.scalars(
            query.order_by(NotificationModel.created_at.desc(), NotificationModel.id.desc()).limit(limit + 1)
        )
    )
    if len(rows) > limit:
        return rows[:limit], encode_cursor(rows[limit - 1])
    return rows, None


def unread_counts(session: Session, username: str, *, chat_events: bool = True) -> dict[str, int]:
    """Count unread items per tab.

    Args:
        session: Open session.
        username: Inbox owner.
        chat_events: As in :func:`_tab_filter`.

    Returns:
        ``{"focused": n, "everything": m}``.
    """
    everything, focused = session.execute(
        select(
            func.count(),
            func.count().filter(NotificationModel.event_type.in_(sorted(FOCUSED_EVENTS))),
        )
        .select_from(NotificationModel)
        .where(*_tab_filter(username, "everything", chat_events), NotificationModel.read_at.is_(None))
    ).one()
    return {"focused": focused, "everything": everything}


def mark_read(session: Session, username: str, notification_id: str, now: datetime | None = None) -> bool:
    """Mark one of the user's items read (idempotent).

    Args:
        session: Open session; committed here.
        username: Inbox owner.
        notification_id: The item.
        now: Clock override for tests.

    Returns:
        Whether the item exists and belongs to ``username``. Withdrawn
        product news counts as handled but is left unchanged.
    """
    row = session.get(NotificationModel, notification_id)
    if row is None or row.username != username:
        return False
    # A tab opened before a deploy can still show withdrawn news; succeed without
    # a write so the client drops the item instead of showing an error.
    if _withdrawn(row):
        return True
    if row.read_at is None:
        row.read_at = now or datetime.now(UTC)
        session.commit()
    return True


def mark_chat_read(
    session: Session, username: str, link: str, dedupe_key: str | None = None, now: datetime | None = None
) -> int:
    """Mark what a chat told the user as read, which also drops its held sends.

    Args:
        session: Open session; committed here.
        username: Inbox owner.
        link: The chat's link, as its items hold it.
        dedupe_key: Only this item; ``None`` marks every item of the chat.
        now: Clock override for tests.

    Returns:
        The number of items marked.
    """
    clauses = [
        NotificationModel.username == username,
        NotificationModel.event_type.in_(sorted(CHAT_EVENTS)),
        NotificationModel.link == link,
        NotificationModel.read_at.is_(None),
    ]
    if dedupe_key is not None:
        clauses.append(NotificationModel.dedupe_key == dedupe_key)
    result = session.execute(update(NotificationModel).where(*clauses).values(read_at=now or datetime.now(UTC)))
    session.commit()
    return int(cast(CursorResult[Any], result).rowcount or 0)


def mark_all_read(session: Session, username: str, tab: InboxTab, now: datetime | None = None) -> int:
    """Mark every unread item on a tab read.

    Args:
        session: Open session; committed here.
        username: Inbox owner.
        tab: ``focused`` or ``everything``.
        now: Clock override for tests.

    Returns:
        The number of items marked.
    """
    result = session.execute(
        update(NotificationModel)
        .where(*_tab_filter(username, tab), NotificationModel.read_at.is_(None))
        .values(read_at=now or datetime.now(UTC))
    )
    session.commit()
    return int(result.rowcount or 0)


def remove(session: Session, username: str, notification_id: str) -> bool:
    """Take one of the user's items out of the inbox (idempotent).

    The row is hidden, not deleted: a held email, Chrome or Slack send is
    still released by the hold sweeper, read state is left alone so removal
    never cancels that send, and a product-news row stays as the user's
    dismissal so :func:`~core.notifications.news.ensure_news` won't re-add it.

    Args:
        session: Open session; committed here.
        username: Inbox owner.
        notification_id: The item.

    Returns:
        Whether the item exists and belongs to ``username``. Withdrawn
        product news counts as handled but is left unchanged.
    """
    row = session.get(NotificationModel, notification_id)
    if row is None or row.username != username:
        return False
    # A tab opened before a deploy can still show withdrawn news; succeed without
    # a write so the client drops the item instead of showing an error.
    if _withdrawn(row):
        return True
    if row.in_inbox:
        row.in_inbox = False
        session.commit()
    return True


def remove_all(session: Session, username: str, tab: InboxTab) -> int:
    """Take every item on a tab out of the user's inbox; see :func:`remove`.

    Args:
        session: Open session; committed here.
        username: Inbox owner.
        tab: ``focused`` or ``everything``.

    Returns:
        The number of items removed.
    """
    result = session.execute(update(NotificationModel).where(*_tab_filter(username, tab)).values(in_inbox=False))
    session.commit()
    return int(result.rowcount or 0)
