"""Tests for a chat sandbox that uses its reserved network traffic: the work stops, and the files stay (SKY-1408)."""

from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path
from typing import Any, cast

import pytest

from core.billing.vercel_usage import SANDBOX_NETWORK_BYTES_CAP
from core.service_gateway.agents import attachment_sandbox
from core.service_gateway.agents.attachment_sandbox import CUT_TRIES
from core.service_gateway.agents.chat_box_hold import BoxHold
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, DurableCopy
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import box_cents, open_holds, wait_for_deletes, wallet_charges

STOPPED = "used the 2 GB of network traffic"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RepoChat:
    """Give a chat whose boxes have a network, with one changed file in the open box.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Turns the network of each box on.

    Returns:
        The chat.
    """
    take = BoxHold.open
    monkeypatch.setattr(BoxHold, "open", lambda self, **_: take(self, network=True))
    rig = RepoChat(tmp_path, monkeypatch)
    rig.run("echo first > repo/kept.txt")
    return rig


def _use_reserve(chat: RepoChat, extra: int = 0) -> Any:
    """Let the open box use its reserve, and look at it as the timer does.

    Args:
        chat: The chat.
        extra: The bytes above the reserve that passed before the look.

    Returns:
        The box.
    """
    box = chat.boxes[-1]
    box.transferred = SANDBOX_NETWORK_BYTES_CAP + extra
    chat.now += 10
    chat.runner._on_timer()
    wait_for_deletes()
    return box


def _start_long(chat: RepoChat) -> int:
    """Start a command that gives no answer.

    Args:
        chat: The chat.

    Returns:
        Its session id.
    """
    chat.boxes[-1].hangs = "download-all"
    text = str(chat.runner.exec_command("download-all", yield_time_ms=250))
    found = re.search(r"session[^0-9]*(\d+)", text)
    assert found, text
    return int(found[1])


def _files_come_back(chat: RepoChat) -> None:
    """Check that the next message opens a new box with a new reserve and the same files.

    Args:
        chat: The chat.
    """
    boxes = len(chat.boxes)
    chat.runner.start_turn()
    text = chat.run("cat repo/kept.txt repo/late.txt")
    assert "first" in text
    assert "late" in text
    assert len(chat.boxes) == boxes + 1
    assert not chat.boxes[-1].stopped
    assert not cast(BoxHold, chat.runner._hold).transfer_spent()


def test_a_command_stops_at_the_reserve(chat: RepoChat) -> None:
    """The command ends with a plain reason, its files are saved, and the wallet pays the reserve and no more."""
    events: list[Any] = []
    chat.runner.set_step_listener(events.append)
    session = _start_long(chat)
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")

    box = _use_reserve(chat, extra=5 * SANDBOX_NETWORK_BYTES_CAP)

    assert (box.cut, box.stopped, box.halts) == (True, True, 0)
    assert STOPPED in chat.runner.write_stdin(session, yield_time_ms=5000)
    assert events[-1]["data"]["steps"] == [{"id": "traffic", "state": "failed"}]
    assert sum(wallet_charges(chat.engine)) == box_cents(10, transferred=SANDBOX_NETWORK_BYTES_CAP)
    assert open_holds(chat.engine) == 0

    # The same turn cannot spend a second reserve.
    assert STOPPED in chat.run("true")
    assert len(chat.boxes) == 1
    _files_come_back(chat)


def test_the_reserve_ends_during_a_model_call(chat: RepoChat) -> None:
    """With no command running, the box closes at once, and the next command of the turn does not run."""
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    box = _use_reserve(chat)

    assert box.stopped
    assert "did not run" in chat.run("echo ran > repo/ran.txt")
    assert len(chat.boxes) == 1
    _files_come_back(chat)
    assert "ran.txt" not in chat.run("ls repo")


def test_a_new_message_is_not_refused_for_the_traffic_of_the_turn_before(chat: RepoChat) -> None:
    """The box fills its reserve after the new message came, but no command of that message used it."""
    chat.runner.start_turn()
    box = _use_reserve(chat)
    assert box.stopped

    assert "first" in chat.run("cat repo/kept.txt")
    assert len(chat.boxes) == 2
    _use_reserve(chat)
    assert "did not run" in chat.run("true")
    assert len(chat.boxes) == 2


