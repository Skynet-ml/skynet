"""Tests for the terminals of a paired phone over the bridge, with a relay in memory and ``/bin/sh`` (SKY-1705)."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import shutil
import string
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ...platform_compat import IS_WINDOWS
from ...remote_control.pairing import canonical, to_base64
from ...remote_control.protocol import REASONS, Result
from ...storage.models import AgentConversationModel, Base, RemoteControlCommandModel, RemoteControlFolderModel
from .. import app_terminal
from ..remote import bridge as bridge_module
from ..remote import command_log, policy
from ..remote.handlers import terminal as terminal_handler
from . import test_remote_bridge as bridge_tests
from .fake_phone import FakePhone

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="The shell is /bin/sh")

# The computer with its bridge, its relay in memory and its chats.
world = bridge_tests.world
until = bridge_tests.until


class _Clock:
    """A clock that the test moves on."""

    def __init__(self) -> None:
        """Start with the real time."""
        self.more = 0.0

    def __call__(self) -> float:
        """Return the time."""
        return time.monotonic() + self.more


class _Desk:
    """A phone that uses terminals over the bridge."""

    def __init__(
        self, world: bridge_tests.World, phones: app_terminal.PhoneTerminals, clock: _Clock, phone: FakePhone
    ) -> None:
        """Keep the parts.

        Args:
            world: The computer.
            phones: Its phone terminals.
            clock: Their clock.
            phone: The phone, with an open session.
        """
        self.world, self.phones, self.clock, self.phone = world, phones, clock, phone
        self.folder_id = phone.ready["limits"]["folders"][0]["folder_id"]

    async def ask(self, name: str, body: dict[str, Any], **more: Any) -> dict[str, Any]:
        """Send a command.

        Args:
            name: The command, without its group.
            body: The body.
            **more: As :meth:`FakePhone.ask`.

        Returns:
            The answer.
        """
        return await self.phone.ask(f"terminal.{name}", body, **more)

    async def open(self, **more: Any) -> dict[str, Any]:
        """Open a terminal in the approved folder.

        Args:
            **more: As :meth:`FakePhone.ask`.

        Returns:
            The body of the answer.
        """
        answer = await self.ask("open", {"folder_id": self.folder_id, "columns": 80, "rows": 24}, **more)
        assert (answer["code"], answer["reason"]) == ("ok", "")
        return answer["body"]

    async def type(self, terminal_id: str, text: str) -> dict[str, Any]:
        """Type into a terminal.

        Args:
            terminal_id: The terminal.
            text: The keys.

        Returns:
            The answer.
        """
        found = self.phones._table.get(terminal_id)
        named = {"terminal_id": terminal_id, "shell_id": found.shell_id if found else "gone"}
        return await self.ask("input", {**named, "data": text})

    async def output(self, start: dict[str, Any], text: str) -> str:
        """Read the output events until a text is there, and check that the positions have no gap.

        Args:
            start: The answer or the event that the phone has. It moves on.
            text: The text.

        Returns:
            The output since then.
        """
        seen = start["data"]
        while text not in seen:
            event = await self.phone.event("terminal.output")
            assert event["terminal_id"] == start["terminal_id"]
            if event["position"] <= start["position"]:
                # The follower before the last answer sent it. A phone drops what it has.
                continue
            assert event["position"] == start["position"] + event["skipped"] + len(event["data"])
            assert ("modes" in event) == (event["skipped"] > 0)
            start["position"] = event["position"]
            seen += event["data"]
        return seen

    def row(self, name: str) -> RemoteControlCommandModel:
        """Return the last row of the log for a command.

        Args:
            name: The command, without its group.
        """
        rows = [row for row in self.world.rows(RemoteControlCommandModel) if row.command == f"terminal.{name}"]
        return max(rows, key=lambda row: row.received_at)


@pytest.fixture
def clock() -> _Clock:
    """Return the clock of the phone terminals."""
    return _Clock()


@pytest.fixture
def phones(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> Iterator[app_terminal.PhoneTerminals]:
    """Give the app new phone terminals. A test asks for this before ``world``, whose bridge takes them.

    Args:
        monkeypatch: Pytest monkeypatch.
        clock: Their clock.

    Yields:
        The terminals.
    """
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(app_terminal, "_PHONE_SWEEP_SECONDS", 0.1)
    monkeypatch.setattr(app_terminal, "_HOLD_SECONDS", 0.0, raising=False)
    stub = bridge_tests.stub_module
    built = {"terminal": terminal_handler}
    monkeypatch.setattr(bridge_tests, "stub_module", lambda name: built.get(name) or stub(name))
    found = app_terminal.PhoneTerminals(clock)
    monkeypatch.setattr(app_terminal, "phone_terminals", found)
    yield found
    found.switch_off()


@pytest.fixture
async def desk(phones: app_terminal.PhoneTerminals, clock: _Clock, world: bridge_tests.World) -> AsyncIterator[_Desk]:
    """Turn terminals on for phones, and connect one.

    Args:
        phones: The phone terminals.
        clock: Their clock.
        world: The computer.

    Yields:
        The phone.
    """
    await world.change(terminal=True)
    yield _Desk(world, phones, clock, await world.phone())
    # Before the database goes: the end of a terminal is in the log.
    await bridge_tests.on_thread(phones.switch_off)


def _second_phone(world: bridge_tests.World) -> FakePhone:
    """Make another phone with its own test keys.

    Args:
        world: The computer.
    """
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    return FakePhone(world.relay, "Second phone", keys[0], keys[1])


async def test_a_terminal_is_off_until_the_person_allows_it(desk: _Desk) -> None:
    """With the switch off, each command is refused and no shell starts."""
    await desk.world.change(terminal=False)
    size = {"columns": 80, "rows": 24}
    for name, body in {
        "list": {},
        "open": {"folder_id": desk.folder_id, **size},
        "follow": {"terminal_id": "t", "position": 0},
        "input": {"terminal_id": "t", "shell_id": "s", "data": "x"},
        "resize": {"terminal_id": "t", **size},
        "end": {"terminal_id": "t"},
    }.items():
        assert (name, (await desk.ask(name, body))["code"]) == (name, "not_allowed")
    assert desk.phones.terminals() == []


async def test_a_phone_types_and_reads_in_an_approved_folder(desk: _Desk) -> None:
    """The output comes in events with a position, and the list, the size and the end work."""
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    assert (await desk.type(terminal_id, "pwd -P; stty size\r"))["code"] == "ok"
    seen = await desk.output(opened, "24 80")
    assert str(desk.world.project.resolve()) in seen.replace("\r\n", "")
    await desk.ask("resize", {"terminal_id": terminal_id, "columns": 70, "rows": 20})
    await desk.type(terminal_id, "stty size\r")
    await desk.output({**opened, "data": ""}, "20 70")
    [listed] = (await desk.ask("list", {}))["body"]["terminals"]
    assert listed == {
        "terminal_id": terminal_id,
        "shell_id": opened["shell_id"],
        "folder_name": "project",
        "columns": 70,
        "rows": 20,
        "locked": False,
    }

    assert (await desk.ask("end", {"terminal_id": terminal_id}))["code"] == "ok"
    assert (await desk.phone.event("terminal.ended"))["reason"] == "ended_by_phone"
    assert (await desk.type(terminal_id, "x"))["reason"] == "ended"
    [ended] = (await desk.ask("list", {}))["body"]["terminals"]
    assert ended["ended"] == "ended_by_phone"
    other = {"folder_id": "other", "columns": 80, "rows": 24}
    assert (await desk.ask("open", other))["code"] == "not_allowed"


async def test_a_terminal_opens_in_the_folder_of_the_chat(desk: _Desk, tmp_path: Path) -> None:
    """The folder must be in the approved one that the command names."""
    inner = desk.world.project / "inner"
    inner.mkdir()
    with Session(desk.world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, bridge_tests.CHAT).repo_path = str(inner)
        session.add(
            RemoteControlFolderModel(
                id="second", username=bridge_tests.USER, path=str((tmp_path / "other").resolve()), kind="folder"
            )
        )
    await desk.open(chat=bridge_tests.CHAT)
    assert [info.folder for info in desk.phones.terminals()] == [inner]
    wrong = {"folder_id": "second", "columns": 80, "rows": 24}
    assert (await desk.ask("open", wrong, chat=bridge_tests.CHAT))["code"] == "not_allowed"


async def test_a_phone_reaches_no_other_terminal(desk: _Desk) -> None:
    """The terminal of another phone, a shell of the desk and the one of an agent are like missing ones."""
    opened = await desk.open()
    shell = app_terminal.ensure(bridge_tests.CHAT, "agent")
    try:
        first, desk.phone = desk.phone, await desk.world.phone(_second_phone(desk.world))
        assert (await desk.ask("list", {}))["body"]["terminals"] == []
        size = {"columns": 80, "rows": 24}
        for terminal_id in (opened["terminal_id"], shell.id, bridge_tests.CHAT):
            named = {"terminal_id": terminal_id}
            for name, body in {
                "open": {**named, **size},
                "follow": {**named, "position": 0},
                "input": {**named, "shell_id": "s", "data": "exit\r"},
                "resize": {**named, **size},
                "end": named,
            }.items():
                assert (name, (await desk.ask(name, body))["code"]) == (name, "not_found")
        # The limit is for the whole computer.
        await desk.open()
        third = await desk.ask("open", {"folder_id": desk.folder_id, **size})
        assert (third["code"], third["reason"]) == ("failed", "too_many")
        desk.phone = first
        assert (await desk.type(opened["terminal_id"], "true\r"))["code"] == "ok"
        assert shell.status == "running"
    finally:
        app_terminal.close(bridge_tests.CHAT)


async def test_the_output_goes_on_after_a_reconnect(desk: _Desk) -> None:
    """A new session follows from its position with no gap, and gets what came in the meantime."""
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    await desk.type(terminal_id, "echo one\r")
    await desk.output(opened, "one\r\n")
    for session in desk.world.bridge._sessions():
        session.end()
    # What the bridge says for a phone that stays away.
    await bridge_tests.on_thread(desk.world.bridge._tell_ended, desk.phone.id, "ended")
    shell = desk.phones._table[terminal_id]
    shell.write("echo t''wo\r")
    await until(lambda: "two\r\n" in shell.output)

    await desk.phone.connect()
    followed = await desk.ask("follow", {"terminal_id": terminal_id, "position": opened["position"]})
    assert followed["code"] == "ok"
    assert followed["body"]["skipped"] == 0
    assert "two\r\n" in followed["body"]["data"]
    await desk.type(terminal_id, "echo th''ree\r")
    await desk.output({**followed["body"], "data": ""}, "three")
    assert (await desk.ask("follow", {"terminal_id": "gone", "position": 0}))["code"] == "not_found"


async def test_a_replay_asks_the_view_nothing(desk: _Desk) -> None:
    """A follow and an open with the id load old output. New output still reaches the view as it is."""
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    shell = desk.phones._table[terminal_id]
    shell.feed(b"old\x1b[6n")
    await desk.output(opened, "old\x1b[6n")
    again = await desk.ask("follow", {"terminal_id": terminal_id, "position": 0})
    assert "old" in again["body"]["data"]
    assert "\x1b[6n" not in again["body"]["data"]
    size = {"columns": 90, "rows": 24}
    again = await desk.ask("open", {"terminal_id": terminal_id, "position": 0, **size})
    assert "\x1b[6n" not in again["body"]["data"]
    shell.feed(b"new\x1b[c")
    await desk.output({**again["body"], "data": ""}, "new\x1b[c")


async def test_an_older_follower_sends_nothing_after_a_new_read(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The follower of a new read starts a moment after its result. The output of that moment comes one time.

    Args:
        desk: The phone.
        monkeypatch: Pytest monkeypatch.
    """
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    shell = desk.phones._table[terminal_id]
    await until(lambda: shell.output)
    handler = desk.world.bridge.handlers["terminal"]
    assert isinstance(handler, terminal_handler.Handler)
    waiting: list[Callable[[], None]] = []
    start = handler._start_follower
    monkeypatch.setattr(handler, "_start_follower", lambda *given: waiting.append(partial(start, *given)))
    followed = (await desk.ask("follow", {"terminal_id": terminal_id, "position": 0}))["body"]
    pushed: list[Any] = []
    [session] = desk.world.bridge._sessions()
    monkeypatch.setattr(session, "push", pushed.extend)
    before = (shell.sent, shell.live_from)
    # So much that the older follower would find a gap.
    shell.feed(b"x" * 50_000 + b"new")
    await asyncio.sleep(0.3)
    assert pushed == []
    # It also reads nothing: a read takes a part of the rate limit, and a gap makes the output old.
    assert (shell.sent, shell.live_from) == before
    waiting[0]()
    await until(lambda: pushed)
    assert [(event["data"][-4:], event["position"]) for event in pushed] == [("xnew", followed["position"] + 50_003)]


