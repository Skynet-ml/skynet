"""The schedules of agent chats: their limits, run times, claims and results.

A schedule repeats a prompt at an interval, by a calendar rule or at a pace
the agent chooses, or runs it once. Everything here works on the stored row
and takes the time as an argument; :mod:`core.worker.chat_schedule_runner`
runs the turns, and :mod:`core.worker.schedule_core` holds the lease.

A run spends the user's money while nobody watches, so each rule below errs on
the side of not running. A claim only reserves a due schedule for one worker.
The start, one conditional write right before the turn, takes the slot and
counts the run. So a claim that never started costs nothing and is free again,
and a crash can lose a started run but never repeats it.

A **loop** continues its own chat at an interval or at the agent's pace. It ends
30 days after its creation, with one last run. Everything else is a **schedule**:
it has no end, and its runs count toward the account's hourly limit. Only the
wallet limits what the runs cost.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, true
from sqlalchemy.orm import Session, aliased

from ..config import settings
from ..service_gateway.agents.background_calls import as_utc
from ..storage.artifacts import make_storable
from ..storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    ChatPullRequestModel,
    ChatScheduleModel,
    ChatShareGrantModel,
    ScheduleRunModel,
    UserModel,
)
from .continuous_schedule import ScheduleRule, next_runs
from .schedule_core import (
    ACTIVE,
    ENDED,
    MIN_GAP,
    MIN_WAIT,
    PAUSED,
    TRIGGER_LOOP,
    TRIGGER_MANUAL,
    TRIGGER_RERUN,
    TRIGGER_SCHEDULE,
    came_during,
    count_manual,
    earliest_next,
    free_lease,
    last_sign,
    leased_row,
    lock_account,
    missed_too_long,
    next_room,
    record_run,
    renew_lease,
    resume_counts,
    run_record,
    single_resume,
    start_lease,
    take_lease,
    waiting_run,
)

KIND_INTERVAL = "interval"
KIND_CALENDAR = "calendar"
KIND_SELF_PACED = "self_paced"
KIND_ONCE = "once"
TARGET_CHAT = "chat"
TARGET_NEW_CHAT = "new_chat"

MIN_INTERVAL = timedelta(minutes=1)
MAX_INTERVAL = timedelta(days=30)
MAX_WAIT = timedelta(hours=1)
MAX_ONCE_AHEAD = timedelta(days=366)
LOOP_LIFE = timedelta(days=30)
MAX_LOOPS_PER_CHAT = 50
LEASE = timedelta(seconds=120)
# A provider quota or an empty wallet rarely changes within minutes, and each try of a loop writes to its chat.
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
            code: ``not_found``, ``invalid``, ``too_many``, ``hour_limit``, ``running``, ``finished`` or ``shared``.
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


def is_loop(row: ChatScheduleModel) -> bool:
    """Tell whether the schedule is a loop inside its own chat.

    Args:
        row: The schedule.

    Returns:
        False for a calendar rule, a single run, or a new chat for each run.
    """
    return row.kind in (KIND_INTERVAL, KIND_SELF_PACED) and row.target == TARGET_CHAT


def loop_end(row: ChatScheduleModel) -> datetime | None:
    """Return the time from which the next run of a loop is its last one.

    Args:
        row: The schedule.

    Returns:
        The time, or ``None`` for a schedule without an end.
    """
    return as_utc(row.loop_from or row.created_at) + LOOP_LIFE if is_loop(row) else None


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


def _drop_run_now(session: Session, row: ChatScheduleModel, error: str | None = None) -> None:
    """Forget a waiting Run now; it never started, so it leaves the count of the hour.

    Args:
        session: The open session.
        row: The schedule.
        error: Why it cannot run; ``None`` when the user stopped it.
    """
    if row.run_now_at is None:
        return
    row.run_now_at = None
    record = waiting_run(session, row.id)
    if record is not None:
        record.outcome, record.error = ("failed" if error else "stopped"), error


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
        .where(
            ChatScheduleModel.conversation_id == conversation_id,
            or_(ChatScheduleModel.status == ACTIVE, ChatScheduleModel.run_now_at.is_not(None)),
        )
        .order_by(ChatScheduleModel.id)
        .with_for_update()
    )
    for row in rows:
        _drop_run_now(session, row, "shared")
        if row.status == ACTIVE:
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


def _check_loop_count(session: Session, row: ChatScheduleModel) -> None:
    """Refuse one more active loop in a chat over the limit; the loop itself does not count.

    Args:
        session: The open session.
        row: The loop that becomes active.

    Raises:
        ScheduleRefusedError: At the limit.
    """
    if not is_loop(row):
        return
    # Two resumes in one chat share no other row.
    lock_account(session, row.username)
    active = select(func.count()).where(
        ChatScheduleModel.conversation_id == row.conversation_id,
        ChatScheduleModel.id != row.id,
        ChatScheduleModel.status == ACTIVE,
        ChatScheduleModel.target == TARGET_CHAT,
        ChatScheduleModel.kind.in_((KIND_INTERVAL, KIND_SELF_PACED)),
    )
    if (session.scalar(active) or 0) >= MAX_LOOPS_PER_CHAT:
        raise ScheduleRefusedError("too_many", f"This chat already has {MAX_LOOPS_PER_CHAT} active loops.")


def _check_gap(row: ChatScheduleModel) -> None:
    """Refuse a schedule that repeats too often; a loop in its own chat may run each minute.

    Args:
        row: The schedule with its new timing.

    Raises:
        ScheduleRefusedError: When two runs can be less than an hour apart.
    """
    # The Mac app runs on the user's own machine, where the agent may set a shorter time.
    if settings.local_mode or is_loop(row):
        return
    if row.kind == KIND_SELF_PACED:
        raise ScheduleRefusedError("invalid", "A self-paced loop must continue this chat.")
    if row.kind == KIND_INTERVAL and (row.interval_seconds or 0) < MIN_GAP.total_seconds():
        raise ScheduleRefusedError("invalid", "With a new chat for each run, the runs must be at least 1 hour apart.")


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
    """Store a schedule on the user's own chat.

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
    title = " ".join(make_storable(new.title).split())[:MAX_TITLE_CHARS]
    prompt = make_storable(new.prompt).strip()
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
        total_cents=0.0,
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
        row.anchor_at = cast(datetime, row.next_at)
    if row.next_at is None:
        raise ScheduleRefusedError("invalid", "This schedule has no run time.")
    _check_gap(row)
    _check_loop_count(session, row)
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
    _keep_chat(session, schedule_id, ChatScheduleModel.username == username)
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