@pytest.mark.parametrize("first", ["user", "reserve", "both"])
def test_a_user_stop_at_the_same_moment(chat: RepoChat, first: str) -> None:
    """In each order there is one stop, one payment and the same files."""
    session = chat.runner.get(_start_long(chat))
    assert session is not None
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    steps = [lambda: chat.runner._end(session), lambda: _use_reserve(chat)]
    if first == "both":
        threads = [threading.Thread(target=step) for step in steps]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    else:
        for step in steps if first == "user" else reversed(steps):
            step()

    assert chat.boxes[0].stopped
    assert sum(wallet_charges(chat.engine)) == box_cents(10, transferred=SANDBOX_NETWORK_BYTES_CAP)
    assert open_holds(chat.engine) == 0
    _files_come_back(chat)


@pytest.mark.parametrize("saved", [True, False])
def test_a_restart_after_the_reserve(chat: RepoChat, saved: bool) -> None:
    """Another process continues with the saved files; it also pays no more for a box that was not closed yet."""
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    chat.objects.down = not saved
    box = _use_reserve(chat, extra=SANDBOX_NETWORK_BYTES_CAP)
    assert box.stopped is saved
    chat.runner.shutdown()
    chat.objects.down = False

    assert box.stopped
    assert sum(wallet_charges(chat.engine)) == box_cents(10, transferred=SANDBOX_NETWORK_BYTES_CAP)
    assert open_holds(chat.engine) == 0

    chat.runner = chat.open_runner()
    chat.select("dev")
    assert "first" in chat.run("cat repo/kept.txt")
    assert len(chat.boxes) == 2


def test_a_save_that_fails_is_tried_again_with_no_network(chat: RepoChat) -> None:
    """The box waits for its save with no network, runs nothing meanwhile, and a new message does not open it again."""
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    chat.objects.down = True
    box = _use_reserve(chat)
    assert (box.cut, box.stopped) == (True, False)

    chat.runner.start_turn()
    assert "still saves its files" in chat.run("true")
    chat.runner._on_timer()
    assert (box.cut, box.cut_calls, box.stopped) == (True, 1, False)

    chat.objects.down = False
    chat.runner._on_timer()
    assert box.stopped
    _files_come_back(chat)


