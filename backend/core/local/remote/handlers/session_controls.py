"""Change the model and the modes of a chat from a paired phone, and answer its plan (SKY-1728). [INTERNAL]

The desktop window sends the model, effort, fast answers, permission mode and plan
mode with each message, and nothing keeps them with the chat. ``SessionControls``
keeps them, so that a change of the phone is valid for the next turn. A turn gets
its settings as a value when it starts, so a change never reaches a running turn.

The window reads the settings of the chats that a phone changed, and its message names
the change that it shows. A message that does not name the last change has old values,
so it does not undo that change.

The bridge decodes each command and applies the mode rule for the running turn first.
The methods block on the disk, so call them from a worker thread, with one exception:
:meth:`SessionControls.turn_ended`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import Lock, RLock
from typing import Any, Protocol

from ....api.routers.agent_history import ConversationMessage
from ....api.routers.generalist_agent import GeneralistAgentRequest
from ....remote_control.protocol import MAX_PLAN_CHARACTERS
from ....service_gateway.agents.attachment_sandbox import local_workspace
from ....service_gateway.agents.cli_turn import _SESSION_ALLOWED, end_allowances
from ...chat_providers.base import LEGACY_TRUST_MODES, ChatMode
from ..requests import SessionReach
from ..requests import session_reach as card_reach

logger = logging.getLogger(__name__)

# The same words as the button "Run this plan" of the desktop window.
PLAN_PROMPT = "PLEASE IMPLEMENT THIS PLAN:\n"
_CUT_MARK = "\n\n[…]"
_FIELDS = frozenset({"model", "effort", "fast", "mode", "plan"})
_MODES = tuple(ChatMode)


class ControlRefusedError(Exception):
    """A command that the computer refuses, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``busy``, ``effort_not_supported``, ``fast_not_supported``, ``full_access_off``, ``invalid``,
                ``mode_above_limit``, ``mode_not_supported``, ``model_not_found``, ``not_offered``, ``not_saved``,
                ``not_waiting``, ``old_plan``, ``plan_not_supported`` or ``session_off``.
        """
        super().__init__(code)
        self.code = code


class ControlLimits(Protocol):
    """The limits of the computer that these commands need."""

    @property
    def highest_mode(self) -> str:
        """The highest permission mode, ``full_access`` only when its own switch is on too."""

    @property
    def full_access(self) -> bool:
        """Whether the separate switch for full access is on."""

    @property
    def session_approvals(self) -> bool:
        """Whether "Allow for this session" is on."""


@dataclass(frozen=True)
class ModelChoice:
    """One model that the chat can use, from the capability report."""

    value: str
    modes: tuple[ChatMode, ...] = _MODES
    efforts: tuple[str, ...] = ()
    fast: bool = False
    plan: bool = False


@dataclass(frozen=True)
class ChatSettings:
    """What the next turn of a chat runs with. ``version`` grows with each change, so that the newest answer wins."""

    model: str | None = None
    effort: str | None = None
    fast: bool = False
    mode: ChatMode = ChatMode.SUPERVISED
    plan: bool = False
    version: int = 0
    # Only the desktop window sets these two. A turn that a phone starts keeps them.
    ultrafast: bool = False
    account: str | None = None
    # Names the last change that a phone made, 0 for none. It is a time, so that no value comes a second time
    # after the settings were forgotten.
    phone_change: int = 0

    def request_fields(self) -> dict[str, Any]:
        """Return the fields of ``GeneralistAgentRequest`` that these settings set.

        Returns:
            The fields.
        """
        return {
            "model": self.model,
            "reasoning_effort": self.effort,
            "fast_mode": self.fast,
            "ultrafast_mode": self.ultrafast,
            "cli_account": self.account,
            "trust_mode": self.mode.value,
            "interaction_mode": "plan" if self.plan else "default",
        }


@dataclass(frozen=True)
class OpenPlan:
    """The plan that waits for an answer. ``id`` names the message and its text."""

    id: str
    markdown: str

    @property
    def shown(self) -> str:
        """Return the text for a phone, with a mark at its end when it is not the whole plan."""
        if len(self.markdown) <= MAX_PLAN_CHARACTERS:
            return self.markdown
        return self.markdown[: MAX_PLAN_CHARACTERS - len(_CUT_MARK)] + _CUT_MARK


@dataclass(frozen=True)
class WaitingApproval:
    """An approval that waits now: the data of its ``pending_approval`` event, and the turn that asks."""

    card: Mapping[str, Any]
    mode: ChatMode


# Starts a turn with a text and its settings. It returns after the text is stored in the chat.
StartTurn = Callable[[str, ChatSettings], Awaitable[None]]


def open_plan(messages: Sequence[ConversationMessage], *, running: bool) -> OpenPlan | None:
    """Return the plan that a person can answer now.

    Args:
        messages: The messages of the chat, oldest first.
        running: Whether a turn of the chat runs.

    Returns:
        The plan of the last message, or ``None``. A later message makes a plan old.
    """
    last = messages[-1] if messages and not running else None
    if last is None or last.role != "assistant" or not last.proposed_plan or not (last.plan or "").strip():
        return None
    # The protocol refuses half of a surrogate pair, and the chat would then not open on the phone.
    markdown = (last.plan or "").strip().encode(errors="replace").decode()
    return OpenPlan(hashlib.sha256(f"{last.id}\n{markdown}".encode()).hexdigest(), markdown)


def session_reach(request: WaitingApproval) -> SessionReach | None:
    """Tell what "Allow for this session" would allow for a request.

    Args:
        request: The approval that waits.

    Returns:
        ``action`` for only the same action, ``kind`` for every action of its kind, or ``None`` when the request
        does not offer it or its CLI does not end it with the session.
    """
    return card_reach(request.card)


class SessionControls:
    """The settings of the chats on this computer, and the session approvals that came from a phone."""

    def __init__(self, path: Path) -> None:
        """Read the stored settings.

        Args:
            path: The file of the settings, in the local state folder. It is not in the folder of a chat, because
                the commands of the agent can write there.
        """
        self._path = path
        self._lock = RLock()
        self._chats = _load(path)
        self._answering: set[str] = set()
        self._allowed: dict[str, set[tuple[Any, ...]]] = {}
        # Another lock, because the event loop takes it, and the first one is held during a write to the disk.
        self._allowed_lock = Lock()

    def settings(self, chat_id: str) -> ChatSettings:
        """Return what the next turn of a chat runs with.

        Args:
            chat_id: The chat.

        Returns:
            The settings; the strictest ones for a chat that nobody used yet.
        """
        with self._lock:
            return self._chats.get(chat_id, ChatSettings())

    def kept(self, chat_id: str) -> ChatSettings | None:
        """Return the settings that are kept for a chat.

        Args:
            chat_id: The chat.

        Returns:
            The settings, or ``None`` when no message and no phone set them here.
        """
        with self._lock:
            return self._chats.get(chat_id)

    def start_from(self, chat_id: str, present: ChatSettings) -> None:
        """Give a chat with no kept settings the ones of its last message, so that a change starts from them.

        Args:
            chat_id: The chat.
            present: The settings of the last message.
        """
        with self._lock:
            self._chats.setdefault(chat_id, present)

    def forget(self) -> None:
        """Forget all settings. While phone control is off, nobody tells this object what the desk sends."""
        with self._lock:
            self._chats = {}
            self._path.unlink(missing_ok=True)

    def phone_settings(self) -> dict[str, dict[str, Any]]:
        """Return what the desktop window shows in the chats that a phone changed.

        Returns:
            The settings by chat. ``change`` is what the window sends back as ``seen_phone_change``.
        """
        with self._lock:
            chats = self._chats
        return {
            chat_id: {
                "change": kept.phone_change,
                "model": kept.model,
                "effort": kept.effort,
                "fast": kept.fast,
                "ultrafast": kept.ultrafast,
                "mode": kept.mode.value,
                "plan": kept.plan,
            }
            for chat_id, kept in chats.items()
            if kept.phone_change
        }

    def desk_request(self, chat_id: str, request: GeneralistAgentRequest) -> GeneralistAgentRequest:
        """Correct a message of a desktop window that did not show the last change of a phone.

        Args:
            chat_id: The chat.
            request: The message.

        Returns:
            The message with the kept settings, and with the stricter access of both. The same message when no
            phone changed the chat or the window showed the change, because its values are then the newest.
        """
        kept = self.settings(chat_id)
        if not kept.phone_change or kept.phone_change == request.seen_phone_change:
            return request
        fields = kept.request_fields()
        if (kept.model or "").partition("/")[0] == (request.model or "").partition("/")[0]:
            # No phone picks an account, so the one of the window is not old. It is only valid for its own CLI.
            fields["cli_account"] = request.cli_account
        fields["trust_mode"] = min(kept.mode, ChatMode(request.trust_mode), key=_MODES.index).value
        if request.interaction_mode == "plan":
            fields["interaction_mode"] = "plan"
        return request.model_copy(update=fields)

    def desk_message(self, chat_id: str, request: GeneralistAgentRequest) -> None:
        """Keep the settings of a message that the person sends in the desktop window.

        Call it when the message arrives, and never for a turn of a phone or a turn that began by itself:
        their settings can be older than a change of the phone.

        Args:
            chat_id: The chat.
            request: The message.
        """
        with self._lock:
            request = self.desk_request(chat_id, request)
            new = replace(
                self.settings(chat_id),
                model=request.model,
                effort=request.reasoning_effort,
                fast=request.fast_mode,
                mode=ChatMode(request.trust_mode),
                plan=request.interaction_mode == "plan",
                ultrafast=request.ultrafast_mode,
                account=request.cli_account,
            )
            try:
                self._save(chat_id, new)
            except ControlRefusedError:
                # A full disk must not stop a message at the desk, and the phone must not see an older mode.
                logger.warning("The settings of a chat were not stored", exc_info=True)
                self._chats = {**self._chats, chat_id: replace(new, version=new.version + 1)}

    def change(
        self, chat_id: str, fields: Mapping[str, Any], *, models: Sequence[ModelChoice], limits: ControlLimits
    ) -> ChatSettings:
        """Change the settings of a chat for its next turn.

        Args:
            chat_id: The chat.
            fields: The new values by name: ``model``, ``effort``, ``fast``, ``mode`` and ``plan``.
            models: The models that the chat can use.
            limits: The limits of the computer now.

        Returns:
            All settings after the change.

        Raises:
            ControlRefusedError: The change is not valid, not possible for the model, or above the limit.
        """
        with self._lock:
            new = _changed(self.settings(chat_id), fields, models)
            if "mode" in fields:
                _check_mode(new.mode, limits)
            return self._save(chat_id, new, by_phone=True)

    async def approve_plan(
        self,
        chat_id: str,
        plan_id: str,
        mode: str,
        *,
        models: Sequence[ModelChoice],
        limits: ControlLimits,
        read_plan: Callable[[], OpenPlan | None],
        start: StartTurn,
    ) -> ChatSettings:
        """Start the work of a plan in the mode that the person picked.

        Args:
            chat_id: The chat.
            plan_id: The plan that the person read.
            mode: The permission mode for the work.
            models: The models that the chat can use.
            limits: The limits of the computer now.
            read_plan: Reads the plan that waits now, with :func:`open_plan`.
            start: Starts the turn.

        Returns:
            The settings of the turn.

        Raises:
            ControlRefusedError: ``old_plan`` when another plan or none waits, ``plan_too_long`` when the phone got
                only a part of it, ``busy`` during another answer, or a refusal of the mode.
        """
        with self._answer(chat_id):
            plan = _same_plan(await asyncio.to_thread(read_plan), plan_id)
            if plan.shown != plan.markdown:
                raise ControlRefusedError("plan_too_long")
            fields = {"mode": mode, "plan": False}
            return await self._start(chat_id, PLAN_PROMPT + plan.markdown, fields, models, limits, start)

    async def revise_plan(
        self,
        chat_id: str,
        plan_id: str,
        feedback: str,
        *,
        models: Sequence[ModelChoice],
        limits: ControlLimits,
        read_plan: Callable[[], OpenPlan | None],
        start: StartTurn,
    ) -> ChatSettings:
        """Send feedback about a plan, and stay in plan mode.

        Args:
            chat_id: The chat.
            plan_id: The plan that the person read.
            feedback: What the person wrote.
            models: The models that the chat can use.
            limits: The limits of the computer now.
            read_plan: Reads the plan that waits now, with :func:`open_plan`.
            start: Starts the turn.

        Returns:
            The settings of the turn.

        Raises:
            ControlRefusedError: As :meth:`approve_plan`, and ``invalid`` for an empty text.
        """
        if not isinstance(feedback, str) or not feedback.strip():
            raise ControlRefusedError("invalid")
        with self._answer(chat_id):
            _same_plan(await asyncio.to_thread(read_plan), plan_id)
            return await self._start(chat_id, feedback, {"plan": True}, models, limits, start)

    def approve_for_session(
        self,
        chat_id: str,
        request: WaitingApproval | None,
        *,
        limits: ControlLimits,
        resolve: Callable[[], bool],
    ) -> None:
        """Approve a request, and the same work again until the CLI session ends.

        Args:
            chat_id: The chat.
            request: The approval that waits now under the id of the command, or ``None``.
            limits: The limits of the computer now.
            resolve: Compares the hash of the command and approves with the scope ``conversation``, in one step.
                It returns ``False`` when the request changed or nothing waits.

        Raises:
            ControlRefusedError: ``session_off``, ``not_waiting``, ``not_offered`` or a refusal of the turn's mode.
        """
        if not limits.session_approvals:
            raise ControlRefusedError("session_off")
        if request is None:
            raise ControlRefusedError("not_waiting")
        _check_mode(request.mode, limits)
        if session_reach(request) is None:
            raise ControlRefusedError("not_offered")
        action = tuple(request.card.get(name) for name in ("kind", "title", "detail"))
        with self._allowed_lock:
            # Noted before the answer: the turn can end at once.
            self._allowed.setdefault(chat_id, set()).add(action)
        if not resolve():
            raise ControlRefusedError("not_waiting")

    def turn_ended(self, chat_id: str) -> None:
        """Forget the session approvals of the phone, so that only the CLI's own session still has them.

        Skynet keeps each session approval of a chat until the app stops, also for a later CLI session. Call it on
        the event loop after each turn of the chat, because the turns change the same sets there.

        Args:
            chat_id: The chat.
        """
        with self._allowed_lock:
            actions = self._allowed.pop(chat_id, set())
        folder = local_workspace(chat_id)
        for session, allowed in _SESSION_ALLOWED.items():
            state_file = json.loads(session)[0]
            if actions and Path(state_file).is_relative_to(folder):
                # A key starts with ``[provider, kind, title, detail]``, see ``_allow_key``.
                over = [key for key in allowed if tuple(json.loads(key)[1:4]) in actions]
                allowed.difference_update(over)
                end_allowances(state_file, over)

    @contextmanager
    def _answer(self, chat_id: str) -> Generator[None]:
        """Let one answer to a plan of a chat run at a time.

        Args:
            chat_id: The chat.

        Raises:
            ControlRefusedError: ``busy`` while another answer runs.
        """
        with self._lock:
            if chat_id in self._answering:
                raise ControlRefusedError("busy")
            self._answering.add(chat_id)
        try:
            yield
        finally:
            with self._lock:
                self._answering.discard(chat_id)

    async def _start(
        self,
        chat_id: str,
        text: str,
        fields: Mapping[str, Any],
        models: Sequence[ModelChoice],
        limits: ControlLimits,
        start: StartTurn,
    ) -> ChatSettings:
        """Change the settings and start a turn with them. A turn that does not start changes nothing.

        Args:
            chat_id: The chat.
            text: The message of the turn.
            fields: The settings to change.
            models: The models that the chat can use.
            limits: The limits of the computer now.
            start: Starts the turn.

        Returns:
            The settings of the turn.
        """

        def prepare() -> tuple[ChatSettings, ChatSettings]:
            """Store the settings of the turn, and return the old and the new ones."""
            with self._lock:
                old = self.settings(chat_id)
                new = _changed(old, fields, models)
                _check_mode(new.mode, limits)
                return old, self._save(chat_id, new, by_phone=True)

        old, new = await asyncio.to_thread(prepare)
        try:
            await start(text, new)
        except BaseException:
            with self._lock:
                # A change that came during the start is newer than both.
                if self.settings(chat_id) == new:
                    self._save(chat_id, replace(old, version=new.version), by_phone=True)
            raise
        return new

    def _save(self, chat_id: str, new: ChatSettings, *, by_phone: bool = False) -> ChatSettings:
        """Store the settings of a chat when they changed. The caller holds the lock.

        Args:
            chat_id: The chat.
            new: The settings, with the version of the stored ones.
            by_phone: Whether a phone made the change.

        Returns:
            The stored settings.

        Raises:
            ControlRefusedError: ``not_saved`` when the disk refuses the file.
        """
        if new == self.settings(chat_id):
            return new
        new = replace(new, version=new.version + 1)
        if by_phone:
            # Microseconds: exact in JavaScript, and the file write takes longer, so no mark comes twice.
            new = replace(new, phone_change=max(new.phone_change + 1, time.time_ns() // 1_000))
        chats = {**self._chats, chat_id: new}
        try:
            _write(self._path, {chat: asdict(settings) for chat, settings in chats.items()})
        except OSError as error:
            raise ControlRefusedError("not_saved") from error
        self._chats = chats
        return new


def _mode(name: Any) -> ChatMode | None:
    """Read a mode name, also an old one.

    Args:
        name: The name.

    Returns:
        The mode, or ``None`` for another value.
    """
    if not isinstance(name, str):
        return None
    return LEGACY_TRUST_MODES.get(name) or next((mode for mode in _MODES if mode == name), None)


def _check_mode(mode: ChatMode, limits: ControlLimits) -> None:
    """Refuse a mode that is wider than the limit.

    Args:
        mode: The mode.
        limits: The limits of the computer now.

    Raises:
        ControlRefusedError: ``full_access_off`` or ``mode_above_limit``.
    """
    if mode is ChatMode.FULL_ACCESS and not limits.full_access:
        raise ControlRefusedError("full_access_off")
    if _MODES.index(mode) > _MODES.index(_mode(limits.highest_mode) or ChatMode.SUPERVISED):
        raise ControlRefusedError("mode_above_limit")


def _same_plan(plan: OpenPlan | None, plan_id: str) -> OpenPlan:
    """Return the plan that waits when it is the one that the person read.

    Args:
        plan: The plan that waits now.
        plan_id: The id of the plan that the person read.

    Returns:
        The plan.

    Raises:
        ControlRefusedError: ``old_plan`` for another one.
    """
    if plan is None or plan.id != plan_id:
        raise ControlRefusedError("old_plan")
    return plan


def _changed(old: ChatSettings, fields: Mapping[str, Any], models: Sequence[ModelChoice]) -> ChatSettings:
    """Apply new values to settings, as far as the model can run them.

    A new model can drop the effort and the fast answers, as in the desktop window. It never gives the chat a
    wider mode and never ends plan mode, because the agent could then change files with no question.

    Args:
        old: The present settings.
        fields: The new values by name.
        models: The models that the chat can use.

    Returns:
        The new settings, with the old version.

    Raises:
        ControlRefusedError: A value is not valid, or the model does not support it.
    """
    values = {**asdict(old), **fields, "mode": _mode(fields.get("mode", old.mode))}
    model, effort, fast, plan, mode = (values[name] for name in ("model", "effort", "fast", "plan", "mode"))
    typed = isinstance(effort, str | None) and isinstance(fast, bool) and isinstance(plan, bool)
    if not fields or not fields.keys() <= _FIELDS or not typed or mode is None:
        raise ControlRefusedError("invalid")
    # Another model may not have it, and a phone that sets the fast answers means the usual ones.
    ultrafast = old.ultrafast and not fields.keys() & {"model", "fast"}
    choice = next((choice for choice in models if choice.value == model), None)
    if choice is None:
        # The computer can still take a stricter mode, or turn things off, when it does not know the model. A chat
        # with no model of its own runs Skynet's agent on the default model, which has every mode.
        wider = model is not None and _MODES.index(mode) > _MODES.index(old.mode)
        if wider or "model" in fields or any(fields.get(name) for name in ("effort", "fast", "plan")):
            raise ControlRefusedError("model_not_found")
        return replace(old, effort=effort, fast=fast, plan=plan, mode=mode, ultrafast=ultrafast)
    if effort is not None and effort not in choice.efforts:
        if "effort" in fields:
            raise ControlRefusedError("effort_not_supported")
        effort = None
    if fast and not choice.fast:
        if "fast" in fields:
            raise ControlRefusedError("fast_not_supported")
        fast = False
    if plan and not choice.plan and ("plan" in fields or "model" in fields):
        raise ControlRefusedError("plan_not_supported")
    if mode not in choice.modes and ("mode" in fields or "model" in fields):
        # The strictest mode of the model, as in the desktop window.
        strictest = min(choice.modes, key=_MODES.index)
        if "mode" in fields or _MODES.index(strictest) > _MODES.index(mode):
            raise ControlRefusedError("mode_not_supported")
        mode = strictest
    return replace(old, model=model, effort=effort, fast=fast, mode=mode, plan=plan, ultrafast=ultrafast)


def _load(path: Path) -> dict[str, ChatSettings]:
    """Read the stored settings.

    Args:
        path: The file.

    Returns:
        The settings by chat; none when the file is missing or damaged, so each chat starts supervised.
    """
    try:
        stored: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return {chat: replace(ChatSettings(**row), mode=ChatMode(row["mode"])) for chat, row in stored.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _write(path: Path, stored: dict[str, Any]) -> None:
    """Replace the file in one step.

    Args:
        path: The file.
        stored: Its content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(stored, stream)
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)
