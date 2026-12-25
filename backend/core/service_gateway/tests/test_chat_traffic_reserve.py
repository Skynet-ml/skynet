"""Tests for a chat sandbox that uses its reserved network traffic: the work stops, and the files stay (SKY-1408)."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
from sqlalchemy import delete as delete_rows
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.billing.vercel_usage import SANDBOX_NETWORK_BYTES_CAP
from core.service_gateway.agents import attachment_sandbox
from core.service_gateway.agents.attachment_sandbox import CUT_TRIES
from core.service_gateway.agents.chat_box_hold import HOLD_SECONDS, BoxHold, BoxUnpaidError, settle_lost_holds
from core.service_gateway.agents.chat_storage_hold import PaidSnapshots
from core.service_gateway.agents.chat_workspace import IDLE_CLOSE_SECONDS, DurableCopy, SupersededError
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import box_cents, open_holds, wait_for_deletes, wallet_charges
from core.storage.models import ChatWorkspaceModel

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
    text = str(chat.runner.exec_command("download-all", yield_time_ms=250, variables=True))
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


@pytest.mark.parametrize("new_message", [True, False])
def test_a_command_hears_of_the_right_turn_when_the_reserve_ends_at_its_start(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, new_message: bool
) -> None:
    """The timer can stop the box after the check of the command and before its start (NW-c-4, NW-d-2)."""
    ready = chat.runner._try_ready

    def slow() -> Any:
        """Find the box, and then let the timer stop it while the storage is down.

        Returns:
            The box.
        """
        env = ready()
        monkeypatch.setattr(chat.runner, "_try_ready", ready)
        chat.objects.down = True
        _use_reserve(chat)
        return env

    (chat.boxes[-1].root / "repo/late.txt").write_text("late\n")
    if new_message:
        chat.runner.start_turn()
    monkeypatch.setattr(chat.runner, "_try_ready", slow)
    text = chat.run("true")

    assert ("still saves its files" in text) is new_message
    assert ("End the turn" in text) is not new_message


@pytest.mark.parametrize(("away", "full"), [(IDLE_CLOSE_SECONDS - 60, False), (IDLE_CLOSE_SECONDS + 60, True)])
def test_a_restart_that_nobody_followed_gives_a_saved_chat_a_full_reserve(
    chat: RepoChat, away: float, full: bool
) -> None:
    """A box with saved files closes sooner when it is idle, so its old traffic counts for a shorter time (NW-d-2)."""
    chat.boxes[-1].transferred = SANDBOX_NETWORK_BYTES_CAP - 10
    cast(Any, chat.runner)._stale = chat.boxes[-1]
    chat.runner._on_timer()
    wait_for_deletes()
    assert chat.boxes[-1].stopped

    chat.now += away
    chat.run("true")
    assert len(chat.boxes) == 2
    chat.boxes[-1].transferred = 10
    chat.runner._on_timer()
    wait_for_deletes()

    assert chat.boxes[-1].stopped is not full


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
        # ``chat.run`` would wait for the end of the stop.
        assert "first" in str(chat.runner.exec_command("cat repo/kept.txt", variables=True))
        assert len(chat.boxes) == 2
        assert not box.stopped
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


def _while_the_image_is_made(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, work: Callable[[], None]) -> None:
    """Do something once, after the provider made the image of the open box and before Skynet stores its name.

    Args:
        chat: The chat.
        monkeypatch: Replaces the provider's image call.
        work: What to do.
    """
    take = chat.snapshots.take

    def slow(*args: Any) -> dict[str, Any]:
        """Make the image, and do the work before the answer.

        Args:
            *args: What the runner gives the keeper.

        Returns:
            The image.
        """
        image = take(*args)
        monkeypatch.setattr(chat.snapshots, "take", take)
        work()
        return image

    monkeypatch.setattr(chat.snapshots, "take", slow)


def _next_message(chat: RepoChat) -> None:
    """Run a command of a new message, which opens a new box.

    Args:
        chat: The chat.
    """
    chat.runner.start_turn()
    # Not `chat.run`, which waits for the thread that calls this.
    assert "first" in str(chat.runner.exec_command("cat repo/kept.txt", variables=True))


@pytest.mark.parametrize("why", ["idle", "unmeasured", "stricter", "unpaid"])
def test_a_fast_next_message_does_not_lose_the_receipt(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """The new box makes the old image useless, but the receipt is read before the delete removes it (NW-m-1)."""
    box = chat.boxes[-1]
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2
    chat.now += {"idle": IDLE_CLOSE_SECONDS + 1, "unpaid": HOLD_SECONDS - 5}.get(why, 10)
    lived = chat.now - chat.runner._box_started
    box.unreadable = why == "unmeasured"
    if why == "stricter":
        cast(Any, chat.runner)._stale = box
    if why == "unpaid":
        cover = BoxHold.cover

        def refuse(_hold: BoxHold, _seconds: float) -> None:
            """Refuse the next minutes of the old box only."""
            monkeypatch.setattr(BoxHold, "cover", cover)
            raise BoxUnpaidError("no credit")

        monkeypatch.setattr(BoxHold, "cover", refuse)
    _while_the_image_is_made(chat, monkeypatch, lambda: _next_message(chat))

    chat.runner._on_timer()
    wait_for_deletes()

    assert len(chat.boxes) == 2
    assert [event.split()[0] for event in chat.snapshots.events] == ["take", "drop"]
    assert (box.deleted, box.receipt) == (True, True)
    assert sum(wallet_charges(chat.engine)) == box_cents(lived, transferred=box.late)
    # Only the new box holds funds, and its own look charges nothing more for the old one.
    assert open_holds(chat.engine) == 1
    chat.runner.take_charge_cents()
    assert sum(wallet_charges(chat.engine)) == box_cents(lived, transferred=box.late)


def test_an_image_has_no_name_before_the_receipt_is_read(chat: RepoChat) -> None:
    """A chat delete, an account delete and a transfer drop the image that the chat names, so it gets no name yet."""
    box = chat.boxes[-1]
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2
    named: list[Any] = []

    def look() -> None:
        """Read what a delete at this moment would drop."""
        with Session(chat.engine) as session:
            named.extend(session.scalars(select(ChatWorkspaceModel.snapshot)))

    box.on_stop = look
    chat.advance(IDLE_CLOSE_SECONDS)

    assert named[0] is None
    assert named[-1] is not None
    assert box.receipt


@pytest.mark.parametrize("unreadable", [False, True])
def test_a_chat_delete_while_the_box_ends(chat: RepoChat, monkeypatch: pytest.MonkeyPatch, unreadable: bool) -> None:
    """The image goes and the box is paid once; without a receipt the last count of the box is paid."""
    box = chat.boxes[-1]
    box.transferred = 100_000_000
    asyncio.run(box.read_network_use())
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2

    def delete() -> None:
        """Delete the chat, as the router does."""
        chat.runner.close()
        with Session(chat.engine) as session:
            session.execute(delete_rows(ChatWorkspaceModel))
            session.commit()
        # A provider that forgot the box gives no receipt.
        box.deleted = unreadable

    _while_the_image_is_made(chat, monkeypatch, delete)
    lived = IDLE_CLOSE_SECONDS + 1
    chat.now += lived
    chat.runner._on_timer()
    wait_for_deletes()

    paid = box.transferred + (0 if unreadable else box.late)
    assert [event.split()[0] for event in chat.snapshots.events] == ["take", "drop"]
    assert sum(wallet_charges(chat.engine)) == box_cents(lived, transferred=paid)
    assert open_holds(chat.engine) == 0


def test_a_failed_stop_keeps_no_image_and_no_message_waiting(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The delete ends the box, the last count is paid, and the next message works."""
    box = chat.boxes[-1]
    box.transferred, box.stop_failures = 100_000_000, 1
    _while_the_image_is_made(chat, monkeypatch, lambda: _next_message(chat))
    chat.now += IDLE_CLOSE_SECONDS + 1
    asyncio.run(box.read_network_use())
    chat.runner._on_timer()
    wait_for_deletes()

    assert (box.deleted, box.receipt, box.stop_failures) == (True, False, 0)
    assert sum(wallet_charges(chat.engine)) == box_cents(IDLE_CLOSE_SECONDS + 1, transferred=box.transferred)
    assert open_holds(chat.engine) == 1
    assert "first" in chat.run("cat repo/kept.txt")


