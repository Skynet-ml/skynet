"""Tests for the push signals of a computer chat (SKY-1738)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from core.local.remote.handlers import notify
from core.local.remote.handlers.notify import (
    DONE_SECONDS,
    GIVE_UP_SECONDS,
    MAX_SEEN,
    RETRY_SECONDS,
    WINDOW_USE_FILE,
    PushSignals,
    Signal,
    SignalType,
    window_in_use,
)

NEEDS_YOU, DONE, FAILED, ANSWERED = SignalType


class Computer:
    """A computer with a clock that only the test moves, and a server that keeps each signal."""

    def __init__(self, path: Path) -> None:
        """Start the backend for the first time.

        Args:
            path: The file of the signals.
        """
        self.path = path
        self.time = 1000.0
        self.at_desk = False
        self.taken_out: set[str] = set()
        self.sent: list[Signal] = []
        self.errors: list[Exception] = []
        self.gate: asyncio.Event | None = None
        self.sending = asyncio.Event()
        self.restart()

    def restart(self) -> None:
        """Start the backend again. Only the file stays."""
        self.signals = PushSignals(
            self.path,
            send=self._send,
            allowed=self._allowed,
            at_desk=lambda: self.at_desk,
            now=lambda: self.time,
        )

    async def _allowed(self, chat_id: str) -> bool:
        """Tell whether a phone may see a chat.

        Args:
            chat_id: The chat.

        Returns:
            False for a chat that the person took out.
        """
        return chat_id not in self.taken_out

    async def _send(self, signal: Signal) -> None:
        """Take one signal, after the gate opens.

        Args:
            signal: The signal.
        """
        self.sending.set()
        if self.gate:
            await self.gate.wait()
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append(signal)

    async def after(self, seconds: float = 0.0) -> list[tuple[str, str, str]]:
        """Move the clock and send what is due.

        Args:
            seconds: The seconds to move.

        Returns:
            All signals until now, as type, chat and event.
        """
        self.time += seconds
        await self.signals.send_due()
        return [(signal.type.value, signal.chat_id, signal.event_id) for signal in self.sent]


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    """Give a computer with phone control on and nobody at the desk.

    Args:
        tmp_path: The folder of the test.

    Returns:
        The computer.
    """
    return Computer(tmp_path / "state" / "push-signals.json")


async def test_each_change_gives_its_signal(computer: Computer) -> None:
    """A request and a failed end send one signal at once, and a good end after 5 seconds."""
    computer.signals.waiting("a", "call", "e1")
    computer.signals.ended("b", "e2", DONE)
    computer.signals.ended("c", "e3", FAILED)
    assert await computer.after() == [("needs_you", "a", "e1"), ("failed", "c", "e3")]
    assert (await computer.after(DONE_SECONDS))[2:] == [("done", "b", "e2")]


async def test_a_queued_message_drops_the_done_before_it(computer: Computer) -> None:
    """The chat goes on, so its first end is no news. A failed end and the end of another chat still go out."""
    for chat, event, end in (("a", "e1", DONE), ("b", "e2", DONE), ("c", "e3", FAILED)):
        computer.signals.ended(chat, event, end)
    computer.signals.started("a")
    computer.signals.started("c")
    assert await computer.after(DONE_SECONDS) == [("done", "b", "e2"), ("failed", "c", "e3")]
    computer.signals.ended("a", "e1", DONE)
    computer.signals.ended("a", "e4", DONE)
    assert (await computer.after(DONE_SECONDS))[2:] == [("done", "a", "e4")]


async def test_an_answer_during_the_look_at_the_chat_sends_nothing(computer: Computer) -> None:
    """The database answers later than the person."""

    async def answer(_chat_id: str) -> bool:
        """Let the person answer first."""
        computer.signals.answered("a", "1")
        return True

    computer.signals._allowed = answer
    computer.signals.waiting("a", "1", "e1")
    assert await computer.after() == []


async def test_a_signal_has_only_a_type_a_chat_and_an_event(computer: Computer) -> None:
    """Nothing else can reach the server, so no title and no text can."""
    computer.signals.waiting("a", "call", "e1")
    await computer.after()
    assert asdict(computer.sent[0]) == {"type": "needs_you", "chat_id": "a", "event_id": "e1"}


async def test_a_stopped_turn_sends_nothing(computer: Computer) -> None:
    """The person who stopped the turn knows it."""
    computer.signals.ended("a", "e1", None)
    assert await computer.after() == []


async def test_one_signal_for_each_event_also_after_a_restart(computer: Computer) -> None:
    """A repeated event sends nothing: before the send, after it, and after a restart."""
    for _ in range(2):
        computer.signals.ended("a", "e1", DONE)
        computer.signals.waiting("b", "call", "e2")
    assert len(await computer.after(DONE_SECONDS)) == 2
    computer.signals.ended("a", "e1", DONE)
    computer.signals.waiting("b", "call", "e2")
    assert len(await computer.after(DONE_SECONDS)) == 2
    computer.restart()
    computer.signals.ended("a", "e1", DONE)
    assert [signal for signal in await computer.after(DONE_SECONDS) if signal[0] == "done"] == [("done", "a", "e1")]


async def test_one_signal_for_a_request_with_a_new_event_id(computer: Computer) -> None:
    """A new event log can give the same request a new id. Another chat can use the same call id."""
    computer.signals.waiting("a", "call", "e1")
    computer.signals.waiting("a", "call", "e2")
    await computer.after()
    computer.signals.waiting("a", "call", "e3")
    computer.signals.waiting("b", "call", "e4")
    assert await computer.after() == [("needs_you", "a", "e1"), ("needs_you", "b", "e4")]


async def test_an_end_that_the_person_sees_at_the_desk_sends_nothing(computer: Computer) -> None:
    """The end is on the screen of the person. It also sends nothing after the person left."""
    computer.at_desk = True
    computer.signals.ended("a", "e1", DONE)
    computer.signals.ended("b", "e2", FAILED)
    computer.at_desk = False
    computer.signals.ended("a", "e1", DONE)
    assert await computer.after(GIVE_UP_SECONDS) == []


async def test_a_request_at_the_desk_goes_out_after_60_seconds(computer: Computer) -> None:
    """A request that still waits then goes out one time, also when the person still uses the window."""
    computer.at_desk = True
    computer.signals.waiting("a", "call", "e1")
    assert await computer.after(59.9) == []
    assert await computer.after(0.1) == [("needs_you", "a", "e1")]
    assert len(await computer.after(600)) == 1


async def test_an_answer_or_an_end_within_60_seconds_sends_nothing(computer: Computer) -> None:
    """Only the request of the answer stops to wait. The end of a turn ends each request of its chat."""
    computer.at_desk = True
    for chat, call, event in (("a", "1", "e1"), ("a", "2", "e2"), ("b", "1", "e3"), ("c", "1", "e4")):
        computer.signals.waiting(chat, call, event)
    computer.signals.answered("a", "1")
    computer.signals.ended("b", "e5", DONE)
    assert await computer.after(60) == [("needs_you", "a", "e2"), ("needs_you", "c", "e4")]


async def test_an_answer_removes_the_push(computer: Computer) -> None:
    """An answer from any device sends the event of the push one time."""
    computer.signals.waiting("a", "1", "e1")
    computer.signals.waiting("a", "2", "e2")
    await computer.after()
    computer.signals.answered("a", "1")
    computer.signals.answered("a", "1")
    assert (await computer.after())[2:] == [("answered", "a", "e1")]
    computer.signals.ended("a", "e3", DONE)
    assert (await computer.after(DONE_SECONDS))[3:] == [("answered", "a", "e2"), ("done", "a", "e3")]


async def test_a_chat_that_is_taken_out_sends_nothing(computer: Computer) -> None:
    """The person can take a chat out before the event, and during the wait. An answer still removes a shown push."""
    computer.signals.waiting("late", "1", "e0")
    await computer.after()
    computer.taken_out = {"a", "late"}
    computer.at_desk = True
    computer.signals.waiting("b", "1", "e1")
    computer.at_desk = False
    computer.signals.waiting("a", "1", "e2")
    computer.signals.ended("a", "e3", DONE)
    computer.signals.answered("late", "1")
    computer.taken_out.add("b")
    assert await computer.after(60) == [("needs_you", "late", "e0"), ("answered", "late", "e0")]


async def test_a_signal_with_a_lost_answer_goes_away_with_the_chat(computer: Computer) -> None:
    """The server can have the signal, so the phone can show it when the person takes the chat out."""
    computer.errors = [OSError()]
    computer.signals.waiting("a", "1", "e1")
    await computer.after()
    computer.taken_out = {"a"}
    assert await computer.after(30) == [("answered", "a", "e1")]


async def test_an_answer_during_the_send_removes_the_push(computer: Computer) -> None:
    """The answer goes out after the signal, not before it."""
    computer.gate = asyncio.Event()
    computer.signals.waiting("a", "1", "e1")
    sending = asyncio.create_task(computer.signals.send_due())
    await computer.sending.wait()
    computer.signals.answered("a", "1")
    computer.gate.set()
    await sending
    assert await computer.after() == [("needs_you", "a", "e1"), ("answered", "a", "e1")]


async def test_two_chats_during_one_send(computer: Computer) -> None:
    """An answer in one chat and a new request in another one do not mix during a send."""
    computer.gate = asyncio.Event()
    computer.signals.waiting("a", "1", "e1")
    computer.signals.waiting("b", "1", "e2")
    sending = asyncio.create_task(computer.signals.send_due())
    await computer.sending.wait()
    computer.signals.answered("b", "1")
    computer.signals.waiting("c", "1", "e3")
    computer.gate.set()
    await sending
    assert await computer.after() == [("needs_you", "a", "e1"), ("needs_you", "c", "e3")]


async def test_a_failed_send_goes_out_again(computer: Computer) -> None:
    """The next try has the same event id, and the other chats do not wait for it."""
    computer.errors = [ConnectionError()]
    computer.signals.waiting("a", "1", "e1")
    computer.signals.ended("b", "e2", FAILED)
    assert await computer.after() == [("failed", "b", "e2")]
    computer.signals.waiting("a", "1", "e1")
    assert len(await computer.after(RETRY_SECONDS - 1)) == 1
    assert (await computer.after(1))[1:] == [("needs_you", "a", "e1")]


async def test_a_lost_signal_with_an_answer_removes_its_push(computer: Computer) -> None:
    """The server can have a signal that looks failed here."""
    computer.errors = [ConnectionError()]
    computer.signals.waiting("a", "1", "e1")
    await computer.after()
    computer.signals.answered("a", "1")
    assert await computer.after(RETRY_SECONDS) == [("answered", "a", "e1")]


async def test_an_old_signal_does_not_go_out(computer: Computer) -> None:
    """After 15 minutes without a server the push helps nobody."""
    computer.errors = [ConnectionError()]
    computer.signals.ended("a", "e1", FAILED)
    await computer.after()
    assert await computer.after(GIVE_UP_SECONDS) == []


async def test_a_request_that_waits_over_a_break_keeps_its_push(computer: Computer) -> None:
    """Phone control goes off and on. Only the requests that got their answer in between end."""
    computer.signals.waiting("a", "1", "e1")
    computer.signals.waiting("b", "1", "e2")
    await computer.after()
    computer.errors = [RuntimeError(), RuntimeError()]
    computer.signals.waiting("c", "1", "e3")
    computer.signals.waiting("d", "1", "e4")
    await computer.after()
    computer.signals.resume([("a", "1"), ("c", "1")])
    assert sorted((await computer.after())[2:]) == [("answered", "b", "e2"), ("answered", "d", "e4")]
    assert (await computer.after(RETRY_SECONDS))[4:] == [("needs_you", "c", "e3")]
    computer.signals.answered("a", "1")
    assert (await computer.after())[5:] == [("answered", "a", "e1")]


async def test_a_signal_waits_while_nobody_can_tell_who_sees_the_chat(computer: Computer) -> None:
    """Phone control can go off just before the send. The signal goes out when it is on again."""
    allowed = computer.signals._allowed

    async def off(_chat_id: str) -> bool:
        """Refuse as the bridge does while phone control is off."""
        raise RuntimeError

    computer.signals._allowed = off
    computer.signals.waiting("a", "1", "e1")
    assert await computer.after() == []
    computer.signals._allowed = allowed
    assert await computer.after(RETRY_SECONDS) == [("needs_you", "a", "e1")]


async def test_a_restart_ends_the_requests(computer: Computer) -> None:
    """The turns end with the backend: a sent push goes away, and a request that waited sends nothing."""
    computer.signals.waiting("a", "1", "e1")
    await computer.after()
    computer.at_desk = True
    computer.signals.waiting("b", "1", "e2")
    computer.restart()
    computer.restart()
    assert await computer.after(60) == [("needs_you", "a", "e1"), ("answered", "a", "e1")]
    computer.restart()
    assert len(await computer.after()) == 2


async def test_an_end_that_is_not_out_yet_goes_out_after_a_restart(computer: Computer) -> None:
    """A good end in its 5 seconds and a failed end without a server go out one time."""
    computer.errors = [ConnectionError()]
    computer.signals.ended("b", "e2", FAILED)
    await computer.after()
    computer.signals.ended("a", "e1", DONE)
    computer.restart()
    computer.restart()
    computer.signals.resume([])
    computer.signals.ended("a", "e1", DONE)
    assert await computer.after() == [("failed", "b", "e2")]
    assert (await computer.after(DONE_SECONDS))[1:] == [("done", "a", "e1")]
    computer.restart()
    computer.signals.ended("a", "e1", DONE)
    computer.signals.ended("b", "e2", FAILED)
    assert len(await computer.after(DONE_SECONDS)) == 2


async def test_a_restart_does_not_make_an_end_younger(computer: Computer) -> None:
    """The 15 minutes count from the end of the turn, also while the backend is off."""
    computer.errors = [ConnectionError(), ConnectionError()]
    computer.signals.ended("a", "e1", FAILED)
    computer.time += GIVE_UP_SECONDS / 2
    computer.restart()
    await computer.after()
    computer.time += GIVE_UP_SECONDS / 2 - 1
    computer.restart()
    await computer.after()
    assert (computer.errors, computer.sent) == ([], [])
    computer.time += 1
    computer.restart()
    assert await computer.after() == []
    assert json.loads(computer.path.read_text(encoding="utf-8")) == {"seen": ["e1"], "open": {}, "ends": []}


async def test_the_rules_for_an_end_also_apply_after_a_restart(computer: Computer) -> None:
    """A new turn drops a good end, and a chat that the person took out sends nothing."""
    for chat, event, end in (("a", "e1", DONE), ("b", "e2", DONE), ("c", "e3", FAILED)):
        computer.signals.ended(chat, event, end)
    computer.restart()
    computer.signals.started("a")
    computer.signals.started("c")
    computer.taken_out = {"b"}
    assert await computer.after(DONE_SECONDS) == [("failed", "c", "e3")]


async def test_an_end_that_the_person_sees_after_the_restart_sends_nothing(computer: Computer) -> None:
    """The person opened the app again and uses its window."""
    computer.signals.ended("a", "e1", DONE)
    computer.at_desk = True
    computer.restart()
    computer.at_desk = False
    assert await computer.after(DONE_SECONDS) == []


async def test_the_file_has_only_ids_types_and_times(computer: Computer) -> None:
    """No title and no text can reach the disk."""
    computer.signals.ended("a", "e1", DONE)
    assert json.loads(computer.path.read_text(encoding="utf-8")) == {
        "seen": [],
        "open": {},
        "ends": [["done", "a", "e1", 1000.0 + GIVE_UP_SECONDS]],
    }


@pytest.mark.parametrize(
    "ends", ["", ', "ends": null', ', "ends": 1', ', "ends": [["done"]]', ', "ends": [["x", "a", "e3", 2000]]']
)
async def test_a_file_without_good_ends_keeps_the_rest(computer: Computer, ends: str) -> None:
    """An older version wrote no ends, and damaged ones must not cost the sent events.

    Args:
        computer: The computer.
        ends: The part of the file with the ends.
    """
    computer.path.parent.mkdir()
    computer.path.write_text(f'{{"seen": ["e1"], "open": {{"e2": "b"}}{ends}}}', encoding="utf-8")
    computer.restart()
    computer.signals.ended("a", "e1", FAILED)
    assert await computer.after() == [("answered", "b", "e2")]


async def test_an_end_that_is_already_seen_does_not_come_back(computer: Computer) -> None:
    """The list of the sent events wins."""
    computer.path.parent.mkdir()
    computer.path.write_text('{"seen": ["e1"], "open": {}, "ends": [["failed", "a", "e1", 1900]]}', encoding="utf-8")
    computer.restart()
    assert await computer.after() == []


async def test_a_stop_of_the_app_during_the_send(computer: Computer) -> None:
    """The server can have the signal, so the next start removes its push."""
    computer.gate = asyncio.Event()
    computer.signals.waiting("a", "1", "e1")
    running = asyncio.create_task(computer.signals.run())
    await computer.sending.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    computer.gate = None
    computer.restart()
    assert await computer.after() == [("answered", "a", "e1")]


async def test_the_task_sends_a_new_signal_at_once(computer: Computer) -> None:
    """A signal wakes the task while it waits for nothing and while it waits for a later one."""
    running = asyncio.create_task(computer.signals.run())
    computer.at_desk = True
    computer.signals.waiting("a", "1", "e1")
    await asyncio.sleep(0)
    computer.at_desk = False
    computer.signals.ended("b", "e2", FAILED)
    await asyncio.wait_for(computer.sending.wait(), 5)
    running.cancel()
    assert [signal.event_id for signal in computer.sent] == ["e2"]


@pytest.mark.parametrize("steps", [0, 1, 2])
async def test_a_stop_that_comes_with_a_new_signal_ends_the_task(computer: Computer, steps: int) -> None:
    """A stop in the same moment as a report still ends the task, so phone control can turn off.

    Args:
        computer: The computer.
        steps: The steps of the event loop between the report and the stop.
    """
    computer.at_desk = True
    computer.signals.waiting("chat", "call", "event")
    running = asyncio.create_task(computer.signals.run())
    await asyncio.sleep(0.01)

    computer.signals.waiting("other", "call", "event-2")
    for _ in range(steps):
        await asyncio.sleep(0)
    running.cancel()
    done, _ = await asyncio.wait({running}, timeout=1.0)
    running.cancel()

    assert running in done


async def test_the_task_wakes_up_for_a_request_that_still_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No other event wakes the task when the time of a request comes.

    Args:
        tmp_path: The folder of the test.
        monkeypatch: Makes the 60 seconds short.
    """

    async def allow(_chat_id: str) -> bool:
        """Show each chat."""
        return True

    monkeypatch.setattr(notify, "WAIT_SECONDS", 0.1)
    sent: asyncio.Queue[Signal] = asyncio.Queue()
    signals = PushSignals(tmp_path / "s.json", send=sent.put, allowed=allow, at_desk=lambda: True)
    running = asyncio.create_task(signals.run())
    signals.waiting("a", "1", "e1")
    await asyncio.sleep(0.02)
    assert sent.empty()
    assert (await asyncio.wait_for(sent.get(), 5)).event_id == "e1"
    running.cancel()


