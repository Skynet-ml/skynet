"""The single entry point every run event goes through: :func:`notify`.

``notify`` writes the inbox row, then routes the event to each channel the
user's grid enables. Urgent events go out at once everywhere. Other events
wait ``hold_minutes`` on the channels the user chose to hold; the
:class:`NotificationHoldSweeper` releases them later and drops a channel's
send when the user already read the inbox item.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..storage.models import NotificationModel
from .apns import PUSH_TTL_SECONDS, send_push
from .catalog import (
    ANSWER_READY,
    APPROVAL_NEEDED,
    CHAT_PATH,
    COMPUTER_DONE,
    COMPUTER_FAILED,
    COMPUTER_MORE,
    COMPUTER_NEEDS_YOU,
    INBOX,
    IOS,
    QUESTION,
    URGENT_EVENTS,
)
from .channels import Delivery, get_channel
from .preferences import NotificationSettings, delivery_channels, notification_engine, notification_settings

logger = logging.getLogger(__name__)

HOLD_SWEEP_INTERVAL_SECONDS = 30.0
_HOLD_SWEEP_BATCH = 200

# The chat events whose iPhone switch covers a signal of a computer. ``needs_you`` does not tell an approval
# from a question, so one switch that is on is enough.
_COMPUTER_EVENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "needs_you": (COMPUTER_NEEDS_YOU, (APPROVAL_NEEDED, QUESTION)),
    "done": (COMPUTER_DONE, (ANSWER_READY,)),
    "failed": (COMPUTER_FAILED, (ANSWER_READY,)),
}
# An approval on the computer waits this long, and an older push helps nobody.
_NEEDS_YOU_SECONDS = 900


def run_link(optimization_id: str) -> str:
    """Return the app path of a run's detail page.

    Args:
        optimization_id: The run.

    Returns:
        A path such as ``/optimizations/<id>``.
    """
    return f"/optimizations/{optimization_id}"


def chat_link(conversation_id: str) -> str:
    """Return the app path that opens a chat, on the web and on a phone.

    Args:
        conversation_id: The chat.

    Returns:
        The path ``/chat?chat=<id>``.
    """
    return f"{CHAT_PATH}{conversation_id}"


def chat_dedupe_key(event_type: str, conversation_id: str, key: str) -> str:
    """Return the key with which the database keeps one row for each thing that a chat tells.

    Args:
        event_type: One of ``CHAT_EVENTS``.
        conversation_id: The chat.
        key: The tool call that waits, or the reply that is ready.

    Returns:
        The key, cut to its column.
    """
    return f"{event_type}:{conversation_id}:{key}"[:160]


def _delivery(row: NotificationModel) -> Delivery:
    """Build the channel payload for a stored notification.

    Args:
        row: The stored notification.

    Returns:
        The delivery handed to channels.
    """
    return Delivery(
        notification_id=row.id,
        username=row.username,
        event_type=row.event_type,
        optimization_id=row.optimization_id,
        title=row.title,
        link=row.link,
        facts=dict(row.facts or {}),
    )


def _record(engine: Engine, notification_id: str, states: Mapping[str, str], now: datetime, since: datetime) -> None:
    """Merge channel delivery states into a notification's ``deliveries``.

    Args:
        engine: Database engine.
        notification_id: The notification row.
        states: ``{channel: state}`` to record.
        now: Timestamp stored with each state.
        since: When the row became deliverable (its event, or its hold's release).
    """
    with Session(engine) as session:
        row = session.get(NotificationModel, notification_id, with_for_update=True)
        if row is None:
            return
        deliveries = dict(row.deliveries or {})
        for channel, state in states.items():
            deliveries[channel] = {"state": state, "at": now.isoformat()}
            if state == "queued":
                # The Mac app's claim window counts from here, not from the event, so a held row keeps its full day.
                deliveries[channel]["since"] = since.timestamp()
        row.deliveries = deliveries
        session.commit()


def _send(delivery: Delivery, channel_name: str) -> str:
    """Send one delivery on one channel, never raising.

    Args:
        delivery: The notification payload.
        channel_name: Catalog channel name.

    Returns:
        The resulting delivery state.
    """
    channel = get_channel(channel_name)
    if channel is None:
        return "unavailable"
    try:
        return channel.send(delivery)
    except Exception:
        logger.warning("Channel %s failed for notification %s", channel_name, delivery.notification_id, exc_info=True)
        return "failed"


def _route(event_type: str, settings: NotificationSettings) -> tuple[list[str], list[str]]:
    """Split the enabled delivery channels into immediate and held ones.

    Args:
        event_type: The event being routed.
        settings: The recipient's routing.

    Returns:
        ``(immediate, held)`` channel names.
    """
    immediate: list[str] = []
    held: list[str] = []
    for channel in delivery_channels():
        if not settings.enabled(event_type, channel):
            continue
        if event_type not in URGENT_EVENTS and settings.hold_minutes > 0 and channel in settings.held_channels:
            held.append(channel)
        else:
            immediate.append(channel)
    return immediate, held


def notify(
    username: str | None,
    event_type: str,
    optimization_id: str | None = None,
    facts: Mapping[str, Any] | None = None,
    *,
    title: str = "",
    link: str | None = None,
    dedupe_key: str | None = None,
    settled: Callable[[Session], bool] | None = None,
    now: datetime | None = None,
) -> str | None:
    """Record one event for one user and route it to their channels.

    Never raises: a notification failure must not fail the run or request
    that emitted it.

    Args:
        username: Recipient identity; ``None`` or empty is a no-op.
        event_type: One of the catalog event types.
        optimization_id: The run the event is about, when there is one.
        facts: ``score``, ``delta``, ``spent``, ``limit`` (dollars),
            ``duration`` (seconds) and an optional ``detail`` sentence.
        title: The run's display name (or the news headline).
        link: App path the item opens; defaults to the run's page.
        dedupe_key: Makes a repeated emit for the same identity a no-op.
        settled: Tells, in the transaction that stores the row, that the person needs it no more. What it locks
            stays locked until the row is stored. Then nothing is recorded.
        now: Clock override for tests.

    Returns:
        The notification id, or ``None`` when nothing was recorded.
    """
    engine = notification_engine()
    if engine is None or not username:
        return None
    try:
        return _notify(engine, username, event_type, optimization_id, facts, title, link, dedupe_key, settled, now)
    except Exception:
        logger.warning("Notification %s for %s failed", event_type, optimization_id, exc_info=True)
        return None


def notify_chat(
    username: str,
    event_type: str,
    conversation_id: str,
    key: str,
    *,
    settled: Callable[[Session], bool] | None = None,
) -> str | None:
    """Tell one user that a chat waits or is done, at most once for each ``key``.

    The only sender of the chat events. It takes no text on purpose: each channel shows the fixed text of
    the event type, and a chat's title, prompt or answer has no way into a notification.

    Args:
        username: Whose turn it is.
        event_type: One of ``CHAT_EVENTS``.
        conversation_id: The chat, which the notification opens.
        key: The tool call that waits, or the reply that is ready.
        settled: As in :func:`notify`.

    Returns:
        The notification id, or ``None`` when nothing was recorded.
    """
    return notify(
        username,
        event_type,
        link=chat_link(conversation_id),
        dedupe_key=chat_dedupe_key(event_type, conversation_id, key),
        settled=settled,
    )


def computer_push_wanted(username: str, signal: str) -> bool:
    """Tell whether a user wants the pushes of a signal, by the switches of the chat events.

    Args:
        username: The account of the computer.
        signal: ``needs_you``, ``done`` or ``failed``.

    Returns:
        True when an iPhone switch that covers the signal is on.
    """
    chosen = notification_settings(username)
    return any(chosen.enabled(event_type, IOS) for event_type in _COMPUTER_EVENTS[signal][1])


def notify_computer(
    username: str,
    signal: str,
    link_ids: Collection[str],
    *,
    computer: str,
    name: str,
    chat_id: str,
    event_id: str,
    is_summary: bool = False,
) -> None:
    """Push one signal of a computer to its phones. It has no inbox row, because the server knows no such chat.

    The caller checks :func:`computer_push_wanted` first.

    Args:
        username: The account of the computer.
        signal: ``needs_you``, ``done`` or ``failed``.
        link_ids: The sign-ins of the phones.
        computer: The computer id.
        name: The name of the computer.
        chat_id: The opaque chat id.
        event_id: The event. iOS names the notification after it, so that an answer can remove it.
        is_summary: Say only that there is more, in place of this event and the later ones.
    """
    path = f"/computers/{computer}/chats/{chat_id}"
    if is_summary:
        send_push(username, COMPUTER_MORE, path, computer, name=name, link_ids=link_ids)
        return
    send_push(
        username,
        _COMPUTER_EVENTS[signal][0],
        path,
        chat_id,
        name=name,
        link_ids=link_ids,
        collapse_id=event_id,
        signal=signal,
        ttl=_NEEDS_YOU_SECONDS if signal == "needs_you" else PUSH_TTL_SECONDS,
    )


def clear_computer(username: str, link_ids: Collection[str], *, chat_id: str, event_id: str) -> None:
    """Remove the ``needs_you`` notification of an answered request from the phones, with a silent push.

    Args:
        username: The account of the computer.
        link_ids: The sign-ins of the phones that got the notification.
        chat_id: The opaque chat id.
        event_id: The event of the ``needs_you``.
    """
    send_push(username, COMPUTER_NEEDS_YOU, "/", chat_id, link_ids=link_ids, answered=event_id)


def _notify(
    engine: Engine,
    username: str,
    event_type: str,
    optimization_id: str | None,
    facts: Mapping[str, Any] | None,
    title: str,
    link: str | None,
    dedupe_key: str | None,
    settled: Callable[[Session], bool] | None,
    now: datetime | None,
) -> str | None:
    """Do the work of :func:`notify`; see it for the arguments.

    Args:
        engine: Database engine.
        username: Recipient identity.
        event_type: Catalog event type.
        optimization_id: The run, when there is one.
        facts: Event facts.
        title: Display title.
        link: App path the item opens.
        dedupe_key: Idempotency key.
        settled: Tells that the row is not needed.
        now: Clock override.

    Returns:
        The notification id, or ``None`` when nothing was recorded.
    """
    settings = notification_settings(username)
    if not settings.any_enabled(event_type):
        return None
    now = now or datetime.now(UTC)
    immediate, held = _route(event_type, settings)
    deliveries = {channel: {"state": "held", "at": now.isoformat()} for channel in held}
    row = NotificationModel(
        username=username,
        event_type=event_type,
        optimization_id=optimization_id,
        title=title,
        facts={key: value for key, value in (facts or {}).items() if value is not None},
        link=link if link is not None else (run_link(optimization_id) if optimization_id else None),
        dedupe_key=dedupe_key,
        in_inbox=settings.enabled(event_type, INBOX),
        created_at=now,
        deliveries=deliveries,
        hold_until=now + timedelta(minutes=settings.hold_minutes) if held else None,
    )
    with Session(engine) as session:
        if settled is not None and settled(session):
            return None
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        delivery = _delivery(row)
    if immediate:
        states = {ch: _send(delivery, ch) for ch in immediate}
        _record(engine, delivery.notification_id, states, datetime.now(UTC), now)
    return delivery.notification_id


def release_held(engine: Engine, now: datetime | None = None) -> int:
    """Send or drop every held channel whose hold has ended.

    Each row is claimed by atomically clearing its ``hold_until``, so
    concurrent sweepers on several replicas never send the same row twice.
    A held channel is dropped when the user read the inbox item before the
    release, or switched that channel off since the event.

    Args:
        engine: Database engine.
        now: Clock override for tests.

    Returns:
        The number of notifications released.
    """
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        due = list(
            session.scalars(
                select(NotificationModel.id)
                .where(NotificationModel.hold_until.is_not(None), NotificationModel.hold_until <= now)
                .order_by(NotificationModel.hold_until)
                .limit(_HOLD_SWEEP_BATCH)
            )
        )
    released = 0
    for notification_id in due:
        with Session(engine) as session:
            claimed = session.execute(
                update(NotificationModel)
                .where(NotificationModel.id == notification_id, NotificationModel.hold_until.is_not(None))
                .values(hold_until=None)
            ).rowcount
            session.commit()
            if not claimed:
                continue
            row = session.get(NotificationModel, notification_id)
            if row is None:
                continue
            delivery = _delivery(row)
            read = row.read_at is not None
            held = [ch for ch, state in (row.deliveries or {}).items() if (state or {}).get("state") == "held"]
        settings = notification_settings(delivery.username)
        states = {}
        for channel in held:
            if read or not settings.enabled(delivery.event_type, channel):
                states[channel] = "dropped"
            else:
                states[channel] = _send(delivery, channel)
        if states:
            _record(engine, notification_id, states, datetime.now(UTC), now)
        released += 1
    return released


class NotificationHoldSweeper:
    """Background thread that releases held notifications every few seconds."""

    def __init__(self, engine: Engine, interval_seconds: float = HOLD_SWEEP_INTERVAL_SECONDS) -> None:
        """Bind the sweeper.

        Args:
            engine: Database engine holding the notifications table.
            interval_seconds: Seconds between sweeps.
        """
        self._engine = engine
        self._interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background sweep loop."""
        self._thread = threading.Thread(target=self._run, name="notification-hold-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweep loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def sweep_once(self) -> int:
        """Run one release pass, never raising.

        Returns:
            The number of notifications released.
        """
        try:
            return release_held(self._engine)
        except Exception:
            logger.warning("Notification hold sweep failed", exc_info=True)
            return 0

    def _run(self) -> None:
        """Run the sweep loop until stopped."""
        while not self._stop_event.wait(self._interval_seconds):
            self.sweep_once()


def start_notification_hold_sweeper(engine: Engine | None) -> NotificationHoldSweeper | None:
    """Start the hold sweeper when a database engine is available.

    Args:
        engine: Database engine, or ``None`` for storage without SQL.

    Returns:
        The started sweeper (callers ``stop()`` it on shutdown), or ``None``.
    """
    if engine is None:
        return None
    sweeper = NotificationHoldSweeper(engine)
    sweeper.start()
    return sweeper