def test_an_image_that_nobody_pays_keeps_the_receipt(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wallet refuses the storage, so the image goes at once, but only after the receipt is read."""
    chat.snapshots.size = 1_000_000_000

    def refuse(*_: Any) -> None:
        """Fail as a database that is down.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    monkeypatch.setattr(PaidSnapshots, "_hold", refuse)
    box = chat.boxes[-1]
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2
    chat.now += IDLE_CLOSE_SECONDS + 1
    chat.runner._on_timer()

    assert (box.deleted, box.receipt) == (True, True)
    assert sum(wallet_charges(chat.engine)) == box_cents(IDLE_CLOSE_SECONDS + 1, transferred=box.late)
    assert open_holds(chat.engine) == 0


@pytest.mark.parametrize("slow", [False, True])
def test_the_end_of_the_backend_waits_for_a_box_that_ends(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, slow: bool
) -> None:
    """The process pays a box whose image it still makes. After its short wait Skynet pays the rest, once."""
    making, go_on = threading.Event(), threading.Event()

    def hang() -> None:
        """Make the image until the test lets it end."""
        making.set()
        assert go_on.wait(30)

    _while_the_image_is_made(chat, monkeypatch, hang)
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {"chat-1": chat.runner})
    monkeypatch.setattr(attachment_sandbox, "_EXIT_WAIT_SECONDS", 0.2 if slow else 30)
    box = chat.boxes[-1]
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2
    chat.now += IDLE_CLOSE_SECONDS + 1
    ending = threading.Thread(target=chat.runner._on_timer)
    leaving = threading.Thread(target=attachment_sandbox.close_all_chat_boxes)
    ending.start()
    try:
        assert making.wait(10)
        leaving.start()
        leaving.join(10 if slow else 0.5)
        assert leaving.is_alive() is not slow
        if slow:
            # The process is gone now, and the sweep of another one finds the hold.
            settle_lost_holds(chat.engine, datetime.now(UTC) + timedelta(hours=1))
            assert open_holds(chat.engine) == 0
    finally:
        go_on.set()
        ending.join(30)
        leaving.join(10)
    assert not leaving.is_alive(), "the process waits no longer than the box"
    assert box.receipt
    paid = 0 if slow else box_cents(IDLE_CLOSE_SECONDS + 1, transferred=box.late)
    assert sum(wallet_charges(chat.engine)) == paid
    assert open_holds(chat.engine) == 0


