"""Tell the paired phones that a chat needs the person or ended (SKY-1738). [INTERNAL]

The bridge reports each request that waits, each answer and each end of a turn to
:class:`PushSignals`. That class decides which signal goes out and when. A signal has
only a type, the opaque chat id and the event id: never a title or a text.

The server sends one push for each type and event id, so a signal can go out again
when nobody knows if the server got it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from collections.abc import Awaitable, Callable, Collection
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

logger = logging.getLogger(__name__)

# The desktop main process writes it into the local state folder: ``focused``, and ``used_at`` in epoch ms.
WINDOW_USE_FILE = "window-use.json"
IN_USE_SECONDS = 60.0
WAIT_SECONDS = 60.0
RETRY_SECONDS = 30.0
SEND_SECONDS = 15.0
# A queued message starts within this time, and then the chat is not done.
DONE_SECONDS = 5.0
# An approval waits this long, and an older push helps nobody.
GIVE_UP_SECONDS = 900.0
MAX_SEEN = 500


class SignalType(StrEnum):
    """What a signal tells. ``answered`` shows no push: it removes the ``needs_you`` push with the same event id."""

    NEEDS_YOU = "needs_you"
    DONE = "done"
    FAILED = "failed"
    ANSWERED = "answered"


@dataclass(frozen=True)
class Signal:
    """All that the server gets. ``event_id`` must stay unique after a restart, or the server drops a new push."""

    type: SignalType
    chat_id: str
    event_id: str


# Signs a signal with the computer key and sends it. It returns when the server took or refused the signal,
# and raises when a new try can help.
SendSignal = Callable[[Signal], Awaitable[None]]


@dataclass(eq=False)
class _Waiting:
    """A signal that is not out yet. ``call_id`` is the request of a ``needs_you``."""

    signal: Signal
    due: float
    end: float
    call_id: str = ""
    tried: bool = False


def window_in_use(state_dir: Path, now: float) -> bool:
    """Tell whether the desktop window has the focus and the person used it in the last minute.

    Args:
        state_dir: The local state folder.
        now: The time in epoch seconds.

    Returns:
        True when the person sees the chat at the desk. An unreadable file says no, so that a push is never lost.
    """
    try:
        use = json.loads((state_dir / WINDOW_USE_FILE).read_text(encoding="utf-8"))
        # The window can write after ``now`` was read, so the difference can be below zero.
        return use["focused"] is True and abs(now - use["used_at"] / 1000) < IN_USE_SECONDS
    except (OSError, ValueError, TypeError, KeyError):
        return False


class PushSignals:
    """Decides which signals the server gets. Call all methods on the event loop, and keep one :meth:`run` task."""

    def __init__(
        self,
        path: Path,
        *,
        send: SendSignal,
        allowed: Callable[[str], Awaitable[bool]],
        at_desk: Callable[[], bool],
        now: Callable[[], float] = time.time,
    ) -> None:
        """Read what the last start of the backend sent.

        Args:
            path: The file with the ids of the sent events and the ends that are not out, in the local state folder.
            send: Signs and sends one signal.
            allowed: Tells whether a phone can see a chat now. It raises when nobody can tell, so the signal waits.
            at_desk: Tells whether the person uses the desktop window now, see :func:`window_in_use`.
            now: The wall clock. It also runs while the computer sleeps.
        """
        self._path = path
        self._send = send
        self._allowed = allowed
        self._at_desk = at_desk
        self._now = now
        self._wake = asyncio.Event()
        self._queue: list[_Waiting] = []
        # The sent ``needs_you`` signals with no answer yet: event id to chat and call.
        self._open: dict[str, tuple[str, str]] = {}
        self._seen: dict[str, None] = {}
        self._load()

    def resume(self, waiting: Collection[tuple[str, str]]) -> None:
        """Go on after a time without reports, because phone control was off.

        Args:
            waiting: The chat and the call of each request that still waits. The others got their answer in between.
        """
        asked = [(item.signal.chat_id, item.call_id) for item in self._queue if item.call_id]
        for chat_id, call_id in {*asked, *self._open.values()} - set(waiting):
            self._close(chat_id, call_id)
        self._save()

    def waiting(self, chat_id: str, call_id: str, event_id: str) -> None:
        """Report an approval or a question that waits for the person.

        Args:
            chat_id: The opaque id of the chat.
            call_id: The id of the request.
            event_id: The id of the event.
        """
        calls = [(item.signal.chat_id, item.call_id) for item in self._queue]
        # A new event log can repeat the same request with a new event id.
        if self._is_known(event_id) or (chat_id, call_id) in [*calls, *self._open.values()]:
            return
        self._add(Signal(SignalType.NEEDS_YOU, chat_id, event_id), call_id, WAIT_SECONDS if self._at_desk() else 0.0)

    def answered(self, chat_id: str, call_id: str) -> None:
        """Report that a request does not wait any more: an answer from any device, or the end of its time.

        Args:
            chat_id: The opaque id of the chat.
            call_id: The id of the request.
        """
        self._close(chat_id, call_id)
        self._save()

    def started(self, chat_id: str) -> None:
        """Report a new turn, such as a queued message. The good end of the turn before it is no news any more.

        Args:
            chat_id: The opaque id of the chat.
        """
        for item in list(self._queue):
            if item.signal.type is SignalType.DONE and item.signal.chat_id == chat_id:
                self._queue.remove(item)
                self._note(item.signal.event_id)
        self._save()

    def ended(self, chat_id: str, event_id: str, end: str | None) -> None:
        """Report the end of a turn. No request of the chat waits after it.

        Args:
            chat_id: The opaque id of the chat.
            event_id: The id of the event.
            end: ``done``, ``failed``, or ``None`` for a turn that was stopped or cut off, so no answer is ready.
        """
        self._close(chat_id, None)
        if end is not None and not self._is_known(event_id):
            if self._at_desk():
                self._note(event_id)
            else:
                self._add(Signal(SignalType(end), chat_id, event_id), delay=DONE_SECONDS if end == "done" else 0.0)
        self._save()

    async def run(self) -> None:
        """Send each signal when its time comes, until the task is cancelled."""
        while True:
            self._wake.clear()
            await self.send_due()
            due = min((item.due for item in self._queue), default=None)
            # Python 3.11's wait_for drops a cancel that comes together with the wake.
            with suppress(TimeoutError):
                async with asyncio.timeout(None if due is None else max(due - self._now(), 0.0)):
                    await self._wake.wait()

    async def send_due(self) -> None:
        """Send the signals whose time came, the oldest first and one at a time."""
        # Each await can change the queue, so look again before each send.
        while item := next((item for item in self._queue if item.due <= self._now()), None):
            try:
                # A removal shows nothing, so it also goes out for a chat that the person took out.
                is_removal = item.signal.type is SignalType.ANSWERED
                is_shown = is_removal or await self._allowed(item.signal.chat_id)
                if item not in self._queue:
                    continue
                if self._now() >= item.end or not is_shown:
                    self._queue.remove(item)
                    self._note(item.signal.event_id)
                    # The server can have a signal whose answer did not arrive.
                    if item.signal.type is SignalType.NEEDS_YOU and item.tried:
                        self._add(Signal(SignalType.ANSWERED, item.signal.chat_id, item.signal.event_id))
                else:
                    item.tried = True
                    async with asyncio.timeout(SEND_SECONDS):
                        await self._send(item.signal)
                    self._sent(item)
            except Exception:
                logger.warning("A push signal was not sent", exc_info=True)
                item.due = self._now() + RETRY_SECONDS
            finally:
                # Also when the app stops during a send, because the server can have the signal.
                self._save()

    def _sent(self, item: _Waiting) -> None:
        """Note a signal that the server has.

        Args:
            item: The signal. It left the queue when its request got an answer during the send.
        """
        if item in self._queue:
            self._queue.remove(item)
            self._note(item.signal.event_id)
            if item.signal.type is SignalType.NEEDS_YOU:
                self._open[item.signal.event_id] = (item.signal.chat_id, item.call_id)

    def _close(self, chat_id: str, call_id: str | None) -> None:
        """End the wait of the requests of a chat.

        Args:
            chat_id: The chat.
            call_id: The request, or ``None`` for each request of the chat.
        """
        for item in list(self._queue):
            signal = item.signal
            if signal.type is SignalType.NEEDS_YOU and signal.chat_id == chat_id and call_id in (None, item.call_id):
                self._queue.remove(item)
                self._note(signal.event_id)
                # The server can have a signal whose answer did not arrive.
                if item.tried:
                    self._add(Signal(SignalType.ANSWERED, chat_id, signal.event_id))
        for event_id, (chat, call) in list(self._open.items()):
            if chat == chat_id and call_id in (None, call):
                del self._open[event_id]
                self._add(Signal(SignalType.ANSWERED, chat_id, event_id))

    def _add(self, signal: Signal, call_id: str = "", delay: float = 0.0) -> None:
        """Put a signal into the queue.

        Args:
            signal: The signal.
            call_id: The request of a ``needs_you``.
            delay: The seconds until it goes out.
        """
        now = self._now()
        self._queue.append(_Waiting(signal, now + delay, now + GIVE_UP_SECONDS, call_id))
        self._wake.set()

    def _is_known(self, event_id: str) -> bool:
        """Tell whether an event had its signal, or waits for it.

        Args:
            event_id: The event.

        Returns:
            True for a repeated event.
        """
        return event_id in self._seen or any(item.signal.event_id == event_id for item in self._queue)

    def _note(self, event_id: str) -> None:
        """Remember an event that needs no signal any more.

        Args:
            event_id: The event.
        """
        self._seen[event_id] = None
        while len(self._seen) > MAX_SEEN:
            del self._seen[next(iter(self._seen))]

    def _load(self) -> None:
        """Read the file. No turn lives through a restart, so no request of the last start waits any more."""
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
            self._seen = {str(event_id): None for event_id in stored["seen"]}
            waited = {str(event_id): str(chat_id) for event_id, chat_id in stored["open"].items()}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return
        for event_id, chat_id in waited.items():
            self._add(Signal(SignalType.ANSWERED, chat_id, event_id))
        try:
            ends = [
                (Signal(SignalType(kind), str(chat_id), str(event_id)), float(end))
                # An older version wrote no ends.
                for kind, chat_id, event_id, end in stored.get("ends", [])
            ]
        except (ValueError, TypeError):
            return
        for signal, end in ends:
            if self._is_known(signal.event_id):
                continue
            if self._at_desk():
                self._note(signal.event_id)
            else:
                # The hold starts again, but the age counts from the end of the turn.
                due = self._now() + (DONE_SECONDS if signal.type is SignalType.DONE else 0.0)
                self._queue.append(_Waiting(signal, due, end))

    def _save(self) -> None:
        """Replace the file in one step. A full disk must not stop a turn or a push."""
        opened = {event_id: chat_id for event_id, (chat_id, _) in self._open.items()}
        for item in self._queue:
            # The phone can show the push of these too: its removal is not out, or no answer came.
            if item.signal.type is SignalType.ANSWERED or (item.signal.type is SignalType.NEEDS_YOU and item.tried):
                opened[item.signal.event_id] = item.signal.chat_id
        ends = [
            (item.signal.type, item.signal.chat_id, item.signal.event_id, item.end)
            for item in self._queue
            if item.signal.type in (SignalType.DONE, SignalType.FAILED)
        ]
        stored = {"seen": list(self._seen), "open": opened, "ends": ends}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(dir=self._path.parent, prefix=f"{self._path.name}.", suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(stored, stream)
                Path(name).replace(self._path)
            finally:
                Path(name).unlink(missing_ok=True)
        except OSError:
            logger.warning("The sent push signals were not stored", exc_info=True)
