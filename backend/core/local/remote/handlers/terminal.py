"""Give a paired phone a terminal in an approved folder (SKY-1705).

:class:`core.local.app_terminal.PhoneTerminals` keeps the shells and their limits. This file checks the commands, sends
the output to the sessions that follow a terminal, and writes the log.

A session reads the output only when its connection has room. So a slow phone holds no copy of the output: it gets the
last part with ``skipped``. The input goes only to the shell, because it can be a password. No log, result or error
text of this file has it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy.orm import Session

from ....remote_control.protocol import Code, Command, Result
from ....storage.models import AgentConversationModel, RemoteControlCommandModel
from ... import app_terminal
from ...app_terminal import PhoneOutput, PhoneTerminalError, PhoneTerminalInfo
from ..policy import LimitError, Limits, _holds, chat_folders
from .base import CommandContext, GroupHandler, PhoneEnd, PhoneStream, Run, Services, failed

logger = logging.getLogger(__name__)

# A follower looks this often whether its session is still open.
_LOOK_SECONDS = 5.0
_REASONS_KEPT = 50
# How long the end of a terminal waits for the row of its start, and how often it looks.
_LOG_SECONDS = 60.0
_LOG_LOOK_SECONDS = 0.1


@dataclass(frozen=True)
class _Opened:
    """What the desk and the log know of a terminal that runs."""

    phone_name: str
    opened_at: str
    # The command ``terminal.open``, whose row in the log also gets the end.
    command_id: str


class Handler(GroupHandler):
    """The handler of the group ``terminal``."""

    group = "terminal"
    # The end does not wait for input that the shell did not take yet.
    urgent = frozenset({"terminal.end"})

    def __init__(self, services: Services) -> None:
        """Take the terminals of the app.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        self._phones = app_terminal.phone_terminals
        self._phones.is_allowed = lambda phone_id: services.is_allowed(phone_id, self.group)
        self._phones.on_output = self._wake_soon
        self._phones.on_end = self._ended
        self._opened: dict[str, _Opened] = {}
        # Why the last terminals ended, for a follower that finds its terminal gone.
        self._reasons: OrderedDict[str, str] = OrderedDict()
        # Only for the event loop: the followers by session and terminal, each with the event that wakes it.
        self._followers: dict[tuple[PhoneStream, str], tuple[asyncio.Task[None], asyncio.Event]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # The last read of each session and terminal. Its follower starts only after the result went out, and until then
        # an older one must not send what the result already has.
        self._last_reads: WeakKeyDictionary[PhoneStream, dict[str, object]] = WeakKeyDictionary()

    def commands(self) -> Mapping[str, Run]:
        """Return the commands of the terminals.

        Returns:
            The function of each command.
        """
        return {
            "terminal.list": self._list,
            "terminal.open": partial(self._answered, self._open),
            "terminal.follow": partial(self._answered, self._follow),
            "terminal.input": partial(self._answered, self._input),
            "terminal.resize": partial(self._answered, self._resize),
            "terminal.end": partial(self._answered, self._end),
        }

    def policy_folder(self, command: Command, limits: Limits) -> str | None:
        """Name the start folder of the terminal that a command means.

        Args:
            command: The command.
            limits: The limits.

        Returns:
            The folder. ``None`` for a new terminal, for one that is gone, and for the end, which must always work.
        """
        terminal_id = command.body.get("terminal_id")
        if terminal_id is None or command.type == "terminal.end":
            return None
        return next((str(info.folder) for info in self._phones.terminals() if info.id == terminal_id), None)

    def phone_ended(self, phone_id: str, reason: PhoneEnd) -> None:
        """End the terminals of a phone that a person removed, or of all phones when phone control is off.

        A phone that only lost its connection ("ended") keeps them, until 30 minutes with no input are over. When the
        app quits, ``close_all`` ends them and waits for the shells, so there is nothing to do here.

        Args:
            phone_id: The phone.
            reason: Why it is gone.
        """
        if reason == "removed":
            self._phones.remove_phone(phone_id)
        elif reason == "off":
            self._phones.switch_off()

    def limits_changed(self, limits: Limits) -> None:
        """End the terminals that a limit does not allow any more.

        Args:
            limits: The limits now.
        """
        if not limits.enabled or self.group not in limits.groups:
            self._phones.switch_off()
        else:
            self._phones.keep_folders(lambda folder: limits.allows_folder(str(folder)))

    def terminals(self) -> list[dict[str, str]]:
        """List the open terminals of the phones for the desk.

        Returns:
            ``id``, ``phone_id``, ``phone_name``, ``folder_name`` and ``opened_at`` of each one.
        """
        return [
            {
                "id": info.id,
                "phone_id": info.phone_id,
                "phone_name": opened.phone_name,
                "folder_name": _name(info.folder),
                "opened_at": opened.opened_at,
            }
            for info in self._phones.terminals()
            if (opened := self._opened.get(info.id)) is not None
        ]

    def end_terminal(self, terminal_id: str) -> None:
        """End a terminal of a phone for the person at the desk.

        Args:
            terminal_id: The terminal.
        """
        self._phones.end_from_desk(terminal_id)

    @staticmethod
    def _answered(work: Callable[[CommandContext], Result], context: CommandContext) -> Result:
        """Do the work of a command, and turn a refusal of the terminals into an answer.

        Args:
            work: The work.
            context: The command.

        Returns:
            The answer.
        """
        try:
            return work(context)
        except PhoneTerminalError as error:
            if error.code == "not_found":
                return Result(Code.NOT_FOUND)
            if error.code == "not_allowed":
                return Result(Code.NOT_ALLOWED)
            return failed(error.code, str(error))

    def _list(self, context: CommandContext) -> Result:
        """List the terminals of the phone.

        Args:
            context: The command.

        Returns:
            The result.
        """
        return Result(Code.OK, {"terminals": [_state(info) for info in self._phones.terminals(context.phone_id)][-10:]})

    def _open(self, context: CommandContext) -> Result:
        """Start a shell, or allow input again in one that waits. The phone signed this with its command key.

        Args:
            context: The command.

        Returns:
            The result with the output, which goes on in events.
        """
        body, phone_id = context.body, context.phone_id
        # It can take some seconds, and nothing may wait for the limits then.
        self._phones.sweep()
        if (terminal_id := body.get("terminal_id")) is not None:
            with context.commit():
                info = self._phones.unlock(phone_id, terminal_id)
                self._phones.resize(phone_id, terminal_id, body["columns"], body["rows"])
            context.detail["folder"] = str(info.folder)
            return self._read(context, terminal_id, body.get("position", 0), replay=True)
        folder = self._start_folder(context)
        context.detail["folder"] = str(folder)
        with context.commit():
            info = self._phones.open(phone_id, folder, body["columns"], body["rows"])
            now = datetime.now(UTC).isoformat()
            self._opened[info.id] = _Opened(context.device, now, context.command.command_id)
        # A shell can end before it is in the list.
        for found in self._phones.terminals(phone_id):
            if found.id == info.id and found.ended is not None:
                self._ended(found)
        return self._read(context, info.id, 0, replay=False)

    def _start_folder(self, context: CommandContext) -> Path:
        """Find the start folder of a new shell.

        Args:
            context: The command. Its chat and its folder are approved.

        Returns:
            The folder of the chat, which is in the approved folder, or the approved folder for a command with no chat.

        Raises:
            LimitError: The chat works in another folder than the command names.
        """
        approved = context.folder
        if approved is None:
            raise LimitError("folder")
        if not context.command.chat_id:
            return Path(approved)
        with Session(self.services.engine) as session:
            row = session.get(AgentConversationModel, context.command.chat_id)
            folders = chat_folders(row) if row is not None else []
        inside = next((folder for folder in folders if _holds(approved, folder)), None)
        if inside is None:
            raise LimitError("chat")
        return Path(inside)

    def _follow(self, context: CommandContext) -> Result:
        """Go on with the output after a new connection. It needs only the device key, so it allows no input.

        Args:
            context: The command.

        Returns:
            The result with the output, which goes on in events.
        """
        return self._read(context, context.body["terminal_id"], context.body["position"], replay=True)

    def _read(self, context: CommandContext, terminal_id: str, position: int, *, replay: bool) -> Result:
        """Read the output after a position, and send the later output to this session.

        Args:
            context: The command.
            terminal_id: The terminal.
            position: The position that the phone has.
            replay: Whether the output until now is old for the phone.

        Returns:
            The result.
        """
        out = self._phones.read(context.phone_id, terminal_id, position, replay=replay)
        read = object()
        self._last_reads.setdefault(context.session, {})[terminal_id] = read
        context.then(partial(self._start_follower, context.session, context.phone_id, terminal_id, out.position, read))
        return Result(Code.OK, _output(out))

    def _input(self, context: CommandContext) -> Result:
        """Type into a terminal.

        Args:
            context: The command.

        Returns:
            The result.
        """
        body = context.body
        with context.commit():
            self._phones.input(context.phone_id, body["terminal_id"], self._shell(body), body["data"])
        return Result(Code.OK)

    def _shell(self, body: Mapping[str, Any]) -> str:
        """Name the shell process that the input is for.

        Args:
            body: The command. Its schema has no ``shell_id`` before the messages of SKY-1733 are here.

        Returns:
            The id that the phone sent, or else the shell of the terminal.
        """
        if "shell_id" in body:
            return body["shell_id"]
        found = (info.shell_id for info in self._phones.terminals() if info.id == body["terminal_id"])
        return next(found, "")

    def _resize(self, context: CommandContext) -> Result:
        """Give a terminal a new size.

        Args:
            context: The command.

        Returns:
            The result.
        """
        body = context.body
        with context.commit():
            self._phones.resize(context.phone_id, body["terminal_id"], body["columns"], body["rows"])
        return Result(Code.OK)

    def _end(self, context: CommandContext) -> Result:
        """End a terminal.

        Args:
            context: The command.

        Returns:
            The result.
        """
        terminal_id = context.body["terminal_id"]
        found = next((info for info in self._phones.terminals(context.phone_id) if info.id == terminal_id), None)
        if found is not None:
            context.detail["folder"] = str(found.folder)
        self._phones.end(context.phone_id, terminal_id)
        return Result(Code.OK)

    def _ended(self, info: PhoneTerminalInfo) -> None:
        """Write the end of a terminal into the row of its start. It runs one time for each terminal, in any thread.

        Args:
            info: The terminal.
        """
        opened = self._opened.pop(info.id, None)
        if opened is None or info.ended is None:
            return
        self._reasons[info.id] = info.ended
        if len(self._reasons) > _REASONS_KEPT:
            self._reasons.popitem(last=False)
        end = {"ended": info.ended, "ended_at": datetime.now(UTC).isoformat()}
        key = (self.services.user.username, info.phone_id, opened.command_id)
        try:
            stored = self._log_end(key, end)
        except Exception:
            stored = False
        if not stored:
            threading.Thread(target=self._log_end_later, args=(key, end), daemon=True).start()

    def _log_end(self, key: tuple[str, str, str], end: Mapping[str, str]) -> bool:
        """Add the end to the row of a start.

        Args:
            key: The user, the phone and the command.
            end: The reason and the time.

        Returns:
            False while the command runs: its result still replaces the whole detail of the row.
        """
        with Session(self.services.engine) as session, session.begin():
            row = session.get(RemoteControlCommandModel, key)
            if row is None:
                return True
            if row.finished_at is None:
                return False
            row.detail = {**(row.detail or {}), **end}
            return True

    def _log_end_later(self, key: tuple[str, str, str], end: Mapping[str, str]) -> None:
        """Wait for the result of a start, and then add the end.

        Args:
            key: The user, the phone and the command.
            end: The reason and the time.
        """
        deadline = time.monotonic() + _LOG_SECONDS
        problem = "no result of the start"
        while time.monotonic() < deadline:
            time.sleep(_LOG_LOOK_SECONDS)
            try:
                if self._log_end(key, end):
                    return
            except Exception as error:
                problem = type(error).__name__
        logger.warning("The end of a phone terminal is not in the log (%s)", problem)

    def _wake_soon(self, _phone_id: str, terminal_id: str) -> None:
        """Wake the followers of a terminal, from any thread.

        Args:
            _phone_id: The phone.
            terminal_id: The terminal.
        """

        def wake() -> None:
            """Set the event of each follower."""
            for (_session, followed), (_task, news) in self._followers.items():
                if followed == terminal_id:
                    news.set()

        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(wake)

    def _start_follower(
        self, session: PhoneStream, phone_id: str, terminal_id: str, position: int, read: object
    ) -> None:
        """Send the output after a position to a session. It runs on the event loop, after the result went out.

        Args:
            session: The open session of the phone.
            phone_id: The phone.
            terminal_id: The terminal.
            position: The position of the result.
            read: The read that gave the result.
        """
        self._loop = asyncio.get_running_loop()
        key = (session, terminal_id)
        if key in self._followers:
            self._followers[key][0].cancel()
        news = asyncio.Event()
        task = self._loop.create_task(self._send_output(session, phone_id, terminal_id, position, news, read))
        self._followers[key] = (task, news)

        def done(ended: asyncio.Task[None]) -> None:
            """Forget the follower, but not a newer one."""
            if self._followers.get(key, (None,))[0] is ended:
                del self._followers[key]
            if not ended.cancelled() and (error := ended.exception()) is not None:
                logger.warning("The output of a phone terminal stopped (%s)", type(error).__name__)

        task.add_done_callback(done)

    async def _send_output(
        self, session: PhoneStream, phone_id: str, terminal_id: str, position: int, news: asyncio.Event, read: object
    ) -> None:
        """Send the output of a terminal and its end, each time that the connection has room.

        Args:
            session: The open session of the phone.
            phone_id: The phone.
            terminal_id: The terminal.
            position: The position that the phone has.
            news: Set when there is something to read.
            read: The read that this goes on with. A newer one ends it.
        """

        def is_newest() -> bool:
            """Tell whether no newer read of this terminal gave a result to this session."""
            return self._last_reads.get(session, {}).get(terminal_id) is read

        while session.is_open:
            await session.has_room()
            news.clear()
            # A read takes a part of the rate limit, and after a gap it makes the output old.
            if not is_newest():
                return
            try:
                out = await asyncio.to_thread(self._phones.read, phone_id, terminal_id, position)
            except PhoneTerminalError:
                # A phone that may not use the terminal any more reads no last output.
                reason = self._reasons.get(terminal_id, "switched_off")
                session.push([{"type": "terminal.ended", "terminal_id": terminal_id, "reason": reason}])
                return
            if not is_newest():
                return
            if out.data:
                position = out.position
                session.push([{"type": "terminal.output", **_output(out)}])
            if out.retry_after:
                await asyncio.sleep(out.retry_after)
            elif out.terminal.ended is not None:
                session.push([{"type": "terminal.ended", "terminal_id": terminal_id, "reason": out.terminal.ended}])
                return
            else:
                try:
                    await asyncio.wait_for(news.wait(), _LOOK_SECONDS)
                except TimeoutError:
                    continue


def _name(folder: Path) -> str:
    """Return the name of a folder. A phone never gets the path.

    Args:
        folder: The folder.

    Returns:
        The last part.
    """
    return folder.name.encode("utf-8", "replace").decode()[:256]


def _state(info: PhoneTerminalInfo) -> dict[str, Any]:
    """Write a terminal for its phone.

    Args:
        info: The terminal.

    Returns:
        A value of ``TERMINAL_STATE``.
    """
    ends = {"ended": info.ended, "exit_code": info.exit_code}
    return {
        "terminal_id": info.id,
        "folder_name": _name(info.folder),
        "columns": info.columns,
        "rows": info.rows,
        "locked": info.locked,
        **{name: value for name, value in ends.items() if value is not None},
    }


def _output(out: PhoneOutput) -> dict[str, Any]:
    """Write output for its phone.

    Args:
        out: The output.

    Returns:
        The fields of ``TERMINAL_OUTPUT``, and ``modes`` after a gap.
    """
    return {
        "terminal_id": out.terminal.id,
        "position": out.position,
        "data": out.data,
        "skipped": out.skipped,
        **({"modes": out.modes} if out.modes else {}),
    }