def _drop(chat: RepoChat, way: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """End the open box in one of the ways that leave its stop to a background thread.

    Args:
        chat: The chat.
        way: How the box ends.
        monkeypatch: Pytest monkeypatch fixture.
    """
    runner, box = chat.runner, chat.boxes[-1]
    if way == "another process has the workspace":
        monkeypatch.setattr(runner._copy, "begin", _superseded)
        chat.run("true")
    elif way == "a new box replaces a broken one":
        runner._broken = runner._env
        chat.run("true")
    elif way == "the network rules are refused":
        box.cut_failures = 1
        runner._network_failures = CUT_TRIES - 1
        with runner._box_lock:
            runner._close_network(cast(Any, box))
    elif way == "a command fails":
        runner._drop_later(partial(runner._drop_box, cast(Any, box)))
    elif way == "the network stays on after the reserve":
        box.cut_failures = 99
        box.transferred = SANDBOX_NETWORK_BYTES_CAP
        runner._on_timer()
    else:
        monkeypatch.setattr(attachment_sandbox, "_CUT_SECONDS", 0.1)
        runner._stale = cast(Any, box)
        runner._drop_box(cast(Any, box))


def _superseded(_command: str) -> str:
    """Refuse a command, as the storage does after another process opened the workspace.

    Args:
        _command: The command.

    Raises:
        SupersededError: Always.
    """
    raise SupersededError("another process has the workspace")


@pytest.mark.parametrize("slow", [False, True])
@pytest.mark.parametrize(
    "way",
    [
        "another process has the workspace",
        "a new box replaces a broken one",
        "the network rules are refused",
        "a command fails",
        "the network stays on after the reserve",
        "the user removed access",
    ],
)
def test_the_end_of_the_backend_waits_for_a_box_that_stops_in_a_thread(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, way: str, slow: bool
) -> None:
    """The process pays the last count of a box that already left the chat, and waits no longer than its limit."""
    if way == "a new box replaces a broken one":
        # Only a box whose files are not saved goes this way.
        chat.runner = chat.open_runner(storage=False)
        chat.runner.set_workspace(None)
        chat.run("true")
    box, stopping, go_on = chat.boxes[-1], threading.Event(), threading.Event()
    halt = box.halt

    def hang() -> None:
        """Keep the provider's stop open until the test lets it end."""
        stopping.set()
        assert go_on.wait(30)

    async def slow_halt() -> None:
        """Halt the box only after the test lets it end."""
        await asyncio.to_thread(hang)
        await halt()

    box.on_stop = hang
    monkeypatch.setattr(box, "halt", slow_halt)
    box.late = SANDBOX_NETWORK_BYTES_CAP // 2
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {"chat-1": chat.runner})
    monkeypatch.setattr(attachment_sandbox, "_EXIT_WAIT_SECONDS", 0.2 if slow else 30)
    leaving = threading.Thread(target=attachment_sandbox.close_all_chat_boxes)
    try:
        _drop(chat, way, monkeypatch)
        assert stopping.wait(10)
        leaving.start()
        leaving.join(10 if slow else 0.5)
        assert leaving.is_alive() is not slow
    finally:
        go_on.set()
        leaving.join(10)
    assert not leaving.is_alive()
    if not slow:
        assert box.receipt
        assert not chat.runner._unsettled, "the last count of the box is paid"
        assert not chat.runner._endings
    for thread in threading.enumerate():
        if thread.name in ("chat-sandbox-drop", "chat-box-work"):
            thread.join(10)


