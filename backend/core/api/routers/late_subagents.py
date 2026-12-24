"""Store and bill the subagents that work on after the reply that started them.

The reply is stored while its subagents still work. Their rows then say
``background`` and ``late``, and :class:`LateSubagents` writes each true end
into the same reply, bills the subagent once and wakes the main agent.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, cast

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...billing.metering import TOKEN_SOURCE_MANAGED, estimate_run_cents, meter_llm_run
from ...config import settings
from ...service_gateway.agents.background_calls import mark_changed
from ...service_gateway.agents.late_helpers import LateTurn, late_turns, turns_of
from ...service_gateway.agents.subagents import lost_calls
from ...storage.models import AgentConversationModel, AgentMessageModel
from ._helpers import _lms_by_source

logger = logging.getLogger(__name__)

# How often a reply says that its subagents still work. The same write stores what they did so far.
BEAT_SECONDS = 20.0
# A reply with no beat for this long lost its subagents with their server process.
STALE_SECONDS = 90
# How often the last ends are written again while the database fails.
_SAVE_TRIES = 5
_BEAT_KEY = "helpers_beat"

# A running task needs a reference until it ends.
_TASKS: set[asyncio.Task[None]] = set()


class _Reply(NamedTuple):
    """The stored reply of a turn: its row id, or ``None``, and the turn's calls by id."""

    message_id: int | None
    calls: dict[str, dict[str, Any]]


def _parent(call: dict[str, Any]) -> str | None:
    """Return the subagent call that made a call.

    Args:
        call: The stored call.

    Returns:
        The parent's id, or ``None`` for a call of the main agent.
    """
    return (call.get("payload") or {}).get("parentId")


