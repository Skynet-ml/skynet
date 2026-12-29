"""Store and bill the subagents that work on after the reply that started them.

The reply is stored while its subagents still work. Their rows then say
``background`` and ``late``, and :class:`LateSubagents` writes each true end
into the same reply, bills the subagent once and wakes the main agent.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, cast

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...billing.metering import TOKEN_SOURCE_MANAGED, estimate_run_cents, meter_llm_run
from ...config import settings
from ...constants import WAKE_MARK
from ...service_gateway.agents.background_calls import mark_changed
from ...service_gateway.agents.code_mode import CODE_ROW_KIND, RUN_CODE_TOOL
from ...service_gateway.agents.host_shell import EXEC_COMMAND_TOOL
from ...service_gateway.agents.late_helpers import LateTurn, late_turns, open_late_calls, turns_of
from ...service_gateway.agents.subagent_runs import SUBAGENT_WAITING_EVENT
from ...service_gateway.agents.subagents import lost_calls
from ...storage.artifacts import make_storable
from ...storage.code_state import fold_calls
from ...storage.models import AgentConversationModel, AgentMessageModel, UserModel
from ..chat_access import list_grants, may_continue
from ..sharing_access import ShareRole
from ._helpers import _lms_by_source

logger = logging.getLogger(__name__)

# How often a reply says that its subagents still work. The same write stores what they did so far.
BEAT_SECONDS = 20.0
# A reply with no beat for this long lost its subagents with their server process.
STALE_SECONDS = 90
# How often the last ends are written again while the database fails.
_SAVE_TRIES = 5
_BEAT_KEY = "helpers_beat"
# How many turns in a row Skynet starts by itself for subagents that such turns started. The ends of the
# subagents that a message's own turn started never count, so any number of them wakes the main agent.
MAX_CHAINED_WAKES = 10
# Who sent a stored user message, as :func:`author_mark` writes it. A reply has it only when it stands after
# a newer message than the one it answers. It then names who sent the answered message, or ``None``.
AUTHOR_KEY = "author"
# Who owns each kind of row metadata that a turn by itself can read: the author of the row's message, or
# the author that the entry names. :func:`own_rows` leaves out a kind that is not here.
ENTRY_KINDS: dict[str, Literal["row", "signed"]] = {
    "steer": "row",
    "wake_chained": "row",
    "author": "row",
    "helpers": "row",
    "helpers_beat": "row",
    "helper_notices": "row",
    "media": "row",
    "model_parts": "row",
    "scheduled": "row",
    "todos": "row",
    "compaction": "signed",
}
# On the hidden row of a turn that counts for ``MAX_CHAINED_WAKES``.
CHAINED_KEY = "wake_chained"
# The notice of a reply after which Skynet starts no more turns by itself.
PAUSED_NOTICE = "wakes_paused"

WakePermit = Literal["start", "chained", "paused", "refused"]

# A running task needs a reference until it ends.
_TASKS: set[asyncio.Task[None]] = set()


class _Reply(NamedTuple):
    """The stored reply of a turn: the row of each call, or ``None``, and the turn's calls by id."""

    homes: dict[str, int | None]
    calls: dict[str, dict[str, Any]]


def _parent(call: dict[str, Any]) -> str | None:
    """Return the subagent call that made a call.

    Args:
        call: The stored call.

    Returns:
        The parent's id, or ``None`` for a call of the main agent.
    """
    return (call.get("payload") or {}).get("parentId")


def nested_calls(calls: Iterable[dict[str, Any]], parents: Iterable[str]) -> dict[str, bool]:
    """Find the calls that some subagents made, also through a script.

    Args:
        calls: The turn's calls.
        parents: The subagent calls.

    Returns:
        The id of each such call, and whether it is a script or a script made it.
    """
    rows = {call["id"]: call for call in calls}
    tops = set(parents)
    found: dict[str, bool] = {}
    for call_id in rows:
        chain = [call_id]
        while (parent := _parent(rows.get(chain[-1], {}))) and parent not in chain:
            chain.append(parent)
            if parent in tops:
                scripts = ((rows.get(key, {}).get("payload") or {}).get("kind") == CODE_ROW_KIND for key in chain)
                found[call_id] = any(scripts)
                break
    return found