def test_the_end_of_the_backend_does_not_wait_for_a_box_that_could_not_leave(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No stop runs for a box whose settle raised, so nothing would end the wait."""

    def fail() -> NoReturn:
        """Fail the count of the box.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no count")

    monkeypatch.setattr(chat.boxes[-1], "network_use", fail)
    with pytest.raises(RuntimeError, match="no count"):
        chat.runner.close()
    assert not chat.runner._endings


def test_a_new_box_that_gets_no_files_keeps_the_count(chat: RepoChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A box that failed after its start used up the count of the replaced one, but no command ran in it (NW-b-2)."""
    chat.boxes[-1].transferred = SANDBOX_NETWORK_BYTES_CAP - 10
    cast(Any, chat.runner)._stale = chat.boxes[-1]
    attach = DurableCopy.attach

    def fail(_copy: DurableCopy, _env: Any) -> None:
        """Fail the first file step of the new box.

        Raises:
            ConnectionError: Always.
        """
        monkeypatch.setattr(DurableCopy, "attach", attach)
        raise ConnectionError("no answer")

    monkeypatch.setattr(DurableCopy, "attach", fail)
    chat.run("true")
    assert "first" in chat.run("cat repo/kept.txt")
    assert len(chat.boxes) == 3

    chat.boxes[-1].transferred = 10
    chat.now += 10
    chat.runner._on_timer()
    wait_for_deletes()

    assert chat.boxes[-1].stopped
    assert STOPPED in chat.run("true")


class _BusyLock:
    """The lock of a chat that another message holds for a while after the image work of the old box."""

    def __init__(self, chat: RepoChat, lock: Any, seconds: float) -> None:
        """Keep what to wait for.

        Args:
            chat: The chat whose clock moves.
            lock: The real lock.
            seconds: How long the first wait takes.
        """
        self._chat = chat
        self._lock = lock
        self._seconds = seconds

    def acquire(self, blocking: bool = True) -> bool:
        """Wait for the other message, and take the lock.

        Args:
            blocking: False to give up when it is taken.

        Returns:
            Whether the lock is taken.
        """
        self._chat.now += self._seconds
        self._seconds = 0
        return self._lock.acquire(blocking)

    def release(self) -> None:
        """Give the lock back."""
        self._lock.release()

    def __enter__(self) -> None:
        """Take the lock."""
        self.acquire()

    def __exit__(self, *_: Any) -> None:
        """Give the lock back."""
        self.release()


@pytest.mark.parametrize("image", ["kept", "unpaid", "failed"])
def test_a_stopped_box_does_not_pay_for_the_next_one(
    chat: RepoChat, monkeypatch: pytest.MonkeyPatch, image: str
) -> None:
    """The next message holds the lock while its box opens; only a box that still lives pays that time (NW-m-2)."""
    box, wait_seconds = chat.boxes[-1], 120
    close = DurableCopy.close
    chat.snapshots.fails = image == "failed"
    if image == "unpaid":
        chat.snapshots.size = 1_000_000_000

        def refuse(*_: Any) -> None:
            """Refuse the storage.

            Raises:
                ConnectionError: Always.
            """
            raise ConnectionError("no database")

        monkeypatch.setattr(PaidSnapshots, "_hold", refuse)

    def end(copy: DurableCopy, *args: Any, **options: Any) -> None:
        """End the box, and then let another message hold the lock.

        Args:
            copy: The saved copy.
            *args: What the runner gives the copy.
            **options: What the runner gives the copy by name.
        """
        try:
            close(copy, *args, **options)
        finally:
            assert box.ended is (image != "failed")
            cast(Any, chat.runner)._box_lock = _BusyLock(chat, chat.runner._box_lock, wait_seconds)

    monkeypatch.setattr(DurableCopy, "close", end)
    lived = IDLE_CLOSE_SECONDS + 1
    chat.now += lived
    chat.runner._on_timer()
    wait_for_deletes()

    paid = lived + (wait_seconds if image == "failed" else 0)
    assert box_cents(lived) != box_cents(lived + wait_seconds)
    assert box.stopped
    assert sum(wallet_charges(chat.engine)) == box_cents(paid)
    assert open_holds(chat.engine) == 0