async def test_input_names_the_shell_that_the_person_saw(desk: _Desk) -> None:
    """The answer, the list and each event name it. Input for another shell gets the reason, and types nothing."""
    opened = await desk.open()
    named = {"terminal_id": opened["terminal_id"], "shell_id": opened["shell_id"]}
    assert (await desk.ask("list", {}))["body"]["terminals"][0]["shell_id"] == named["shell_id"]
    old = await desk.ask("input", {**named, "shell_id": "older", "data": "echo ol''d\r"})
    assert (old["code"], old["reason"]) == ("failed", "other_shell")
    assert desk.row("input").message == app_terminal.PHONE_MESSAGES["other_shell"]
    assert (await desk.ask("input", {**named, "data": "echo ne''w\r"}))["code"] == "ok"
    await desk.output(opened, "new\r\n")
    assert "old\r\n" not in desk.phones._table[named["terminal_id"]].output


def test_each_reason_is_in_the_message_list() -> None:
    """The phone has a text for each reason that the terminal gives."""
    # The bridge turns this one into the code.
    assert set(app_terminal.PHONE_MESSAGES) - {"not_allowed"} == set(REASONS["terminal"])


async def test_a_quiet_terminal_needs_the_command_key(desk: _Desk) -> None:
    """After 5 minutes ``terminal.follow`` and a new size allow no input. ``terminal.open`` with the id does."""
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    desk.clock.more += 300
    size = {"terminal_id": terminal_id, "columns": 90, "rows": 24}
    await desk.ask("follow", {"terminal_id": terminal_id, "position": 0})
    await desk.ask("resize", size)
    refused = await desk.type(terminal_id, "true\r")
    assert (refused["code"], refused["reason"]) == ("failed", "locked")
    assert (await desk.ask("list", {}))["body"]["terminals"][0]["locked"]

    again = await desk.ask("open", {**size, "position": opened["position"]})
    assert (again["code"], again["body"]["terminal_id"]) == ("ok", terminal_id)
    assert (await desk.type(terminal_id, "echo ba''ck\r"))["code"] == "ok"
    await desk.output(again["body"], "back")
    assert len(desk.phones.terminals()) == 1