def _keep_chat(session: Session, schedule_id: str, *where: ColumnElement[bool]) -> None:
    """Hold off a delete of a schedule's chat, before a transaction that writes the schedule twice.

    Turns and sharing changes of the chat go on. After a wait for a delete, the schedule is gone too.

    Args:
        session: The open session.
        schedule_id: The schedule.
        *where: Whose schedule it must be, so that nobody waits for a stranger's chat.
    """
    session.execute(
        select(AgentConversationModel.id)
        .join(ChatScheduleModel, ChatScheduleModel.conversation_id == AgentConversationModel.id)
        .where(ChatScheduleModel.id == schedule_id, *where)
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


def pause_schedule(session: Session, row: ChatScheduleModel, now: datetime) -> None:
    """Pause at the user's request; a run that goes on finishes.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.
    """
    _drop_run_now(session, row)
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
        ScheduleRefusedError: When the chat has an editor, the schedule is over, the chat has too many loops,
            or a single run starts once more and the hour has no room.
    """
    if row.status == ACTIVE:
        return
    if row.stop_requested:
        raise ScheduleRefusedError("invalid", "The run still stops. Try again in a moment.")
    _check_not_shared(session, row.conversation_id)
    end = loop_end(row)
    if end is not None and now >= end:
        raise ScheduleRefusedError("finished", "A loop ends after 30 days. Create a new one.")
    if row.reason == "done":
        # A repeating schedule is done too, when its chat ended it or its last time ran.
        way = "The user can set a new time on its card." if row.kind == KIND_ONCE else "Create a new one."
        raise ScheduleRefusedError("finished", f"The schedule is done. {way}")
    works = row.started_at is not None and _serves(row, run_record(session, row.lease_token or ""))
    next_at: datetime | None
    if works:
        # The outcome of the run that goes on decides what comes next.
        next_at = None
    elif row.kind == KIND_ONCE:
        # A waiting run keeps its time; one that was lost or cut starts again soon, once, and counts again.
        if resume_counts(session, row.id, row.anchor_at):
            _count_manual(session, row, TRIGGER_RERUN, now)
        next_at = max(as_utc(row.anchor_at), single_resume(session, row.id, now))
    else:
        earliest = now if is_loop(row) else earliest_next(session, row.id, now)
        next_at = now + MIN_WAIT if row.kind == KIND_SELF_PACED else _next_slot(row, earliest)
    if next_at is None and not works:
        raise ScheduleRefusedError("finished", "The schedule has no later run time. The user can set new times.")
    _check_loop_count(session, row)
    row.status = ACTIVE
    row.reason = None
    row.next_at = next_at
    row.last_error = None
    row.needs_user = False
    row.updated_at = now


def run_now(session: Session, row: ChatScheduleModel, now: datetime) -> None:
    """Start one run at the user's request; the state and the times of the schedule stay as they are.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.

    Raises:
        ScheduleRefusedError: When a run waits or goes on, the chat has an editor, or the hour has no room.
    """
    if row.run_now_at is not None or is_running(row, now):
        raise ScheduleRefusedError("running", "A run of this schedule waits or goes on.")
    _check_not_shared(session, row.conversation_id)
    _count_manual(session, row, TRIGGER_MANUAL, now)
    row.run_now_at = now
    row.updated_at = now


def _count_manual(session: Session, row: ChatScheduleModel, trigger: str, now: datetime) -> None:
    """Count a run that the user starts by hand, or refuse it.

    Args:
        session: The open session.
        row: The schedule.
        trigger: ``manual`` or ``rerun``.
        now: The current time.

    Raises:
        ScheduleRefusedError: At the hourly limit of the schedule or of the account.
    """
    if not count_manual(session, row.username, row.id, trigger, now):
        raise ScheduleRefusedError("hour_limit", "Too many runs were started by hand in this hour.")


def stop_schedule(session: Session, row: ChatScheduleModel, now: datetime) -> None:
    """End the schedule and ask its running turn to stop.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.
    """
    _drop_run_now(session, row)
    if row.status != ENDED:
        _end(row, "stopped")
    row.stop_requested = is_running(row, now)
    row.updated_at = now


def change_timing(
    session: Session,
    row: ChatScheduleModel,
    now: datetime,
    *,
    interval: timedelta | None = None,
    rule: ScheduleRule | None = None,
    run_at: datetime | None = None,
    by_user: bool = False,
) -> None:
    """Give an existing schedule new times, also from a single run to a repeating rule and back.

    A run that goes on finishes, and the new times count from now. A single run that started already
    runs once more then, so that counts as a start by hand; one that missed its time does not.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.
        interval: The new time between runs.
        rule: The new repeating calendar rule.
        run_at: The time of a single run.
        by_user: Whether the user asked on the card; only they start a single run that is over again.

    Raises:
        ScheduleRefusedError: When the times do not fit, the schedule is over, its run still stops, the
            chat has an editor or too many loops, or the hour has no room.
    """
    if (interval, rule, run_at).count(None) != 2 or (rule is not None and rule.frequency == "once"):
        raise ScheduleRefusedError("invalid", "Give one kind of timing.")
    if row.stop_requested:
        raise ScheduleRefusedError("running", "The run still stops. Try again in a moment.")
    was_loop, was_single, ended = is_loop(row), row.kind == KIND_ONCE, row.status == ENDED
    if ended and not (was_single and by_user):
        raise ScheduleRefusedError("finished", "The schedule ended. Create a new one.")
    again = ended or (by_user and was_single and row.status == ACTIVE and row.next_at is None)
    if run_at is not None:
        _check_first_run(KIND_ONCE, run_at, now)
    if again:
        _check_not_shared(session, row.conversation_id)
        if resume_counts(session, row.id, row.anchor_at):
            _count_manual(session, row, TRIGGER_RERUN, now)
    # A loop may come sooner than an hour, so its next time says nothing about the new rule.
    pending = None if was_loop else row.next_at
    earliest = earliest_next(session, row.id, now, pending, single=run_at is not None)
    row.kind = KIND_ONCE if run_at is not None else KIND_INTERVAL if interval is not None else KIND_CALENDAR
    row.interval_seconds = _check_interval(interval) if interval is not None else None
    row.rule = rule.model_dump() if rule is not None else None
    row.timezone = rule.timezone if rule is not None else row.timezone
    row.anchor_at = run_at or now
    if is_loop(row) and not was_loop:
        row.loop_from = now
        if row.status == ACTIVE:
            _check_loop_count(session, row)
    _check_gap(row)
    if again:
        row.status = ACTIVE
        row.last_error = None
        row.needs_user = False
    if row.status == ACTIVE:
        slot = run_at or _next_slot(row, now if is_loop(row) else earliest)
        if slot is None or (run_at is not None and run_at <= earliest):
            raise ScheduleRefusedError("invalid", "Two runs must be at least 1 hour apart.")
        row.next_at = slot
        row.reason = None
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
        ScheduleRefusedError: When the turn does not hold the loop, the loop is not self-paced, or this is its last run.
    """
    row = leased_row(session, ChatScheduleModel, schedule_id, claimed_token)
    if row is None or row.status != ACTIVE or row.kind != KIND_SELF_PACED:
        raise ScheduleRefusedError("invalid", "The time of this schedule is fixed.")
    if row.next_at is None:
        raise ScheduleRefusedError("finished", "This is the last run: a loop ends after 30 days.")
    next_at = now + min(max(wait, MIN_WAIT), MAX_WAIT)
    row.next_at, row.reason = next_at, None
    row.updated_at = now
    return next_at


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
    row = leased_row(session, ChatScheduleModel, schedule_id, claimed_token)
    if row is None:
        raise ScheduleRefusedError("not_found", "This run no longer holds the schedule.")
    if row.status != ENDED:
        _end(row, "done")
        row.updated_at = now


def note_user_turn(session: Session, username: str, conversation_id: str, trust_mode: str) -> None:
    """Apply the user's own message to the chat's schedules and watches: its permission mode may be narrower.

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
    # Only a local chat's watch keeps a mode; a follow-up of the web has none.
    watches = session.scalars(
        select(ChatPullRequestModel)
        .where(ChatPullRequestModel.conversation_id == conversation_id)
        .order_by(ChatPullRequestModel.id)
        .with_for_update()
    )
    for watch in watches:
        kept = watch.options.get("trust_mode")
        if kept and trust_mode in _TRUST_ORDER and wider_mode(kept, trust_mode):
            watch.options = {**watch.options, "trust_mode": trust_mode}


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


def _is_due(now: datetime) -> ColumnElement[bool]:
    """Match the schedules with a run to start: their own time came, or the user asked for one.

    Args:
        now: The current time.

    Returns:
        The condition.
    """
    return or_(
        and_(ChatScheduleModel.status == ACTIVE, ChatScheduleModel.next_at <= now),
        ChatScheduleModel.run_now_at <= now,
    )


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
                    and_(_is_due(now), ChatScheduleModel.lease_token.is_(None)),
                    ChatScheduleModel.lease_until <= now,
                )
            )
            .order_by(func.coalesce(ChatScheduleModel.run_now_at, ChatScheduleModel.next_at))
            .limit(limit)
        )
    )


def recent_runs(session: Session, schedule_id: str, limit: int) -> list[ScheduleRunModel]:
    """List a schedule's last runs, the newest first.

    Args:
        session: The open session.
        schedule_id: The schedule.
        limit: The most rows.

    Returns:
        The records.
    """
    return list(
        session.scalars(
            select(ScheduleRunModel)
            .where(ScheduleRunModel.schedule_id == schedule_id, ScheduleRunModel.trigger != TRIGGER_RERUN)
            .order_by(ScheduleRunModel.created_at.desc(), ScheduleRunModel.id.desc())
            .limit(limit)
        )
    )


def recent_runs_by_schedule(session: Session, schedule_ids: list[str], limit: int) -> dict[str, list[ScheduleRunModel]]:
    """List the last runs of many schedules in one read, with the rules of :func:`recent_runs`.

    Args:
        session: The open session.
        schedule_ids: The schedules.
        limit: The most rows for each schedule.

    Returns:
        The records of each schedule by its id, the newest first; an empty list for one with no run.
    """
    # Nothing to join for one schedule, so the plain read is faster.
    if len(schedule_ids) < 2:
        return {schedule_id: recent_runs(session, schedule_id, limit) for schedule_id in schedule_ids}
    last = (
        select(ScheduleRunModel.id)
        .where(ScheduleRunModel.schedule_id == ChatScheduleModel.id, ScheduleRunModel.trigger != TRIGGER_RERUN)
        .order_by(ScheduleRunModel.created_at.desc(), ScheduleRunModel.id.desc())
        .limit(limit)
        .correlate(ChatScheduleModel)
    )
    run = aliased(ScheduleRunModel)
    # SQLite has no LATERAL, and PostgreSQL would run the IN form again for each pair of a schedule and a run.
    if session.get_bind().dialect.name == "sqlite":
        joined = select(run).select_from(ChatScheduleModel).join(run, run.id.in_(last))
    else:
        each = last.lateral()
        joined = select(run).select_from(ChatScheduleModel).join(each, true()).join(run, run.id == each.c.id)
    query = joined.where(ChatScheduleModel.id.in_(schedule_ids)).order_by(run.created_at.desc(), run.id.desc())
    found: dict[str, list[ScheduleRunModel]] = {schedule_id: [] for schedule_id in schedule_ids}
    for record in session.scalars(query):
        found[record.schedule_id].append(record)
    return found


def _free_claim(session: Session, row: ChatScheduleModel, now: datetime, again_at: datetime | None = None) -> None:
    """Give a claim back whose turn never began: its slot is due again and nothing counts.

    Args:
        session: The open session.
        row: The claimed schedule.
        now: The current time.
        again_at: When to try again; ``None`` means at once.
    """
    if row.started_at is not None and row.lease_token is not None:
        row.run_count = max(0, row.run_count - 1)
        record = run_record(session, row.lease_token)
        if record is not None and record.trigger == TRIGGER_MANUAL:
            record.token = None
            row.run_now_at = again_at or now
            if row.stop_requested:
                _drop_run_now(session, row)
        else:
            replaced = record is not None and as_utc(record.created_at) < as_utc(row.anchor_at)
            if record is not None:
                session.delete(record)
            # A new time that the user set meanwhile stays.
            if row.status == ACTIVE and not replaced:
                row.next_at = again_at or now
    free_lease(row)
    row.stop_requested = False
    row.updated_at = now


def _slot_due(row: ChatScheduleModel, now: datetime) -> bool:
    """Tell whether the schedule's own time came.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        True for an active schedule with a due slot.
    """
    return row.status == ACTIVE and row.next_at is not None and as_utc(row.next_at) <= now


def _manual_due(row: ChatScheduleModel, now: datetime) -> bool:
    """Tell whether a run that the user started by hand is to start.

    Args:
        row: The schedule.
        now: The current time.

    Returns:
        True while it waits and its time came.
    """
    return row.run_now_at is not None and as_utc(row.run_now_at) <= now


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
    seen_token, seen_next, seen_start = row.lease_token, row.next_at, row.started_at
    seen_until = row.lease_until
    token = take_lease(
        session,
        ChatScheduleModel,
        schedule_id,
        seen_token,
        LEASE,
        now,
        *([_is_due(now)] if seen_token is None else []),
        ChatScheduleModel.next_at == seen_next if seen_next is not None else ChatScheduleModel.next_at.is_(None),
        ChatScheduleModel.status == row.status,
    )
    if token is None:
        return None
    session.refresh(row)
    if seen_token is not None and seen_start is not None:
        # Its process went away: the run failed, and its slot never runs again. Later slots were missed.
        lost = RunResult(outcome="failed", error="interrupted")
        _settle_row(session, row, seen_token, lost, now, last_sign(seen_until or now, LEASE))
        return None
    run = None
    # Stop, Pause or a new time may have reached the row while a claim that never started held it.
    if _manual_due(row, now) or _slot_due(row, now):
        run = _check_row(session, row, token, now, chat_busy)
    if run is None:
        _free_claim(session, row, now)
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
    refused = None
    if chat is None or chat.username != row.username or account is None:
        refused = "no_access"
    elif _has_editor(session, row.conversation_id):
        refused = "shared"
    elif chat.archived_at is not None:
        refused = "archived"
    if chat is None or refused is not None:
        _drop_run_now(session, row, refused)
        if row.status == ACTIVE:
            _pause(row, refused or "no_access")
        return None
    manual = _manual_due(row, now)
    if not manual and not is_loop(row):
        if row.next_at is not None and missed_too_long(row.next_at, lambda after: _next_slot(row, after), now):
            _skip_missed(session, row, now)
            return None
        if _wait_for_room(session, row, now):
            return None
    if row.target == TARGET_CHAT and chat_busy(chat):
        # The run waits for the turn that goes on. However many times pass, one run follows it.
        if manual:
            row.run_now_at = now + BUSY_WAIT
        if _slot_due(row, now):
            row.next_at, row.reason = now + BUSY_WAIT, "busy"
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
    )


def _skip_missed(session: Session, row: ChatScheduleModel, now: datetime) -> None:
    """Move past a time that is too old to catch up, and keep it in the history.

    Args:
        session: The open session.
        row: The due schedule.
        now: The current time.
    """
    lock_account(session, row.username)
    missed = record_run(session, row.username, row.id, TRIGGER_SCHEDULE, now)
    missed.outcome, missed.created_at = "skipped", as_utc(cast(datetime, row.next_at))
    _move_on(row, _next_slot(row, now), "missed")


def _move_on(row: ChatScheduleModel, slot: datetime | None, end_reason: str) -> None:
    """Give an active schedule its next time, or end it.

    Args:
        row: The schedule.
        slot: The next time, or ``None`` when there is none.
        end_reason: Why it ends then.
    """
    if slot is None:
        _end(row, end_reason)
    else:
        row.next_at = slot
        # The time that waited for room or for the chat is gone.
        row.reason = None if row.reason in ("hour_limit", "busy") else row.reason


def _wait_for_room(session: Session, row: ChatScheduleModel, now: datetime) -> bool:
    """Let a due schedule wait while the account has no scheduled run left in this hour.

    Args:
        session: The open session.
        row: The due schedule.
        now: The current time.

    Returns:
        Whether it waits.
    """
    room = next_room(session, row.username, now)
    if room is not None:
        row.next_at, row.reason = room, "hour_limit"
    return room is not None


def start_run(session: Session, schedule_id: str, token: str, now: datetime) -> bool:
    """Mark a claimed run as started: take its slot and count it, right before its turn can cost money.

    Args:
        session: The open session; the caller commits.
        schedule_id: The schedule.
        token: The claim's lease.
        now: The current time.

    Returns:
        False when the turn must not start: the claim is gone, the user stopped, paused, moved or deleted
        the schedule since, or the account has no run left in this hour.
    """
    _keep_chat(session, schedule_id)
    if not start_lease(
        session,
        ChatScheduleModel,
        schedule_id,
        token,
        LEASE,
        now,
        ChatScheduleModel.stop_requested.is_(False),
        _is_due(now),
    ):
        return False
    row = session.get_one(ChatScheduleModel, schedule_id, populate_existing=True)
    manual, slot_due, loop = _manual_due(row, now), _slot_due(row, now), is_loop(row)
    # Before the count, so that two workers cannot both take the last run of the hour.
    lock_account(session, row.username)
    waits = slot_due and not loop and _wait_for_room(session, row, now)
    if waits and not manual:
        free_lease(row)
        row.updated_at = now
        return False
    # The user's click runs all the same, and leaves the slot to the next hour.
    slot_due = slot_due and not waits
    record = waiting_run(session, row.id) if manual else None
    if record is None:
        record = record_run(session, row.username, row.id, TRIGGER_LOOP if loop else TRIGGER_SCHEDULE, now)
    elif slot_due:
        # One run serves the user's click and the slot that came meanwhile; the hour counts from its start.
        record.created_at = now
        record.trigger = TRIGGER_LOOP if loop else TRIGGER_SCHEDULE
    record.token = token
    row.run_count += 1
    row.last_run_at = now
    row.run_now_at = None if manual else row.run_now_at
    if slot_due:
        end = loop_end(row)
        row.next_at = None if end is not None and now >= end else _next_slot(row, now)
    row.reason = None if row.status == ACTIVE and not waits else row.reason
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
    _keep_chat(session, schedule_id)
    row = leased_row(session, ChatScheduleModel, schedule_id, token)
    if row is not None:
        _free_claim(session, row, now)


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
    return renew_lease(
        session, ChatScheduleModel, schedule_id, token, LEASE, now, ChatScheduleModel.stop_requested.is_(False)
    )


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
    _keep_chat(session, schedule_id)
    row = session.scalars(
        select(ChatScheduleModel).where(ChatScheduleModel.id == schedule_id).with_for_update()
    ).first()
    if row is None:
        return False
    if row.lease_token != token:
        row.total_cents += result.cents
        record = _keep_result(session, token, result)
        if result.outcome == "ok" and _serves(row, record):
            _end(row, "done")
            row.last_error = None
        return False
    _settle_row(session, row, token, result, now)
    return True


def _by_hand(record: ScheduleRunModel | None) -> bool:
    """Tell whether a run left the schedule's own times alone.

    Args:
        record: The run's record.

    Returns:
        True for Run now.
    """
    return record is not None and record.trigger == TRIGGER_MANUAL


def _serves(row: ChatScheduleModel, record: ScheduleRunModel | None) -> bool:
    """Tell whether a run is the one run of a single schedule.

    Args:
        row: The schedule.
        record: The run's record, or ``None`` when it is gone.

    Returns:
        False for a repeating schedule, a run by hand, or a run of a time that was replaced since.
    """
    if row.kind != KIND_ONCE or _by_hand(record):
        return False
    return record is None or as_utc(record.created_at) >= as_utc(row.anchor_at)


def _keep_result(session: Session, token: str, result: RunResult) -> ScheduleRunModel | None:
    """Write how a run ended into the history.

    Args:
        session: The open session.
        token: The run's lease.
        result: How it ended.

    Returns:
        The run's record, or ``None`` when it is gone.
    """
    record = run_record(session, token)
    if record is not None:
        record.outcome = result.outcome
        record.error = make_storable(result.error or "")[:_MAX_ERROR_CHARS] or None
        record.conversation_id = result.conversation_id
        record.cents = (record.cents or 0.0) + result.cents
    return record


def _settle_row(
    session: Session,
    row: ChatScheduleModel,
    token: str,
    result: RunResult,
    now: datetime,
    ended: datetime | None = None,
) -> None:
    """Apply a run's result to its row.

    Args:
        session: The open session.
        row: The schedule.
        token: The run's lease.
        result: How the run ended.
        now: The current time.
        ended: When the run ended, if that was before now.
    """
    ended = ended or now
    if result.outcome == "busy" and not result.cents:
        # Another turn was first in the chat, so nothing ran.
        again_at = now + BUSY_WAIT
        _free_claim(session, row, now, again_at)
        row.reason = "busy" if row.status == ACTIVE and row.next_at == again_at else row.reason
        return
    free_lease(row)
    row.stop_requested = False
    row.updated_at = now
    row.total_cents += result.cents
    if result.conversation_id is not None:
        row.last_conversation_id = result.conversation_id
    row.needs_user = result.needs_user
    # A restart of this server says nothing about the schedule itself.
    error = "interrupted" if result.outcome == "interrupted" else result.error
    row.last_error = make_storable(error or "")[:_MAX_ERROR_CHARS] or None
    record = _keep_result(session, token, result)
    manual, serves = _by_hand(record), _serves(row, record)
    # Done is done, also when the user paused or stopped it meanwhile: a resume would pay twice.
    if serves and result.outcome == "ok":
        _end(row, "done")
        return
    # The user, or the turn itself, may have paused or ended it while the run went on.
    if row.status != ACTIVE:
        return
    limited = result.outcome in ("usage_limit", "balance")
    if result.outcome == "stopped" and (serves or is_loop(row)):
        _end(row, "stopped")
    elif row.next_at is None or serves:
        _end(row, "expired" if is_loop(row) else result.outcome if limited else "failed")
    elif limited:
        row.reason = result.outcome
        if is_loop(row) and not manual:
            later = now + LIMIT_WAIT
            row.next_at = _next_slot(row, later) if row.kind == KIND_INTERVAL else later
    if row.next_at is None or not came_during(row.next_at, ended):
        return
    # The run took longer than the time between two slots. A loop catches up with one run, a schedule skips.
    if row.kind == KIND_SELF_PACED:
        row.next_at = now + MIN_WAIT
    elif row.kind != KIND_ONCE and not is_loop(row):
        _move_on(row, _next_slot(row, ended), "done")