@pytest.mark.parametrize("text", ["", "{", "[]", '{"seen": 1, "open": {}}', '{"seen": [], "open": []}'])
async def test_a_damaged_file_starts_empty(computer: Computer, text: str) -> None:
    """A damaged file must not stop the backend or a push.

    Args:
        computer: The computer.
        text: The content of the file.
    """
    computer.path.parent.mkdir()
    computer.path.write_text(text, encoding="utf-8")
    computer.restart()
    computer.signals.ended("a", "e1", FAILED)
    assert await computer.after() == [("failed", "a", "e1")]


async def test_a_disk_that_refuses_the_file_does_not_stop_a_push(computer: Computer) -> None:
    """A file stands where the folder must be."""
    computer.path.parent.write_text("", encoding="utf-8")
    computer.signals.ended("a", "e1", FAILED)
    assert await computer.after() == [("failed", "a", "e1")]


async def test_the_file_stays_small(computer: Computer) -> None:
    """The file keeps the newest events only."""
    for number in range(MAX_SEEN + 5):
        computer.signals.ended("a", f"e{number}", DONE)
    await computer.after(DONE_SECONDS)
    seen = json.loads(computer.path.read_text(encoding="utf-8"))["seen"]
    assert (len(seen), seen[-1]) == (MAX_SEEN, f"e{MAX_SEEN + 4}")


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        ({"focused": True, "used_at": 940_001}, True),
        ({"focused": True, "used_at": 1_000_002}, True),
        ({"focused": True, "used_at": 940_000}, False),
        ({"focused": True, "used_at": 5_000_000}, False),
        ({"focused": False, "used_at": 1_000_000}, False),
        ({"focused": True, "used_at": None}, False),
        ({"focused": True}, False),
        ([], False),
        (None, False),
    ],
)
def test_the_window_is_in_use(tmp_path: Path, use: object, expected: bool) -> None:
    """Focus and a use in the last minute are both necessary.

    Args:
        tmp_path: The folder of the test.
        use: The content of the file, or ``None`` for no file.
        expected: Whether the person uses the window.
    """
    if use is not None:
        (tmp_path / WINDOW_USE_FILE).write_text(json.dumps(use), encoding="utf-8")
    assert window_in_use(tmp_path, 1000.0) is expected
