"""Build what a phone reads: the chat list, the snapshot of a chat, and the events after them (SKY-1706).

The list and each chat that a phone needs have a :class:`~.feed.Feed`. A turn writes into the feed of its chat. The start and the end of a
turn write a mark, and the session replaces the mark with a new snapshot, because the chat then has new messages.
All state is only for the event loop. The database is read in worker threads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from fastapi.routing import APIRoute
from sqlalchemy import Engine, and_, or_, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from ...api.auth import AuthenticatedUser
from ...api.errors import DomainError
from ...api.routers.agent_history import create_agent_history_router, row_activity
from ...api.routers.chat_turns import chat_turns
from ...constants import WAKE_MARK
from ...remote_control.pairing import RemoteControlError
from ...remote_control.protocol import CHAT, EFFORT, MAX_SNAPSHOT_MESSAGES, MODEL, _check
from ...storage.models import AgentConversationModel, AgentMessageModel
from .feed import Feed
from .policy import ChatMissingError, Folder, Limits, _holds, chat_folders, path_in
from .restart import lost_turn
from .turns import DESK, SETTINGS_KEY, LiveTurn, LiveTurns, TurnSettings

logger = logging.getLogger(__name__)

# The mark for "read the chat again". It never goes to a phone.
SNAPSHOT_MARK = "snapshot"
LIST_PAGE = 200
# What all feeds together hold, in bytes of memory. The turns have their own limit.
MAX_FEED_BYTES = 16 * 1024 * 1024
# How long a feed stays after the last phone left its chat.
FEED_SECONDS = 300.0
# A direct connection ends above 20 MB that the phone did not read, and base64 adds a third.
_MESSAGES_CHARS = 1_000_000
_TURN_CHARS = 500_000
_MAX_EVENT_CHARS = 1_000_000
_CUT_CONTENT_CHARS = 100_000
_NAME_CHARS = 256
# The fields with a real model value, in a stored message, in its tool calls and in an event of a turn.
_MODEL_FIELDS = frozenset({"model", "served_model"})
_GONE_EVENTS = ("list.removed", "chat.removed")
_FILE_FIELDS = ("name", "kind", "problem")


class Follower(Protocol):
    """A phone session that follows a chat, the list or both."""

    chat_id: str | None

    def wake(self) -> None:
        """Look for new events."""


class PushListener(Protocol):
    """What decides about push signals (SKY-1738). All calls come on the event loop, and must not block.

    An event id is unique, also after a restart of the app.
    """

    def started(self, chat_id: str) -> None:
        """Learn that a turn started."""

    def waiting(self, chat_id: str, call_id: str, event_id: str) -> None:
        """Learn that an approval or a question waits for the person."""

    def answered(self, chat_id: str, call_id: str) -> None:
        """Learn that a request does not wait any more: an answer from any device, or the end of its time."""

    def ended(self, chat_id: str, event_id: str, end: Literal["done", "failed"] | None) -> None:
        """Learn that a turn ended. ``None`` is a turn that the person stopped."""


class Topics:
    """The chats of the local user, as the paired phones may see them."""

    def __init__(self, engine: Engine, job_store: Any, user: AuthenticatedUser, turns: LiveTurns) -> None:
        """Start with no feed.

        Args:
            engine: The local database.
            job_store: The application job store.
            user: The local user, who owns the chats.
            turns: The running turns.
        """
        self._engine = engine
        self._user = user
        self._turns = turns
        routes = create_agent_history_router(job_store=job_store).routes
        # The route's own function, so that the end of lost work is known here too.
        self._read_chat = next(
            route.endpoint for route in routes if isinstance(route, APIRoute) and route.name == "get_conversation"
        )
        self._feeds: dict[str, Feed] = {}
        self._list = Feed()
        self._known: dict[str, dict[str, Any]] = {}
        self._list_lock = asyncio.Lock()
        self._list_dirty = asyncio.Event()
        self.followers: set[Follower] = set()
        # Without a listener, nobody sends a push.
        self.push: PushListener | None = None
        # Set by the bridge.
        self.settings_of: Callable[[str], TurnSettings] = self.stored_settings
        self.limits_now: Callable[[], Limits | None] = lambda: None
        self.queue_of: Callable[[str], dict[str, Any]] = lambda _chat_id: {"held": False, "messages": []}
        self.snapshot_fields: Callable[[str, Sequence[Any], bool], Mapping[str, Any]] = lambda *_: {}
        self.after_turn: Callable[[LiveTurn], None] = lambda _turn: None
        self.shown_model: Callable[[str], tuple[str, str] | None] = lambda _value: None

    @property
    def list_feed(self) -> Feed:
        """Return the feed of the chat list."""
        return self._list

    def chat_feed(self, chat_id: str) -> Feed:
        """Return the feed of a chat for a phone, and start one when there is none.

        Args:
            chat_id: The chat.

        Returns:
            The feed.
        """
        feed = self._feeds.setdefault(chat_id, Feed())
        feed.used_at = time.monotonic()
        return feed

    def forget_old(self) -> None:
        """Forget each feed that no phone follows and that no phone used for a time."""
        now = time.monotonic()
        followed = {follower.chat_id for follower in self.followers}
        for chat_id, feed in list(self._feeds.items()):
            if chat_id in followed:
                feed.used_at = now
            elif now - feed.used_at >= FEED_SECONDS:
                del self._feeds[chat_id]

    def kept_chats(self) -> set[str]:
        """Return the chats that have something in a feed."""
        return self._feeds.keys() | self._list.chat_ids()

    def hide(self, chat_ids: Iterable[str]) -> None:
        """Forget the events of chats that no phone may see now.

        Args:
            chat_ids: The chats.
        """
        for chat_id in chat_ids:
            self._feeds.pop(chat_id, None)
            self._list.forget_chat(chat_id)

    def clear(self) -> None:
        """Forget all feeds, when phone control goes off."""
        self._feeds.clear()
        self._list = Feed()
        self._known = {}

    def add(self, chat_id: str, event: dict[str, Any], *texts: str) -> None:
        """Write an event of a chat, and wake its followers. A chat that no phone needs keeps nothing.

        Args:
            chat_id: The chat.
            event: The event with its type.
            *texts: Its long texts, which count for the memory.
        """
        feed = self._feeds.get(chat_id)
        if feed is None:
            return
        feed.add({**event, "chat_id": chat_id}, *texts)
        while sum(other.size for other in self._feeds.values()) > MAX_FEED_BYTES:
            if not max(self._feeds.values(), key=lambda other: other.size).forget_oldest():
                break
        for follower in tuple(self.followers):
            if follower.chat_id == chat_id:
                follower.wake()

    def refresh_chat(self, chat_id: str) -> None:
        """Let the followers of a chat get a new snapshot.

        Args:
            chat_id: The chat.
        """
        self.add(chat_id, {"type": SNAPSHOT_MARK})
        self.refresh_list()

    def queue_changed(self, chat_id: str) -> None:
        """Give the followers of a chat its full queue.

        Args:
            chat_id: The chat.
        """
        queue = self.queue_of(chat_id)
        self.add(chat_id, {"type": "chat.queue", "queue": queue}, *(message["text"] for message in queue["messages"]))

    def refresh_list(self) -> None:
        """Let the followers of the list see what changed."""
        self._list_dirty.set()

    def turn_started(self, turn: LiveTurn) -> None:
        """Give the followers the new message and the turn.

        Args:
            turn: The turn.
        """
        self.refresh_chat(turn.chat_id)
        # Nobody wrote for a self-started turn, so the answer before it is still news.
        if self.push is not None and not turn.is_wake:
            self.push.started(turn.chat_id)

    def turn_event(self, turn: LiveTurn, event: Mapping[str, Any], text: str) -> None:
        """Give the followers one event of a turn.

        Args:
            turn: The turn.
            event: The event.
            text: Its JSON text.
        """
        chat_id = turn.chat_id
        text = self._for_phone(text)
        if len(text) > _MAX_EVENT_CHARS:
            self.refresh_chat(chat_id)
        else:
            self.add(chat_id, {"type": "chat.event", "data": text}, text)
        name, data = event.get("event"), event.get("data")
        call_id = str(data.get("id") or data.get("request_id")) if isinstance(data, dict) else ""
        if name == "pending_approval" and call_id in turn.approvals:
            # The event and the request hold their own copies of the same texts.
            self.add(chat_id, {"type": "chat.approval", "approval": turn.approvals[call_id]}, text)
            self._tell_waiting(turn, call_id)
        elif name == "user_input_request" and call_id in turn.questions:
            self.add(chat_id, {"type": "chat.question", "question": turn.questions[call_id]}, text)
            self._tell_waiting(turn, call_id)
        elif name in ("approval_resolved", "approval_expired", "user_input_resolved"):
            self.answered(turn, call_id, expired=name == "approval_expired" or bool((data or {}).get("expired")))
        elif name == "tool_end" and call_id in turn.withdrawn:
            self.answered(turn, call_id, expired=True)
        else:
            return
        self.refresh_list()

    def _for_phone(self, text: str) -> str:
        """Leave out of the JSON of an event what stays on the computer.

        Args:
            text: The JSON.

        Returns:
            The JSON for a phone.
        """
        # Most events are small pieces of text with none of these fields, and need no second read.
        if not any(f'"{name}"' in text for name in (*_MODEL_FIELDS, "model_tags", "media", "reference_ids")):
            return text
        return json.dumps(_shown_value(json.loads(text), self.shown_model), ensure_ascii=False)

    def _tell_waiting(self, turn: LiveTurn, call_id: str) -> None:
        """Tell the push listener about a request.

        Args:
            turn: The turn.
            call_id: The request.
        """
        if self.push is not None:
            self.push.waiting(turn.chat_id, call_id, f"{turn.id}:{turn.dropped + len(turn.texts)}")

    def answered(self, turn: LiveTurn, call_id: str, *, expired: bool) -> None:
        """Tell the followers who answered a request.

        Args:
            turn: The turn.
            call_id: The request.
            expired: Whether its time ended with no answer.
        """
        event = {
            "type": "chat.answered",
            "turn_id": turn.id,
            "call_id": call_id,
            "device": "" if expired else turn.answered.get(call_id, DESK),
            "expired": expired,
        }
        self.add(turn.chat_id, event)
        if self.push is not None:
            self.push.answered(turn.chat_id, call_id)

    def turn_ended(self, turn: LiveTurn) -> None:
        """Give the followers the stored reply.

        Args:
            turn: The turn.
        """
        self.refresh_chat(turn.chat_id)
        if self.push is not None:
            end = "failed" if self._turns.outcome(turn.chat_id) == "failed" else "done"
            cause = turn.end.cause
            # The app can also close just after the answer, and that answer is ready.
            is_cut_off = cause in ("app_closed", "connection_lost") and not turn.is_answered
            is_empty = turn.is_silent and end == "done"
            is_quiet = cause == "stopped" or is_cut_off or is_empty
            self.push.ended(turn.chat_id, f"{turn.id}:end", None if is_quiet else end)
        self.after_turn(turn)

    async def chat_list(self, limits: Limits, cursor: str | None = None) -> dict[str, Any]:
        """Read one page of the chats that a phone may know, newest first.

        Args:
            limits: The limits now.
            cursor: ``next_cursor`` of the page before.

        Returns:
            A value of ``CHAT_LIST``.
        """
        async with self._list_lock:
            chats, next_cursor = await asyncio.to_thread(self._read_list, limits, cursor)
            if cursor is None:
                await self._note_changes(chats, limits)
            page: dict[str, Any] = {"chats": chats, "last_event_id": self._list.event_id()}
            return {**page, "next_cursor": next_cursor} if next_cursor else page

    async def _note_changes(self, chats: list[dict[str, Any]], limits: Limits) -> None:
        """Write the difference between the last list and this one into the feed.

        Args:
            chats: The first page now.
            limits: The limits now.
        """
        fresh = {chat["chat_id"]: chat for chat in chats}
        missing = [chat_id for chat_id in self._known if chat_id not in fresh]
        gone = set(await asyncio.to_thread(self._not_allowed, limits, missing)) if missing else set()
        changed = False
        for chat_id in gone:
            del self._known[chat_id]
            self._list.forget_chat(chat_id)
            self._list.add({"type": "list.removed", "chat_id": chat_id})
            changed = True
        # Oldest first, so that the newest chat is the last change.
        for chat in reversed(chats):
            if self._known.get(chat["chat_id"]) != chat:
                self._known[chat["chat_id"]] = chat
                self._list.add({"type": "list.changed", "chat": chat})
                changed = True
        if changed:
            for follower in tuple(self.followers):
                follower.wake()

    async def watch_list(self, limits: Callable[[], Limits | None], is_followed: Callable[[], bool]) -> None:
        """Look for changes of the list while a phone follows it.

        A new title or a chat with no turn sends no event here, so the list is also read every 5 seconds.

        Args:
            limits: Gives the limits now.
            is_followed: Tells whether a phone follows the list.
        """
        while True:
            try:
                async with asyncio.timeout(5):
                    await self._list_dirty.wait()
            except TimeoutError:
                pass
            self._list_dirty.clear()
            now = limits()
            if now is None or not now.enabled or not is_followed():
                continue
            try:
                await self.chat_list(now)
            except Exception as error:
                logger.warning("The chat list for phones was not read (%s)", type(error).__name__)

    def _read_list(self, limits: Limits, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        """Read the rows of one page.

        Args:
            limits: The limits.
            cursor: The place after which the page starts. A wrong one starts at the top.

        Returns:
            The chats and the cursor of the next page.
        """
        query = (
            select(AgentConversationModel)
            .where(AgentConversationModel.username == limits.username, AgentConversationModel.archived_at.is_(None))
            .order_by(AgentConversationModel.updated_at.desc(), AgentConversationModel.id.desc())
            .execution_options(yield_per=LIST_PAGE)
        )
        if (place := _read_cursor(cursor)) is not None:
            at, chat_id = place
            query = query.where(
                or_(
                    AgentConversationModel.updated_at < at,
                    and_(AgentConversationModel.updated_at == at, AgentConversationModel.id < chat_id),
                )
            )
        chats: list[dict[str, Any]] = []
        with Session(self._engine) as session:
            last: AgentConversationModel | None = None
            for row in session.scalars(query):
                if not limits.allows_chat(row):
                    continue
                if len(chats) == LIST_PAGE and last is not None:
                    return chats, f"{_micros(last.updated_at)}:{last.id}"
                chats.append(self.describe(row, limits))
                last = row
        return chats, None

    def _not_allowed(self, limits: Limits, chat_ids: Iterable[str]) -> list[str]:
        """Find the chats that a phone may not know any more.

        Args:
            limits: The limits.
            chat_ids: The chats that the first page does not have.

        Returns:
            The deleted, archived and refused ones.
        """
        with Session(self._engine) as session:
            rows = {chat_id: session.get(AgentConversationModel, chat_id) for chat_id in chat_ids}
            return [
                chat_id
                for chat_id, row in rows.items()
                if row is None or row.archived_at is not None or not limits.allows_chat(row)
            ]

    def describe(self, row: AgentConversationModel, limits: Limits | None) -> dict[str, Any]:
        """Describe a chat for the list.

        Args:
            row: The chat.
            limits: The limits now, whose folder ids the phone knows.

        Returns:
            A value of ``CHAT``.
        """
        running = self._turns.running(row.id)
        activity = row_activity(row)
        if any(turn.approvals or turn.questions for turn in running) or activity == "waiting":
            state = "needs_you"
        elif running or activity == "working":
            state = "working"
        else:
            state = self._turns.outcome(row.id) or "idle"
        chat: dict[str, Any] = {
            "chat_id": row.id,
            "title": _plain(row.title)[:_NAME_CHARS],
            "state": state,
            "updated_at": _micros(row.updated_at) // 1000,
        }
        folders = chat_folders(row)
        if folders:
            chat["folder_name"] = _plain(Path(folders[0]).name)[:_NAME_CHARS]
            folder = approved_folder(limits, folders[0]) if limits is not None else None
            if folder is not None:
                chat["folder_id"] = folder.id
                # A path in an answer starts in the folder of the chat, and the phone reads from the approved folder.
                path = path_in(folder.path, folders[0])
                if path is not None and _is(path, CHAT["properties"]["folder_path"]):
                    chat["folder_path"] = path
        _check(chat, CHAT)
        return chat

    def stored_settings(self, chat_id: str) -> TurnSettings:
        """Read the settings of the last message that a person sent in a chat.

        Args:
            chat_id: The chat.

        Returns:
            The settings. A message from while phone control was off keeps none, and older settings can be wider than
            the ones it had. So its chat keeps the model of its last reply, in the narrowest mode.
        """
        with Session(self._engine) as session:
            rows = session.execute(
                select(
                    AgentMessageModel.role,
                    AgentMessageModel.content,
                    AgentMessageModel.model,
                    AgentMessageModel.router_metadata,
                )
                .where(AgentMessageModel.conversation_id == chat_id)
                .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
                .limit(200)
            ).all()
        for role, content, _model, meta in rows:
            # These rows start no turn of a person, so they say nothing about its settings.
            if role != "user" or (meta or {}).keys() & {"steer", "scheduled"} or content == WAKE_MARK:
                continue
            if (settings := TurnSettings.read((meta or {}).get(SETTINGS_KEY))) is not None:
                return settings
            break
        return TurnSettings(model=next((row.model for row in rows if row.role == "assistant" and row.model), None))

    def may_run_elsewhere(self, chat_id: str) -> bool:
        """Tell whether a turn runs that this module does not follow, so that nobody knows its mode.

        Args:
            chat_id: The chat.

        Returns:
            True for a turn that began before phone control was on.
        """
        if self._turns.running(chat_id):
            return False
        with Session(self._engine) as session:
            row = session.get(AgentConversationModel, chat_id)
            return row is not None and chat_turns.may_run(row)

    def messages(self, chat_id: str) -> Sequence[Any]:
        """Read the messages of a chat. It blocks.

        Args:
            chat_id: The chat. The caller asked the limits.

        Returns:
            The ``ConversationMessage`` values, oldest first.
        """
        return self._read_chat(chat_id, self._user).messages

    async def snapshot(self, chat_id: str) -> tuple[dict[str, Any], int]:
        """Read a chat with its running turn and the requests that wait.

        Args:
            chat_id: The chat. The caller asked the limits.

        Returns:
            A value of ``SNAPSHOT``, and the number of its last event in the feed.

        Raises:
            ChatMissingError: The chat was deleted.
        """
        feed = self.chat_feed(chat_id)
        turns = self._turns.running(chat_id)
        # Read before the messages: what comes later is after this number, and a turn that ends writes a mark.
        position = feed.position
        live = _describe_turn(turns[-1], self._for_phone) if turns else None
        fields: dict[str, Any] = {
            "log_id": feed.log_id,
            "last_event_id": feed.event_id(position),
            "approvals": [value for turn in turns for value in turn.approvals.values()][:50],
            "questions": [value for turn in turns for value in turn.questions.values()][:50],
            "queue": self.queue_of(chat_id),
        }
        stored = await asyncio.to_thread(self._read_snapshot, chat_id, turns)
        return {**stored, **fields, **({"turn": live} if live else {})}, position

    def _read_snapshot(self, chat_id: str, turns: tuple[LiveTurn, ...]) -> dict[str, Any]:
        """Read the stored part of a snapshot.

        Args:
            chat_id: The chat.
            turns: The running turns.

        Returns:
            The chat, its newest messages and its settings.
        """
        try:
            messages = self._read_chat(chat_id, self._user).messages
            with Session(self._engine) as session:
                chat = self.describe(session.get_one(AgentConversationModel, chat_id), self.limits_now())
        except (DomainError, NoResultFound):
            raise ChatMissingError from None
        ended = None if turns else lost_turn(self._engine, chat_id)
        settings = turns[-1].settings if turns else self.settings_of(chat_id)
        if settings.model and (known := self.shown_model(settings.model)) and _is(known[0], MODEL):
            chat["model"], chat["model_label"] = known[0], _plain(known[1])[:_NAME_CHARS]
        shown: list[dict[str, Any]] = []
        left = _MESSAGES_CHARS
        for index in range(len(messages) - 1, max(-1, len(messages) - 1 - MAX_SNAPSHOT_MESSAGES), -1):
            item = _message(index, messages[index], _MESSAGES_CHARS, self.shown_model)
            left -= len(item["data"])
            if shown and left < 0:
                break
            shown.append(item)
        effort = {"effort": settings.effort} if settings.effort and _is(settings.effort, EFFORT) else {}
        return {
            "chat": chat,
            "messages": shown[::-1],
            "has_older": len(shown) < len(messages),
            "permission_mode": settings.mode.value,
            "plan_mode": settings.plan,
            "fast": settings.fast,
            **effort,
            **({"ended": ended} if ended else {}),
            **self.snapshot_fields(chat_id, messages, bool(turns)),
        }


def approved_folder(limits: Limits, path: str) -> Folder | None:
    """Find the approved folder that is or holds a folder now.

    Args:
        limits: The limits.
        path: The folder of a chat.

    Returns:
        The approved folder, or ``None``.
    """
    return next((folder for folder in limits.folders if _holds(folder.path, path)), None)


def chat_ids(value: Any) -> set[str]:
    """Find the chats whose content is in events or in an answer.

    Args:
        value: Events of ``EVENTS``, or the body of a result.

    Returns:
        The ids. An event that only says that a chat is gone has none.
    """
    if isinstance(value, list):
        return set().union(*map(chat_ids, value))
    if not isinstance(value, dict) or value.get("type") in _GONE_EVENTS:
        return set()
    own = {value["chat_id"]} if isinstance(value.get("chat_id"), str) else set()
    return own.union(*map(chat_ids, value.values()))


def without_chats(value: Any, hidden: Collection[str]) -> Any:
    """Leave hidden chats out of events or of an answer.

    Args:
        value: What :func:`chat_ids` read.
        hidden: The chats.

    Returns:
        A list without the items of these chats. ``None`` for a value that is itself about one.
    """
    if isinstance(value, list):
        return [item for item in (without_chats(item, hidden) for item in value) if item is not None]
    if not isinstance(value, dict) or value.get("type") in _GONE_EVENTS:
        return value
    if value.get("chat_id") in hidden:
        return None
    found = {name: without_chats(item, hidden) for name, item in value.items()}
    return None if any(item is None for item in found.values()) else found


def _shown_value(value: Any, shown: Callable[[str], tuple[str, str] | None]) -> Any:
    """Replace each real model value by what a phone may see, and leave out the ids of files.

    No command takes the id of a file from a chat, so a phone has no use for one.

    Args:
        value: The JSON value of a message or an event.
        shown: Gives the id and the label of a value, or ``None``.

    Returns:
        A new value. A field or a tag whose model must stay on the computer is not in it.
    """
    if isinstance(value, list):
        return [_shown_value(item, shown) for item in value]
    if not isinstance(value, dict):
        return value
    found: dict[str, Any] = {}
    for name, item in value.items():
        if name == "model_tags" and isinstance(item, list):
            pairs = [shown(str(tag.get("value"))) for tag in item if isinstance(tag, dict)]
            found[name] = [{"value": pair[0], "label": pair[1]} for pair in pairs if pair is not None]
        elif name == "media" and isinstance(item, list):
            files = [file for file in item if isinstance(file, dict)]
            found[name] = [{key: file[key] for key in _FILE_FIELDS if key in file} for file in files]
        elif name == "reference_ids":
            continue
        elif name in _MODEL_FIELDS and isinstance(item, str):
            if (pair := shown(item)) is not None:
                found[name] = pair[0]
        else:
            found[name] = _shown_value(item, shown)
    return found


def _message(index: int, message: Any, most: int, shown: Callable[[str], tuple[str, str] | None]) -> dict[str, Any]:
    """Write one stored message for a phone.

    Args:
        index: Its place in the chat.
        message: The ``ConversationMessage``.
        most: The most characters.
        shown: Gives the id and the label of a real model value, or ``None``.

    Returns:
        The id and the JSON of the message. A message that is too large comes without its tool calls and is marked
        with ``cut``.
    """
    value = _shown_value(message.model_dump(mode="json", exclude_none=True), shown)
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > most:
        kept = {name: value[name] for name in ("role", "model", "id", "created_at", "from_device") if name in value}
        text = json.dumps({**kept, "content": message.content[:_CUT_CONTENT_CHARS], "cut": True}, ensure_ascii=False)
    return {"message_id": str(message.id) if message.id is not None else f"lost-{index}", "data": _plain(text)}


def _describe_turn(turn: LiveTurn, shown: Callable[[str], str]) -> dict[str, Any]:
    """Write a running turn with its newest events.

    Args:
        turn: The turn.
        shown: Writes the JSON of an event for a phone.

    Returns:
        The id, the start and the JSON ``{"events": [...], "cut": bool}``. ``cut`` tells that older events are gone.
    """
    newest: list[str] = []
    left = _TURN_CHARS
    for text in reversed(turn.texts):
        left -= len(text)
        if left < 0:
            break
        newest.append(shown(text))
    cut = "true" if turn.dropped or len(newest) < len(turn.texts) else "false"
    data = '{"events":[' + ",".join(reversed(newest)) + f'],"cut":{cut}}}'
    return {"turn_id": turn.id, "started_at": turn.started_at, "data": data}


def _is(value: str, schema: dict[str, Any]) -> bool:
    """Tell whether the contract allows a text.

    Args:
        value: The text.
        schema: Its schema.

    Returns:
        False for text that must stay out.
    """
    try:
        _check(value, schema)
    except RemoteControlError:
        return False
    return True


def _plain(text: str) -> str:
    """Return text that UTF-8 can hold.

    Args:
        text: Any text.

    Returns:
        The text with a question mark for each lone surrogate.
    """
    return text.encode("utf-8", "replace").decode()


def _micros(value: datetime) -> int:
    """Write a stored time as microseconds.

    Args:
        value: The time. SQLite in the tests returns it with no zone.

    Returns:
        The microseconds since 1970.
    """
    since = (value if value.tzinfo else value.replace(tzinfo=UTC)) - datetime(1970, 1, 1, tzinfo=UTC)
    return since.days * 86_400_000_000 + since.seconds * 1_000_000 + since.microseconds


def _read_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    """Read the place of a page.

    Args:
        cursor: ``next_cursor`` from a phone.

    Returns:
        The time and the chat id of the last row before the page, or ``None`` for a wrong cursor.
    """
    micros, _, chat_id = (cursor or "").partition(":")
    if not chat_id or not micros.isascii() or not micros.isdigit() or len(micros) > 17:
        return None
    try:
        return datetime.fromtimestamp(int(micros) // 1_000_000, UTC).replace(
            microsecond=int(micros) % 1_000_000
        ), chat_id
    except (OverflowError, ValueError, OSError):
        return None
