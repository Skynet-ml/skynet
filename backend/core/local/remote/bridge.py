"""Answer the paired phones of this computer, inside the limits that the person set (SKY-1706).

It connects to the relay only while phone control is on. The direct connection has its own listener, which runs only
while :meth:`Bridge.is_allowed` says so and calls the ``DirectHost`` methods. For each command the order is: decrypt,
protocol check, log, limits, handler, log.

**A change of a limit wins.** The first effect of a command runs in :meth:`Bridge._commit`: under one lock, after a new
check of the limits. A route that changes a limit writes the database first and then calls :meth:`Bridge.limits_changed`,
which takes the same lock. So after the route returned, no effect of an older check begins.

The logs of this package have ids, codes and class names, and never a text, a title, a path or a key.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ...api.auth import AuthenticatedUser
from ...api.errors import DomainError
from ...api.local_model_menu import key_and_managed_models
from ...api.routers.local_hosted_link import _mac_name
from ...config import app_env, settings
from ...remote_control.pairing import Deadline, PairedPhone, RemoteControlError, computer_id_for, public_key_bytes
from ...remote_control.protocol import (
    COMMANDS,
    STATUS,
    Code,
    Command,
    CommandRefusedError,
    ComputerChannel,
    ExpiredCommand,
    Result,
    earlier_result,
    push_signal,
)
from ...remote_control.session import HANDSHAKE_SECONDS, ComputerHandshake
from ...storage.models import AgentConversationModel
from .. import hosted_link
from ..chat_providers.base import ChatMode
from . import computer_key, policy, turn_changes
from .command_log import StoredCommandLog, _is_id
from .dialog_proof import Change
from .handlers import attachments, changes, chats, controls, files, git, new_chat, route, tasks, terminal
from .handlers.base import (
    AgentRoutes,
    CommandContext,
    ComputerFacts,
    FixedText,
    GroupHandler,
    PhoneEnd,
    Services,
    failed,
)
from .handlers.notify import PushSignals, Signal, window_in_use
from .local_listener import DirectConnection, DirectHost, LocalListener
from .pairings import Pairings
from .phone_session import PhoneLink, PhoneSession, Route
from .policy import SWITCHED_GROUPS, ChatMissingError, LimitError, Limits, chat_folders
from .relay import (
    UNPROVED_CODES,
    Frame,
    PairingText,
    PhonePresence,
    PhoneText,
    RelayConnection,
    RelayError,
    RelayLink,
    RelayState,
    SessionWanted,
    Transport,
)
from .restart import end_lost_turns, keep_open
from .topics import PushListener, Topics, approved_folder, chat_ids, without_chats
from .turns import LiveTurn, LiveTurns, RemoteTurn, TurnSettings, live_turns

logger = logging.getLogger(__name__)

_MODULES = (chats, new_chat, controls, changes, tasks, attachments, terminal, files, git, route)
# One phone cannot fill the computer with work.
MAX_RUNNING = 32
# Above :data:`MAX_RUNNING`, a command only gets its refusal. Above this, not even that.
_MAX_ANSWERING = 4 * MAX_RUNNING
# New sessions that the relay may ask for, for each phone. A hello costs two keys.
HELLOS_PER_MINUTE = 10
# How long a phone may be away before what it left here ends.
GRACE_SECONDS = 120.0
HOUSEKEEPING_SECONDS = 5.0
# "Disconnect now" would mean nothing if the phone came back in the same second.
DISCONNECT_SECONDS = 60.0
# The direct connection refuses all commands without a list of removed phones for this time.
REMOVED_LIST_SECONDS = 24 * 60 * 60
_HANDSHAKE_CHARS = 8 * 1024
DIRECT_ROOM_BYTES = 1024 * 1024
# The desktop app gives it. The bundle id is no source: a release sets the version after the bundle is made.
APP_VERSION = (app_env("APP_DESKTOP_VERSION") or "")[:256]
_APPLY_SECONDS = 5.0
# Shorter, because a route waits for it.
_TURN_OFF_SECONDS = 3.0


@dataclass(eq=False)
class _Running:
    """One command that runs now."""

    phone_id: str
    context: CommandContext | None = None
    task: asyncio.Task[None] | None = None
    # A limit went down while it ran.
    is_refused: bool = False
    # It came while too many others ran.
    is_too_much: bool = False


class _Lane:
    """The place of one command between the ones of its group. Each one waits for all before it."""

    def __init__(self, before: _Lane | None = None) -> None:
        """Stand behind another command.

        Args:
            before: The command before this one, or ``None`` for none.
        """
        self._before = before
        self._is_over = asyncio.Event()

    async def come(self) -> None:
        """Wait until each command before this one is over."""
        if self._before is not None:
            await self._before.finished()

    async def finished(self) -> None:
        """Wait until this command and each one before it is over."""
        await self.come()
        await self._is_over.wait()
        self._before = None

    def leave(self) -> None:
        """End the wait of the next command."""
        self._is_over.set()


@dataclass(eq=False)
class _Phone:
    """What the bridge knows about one phone. Only for the event loop."""

    sessions: dict[Route, PhoneSession] = field(default_factory=dict)
    handshakes: dict[Route, tuple[ComputerHandshake, PhoneLink]] = field(default_factory=dict)
    hellos: list[float] = field(default_factory=list)
    # The last hello over the relay, and when it went out.
    relay_hello: tuple[str, float] = ("", 0.0)
    lanes: dict[str, _Lane] = field(default_factory=dict)
    running: int = 0
    # It sent more commands than the computer answers, and the log says so already.
    is_flooding: bool = False
    held_until: float = 0.0
    # Since when it has no session. ``None`` also means that its handlers know that it is gone.
    gone_at: float | None = None


class DirectLink:
    """The way to a phone over the direct connection, which sends from any thread."""

    route: Route = "direct"

    def __init__(self, connection: DirectConnection) -> None:
        """Wrap a connection.

        Args:
            connection: The connection of the listener.
        """
        self._connection = connection

    def send(self, texts: Sequence[str]) -> None:
        """Send texts in this order. The listener ends a connection that does not read.

        Args:
            texts: The texts.
        """
        for text in texts:
            self._connection.send(text)

    async def has_room(self) -> None:
        """Wait until the phone read most of what was sent. The listener ends a connection above its own limit."""
        while self._connection.unsent_bytes() > DIRECT_ROOM_BYTES:  # noqa: ASYNC110 - the socket is in another loop
            await asyncio.sleep(0.05)

    def close(self) -> None:
        """End the connection."""
        self._connection.close()


class Bridge:
    """The phones of the local user."""

    def __init__(
        self,
        engine: Engine,
        job_store: Any,
        transport: Transport,
        *,
        turns: LiveTurns = live_turns,
        first_delay: float = 1.0,
        make_listener: Callable[[DirectHost], LocalListener] | None = LocalListener,
    ) -> None:
        """Prepare the bridge. Nothing connects before :meth:`start`, and only while phone control is on.

        Args:
            engine: The local database.
            job_store: The application job store.
            transport: The relay.
            turns: The running turns.
            first_delay: The first wait after an error of the relay. Tests make it short.
            make_listener: Makes the port for the direct connection. ``None`` leaves the group ``route`` out.
        """
        self.username = settings.local_user_email.strip().lower()
        self._engine = engine
        self._transport = transport
        self._first_delay = first_delay
        self._turns = turns
        self._user = AuthenticatedUser(self.username, "user", ())
        self._log = StoredCommandLog(engine, self.username)
        self._gate = threading.RLock()
        # The limits from the last read. ``None`` allows nothing.
        self._limits: Limits | None = None
        # One for the life of the process: a new one ends each request of the file, as after a restart.
        self._signals: PushSignals | None = None
        # A failed read ends all sessions, so the connections must end once too. The second number is what they saw.
        self._failed_reads = 0
        self._failed_reads_seen = 0
        # When this process first saw each pairing, on the monotonic clock. No feed is older than the process.
        self._paired_at: dict[tuple[str, datetime], float] = {}
        self._key: Any = None
        self._account = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._phones: defaultdict[str, _Phone] = defaultdict(_Phone)
        self._running: set[_Running] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._on: list[asyncio.Task[Any]] = []
        self._applying: asyncio.Lock
        # What the handlers heard last: the limits, and the phones that are paired.
        self._told: Limits | None = None
        self._told_phones: set[str] = set()
        self._is_quitting = False
        # Reads the limits again after an error: without them no connection is open, and nothing else would do it.
        self._retry: asyncio.Task[None] | None = None
        self._agent: AgentRoutes | None = None
        self.relay: RelayConnection
        self.pairings: Pairings
        self._make_listener = make_listener
        self._listener: LocalListener | None = None
        # The end of the last list of removed phones. It is not stored, so after a start the first list must come.
        self._list_deadline: Deadline | None = None
        # Direct sessions that missed events or the real limits while the list was too old.
        self._cut: set[PhoneSession] = set()
        self._topics = Topics(engine, job_store, self._user, turns)
        services = Services(
            engine=engine,
            job_store=job_store,
            user=self._user,
            turns=turns,
            emit=self.emit,
            is_allowed=self.is_group_allowed,
            hold_limits=self._hold_limits,
            agent=self._agent_routes,
            computer=ComputerFacts(
                id=self.computer_id,
                name=_mac_name,
                app_version=APP_VERSION,
                limits=self._shown_limits,
                id_key=lambda: computer_key.id_key(engine, self.username),
                model_menu=lambda: key_and_managed_models(engine, self.username),
            ),
        )
        self.handlers: dict[str, GroupHandler] = {}
        for module in _MODULES:
            handler = module.Handler(services)
            self.handlers[handler.group] = handler
        route_handler = self.handlers["route"]
        if make_listener is not None and isinstance(route_handler, route.Handler):
            route_handler.route = lambda: self._listener.route if self._listener is not None else None
        self._chats = self.handlers["chats"]
        assert isinstance(self._chats, chats.Handler)
        self._chats.topics = self._topics
        controls_handler, new_chat_handler = self.handlers["controls"], self.handlers["new_chat"]
        if isinstance(controls_handler, controls.Handler) and isinstance(new_chat_handler, new_chat.Handler):
            controls_handler.chats, controls_handler.read_choices = self._chats, new_chat_handler.read_choices
        self._commands = {name: run for handler in self.handlers.values() for name, run in handler.commands().items()}
        self._topics.settings_of = self._settings_of
        self._topics.limits_now = lambda: self._limits
        self._topics.snapshot_fields = self._snapshot_fields
        self._topics.shown_model = self.handlers["new_chat"].shown_model
        self._topics.after_turn = self._after_turn
        queues, shown_model = self._chats.queues, self._topics.shown_model
        self._topics.queue_of = lambda chat_id: queues.shown(chat_id, shown_model)
        self._turns.is_known_phone = self._is_known_phone

    def attach_agent(self, routes: AgentRoutes) -> None:
        """Get the functions of the chat routes.

        Args:
            routes: The functions.
        """

        async def start(message: RemoteTurn) -> LiveTurn:
            """Start a turn, and learn a new chat at once: its row allows it also while "all chats" is off.

            Args:
                message: The message of the phone.

            Returns:
                The turn.
            """
            turn = await routes.start(message)
            if message.new_chat is not None:
                try:
                    await asyncio.to_thread(self._read_state)
                except Exception as error:
                    # The turn runs, so the phone gets its answer. Nothing else is allowed until the next good read.
                    logger.warning("The limits for phones were not read (%s)", type(error).__name__)
                self._topics.refresh_list()
            return turn

        self._agent = replace(routes, start=start)

    def _agent_routes(self) -> AgentRoutes:
        """Return the functions of the chat routes.

        Raises:
            RuntimeError: The app has no chat routes.
        """
        if self._agent is None:
            raise RuntimeError("The chat routes are not attached.")
        return self._agent

    async def start(self) -> None:
        """Read the limits when the app starts, and connect if phone control is on."""
        self._is_quitting = False
        self._loop = asyncio.get_running_loop()
        self._applying = asyncio.Lock()
        self.relay = RelayConnection(self._transport, self, first_delay=self._first_delay)
        self.pairings = Pairings(self._engine, self.relay, self._after_pairing)
        hosted_link.on_sign_out(self._signed_out)
        hosted_link.on_new_link(self._new_link)
        try:
            await asyncio.to_thread(self._read_state)
        except Exception as error:
            # The app must start without it. The limits are read again soon.
            logger.warning("Phone control did not start (%s)", type(error).__name__)
        try:
            await self._apply()
        except Exception as error:
            logger.warning("Phone control did not go on (%s)", type(error).__name__)

    async def stop(self) -> None:
        """Close each connection when the app stops. The limits and the phones stay."""
        hosted_link.on_sign_out(None)
        hosted_link.on_new_link(None)
        self._is_quitting = True
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        with self._gate:
            self._limits = None
        self._turns.set_user(None)
        await self._apply()
        self._loop = None

    def _signed_out(self, username: str) -> None:
        """Learn that the computer signed out, or that another account signed in. The phones are removed already.

        Args:
            username: The local user.
        """
        if username != self.username:
            return
        try:
            self.limits_changed()
        except Exception as error:
            # Nothing is allowed now, and the sign-out must go on.
            logger.warning("The limits for phones were not read (%s)", type(error).__name__)

    def _new_link(self, username: str) -> None:
        """Learn that the person approved this computer in the browser. It runs in any thread.

        Args:
            username: The local user.
        """
        loop = self._loop
        if username == self.username and loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self.relay.retry)

    def limits_changed(self) -> None:
        """Apply a change of the limits or of the phones. Call it from any thread, after the change is stored.

        When it returns, no session of a removed phone works, and no effect of an older check begins.
        """
        try:
            self._read_state()
        finally:
            # Also after an error: nothing is allowed then.
            self._apply_soon()

    def _apply_soon(self) -> None:
        """Run :meth:`_apply` on the event loop, and wait for it when the caller is another thread."""
        loop = self._loop
        if loop is None:
            return
        try:
            on_loop = asyncio.get_running_loop() is loop
        except RuntimeError:
            on_loop = False
        try:
            applied = asyncio.run_coroutine_threadsafe(self._apply(), loop)
        except RuntimeError:
            # The app stops.
            return
        if not on_loop:
            try:
                applied.result(_APPLY_SECONDS)
            except TimeoutError:
                # The keys of removed phones are gone already. The rest goes on.
                logger.warning("A change of the limits for phones takes long")

    def _read_state(self) -> None:
        """Read the limits again, and end the keys of each phone that is gone. It works in any thread.

        Raises:
            Exception: The database did not answer. Nothing is allowed then until the next good read.
        """
        with self._gate:
            try:
                limits = policy.read_limits(self._engine, self.username)
                if limits.enabled:
                    link = hosted_link.link_status(self._engine, self.username)
                    self._account = (link.account_label or "") if link is not None else ""
                    if self._key is None:
                        self._key = computer_key.signing_key(self._engine, self.username)
                now = time.monotonic()
                pairings = [(phone.phone_id, phone.paired_at) for phone in limits.phones]
                self._paired_at = {pairing: self._paired_at.get(pairing, now) for pairing in pairings}
                # A worker thread can still read while the app stops.
                self._limits = None if self._is_quitting else limits
            except Exception:
                # Without limits before, the work after an earlier failed read still goes on.
                if self._limits is not None:
                    self._limits = None
                    self._failed_reads += 1
                    self._apply_later()
                raise
            finally:
                is_on = self._limits is not None and self._limits.enabled
                self._turns.set_user(self.username if is_on else None)
                loop = self._loop
                if not is_on and loop is not None and not loop.is_closed():
                    # At each read, because phone control can be on again before the change is applied.
                    loop.call_soon_threadsafe(self.pairings.end, "failed", self.pairings.open_id)
                for phone_id, phone in list(self._phones.items()):
                    if not self._is_paired_id(phone_id):
                        for session in list(phone.sessions.values()):
                            session.end_now()
                self._refresh_listener()

    def _refresh_listener(self) -> None:
        """Let the direct port see a change of the phones or the limits at once, from any thread."""
        listener = self._listener
        if listener is not None:
            listener.refresh()

    async def _run_listener(self) -> None:
        """Open the direct port when it is allowed, and close it when it is not."""
        if self._make_listener is None:
            return
        if self.is_allowed() and self._listener is None:
            self._listener = self._make_listener(self)
            self._listener.start()
        elif not self.is_allowed() and self._listener is not None:
            listener, self._listener = self._listener, None
            await asyncio.to_thread(listener.stop)

    def _apply_later(self) -> None:
        """Run :meth:`_apply` in its own task on the event loop, and do not wait for it. It works in any thread."""
        loop = self._loop
        if loop is None or self._is_quitting:
            return
        try:
            loop.call_soon_threadsafe(lambda: self._run(self._apply()))
        except RuntimeError:
            # The app stops.
            return

    async def _apply(self) -> None:
        """Bring the connections, sessions and commands in line with the limits. After an error, try again soon."""
        try:
            if await self._bring_in_line():
                await self._bring_in_line()
        except Exception:
            self._try_again()
            raise
        if self._limits is None:
            self._try_again()

    def _try_again(self) -> None:
        """Read the limits again soon, unless the app stops or a task does it already."""
        if self._is_quitting or (self._retry is not None and not self._retry.done()):
            return
        self._retry = self._run(self._read_again())

    async def _read_again(self) -> None:
        """Read and apply the limits every few seconds until it works."""
        while not self._is_quitting:
            await asyncio.sleep(HOUSEKEEPING_SECONDS)
            try:
                await asyncio.to_thread(self._read_state)
                await self._apply()
            except Exception as error:
                logger.warning("Phone control did not go on (%s)", type(error).__name__)
                continue
            # No other work can run between this check and the end of the task, so no failed read gets lost.
            if self._limits is not None:
                return

    async def _bring_in_line(self) -> bool:
        """Do the work of :meth:`_apply`, one call at a time.

        Returns:
            True when it only ended the connections after a failed read, but a later read worked. Then call it again.
        """
        if self._limits is None:
            # The app stops, or nobody can read the limits.
            self.pairings.end("failed")
        async with self._applying:
            failed_reads = self._failed_reads
            is_lost = failed_reads != self._failed_reads_seen and bool(self._on)
            # The sessions ended with the failed read. Without a new connection, the phones would not learn it.
            limits = None if is_lost else self._limits
            is_on = limits is not None and limits.enabled
            await self._stop_refused()
            for phone_id in list(self._phones):
                if not self._is_paired_id(phone_id):
                    self._drop_phone(phone_id)
            assert isinstance(self._chats, chats.Handler)
            if is_on and not self._on:
                # Before any phone reads a chat: what was open in the process before this one has an end.
                self._turns.note_lost(await asyncio.to_thread(end_lost_turns, self._engine, self.username))
                await self._chats.queues.load()
            await self._chats.drop_unpaired()
            await asyncio.to_thread(self._tell_change, limits)
            if limits is not None:
                paired = {phone.phone_id for phone in limits.phones}
                for turn in self._turns.all_running():
                    # The person removed the phone, so the text that it sent must not go on.
                    if turn.phone_id is not None and turn.phone_id not in paired:
                        turn.stop()
            if is_on and not self._on:
                self._turns.find_folder = self._find_folder
                self._turns.name_card = self._name_card
                self._turns.desk_message = self._desk_message
                self._turns.desk_request = self._desk_request
                self._turns.keep_open = partial(keep_open, self._engine)
                self._turns.ended_unheard = self.handlers["controls"].turn_ended
                self._turns.look = self._look
                for turn in self._turns.listen(self._topics, self.username):
                    self._chats.turn_ended(turn, is_late=True)
                watch = self._topics.watch_list(lambda: self._limits, self._is_list_followed)
                state_dir = Path(settings.local_state_dir or tempfile.gettempdir())
                if self._signals is None:
                    self._signals = PushSignals(
                        state_dir / "push-signals.json",
                        send=self._send_push,
                        allowed=self._is_chat_shown,
                        at_desk=lambda: window_in_use(state_dir, time.time()),
                    )
                signals = self.push = self._signals
                # The turns went on while phone control was off, so a request can still wait.
                signals.resume(
                    [(turn.chat_id, ask["id"]) for turn in self._turns.all_running() for ask in turn.open_requests()]
                )
                works = (self.relay.run(), self._keep_house(), watch, signals.run())
                self._on = [asyncio.create_task(work) for work in works]
            elif not is_on and self._on:
                for task in self._on:
                    task.cancel()
                await asyncio.gather(*self._on, return_exceptions=True)
                self._on = []
                self.push = None
                self._topics.clear()
                self._turns.listener = None
                if limits is not None:
                    await self._turn_off_at_server()
            if is_on and limits is not None:
                await self._show_limits(limits)
                if self.relay.state == "online":
                    self._run(self._tell_phones())
            await self._run_listener()
            self._failed_reads_seen = failed_reads
            return is_lost and self._limits is not None

    def _tell_change(self, limits: Limits | None) -> None:
        """Tell the handlers what changed, also about phones with no session. It runs in a worker thread.

        Args:
            limits: The limits now. ``None`` when the app quits, or when nobody can read them.
        """
        if limits is not None and limits != self._told:
            for handler in self.handlers.values():
                try:
                    handler.limits_changed(limits)
                except Exception as error:
                    logger.warning("The group %s did not take the limits (%s)", handler.group, type(error).__name__)
        was_on = self._told is not None and self._told.enabled
        paired = self._told_phones if limits is None else {phone.phone_id for phone in limits.phones}
        for phone_id in self._told_phones - paired:
            self._tell_ended(phone_id, "removed")
        if was_on and (limits is None or not limits.enabled):
            for phone_id in self._told_phones & paired:
                self._tell_ended(phone_id, "quit" if self._is_quitting else "off")
        self._told, self._told_phones = limits, paired

    async def _turn_off_at_server(self) -> None:
        """Tell the server that the person turned phone control off, so that no phone tries this computer.

        A server that does not hear it still sees after 45 seconds that this computer is offline.
        """
        try:
            async with asyncio.timeout(_TURN_OFF_SECONDS):
                await self._transport.turn_off()
        except Exception as error:
            # The token comes from the database, so other errors than the ones of the relay can come too.
            logger.info("The server did not hear that phone control is off (%s)", type(error).__name__)

    async def _tell_phones(self) -> None:
        """Tell the server which phones are paired, so that it drops one that the person removed here.

        Each new connection does it too, so an error here needs no second try.
        """
        try:
            await self._transport.keep_phones(self.paired_ids())
        except Exception as error:
            logger.info("The server did not take the list of phones (%s)", type(error).__name__)

    async def _stop_refused(self) -> None:
        """Cancel each running command that the limits do not allow any more. One with no context is checked later."""
        for running in tuple(self._running):
            if running.context is None:
                continue
            try:
                await asyncio.to_thread(self._recheck, running.context, None)
            except Exception:
                running.is_refused = True
                self._cancel(running)

    @staticmethod
    def _cancel(running: _Running) -> None:
        """Cancel a command, but not after its commit: what it stored must get its end.

        Args:
            running: The command.
        """
        if running.task is not None and not (running.context is not None and running.context.is_committed):
            running.task.cancel()

    async def _show_limits(self, limits: Limits) -> None:
        """Send the limits to the phones, and end each view of a chat that is not allowed now.

        Args:
            limits: The limits.
        """
        sessions = self._sessions()
        followed = {session.chat_id for session in sessions if session.chat_id is not None}
        needed = followed | self._topics.kept_chats()
        allowed = await asyncio.to_thread(self._allowed_chats, limits, needed) if needed else set()
        self._topics.hide(needed - allowed)
        for session in sessions:
            if session.chat_id is not None and session.chat_id not in allowed:
                session.lose_chat()
            session.push([{"type": "limits.changed", "limits": self._shown_limits(limits)}])
        self._topics.refresh_list()

    def _allowed_chats(self, limits: Limits, chat_ids: set[str]) -> set[str]:
        """Find the chats that a phone may still see.

        Args:
            limits: The limits.
            chat_ids: The chats.

        Returns:
            The allowed ones.
        """
        with Session(self._engine) as session:
            rows = [session.get(AgentConversationModel, chat_id) for chat_id in chat_ids]
            return {row.id for row in rows if row is not None and limits.allows_chat(row)}

    async def _visible(self, value: Any) -> Any:
        """Leave out what the limits hide now. Nothing may wait between this and the send.

        Args:
            value: Events, or the body of an answer.

        Returns:
            The rest, or ``None`` when the value itself is about a hidden chat.
        """
        found = chat_ids(value)
        while found:
            limits = self._limits
            allowed = await asyncio.to_thread(self._allowed_chats, limits, found) if limits is not None else set()
            # A change in the meantime wins.
            if limits is self._limits:
                hidden = found - allowed
                return without_chats(value, hidden) if hidden else value
        return value

    async def _keep_house(self) -> None:
        """End old sessions, and see changes that another process stored."""
        while True:
            await asyncio.sleep(HOUSEKEEPING_SECONDS)
            try:
                before = self._limits
                await asyncio.to_thread(self._read_state)
                if self._limits != before:
                    self._run(self._apply())
                    continue
                followed = {session.chat_id for session in self._sessions() if session.chat_id is not None}
                if followed and self._limits is not None:
                    # A link in the path of the chat can lead to another folder now.
                    allowed = await asyncio.to_thread(self._allowed_chats, self._limits, followed)
                    for session in self._sessions():
                        if session.chat_id is not None and session.chat_id not in allowed:
                            session.lose_chat()
                self._end_old()
                self._topics.forget_old()
            except Exception as error:
                logger.warning("The check of the phone sessions failed (%s)", type(error).__name__)

    def _end_old(self) -> None:
        """End sessions whose time is over or whose phone is away, and tell the handlers."""
        now = time.monotonic()
        relay_lost = self.relay.lost_at
        for phone_id, phone in list(self._phones.items()):
            for session in list(phone.sessions.values()):
                away = [moment for moment in (session.lost_at, relay_lost) if moment is not None]
                is_away = session.link.route == "relay" and away and now - min(away) >= GRACE_SECONDS
                if session.is_expired() or is_away:
                    session.end()
            if phone.gone_at is not None and now - phone.gone_at >= GRACE_SECONDS and not phone.sessions:
                phone.gone_at = None
                self._run(asyncio.to_thread(self._tell_ended, phone_id, "ended"))
            if not phone.sessions and not phone.running and phone.gone_at is None and now > phone.held_until:
                phone.hellos = [moment for moment in phone.hellos if now - moment < 60]
                if not phone.hellos:
                    del self._phones[phone_id]

    def _run(self, work: Any) -> asyncio.Task[Any]:
        """Run work in its own task.

        Args:
            work: The coroutine.

        Returns:
            The task.
        """
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _paired(self, phone_id: str) -> PairedPhone | None:
        """Return a phone that is paired now.

        Args:
            phone_id: The phone.

        Returns:
            The phone with its keys, or ``None`` also while phone control is off.
        """
        return next((phone for phone in self.paired_phones() if phone.phone_id == phone_id), None)

    def _is_paired_id(self, phone_id: str) -> bool:
        """Tell whether a phone is paired and phone control is on.

        Args:
            phone_id: The phone.

        Returns:
            Whether it may have a session.
        """
        return self._paired(phone_id) is not None

    def _is_known_phone(self, phone_id: str) -> bool:
        """Tell whether a phone was not removed, also while phone control is off.

        Args:
            phone_id: The phone.

        Returns:
            True also while the limits cannot be read.
        """
        return self._limits is None or any(phone.phone_id == phone_id for phone in self._limits.phones)

    @property
    def push(self) -> PushListener | None:
        """Return what decides about push signals (SKY-1738). Nobody sends one while it is ``None``."""
        return self._topics.push

    @push.setter
    def push(self, listener: PushListener | None) -> None:
        """Set what decides about push signals.

        Args:
            listener: It learns each request, answer and end, and calls :meth:`send_signal`.
        """
        self._topics.push = listener

    async def _is_chat_shown(self, chat_id: str) -> bool:
        """Tell whether a phone may see a chat now.

        Args:
            chat_id: The chat.

        Returns:
            True when at least one phone may see it.

        Raises:
            RelayError: Phone control is off now, or nobody can read the limits.
        """
        limits = self._limits
        if limits is None or not limits.enabled:
            # The signal must wait and not end: phone control can come back while the request still waits.
            raise RelayError("remote.phone_control_off")
        return bool(await asyncio.to_thread(self._allowed_chats, limits, {chat_id}))

    async def _send_push(self, signal: Signal) -> None:
        """Send a signal of the push listener.

        Args:
            signal: The signal.

        Raises:
            RelayError: A new try can help.
        """
        try:
            await self.send_signal(signal.type, signal.chat_id, signal.event_id)
        except RelayError as error:
            # The server refuses these until the registration of this computer ends.
            if not error.final or error.code in UNPROVED_CODES:
                raise
            logger.warning("The server refused a push signal (%s)", error.code)

    async def send_signal(self, signal_type: str, chat_id: str, event_id: str) -> None:
        """Ask the server for a push to the phones that do not follow the chat now.

        Args:
            signal_type: ``needs_you``, ``answered``, ``done`` or ``failed``.
            chat_id: The chat.
            event_id: The id from the push listener.

        Raises:
            RelayError: The server did not take it.
        """
        # A phone that left keeps its session for some time, but nobody sees its screen.
        following = sorted(
            {
                session.phone.phone_id
                for session in self._sessions()
                if session.chat_id == chat_id
                and session.is_open
                and session.lost_at is None
                and not self._is_held(session)
            }
        )
        await self._transport.signal(push_signal(signal_type, chat_id, event_id, following))

    def is_group_allowed(self, phone_id: str, group: str) -> bool:
        """Tell whether a phone may use a command group now.

        Args:
            phone_id: The phone.
            group: The group.

        Returns:
            False also for a group with a switch that is off.
        """
        limits = self._limits
        return self._is_paired_id(phone_id) and (
            group not in SWITCHED_GROUPS or (limits is not None and group in limits.groups)
        )

    @property
    def supported_groups(self) -> list[str]:
        """Return the groups with a switch whose handler is built."""
        return [group for group in SWITCHED_GROUPS if self.handlers[group].commands()]

    @property
    def connection(self) -> RelayState:
        """Return the state of the connection to the relay."""
        return self.relay.state if self._loop is not None else "off"

    def connected(self) -> list[dict[str, Any]]:
        """List the phones with a live session for the desk.

        Returns:
            One row for each followed chat, or one with no chat.
        """
        rows: list[dict[str, Any]] = []
        for phone in list(self._phones.values()):
            sessions = [session for session in list(phone.sessions.values()) if session.is_open]
            # A held session gets no events, so the person must not read that the phone sees the chat.
            chats_followed = {
                session.chat_id for session in sessions if session.chat_id is not None and not self._is_held(session)
            }
            for chat_id in sorted(chats_followed) or ([None] if sessions else []):
                session = next((item for item in sessions if item.chat_id == chat_id), sessions[0])
                rows.append(
                    {
                        "phone_id": session.phone.phone_id,
                        "name": session.phone.name,
                        "conversation_id": chat_id,
                        "since": session.since.isoformat(),
                    }
                )
        return rows

    def _sessions(self) -> list[PhoneSession]:
        """Return every open session."""
        return [session for phone in self._phones.values() for session in phone.sessions.values()]

    def _is_list_followed(self) -> bool:
        """Tell whether a phone follows the chat list."""
        return any(session.follows_list for session in self._sessions())

    def _shown_limits(self, limits: Limits) -> dict[str, Any]:
        """Write the limits for a phone.

        Args:
            limits: The limits.

        Returns:
            A value of ``LIMITS``. A folder has its name, and not its path.
        """

        def state(group: str) -> str:
            """Return the state of a group.

            Args:
                group: The group.

            Returns:
                ``not_built``, ``off`` or ``allowed``.
            """
            if not self.handlers[group].commands():
                return "not_built"
            return "off" if group in SWITCHED_GROUPS and group not in limits.groups else "allowed"

        return {
            "all_chats": limits.all_chats,
            "folders": [{"folder_id": folder.id, "name": _folder_name(folder)} for folder in limits.folders][:200],
            "highest_mode": limits.highest_mode().value,
            "groups": [{"group": group, "state": state(group)} for group in self.handlers],
            "session_approval": limits.session_approval,
        }

    def _find_folder(self, chat_id: str) -> tuple[str, str]:
        """Find the approved folder that holds the folder of a chat. It runs in a worker thread.

        Args:
            chat_id: The chat.

        Returns:
            Its id and name; two empty texts for a chat outside.
        """
        limits = self._limits
        with Session(self._engine) as session:
            row = session.get(AgentConversationModel, chat_id)
            folders = chat_folders(row) if row is not None else []
        folder = approved_folder(limits, folders[0]) if limits is not None and folders else None
        return (folder.id, _folder_name(folder)) if folder is not None else ("", "")

    def _look(self, turn: LiveTurn) -> Callable[[], None] | None:
        """Read the files of a chat's folder before a turn. It runs in a worker thread.

        Args:
            turn: The turn.

        Returns:
            The function that compares them after the turn; ``None`` for a chat outside, and for one with more than
            one repository, because a change in the others would stay unseen.
        """
        limits = self._limits
        with Session(self._engine) as session:
            row = session.get(AgentConversationModel, turn.chat_id)
            folders = chat_folders(row) if row is not None else []
        folder = approved_folder(limits, folders[0]) if limits is not None and len(folders) == 1 else None
        return turn_changes.look(self._engine, turn, folders[0], folder.path) if folder is not None else None

    def _name_card(self, turn: LiveTurn, event: dict[str, Any]) -> dict[str, Any]:
        """Let the handler of the tasks name the subagent of a request.

        Args:
            turn: The turn.
            event: The event.

        Returns:
            The event.
        """
        return self.handlers["tasks"].name_card(turn, event)

    def phone_settings(self) -> Mapping[str, Mapping[str, Any]]:
        """Return the settings that the desktop window shows in the chats that a phone changed.

        Returns:
            The settings by chat.
        """
        return self.handlers["controls"].phone_settings()

    def _desk_request(self, chat_id: str, request: Any) -> Any:
        """Let the handler of the controls correct a message from the desk.

        Args:
            chat_id: The chat.
            request: The message.

        Returns:
            The message that the turn runs with.
        """
        return self.handlers["controls"].desk_request(chat_id, request)

    def _desk_message(self, chat_id: str, request: Any) -> None:
        """Tell the handlers the settings of a message from the desk.

        Args:
            chat_id: The chat.
            request: The message.
        """
        for handler in self.handlers.values():
            handler.desk_message(chat_id, request)

    def _after_turn(self, turn: LiveTurn) -> None:
        """Tell the handlers that a turn ended.

        Args:
            turn: The turn.
        """
        for handler in self.handlers.values():
            handler.turn_ended(turn)

    def _settings_of(self, chat_id: str) -> TurnSettings:
        """Return what the next turn of a chat runs with. It runs in a worker thread.

        Args:
            chat_id: The chat.

        Returns:
            The settings of the handler that keeps them, else the ones of the last message.
        """
        kept = (handler.settings(chat_id) for handler in self.handlers.values())
        return next((found for found in kept if found is not None), None) or self._topics.stored_settings(chat_id)

    def _snapshot_fields(self, chat_id: str, messages: Sequence[Any], running: bool) -> Mapping[str, Any]:
        """Collect the optional fields of a snapshot.

        Args:
            chat_id: The chat.
            messages: Its messages.
            running: Whether a turn runs.

        Returns:
            The fields.
        """
        found: dict[str, Any] = {}
        for handler in self.handlers.values():
            found.update(handler.snapshot_fields(chat_id, messages, running))
        return found

    def _open_link(self, phone_id: str, link: PhoneLink) -> None:
        """Send the hello of a new session. The session that is open stays until the phone signed.

        Args:
            phone_id: The phone. The caller can be a server that nobody trusts.
            link: The way to it.
        """
        paired = self._paired(phone_id)
        if paired is None or self._key is None:
            link.close()
            return
        phone, now = self._phones[phone_id], time.monotonic()
        phone.hellos = [moment for moment in phone.hellos if now - moment < 60]
        if now < phone.held_until or len(phone.hellos) >= HELLOS_PER_MINUTE:
            link.close()
            return
        phone.hellos.append(now)
        try:
            handshake = ComputerHandshake(self._key, paired, self._is_same_phone)
            hello = handshake.hello()
        except RemoteControlError:
            link.close()
            return
        phone.handshakes[link.route] = (handshake, link)
        if link.route == "relay":
            phone.relay_hello = (hello, now)
        link.send([hello])

    def _greet(self, phone_id: str) -> None:
        """Answer the start of a phone's stream at the relay.

        At a new connection of the computer, the relay says two times that a phone is here, in any order. A second
        handshake would refuse the answer to the first hello, so a fresh one stays and the same text goes out again.
        The relay drops the repeat, unless the phone lost the first one with its old stream.

        Args:
            phone_id: The phone. The caller can be a server that nobody trusts.
        """
        phone, now = self._phones.get(phone_id), time.monotonic()
        if phone is None or "relay" not in phone.handshakes or now - phone.relay_hello[1] >= HANDSHAKE_SECONDS / 2:
            self._open_link(phone_id, RelayLink(self.relay, phone_id))
            return
        phone.hellos = [moment for moment in phone.hellos if now - moment < 60]
        if now >= phone.held_until and len(phone.hellos) < HELLOS_PER_MINUTE:
            phone.hellos.append(now)
            phone.handshakes["relay"][1].send([phone.relay_hello[0]])

    def _is_same_phone(self, phone: PairedPhone) -> bool:
        """Tell whether exactly this phone is still paired. It answers from memory, in any thread.

        Args:
            phone: The phone of a session.

        Returns:
            False also for other keys.
        """
        now = self._paired(phone.phone_id)
        return now is not None and (now.device_key, now.command_key) == (phone.device_key, phone.command_key)

    def _receive(self, phone_id: str, route_name: Route, text: str) -> None:
        """Take a text of a phone.

        Args:
            phone_id: The phone that the route names.
            route_name: The route.
            text: The text. It can be anything.
        """
        phone = self._phones.get(phone_id)
        if phone is None:
            return
        if route_name in phone.handshakes and len(text) <= _HANDSHAKE_CHARS and _kind(text) == "session.answer":
            self._finish_handshake(phone_id, phone, route_name, text)
            return
        session = phone.sessions.get(route_name)
        if session is None or not session.is_open:
            return
        session.lost_at = None
        try:
            command = session.channel.read(text)
        except CommandRefusedError as error:
            session.send_result(error.command_id, error.command_type, Result(Code(error.code)))
        except RemoteControlError as error:
            if error.code in (Code.CLOSED, Code.EXPIRED, Code.REMOVED):
                session.end()
        else:
            if command is None:
                # A route brought the same text two times.
                return
            if route_name == "direct":
                is_fresh = self._has_fresh_list()
                if not is_fresh or COMMANDS[command.type].consent:
                    # Only the server can check the AI consent. Not in the log, so the same command works there, and
                    # after the next list.
                    reason = "consent" if is_fresh else ""
                    session.send_result(command.command_id, command.type, Result(Code.SERVER_NEEDED, reason=reason))
                    return
            self._take_command(phone, session, command)

    def _finish_handshake(self, phone_id: str, phone: _Phone, route_name: Route, text: str) -> None:
        """Open the session after a correct answer, and end the one before it on the same route.

        Args:
            phone_id: The phone.
            phone: What the bridge knows about it.
            route_name: The route.
            text: The answer.
        """
        handshake, link = phone.handshakes.pop(route_name)
        limits = self._limits
        try:
            finish, opened = handshake.finish(text)
        except RemoteControlError as error:
            logger.info("A session with a phone did not open (%s)", error.code)
            link.close()
            return
        paired = self._paired(phone_id)
        if limits is None or paired is None:
            opened.close()
            link.close()
            return
        channel = ComputerChannel(opened, self._key, paired, _now_ms)
        # The limits can be newer than the ones of the check above, and then the phone starts with no old event.
        seen = [at for (known, _), at in self._paired_at.items() if known == phone_id]
        old = phone.sessions.get(route_name)
        phone.gone_at = None
        session = PhoneSession(
            paired,
            link,
            opened,
            channel,
            self._topics,
            self._session_ended,
            self._shown_limits,
            self._limits_or_refuse,
            max(seen, default=time.monotonic()),
            self._visible,
            self._is_cut,
        )
        phone.sessions[route_name] = session
        if old is not None:
            old.end()
            if route_name == "relay":
                # The phone cannot read the texts of the old session any more.
                self.relay.forget("phone", phone_id)
        link.send([finish])
        if self._is_cut(session):
            # The phone can be one that the person removed on the web, so it gets the lowest limits and no folder name.
            limits = replace(
                limits,
                all_chats=False,
                max_mode=ChatMode.SUPERVISED,
                full_access=False,
                groups=frozenset(),
                session_approval=False,
                folders=(),
            )
        session.send_ready(self._shown_limits(limits), APP_VERSION)

    def _limits_or_refuse(self) -> Limits:
        """Return the limits from memory.

        Raises:
            LimitError: Phone control is off.
        """
        if self._limits is None or not self._limits.enabled:
            raise LimitError("off")
        return self._limits

    def _session_ended(self, session: PhoneSession) -> None:
        """Forget an ended session. The handlers wait if the phone comes back.

        Args:
            session: The session.
        """
        self._cut.discard(session)
        phone = self._phones.get(session.phone.phone_id)
        if phone is None:
            return
        if phone.sessions.get(session.link.route) is session:
            del phone.sessions[session.link.route]
        if not phone.sessions:
            phone.gone_at = time.monotonic()

    def _drop_phone(self, phone_id: str) -> None:
        """End everything of a phone in the bridge at once. The handlers hear it from :meth:`_tell_change`.

        Args:
            phone_id: The phone.
        """
        phone = self._phones.pop(phone_id)
        for _handshake, link in phone.handshakes.values():
            link.close()
        for session in list(phone.sessions.values()):
            session.end()
        for running in tuple(self._running):
            if running.phone_id == phone_id:
                self._cancel(running)
        self.relay.forget("phone", phone_id)

    def _tell_ended(self, phone_id: str, reason: PhoneEnd) -> None:
        """Let each handler end what a phone left. It runs in a worker thread.

        Args:
            phone_id: The phone.
            reason: Why it is gone.
        """
        for handler in self.handlers.values():
            try:
                handler.phone_ended(phone_id, reason)
            except Exception as error:
                logger.warning("The group %s did not end for a phone (%s)", handler.group, type(error).__name__)

    def disconnect(self, phone_id: str) -> None:
        """Close the live sessions of a phone now. It stays paired and can come back after a minute.

        Args:
            phone_id: The phone.
        """

        def close() -> None:
            """Close them on the event loop."""
            phone = self._phones.get(phone_id)
            if phone is None:
                return
            phone.held_until = time.monotonic() + DISCONNECT_SECONDS
            for _handshake, link in phone.handshakes.values():
                link.close()
            phone.handshakes.clear()
            for session in list(phone.sessions.values()):
                session.end()

        phone = self._phones.get(phone_id)
        for session in list(phone.sessions.values()) if phone is not None else []:
            session.end_now()
        if self._loop is not None:
            self._loop.call_soon_threadsafe(close)

    def emit(self, phone_id: str, events: Sequence[Mapping[str, Any]]) -> None:
        """Send events to each open session of a phone, from any thread.

        Args:
            phone_id: The phone.
            events: Values of ``EVENTS`` with their ``type``.
        """

        def push() -> None:
            """Hand the events over on the event loop."""
            phone = self._phones.get(phone_id)
            for session in list(phone.sessions.values()) if phone is not None else []:
                session.push(events)

        if self._loop is not None:
            self._loop.call_soon_threadsafe(push)

    def _take_command(self, phone: _Phone, session: PhoneSession, command: Command | ExpiredCommand) -> None:
        """Start the work of a command in its own task.

        Args:
            phone: What the bridge knows about the phone.
            session: The session.
            command: The command, with a correct signature and form.
        """
        if phone.running >= _MAX_ANSWERING:
            # The phone asks with ``command.status`` for a command that has no answer.
            if not phone.is_flooding:
                phone.is_flooding = True
                logger.warning("A phone sent more commands than this computer answers at one time")
            return
        phone.running += 1
        running = _Running(session.phone.phone_id, is_too_much=phone.running > MAX_RUNNING)
        self._running.add(running)
        turn = _Lane()
        if isinstance(command, Command) and command.type != STATUS:
            handler = self.handlers[command.spec.group]
            if command.type not in handler.urgent and not running.is_too_much:
                # The commands of one group keep their order, for example the input of a terminal. The place is taken
                # here, because the question to the log can take longer for the first command than for the second.
                turn = _Lane(phone.lanes.get(handler.group))
                phone.lanes[handler.group] = turn
        running.task = self._run(self._work(session, command, running, turn))

        def done(_task: asyncio.Task[None]) -> None:
            """Count the command out, also one that was cancelled before its first step."""
            phone.running -= 1
            if phone.running <= MAX_RUNNING:
                phone.is_flooding = False
            self._running.discard(running)
            turn.leave()

        running.task.add_done_callback(done)

    async def _work(
        self, session: PhoneSession, command: Command | ExpiredCommand, running: _Running, turn: _Lane
    ) -> None:
        """Run one command one time, and send its result.

        Args:
            session: The session.
            command: The command.
            running: The entry of the running command.
            turn: Its place between the commands of its group.
        """
        then: list[Callable[[], None]] = []
        try:
            # First the log: also a late command gets the answer of its first run, and the state of a command has no
            # limit.
            earlier = await asyncio.to_thread(earlier_result, self._log, session.phone.phone_id, command)
            if earlier is not None or not isinstance(command, Command):
                result = earlier or Result(Code.EXPIRED)
            else:
                result = await self._logged(session, command, running, then, turn)
                if result.code == Code.OK:
                    shown = await self._visible(dict(result.body))
                    if shown is not None:
                        result = replace(result, body=shown)
                    else:
                        running.is_refused = True
                        if running.context is None or not running.context.is_committed:
                            result = Result(Code.NOT_ALLOWED)
        except RemoteControlError:
            # The phone was removed.
            session.end()
            return
        except asyncio.CancelledError:
            if not running.is_refused or not session.is_open:
                raise
            # A limit went down while the log stored the result.
            result = Result(Code.NOT_ALLOWED)
        except Exception as error:
            logger.warning("The log of phone commands failed (%s)", type(error).__name__)
            result = Result(Code.FAILED, reason="error")
        if running.is_refused and result.code == Code.OK:
            # The command won, but its chat or folder is hidden now. The phone gets only what a repeat gets.
            ids = {name: value for name, value in result.body.items() if _is_id(name, value)}
            result = Result(Code.OK, ids, repeated=True)
        session.send_result(command.command_id, command.type, result)
        if session.is_open and not running.is_refused:
            for step in then:
                step()

    async def _logged(
        self,
        session: PhoneSession,
        command: Command,
        running: _Running,
        then: list[Callable[[], None]],
        turn: _Lane,
    ) -> Result:
        """Do the work of a command that is in the log, and store the result, also after an error or a cancel.

        Args:
            session: The session.
            command: The command.
            running: The entry of the running command.
            then: Gets what runs after the result.
            turn: Its place between the commands of its group.

        Returns:
            The result.
        """
        phone_id = session.phone.phone_id
        # What the log gets when the task is cancelled in the middle of the work.
        result = Result(Code.FAILED, reason="cancelled")
        try:
            if running.is_too_much:
                # The code says that no work began.
                busy = FixedText("The computer has too much to do.")
                result = Result(Code.NOT_ALLOWED, reason="busy", message=busy)
            else:
                await turn.come()
                result = await self._checked(session, command, running, then, turn)
        except LimitError as error:
            logger.info("The limit %s refused %s of a phone", error.reason, command.type)
            result = self.handlers[command.spec.group].limit_refused(error, command)
        except ChatMissingError:
            result = Result(Code.NOT_FOUND)
        except DomainError as error:
            # The same refusal and the same text as in the desktop window, for example no credit.
            logger.info("A command of a phone was refused: %s (%s)", command.type, error.code)
            reason = str(error.code).rpartition(".")[2]
            result = Result(Code.FAILED, reason=reason, message=str(error.detail))
        except asyncio.CancelledError:
            if not running.is_refused or not session.is_open:
                raise
            result = Result(Code.NOT_ALLOWED)
        except Exception as error:
            logger.warning("A command of a phone failed: %s (%s)", command.type, type(error).__name__)
            result = Result(Code.FAILED, reason="error")
        finally:
            detail = running.context.detail if running.context is not None else None
            store = asyncio.to_thread(
                self._log.finish,
                phone_id,
                command.command_id,
                result,
                detail,
                message_is_fixed=isinstance(result.message, FixedText),
            )
            await asyncio.shield(self._run(store))
        return result

    async def _checked(
        self,
        session: PhoneSession,
        command: Command,
        running: _Running,
        then: list[Callable[[], None]],
        turn: _Lane,
    ) -> Result:
        """Check the limits, and call the handler.

        Args:
            session: The session.
            command: The command.
            running: Gets the context, so that a later change of a limit can stop the command.
            then: Gets what runs after the result.
            turn: Its place between the commands of its group.

        Returns:
            The result.

        Raises:
            LimitError: The command is refused.
        """
        run = self._commands.get(command.type)
        if run is None:
            return Result(Code.NOT_SUPPORTED)
        context = await asyncio.to_thread(self._context, session, command, then, turn)
        running.context = context
        # A change that came during the first check found no context, so it could not cancel this command.
        await asyncio.to_thread(self._check_again, context)
        own = self.handlers["attachments"].is_own_file
        for media_id in command.body.get("media_ids", ()):
            if not await asyncio.to_thread(own, context.phone_id, media_id):
                return failed("unknown_file", FixedText("Your computer does not have this file. Send it again."))
        if inspect.iscoroutinefunction(run):
            return await run(context)
        found = await asyncio.to_thread(run, context)
        assert isinstance(found, Result)
        return found

    def _context(
        self, session: PhoneSession, command: Command, then: list[Callable[[], None]], turn: _Lane
    ) -> CommandContext:
        """Check the limits, and collect what the handler needs. It runs in a worker thread.

        Args:
            session: The session.
            command: The command.
            then: Gets what runs after the result.
            turn: Its place between the commands of its group.

        Returns:
            The context.

        Raises:
            LimitError: The command is refused.
        """
        chat_id, phone = command.chat_id, session.phone
        turn_settings = self._settings_of(chat_id) if chat_id else TurnSettings()
        # Nobody knows the mode of a turn that began before phone control was on, so the limits refuse its chat.
        assert isinstance(self._chats, chats.Handler)
        is_unknown = chat_id and not self._chats.is_starting(chat_id) and self._topics.may_run_elsewhere(chat_id)
        mode = None if is_unknown else self._mode(chat_id, turn_settings.mode)
        folder = self.handlers[command.spec.group].policy_folder(command, self._limits_or_refuse())
        queued = self.handlers[command.spec.group].queued_modes(command)
        limits = policy.check(
            self._engine, self.username, phone.phone_id, command, mode=mode, queued_modes=queued, folder=folder
        )
        if "folder_id" in command.body:
            folder = limits.folder(command.body["folder_id"])
        elif folder is None and chat_id:
            with Session(self._engine) as database:
                row = database.get(AgentConversationModel, chat_id)
                folder = next(iter(chat_folders(row)), None) if row is not None else None
        context = CommandContext(
            command=command,
            phone_id=phone.phone_id,
            device=phone.name,
            username=self.username,
            limits=limits,
            folder=folder,
            turns=self._turns.running(chat_id) if chat_id else (),
            settings=turn_settings,
            commit=lambda mode=None: self._commit(context, mode),
            then=then.append,
            leave_lane=turn.leave,
            session=session,
        )
        return context

    def _mode(self, chat_id: str, waiting: str) -> str:
        """Return the widest mode of the turns that run in a chat.

        Args:
            chat_id: The chat.
            waiting: The mode of a chat that waits, or of the turn that starts now.

        Returns:
            The mode for the limits.
        """
        modes = [turn.settings.mode for turn in self._turns.running(chat_id)] or [ChatMode(waiting)]
        return max(modes, key=list(ChatMode).index).value

    def _recheck(self, context: CommandContext, mode: str | None) -> None:
        """Check the limits of a running command again.

        Args:
            context: The command.
            mode: The mode of the turn that starts now, or ``None``.

        Raises:
            LimitError: They do not allow it any more.
        """
        command = context.command
        folder = self.handlers[command.spec.group].policy_folder(command, self._limits_or_refuse())
        waiting = mode or context.settings.mode.value
        queued = self.handlers[command.spec.group].queued_modes(command)
        policy.check(
            self._engine,
            self.username,
            context.phone_id,
            command,
            mode=self._mode(command.chat_id, waiting),
            queued_modes=queued,
            folder=folder,
        )
        if mode is not None and command.spec.work:
            # A turn that starts now has its own mode, also beside a narrower one.
            policy.check(
                self._engine, self.username, context.phone_id, command, mode=mode, queued_modes=queued, folder=folder
            )

    def _check_again(self, context: CommandContext) -> None:
        """Check the limits under the lock of their changes.

        Args:
            context: The command.

        Raises:
            LimitError: The limits do not allow the command any more.
        """
        with self._gate:
            self._recheck(context, None)

    @contextmanager
    def _commit(self, context: CommandContext, mode: str | None = None) -> Generator[None]:
        """Check the limits again, and hold back their changes until the block ends.

        Args:
            context: The command.
            mode: The mode of the turn that starts now, or ``None``.

        Yields:
            Nothing.

        Raises:
            LimitError: The limits do not allow the command any more.
        """
        with self._gate:
            if not self._is_paired_id(context.phone_id):
                raise LimitError("phone")
            self._recheck(context, mode)
            yield
            # Under the lock, so each later change sees it.
            context.is_committed = True

    @contextmanager
    def _hold_limits(self, phone_id: str, chat_id: str, mode: str) -> Generator[None]:
        """Ask the limits of now for a message that a phone sent before, and hold back their changes.

        Args:
            phone_id: The phone whose message starts.
            chat_id: The chat.
            mode: The mode that the message keeps.

        Yields:
            Nothing.

        Raises:
            LimitError: The limits do not allow the message any more.
        """
        command = Command("chats.send", "", chat_id, "", "", 0, {}, "")
        with self._gate:
            if not self._is_paired_id(phone_id):
                raise LimitError("phone")
            for each in {mode, self._mode(chat_id, mode)}:
                policy.check(self._engine, self.username, phone_id, command, mode=each)
            yield

    async def phones_removed(self, phone_ids: Sequence[str]) -> None:
        """Remove phones that a person removed on the web.

        Args:
            phone_ids: The phones.
        """
        limits = await asyncio.to_thread(policy.read_limits, self._engine, self.username)
        known = {phone.phone_id for phone in limits.phones} & set(phone_ids)
        for phone_id in known:
            await asyncio.to_thread(policy.remove_phone, self._engine, self.username, phone_id)
        if known:
            await asyncio.to_thread(self._read_state)
            # In its own task: it can end the connection that calls this.
            self._run(self._apply())
        self._list_deadline = Deadline(REMOVED_LIST_SECONDS)
        # The phone must see that it missed something, so it connects again.
        for session in tuple(self._cut):
            session.end()

    def paired_ids(self) -> list[str]:
        """Return the ids of all paired phones.

        Raises:
            LimitError: Phone control is off, or nobody can read the limits.
        """
        return [phone.phone_id for phone in self._limits_or_refuse().phones]

    def relay_frame(self, frame: Frame) -> None:
        """Take a frame of the relay.

        Args:
            frame: The frame.
        """
        if isinstance(frame, PhoneText):
            self._receive(frame.phone_id, "relay", frame.text)
        elif isinstance(frame, SessionWanted):
            self._greet(frame.phone_id)
        elif isinstance(frame, PhonePresence):
            self._phone_moved(frame.phone_id, frame.connected)
        elif isinstance(frame, PairingText) and self.pairings.expects(frame.offer_id):
            self._run(self.pairings.receive(frame.offer_id, frame.phone_link_id, frame.text))

    def _phone_moved(self, phone_id: str, is_connected: bool) -> None:
        """Learn that the stream of a phone at the relay opened or closed.

        Args:
            phone_id: The phone.
            is_connected: Whether a stream of it is open.
        """
        phone = self._phones.get(phone_id)
        session = phone.sessions.get("relay") if phone is not None else None
        if session is not None:
            session.lost_at = None if is_connected else session.lost_at or time.monotonic()
        elif not is_connected and phone is not None:
            # The next stream gets a new hello.
            phone.handshakes.pop("relay", None)
        elif is_connected and (phone is None or "relay" not in phone.handshakes):
            # This app started while the phone continued its stream, so nobody asked for a session.
            self._open_link(phone_id, RelayLink(self.relay, phone_id))

    def relay_changed(self) -> None:
        """Offer an open pairing again after a new connection."""
        if self.relay.state == "online":
            self.pairings.reopen()

    def relay_overflow(self, phone_id: str) -> None:
        """End the relay session of a phone that lost texts.

        Args:
            phone_id: The phone.
        """
        phone = self._phones.get(phone_id)
        session = phone.sessions.get("relay") if phone is not None else None
        if session is not None:
            # Not inside the send that found it.
            asyncio.get_running_loop().call_soon(session.end)

    def on_loop(self, call: Callable[..., Any], *arguments: Any) -> Any:
        """Run a function on the event loop of the bridge, from the thread of a route.

        Args:
            call: The function.
            *arguments: Its arguments.

        Returns:
            Its result.

        Raises:
            LimitError: The bridge does not run.
        """
        if self._loop is None:
            raise LimitError("off")

        async def run() -> Any:
            """Call the function."""
            return call(*arguments)

        return asyncio.run_coroutine_threadsafe(run(), self._loop).result(_APPLY_SECONDS)

    def start_pairing(self) -> dict[str, Any] | None:
        """Make a code for a new phone.

        Returns:
            The code, or ``None`` when the computer is not signed in.

        Raises:
            LimitError: Phone control is off.
        """
        self._read_state()

        def start() -> dict[str, Any] | None:
            """Make the code, unless another thread read "off" before this step."""
            with self._gate:
                if self._limits is None or not self._limits.enabled:
                    raise LimitError("off")
                if not self._account:
                    return None
                return self.pairings.start(self.username, public_key_bytes(self._key), self._account)

        return self.on_loop(start)

    def change_confirmed(self, change: Change) -> None:
        """Apply a change that the person allowed. Call it after ``policy.confirm`` returned.

        Args:
            change: The change that is stored now.
        """
        try:
            self.limits_changed()
        finally:
            # Also after an error: the phone is stored, so the server and the phone must learn it.
            if change.action == "allow_phone" and self._loop is not None:
                phone_id = dict(change.fields)["phone_id"]
                asyncio.run_coroutine_threadsafe(self.pairings.confirmed(phone_id), self._loop)

    def _after_pairing(self) -> None:
        """See the phones again after a pairing."""

        async def refresh() -> None:
            """Read the database in a worker thread."""
            await asyncio.to_thread(self._read_state)
            await self._apply()

        self._run(refresh())

    def is_allowed(self) -> bool:
        """Tell if a direct connection may exist now. It answers from memory.

        Returns:
            True only while phone control and the group ``route`` are on, a phone is paired and the computer is signed
            in. Without a fresh list of removed phones the connection stays, because the phone must get the answer
            ``server_needed``.
        """
        limits = self._limits
        if self._loop is None or limits is None or not limits.enabled or "route" not in limits.groups:
            return False
        return bool(limits.phones) and bool(self._account)

    def _has_fresh_list(self) -> bool:
        """Tell whether the last list of removed phones is younger than 24 hours."""
        return self._list_deadline is not None and not self._list_deadline.passed()

    def _is_held(self, session: PhoneSession) -> bool:
        """Tell whether a session gets no events and no limits now.

        Args:
            session: The session.

        Returns:
            True on the direct route without a fresh list: a phone that a person removed on the web must not read on.
        """
        return session.link.route == "direct" and not self._has_fresh_list()

    def _is_cut(self, session: PhoneSession) -> bool:
        """Tell whether a session is held, and remember that it missed something.

        Args:
            session: The session.

        Returns:
            As :meth:`_is_held`.
        """
        if self._is_held(session):
            self._cut.add(session)
            return True
        return False

    def paired_phones(self) -> list[PairedPhone]:
        """Return the phones that are paired now. It answers from memory, and is empty while phone control is off."""
        limits = self._limits
        if limits is None or not limits.enabled:
            return []
        return [
            PairedPhone(
                phone_id=phone.phone_id,
                name=phone.name,
                account=self._account,
                device_key=phone.device_public_key,
                command_key=phone.command_public_key,
            )
            for phone in limits.phones
        ]

    def computer_id(self) -> str:
        """Return the id of this computer."""
        return computer_id_for(public_key_bytes(self._key))

    def load_tls_key(self) -> bytes | None:
        """Read the private TLS key from the vault."""
        return computer_key.load_tls_key(self._engine, self.username)

    def store_tls_key(self, key: bytes) -> None:
        """Save a new private TLS key in the vault.

        Args:
            key: The key (PKCS 8, DER).
        """
        computer_key.store_tls_key(self._engine, self.username, key)

    async def serve(self, connection: DirectConnection) -> None:
        """Talk to a phone that proved its key to the direct listener. It runs in the event loop of the listener.

        Args:
            connection: The connection.
        """
        loop, phone_id = self._loop, connection.phone.phone_id
        if loop is None:
            return
        link = DirectLink(connection)

        async def on_loop(call: Callable[..., None], *arguments: Any) -> None:
            """Run a step on the event loop of the bridge, one after the other.

            Args:
                call: The step.
                *arguments: Its arguments.
            """
            call(*arguments)

        async def step(call: Callable[..., None], *arguments: Any) -> None:
            """Wait for a step without blocking the listener.

            Args:
                call: The step.
                *arguments: Its arguments.
            """
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(on_loop(call, *arguments), loop))

        try:
            await step(self._open_link, phone_id, link)
            while (text := await connection.receive()) is not None:
                await step(self._receive, phone_id, "direct", text)
        finally:
            loop.call_soon_threadsafe(self._link_lost, phone_id, link)

    def _link_lost(self, phone_id: str, link: PhoneLink) -> None:
        """End the session of a direct connection that is over.

        Args:
            phone_id: The phone.
            link: The connection.
        """
        phone = self._phones.get(phone_id)
        if phone is None:
            return
        handshake = phone.handshakes.get(link.route)
        if handshake is not None and handshake[1] is link:
            del phone.handshakes[link.route]
        session = phone.sessions.get(link.route)
        if session is not None and session.link is link:
            session.end()


def _folder_name(folder: policy.Folder) -> str:
    """Return the name of an approved folder. A phone never gets the path.

    Args:
        folder: The folder.

    Returns:
        The last part of its path.
    """
    name = folder.path.replace("\\", "/").rstrip("/").rpartition("/")[2]
    return name.encode("utf-8", "replace").decode()[:256]


def _now_ms() -> int:
    """Return the time of this computer in milliseconds."""
    return int(time.time() * 1000)


def _kind(text: str) -> str | None:
    """Read the kind of a short text.

    Args:
        text: The text. It can be anything.

    Returns:
        The kind, or ``None``.
    """
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    kind = value.get("kind") if isinstance(value, dict) else None
    return kind if isinstance(kind, str) else None
