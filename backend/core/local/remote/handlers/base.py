"""What the handler of a command group gets, and what it can answer (SKY-1706).

A later issue fills one file of this folder. Its class ``Handler`` returns its commands from :meth:`GroupHandler.commands`,
and the rest of the app then reports the group as built. The bridge checks the signature, the log and the limits
before it calls a command, and again before it sends the answer. A command that changes something enters
:meth:`CommandContext.commit` around its first effect. Without a commit, a change of a limit cancels the command, and
the phone gets ``not_allowed``. After a commit the command won: it runs to its end, and the phone gets its result.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Protocol

from sqlalchemy import Engine

from ....api.auth import AuthenticatedUser
from ....billing.credential_safety import REDACTED_CREDENTIAL, safe_failure_text
from ....remote_control.protocol import Code, Command, Result
from ...chat_providers.base import ChatMode
from ..policy import LimitError, Limits
from ..turns import LiveTurn, LiveTurns, RemoteTurn, TurnSettings

# Why a phone is gone: it did not come back in time, a person removed it, phone control is off, or the app quits.
PhoneEnd = Literal["ended", "removed", "off", "quit"]

# Without "::": that names a saved key, whose server can be the person's own one.
_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._+-]|:(?!:))*"
# One name, with the prefix of Skynet or a CLI. Only the catalog of OpenRouter has one more part, its organization.
# Every other value with more parts can be a path without its first sign.
_PLAIN_MODEL = re.compile(rf"(?:{_NAME}/)?{_NAME}|openrouter/{_NAME}/{_NAME}")
# A long run with no hyphen or point, or a UUID, can be a key of a form that nobody knows.
_KEY_FORM = re.compile(r"[A-Za-z0-9]{20,}|(?=[A-Za-z_]*\d)[A-Za-z0-9_]{20,}|[0-9a-f]{8}-[0-9a-f]{4}-", re.IGNORECASE)


class PhoneStream(Protocol):
    """The open session of a phone, for a handler that sends many events, on each route. It is for the event loop.

    A handler with much output waits for :meth:`has_room` before it reads the next piece. So a slow phone gets one
    larger gap, and holds no copy here. A session with too many events that nobody read ends.
    """

    is_open: bool

    def push(self, events: Sequence[Mapping[str, Any]]) -> None:
        """Send events after the ones before them.

        Args:
            events: Values of ``EVENTS`` with their ``type``.
        """

    async def has_room(self) -> None:
        """Wait until the phone read most of what was sent, or until its session ended."""


class FixedText(str):
    """A sentence of the app with no value in it, so the log of the commands can keep it for a repeat."""


@dataclass(frozen=True)
class AgentRoutes:
    """The functions of the chat routes that the handlers call, as the desktop window does."""

    # Starts a turn, and returns after its message is stored.
    start: Callable[[RemoteTurn], Awaitable[LiveTurn]]
    # Compacts a chat with its settings. It returns the code of an error, or an empty text.
    compact: Callable[[str, str, TurnSettings], Awaitable[str]]
    # The function of the route that stops a subagent or a command.
    stop_subagent: Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class ComputerFacts:
    """What a handler can tell a phone about this computer. The functions can block, except ``id`` and ``limits``."""

    # The id that the pairing made from the key of the computer.
    id: Callable[[], str]
    # The name that the person knows from the system settings.
    name: Callable[[], str]
    # Empty when the desktop app did not tell it.
    app_version: str
    # Writes the limits as the phone gets them, a value of ``LIMITS``.
    limits: Callable[[Limits], dict[str, Any]]
    # A secret of 32 bytes for opaque ids. It stays the same, and is in the vault.
    id_key: Callable[[], bytes]
    # The models of the saved keys and of Skynet credit, as the model picker lists them. It can call the server.
    model_menu: Callable[[], Sequence[Any]]


@dataclass(frozen=True)
class Services:
    """What all handlers share."""

    engine: Engine
    job_store: Any
    user: AuthenticatedUser
    turns: LiveTurns
    # Sends events to each open session of a phone, from any thread. A phone with no session gets nothing.
    emit: Callable[[str, Sequence[Mapping[str, Any]]], None]
    # Tells from memory whether a phone may use a group now.
    is_allowed: Callable[[str, str], bool]
    # The block around the store of a message that starts later than its command: the phone, the chat and the mode. It
    # asks the limits of now, raises ``LimitError``, and holds back their changes until it ends.
    hold_limits: Callable[[str, str, str], AbstractContextManager[None]]
    agent: Callable[[], AgentRoutes]
    computer: ComputerFacts


class Commit(Protocol):
    """Hold back changes of the limits around the first effect of a command."""

    def __call__(self, mode: str | None = None) -> AbstractContextManager[None]:
        """Enter the block after a new check of the limits.

        Args:
            mode: The mode of the turn that starts now, or ``None`` for the mode of the chat.

        Returns:
            The block.
        """
        ...


@dataclass
class CommandContext:
    """One command that the limits allow."""

    command: Command
    phone_id: str
    device: str
    username: str
    limits: Limits
    # The folder that the policy approved: the one of ``folder_id``, else the first folder of the chat.
    folder: str | None
    # The turns of the chat that run now, oldest first. ``events`` of each one is its event log.
    turns: tuple[LiveTurn, ...]
    # What the next turn of the chat runs with.
    settings: TurnSettings
    # Asks the limits again, and holds back each change of a limit until the block ends. Keep the block short, and do
    # not wait for the event loop in it. It raises ``LimitError``. A command that starts a turn gives its mode.
    commit: Commit = field(repr=False)
    # Runs a function on the event loop after the result went to the phone.
    then: Callable[[Callable[[], None]], None] = field(repr=False)
    # Lets the next command of the group begin before this one ends. For long work that no later command must wait for.
    leave_lane: Callable[[], None] = field(repr=False)
    # The open session of the phone, a :class:`PhoneStream`. ``chats`` also uses its other methods.
    session: Any = field(repr=False)
    # What the row of the local log keeps for the person, such as ``mode``, ``folder`` and ``branch``. Never a text of the chat.
    detail: dict[str, str] = field(default_factory=dict, repr=False)
    # The first commit ended. The bridge sets it.
    is_committed: bool = field(default=False, init=False)

    @property
    def body(self) -> dict[str, Any]:
        """Return the body of the command."""
        return self.command.body

    @property
    def turn(self) -> LiveTurn | None:
        """Return the running turn that the command names, or ``None`` when it is over or is of another chat."""
        return next((turn for turn in self.turns if turn.id == self.command.turn_id and not turn.ended), None)

    @property
    def running_mode(self) -> ChatMode | None:
        """Return the widest mode of the turns that run in the chat, or ``None`` when none runs."""
        modes = [turn.settings.mode for turn in self.turns if not turn.ended]
        return max(modes, key=list(ChatMode).index) if modes else None


# A plain function runs in a worker thread. A coroutine function runs on the event loop.
Run = Callable[[CommandContext], Result | Awaitable[Result]]


class GroupHandler:
    """The handler of one group. A group with no command answers ``not_supported``."""

    group: ClassVar[str]
    # These commands do not wait for the earlier commands of the same phone and group.
    urgent: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, services: Services) -> None:
        """Keep the shared services.

        Args:
            services: The services.
        """
        self.services = services

    def commands(self) -> Mapping[str, Run]:
        """Return the function of each command that is built."""
        return {}

    def policy_folder(self, command: Command, limits: Limits) -> str | None:
        """Name a folder that the body names in another way than with ``folder_id``. It runs in a worker thread.

        Args:
            command: The command, for example ``terminal.input``, or ``new_chat.start`` with a repository.
            limits: The limits of the user. The policy checks the folder after this.

        Returns:
            The path for the limits, or ``None``.
        """
        return None

    def queued_modes(self, command: Command) -> list[str] | None:
        """Return the modes of the queued messages that a command changes or starts. It runs in a worker thread.

        Args:
            command: The command.

        Returns:
            The modes for the limits, or ``None`` for a command that is not about the queue.
        """
        return None

    def limit_refused(self, error: LimitError, command: Command) -> Result:
        """Write the answer for a command that the limits refused.

        Args:
            error: The refusal. Its reason can tell that a hidden chat or folder exists, so a handler passes on only
                what the phone knows already.
            command: The command.

        Returns:
            ``not_allowed`` with no reason.
        """
        return Result(Code.NOT_ALLOWED)

    def phone_ended(self, phone_id: str, reason: PhoneEnd) -> None:
        """End what a phone left here. It runs in a worker thread, and not after a short network change.

        "removed", "off" and "quit" come for each paired phone, also for one with no session. After "off", a phone that
        a person removes gets "removed" too.

        Args:
            phone_id: The phone.
            reason: Why it is gone.
        """

    def limits_changed(self, limits: Limits) -> None:
        """Follow a change of a limit, such as a group switch that goes off. It runs in a worker thread.

        The route that changed the limit waits for it, so it must be short. It also comes one time at the start.

        Args:
            limits: The limits now. ``enabled`` is false when phone control went off.
        """

    def phone_settings(self) -> Mapping[str, Mapping[str, Any]]:
        """Return the settings that the desktop window shows in the chats that a phone changed.

        Returns:
            The settings by chat.
        """
        return {}

    def desk_request(self, chat_id: str, request: Any) -> Any:
        """Correct a message from the desktop window before its turn starts. It runs in a worker thread.

        Args:
            chat_id: The chat.
            request: The ``GeneralistAgentRequest``.

        Returns:
            The message that the turn runs with.
        """
        return request

    def desk_message(self, chat_id: str, request: Any) -> None:
        """Learn the settings of a message from the desktop window. It runs in a worker thread.

        Args:
            chat_id: The chat.
            request: The ``GeneralistAgentRequest``.
        """

    def turn_ended(self, turn: LiveTurn) -> None:
        """Learn that a turn ended and its reply is stored. It runs on the event loop and must not block.

        Args:
            turn: The turn.
        """

    def settings(self, chat_id: str) -> TurnSettings | None:
        """Return the settings that this group keeps for a chat. It runs in a worker thread.

        Args:
            chat_id: The chat.

        Returns:
            The settings, or ``None`` when it keeps none. Then the last message of the chat decides.
        """
        return None

    def snapshot_fields(self, chat_id: str, messages: Sequence[Any], running: bool) -> Mapping[str, Any]:
        """Add optional fields of this group to a snapshot, such as ``plan``. It runs in a worker thread.

        Args:
            chat_id: The chat.
            messages: The ``ConversationMessage`` values of the chat.
            running: Whether a turn runs.

        Returns:
            The fields.
        """
        return {}

    def shown_model(self, value: str) -> tuple[str, str] | None:
        """Write a real model value as the phone may see it. Only the one of ``new_chat`` is used.

        It runs on the event loop and in worker threads for each event with a model, so it must answer from memory.

        Args:
            value: The value that a turn or a stored message has.

        Returns:
            The id of the ``MODEL`` form and the label, or ``None`` to leave the model out. Here only a value that is
            one plain name and has not the form of a key passes, because the name of an own server can be a path or
            private.
        """
        if (
            _PLAIN_MODEL.fullmatch(value) is None
            or _KEY_FORM.search(value)
            or REDACTED_CREDENTIAL in safe_failure_text(value)
        ):
            return None
        return value, value.rpartition("/")[2]

    def is_own_file(self, phone_id: str, media_id: str) -> bool:
        """Tell whether a phone sent a file itself since it was paired. Only the one of ``attachments`` is used.

        The bridge asks it for each id in ``media_ids`` of each command, in a worker thread. The handler must forget
        the files of a phone at :meth:`phone_ended` with "removed".

        Args:
            phone_id: The phone.
            media_id: The id that the phone names.

        Returns:
            False here, so that no phone can name a file of the computer.
        """
        return False

    def name_card(self, turn: LiveTurn, event: dict[str, Any]) -> dict[str, Any]:
        """Add ``subagent`` with ``id`` and ``name`` to a request of a subagent. It runs in a worker thread.

        Args:
            turn: The running turn, with its events.
            event: The ``pending_approval`` or ``user_input_request`` event, whose data has a ``parent_id``.

        Returns:
            The event.
        """
        return event

    def terminals(self) -> list[dict[str, str]]:
        """List the open terminals of the phones for the desk.

        Returns:
            ``id``, ``phone_id``, ``phone_name``, ``folder_name`` and ``opened_at`` of each one.
        """
        return []

    def end_terminal(self, terminal_id: str) -> None:
        """End a terminal of a phone for the person at the desk.

        Args:
            terminal_id: The terminal.
        """


def failed(reason: str, message: str = "") -> Result:
    """Build the answer for work that did not succeed.

    Args:
        reason: A short word.
        message: A plain text for the person. Give a :class:`FixedText` when it has no value in it.

    Returns:
        The result.
    """
    return Result(Code.FAILED, reason=reason, message=message)