async def test_a_slow_phone_gets_skipped_output_and_keeps_its_session(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the relay takes nothing, the computer keeps little, and the phone then gets the end of the output.

    Args:
        desk: The phone.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(app_terminal, "PHONE_OUTPUT_BYTES_PER_SECOND", 2**40)
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    [session] = desk.world.bridge._sessions()
    room = asyncio.Event()
    monkeypatch.setattr(session, "has_room", room.wait)
    shell = desk.phones._table[terminal_id]
    await until(lambda: shell.output)
    shell.feed(b"\x1b[?1049h")
    for _ in range(200):
        shell.feed(b"x" * 40_000)
        await asyncio.sleep(0)
    shell.feed(b"the end")
    assert session._pushed_chars <= 100_000
    room.set()

    await desk.output(opened, "the end")

    assert session.is_open
    assert opened["position"] == shell.dropped + len(shell.output)


async def test_a_gap_comes_with_the_modes(desk: _Desk) -> None:
    """The field is there only after skipped output."""
    opened = await desk.open()
    assert "modes" not in opened
    shell = desk.phones._table[opened["terminal_id"]]
    shell.feed(b"\x1b[?1049h" + b"x" * 50_000)
    followed = await desk.ask("follow", {"terminal_id": opened["terminal_id"], "position": 0})
    assert followed["body"]["skipped"] > 0
    assert followed["body"]["modes"] == "\x18\x1b[?1049h"


async def _remove_phone(desk: _Desk) -> None:
    """Remove the phone, as the settings do."""
    await bridge_tests.on_thread(policy.remove_phone, desk.world.engine, bridge_tests.USER, desk.phone.id)
    await bridge_tests.on_thread(desk.world.bridge.limits_changed)


async def _remove_phone_that_is_away(desk: _Desk) -> None:
    """Remove a phone that the bridge forgot already."""
    for session in desk.world.bridge._sessions():
        session.end()
    desk.world.bridge._phones.clear()
    assert len(desk.phones.terminals()) == 1
    await _remove_phone(desk)


async def _remove_folder(desk: _Desk) -> None:
    """Take the start folder away from the phones."""
    await bridge_tests.on_thread(policy.remove_folder, desk.world.engine, bridge_tests.USER, desk.folder_id)
    await bridge_tests.on_thread(desk.world.bridge.limits_changed)


async def _wait(desk: _Desk) -> None:
    """Let 30 minutes pass."""
    desk.clock.more += 1800


async def _desk_ends(desk: _Desk) -> None:
    """Press "End" at the desk."""
    path = f"/local/remote-control/terminals/{desk.phones.terminals()[0].id}"
    assert (await bridge_tests.desk_answers(desk.world.app, path, method="DELETE"))[0] == 204


async def _exit(desk: _Desk) -> None:
    """Leave the shell."""
    await desk.type(desk.phones.terminals()[0].id, "echo by''e; exit 3\r")


@pytest.mark.parametrize(
    ("end", "reason", "is_told"),
    [
        (_remove_phone, "phone_removed", False),
        (_remove_phone_that_is_away, "phone_removed", False),
        (lambda desk: desk.world.change(terminal=False), "switched_off", True),
        (lambda desk: desk.world.change(enabled=False), "switched_off", False),
        (_remove_folder, "switched_off", True),
        (_wait, "idle", True),
        (_desk_ends, "ended_by_desk", True),
        (_exit, "shell_ended", True),
        (lambda _desk: asyncio.to_thread(app_terminal.close_all), "app_quit", True),
    ],
)
async def test_each_end_stops_the_shell_and_is_in_the_log(
    desk: _Desk, end: Callable[[_Desk], Awaitable[None]], reason: str, is_told: bool
) -> None:
    """The row of the start tells who, where, when and why it ended.

    Args:
        desk: The phone.
        end: Ends the terminal.
        reason: The reason.
        is_told: Whether the phone still has a session to hear it.
    """
    opened = await desk.open()
    shell = desk.phones._table[opened["terminal_id"]]

    await end(desk)

    if reason in ("phone_removed", "switched_off"):
        # The route that changed the limit returned, so no phone can use the shell any more.
        assert desk.phones.terminals(desk.phone.id) == []
    await until(lambda: shell.status != "running")
    await until(lambda: "ended" in (desk.row("open").detail or {}))
    row = desk.row("open")
    detail = dict(row.detail or {})
    assert detail.pop("ended_at") >= row.received_at.isoformat()[:19]
    assert detail == {"folder": str(desk.world.project.resolve()), "ended": reason}
    assert (row.phone_id, row.phone_name) == (desk.phone.id, desk.phone.name)
    if is_told:
        if reason == "shell_ended":
            await desk.output(opened, "bye")
        assert (await desk.phone.event("terminal.ended"))["reason"] == reason
    assert desk.world.bridge.handlers["terminal"].terminals() == []


async def test_a_shell_that_ends_before_its_start_is_in_the_log(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The end does not touch what the log is writing, and it comes into the row after it.

    Args:
        desk: The phone.
        monkeypatch: Pytest monkeypatch.
    """
    real = command_log.StoredCommandLog.finish

    def finish(
        log: command_log.StoredCommandLog, phone_id: str, command_id: str, result: Result, detail: Any, **more: Any
    ) -> None:
        """End the shell after the log took the detail, and before it stores the row.

        Args:
            log: The log.
            phone_id: The phone.
            command_id: The command.
            result: The result.
            detail: The detail.
            **more: The other arguments.
        """
        taken = dict(detail)
        terminal_id = desk.phones.terminals()[0].id
        desk.phones.end_from_desk(terminal_id)
        assert desk.world.bridge.handlers["terminal"].terminals() == []
        assert detail == taken
        real(log, phone_id, command_id, result, detail, **more)

    with monkeypatch.context() as patch:
        patch.setattr(command_log.StoredCommandLog, "finish", finish)
        opened = await desk.open()
    await until(lambda: "ended" in (desk.row("open").detail or {}))
    row = desk.row("open")
    assert row.finished_at is not None
    assert row.ids == {"terminal_id": opened["terminal_id"], "shell_id": opened["shell_id"]}
    detail = dict(row.detail or {})
    assert detail.pop("ended_at")
    assert detail == {"folder": str(desk.world.project.resolve()), "ended": "ended_by_desk"}


async def test_a_database_error_does_not_lose_the_end(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The computer tries again, and it does not write one warning for each try.

    Args:
        desk: The phone.
        monkeypatch: Pytest monkeypatch.
        caplog: The log lines.
    """
    handler = desk.world.bridge.handlers["terminal"]
    assert isinstance(handler, terminal_handler.Handler)
    real, tries = handler._log_end, itertools.count(1)

    def log_end(key: tuple[str, str, str], end: Any) -> bool:
        """Fail three times, as a locked database does.

        Args:
            key: The user, the phone and the command.
            end: The reason and the time.

        Returns:
            The answer of the real method.
        """
        if next(tries) <= 3:
            raise RuntimeError("locked")
        return real(key, end)

    opened = await desk.open()
    monkeypatch.setattr(handler, "_log_end", log_end)
    desk.phones.end_from_desk(opened["terminal_id"])
    await until(lambda: "ended" in (desk.row("open").detail or {}))
    assert (desk.row("open").detail or {})["ended"] == "ended_by_desk"
    assert "phone terminal" not in caplog.text


async def test_the_stop_of_the_bridge_is_no_end_by_the_person(desk: _Desk) -> None:
    """When the app quits, ``close_all`` ends the terminals with its own reason and waits for the shells."""
    await desk.open()
    await desk.world.bridge.stop()
    assert len(desk.phones.terminals()) == 1
    await bridge_tests.on_thread(app_terminal.close_all)
    assert (desk.row("open").detail or {})["ended"] == "app_quit"


async def test_the_desk_sees_the_open_terminals(desk: _Desk) -> None:
    """The list has the names, and no path."""
    opened = await desk.open()
    path = "/local/remote-control/terminals"
    status, [shown] = await bridge_tests.desk_answers(desk.world.app, path, method="GET")
    assert status == 200
    assert shown.pop("opened_at").endswith("+00:00")
    assert shown == {
        "id": opened["terminal_id"],
        "phone_id": desk.phone.id,
        "phone_name": desk.phone.name,
        "folder_name": "project",
    }


async def test_the_input_is_in_no_log_table_or_error(
    desk: _Desk, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A password that the person types goes only to the shell, also when the work fails with it.

    Args:
        desk: The phone.
        caplog: The log.
        monkeypatch: Pytest monkeypatch.
    """
    caplog.set_level(logging.DEBUG)
    marker = bridge_tests.MARKER
    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    await desk.type(terminal_id, f"echo {marker}\r")
    await desk.output(opened, marker)

    def broken(_phone: str, _terminal: str, _shell: str, data: str) -> None:
        """Fail with the input in the error.

        Args:
            _phone: The phone.
            _terminal: The terminal.
            _shell: The shell process.
            data: The input.

        Raises:
            ValueError: Always.
        """
        raise ValueError(data)

    monkeypatch.setattr(desk.phones, "input", broken)
    failed = await desk.type(terminal_id, marker)
    assert failed["code"] == "failed"
    assert marker not in str(failed)
    monkeypatch.undo()
    desk.clock.more += 300
    assert marker not in str(await desk.type(terminal_id, marker))

    assert marker not in caplog.text
    with Session(desk.world.engine) as session:
        for table in Base.metadata.sorted_tables:
            assert marker not in str(session.execute(select(*inspect(table).columns)).all())
    assert desk.row("input").detail is None


async def test_a_typed_key_cannot_be_guessed_from_the_log(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Someone with the database knows the ids and tries each key. No column has a value that shows which one it was.

    Args:
        desk: The phone.
        monkeypatch: Pytest monkeypatch.
    """
    open_hashes: list[str] = []
    keyed = command_log._keyed_hash

    def spy(command_id: str, content_hash: str) -> str:
        """Note the open hash that the log gets.

        Args:
            command_id: The id of the command.
            content_hash: The open hash.

        Returns:
            What the log stores.
        """
        open_hashes.append(content_hash)
        return keyed(command_id, content_hash)

    opened = await desk.open()
    terminal_id = opened["terminal_id"]
    monkeypatch.setattr(command_log, "_keyed_hash", spy)
    await desk.type(terminal_id, "q")
    row = desk.row("input")
    stored = {str(getattr(row, column.key)) for column in inspect(RemoteControlCommandModel).columns}
    assert desk.row("open").ids["terminal_id"] == terminal_id
    guesses: set[str] = set()
    for key in string.printable:
        for separators, is_sorted in itertools.product(((",", ":"), (", ", ": ")), (True, False)):
            typed = {"terminal_id": terminal_id, "shell_id": opened["shell_id"], "data": key}
            text = json.dumps(typed, separators=separators, sort_keys=is_sorted)
            body = hashlib.sha256(text.encode())
            content = canonical("skynet-remote/message/content", "terminal.input", "", "", "", body.digest())
            for guess in (body, hashlib.sha256(content)):
                forms = {guess.hexdigest(), to_base64(guess.digest())}
                guesses |= forms | {hashlib.sha256(form.encode()).hexdigest() for form in forms}
    # The guesses are good: one of them is the hash with no key.
    assert open_hashes[0] in guesses
    assert not guesses & stored


async def test_a_folder_that_is_gone_starts_no_shell(desk: _Desk) -> None:
    """The refusal has no path."""
    shutil.rmtree(desk.world.project)
    answer = await desk.ask("open", {"folder_id": desk.folder_id, "columns": 80, "rows": 24})
    assert answer["code"] == "not_allowed"
    assert str(desk.world.project) not in str(answer)
    assert desk.phones.terminals() == []


def test_the_grace_time_of_a_session_is_shorter_than_the_life_of_a_terminal() -> None:
    """The bridge says that a phone is gone long before the 30 minutes, so the handler must not end anything then."""
    assert bridge_module.GRACE_SECONDS < app_terminal.PHONE_LOCK_SECONDS < app_terminal.PHONE_END_SECONDS
    assert terminal_handler.Handler.group == "terminal"
