"""Show the chats of this computer to a paired phone, and let it send, answer and stop (SKY-1706).

Each command calls the same functions as the desktop window. An answer to an approval goes through ``resolve`` of the
approval registry and never through ``resolve_or_persist``: that one stores an answer that nobody waits for.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Coroutine, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from functools import partial
from typing import Any

from ....api.errors import DomainError
from ....api.local_model_menu import menu_sees_images, row_sees_images
from ....api.model_catalog import catalog_snapshot
from ....api.routers.chat_media import load_owned_media
from ....billing import ProviderKeyVault
from ....remote_control.pairing import RemoteControlError
from ....remote_control.protocol import Code, Command, Result
from ....service_gateway.agents.attachment_sandbox import local_workspace
from ....service_gateway.agents.generalist import approval_key, get_approval_registry, get_user_input_registry
from ....service_gateway.agents.steering import SteerInputError, SteerLimitError, get_steer_store
from ... import cli_accounts, hosted_link
from ...chat_providers.base import ChatMode
from ...chat_providers.elicitation import ACTION
from ...chat_providers.registry import is_host_cli_model
from ..approve import NOT_WAITING, approve
from ..feed import Feed
from ..policy import LimitError
from ..queue import MAX_QUEUED, MOST_KEPT, ChatQueues, Queue, QueuedMessage
from ..topics import Topics
from ..turns import LiveTurn, RemoteTurn, TurnSettings
from .base import CommandContext, FixedText, GroupHandler, Run, Services, failed

logger = logging.getLogger(__name__)

# How long a stop waits before it says "stopping". A CLI gets 3 seconds for an end of its own, then the kill.
STOP_SECONDS = 8.0
# How long an ended turn can hold a text. A CLI turn gets 3 seconds to give it back.
CLAIM_SECONDS = 4.0
_BUSY = failed("turn_running", FixedText("The agent works on another message now."))
_OTHER_TURN = failed("other_turn", FixedText("Another turn runs now."))
_ALREADY_STARTED = failed("already_started", FixedText("This message does not wait any more."))
_OTHER_PHONE = failed("other_phone", FixedText("Another phone sent the files of this message. Take it back there."))
_NO_IMAGES = failed(
    "no_images", FixedText("The model of this chat cannot see images. Remove them, or change the model.")
)
# In front of the plain id when a saved OpenRouter key runs the model.
_KEYED = "openrouter::"
_QUEUE_FULL = failed("queue_full", FixedText("Too many messages wait in this chat."))


class Handler(GroupHandler):
    """The handler of the group ``chats``."""

    group = "chats"
    urgent = frozenset({"chats.stop", "chats.deny", "chats.take_back"})

    def __init__(self, services: Services) -> None:
        """Start with no text that waits.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        # The bridge sets it before the first command.
        self.topics: Topics
        self.queues = ChatQueues(services.engine, services.user.username, self._queue_changed)
        # The chats where a turn starts now or a compaction runs. A new text then waits.
        # Work can overlap, for example a turn that ends while the next one starts, so each chat has a count.
        self._busy: Counter[str] = Counter()
        # The queued messages that go to a turn now, so that nobody edits one, takes it back or sends it two times.
        self._starting: set[str] = set()
        # The queued messages that a running turn took, while they are still in the queue. They cannot start again.
        self._taken: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    def commands(self) -> Mapping[str, Run]:
        """Return the commands of the chats.

        Returns:
            The function of each command.
        """
        return {
            "chats.list": self._list,
            "chats.follow_list": self._follow_list,
            "chats.open": self._open,
            "chats.follow": self._follow,
            "chats.send": self._send,
            "chats.queue": self._queue,
            "chats.edit_queued": self._edit_queued,
            "chats.send_queued": self._send_queued,
            "chats.resume_queue": self._resume_queue,
            "chats.steer": self._steer,
            "chats.take_back": self._take_back,
            "chats.stop": self._stop,
            "chats.approve": self._approve,
            "chats.deny": self._deny,
            "chats.answer": self._answer,
            "chats.compact": self._compact,
            "limits.read": self._limits,
        }

    async def _list(self, context: CommandContext) -> Result:
        """Return one page of the chats.

        Args:
            context: The command.

        Returns:
            The result.
        """
        return Result(Code.OK, await self.topics.chat_list(context.limits, context.body.get("cursor")))

    async def _follow_list(self, context: CommandContext) -> Result:
        """Send each change of the list from now on.

        Args:
            context: The command.

        Returns:
            The result, with a new list when the event id is gone.
        """
        position = self._place(context, self.topics.list_feed, context.body["after"])
        body: dict[str, Any] = {}
        if position is None:
            body = {"snapshot": await self.topics.chat_list(context.limits)}
            position = self.topics.list_feed.find(body["snapshot"]["last_event_id"])
        context.then(partial(context.session.follow_list, position))
        # What changed since the phone read the list can have no event yet.
        self.topics.refresh_list()
        return Result(Code.OK, body)

    @staticmethod
    def _place(context: CommandContext, feed: Feed, event_id: str) -> int | None:
        """Find the place from which a phone can continue.

        Args:
            context: The command.
            feed: The feed.
            event_id: The last event that the phone has.

        Returns:
            Its number, or ``None`` when the phone needs a snapshot: the event is gone, or too many came after it.
        """
        position = feed.find(event_id)
        return position if position is not None and context.session.can_continue(feed, position) else None

    async def _open(self, context: CommandContext) -> Result:
        """Return the snapshot of a chat.

        Args:
            context: The command.

        Returns:
            The result.
        """
        return Result(Code.OK, (await self.topics.snapshot(context.command.chat_id))[0])

    async def _follow(self, context: CommandContext) -> Result:
        """Send each event of a chat from now on. It ends the chat that this session followed before.

        Args:
            context: The command.

        Returns:
            The result, with a new snapshot when the log or the event id is gone.
        """
        chat_id = context.command.chat_id
        feed = self.topics.chat_feed(chat_id)
        after = context.body.get("after", feed.event_id(0))
        position = self._place(context, feed, after) if context.body["log_id"] == feed.log_id else None
        body: dict[str, Any] = {}
        if position is None:
            body["snapshot"], position = await self.topics.snapshot(chat_id)
        context.then(partial(context.session.follow_chat, chat_id, position))
        return Result(Code.OK, body)

    async def _limits(self, context: CommandContext) -> Result:
        """Return the limits.

        Args:
            context: The command.

        Returns:
            The result.
        """
        return Result(Code.OK, context.session.shown_limits(context.limits))

    async def _send(self, context: CommandContext) -> Result:
        """Start a turn with a text. A queue that is held stays held.

        Args:
            context: The command.

        Returns:
            The result with the turn.
        """
        chat_id = context.command.chat_id
        if self.works(chat_id):
            return _BUSY
        try:
            # From here on, because another phone can send while this one waits.
            with self._working(chat_id):
                message = await self._message(context)
                if await self._has_unseen_image(message):
                    return _NO_IMAGES
                # The start can wait for a desk turn, and that turn can need an answer of this phone. The chat
                # counts as busy, so the texts keep their order.
                context.leave_lane()
                turn = await self._start(chat_id, message, partial(context.commit, message.settings.mode.value))
        finally:
            # A queue that a phone let go on in the meantime found the chat busy.
            self._start_next(chat_id)
        return Result(Code.OK, {"turn_id": turn.id})

    async def start_text(self, context: CommandContext, text: str, settings: TurnSettings) -> LiveTurn | None:
        """Start a turn with a text that another group wrote, such as the answer to a plan.

        Args:
            context: The command.
            text: The message.
            settings: What the turn runs with.

        Returns:
            The turn, or ``None`` when the chat works already.
        """
        chat_id = context.command.chat_id
        if self.works(chat_id):
            return None
        try:
            with self._working(chat_id):
                message = QueuedMessage(
                    phone_id=context.phone_id,
                    device=context.device,
                    text=text,
                    settings=await asyncio.to_thread(self._with_account, settings, chat_id),
                )
                # As in `_send`: the desk turn that this start waits for can need an answer of this phone.
                context.leave_lane()
                return await self._start(chat_id, message, partial(context.commit, message.settings.mode.value))
        finally:
            self._start_next(chat_id)

    async def _queue(self, context: CommandContext) -> Result:
        """Put a text at the end of the queue, or start it when nothing is before it.

        Args:
            context: The command.

        Returns:
            The result with the queued message or the turn.
        """
        chat_id = context.command.chat_id
        if not self.works(chat_id) and not self.queues.get(chat_id).messages:
            return await self._send(context)
        message = await self._message(context)
        if await self._has_unseen_image(message):
            return _NO_IMAGES

        def add(queue: Queue) -> Queue:
            """Append the message."""
            if len(queue.messages) >= MAX_QUEUED:
                raise _QueueFullError
            return replace(queue, messages=(*queue.messages, message))

        try:
            await self.queues.change(chat_id, add, context.commit)
        except _QueueFullError:
            return _QUEUE_FULL
        # The turn can have ended in the meantime.
        self._start_next(chat_id)
        return Result(Code.OK, {"queued_message_id": message.id})

    async def _message(self, context: CommandContext) -> QueuedMessage:
        """Read a new message with the settings that the chat has now.

        Args:
            context: ``chats.send``, ``chats.queue`` or ``chats.steer``.

        Returns:
            The message.
        """
        body = context.body
        settings = await asyncio.to_thread(self._with_account, context.settings, context.command.chat_id)
        return QueuedMessage(
            phone_id=context.phone_id,
            device=context.device,
            text=body["text"],
            settings=settings,
            media=await self._files(context),
            language=body.get("language"),
            time_zone=body.get("time_zone"),
        )

    @staticmethod
    def _with_account(settings: TurnSettings, chat_id: str) -> TurnSettings:
        """Add the account of the CLI that the chat uses now, so that a later change does not move the message.

        Args:
            settings: The settings of the chat.
            chat_id: The chat.

        Returns:
            The settings. A model that no CLI runs has no account.
        """
        if settings.account is not None or not settings.model or not is_host_cli_model(settings.model):
            return settings
        try:
            account = cli_accounts.recorded(settings.model.partition("/")[0], local_workspace(chat_id))
        except cli_accounts.AccountError:
            # The turn itself says what is wrong with the file.
            return settings
        return replace(settings, account=account)

    async def _files(self, context: CommandContext) -> tuple[tuple[str, str], ...]:
        """Read the names of the files that a command names. The bridge checked that this phone sent them.

        Args:
            context: The command.

        Returns:
            The id and the name of each one.
        """
        ids = list(context.body.get("media_ids", ()))
        if not ids:
            return ()
        services = self.services
        rows = await asyncio.to_thread(load_owned_media, services.engine, services.user.username, ids, sweep=False)
        return tuple((row.id, row.filename) for row in rows)

    async def _has_unseen_image(self, message: QueuedMessage) -> bool:
        """Tell whether a message has an image that its model is known not to see.

        The turn would run with only the name of the image, and the phone would empty its draft.

        Args:
            message: The message.

        Returns:
            ``False`` also for a model that neither the last menu nor the catalog has.
        """
        if not message.media:
            return False
        # The turn asks the same menu and catalog. They are in memory, so a send never waits for the network.
        pick = message.settings.model or ""
        name = pick.removeprefix(_KEYED)
        sees = menu_sees_images(name)
        if sees is None and (catalog := catalog_snapshot()):
            sees = next((row_sees_images(row) for row in catalog.models if row.value == name), None)
        if sees is not False or await asyncio.to_thread(self._own_endpoint_runs, pick):
            return False
        services, ids = self.services, [media_id for media_id, _ in message.media]
        rows = await asyncio.to_thread(load_owned_media, services.engine, services.user.username, ids, sweep=False)
        return any(row.kind == "image" for row in rows)

    def _own_endpoint_runs(self, pick: str) -> bool:
        """Tell whether a saved OpenRouter key with an own endpoint runs a pick.

        Such an endpoint can use a known name for another model, and the key can be new since the last menu.

        Args:
            pick: The chosen model.

        Returns:
            Whether it runs there now.
        """
        engine, username = self.services.engine, self.services.user.username
        if not pick.startswith(_KEYED) and hosted_link.link_status(engine, username) is not None:
            return False
        keys = ProviderKeyVault(engine=engine).run_keys(username, verified_only=True)
        return any(key.provider == "openrouter" and key.api_base for key in keys)

    async def _edit_queued(self, context: CommandContext) -> Result:
        """Replace the text of a message that waits. It then belongs to this phone.

        Args:
            context: The command.

        Returns:
            The result.
        """
        chat_id, body = context.command.chat_id, context.body
        files = await self._files(context) if "media_ids" in body else None

        def edit(queue: Queue) -> Queue:
            """Write the new form."""
            message = self._waiting(queue, body["queued_message_id"])
            new = replace(message, phone_id=context.phone_id, device=context.device, text=body["text"], problem="")
            if files is None:
                # The files that stay are still from the phone that sent them.
                return queue.with_message(replace(new, files_from=message.file_owner))
            return queue.with_message(replace(new, media=files, files_from=""))

        try:
            await self.queues.change(chat_id, edit, context.commit)
        except _StartedError:
            return _ALREADY_STARTED
        return Result(Code.OK)

    async def _take_back(self, context: CommandContext) -> Result:
        """Take a message out of the queue.

        Args:
            context: The command.

        Returns:
            The result with the text and the files. A refusal when the files are from another phone, because this one
            could not send them.
        """
        chat_id, message_id = context.command.chat_id, context.body["queued_message_id"]
        taken: list[QueuedMessage] = []
        files: list[str] = []

        def take(queue: Queue) -> Queue:
            """Leave the message out."""
            message = self._waiting(queue, message_id)
            if message.file_owner == context.phone_id:
                files.extend(file for file, _name in message.media)
            elif message.media and self.services.turns.is_known_phone(message.file_owner):
                raise _OtherPhoneError
            taken.append(message)
            return queue.without(message_id)

        try:
            await self.queues.change(chat_id, take, context.commit, files)
        except _StartedError:
            return _ALREADY_STARTED
        except _OtherPhoneError:
            return _OTHER_PHONE
        [message] = taken
        return Result(Code.OK, {"text": message.text, **({"media_ids": files} if files else {})})

    async def _send_queued(self, context: CommandContext) -> Result:
        """Start one message of the queue now, or put it into the running turn that the command names.

        Args:
            context: The command.

        Returns:
            The result with the turn.
        """
        chat_id, message_id = context.command.chat_id, context.body["queued_message_id"]
        try:
            message = await self._claim(chat_id, message_id)
        except _StartedError:
            return _ALREADY_STARTED
        if self.works(chat_id):
            turn = context.turn
            try:
                if turn is None:
                    return _OTHER_TURN
                refused = await self._put_into(turn, context, message)
                if refused is not None:
                    return refused
                # A text that the turn gave back in the meantime is in the queue again, and it stays there.
                await self.queues.change(
                    chat_id, lambda queue: queue.without(message_id) if message_id in self._taken else queue
                )
                self._taken.discard(message_id)
            finally:
                self._starting.discard(message_id)
                # The turn can have ended in the meantime.
                self._start_next(chat_id)
            return Result(Code.OK, {"turn_id": turn.id})
        # As in _send. No await is between this line and the moment when the chat counts as busy.
        context.leave_lane()
        turn = await self._start_queued(chat_id, message, partial(context.commit, message.settings.mode.value))
        return Result(Code.OK, {"turn_id": turn.id})

    async def _resume_queue(self, context: CommandContext) -> Result:
        """Let the held queue go on.

        Args:
            context: The command.

        Returns:
            The result.
        """
        chat_id = context.command.chat_id
        await self.queues.change(chat_id, lambda queue: replace(queue, held=False), context.commit)
        self._start_next(chat_id)
        return Result(Code.OK)

    def queued_modes(self, command: Command) -> list[str] | None:
        """Return the modes that the limits must allow for a command about the queue. It runs in a worker thread.

        Args:
            command: The command.

        Returns:
            The mode of the one message, or of all that wait; ``None`` for another command.
        """
        messages = self.queues.get(command.chat_id).messages
        if command.type == "chats.resume_queue":
            return [message.settings.mode.value for message in messages]
        if command.type not in ("chats.edit_queued", "chats.send_queued"):
            return None
        found = [message.settings.mode.value for message in messages if message.id == command.body["queued_message_id"]]
        # A message that is gone has no mode, and the command then only says so.
        return found or [ChatMode.SUPERVISED.value]

    def _waiting(self, queue: Queue, message_id: str) -> QueuedMessage:
        """Find a message that waits and does not start now.

        Args:
            queue: Its queue.
            message_id: The message.

        Returns:
            The message.

        Raises:
            _StartedError: It started, or a phone took it back.
        """
        message = queue.find(message_id)
        if message is None or message_id in self._starting | self._taken:
            raise _StartedError
        return message

    async def _claim(self, chat_id: str, message_id: str) -> QueuedMessage:
        """Mark a message that starts now. A take-back or an edit that is not stored yet ends first.

        Args:
            chat_id: The chat.
            message_id: The message.

        Returns:
            The message as it is now. The caller removes the mark.

        Raises:
            _StartedError: It started, or a phone took it back.
        """
        found: list[QueuedMessage] = []

        def claim(queue: Queue) -> Queue:
            """Mark it while no other change runs. The queue stays as it is."""
            found.append(self._waiting(queue, message_id))
            self._starting.add(message_id)
            return queue

        await self.queues.change(chat_id, claim)
        return found[0]

    def _queue_changed(self, chat_id: str) -> None:
        """Show a changed queue.

        Args:
            chat_id: The chat.
        """
        self.topics.queue_changed(chat_id)

    def is_starting(self, chat_id: str) -> bool:
        """Tell whether a text of a phone starts a turn in a chat now. It answers in any thread.

        Args:
            chat_id: The chat.

        Returns:
            True until the turn is in the list of the running ones.
        """
        return chat_id in self._busy

    @contextmanager
    def _working(self, chat_id: str) -> Generator[None]:
        """Let new texts of a chat wait.

        Args:
            chat_id: The chat.

        Yields:
            Nothing.
        """
        self._busy[chat_id] += 1
        try:
            yield
        finally:
            self._release(chat_id)

    def _release(self, chat_id: str) -> None:
        """End one piece of work in a chat.

        Args:
            chat_id: The chat.
        """
        self._busy[chat_id] -= 1
        if not self._busy[chat_id]:
            del self._busy[chat_id]

    def works(self, chat_id: str) -> bool:
        """Tell whether a new text must wait.

        Args:
            chat_id: The chat.

        Returns:
            True while a turn starts or runs, and during a compaction.
        """
        return chat_id in self._busy or bool(self.services.turns.running(chat_id))

    async def _start(
        self, chat_id: str, message: QueuedMessage, commit: Callable[[], AbstractContextManager[None]]
    ) -> LiveTurn:
        """Start a turn with a message and its own settings.

        Args:
            chat_id: The chat.
            message: The message.
            commit: The block that asks the limits when the message is stored.

        Returns:
            The turn.
        """
        with self._working(chat_id):
            return await self.services.agent().start(
                RemoteTurn(
                    phone_id=message.phone_id,
                    device=message.device,
                    username=self.services.user.username,
                    conversation_id=chat_id,
                    text=message.text,
                    settings=message.settings,
                    commit=commit,
                    media_ids=tuple(file for file, _name in message.media),
                    language=message.language,
                    time_zone=message.time_zone,
                )
            )

    async def _start_queued(
        self, chat_id: str, message: QueuedMessage, commit: Callable[[], AbstractContextManager[None]]
    ) -> LiveTurn:
        """Start a message of the queue. A refused one stays with its problem, and the queue waits for the person.

        Args:
            chat_id: The chat.
            message: The message.
            commit: The block that asks the limits when the message is stored.

        Returns:
            The turn.

        Raises:
            Exception: The message did not start.
        """
        # The message leaves the queue only after the chat has it. So a stop of the app never loses it.
        self._starting.add(message.id)
        try:
            try:
                turn = await self._start(chat_id, message, commit)
            except Exception as error:
                problem = _problem(error)
                logger.info("A queued message of a phone did not start (%s)", problem)
                try:
                    await self.queues.change(chat_id, partial(_with_problem, message_id=message.id, problem=problem))
                except Exception as store_error:
                    logger.warning("The queue of a chat did not keep a problem (%s)", type(store_error).__name__)
                    await self.queues.hold(chat_id)
                raise
        except BaseException:
            self._starting.discard(message.id)
            raise
        # If this fails, the message stays marked, so it does not run a second time.
        await self.queues.change(chat_id, lambda queue: queue.without(message.id))
        self._starting.discard(message.id)
        # A fast turn can be over before its message left the queue.
        self._start_next(chat_id)
        return turn

    def _start_next(self, chat_id: str) -> None:
        """Start a turn with the next message, when nothing runs and the queue is not held.

        Args:
            chat_id: The chat.
        """
        queue = self.queues.get(chat_id)
        if not queue.messages or queue.held or self.works(chat_id):
            return
        if any(message.id in self._starting | self._taken for message in queue.messages):
            return
        message_id = queue.messages[0].id
        self._busy[chat_id] += 1

        async def run() -> None:
            """Start the turn. After a failure nothing starts by itself."""
            try:
                message = await self._claim(chat_id, message_id)
                commit = partial(self.services.hold_limits, message.phone_id, chat_id, message.settings.mode.value)
                await self._start_queued(chat_id, message, commit)
            except _StartedError:
                # A phone took it back or sent it. The next message can start.
                pass
            except Exception as error:
                logger.info("The queue of a chat waits (%s)", type(error).__name__)
                return
            finally:
                self._release(chat_id)
            # A fast turn that ended before this found the chat busy.
            self._start_next(chat_id)

        self._run(run())

    def turn_ended(self, turn: LiveTurn, is_late: bool = False) -> None:
        """Take back the texts that the turn did not read, then start the next message or hold the queue.

        Args:
            turn: The ended turn.
            is_late: Whether the turn ended some time ago. Then nothing starts without the person.
        """
        self._busy[turn.chat_id] += 1
        # A person who stopped wants to look first, and after an error the next message can meet the same error.
        is_held = turn.end.cause in ("stopped", "app_closed") or self.services.turns.outcome(turn.chat_id) == "failed"
        self._run(self._go_on(turn, is_held or is_late))

    async def _go_on(self, turn: LiveTurn, is_held: bool) -> None:
        """Put the unread texts of an ended turn before the queue, and go on.

        Args:
            turn: The ended turn.
            is_held: Whether the queue must wait for the person.
        """
        chat_id = turn.chat_id
        is_unsure = True
        try:
            async with turn.unread_lock:
                unread, is_unsure = await self._unread(turn)
                back = {message.id for message in unread.values()}
                # The agent has these. Their rows stayed, because the queue could not be stored.
                rows = {message.id for message in self.queues.get(chat_id).messages}
                read = (rows & self._taken) - {message.id for message in turn.steer_ids.values()}

                def merge(queue: Queue) -> Queue:
                    """Write the new queue."""
                    waiting = tuple(message for message in queue.messages if message.id not in back | read)
                    # An earlier end of this turn can have texts at the front, and they came first.
                    first = max((at for at, message in enumerate(waiting, 1) if message.id in turn.requeued), default=0)
                    messages = (*waiting[:first], *unread.values(), *waiting[first:])
                    # A person can remove the phone while the turn ends.
                    return self._of_known_phones(Queue(queue.held or is_held or is_unsure, messages))

                await self.queues.change(chat_id, merge)
                self._taken -= back | read
                turn.requeued |= back
                await self._forget_unread(turn, unread)
                # A phone can also go while the store works. The removal does not see a new queue before that.
                await self.queues.change(chat_id, self._of_known_phones)
        except Exception as error:
            logger.warning("The queue of a chat did not change after a turn (%s)", type(error).__name__)
            if is_held or is_unsure:
                await self.queues.hold(chat_id)
        finally:
            if turn.steer_ids:
                self.services.turns.keep_left(turn)
            self._release(chat_id)
            self._start_next(chat_id)

    async def _unread(self, turn: LiveTurn) -> tuple[dict[str, QueuedMessage], bool]:
        """Find the texts that an ended turn did not read.

        The turn can hold a text at its end, and give it back a little later. After a short wait nobody can tell
        whether the agent got such a text.

        Args:
            turn: The ended turn.

        Returns:
            The texts in their order, by id, and whether the agent can have read one of them.
        """
        if turn.steer_key is None:
            return {}, False
        unread = await self._withdraw(turn, list(turn.steer_ids))
        until = time.monotonic() + CLAIM_SECONDS
        is_unsure = False
        try:
            while held := [message_id for message_id in turn.steer_ids if message_id not in unread]:
                is_late = time.monotonic() >= until
                if is_late:
                    texts = [(message_id, turn.steer_ids[message_id].text) for message_id in held]
                    await asyncio.to_thread(get_steer_store().return_unread, turn.username, turn.steer_key, texts)
                else:
                    await asyncio.sleep(0.1)
                found = await self._withdraw(turn, held)
                unread |= found
                if is_late:
                    is_unsure = bool(found)
                    # Nobody has the other ones any more.
                    await self._forget_unread(turn, [message_id for message_id in held if message_id not in found])
                    break
        except Exception as error:
            # The rest stays with the turn until phone control starts again.
            logger.warning("Some texts of an ended turn were not found (%s)", type(error).__name__)
        # A text can also come during the wait. The ids of the turn have the order in which the texts came.
        return {message_id: unread[message_id] for message_id in turn.steer_ids if message_id in unread}, is_unsure

    def _run(self, work: Coroutine[Any, Any, None]) -> None:
        """Run work of this handler in its own task.

        Args:
            work: The coroutine.
        """
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _steer(self, context: CommandContext) -> Result:
        """Put a text into the running turn.

        Args:
            context: The command.

        Returns:
            The result.
        """
        turn = context.turn
        if turn is None:
            return _OTHER_TURN if self.works(context.command.chat_id) else NOT_WAITING
        return await self._put_into(turn, context, await self._message(context)) or Result(Code.OK)

    async def _put_into(self, turn: LiveTurn, context: CommandContext, message: QueuedMessage) -> Result | None:
        """Give a message to a running turn.

        Args:
            turn: The turn that the command names.
            context: The command.
            message: The message.

        Returns:
            Why the turn does not take it, or ``None``.
        """
        if message.media:
            return failed("no_files", FixedText("A running turn takes no files. Send them after it."))
        if turn.steer_key is None:
            return failed("no_steer", FixedText("This turn takes no messages."))
        if len(self.queues.get(turn.chat_id).messages) + len(turn.steer_ids) >= MOST_KEPT:
            # A text that the turn does not read goes to the queue, and a phone takes no longer one.
            return _QUEUE_FULL
        text, steer_key = message.text, turn.steer_key

        def post() -> str:
            """Store the text for the turn.

            Returns:
                The id of the text.
            """
            with context.commit():
                # Before the post, because the turn can read the text at once.
                turn.add_steer(text, message.device)
                try:
                    return get_steer_store().post(turn.username, steer_key, text)
                except BaseException:
                    turn.drop_steer(text, message.device)
                    raise

        try:
            message_id = await asyncio.to_thread(post)
        except SteerLimitError:
            return _QUEUE_FULL
        except SteerInputError:
            return failed("too_long", FixedText("The message is too long for a running turn."))
        turn.steer_ids[message_id] = message
        if message.id in self._starting:
            self._taken.add(message.id)
        await self.services.turns.save_open(turn)
        if not self.services.is_allowed(message.phone_id, self.group):
            # The phone was removed before the id was here, so :meth:`drop_unpaired` did not find the text.
            await self.drop_unpaired()
        if turn.ended:
            # The turn ended before it could see the id, so nobody else takes the text back.
            self.turn_ended(turn)
        return None

    async def _compact(self, context: CommandContext) -> Result:
        """Compact a chat that waits.

        Args:
            context: The command.

        Returns:
            The result after the compaction.
        """
        chat_id = context.command.chat_id
        if self.works(chat_id):
            return failed("busy", FixedText("The chat works now. Try again after its turn."))
        if is_host_cli_model(context.settings.model):
            return failed("not_for_cli", FixedText("This CLI compacts its own chat."))
        try:
            with self._working(chat_id):
                # It can take two minutes. The chat is busy now, so no later command can start a turn in it.
                context.leave_lane()
                code = await self.services.agent().compact(context.username, chat_id, context.settings)
        finally:
            self.topics.refresh_chat(chat_id)
            self._start_next(chat_id)
        return failed(code) if code else Result(Code.OK)

    async def _stop(self, context: CommandContext) -> Result:
        """Stop the running turn.

        Args:
            context: The command.

        Returns:
            The result.
        """
        turn = context.turn
        if turn is None:
            # Without a turn that lives, the wish of the person is true already.
            return _OTHER_TURN if context.turns else Result(Code.OK, {"state": "stopped"})
        turn.stop()
        try:
            await asyncio.wait_for(turn.over.wait(), STOP_SECONDS)
        except TimeoutError:
            # The turn is in the list of the running ones until its last process ended.
            return Result(Code.OK, {"state": "stopping"})
        return Result(Code.OK, {"state": "stopped"})

    def _approve(self, context: CommandContext) -> Result:
        """Approve exactly the request that the person read, one time.

        Args:
            context: The command.

        Returns:
            The result.
        """
        return approve(context)

    def _deny(self, context: CommandContext) -> Result:
        """Decline a request, also one that is too large for the phone.

        Args:
            context: The command.

        Returns:
            The result.
        """
        turn = context.turn
        if turn is None:
            return NOT_WAITING
        call_id = context.command.call_id

        def check() -> None:
            """Refuse a call of another turn, under the lock of the registry."""
            if call_id not in turn.approvals:
                raise RemoteControlError(Code.NOT_WAITING)
            turn.answered[call_id] = context.device

        try:
            with context.commit():
                taken = get_approval_registry().resolve(approval_key(call_id, turn.username), False, check)
        except RemoteControlError:
            taken = False
        if context.body.get("stop_turn"):
            turn.stop()
        return Result(Code.OK) if taken else NOT_WAITING

    def _answer(self, context: CommandContext) -> Result:
        """Answer the questions of a host CLI.

        Args:
            context: The command.

        Returns:
            The result.
        """
        turn = context.turn
        call_id = context.command.call_id
        questions = turn.questions.get(call_id) if turn is not None else None
        if turn is None or questions is None:
            return NOT_WAITING
        answers = {answer["question_id"]: answer["values"] for answer in context.body["answers"]}
        if context.body["skipped"]:
            if not any(question["skippable"] for question in questions["questions"]):
                return failed("not_skippable")
            answers = {ACTION: ["decline"]}
        elif (problem := _wrong_answer(questions["questions"], answers)) is not None:
            # The question still waits, so the person can answer again.
            return Result(Code.REQUEST_CHANGED, reason=problem)

        def check() -> None:
            """Take the answer only for the question of this turn, under the lock of the registry."""
            if turn.questions.pop(call_id, None) is None:
                raise RemoteControlError(Code.NOT_WAITING)
            turn.answered[call_id] = context.device

        try:
            with context.commit():
                outcome = get_user_input_registry().resolve(call_id, turn.username, answers, check)
        except RemoteControlError:
            return NOT_WAITING
        return Result(Code.OK) if outcome == "resolved" else NOT_WAITING

    async def drop_unpaired(self) -> None:
        """Forget each text of a phone that is not paired any more, and keep the other ones for later.

        While phone control is off, no phone can use the chats. The texts that a turn did not read then go to the
        queue, which waits until a person lets it go on. One chat that fails stops no other work: a message of a
        removed phone never starts, and the next change of the limits tries again.
        """

        def is_removed(message: QueuedMessage) -> bool:
            """Tell whether a person removed the phone of a message."""
            return not self.services.turns.is_known_phone(message.phone_id)

        def has_removed(message: QueuedMessage) -> bool:
            """Tell whether a person removed the phone of a message or of its files."""
            return is_removed(message) or not self.services.turns.is_known_phone(message.file_owner)

        for chat_id, queue in self.queues.all().items():
            if any(map(has_removed, queue.messages)):
                try:
                    await self.queues.change(chat_id, self._of_known_phones)
                except Exception as error:
                    logger.warning("A queue kept the texts of a removed phone (%s)", type(error).__name__)
        for turn in self.services.turns.all_running():
            if turn.ended:
                # The end of the turn takes its texts back, and it also asks which phones are paired.
                continue
            async with turn.unread_lock:
                unused = [
                    message_id
                    for message_id, text in turn.steer_ids.items()
                    if not self.services.is_allowed(text.phone_id, self.group)
                ]
                if not unused:
                    continue
                try:
                    unread = await self._withdraw(turn, unused)
                    kept = [message for message in unread.values() if not is_removed(message)]
                    if kept:
                        await self.queues.change(
                            turn.chat_id, lambda queue, kept=kept: self._of_known_phones(_put_first(queue, kept))
                        )
                        self._taken.difference_update(message.id for message in kept)
                    await self._forget_unread(turn, unread)
                except Exception as error:
                    logger.warning("A turn kept the texts of a phone (%s)", type(error).__name__)

    def _of_known_phones(self, queue: Queue) -> Queue:
        """Leave out the messages and the files of removed phones.

        Args:
            queue: The queue.

        Returns:
            The new queue.
        """
        return _without_phones(queue, self.services.turns.is_known_phone)

    async def _withdraw(self, turn: LiveTurn, message_ids: list[str]) -> dict[str, QueuedMessage]:
        """Take texts out of a turn, and forget the ones that the agent has. One that the turn reads now stays.

        The turn still names the texts, so that a stop of the app loses none. Call :meth:`_forget_unread` when they
        have another place.

        Args:
            turn: The turn.
            message_ids: Their ids.

        Returns:
            The messages that the turn did not read, in their order, by the id of the text. Also the ones that an
            earlier call took out, when no queue could store them.
        """
        if not message_ids or turn.steer_key is None:
            return {}
        messages = {name: turn.steer_ids[name] for name in message_ids if name in turn.steer_ids}
        store = get_steer_store()
        withdrawn, delivered = await asyncio.to_thread(store.withdraw, turn.username, turn.steer_key, message_ids)
        for message_id in withdrawn:
            # The desk can send the same text later, and that one is not from the phone.
            turn.drop_steer(messages[message_id].text, messages[message_id].device)
        turn.taken_back.update(withdrawn)
        # The chat has these, also when the turn stopped before it could say so.
        await self._forget_unread(turn, delivered)
        return {message_id: message for message_id, message in messages.items() if message_id in turn.taken_back}

    async def _forget_unread(self, turn: LiveTurn, message_ids: Collection[str]) -> None:
        """Take texts from the ones that a turn did not read, after the queue or the chat has them.

        Args:
            turn: The turn.
            message_ids: Their ids.
        """
        for message_id in message_ids:
            turn.steer_ids.pop(message_id, None)
            turn.taken_back.discard(message_id)
        if message_ids:
            await self.services.turns.save_open(turn)