def test_a_network_that_stays_on_closes_the_box_with_no_save(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A box above its reserve never saves with an open network: it ends at the last save, and the note says so."""
    calls: list[str] = []
    for name in ("save", "close"):
        real = getattr(DurableCopy, name)
        monkeypatch.setattr(
            DurableCopy, name, lambda *args, _n=name, _r=real, **kw: (calls.append(_n), _r(*args, **kw))[1]
        )
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    chat.boxes[-1].cut_failures = 99
    box = _use_reserve(chat)

    assert (box.cut, box.cut_calls, box.halts, box.stopped, calls) == (False, CUT_TRIES, 1, True, [])

    chat.runner.start_turn()
    text = chat.run("cat repo/kept.txt; ls repo")
    assert "could not turn off the network" in text
    assert "are lost" in text
    assert "first" in text
    assert "late.txt" not in text


def test_a_box_that_does_not_stop_keeps_nobody_waiting(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the provider refuses the stop, the timer returns, the wallet is settled and the next message works."""
    ended, box = threading.Event(), chat.boxes[-1]

    async def halt() -> None:
        """Last until the provider confirms the stop."""
        await asyncio.to_thread(ended.wait, 30)

    monkeypatch.setattr(box, "halt", halt)
    box.cut_failures = 99
    box.transferred = SANDBOX_NETWORK_BYTES_CAP
    chat.now += 10
    chat.runner._on_timer()
    try:
        assert not box.stopped
        # The provider counts the traffic only after the stop.
        assert sum(wallet_charges(chat.engine)) == box_cents(10)
        chat.runner.start_turn()
        assert "first" in chat.run("cat repo/kept.txt")
        assert len(chat.boxes) == 2
    finally:
        ended.set()
    wait_for_deletes()
    assert box.stopped
    assert sum(wallet_charges(chat.engine)) >= box_cents(10, transferred=SANDBOX_NETWORK_BYTES_CAP)
    # Only the new box still holds funds.
    assert open_holds(chat.engine) == 1


def test_a_network_that_goes_off_late_still_saves(chat: RepoChat) -> None:
    """The last try can work, also after failures that an earlier refusal counted, and then no file is lost."""
    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    chat.runner._cut_failures = CUT_TRIES
    chat.boxes[-1].cut_failures = CUT_TRIES - 1
    box = _use_reserve(chat)

    assert (box.cut, box.cut_calls, box.stopped) == (True, CUT_TRIES, True)
    assert chat.runner._cut_failures == CUT_TRIES - 1
    _files_come_back(chat)


def test_a_network_change_that_never_answers_does_not_keep_the_box(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each try has a time limit, so a silent provider cannot hold a box open that moves unpaid bytes."""

    async def silent() -> None:
        """Give no answer."""
        await asyncio.sleep(60)

    monkeypatch.setattr(attachment_sandbox, "_CUT_SECONDS", 0.01)
    monkeypatch.setattr(chat.boxes[-1], "disable_network", silent)
    box = _use_reserve(chat)

    assert (box.cut, box.stopped) == (False, True)


def test_a_new_message_does_not_wait_for_the_box(chat: RepoChat) -> None:
    """The route starts a turn on the event loop, so a setup or a save that holds the lock must not block it."""
    _use_reserve(chat)
    started = threading.Event()
    with chat.runner._box_lock:
        turn = threading.Thread(target=lambda: (chat.runner.start_turn(), started.set()), daemon=True)
        turn.start()
        assert started.wait(5)
    assert "first" in chat.run("cat repo/kept.txt")


def test_a_late_count_is_not_paid_above_the_reserve(chat: RepoChat) -> None:
    """The provider can count the transfer only after the stop, and then Skynet pays the part above the reserve."""
    box = chat.boxes[-1]
    box.late = 7 * SANDBOX_NETWORK_BYTES_CAP
    chat.now += IDLE_CLOSE_SECONDS + 1
    chat.runner._on_timer()

    assert box.stopped
    assert sum(wallet_charges(chat.engine)) == box_cents(IDLE_CLOSE_SECONDS + 1, transferred=SANDBOX_NETWORK_BYTES_CAP)
    chat.run("true")
    assert len(chat.boxes) == 2


@pytest.mark.parametrize("broken", [False, True])
def test_the_count_in_the_box_stops_it(chat: RepoChat, broken: bool) -> None:
    """The provider says 0 while the box runs, so Skynet reads its counters; an unreadable one is no 0 (NW-l-2)."""
    events: list[Any] = []
    chat.runner.set_step_listener(events.append)
    box = chat.boxes[-1]
    box.transferred = 5 if broken else SANDBOX_NETWORK_BYTES_CAP
    box.unreadable = broken
    assert box.network_use().transferred == 0
    (box.root / "repo/late.txt").write_text("late\n")

    chat.now += 10
    chat.runner._on_timer()
    wait_for_deletes()

    assert box.stopped
    assert events[-1]["data"]["steps"] == [{"id": "traffic_unknown" if broken else "traffic", "state": "failed"}]
    text = chat.run("true")
    assert ("could not measure" in text, STOPPED in text) == (broken, not broken)
    assert sum(wallet_charges(chat.engine)) == box_cents(10, transferred=box.transferred)
    _files_come_back(chat)


def test_a_box_with_no_paid_network_needs_no_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable counter does not stop a box that has no network."""
    chat = RepoChat(tmp_path, monkeypatch)
    chat.run("true")
    chat.boxes[-1].unreadable = True
    chat.now += 10
    chat.runner._on_timer()

    assert not chat.boxes[-1].stopped
