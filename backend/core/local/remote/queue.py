"""Keep the messages of phones that wait for the end of a turn (SKY-1706).

The queue of a chat is one row, so a restart of the app loses no message. A stop, an error and a restart hold the
queue: then nothing starts before a person says so. A message keeps the settings of the moment when it was sent.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...remote_control.protocol import NAME, QUEUE, WORD
from ...storage.models import ChatMediaModel, RemoteControlQueueModel
from .turns import TurnSettings

# Fewer than the contract allows, because each change of the queue goes out with all texts.
MAX_QUEUED = 20
# The queue also gets the texts that a turn did not read.
MOST_KEPT: int = QUEUE["properties"]["messages"]["maxItems"]


@dataclass(frozen=True)
class QueuedMessage:
    """One message that waits. ``problem`` is a short word: why it could not start."""

    phone_id: str
    device: str
    text: str = field(repr=False)
    settings: TurnSettings
    # The ids of the files, and their names for the screens.
    media: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    # The phone that sent the files, when another one edited the text.
    files_from: str = ""
    language: str | None = None
    time_zone: str | None = None
    id: str = field(default_factory=lambda: str(uuid4()))
    queued_at: int = field(default_factory=lambda: int(time.time() * 1000))
    problem: str = ""

    @property
    def file_owner(self) -> str:
        """Return the phone that sent the files. Only this one can use their ids again."""
        return self.files_from or self.phone_id

    def stored(self) -> dict[str, Any]:
        """Return the form that the database keeps."""
        return {
            "id": self.id,
            "phone_id": self.phone_id,
            "device": self.device,
            "text": self.text,
            "settings": self.settings.stored(),
            "media": [list(file) for file in self.media],
            "files_from": self.files_from,
            "language": self.language,
            "time_zone": self.time_zone,
            "queued_at": self.queued_at,
            "problem": self.problem,
        }

    @classmethod
    def read(cls, stored: Mapping[str, Any]) -> QueuedMessage:
        """Read what :meth:`stored` wrote.

        Args:
            stored: The stored value.

        Returns:
            The message.
        """
        values: dict[str, Any] = dict(stored)
        values["settings"] = TurnSettings.read(stored["settings"]) or TurnSettings()
        values["media"] = tuple((str(file[0]), str(file[1])) for file in stored["media"])
        return cls(**values)

    def shown(self, model: str | None) -> dict[str, Any]:
        """Write the message for a phone.

        Args:
            model: The id of its model as the phone may see it, or ``None``.

        Returns:
            One message of ``QUEUE``.
        """
        problem = self.problem if re.fullmatch(WORD["pattern"], self.problem) else ""
        return {
            "queued_message_id": self.id,
            "text": self.text,
            "media_names": [name[: NAME["maxLength"]] for _id, name in self.media],
            "permission_mode": self.settings.mode.value,
            "plan_mode": self.settings.plan,
            "queued_at": self.queued_at,
            "from_device": self.device,
            **({"model": model} if model else {}),
            **({"problem": problem} if problem else {}),
        }


@dataclass(frozen=True)
class Queue:
    """The queue of one chat. It cannot change; a change makes a new one."""

    held: bool = False
    messages: tuple[QueuedMessage, ...] = ()

    def find(self, message_id: str) -> QueuedMessage | None:
        """Return a message, or ``None`` when it does not wait any more.

        Args:
            message_id: Its id.
        """
        return next((message for message in self.messages if message.id == message_id), None)

    def without(self, message_id: str) -> Queue:
        """Return the queue without a message.

        Args:
            message_id: Its id.
        """
        return replace(self, messages=tuple(message for message in self.messages if message.id != message_id))

    def with_message(self, message: QueuedMessage) -> Queue:
        """Return the queue with a new form of a message, in the same place.

        Args:
            message: The message.
        """
        return replace(self, messages=tuple(message if old.id == message.id else old for old in self.messages))


class ChatQueues:
    """The queues of all chats of the local user. The state is for the event loop, and each change is stored first."""

    def __init__(self, engine: Engine, username: str, on_change: Callable[[str], None]) -> None:
        """Start with no queue.

        Args:
            engine: The local database.
            username: The local user.
            on_change: Called with the chat after each change, on the event loop.
        """
        self._engine = engine
        self._username = username
        self._on_change = on_change
        self._queues: dict[str, Queue] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def get(self, chat_id: str) -> Queue:
        """Return the queue of a chat.

        Args:
            chat_id: The chat.
        """
        return self._queues.get(chat_id, Queue())

    def all(self) -> dict[str, Queue]:
        """Return each queue with a message, by chat."""
        return dict(self._queues)

    async def load(self) -> None:
        """Read the queues when phone control starts, and hold each one: the turn before it did not end here."""

        def find() -> set[str]:
            """Find the chats with a queue in a worker thread."""
            with Session(self._engine) as session:
                return set(
                    session.scalars(
                        select(RemoteControlQueueModel.conversation_id).where(
                            RemoteControlQueueModel.username == self._username
                        )
                    )
                )

        def read(chat_id: str) -> Queue:
            """Hold and read one queue in a worker thread.

            Args:
                chat_id: The chat.
            """
            with Session(self._engine) as session, session.begin():
                row = session.scalar(
                    select(RemoteControlQueueModel).where(
                        RemoteControlQueueModel.conversation_id == chat_id,
                        RemoteControlQueueModel.username == self._username,
                    )
                )
                if row is None:
                    return Queue()
                row.held = True
                return Queue(True, tuple(QueuedMessage.read(message) for message in row.messages))

        for chat_id in await asyncio.to_thread(find) | set(self._queues):
            # Phone control can start again in the same process, while a queue changes.
            async with self._locks[chat_id]:
                queue = await asyncio.to_thread(read, chat_id)
                if queue.messages:
                    self._queues[chat_id] = queue
                else:
                    self._queues.pop(chat_id, None)

    async def change(
        self,
        chat_id: str,
        change: Callable[[Queue], Queue],
        commit: Callable[[], AbstractContextManager[None]] = nullcontext,
        returned: Sequence[str] = (),
    ) -> Queue:
        """Change a queue. A phone sees it only after it is stored.

        Args:
            chat_id: The chat.
            change: Makes the new queue from the one of now. It can raise to change nothing.
            commit: The block around the database commit. It asks the limits again.
            returned: The ids of the files that go back to a draft. ``change`` can still fill it.

        Returns:
            The new queue.
        """
        async with self._locks[chat_id]:
            before = self.get(chat_id)
            after = change(before)
            if not after.messages:
                # An empty queue has nothing to hold, so the next message starts as usual.
                after = Queue()
            if after == before:
                return before
            try:
                await asyncio.to_thread(self._store, chat_id, after, commit, returned)
            except IntegrityError:
                # The desk deleted the chat, and the stored queue went with it.
                self._queues.pop(chat_id, None)
                raise
            if after.messages:
                self._queues[chat_id] = after
            else:
                self._queues.pop(chat_id, None)
        self._on_change(chat_id)
        return after

    async def hold(self, chat_id: str) -> None:
        """Hold a queue that cannot be stored. After a restart each queue is held, so the memory is enough.

        Args:
            chat_id: The chat.
        """
        async with self._locks[chat_id]:
            queue = self.get(chat_id)
            if queue.held or not queue.messages:
                return
            self._queues[chat_id] = replace(queue, held=True)
        self._on_change(chat_id)

    def _store(
        self,
        chat_id: str,
        queue: Queue,
        commit: Callable[[], AbstractContextManager[None]],
        returned: Sequence[str],
    ) -> None:
        """Write a queue. It runs in a worker thread.

        Args:
            chat_id: The chat.
            queue: Its queue.
            commit: The block around the commit.
            returned: The ids of the files that go back to a draft.
        """
        with Session(self._engine) as session:
            if queue.messages:
                session.merge(
                    RemoteControlQueueModel(
                        conversation_id=chat_id,
                        username=self._username,
                        held=queue.held,
                        messages=[message.stored() for message in queue.messages],
                    )
                )
            else:
                session.execute(
                    delete(RemoteControlQueueModel).where(RemoteControlQueueModel.conversation_id == chat_id)
                )
            if returned:
                # The queue kept an old file from the sweep of unsent files. The draft gets the usual time to send it.
                session.execute(
                    update(ChatMediaModel)
                    .where(
                        ChatMediaModel.id.in_(returned),
                        ChatMediaModel.username == self._username,
                        ChatMediaModel.conversation_id.is_(None),
                    )
                    .values(created_at=datetime.now(UTC))
                )
            with commit():
                session.commit()

    def shown(self, chat_id: str, shown_model: Callable[[str], tuple[str, str] | None]) -> dict[str, Any]:
        """Write the full queue of a chat for a phone.

        Args:
            chat_id: The chat.
            shown_model: Gives the id and the label of a real model value, or ``None``.

        Returns:
            A value of ``QUEUE``.
        """
        queue = self.get(chat_id)
        rows = []
        for message in queue.messages:
            known = shown_model(message.settings.model) if message.settings.model else None
            rows.append(message.shown(known[0] if known else None))
        return {"held": queue.held, "messages": rows}