class _QueueFullError(Exception):
    """No more messages fit into the queue."""


class _StartedError(Exception):
    """The message does not wait any more."""


class _OtherPhoneError(Exception):
    """The files of the message are from another phone."""


def _with_problem(queue: Queue, message_id: str, problem: str) -> Queue:
    """Hold a queue because of one message.

    Args:
        queue: The queue.
        message_id: The message that did not start.
        problem: Why.

    Returns:
        The new queue.
    """
    message = queue.find(message_id)
    kept = queue if message is None else queue.with_message(replace(message, problem=problem))
    return replace(kept, held=True)


def _without_phones(queue: Queue, is_known: Callable[[str], bool]) -> Queue:
    """Leave out the messages of removed phones, and their files in a message that another phone edited.

    Args:
        queue: The queue.
        is_known: Tells whether a phone was not removed.

    Returns:
        The new queue.
    """
    kept = [message for message in queue.messages if is_known(message.phone_id)]
    return replace(
        queue,
        messages=tuple(
            message if is_known(message.file_owner) else replace(message, media=(), files_from="") for message in kept
        ),
    )


def _put_first(queue: Queue, messages: list[QueuedMessage]) -> Queue:
    """Put messages before a queue, and hold it. A message that is still in the queue moves to the front.

    Args:
        queue: The queue.
        messages: The messages.

    Returns:
        The new queue.
    """
    ids = {message.id for message in messages}
    return Queue(True, (*messages, *(message for message in queue.messages if message.id not in ids)))


def _problem(error: Exception) -> str:
    """Name in one word why a queued message did not start.

    Args:
        error: The error of the start.

    Returns:
        A short code with no value in it.
    """
    if isinstance(error, LimitError):
        return "mode_not_allowed" if error.reason == "mode" else "not_allowed"
    if isinstance(error, DomainError):
        return str(error.code).rpartition(".")[2]
    return "error"


def _wrong_answer(questions: Sequence[Mapping[str, Any]], answers: Mapping[str, Sequence[str]]) -> str | None:
    """Tell what is wrong with the answers of a phone.

    Args:
        questions: The questions of ``QUESTIONS``.
        answers: The values by question id.

    Returns:
        A short reason, or ``None`` for answers that the CLI can read.
    """
    known = {question["question_id"]: question for question in questions}
    if not answers.keys() <= known.keys():
        return "unknown_question"
    for question_id, question in known.items():
        values = answers.get(question_id, ())
        if not values and not question["optional"]:
            return "answer_missing"
        if len(values) > 1 and not question["multi_select"]:
            return "one_answer_only"
    return None