def rows_while_open(calls: Iterable[dict[str, Any]], open_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Return a turn's calls as the chat stores them while some of its subagents still work.

    Args:
        calls: The turn's calls, in order. They do not change.
        open_ids: The subagent calls that still work.

    Returns:
        The calls. An open subagent works in the background, and its own open calls come with their end.
    """
    still, calls = set(open_ids), list(calls)
    nested = nested_calls(calls, still)
    rows = []
    for call in calls:
        if call["id"] in still:
            payload = {**(call.get("payload") or {}), "result": "", "background": True, "late": True}
            rows.append({**call, "status": "done", "endedAt": call.get("endedAt"), "payload": payload})
        elif not (call.get("status") == "running" and call["id"] in nested):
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


def _is_fresh(beat: Any) -> bool:
    """Tell whether another process can still run the subagents of a reply with this beat.

    Args:
        beat: The reply's last beat, or ``None``.

    Returns:
        False in the Mac app, which has one process.
    """
    return (
        not settings.local_mode
        and isinstance(beat, str)
        and datetime.fromisoformat(beat) > datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)
    )


def late_work_runs(session: Session, conversation_id: str) -> bool:
    """Tell whether a subagent of a chat still works after its reply, in any process.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        Whether one works, or has an end that is not stored yet.
    """
    if open_late_calls(conversation_id):
        return True
    beat = AgentMessageModel.router_metadata[_BEAT_KEY].as_string()
    beats = select(beat).where(AgentMessageModel.conversation_id == conversation_id, beat.is_not(None))
    return any(_is_fresh(value) for value in session.scalars(beats))


def oldest_late_reply(session: Session, conversation_id: str) -> datetime | None:
    """Find the oldest reply that a subagent of :func:`late_work_runs` can still change.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        The reply's time, or ``None`` when no subagent works.
    """
    # The Mac app has no fresh beats, so there each reply with a beat counts while a subagent works.
    works_here = bool(open_late_calls(conversation_id))
    beat = AgentMessageModel.router_metadata[_BEAT_KEY].as_string()
    replies = session.execute(
        select(AgentMessageModel.created_at, beat).where(
            AgentMessageModel.conversation_id == conversation_id, beat.is_not(None)
        )
    )
    return min((at for at, value in replies if works_here or _is_fresh(value)), default=None)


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
    fresh = _is_fresh(beat)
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
    turns = [turn for turn in late_turns(conversation_id) if turn.homes]
    if not turns:
        return
    with Session(engine) as session:
        kept = set(
            session.scalars(
                select(AgentMessageModel.id).where(
                    AgentMessageModel.conversation_id == conversation_id,
                    # SQLite gives the id of a deleted reply to the message that the user sends again.
                    AgentMessageModel.role == "assistant",
                )
            )
        )
    for turn in turns:
        turn.drop(set(turn.homes.values()) - kept)
        if not turn.homes:
            turn.leave()


def author_mark(username: str) -> str:
    """Return the text that names a message's sender in the chat's stored rows.

    Args:
        username: The sender.

    Returns:
        A hash, because a removed editor's address must not stay in the owner's chat.
    """
    return hashlib.sha256(username.encode()).hexdigest()[:16]


def chat_writers(session: Session, chat: AgentConversationModel) -> set[str]:
    """Return the users who may write in a chat now.

    Args:
        session: The open session.
        chat: The chat.

    Returns:
        The owner and the editors.
    """
    editors = {
        grant.grantee_username for grant in list_grants(session, chat.id) if grant.role == ShareRole.editor.value
    }
    return {chat.username, *editors}


class OwnRow(NamedTuple):
    """The parts of a user's own chat row that a turn which Skynet starts by itself can read."""

    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None
    router_metadata: dict[str, Any]


def chat_rows(session: Session, conversation_id: str) -> Sequence[Any]:
    """Read a chat's rows with the parts that :func:`own_rows` needs.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        The rows in order. A late reply has its place before the newer message.
    """
    return session.execute(
        select(
            AgentMessageModel.id,
            AgentMessageModel.role,
            AgentMessageModel.content,
            AgentMessageModel.tool_calls,
            AgentMessageModel.router_metadata,
            AgentMessageModel.model,
        )
        .where(AgentMessageModel.conversation_id == conversation_id)
        .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
    ).all()


def own_rows(rows: Sequence[Any], username: str) -> list[OwnRow | None]:
    """Decide what of a chat belongs to a user: the one rule for all that is stored in it.

    A turn that Skynet starts by itself runs with one user's rights while nobody looks. It reads only
    what this returns. The message that started the work decides, not the call, its tool, its parent or
    its time: a subagent and all that it does stay on the row of that message's reply. A summary has an
    author of its own, because an editor can store one on the owner's message.

    Args:
        rows: The rows of :func:`chat_rows`.
        username: The user.

    Returns:
        One value for each row, ``None`` when it is not the user's. An unknown author is not the user,
        and metadata of a kind that ``ENTRY_KINDS`` does not name is left out.
    """
    own, mark = False, author_mark(username)
    found: list[OwnRow | None] = []
    for row in rows:
        metadata = row.router_metadata or {}
        signed = metadata.get(AUTHOR_KEY) == mark
        wrote = row.role == "user" and signed
        if metadata.get("steer"):
            # It belongs to its sender's running turn, whose place can be before the last message.
            mine = wrote
        else:
            if row.role == "user":
                own = wrote
            mine = signed if row.role != "user" and AUTHOR_KEY in metadata else own
        if not mine:
            found.append(None)
            continue
        kept = {
            key: value
            for key, value in metadata.items()
            if ENTRY_KINDS.get(key) == "row"
            or (ENTRY_KINDS.get(key) == "signed" and isinstance(value, dict) and value.get(AUTHOR_KEY) == mark)
        }
        found.append(OwnRow(row.role, row.content, row.tool_calls, kept))
    return found


def without_author(entry: Any) -> Any:
    """Return a stored summary without its author's mark, which stays on the server.

    Args:
        entry: The ``compaction`` entry of a row.

    Returns:
        A copy, or the value itself when it is no entry.
    """
    return {key: value for key, value in entry.items() if key != AUTHOR_KEY} if isinstance(entry, dict) else entry


def summary_author(rows: Sequence[Any], anchor: Any, username: str) -> str | None:
    """Return the author of a new summary of the rows before a message.

    Args:
        rows: The rows of :func:`chat_rows`.
        anchor: The first message that the summary does not cover.
        username: The user who makes the summary.

    Returns:
        The user's mark, or ``None`` when the summary can hold another or an unknown author's text. An
        earlier summary is part of the new one, also the one that the new one replaces.
    """
    for row, own in zip(rows, own_rows(rows, username), strict=True):
        if row.id == anchor.id:
            break
        if own is None or ("compaction" in (row.router_metadata or {}) and "compaction" not in own.router_metadata):
            return None
    replaced = (anchor.router_metadata or {}).get("compaction")
    mark = author_mark(username)
    return mark if not replaced or replaced.get(AUTHOR_KEY) == mark else None


def wake_permit(engine: Engine, conversation_id: str, owner: str, pending: set[str]) -> WakePermit:
    """Tell whether Skynet may start a turn by itself for the results of late subagents.

    Such a turn runs with the owner's rights and wallet while nobody looks, so none starts while another
    user can write, or after another user's message or late reply came after the owner's last message.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        owner: The user who started the subagents.
        pending: The ids of the calls whose results wait.

    Returns:
        ``start`` for a result of a turn that a message started, ``chained`` for results of turns that
        Skynet started itself, ``paused`` after ``MAX_CHAINED_WAKES`` of these since the last message,
        and ``refused`` when the chat is shared for writing, or the chat or the account is gone.
    """
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, conversation_id)
        if chat is None or chat_writers(session, chat) != {owner} or session.get(UserModel, owner) is None:
            return "refused"
        rows = chat_rows(session, conversation_id)
    own = own_rows(rows, owner)
    by_itself, chained, wrote = False, 0, 0
    asked: set[str] = set()
    for row, mine in zip(rows, own, strict=True):
        if mine is None:
            continue
        if mine.role != "user":
            if not by_itself:
                asked.update(str(call.get("id")) for call in mine.tool_calls or ())
        elif not mine.router_metadata.get("steer"):
            by_itself = mine.content == WAKE_MARK
            chained = chained + bool(mine.router_metadata.get(CHAINED_KEY)) if by_itself else 0
            if not by_itself:
                wrote = row.id
    # By id, not by place: a late reply has its place before the newer message.
    if any(row.id > wrote for row, mine in zip(rows, own, strict=True) if mine is None):
        return "refused"
    if pending & asked:
        return "start"
    return "chained" if chained < MAX_CHAINED_WAKES else "paused"


