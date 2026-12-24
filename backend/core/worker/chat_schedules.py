"""The schedules of agent chats: their limits, run times, claims and results.

A schedule repeats a prompt at an interval, by a calendar rule or at a pace
the agent chooses, or runs it once. Everything here works on the stored row
and takes the time as an argument; :mod:`core.worker.chat_schedule_runner`
runs the turns.

A run spends the user's money while nobody watches, so each rule below errs on
the side of not running. A claim only reserves a due schedule for one worker.
The start, one conditional write right before the turn, takes the slot and
counts the run. So a claim that never started costs nothing and is free again,
and a crash can lose a started run but never repeats it. What a lost run cost
is unknown until its worker reports it; that is a state, never an amount.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from ..service_gateway.agents.background_calls import as_utc
from ..storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    ChatScheduleModel,
    ChatShareGrantModel,
    UserModel,
)
from .continuous_schedule import ScheduleRule, next_runs

KIND_INTERVAL = "interval"
KIND_CALENDAR = "calendar"
KIND_SELF_PACED = "self_paced"
KIND_ONCE = "once"
TARGET_CHAT = "chat"
TARGET_NEW_CHAT = "new_chat"

ACTIVE = "active"
PAUSED = "paused"
ENDED = "ended"

MIN_INTERVAL = timedelta(minutes=1)
MAX_INTERVAL = timedelta(days=30)
MIN_WAIT = timedelta(minutes=1)
MAX_WAIT = timedelta(hours=1)
MAX_ONCE_AHEAD = timedelta(days=366)
DEFAULT_MAX_RUNS = 100
DEFAULT_LOOP_LIFE = timedelta(days=7)
DEFAULT_CALENDAR_LIFE = timedelta(days=30)
# A calendar rule whose first slot is later than that ends this long after it, or just
# before its second slot when that comes first: the slot, or its catch-up after a
# restart, still runs, and no second one does.
CALENDAR_FIRST_RUN_ROOM = timedelta(days=1)
DEFAULT_DAILY_LIMIT_CENTS = 500
MAX_ACTIVE_PER_CHAT = 5
MAX_ACTIVE_PER_USER = 20
MAX_FAILURES = 3
LEASE = timedelta(seconds=120)
# A provider quota or an empty wallet rarely changes within minutes.
LIMIT_WAIT = timedelta(hours=1)
BUSY_WAIT = timedelta(minutes=1)
MAX_PROMPT_CHARS = 8_000
MAX_TITLE_CHARS = 120
_MAX_ERROR_CHARS = 300

# From the narrowest to the widest; a schedule may only move to the left.
_TRUST_ORDER = ("supervised", "auto_accept_edits", "auto", "full_access")

Outcome = Literal["ok", "failed", "interrupted", "busy", "usage_limit", "balance", "stopped"]


class ScheduleRefusedError(ValueError):
    """A schedule change that a limit or a rule does not allow.

    ``code`` is the suffix of the ``agent.schedule.*`` error code of the API.
    """

    def __init__(self, code: str, message: str) -> None:
        """Keep the code beside the message.

        Args:
            code: ``not_found``, ``invalid``, ``too_many``, ``finished`` or ``shared``.
            message: What the agent reads.
        """
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class NewSchedule:
    """What a request asks for; :func:`create_schedule` checks it and applies the limits."""

    title: str
    prompt: str
    kind: str
    trust_mode: str
    target: str = TARGET_CHAT
    interval: timedelta | None = None
    rule: ScheduleRule | None = None
    first_at: datetime | None = None
    timezone: str = "UTC"
    model: str | None = None
    reasoning_effort: str | None = None
    locale: str | None = None
    max_runs: int | None = None
    ends_at: datetime | None = None
    daily_limit_cents: int | None = None


@dataclass(frozen=True)
class ClaimedRun:
    """One claimed run, as the turn needs it."""

    schedule_id: str
    token: str
    username: str
    home_conversation_id: str
    title: str
    prompt: str
    kind: str
    target: str
    model: str | None
    reasoning_effort: str | None
    trust_mode: str
    locale: str | None
    timezone: str
    run_number: int
    max_runs: int | None

    @property
    def conversation_id(self) -> str | None:
        """Return the chat the run continues, or ``None`` when it opens a new one."""
        return self.home_conversation_id if self.target == TARGET_CHAT else None


@dataclass
class RunResult:
    """What a run ended with; the turn fills it while it streams."""

    outcome: Outcome = "failed"
    error: str | None = None
    cents: float = 0.0
    needs_user: bool = False
    conversation_id: str | None = None

    def end(self, outcome: Outcome, error: str | None = None) -> None:
        """Store how the run ended, unless its reply was already complete.

        A turn still streams labels and costs after its reply. A cut there must
        not make a finished run look unfinished: a resume would pay for it again.

        Args:
            outcome: How it ended.
            error: Why, for a failure.
        """
        if self.outcome != "ok":
            self.outcome, self.error = outcome, error


def valid_timezone(name: str | None) -> str:
    """Return a zone name this server knows.

    Args:
        name: An IANA name from the browser, or ``None``.

    Returns:
        The name, or ``UTC`` for a missing or unknown one.
    """
    try:
        return ZoneInfo(name).key if name else "UTC"
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return "UTC"


def is_running(row: ChatScheduleModel, now: datetime) -> bool:
    """Tell whether a run of the schedule holds a live lease.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        True while a run goes on.
    """
    return row.lease_token is not None and row.lease_until is not None and as_utc(row.lease_until) > now


def _next_slot(row: ChatScheduleModel, after: datetime) -> datetime | None:
    """Return the schedule's next run time after ``after``, whatever slots passed before.

    Args:
        row: The schedule.
        after: The time the slot must be later than.

    Returns:
        The slot; the longest wait for a self-paced loop, whose own turn may set an
        earlier time; ``None`` for a single run or a rule with no later slot.
    """
    if row.kind == KIND_INTERVAL and row.interval_seconds:
        anchor = as_utc(row.anchor_at)
        steps = max(0, int((after - anchor).total_seconds() // row.interval_seconds))
        return anchor + timedelta(seconds=row.interval_seconds * (steps + 1))
    if row.kind == KIND_CALENDAR:
        found = next_runs(ScheduleRule.model_validate(row.rule), after, anchor=as_utc(row.anchor_at))
        return found[0] if found else None
    if row.kind == KIND_SELF_PACED:
        return after + MAX_WAIT
    return None


def _local_day(row: ChatScheduleModel, now: datetime) -> str:
    """Return today's date in the schedule's time zone.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        ``YYYY-MM-DD``.
    """
    return now.astimezone(ZoneInfo(row.timezone)).date().isoformat()


def spent_today(row: ChatScheduleModel, now: datetime) -> float:
    """Return what the schedule's runs cost today, in its time zone.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        Cents.
    """
    return row.spent_cents if row.spent_day == _local_day(row, now) else 0.0


def _next_midnight(row: ChatScheduleModel, now: datetime) -> datetime:
    """Return the start of the next day in the schedule's time zone.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        The time in UTC.
    """
    zone = ZoneInfo(row.timezone)
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(), tzinfo=zone).astimezone(UTC)


def _hold(row: ChatScheduleModel, now: datetime) -> bool:
    """Move the next run to the next day when the schedule may spend no more today.

    That is so when its known cost reached the daily limit, or when a lost run of
    today has no known cost: any amount could be over the limit. A higher limit
    does not change the second case; without a limit there is nothing to protect.
    A single run repeats only when the user resumes it, so a lost run never holds it.

    Every change of the money, the limit or the next time calls this, and so does the
    claim. So the card shows the time at which the claim really lets the schedule run.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        Whether it moved the next run.
    """
    # Without a next run there is nothing to move, for example while a single run goes on.
    if row.daily_limit_cents is None or row.next_at is None:
        return False
    if row.kind != KIND_ONCE and row.unknown_day == _local_day(row, now):
        reason = "cost_unknown"
    elif spent_today(row, now) >= row.daily_limit_cents:
        reason = "daily_limit"
    else:
        return False
    midnight = _next_midnight(row, now)
    if as_utc(row.next_at) >= midnight:
        return False
    # One second before midnight, so a slot at midnight itself still counts.
    slot = _next_slot(row, midnight - timedelta(seconds=1)) if row.kind in (KIND_INTERVAL, KIND_CALENDAR) else None
    row.next_at = slot or midnight
    row.reason = reason
    _end_if_used_up(row, now)
    return True


def _check_hold(row: ChatScheduleModel, now: datetime) -> None:
    """Hold or free an active schedule after its limit or its known cost changed.

    A freed single run keeps its chosen time. A freed self-paced loop runs soon, like
    after a resume, because the wait that its own turn chose is gone.

    Args:
        row: The schedule.
        now: The current time.
    """
    if row.status != ACTIVE:
        return
    # A held run whose new day already came is due; a new time would skip it.
    if row.reason in ("daily_limit", "cost_unknown") and row.next_at is not None and as_utc(row.next_at) > now:
        row.reason = None
        if row.kind == KIND_ONCE:
            row.next_at = max(as_utc(row.anchor_at), now + MIN_WAIT)
        else:
            row.next_at = now + MIN_WAIT if row.kind == KIND_SELF_PACED else _next_slot(row, now)
    _hold(row, now)


def _end(row: ChatScheduleModel, reason: str) -> None:
    """End the schedule.

    Args:
        row: The schedule.
        reason: Why.
    """
    row.status = ENDED
    row.reason = reason
    row.next_at = None


def _pause(row: ChatScheduleModel, reason: str) -> None:
    """Pause the schedule.

    Args:
        row: The schedule.
        reason: Why.
    """
    row.status = PAUSED
    row.reason = reason
    row.next_at = None


def _end_if_used_up(row: ChatScheduleModel, now: datetime) -> bool:
    """End an active schedule that has no run left.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        Whether it ended.
    """
    if row.max_runs is not None and row.run_count >= row.max_runs:
        _end(row, "max_runs")
    elif row.ends_at is not None and (
        now >= as_utc(row.ends_at) or (row.next_at and as_utc(row.next_at) > as_utc(row.ends_at))
    ):
        _end(row, "end_date")
    elif row.next_at is None:
        _end(row, "done")
    return row.status == ENDED


def _has_editor(session: Session, conversation_id: str) -> bool:
    """Tell whether another person may write in the chat.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        True while an editor grant exists.
    """
    grant = select(ChatShareGrantModel.grantee_username).where(
        ChatShareGrantModel.conversation_id == conversation_id, ChatShareGrantModel.role == "editor"
    )
    return session.scalar(grant.limit(1)) is not None


def _check_not_shared(session: Session, conversation_id: str) -> None:
    """Refuse an active schedule on a chat in which another person may write.

    Args:
        session: The open session.
        conversation_id: The home chat.

    Raises:
        ScheduleRefusedError: While the chat has an editor.
    """
    if _has_editor(session, conversation_id):
        raise ScheduleRefusedError(
            "shared", "Another person can write in this chat, so nothing runs in it while the user is away."
        )


def pause_shared_schedules(session: Session, conversation_id: str, now: datetime) -> None:
    """Pause every schedule of a chat that gets an editor or a new owner.

    An unattended turn reads the whole chat with its owner's rights. The owner
    resumes the schedules after they looked at the chat; a removed editor or a
    chat that comes back does not start them again.

    Args:
        session: The open session; the caller commits.
        conversation_id: The chat.
        now: The current time.
    """
    rows = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.conversation_id == conversation_id, ChatScheduleModel.status == ACTIVE)
        .order_by(ChatScheduleModel.id)
        .with_for_update()
    )
    for row in rows:
        _pause(row, "shared")
        row.updated_at = now


def wider_mode(mode: str, than: str) -> bool:
    """Compare two permission modes; an unknown one counts as the widest.

    Args:
        mode: The mode to judge.
        than: The mode to compare with.

    Returns:
        Whether ``mode`` allows more than ``than``.
    """
    order = {name: place for place, name in enumerate(_TRUST_ORDER)}
    return order.get(mode, len(order)) > order.get(than, -1)


def _check_active_count(session: Session, username: str, conversation_id: str) -> None:
    """Refuse one more active schedule over the limits.

    Args:
        session: The open session.
        username: The account.
        conversation_id: The home chat.

    Raises:
        ScheduleRefusedError: At the chat's or the account's limit.
    """
    # Two chats, or two resumes in one chat, share no other row: this lock makes their counts see each other.
    session.execute(select(UserModel.email).where(UserModel.email == username).with_for_update(key_share=True))
    active = select(func.count()).where(ChatScheduleModel.username == username, ChatScheduleModel.status == ACTIVE)
    if (session.scalar(active) or 0) >= MAX_ACTIVE_PER_USER:
        raise ScheduleRefusedError("too_many", f"The user already has {MAX_ACTIVE_PER_USER} active schedules.")
    in_chat = active.where(ChatScheduleModel.conversation_id == conversation_id)
    if (session.scalar(in_chat) or 0) >= MAX_ACTIVE_PER_CHAT:
        raise ScheduleRefusedError("too_many", f"This chat already has {MAX_ACTIVE_PER_CHAT} active schedules.")


def _check_interval(interval: timedelta | None) -> int:
    """Check a loop's interval.

    Args:
        interval: The time between two runs.

    Returns:
        The interval in seconds.

    Raises:
        ScheduleRefusedError: When it is missing, too short or too long.
    """
    if interval is None or not MIN_INTERVAL <= interval <= MAX_INTERVAL:
        raise ScheduleRefusedError("invalid", "The interval must be from 1 minute to 30 days.")
    return int(interval.total_seconds())


def _check_first_run(kind: str, first_at: datetime | None, now: datetime) -> datetime:
    """Check the time that a single run or a self-paced loop starts at.

    Args:
        kind: ``once`` or ``self_paced``.
        first_at: The asked time.
        now: The current time.

    Returns:
        The time.

    Raises:
        ScheduleRefusedError: When it is missing, past or too far away.
    """
    longest = MAX_ONCE_AHEAD if kind == KIND_ONCE else MAX_WAIT
    if first_at is None and kind == KIND_SELF_PACED:
        return now + MIN_WAIT
    if first_at is None or not now < first_at <= now + longest:
        raise ScheduleRefusedError(
            "invalid",
            "The run time must be in the future and at most a year ahead."
            if kind == KIND_ONCE
            else "A self-paced loop must start within 1 hour.",
        )
    return first_at


def create_schedule(
    session: Session, username: str, conversation_id: str, new: NewSchedule, now: datetime
) -> ChatScheduleModel:
    """Store a schedule on the user's own chat, with an end and a daily limit.

    Asked limits only make the defaults smaller: a larger one is the user's
    to set, on the card.

    Args:
        session: The open session; the caller commits.
        username: The account that asks and pays.
        conversation_id: The home chat.
        new: What to store.
        now: The current time.

    Returns:
        The new row.

    Raises:
        ScheduleRefusedError: When the chat is not the user's own or has an editor, a limit is reached or a value
            is not valid.
    """
    # The row lock makes two creations of one chat count each other.
    chat = session.scalars(
        select(AgentConversationModel).where(AgentConversationModel.id == conversation_id).with_for_update()
    ).first()
    if chat is None or chat.username != username:
        raise ScheduleRefusedError("not_found", "This chat is not saved in the user's account.")
    _check_not_shared(session, conversation_id)
    _check_active_count(session, username, conversation_id)
    title, prompt = " ".join(new.title.split())[:MAX_TITLE_CHARS], new.prompt.strip()
    if not title or not prompt or len(prompt) > MAX_PROMPT_CHARS:
        raise ScheduleRefusedError("invalid", f"Give a title, and a prompt of at most {MAX_PROMPT_CHARS} characters.")
    if new.target not in (TARGET_CHAT, TARGET_NEW_CHAT):
        raise ScheduleRefusedError("invalid", "The target must be chat or new_chat.")
    row = ChatScheduleModel(
        id=str(uuid4()),
        username=username,
        conversation_id=conversation_id,
        title=title,
        prompt=prompt,
        kind=new.kind,
        target=new.target,
        timezone=new.rule.timezone if new.rule else valid_timezone(new.timezone),
        model=new.model,
        reasoning_effort=new.reasoning_effort,
        trust_mode=new.trust_mode,
        locale=new.locale,
        status=ACTIVE,
        anchor_at=now,
        run_count=0,
        spent_cents=0.0,
        total_cents=0.0,
        failure_streak=0,
        needs_user=False,
        stop_requested=False,
        created_at=now,
        updated_at=now,
    )
    if new.kind == KIND_INTERVAL:
        row.interval_seconds = _check_interval(new.interval)
        row.next_at = _next_slot(row, now)
    elif new.kind == KIND_CALENDAR and new.rule is not None:
        row.rule = new.rule.model_dump()
        row.next_at = _next_slot(row, now)
    elif new.kind in (KIND_ONCE, KIND_SELF_PACED):
        row.next_at = _check_first_run(new.kind, new.first_at, now)
    else:
        raise ScheduleRefusedError("invalid", "Give an interval, a calendar rule, a run time or a self-paced loop.")
    if new.kind == KIND_ONCE:
        row.max_runs = 1
        row.anchor_at = cast(datetime, row.next_at)
    else:
        last_end = now + DEFAULT_LOOP_LIFE
        if new.kind == KIND_CALENDAR:
            last_end = now + DEFAULT_CALENDAR_LIFE
            if row.next_at is not None:
                first_end = row.next_at + CALENDAR_FIRST_RUN_ROOM
                second = _next_slot(row, row.next_at)
                if second is not None:
                    first_end = min(first_end, second - timedelta(seconds=1))
                last_end = max(last_end, first_end)
        row.max_runs = min(new.max_runs or DEFAULT_MAX_RUNS, DEFAULT_MAX_RUNS)
        row.ends_at = min(new.ends_at or last_end, last_end)
    row.daily_limit_cents = min(new.daily_limit_cents or DEFAULT_DAILY_LIMIT_CENTS, DEFAULT_DAILY_LIMIT_CENTS)
    if min(new.max_runs or 1, new.daily_limit_cents or 1) < 1:
        raise ScheduleRefusedError("invalid", "The number of runs and the daily limit must be above zero.")
    if row.next_at is None or (row.ends_at is not None and row.next_at > row.ends_at):
        raise ScheduleRefusedError(
            "invalid",
            "The first run is after the end of the schedule. Give a later end or an earlier first run."
            if new.kind != KIND_ONCE
            else "The run time is not valid.",
        )
    session.add(row)
    session.flush()
    return row


def owned_schedule(session: Session, username: str, schedule_id: str) -> ChatScheduleModel:
    """Load one of the user's schedules, locked for a change.

    Args:
        session: The open session.
        username: The account.
        schedule_id: The schedule.

    Returns:
        The row.

    Raises:
        ScheduleRefusedError: When it does not exist or is another user's; the two look the same.
    """
    row = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.id == schedule_id, ChatScheduleModel.username == username)
        .with_for_update()
    ).first()
    if row is None:
        raise ScheduleRefusedError("not_found", "There is no schedule with this id.")
    return row


def list_schedules(session: Session, username: str, conversation_id: str | None = None) -> list[ChatScheduleModel]:
    """List the user's schedules, the newest first.

    Args:
        session: The open session.
        username: The account.
        conversation_id: Only this home chat's schedules, when given.

    Returns:
        The rows.
    """
    query = select(ChatScheduleModel).where(ChatScheduleModel.username == username)
    if conversation_id is not None:
        query = query.where(ChatScheduleModel.conversation_id == conversation_id)
    return list(session.scalars(query.order_by(ChatScheduleModel.created_at.desc()).limit(200)))


def lock_chats(session: Session, *where: ColumnElement[bool]) -> dict[str, str]:
    """Lock chats that a transaction deletes, before it touches their schedules.

    Args:
        session: The open session.
        *where: Which chats.

    Returns:
        The owner of each locked chat by its id, read after the wait: another transaction may have
        deleted a chat or given it to another owner.
    """
    # One lock order everywhere, or two transactions wait on each other: first the chat rows, in id order,
    # then the schedule rows, in id order, then the sharing rows. A transaction that writes a schedule row once
    # needs no chat lock, and must not take one after it. A second write of the same row makes PostgreSQL check
    # the foreign key, which locks the chat: such a transaction calls :func:`_keep_chat` first.
    rows = session.execute(
        select(AgentConversationModel.id, AgentConversationModel.username)
        .where(*where)
        .order_by(AgentConversationModel.id)
        .with_for_update()
    )
    return {row.id: row.username for row in rows}


def _keep_chat(session: Session, schedule_id: str) -> None:
    """Hold off a delete of a schedule's chat, before a transaction that writes the schedule twice.

    Turns and sharing changes of the chat go on. After a wait for a delete, the schedule is gone too.

    Args:
        session: The open session.
        schedule_id: The schedule.
    """
    session.execute(
        select(AgentConversationModel.id)
        .join(ChatScheduleModel, ChatScheduleModel.conversation_id == AgentConversationModel.id)
        .where(ChatScheduleModel.id == schedule_id)
        .with_for_update(read=True, key_share=True, of=AgentConversationModel)
    )


def delete_chat_schedules(session: Session, conversation_ids: list[str], username: str | None = None) -> int:
    """Delete the schedules of chats the user deletes; a running turn then loses its lease and stops.

    The foreign key does the same on PostgreSQL; the SQLite of the tests does not enforce it.
    The caller holds :func:`lock_chats`.

    Args:
        session: The open session.
        conversation_ids: The deleted chats.
        username: An account that goes too: its schedules in the chats of other owners also go, and those chats
            stay unlocked.

    Returns:
        The number of deleted schedules.
    """
    which = ChatScheduleModel.conversation_id.in_(conversation_ids)
    if username is not None:
        # A chat that is newer than the caller's lock stays out: its schedules go with it.
        own_chats = select(AgentConversationModel.id).where(AgentConversationModel.username == username)
        which = or_(
            which, (ChatScheduleModel.username == username) & ChatScheduleModel.conversation_id.not_in(own_chats)
        )
    ids = session.scalars(
        select(ChatScheduleModel.id).where(which).order_by(ChatScheduleModel.id).with_for_update()
    ).all()
    session.execute(delete(ChatScheduleModel).where(ChatScheduleModel.id.in_(ids)))
    return len(ids)


def schedule_marks(session: Session, conversation_ids: list[str]) -> dict[str, Literal["active", "needs_user"]]:
    """Read the chat list's schedule marks.

    Args:
        session: The open session.
        conversation_ids: The chats of the page.

    Returns:
        The mark of each chat with an active schedule or one that waits for the user.
    """
    marks: dict[str, Literal["active", "needs_user"]] = {}
    rows = session.execute(
        select(
            ChatScheduleModel.conversation_id,
            ChatScheduleModel.status,
            ChatScheduleModel.reason,
            ChatScheduleModel.needs_user,
        )
        .join(AgentConversationModel, AgentConversationModel.id == ChatScheduleModel.conversation_id)
        .where(
            ChatScheduleModel.conversation_id.in_(conversation_ids),
            ChatScheduleModel.username == AgentConversationModel.username,
        )
    )
    for conversation_id, status, reason, needs_user in rows:
        if needs_user or (status == PAUSED and reason != "user"):
            marks[conversation_id] = "needs_user"
        elif status == ACTIVE:
            marks.setdefault(conversation_id, "active")
    return marks


def pause_schedule(row: ChatScheduleModel, now: datetime) -> None:
    """Pause at the user's request; a run that goes on finishes.

    Args:
        row: The schedule.
        now: The current time.
    """
    if row.status == ACTIVE:
        _pause(row, "user")
        row.updated_at = now


def resume_schedule(session: Session, row: ChatScheduleModel, now: datetime) -> None:
    """Start a paused or stopped schedule again, from the next slot after now.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.

    Raises:
        ScheduleRefusedError: When the chat has an editor, its end or its number of runs is reached, or too many
            schedules are active.
    """
    if row.status == ACTIVE:
        return
    if row.stop_requested:
        raise ScheduleRefusedError("invalid", "The run still stops. Try again in a moment.")
    _check_not_shared(session, row.conversation_id)
    _check_active_count(session, row.username, row.conversation_id)
    if row.kind == KIND_ONCE:
        # A waiting run keeps its time; one that was lost or cut starts again soon, once.
        if row.reason == "done":
            raise ScheduleRefusedError("finished", "The run is done. Create a new schedule for another run.")
        if not is_running(row, now):
            # A run that still goes on keeps its count, so nothing can plan a second one beside it.
            row.run_count = 0
        next_at: datetime | None = max(as_utc(row.anchor_at), now + MIN_WAIT)
    else:
        next_at = now + MIN_WAIT if row.kind == KIND_SELF_PACED else _next_slot(row, now)
    if (
        next_at is None
        or (row.max_runs is not None and row.run_count >= row.max_runs and row.kind != KIND_ONCE)
        or (row.ends_at is not None and next_at > as_utc(row.ends_at))
    ):
        raise ScheduleRefusedError(
            "finished", "The schedule reached its end. The user can set a later end on its card."
        )
    row.status = ACTIVE
    row.reason = None
    row.next_at = next_at
    row.failure_streak = 0
    row.last_error = None
    row.needs_user = False
    _hold(row, now)
    row.updated_at = now


def stop_schedule(row: ChatScheduleModel, now: datetime) -> None:
    """End the schedule and ask its running turn to stop.

    Args:
        row: The schedule.
        now: The current time.
    """
    if row.status != ENDED:
        _end(row, "stopped")
    row.stop_requested = is_running(row, now)
    row.updated_at = now


def set_limits(row: ChatScheduleModel, changes: dict[str, Any], now: datetime) -> None:
    """Apply the user's own change of the end and the limits.

    Args:
        row: The schedule.
        changes: ``max_runs``, ``ends_at`` and ``daily_limit_cents``; ``None`` removes one.
        now: The current time.

    Raises:
        ScheduleRefusedError: When the new end is already reached.
    """
    if row.kind == KIND_ONCE:
        changes = {key: value for key, value in changes.items() if key == "daily_limit_cents"}
    for key, value in changes.items():
        setattr(row, key, value)
    if (row.max_runs is not None and row.max_runs <= row.run_count and row.kind != KIND_ONCE) or (
        "ends_at" in changes and row.ends_at is not None and as_utc(row.ends_at) <= now
    ):
        raise ScheduleRefusedError("invalid", "This end is already reached.")
    if row.status == ACTIVE:
        _check_hold(row, now)
        # A single run counts from its start, so its count says nothing about its end.
        if row.kind != KIND_ONCE:
            _end_if_used_up(row, now)
    row.updated_at = now


def change_timing(
    row: ChatScheduleModel,
    now: datetime,
    *,
    interval: timedelta | None = None,
    rule: ScheduleRule | None = None,
    run_at: datetime | None = None,
) -> None:
    """Change when an existing schedule runs, within its kind or between interval and calendar.

    Args:
        row: The schedule.
        now: The current time.
        interval: The new time between runs.
        rule: The new calendar rule.
        run_at: The new time of a single run.

    Raises:
        ScheduleRefusedError: When the change does not fit the schedule.
    """
    if (run_at is not None) != (row.kind == KIND_ONCE) or (interval is not None and rule is not None):
        raise ScheduleRefusedError("invalid", "This timing does not fit the schedule. Create a new schedule instead.")
    if run_at is not None:
        slot: datetime | None = _check_first_run(KIND_ONCE, run_at, now)
        if row.run_count:
            raise ScheduleRefusedError("finished", "The run is done. Create a new schedule for another run.")
        row.anchor_at = run_at
    else:
        row.kind = KIND_INTERVAL if interval is not None else KIND_CALENDAR
        row.interval_seconds = _check_interval(interval) if interval is not None else None
        row.rule = rule.model_dump() if rule is not None else None
        # The new zone may call this moment another day; the money of today moves along.
        spent, unknown = spent_today(row, now), row.unknown_day == _local_day(row, now)
        row.timezone = rule.timezone if rule is not None else row.timezone
        today = now.astimezone(ZoneInfo(row.timezone)).date()
        row.spent_cents, row.spent_day = spent, today.isoformat()
        if row.unknown_day is not None:
            # An older unknown cost must not become today's in a zone further west.
            row.unknown_day = (today if unknown else today - timedelta(days=1)).isoformat()
        row.anchor_at = now
        slot = _next_slot(row, now)
    if slot is None or (row.ends_at is not None and slot > as_utc(row.ends_at)):
        raise ScheduleRefusedError("invalid", "The next run is after the end of the schedule.")
    if row.status == ACTIVE:
        row.next_at = slot
        row.reason = None
        _hold(row, now)
    row.updated_at = now


def set_next_run(session: Session, claimed_token: str, schedule_id: str, wait: timedelta, now: datetime) -> datetime:
    """Set the next time of a self-paced loop, from its own running turn.

    Args:
        session: The open session; the caller commits.
        claimed_token: The running turn's lease.
        schedule_id: The schedule.
        wait: The asked wait, moved into the allowed range.
        now: The current time.

    Returns:
        The next run time.

    Raises:
        ScheduleRefusedError: When the turn does not hold the loop, or the loop is not self-paced.
    """
    row = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.id == schedule_id, ChatScheduleModel.lease_token == claimed_token)
        .with_for_update()
    ).first()
    if row is None or row.status != ACTIVE or row.kind != KIND_SELF_PACED:
        raise ScheduleRefusedError("invalid", "The time of this schedule is fixed.")
    next_at = now + min(max(wait, MIN_WAIT), MAX_WAIT)
    row.next_at, row.reason = next_at, None
    # The user may have lowered the limit while this turn goes on.
    _hold(row, now)
    row.updated_at = now
    return as_utc(row.next_at) if row.next_at is not None else next_at


def end_own_schedule(session: Session, claimed_token: str, schedule_id: str, now: datetime) -> None:
    """End a schedule from its own running turn, when its goal is reached.

    Args:
        session: The open session; the caller commits.
        claimed_token: The running turn's lease.
        schedule_id: The schedule.
        now: The current time.

    Raises:
        ScheduleRefusedError: When the turn does not hold the schedule.
    """
    row = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.id == schedule_id, ChatScheduleModel.lease_token == claimed_token)
        .with_for_update()
    ).first()
    if row is None:
        raise ScheduleRefusedError("not_found", "This run no longer holds the schedule.")
    if row.status != ENDED:
        _end(row, "done")
        row.updated_at = now


def note_user_turn(session: Session, username: str, conversation_id: str, trust_mode: str) -> None:
    """Apply the user's own message to the chat's schedules: they saw the chat, and its mode may be narrower.

    Args:
        session: The open session; the caller commits.
        username: The account that sent the message.
        conversation_id: The chat.
        trust_mode: The message's permission mode.
    """
    # Locked, so a schedule that its card deletes at this moment is not in the list and never fails the user's turn.
    rows = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.conversation_id == conversation_id, ChatScheduleModel.username == username)
        .order_by(ChatScheduleModel.id)
        .with_for_update()
    )
    for row in rows:
        row.needs_user = False
        if trust_mode in _TRUST_ORDER and _TRUST_ORDER.index(trust_mode) < _TRUST_ORDER.index(row.trust_mode):
            row.trust_mode = trust_mode


def chat_has_run(session: Session, conversation_id: str, now: datetime) -> bool:
    """Tell whether a scheduled run works in the chat now, as its home chat or as the new chat of the run.

    Args:
        session: The open session.
        conversation_id: The chat.
        now: The current time.

    Returns:
        True while such a run holds a live lease.
    """
    owner = select(AgentConversationModel.username).where(AgentConversationModel.id == conversation_id)
    leased = session.execute(
        select(ChatScheduleModel.id, ChatScheduleModel.conversation_id, ChatScheduleModel.target).where(
            or_(
                ChatScheduleModel.conversation_id == conversation_id,
                ChatScheduleModel.username == owner.scalar_subquery(),
            ),
            ChatScheduleModel.lease_token.is_not(None),
            ChatScheduleModel.lease_until > now,
        )
    ).all()
    if any(row.target == TARGET_CHAT and row.conversation_id == conversation_id for row in leased):
        return True
    in_new_chats = {row.id for row in leased if row.target != TARGET_CHAT}
    if not in_new_chats:
        return False
    # The schedule stores a run's new chat only when the run ends. Until then the chat's own newest turn names it.
    metas = session.scalars(
        select(AgentMessageModel.router_metadata)
        .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "user")
        .order_by(AgentMessageModel.id.desc())
    )
    newest: dict[str, Any] = next((meta or {} for meta in metas if not (meta or {}).get("steer")), {})
    return (newest.get("scheduled") or {}).get("id") in in_new_chats


def due_schedules(session: Session, now: datetime, limit: int) -> list[str]:
    """List the schedules to look at now: due ones, and ones whose run lost its lease.

    Args:
        session: The open session.
        now: The current time.
        limit: The most ids to return.

    Returns:
        The ids, the longest overdue first.
    """
    return list(
        session.scalars(
            select(ChatScheduleModel.id)
            .where(
                or_(
                    (ChatScheduleModel.status == ACTIVE)
                    & (ChatScheduleModel.next_at <= now)
                    & ChatScheduleModel.lease_token.is_(None),
                    ChatScheduleModel.lease_until <= now,
                )
            )
            .order_by(ChatScheduleModel.next_at)
            .limit(limit)
        )
    )


def _add_cost(row: ChatScheduleModel, cents: float, now: datetime) -> None:
    """Count a run's cost toward the day and the total.

    Args:
        row: The schedule.
        cents: The cost.
        now: The current time.
    """
    row.spent_cents = spent_today(row, now) + cents
    row.spent_day = _local_day(row, now)
    row.total_cents += cents


def _free_lost_run(row: ChatScheduleModel, token: str, last_sign: datetime, now: datetime) -> None:
    """Count a run whose process went away as one failure, and never run its slot again.

    Args:
        row: The schedule with an expired lease.
        token: The lost run's lease; its late result clears the unknown cost.
        last_sign: When the run last started or renewed its lease.
        now: The current time.
    """
    _settle_row(row, RunResult(outcome="failed", error="interrupted"), now)
    row.unknown_day, row.unknown_token = _local_day(row, last_sign), token
    if row.status == ACTIVE:
        _hold(row, now)


def _free_claim(row: ChatScheduleModel, now: datetime) -> None:
    """Give a claim back whose turn never began: its slot is due again and nothing counts.

    Args:
        row: The claimed schedule.
        now: The current time.
    """
    if row.started_at is not None:
        row.run_count = max(0, row.run_count - 1)
        if row.status == ACTIVE:
            row.next_at = now
            _hold(row, now)
    row.lease_token = None
    row.lease_until = None
    row.started_at = None
    row.stop_requested = False
    row.updated_at = now


def claim_run(
    session: Session, schedule_id: str, now: datetime, chat_busy: Callable[[AgentConversationModel], bool]
) -> ClaimedRun | None:
    """Take one due run, or move the schedule on when it may not run now.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        now: The current time.
        chat_busy: Tells whether a turn of a chat may still run.

    Returns:
        The run, or ``None`` when there is nothing to start.
    """
    _keep_chat(session, schedule_id)
    row = session.get(ChatScheduleModel, schedule_id)
    if row is None:
        return None
    seen_token, seen_next, seen_until = row.lease_token, row.next_at, row.lease_until
    seen_start = row.started_at
    # The conditional write is the claim: two workers that read the same row cannot both match it.
    token = str(uuid4())
    claim = (
        update(ChatScheduleModel)
        .where(
            ChatScheduleModel.id == schedule_id,
            ChatScheduleModel.lease_token == seen_token
            if seen_token is not None
            else ChatScheduleModel.lease_token.is_(None),
            ChatScheduleModel.lease_until <= now if seen_token is not None else ChatScheduleModel.next_at <= now,
            ChatScheduleModel.next_at == seen_next if seen_next is not None else ChatScheduleModel.next_at.is_(None),
            ChatScheduleModel.status == row.status,
        )
        .values(lease_until=now + LEASE, lease_token=token, started_at=None)
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], session.execute(claim)).rowcount != 1:
        return None
    session.refresh(row)
    if seen_token is not None and seen_start is not None:
        # The lease ends some time after the last sign of life, maybe on the next day.
        _free_lost_run(row, seen_token, as_utc(seen_until) - LEASE if seen_until is not None else now, now)
        return None
    run = None
    # Stop, Pause or a new time may have reached the row while a claim that never started held it.
    if row.status == ACTIVE and row.next_at is not None and as_utc(row.next_at) <= now:
        run = _check_row(session, row, token, now, chat_busy)
    if run is None:
        _free_claim(row, now)
    row.updated_at = now
    return run


def _check_row(
    session: Session,
    row: ChatScheduleModel,
    token: str,
    now: datetime,
    chat_busy: Callable[[AgentConversationModel], bool],
) -> ClaimedRun | None:
    """Read the run of a claimed row, unless a rule holds it back.

    Args:
        session: The open session.
        row: The claimed schedule.
        token: The claim's lease.
        now: The current time.
        chat_busy: Tells whether a turn of a chat may still run.

    Returns:
        The run, or ``None``.
    """
    chat = session.get(AgentConversationModel, row.conversation_id)
    account = session.scalar(select(UserModel.email).where(UserModel.email == row.username))
    if chat is None or chat.username != row.username or account is None:
        _pause(row, "no_access")
        return None
    if _has_editor(session, row.conversation_id):
        _pause(row, "shared")
        return None
    if chat.archived_at is not None:
        _pause(row, "archived")
        return None
    if row.ends_at is not None and now >= as_utc(row.ends_at):
        _end(row, "end_date")
        return None
    if row.max_runs is not None and row.run_count >= row.max_runs:
        _end(row, "max_runs")
        return None
    if _hold(row, now):
        return None
    if row.target == TARGET_CHAT and chat_busy(chat):
        _skip_slot(row, now)
        return None
    return ClaimedRun(
        schedule_id=row.id,
        token=token,
        username=row.username,
        home_conversation_id=row.conversation_id,
        title=row.title,
        prompt=row.prompt,
        kind=row.kind,
        target=row.target,
        model=row.model,
        reasoning_effort=row.reasoning_effort,
        trust_mode=row.trust_mode,
        locale=row.locale,
        timezone=row.timezone,
        run_number=row.run_count + 1,
        max_runs=row.max_runs,
    )


def start_run(session: Session, schedule_id: str, token: str, now: datetime) -> bool:
    """Mark a claimed run as started: take its slot and count it, right before its turn can cost money.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        token: The claim's lease.
        now: The current time.

    Returns:
        False when the turn must not start: the claim is gone, or the user stopped, paused, moved or deleted
        the schedule since.
    """
    _keep_chat(session, schedule_id)
    start = (
        update(ChatScheduleModel)
        .where(
            ChatScheduleModel.id == schedule_id,
            ChatScheduleModel.lease_token == token,
            ChatScheduleModel.started_at.is_(None),
            ChatScheduleModel.stop_requested.is_(False),
            ChatScheduleModel.status == ACTIVE,
            ChatScheduleModel.next_at <= now,
        )
        .values(started_at=now, lease_until=now + LEASE)
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], session.execute(start)).rowcount != 1:
        return False
    row = session.get_one(ChatScheduleModel, schedule_id, populate_existing=True)
    row.run_count += 1
    row.last_run_at = now
    row.next_at = _next_slot(row, now)
    row.reason = None
    if row.unknown_day != _local_day(row, now):
        # The unknown cost can hold only its own day.
        row.unknown_day = row.unknown_token = None
    row.updated_at = now
    return True


def release_run(session: Session, schedule_id: str, token: str, now: datetime) -> None:
    """Give a claim back whose turn never began, so that any worker can take it at once.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        token: The claim's lease.
        now: The current time.
    """
    row = session.scalars(
        select(ChatScheduleModel)
        .where(ChatScheduleModel.id == schedule_id, ChatScheduleModel.lease_token == token)
        .with_for_update()
    ).first()
    if row is not None:
        _free_claim(row, now)


def _skip_slot(row: ChatScheduleModel, now: datetime) -> None:
    """Move past a slot that found the chat busy.

    Args:
        row: The schedule.
        now: The current time.
    """
    row.reason = "busy"
    row.next_at = _next_slot(row, now) if row.kind in (KIND_INTERVAL, KIND_CALENDAR) else now + BUSY_WAIT
    _end_if_used_up(row, now)


def keep_run(session: Session, schedule_id: str, token: str, now: datetime) -> bool:
    """Renew a run's lease and tell whether the run may go on.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        token: The run's lease.
        now: The current time.

    Returns:
        False after Stop, after a delete, or when another worker took the lease.
    """
    renewal = (
        update(ChatScheduleModel)
        .where(
            ChatScheduleModel.id == schedule_id,
            ChatScheduleModel.lease_token == token,
            ChatScheduleModel.stop_requested.is_(False),
        )
        .values(lease_until=now + LEASE)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], session.execute(renewal)).rowcount == 1


def settle_run(session: Session, schedule_id: str, token: str, result: RunResult, now: datetime) -> bool:
    """Store what a run ended with and free its lease.

    A run that lost its lease still counts its cost, because that money is spent. A single run that
    finished is also done then: a resume would pay for it again.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        token: The run's lease.
        result: How the run ended.
        now: The current time.

    Returns:
        False when the run no longer holds the schedule.
    """
    row = session.scalars(
        select(ChatScheduleModel).where(ChatScheduleModel.id == schedule_id).with_for_update()
    ).first()
    if row is None:
        return False
    if row.lease_token != token:
        _add_cost(row, result.cents, now)
        if row.unknown_token == token:
            # The real cost takes the place of the unknown one.
            row.unknown_day = row.unknown_token = None
        _check_hold(row, now)
        if row.kind == KIND_ONCE and result.outcome == "ok":
            _end(row, "done")
            row.last_error = None
        return False
    _settle_row(row, result, now)
    return True


def _settle_row(row: ChatScheduleModel, result: RunResult, now: datetime) -> None:
    """Apply a run's result to its row.

    Args:
        row: The schedule.
        result: How the run ended.
        now: The current time.
    """
    row.lease_token = None
    row.lease_until = None
    row.started_at = None
    row.stop_requested = False
    row.updated_at = now
    _add_cost(row, result.cents, now)
    if result.conversation_id is not None:
        row.last_conversation_id = result.conversation_id
    waits = result.outcome in ("busy", "usage_limit", "balance")
    if waits and result.cents > 0 and row.kind == KIND_ONCE:
        # The single run did paid work before the limit; a second try could repeat it.
        result = replace(result, outcome="failed")
        waits = False
    if waits and result.cents <= 0:
        # Nothing ran, so the run does not count.
        row.run_count = max(0, row.run_count - 1)
    if not waits:
        row.needs_user = result.needs_user
        row.last_error = (result.error or "")[:_MAX_ERROR_CHARS] or None
        if result.outcome == "failed":
            row.failure_streak += 1
        elif result.outcome == "interrupted":
            # A restart of this server is not the schedule's fault.
            row.last_error = "interrupted"
        else:
            row.failure_streak = 0
    # Done is done, also when the user paused, stopped or edited it meanwhile: a resume would pay twice.
    if row.kind == KIND_ONCE and result.outcome == "ok":
        _end(row, "done")
        return
    # The user, or the turn itself, may have paused or ended it while the run went on.
    if row.status != ACTIVE:
        return
    if result.outcome == "stopped":
        _end(row, "stopped")
    elif result.outcome == "busy":
        _skip_slot(row, now)
    elif result.outcome in ("usage_limit", "balance"):
        slot = _next_slot(row, now + LIMIT_WAIT) if row.kind in (KIND_INTERVAL, KIND_CALENDAR) else None
        row.next_at = slot or now + LIMIT_WAIT
        row.reason = result.outcome
        _end_if_used_up(row, now)
    elif result.outcome in ("failed", "interrupted") and row.kind == KIND_ONCE:
        _end(row, "failed")
    elif row.failure_streak >= MAX_FAILURES:
        _pause(row, "failures")
    else:
        if row.next_at is None or as_utc(row.next_at) <= now:
            # The run took longer than the time between two slots.
            row.next_at = now + MIN_WAIT if row.kind == KIND_SELF_PACED else _next_slot(row, now)
        _end_if_used_up(row, now)
    if row.status == ACTIVE:
        _hold(row, now)
