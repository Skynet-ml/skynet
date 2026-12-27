"""Give what was open an end after a restart of the app (SKY-1706).

A turn, its approvals and its questions live only in the memory of the process. When the app stops in the middle, the
chat still has the mark of a running turn. Without an end, a phone would show "running" or a request that nobody can
answer. The message of such a turn gets the end ``app_restarted``, its open requests go to the history, and the texts
that it did not read go to the queue.
"""

from __future__ import annotations

from sqlalchemy import Engine, or_, select
from sqlalchemy.orm import Session

from ...api.routers.agent_history import TURN_RUNS_KEY
from ...service_gateway.agents.background_calls import as_utc
from ...storage.models import AgentConversationModel, AgentMessageModel, RemoteControlQueueModel
from .turns import PROCESS_STARTED, LiveTurn

REASON = "app_restarted"
# In the metadata of a user message: the requests that wait now, the texts that the turn did not read yet, and why the
# turn has no reply.
OPEN_KEY = "open_requests"
UNREAD_KEY = "unread_steers"
ENDED_KEY = "lost"


def keep_open(engine: Engine, turn: LiveTurn) -> None:
    """Store what waits in a turn, so that a restart can give it an end. It runs in a worker thread.

    Args:
        engine: The local database.
        turn: The turn.
    """
    if not turn.log_id.isdecimal():
        # The turn has no stored message.
        return
    waiting = {OPEN_KEY: turn.open_requests(), UNREAD_KEY: [text.stored() for text in [*turn.steer_ids.values()]]}
    with Session(engine) as session, session.begin():
        message = session.get(AgentMessageModel, int(turn.log_id), with_for_update=True)
        if message is None:
            return
        kept = {name: value for name, value in (message.router_metadata or {}).items() if name not in waiting}
        message.router_metadata = {**kept, **{name: value for name, value in waiting.items() if value}}


def end_lost_turns(engine: Engine, username: str) -> set[str]:
    """End each turn that ran when the app stopped, and give its unread texts to the queue.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The chats with such a turn.
    """
    found: set[str] = set()
    with Session(engine) as session, session.begin():
        rows = session.execute(
            select(AgentMessageModel, AgentConversationModel)
            .join(AgentConversationModel, AgentConversationModel.id == AgentMessageModel.conversation_id)
            .where(
                AgentConversationModel.username == username,
                AgentMessageModel.role == "user",
                or_(
                    AgentMessageModel.router_metadata[TURN_RUNS_KEY].as_boolean().is_(True),
                    # The app can also stop after the reply is stored and before the queue has the texts.
                    AgentMessageModel.router_metadata[UNREAD_KEY].as_string().is_not(None),
                ),
            )
            .with_for_update()
        ).all()
        for message, chat in rows:
            if as_utc(message.created_at) >= PROCESS_STARTED:
                # This process runs it.
                continue
            meta = dict(message.router_metadata or {})
            was_running = bool(meta.pop(TURN_RUNS_KEY, False))
            unread = meta.pop(UNREAD_KEY, ())
            waiting = [{**request, "outcome": "expired", "reason": REASON} for request in meta.pop(OPEN_KEY, ())]
            if waiting:
                meta["answers"] = [*meta.get("answers", ()), *waiting]
            message.router_metadata = {**meta, ENDED_KEY: REASON} if was_running else meta
            if was_running and chat.activity_at is not None and as_utc(chat.activity_at) < PROCESS_STARTED:
                # The last mark of the old process would show the chat as working for some time.
                chat.activity = chat.activity_at = None
            if unread:
                queue = session.get(RemoteControlQueueModel, chat.id) or RemoteControlQueueModel(
                    conversation_id=chat.id, username=username, messages=[]
                )
                # The app can stop after the queue got a text and before the turn lost it.
                queued = {text["id"] for text in queue.messages}
                queue.held = True
                queue.messages = [*(text for text in unread if text["id"] not in queued), *queue.messages]
                session.add(queue)
            if was_running:
                found.add(chat.id)
    return found


def lost_turn(engine: Engine, chat_id: str) -> dict[str, str] | None:
    """Tell whether the last turn of a chat ended with the app.

    Args:
        engine: The local database.
        chat_id: The chat.

    Returns:
        The field ``ended`` of a snapshot, or ``None``.
    """
    with Session(engine) as session:
        row = session.execute(
            select(AgentMessageModel.id, AgentMessageModel.router_metadata)
            .where(
                AgentMessageModel.conversation_id == chat_id,
                AgentMessageModel.role == "user",
                # A text that the turn read is a later row of the same turn.
                AgentMessageModel.router_metadata["steer"].as_boolean().is_not(True),
            )
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
            .limit(1)
        ).first()
    if row is None or (row.router_metadata or {}).get(ENDED_KEY) != REASON:
        return None
    return {"turn_id": str(row.id), "state": "lost", "reason": REASON}
