"""The model, the modes and the plan of a chat, as a paired phone changes them (SKY-1728). [INTERNAL]

This file connects the commands of the group ``controls`` to :class:`~.session_controls.SessionControls`, which holds
the rules. A change is valid from the next turn. A queued message keeps the settings that it had when it was sent.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from ....config import settings as app_settings
from ....remote_control.protocol import Code, Command, Result
from ...chat_providers.base import ChatMode
from ..approve import NOT_WAITING, approve
from ..capabilities import REFUSALS, Choices, chat_models
from ..policy import LimitError, Limits
from ..turns import LiveTurn, TurnSettings
from . import chats
from .base import CommandContext, FixedText, GroupHandler, Run, Services, failed
from .session_controls import (
    ChatSettings,
    ControlRefusedError,
    ModelChoice,
    OpenPlan,
    SessionControls,
    WaitingApproval,
    open_plan,
)

# The field of the body and the setting that each command changes.
_CHANGES = {
    "controls.model": "model",
    "controls.effort": "effort",
    "controls.fast": "fast",
    "controls.permission_mode": "mode",
    "controls.plan_mode": "plan",
}
_BODY_NAMES = {"mode": "permission_mode", "plan": "plan_mode"}
_TEXTS = {
    "busy": "The agent works on another message now.",
    "effort_not_supported": "This model does not have this effort.",
    "fast_not_supported": "This model does not have fast answers.",
    "invalid": "Your computer cannot read this change.",
    "mode_not_supported": "This model does not have this permission mode.",
    "not_offered": "This request does not offer an approval for the session.",
    "not_saved": "Your computer could not save the change.",
    "old_plan": "This plan does not wait any more.",
    "plan_too_long": "This plan is too long for a phone. Approve it on your computer.",
    "plan_not_supported": "This model does not have plan mode.",
    "session_off": "Your computer does not let a phone approve for the session.",
}
# The phone must hear these as a limit, and not as work that failed.
_ABOVE_LIMIT = ("full_access_off", "mode_above_limit", "session_off")


@dataclass(frozen=True)
class _ControlLimits:
    """The limits of the policy, as :class:`~.session_controls.SessionControls` reads them."""

    highest_mode: str
    full_access: bool
    session_approvals: bool


def _limits(limits: Limits) -> _ControlLimits:
    """Read the limits that the controls need.

    Args:
        limits: The limits now.

    Returns:
        The limits.
    """
    return _ControlLimits(limits.highest_mode().value, limits.full_access, limits.session_approval)


def _refused(code: str) -> Result:
    """Write the answer for a refusal.

    Args:
        code: The code of a :class:`ControlRefusedError`.

    Returns:
        The answer, with a text that the phone can show.
    """
    if code == "not_waiting":
        return NOT_WAITING
    text = FixedText(_TEXTS.get(code) or REFUSALS[code])
    return Result(Code.NOT_ALLOWED, reason=code, message=text) if code in _ABOVE_LIMIT else failed(code, text)


def _chat_settings(present: TurnSettings) -> ChatSettings:
    """Read the settings of a turn as settings of a chat.

    Args:
        present: The settings of a turn.

    Returns:
        The settings of a chat.
    """
    return ChatSettings(
        model=present.model,
        effort=present.effort,
        fast=present.fast,
        mode=present.mode,
        plan=present.plan,
        ultrafast=present.ultrafast,
        account=present.account,
    )


def _turn_settings(kept: ChatSettings) -> TurnSettings:
    """Write the settings of a chat for a turn.

    Args:
        kept: The settings of a chat.

    Returns:
        The settings of a turn.
    """
    return TurnSettings(
        model=kept.model,
        effort=kept.effort,
        fast=kept.fast,
        ultrafast=kept.ultrafast,
        mode=kept.mode,
        plan=kept.plan,
        account=kept.account,
    )


class Handler(GroupHandler):
    """The handler of the group ``controls``."""

    group = "controls"

    def __init__(self, services: Services) -> None:
        """Read the settings that phones set before.

        Args:
            services: The services.
        """
        super().__init__(services)
        folder = Path(app_settings.local_state_dir or tempfile.gettempdir())
        self.controls = SessionControls(folder / "phone-chat-settings.json")
        # The bridge sets both.
        self.chats: chats.Handler
        self.read_choices: Callable[[Limits], Choices]

    def commands(self) -> Mapping[str, Run]:
        """Return the commands of the group.

        Returns:
            The function of each command.
        """
        return {
            "controls.read": self._read,
            **dict.fromkeys(_CHANGES, self._change),
            "controls.answer_plan": self._answer_plan,
            "controls.approve_session": self._approve_session,
        }

    def settings(self, chat_id: str) -> TurnSettings | None:
        """Return what the next turn of a chat runs with.

        Args:
            chat_id: The chat.

        Returns:
            The settings, or ``None`` when this group keeps none.
        """
        kept = self.controls.kept(chat_id)
        return _turn_settings(kept) if kept else None

    def phone_settings(self) -> Mapping[str, Mapping[str, Any]]:
        """Return the settings of the chats that a phone changed.

        Returns:
            The settings by chat.
        """
        return self.controls.phone_settings()

    def desk_request(self, chat_id: str, request: Any) -> Any:
        """Keep a change of a phone that the window did not show.

        Args:
            chat_id: The chat.
            request: The ``GeneralistAgentRequest``.

        Returns:
            The message that the turn runs with.
        """
        return self.controls.desk_request(chat_id, request)

    def desk_message(self, chat_id: str, request: Any) -> None:
        """Let the newest message of the desk decide.

        Args:
            chat_id: The chat.
            request: The ``GeneralistAgentRequest``.
        """
        self.controls.desk_message(chat_id, request)

    def limits_changed(self, limits: Limits) -> None:
        """Forget the settings when phone control goes off, because nobody then tells this group what the desk sends.

        Args:
            limits: The limits now.
        """
        if not limits.enabled:
            self.controls.forget()

    def turn_ended(self, turn: LiveTurn) -> None:
        """End the approvals for the session that a phone gave in the turn.

        Args:
            turn: The turn.
        """
        self.controls.turn_ended(turn.chat_id)

    def snapshot_fields(self, chat_id: str, messages: Sequence[Any], running: bool) -> Mapping[str, Any]:
        """Add the plan that waits for an answer.

        Args:
            chat_id: The chat.
            messages: The messages of the chat.
            running: Whether a turn runs.

        Returns:
            The field ``plan``, or nothing.
        """
        plan = open_plan(messages, running=running)
        # The turn is over, and no message keeps its id. The id of the plan names the message and its text.
        if plan is None:
            return {}
        shown = {"turn_id": plan.id, "plan_id": plan.id, "text": plan.shown, "complete": plan.shown == plan.markdown}
        return {"plan": shown}

    def limit_refused(self, error: LimitError, command: Command) -> Result:
        """Say that a mode is above the limit, or that a switch is off. The phone knows both already.

        Args:
            error: The refusal.
            command: The command.

        Returns:
            The answer.
        """
        if error.reason == "session_approval":
            return _refused("session_off")
        if error.reason != "mode":
            return super().limit_refused(error, command)
        return _refused(
            "full_access_off" if command.body.get("permission_mode") == "full_access" else "mode_above_limit"
        )

    def _models(self, context: CommandContext) -> tuple[Choices, dict[str, Any], list[ModelChoice]]:
        """Read the models that the chat can change to.

        Args:
            context: The command.

        Returns:
            All choices of the computer, the rows for the phone, and the models of the chat.
        """
        choices = self.read_choices(context.limits)
        rows = chat_models(choices, context.settings.model)
        found = [choices.models[row["model"]] for row in rows["models"]]
        models = [
            ModelChoice(
                model.value, tuple(ChatMode(mode) for mode in model.modes), model.efforts, model.fast, model.plan
            )
            for model in found
        ]
        return choices, rows, models

    def _plan(self, chat_id: str) -> OpenPlan | None:
        """Read the plan that waits now.

        Args:
            chat_id: The chat.

        Returns:
            The plan, or ``None``.
        """
        return open_plan(self.chats.topics.messages(chat_id), running=self.chats.works(chat_id))

    def _read(self, context: CommandContext) -> Result:
        """Answer ``controls.read``.

        Args:
            context: The command.

        Returns:
            The settings of the next turn, the models of the chat and the plan that waits.
        """
        _choices, rows, _models = self._models(context)
        chat_id, now = context.command.chat_id, context.settings
        plan = self.snapshot_fields(chat_id, self.chats.topics.messages(chat_id), self.chats.works(chat_id))
        effort = {"effort": now.effort} if now.effort else {}
        return Result(
            Code.OK,
            {
                "permission_mode": now.mode.value,
                "plan_mode": now.plan,
                "fast": now.fast or now.ultrafast,
                **effort,
                **rows,
                **plan,
            },
        )

    async def _change(self, context: CommandContext) -> Result:
        """Change one setting for the next turn, and show it to every phone that follows the chat.

        Args:
            context: The command.

        Returns:
            The answer.
        """
        try:
            await asyncio.to_thread(self._save_change, context)
        except ControlRefusedError as refused:
            return _refused(refused.code)
        self.chats.topics.refresh_chat(context.command.chat_id)
        return Result(Code.OK)

    def _save_change(self, context: CommandContext) -> None:
        """Store one change.

        Args:
            context: The command.

        Raises:
            ControlRefusedError: The change is not possible.
        """
        body, chat_id = context.body, context.command.chat_id
        name = _CHANGES[context.command.type]
        fields: dict[str, Any] = {name: body.get(_BODY_NAMES.get(name, name))}
        choices, rows, models = self._models(context)
        if name == "model":
            if "account_id" in body or all(row["model"] != body["model"] for row in rows["models"]):
                raise ControlRefusedError("model_not_found")
            fields = {"model": choices.models[body["model"]].value}
            if "effort" in body:
                fields["effort"] = body["effort"]
        elif name == "mode":
            context.detail["mode"] = body["permission_mode"]
        with context.commit():
            self.controls.start_from(chat_id, _chat_settings(context.settings))
            self.controls.change(chat_id, fields, models=models, limits=_limits(context.limits))

    async def _answer_plan(self, context: CommandContext) -> Result:
        """Start the work of a plan, or send feedback about it.

        Args:
            context: The command.

        Returns:
            The answer with the turn.
        """
        body, chat_id = context.body, context.command.chat_id
        _choices, _rows, models = await asyncio.to_thread(self._models, context)
        self.controls.start_from(chat_id, _chat_settings(context.settings))
        started: list[LiveTurn] = []

        async def start(text: str, chosen: ChatSettings) -> None:
            """Start the turn as a message of this phone."""
            turn = await self.chats.start_text(context, text, _turn_settings(chosen))
            if turn is None:
                raise ControlRefusedError("busy")
            started.append(turn)

        same: dict[str, Any] = {
            "models": models,
            "limits": _limits(context.limits),
            "read_plan": partial(self._plan, chat_id),
            "start": start,
        }
        try:
            if body["decision"] == "approve":
                mode = body.get("permission_mode") or context.settings.mode.value
                context.detail["mode"] = mode
                await self.controls.approve_plan(chat_id, body["plan_id"], mode, **same)
            else:
                await self.controls.revise_plan(chat_id, body["plan_id"], body.get("text", ""), **same)
        except ControlRefusedError as refused:
            return _refused(refused.code)
        return Result(Code.OK, {"turn_id": started[0].id})

    def _approve_session(self, context: CommandContext) -> Result:
        """Approve a request, and the same work again until the turn of the CLI ends.

        Args:
            context: The command.

        Returns:
            The answer.
        """
        turn, call_id, answers = context.turn, context.command.call_id, [NOT_WAITING]
        card = turn.requests.get(call_id) if turn else None
        waiting = None
        if turn is not None and card is not None:
            context.detail["mode"] = turn.settings.mode.value
            waiting = WaitingApproval(card, turn.settings.mode)

        def resolve() -> bool:
            """Approve with the check of the hash, and keep the exact answer."""
            answers.append(approve(context, "conversation"))
            return answers[-1].code == Code.OK

        try:
            self.controls.approve_for_session(
                context.command.chat_id, waiting, limits=_limits(context.limits), resolve=resolve
            )
        except ControlRefusedError as refused:
            return answers[-1] if refused.code == "not_waiting" else _refused(refused.code)
        return answers[-1]
