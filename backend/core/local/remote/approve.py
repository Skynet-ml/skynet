"""Approve a waiting request for a phone, in one step with the comparison of its hash (SKY-1706).

``resolve`` of the approval registry runs the comparison under its lock, so the request cannot change in between and
the first answer wins. Nothing is stored for a request that does not wait.
"""

from __future__ import annotations

from typing import Literal

from ...remote_control.pairing import RemoteControlError
from ...remote_control.protocol import Code, Result, check_approval
from ...service_gateway.agents.approval_choices import post_approval_choice
from ...service_gateway.agents.generalist import approval_key, get_approval_registry
from .handlers.base import CommandContext

NOT_WAITING = Result(Code.NOT_WAITING, message="Already answered or expired.")


def approve(context: CommandContext, scope: Literal["once", "conversation"] = "once") -> Result:
    """Approve exactly the request that the person read. It blocks, so call it in a worker thread.

    Args:
        context: ``chats.approve`` with the scope ``once``, or ``controls.approve_session`` with ``conversation``.
        scope: How long the approval holds.

    Returns:
        The result for the phone.

    Raises:
        LimitError: The limits do not allow it any more.
    """
    turn = context.turn
    if turn is None:
        return NOT_WAITING
    call_id = context.command.call_id

    def check() -> None:
        """Compare the request that waits now, under the lock of the registry."""
        check_approval(context.command, turn.approvals.get(call_id), turn.chat_id)
        if scope != "once":
            # Before the answer, because the waiting tool reads it at once.
            post_approval_choice(turn.username, call_id, scope, None, narrow=True)
        turn.answered[call_id] = context.device

    try:
        with context.commit():
            taken = get_approval_registry().resolve(approval_key(call_id, turn.username), True, check)
    except RemoteControlError as error:
        return NOT_WAITING if error.code == Code.NOT_WAITING else Result(Code(error.code))
    return Result(Code.OK) if taken else NOT_WAITING
