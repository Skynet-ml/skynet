"""Show the chats of this computer to a paired phone, and let it send, answer and stop (SKY-1706).

Each command calls the same functions as the desktop window. An answer to an approval goes through ``resolve`` of the
approval registry and never through ``resolve_or_persist``: that one stores an answer that nobody waits for.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Coroutine, Mapping
from functools import partial
from typing import Any

from ....remote_control.pairing import RemoteControlError
from ....remote_control.protocol import Code, Result
from ....service_gateway.agents.generalist import approval_key, get_approval_registry, get_user_input_registry
from ....service_gateway.agents.steering import SteerInputError, SteerLimitError, get_steer_store
from ...chat_providers.elicitation import ACTION
from ...chat_providers.registry import is_host_cli_model
from ..approve import NOT_WAITING, approve
from ..policy import LimitError
from ..topics import MAX_QUEUED, QueuedText, Topics
from ..turns import LiveTurn, RemoteTurn, TurnSettings
from .base import CommandContext, GroupHandler, Run, Services, failed

logger = logging.getLogger(__name__)

_SENT_KEPT = 200


class Handler(GroupHandler):
    """The handler of the group ``chats``."""

    group = "chats"
    urgent = frozenset({"chats.stop", "chats.deny", "chats.take_back"})

    def __init__(self, services: Services) -> None:
        """Start with no sent text.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        # The bridge sets it before the first command.
        self.topics: Topics
        # The answers for a text that a phone sends again with a new command id.
        self._sent: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        # The chats where a turn starts now or a compaction runs. A new text then waits.
        self._busy: set[str] = set()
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
        position = self.topics.list_feed.find(context.body["after"])
        body: dict[str, Any] = {}
        if position is None:
            body = {"snapshot": await self.topics.chat_list(context.limits)}
            position = self.topics.list_feed.find(body["snapshot"]["last_event_id"])
        context.then(partial(context.session.follow_list, position))
        # What changed since the phone read the list can have no event yet.
        self.topics.refresh_list()
        return Result(Code.OK, body)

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
        position = feed.find(after) if context.body["log_id"] == feed.log_id else None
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
        """Start a turn with a text, or put the text in the queue while a turn runs.

        Args:
            context: The command.

        Returns:
            The result with the turn or the queued message.
        """
        chat_id, body = context.command.chat_id, context.body
        key = (context.phone_id, chat_id, body["client_turn_id"])
        if key in self._sent:
            return Result(Code.OK, self._sent[key])
        start = partial(
            self._start,
            phone_id=context.phone_id,
            device=context.device,
            username=context.username,
            chat_id=chat_id,
            body=body,
            context=context,
        )
        if not self._works(chat_id) and not self.topics.queued.get(chat_id):
            turn = await start(context.settings)
            return self._remember(key, {"turn_id": turn.id})
        waiting = self.topics.queued.setdefault(chat_id, [])
        if len(waiting) >= MAX_QUEUED:
            return failed("queue_full", "Too many messages wait in this chat.")
        queued = QueuedText(context.phone_id, start, body["text"])
        waiting.append(queued)
        self.topics.refresh_chat(chat_id)
        self._start_next(chat_id)
        return self._remember(key, {"queued_message_id": queued.id})

    def _remember(self, key: tuple[str, str, str], body: dict[str, Any]) -> Result:
        """Keep the answer for a text that comes again.

        Args:
            key: The phone, the chat and the ``client_turn_id``.
            body: The answer.

        Returns:
            The result.
        """
        self._sent[key] = body
        if len(self._sent) > _SENT_KEPT:
            self._sent.popitem(last=False)
        return Result(Code.OK, body)

    def is_starting(self, chat_id: str) -> bool:
        """Tell whether a text of a phone starts a turn in a chat now. It answers in any thread.

        Args:
            chat_id: The chat.

        Returns:
            True until the turn is in the list of the running ones.
        """
        return chat_id in self._busy

    def _works(self, chat_id: str) -> bool:
        """Tell whether a new text must wait.

        Args:
            chat_id: The chat.

        Returns:
            True while a turn starts or runs, and during a compaction.
        """
        return chat_id in self._busy or bool(self.services.turns.running(chat_id))

    async def _start(
        self,
        settings: TurnSettings,
        *,
        phone_id: str,
        device: str,
        username: str,
        chat_id: str,
        body: Mapping[str, Any],
        context: CommandContext,
    ) -> LiveTurn:
        """Start a turn with the settings of the chat.

        Args:
            settings: The model and the modes of the chat.
            phone_id: The phone.
            device: Its name.
            username: The local user.
            chat_id: The chat.
            body: The body of ``chats.send``.
            context: The command, which asks the limits again when the turn starts.

        Returns:
            The turn.
        """
        self._busy.add(chat_id)
        try:
            return await self.services.agent().start(
                RemoteTurn(
                    phone_id=phone_id,
                    device=device,
                    username=username,
                    conversation_id=chat_id,
                    text=body["text"],
                    settings=settings,
                    commit=partial(context.commit, settings.mode.value),
                    media_ids=tuple(body.get("media_ids", ())),
                    language=body.get("language"),
                    time_zone=body.get("time_zone"),
                )
            )
        finally:
            self._busy.discard(chat_id)

    def _start_next(self, chat_id: str) -> None:
        """Start a turn with the next queued text, when nothing runs.

        Args:
            chat_id: The chat.
        """
        waiting = self.topics.queued.get(chat_id)
        if not waiting or self._works(chat_id):
            if not waiting:
                self.topics.queued.pop(chat_id, None)
            return
        queued = waiting.pop(0)
        self._busy.add(chat_id)

        async def run() -> None:
            """Start the turn. A refused text goes away, and the next one gets its turn."""
            try:
                settings = await asyncio.to_thread(self.topics.settings_of, chat_id)
                await queued.start(settings)
            except LimitError:
                logger.info("A queued text of a phone was refused by the limits")
            except Exception as error:
                logger.warning("A queued text of a phone started no turn (%s)", type(error).__name__)
            finally:
                self._busy.discard(chat_id)
                self.topics.refresh_chat(chat_id)
                self._start_next(chat_id)

        self._run(run())

    def turn_ended(self, turn: LiveTurn) -> None:
        """Take back the texts that the turn did not read, then start the next queued text.

        Args:
            turn: The ended turn.
        """
        if turn.steer_ids and turn.steer_key:
            self._busy.add(turn.chat_id)
            self._run(self._take_unread(turn, turn.steer_key))
        else:
            self._start_next(turn.chat_id)

    async def _take_unread(self, turn: LiveTurn, steer_key: str) -> None:
        """Put the texts that the ended turn did not read before the other queued ones.

        Args:
            turn: The ended turn.
            steer_key: Its key.
        """
        chat_id, sent = turn.chat_id, dict(turn.steer_ids)
        try:
            left, _delivered = await asyncio.to_thread(get_steer_store().withdraw, turn.username, steer_key, list(sent))
            # A phone that was removed in the meantime is not in ``steer_ids`` any more.
            texts = [sent[message_id] for message_id in left if message_id in turn.steer_ids]
            if texts:
                self.topics.queued[chat_id] = [*texts, *self.topics.queued.get(chat_id, [])]
                self.topics.refresh_chat(chat_id)
        finally:
            self._busy.discard(chat_id)
            self._start_next(chat_id)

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
            return NOT_WAITING
        if context.body.get("media_ids"):
            return failed("no_files", "A running turn takes no files. Send them after it.")
        if turn.steer_key is None:
            return failed("no_steer", "This turn takes no messages.")
        text, steer_key = context.body["text"], turn.steer_key

        def post() -> str:
            """Store the text for the turn.

            Returns:
                The id of the text.
            """
            with context.commit():
                before = turn.steers.get(text)
                # Before the post, because the turn can read the text at once.
                turn.steers[text] = context.device
                try:
                    return get_steer_store().post(turn.username, steer_key, text)
                except BaseException:
                    if before is None:
                        del turn.steers[text]
                    raise

        try:
            message_id = await asyncio.to_thread(post)
        except SteerLimitError:
            return failed("queue_full", "Too many messages wait in this chat.")
        except SteerInputError:
            return failed("too_long", "The message is too long for a running turn.")
        start = partial(
            self._start,
            phone_id=context.phone_id,
            device=context.device,
            username=context.username,
            chat_id=turn.chat_id,
            body=context.body,
            context=context,
        )
        turn.steer_ids[message_id] = QueuedText(context.phone_id, start, text)
        if not self.services.is_allowed(context.phone_id, self.group):
            # The phone was removed before the id was here, so :meth:`drop_unpaired` did not find the text.
            await self._withdraw(turn, [message_id])
        if turn.ended:
            # The turn ended before it could see the id, so nobody else takes the text back.
            self.turn_ended(turn)
        return Result(Code.OK)

    async def _take_back(self, context: CommandContext) -> Result:
        """Take a queued text out.

        Args:
            context: The command.

        Returns:
            The result with the text.
        """
        chat_id = context.command.chat_id
        waiting = self.topics.queued.get(chat_id, [])
        queued = next((item for item in waiting if item.id == context.body["queued_message_id"]), None)
        if queued is None:
            return NOT_WAITING
        waiting.remove(queued)
        self.topics.refresh_chat(chat_id)
        return Result(Code.OK, {"text": queued.text})

    async def _compact(self, context: CommandContext) -> Result:
        """Compact a chat that waits.

        Args:
            context: The command.

        Returns:
            The result after the compaction.
        """
        chat_id = context.command.chat_id
        if self._works(chat_id):
            return failed("busy", "The chat works now. Try again after its turn.")
        if is_host_cli_model(context.settings.model):
            return failed("not_for_cli", "This CLI compacts its own chat.")
        self._busy.add(chat_id)
        try:
            code = await self.services.agent().compact(context.username, chat_id, context.settings)
        finally:
            self._busy.discard(chat_id)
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
            return NOT_WAITING
        turn.stop()
        return Result(Code.OK)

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
        elif not answers.keys() <= {question["question_id"] for question in questions["questions"]}:
            return Result(Code.REQUEST_CHANGED)
        with context.commit():
            # ``pop`` lets one answer through, also when two phones send the same one.
            if turn.questions.pop(call_id, None) is None:
                return NOT_WAITING
            turn.answered[call_id] = context.device
            outcome = get_user_input_registry().resolve(call_id, turn.username, answers)
            if outcome != "resolved":
                turn.answered.pop(call_id, None)
                return NOT_WAITING
        return Result(Code.OK)

    async def drop_unpaired(self) -> None:
        """Forget each text of a phone that is not paired now: the queued ones, and those that no turn read yet."""

        def is_gone(text: QueuedText) -> bool:
            """Tell whether the phone of a text may not use the chats any more.

            Args:
                text: The text.

            Returns:
                True also while phone control is off.
            """
            return not self.services.is_allowed(text.phone_id, self.group)

        for chat_id, waiting in list(self.topics.queued.items()):
            kept = [queued for queued in waiting if not is_gone(queued)]
            if len(kept) != len(waiting):
                self.topics.queued[chat_id] = kept
                self.topics.refresh_chat(chat_id)
        for turn in self.services.turns.all_running():
            gone = [message_id for message_id, text in turn.steer_ids.items() if is_gone(text)]
            if gone:
                await self._withdraw(turn, gone)

    @staticmethod
    async def _withdraw(turn: LiveTurn, message_ids: list[str]) -> None:
        """Take texts out of a running turn. One that the turn reads now stays.

        Args:
            turn: The turn.
            message_ids: Their ids.
        """
        assert turn.steer_key is not None
        texts = {message_id: turn.steer_ids.pop(message_id).text for message_id in message_ids}
        store = get_steer_store()
        withdrawn, _delivered = await asyncio.to_thread(store.withdraw, turn.username, turn.steer_key, message_ids)
        for message_id in withdrawn:
            # The desk can send the same text later, and that one is not from the phone.
            turn.steers.pop(texts[message_id], None)