def rows_while_open(calls: Iterable[dict[str, Any]], open_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Return a turn's calls as the chat stores them while some of its subagents still work.

    Args:
        calls: The turn's calls, in order. They do not change.
        open_ids: The subagent calls that still work.

    Returns:
        The calls. An open subagent works in the background, and its own open calls come with their end.
    """
    still = set(open_ids)
    rows = []
    for call in calls:
        if call["id"] in still:
            payload = {**(call.get("payload") or {}), "result": "", "background": True, "late": True}
            rows.append({**call, "status": "done", "endedAt": call.get("endedAt"), "payload": payload})
        elif not (call.get("status") == "running" and _parent(call) in still):
            rows.append(call)
    return rows


def beat_now(open_ids: Iterable[str]) -> dict[str, str]:
    """Return the reply metadata that says its subagents work now.

    Args:
        open_ids: The subagent calls that still work.

    Returns:
        The metadata; empty when none works.
    """
    return {_BEAT_KEY: datetime.now(UTC).isoformat()} if any(True for _ in open_ids) else {}


def with_lost_ends(
    calls: Sequence[dict[str, Any]] | None, metadata: Any, live: Iterable[str]
) -> list[dict[str, Any]] | None:
    """Give the late subagents of a stored reply a lost end when nothing runs them any more.

    Args:
        calls: The reply's stored calls. They do not change.
        metadata: The reply's metadata, with its last beat.
        live: The late subagent calls of this process, read before the reply.

    Returns:
        The calls. On the web another process can run a subagent, so there the beat decides.
    """
    if not calls:
        return cast("list[dict[str, Any]] | None", calls)
    beat = metadata.get(_BEAT_KEY) if isinstance(metadata, dict) else None
    fresh = (
        not settings.local_mode
        and isinstance(beat, str)
        and datetime.fromisoformat(beat) > datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)
    )
    known = set(live)
    rows = []
    for call in calls:
        payload = call.get("payload") if isinstance(call, dict) else None
        if (
            fresh
            or not isinstance(payload, dict)
            or not payload.get("late")
            or payload.get("backgroundEnd")
            or call.get("id") in known
        ):
            rows.append(call)
        else:
            rows += lost_calls([{**call, "status": "running"}])
    return rows


def late_cents(owner: str, *, hold: int = 0) -> int:
    """Return what a user's late subagents cost so far and nothing billed yet.

    Args:
        owner: The username.
        hold: Cents that each subagent on Skynet's credit holds beside its spend.

    Returns:
        The cents. Subagents on the user's own key add none.
    """
    cents = 0
    for turn in turns_of(owner):
        lms = _lms_by_source(list(turn.lms), turn.token_source).get(TOKEN_SOURCE_MANAGED, [])
        cents += estimate_run_cents(lms) + hold * len({lm.helper_call for lm in lms})
    return cents


def bill_late_helper(engine: Engine, late: LateTurn, lms: list[Any]) -> None:
    """Charge one ended late subagent, as its turn would. It runs in a thread and never raises.

    Args:
        engine: The billing database.
        late: The turn that started the subagent.
        lms: The subagent's model clients, which no other bill has.
    """
    for source, clients in _lms_by_source(lms, late.token_source).items():
        try:
            meter_llm_run(engine, late.owner, clients, description="Agent chat", token_source=source)
        except Exception:
            logger.exception("Metering a late subagent failed for %s", late.owner)


def forget_deleted_turns(engine: Engine, conversation_id: str) -> None:
    """Stop the late subagents of the replies that an edit or a regenerate deleted.

    Args:
        engine: The chat database.
        conversation_id: The chat.
    """
    turns = [turn for turn in late_turns(conversation_id) if turn.message_id is not None]
    if not turns:
        return
    with Session(engine) as session:
        kept = set(
            session.scalars(select(AgentMessageModel.id).where(AgentMessageModel.conversation_id == conversation_id))
        )
    for turn in turns:
        if turn.message_id not in kept:
            turn.stop()
            turn.leave()


class LateSubagents:
    """The stored side of one turn's late subagents. It does nothing when the turn has none."""

    def __init__(
        self,
        late: LateTurn,
        engine: Engine,
        *,
        fold: Callable[[dict[str, dict[str, Any]], dict[str, Any]], None],
        bill: Callable[[str, list[Any]], Awaitable[None]],
        wake: Callable[[], object],
    ) -> None:
        """Wait for the turn's reply to go out while subagents work.

        Args:
            late: The turn's late part.
            engine: The chat database.
            fold: Adds one stream event to the calls, as the turn itself does.
            bill: Charges one ended subagent: its call id and its model clients. It never raises.
            wake: Gives the main agent the results that it did not get, in a turn of its own.
        """
        self._late = late
        self._engine = engine
        self._fold = fold
        self._bill = bill
        self._wake = wake
        self._stored: asyncio.Future[_Reply] = asyncio.get_running_loop().create_future()
        self._calls: dict[str, dict[str, Any]] = {}
        self._open: dict[str, None] = {}
        late.reply.add_done_callback(self._begin)

    def open_ids(self) -> tuple[str, ...]:
        """Return the subagent calls that worked on when the reply went out.

        Returns:
            The ids; none while the turn still runs.
        """
        return self._late.open if self._late.handed_over else ()

    def stop(self) -> None:
        """Stop the subagents: the user stopped their turn. Their ends are still stored."""
        self._late.stop()

    def stored(self, message_id: int | None, calls: dict[str, dict[str, Any]]) -> None:
        """Say where the turn's reply is stored. Only the first call counts.

        Args:
            message_id: The reply's row, or ``None`` when the turn stored none.
            calls: The turn's calls by id, as they are now.
        """
        if self._stored.done():
            return
        still = set(self.open_ids())
        group = {key: copy.deepcopy(call) for key, call in calls.items() if key in still or _parent(call) in still}
        for key in still & group.keys():
            group[key]["status"] = "running"
            for name in ("background", "result"):
                group[key]["payload"].pop(name, None)
        self._stored.set_result(_Reply(message_id, group))

    def wake_for_missed(self, message_id: int | None, calls: Iterable[dict[str, Any]]) -> None:
        """Wake the main agent for a subagent that ended after its last step but before the reply.

        Args:
            message_id: The stored reply, or ``None`` when none is stored.
            calls: The turn's calls.
        """
        still = self.open_ids()
        for call in calls:
            payload = call.get("payload") or {}
            if (
                message_id is not None
                and call["id"] not in still
                and payload.get("uncollected")
                # Such a row says that the subagent never ran, so it has no result.
                and not (payload.get("stopped") or payload.get("startFailure") or payload.get("not_started"))
            ):
                self._wake()
                return

    def _begin(self, reply: asyncio.Future[str]) -> None:
        """Start to follow the subagents.

        Args:
            reply: The turn's reply, which went out.
        """
        if reply.cancelled():
            return
        task = asyncio.get_running_loop().create_task(self._run())
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)

    async def _run(self) -> None:
        """Follow the subagents until the last one ended and its end is stored."""
        try:
            message_id, self._calls = await self._stored
            self._late.message_id = message_id
            self._open = dict.fromkeys(self._late.open)
            if message_id is None:
                # Nothing shows their work, so nothing pays for more of it.
                self._late.stop()
            await self._follow()
            for call_id in list(self._open):
                # Its turn broke off before it could say how the subagent ended.
                call = self._calls.get(call_id)
                if call is not None:
                    self._calls[call_id] = lost_calls([call])[0]
                await self._end(call_id)
            for _ in range(_SAVE_TRIES):
                if await self._save(changed=True):
                    break
                await asyncio.sleep(BEAT_SECONDS)
        finally:
            self._late.leave()

    async def _follow(self) -> None:
        """Take the subagents' events until the last one, and store them at each end and each beat."""
        beat_at = time.monotonic() + BEAT_SECONDS
        while True:
            try:
                event = await asyncio.wait_for(self._late.events.get(), max(0.0, beat_at - time.monotonic()))
            except TimeoutError:
                await self._save(changed=False)
                beat_at = time.monotonic() + BEAT_SECONDS
                continue
            if event is None:
                return
            self._fold(self._calls, event)
            call_id = str((event.get("data") or {}).get("id"))
            if event.get("event") == "tool_end" and call_id in self._open:
                await self._end(call_id)

    async def _end(self, call_id: str) -> None:
        """Store and bill one ended subagent, and give its result to the main agent.

        Args:
            call_id: The subagent's call.
        """
        self._open.pop(call_id, None)
        for call in self._calls.values():
            if _parent(call) == call_id and call.get("status") == "running":
                # A stopped subagent does not end its own open calls.
                call.update(status="error", endedAt=int(time.time() * 1000))
        await self._save(changed=True)
        await self._bill(call_id, self._late.take_lms(call_id))
        payload = (self._calls.get(call_id) or {}).get("payload") or {}
        # After a Stop by the user nothing starts by itself. The main agent reads the end with the next message.
        if self._late.message_id is not None and payload.get("uncollected") and not payload.get("stopped"):
            self._wake()

    async def _save(self, *, changed: bool) -> bool:
        """Write the subagents' calls into the reply; never raise.

        Args:
            changed: Whether open tabs read the chat again.

        Returns:
            Whether no write is owed.
        """
        message_id = self._late.message_id
        if message_id is None:
            return True
        rows = copy.deepcopy(rows_while_open(self._calls.values(), self._open))
        try:
            kept = await asyncio.to_thread(self._write, message_id, rows, beat_now(self._open), changed)
        except Exception:
            logger.exception("Failed to store the chat's late subagents")
            return False
        if not kept:
            # An edit, a regenerate or a delete took the reply.
            self._late.message_id = None
            self._late.stop()
        return True

    def _write(self, message_id: int, rows: list[dict[str, Any]], beat: dict[str, str], changed: bool) -> bool:
        """Put calls into a stored reply. It runs in a thread.

        Args:
            message_id: The reply.
            rows: The calls, which replace the stored ones with the same id; new ones go last.
            beat: The reply's beat, or nothing when no subagent works.
            changed: Whether open tabs read the chat again.

        Returns:
            Whether the reply still exists.
        """
        with Session(self._engine) as session:
            # Locked like a turn's write, chat first, so the change time never falls behind a reply stored now.
            row = session.get(AgentConversationModel, self._late.conversation_id, with_for_update={"key_share": True})
            reply = session.get(AgentMessageModel, message_id, with_for_update=True)
            new = {call["id"]: call for call in rows}
            # SQLite gives a deleted reply's id to a new one, which holds none of these calls.
            if row is None or reply is None or not any(call.get("id") in new for call in reply.tool_calls or []):
                return False
            calls = [new.pop(call.get("id"), call) for call in reply.tool_calls or []]
            reply.tool_calls = cast(Any, [*calls, *new.values()])
            metadata = {key: value for key, value in (reply.router_metadata or {}).items() if key != _BEAT_KEY}
            reply.router_metadata = cast(Any, {**metadata, **beat} or None)
            if changed:
                mark_changed(row)
            session.commit()
        return True