def show_paused(engine: Engine, conversation_id: str) -> None:
    """Say in the chat's last reply that Skynet starts no more turns before the next message.

    Args:
        engine: The chat database.
        conversation_id: The chat.
    """
    with Session(engine) as session:
        row = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        reply = session.scalar(
            select(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "assistant")
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
            .limit(1)
            .with_for_update()
        )
        if row is None or reply is None:
            return
        metadata = reply.router_metadata or {}
        notices = metadata.get("notices") or []
        if any(notice.get("kind") == PAUSED_NOTICE for notice in notices):
            return
        # No text: the app words it in the reader's language.
        notice = {"level": "warning", "kind": PAUSED_NOTICE, "message": "", "at": int(time.time() * 1000)}
        reply.router_metadata = cast(Any, {**metadata, "notices": [*notices, notice]})
        mark_changed(row)
        session.commit()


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
        # What a failed write still owes: the change mark, and the wake for the ends that it did not store.
        self._owes_change = False
        self._owes_wake = False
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

    def stored(self, homes: dict[str, int | None], calls: dict[str, dict[str, Any]]) -> None:
        """Say where the turn's reply is stored. Only the first call counts.

        Args:
            homes: The row that holds each call. A call without one is not stored.
            calls: The turn's calls by id, as they are now.
        """
        if self._stored.done():
            return
        still = set(self.open_ids())
        nested = nested_calls(calls.values(), still)
        group = {key: copy.deepcopy(call) for key, call in calls.items() if key in still or key in nested}
        for key in still & group.keys():
            group[key]["status"] = "running"
            for name in ("background", "result"):
                group[key]["payload"].pop(name, None)
        self._stored.set_result(_Reply(homes, group))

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
            homes, self._calls = await self._stored
            self._late.homes = {call_id: homes.get(call_id) for call_id in self._late.open}
            self._open = dict.fromkeys(self._late.open)
            # Nothing shows the work of a call without a row, so nothing pays for more of it.
            self._late.drop({None})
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
            # A subagent's report is paid work, so the chat must be able to store it.
            event = make_storable(event)
            self._fold(self._calls, event)
            call_id = str((event.get("data") or {}).get("id"))
            if event.get("event") == "tool_end" and call_id in self._open:
                await self._end(call_id)
            elif event.get("event") == SUBAGENT_WAITING_EVENT:
                # The row shows the wait, so an open chat reads it now and not at the next beat.
                await self._save(changed=True)

    async def _end(self, call_id: str) -> None:
        """Store and bill one ended subagent, and give its result to the main agent.

        Args:
            call_id: The subagent's call.
        """
        self._open.pop(call_id, None)
        for key, in_script in nested_calls(self._calls.values(), [call_id]).items():
            call = self._calls[key]
            if call.get("status") != "running":
                continue
            # A stopped subagent does not end its own open calls.
            call.update(status="error", endedAt=int(time.time() * 1000))
            if in_script and call.get("tool") != EXEC_COMMAND_TOOL:
                # A script and its calls did not fail, as in a turn that the user stopped.
                call.update(status="done", payload={**(call.get("payload") or {}), "stopped": True})
        saved = await self._save(changed=True)
        await self._bill(call_id, self._late.take_lms(call_id))
        payload = (self._calls.get(call_id) or {}).get("payload") or {}
        # After a Stop by the user nothing starts by itself. The main agent reads the end with the next message.
        if payload.get("uncollected") and not payload.get("stopped"):
            self._owes_wake = True
        if saved:
            self._wake_if_owed()

    def _wake_if_owed(self) -> None:
        """Wake the main agent for the stored ends. Before a write succeeds, the wake finds no result."""
        if self._owes_wake and self._late.homes:
            self._wake()
        self._owes_wake = False

    async def _save(self, *, changed: bool) -> bool:
        """Write the subagents' calls into the reply's rows; never raise.

        The next write, at the latest at the next beat, also does what a failed one owes.

        Args:
            changed: Whether open tabs read the chat again.

        Returns:
            Whether no write is owed.
        """
        homes = self._late.homes
        if not homes:
            return True
        self._owes_change = self._owes_change or changed
        rows = copy.deepcopy(rows_while_open(self._calls.values(), self._open))
        for message_id in {home for home in homes.values() if home is not None}:
            tops = [call_id for call_id, home in homes.items() if home == message_id]
            own = {*tops, *nested_calls(self._calls.values(), tops)}
            part = [row for row in rows if row["id"] in own]
            beat = beat_now(self._open.keys() & set(tops))
            try:
                kept = await asyncio.to_thread(self._write, message_id, part, beat, self._owes_change)
            except Exception:
                logger.exception("Failed to store the chat's late subagents")
                return False
            if not kept:
                # An edit, a regenerate or a delete took the reply, or the user lost the chat.
                self._late.drop({message_id})
        self._owes_change = False
        self._wake_if_owed()
        return True

    def _has_chat(self, session: Session, row: AgentConversationModel) -> bool:
        """Tell whether the user who started the subagents may still write in the chat.

        Args:
            session: The open session, which holds the chat's lock.
            row: The chat.

        Returns:
            False after the user's grant is removed or lowered, and after the user gave the chat away: a
            transfer keeps the old owner's environment out of the new owner's chat.
        """
        late = self._late
        if row.username == late.owner:
            return True
        return late.owner != late.chat_owner and may_continue(session, row, late.owner)

    def _write(self, message_id: int, rows: list[dict[str, Any]], beat: dict[str, str], changed: bool) -> bool:
        """Put calls into a stored reply. It runs in a thread.

        Args:
            message_id: The reply.
            rows: The calls, which replace the stored ones with the same id; new ones go last.
            beat: The reply's beat, or nothing when no subagent works.
            changed: Whether open tabs read the chat again.

        Returns:
            Whether the reply still exists and its user may still write in the chat.
        """
        with Session(self._engine) as session:
            # Locked like a turn's write, chat first, so the change time never falls behind a reply stored now.
            row = session.get(AgentConversationModel, self._late.conversation_id, with_for_update={"key_share": True})
            reply = session.get(AgentMessageModel, message_id, with_for_update=True)
            new = {call["id"]: call for call in rows}
            # SQLite gives a deleted reply's id to a new one, which holds none of these calls.
            if row is None or reply is None or not any(call.get("id") in new for call in reply.tool_calls or []):
                return False
            if not self._has_chat(session, row):
                return False
            stored = {call.get("id") for call in reply.tool_calls or []}
            for call in fold_calls(session, self._late.conversation_id, rows):
                if call.get("tool") == RUN_CODE_TOOL and call["id"] in stored:
                    # Only its first write had the record of its changes, and an ended script stays as it is.
                    del new[call["id"]]
                else:
                    new[call["id"]] = call
            calls = [new.pop(call.get("id"), call) for call in reply.tool_calls or []]
            reply.tool_calls = cast(Any, [*calls, *new.values()])
            metadata = {key: value for key, value in (reply.router_metadata or {}).items() if key != _BEAT_KEY}
            reply.router_metadata = cast(Any, {**metadata, **beat} or None)
            if changed:
                mark_changed(row)
            session.commit()
        return True
