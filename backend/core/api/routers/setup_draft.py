"""The left run-wizard setup of one of the caller's chats, kept until submit or Start new. [INTERNAL]

Each chat has one draft slot (SKY-1148) with a revision that the server raises on
each write. A save or a delete names the revision it read and changes the
slot only when that revision is still current, so the order never depends
on device clocks. A stale call gets the current slot back and changes
nothing. A delete leaves the row marked deleted, so a save sent before it
cannot land after it. The browser saves the setup while the user works and
when they leave, reads it when the wizard opens on any device, and deletes
it on submit or on Start new. The setup chat travels inside the draft, so it
never becomes a saved conversation.

A page that closes may never read the answer to its last save, so the browser
keeps a copy and sends it again on the next load. Each save names its page
and a count, and the row keeps the latest count of recent pages, so that
second send is refused when the save already landed or when a delete came
after the revision the copy builds on. A page that leaves the list leaves
its last revision behind, and a copy from an unknown page that builds on an
older revision is refused, as its save may have landed.

One client edits a chat's setup at a time. A browser page takes a short edit
lease and renews it while it is open; a save or delete from any other client
fails while the lease is live, so a second page stays read-only until the
user takes over. A page's lease id is its ``writer`` id. An agent turn that
calls a tool in ``SETUP_DRAFT_WRITE_TOOLS`` holds the lease under
``AGENT_CLIENT_ID`` until the turn ends, and a page cannot take it over. A
phone's turn, which saves its setup on the server, holds it under
``PHONE_TURN_CLIENT_ID``, and only then may the phone save beside the turn, or
a client submit the revision that the person reviewed. It takes only a free lease, so an open page keeps its unsaved edits. A
submit on the server (``setup_draft_request``) holds the lease while it starts
the run, and no other client takes it over. The revision check stays as the
backstop.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import or_, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only

from ...storage.models import AgentConversationModel, SetupDraftModel
from ...storage.usage import json_byte_size
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..phone_setup import check_phone_draft, keep_hidden_parts, phone_draft_values
from ._helpers import enforce_storage_quota
from .agent_history import ACTIVITY_BEAT_SECONDS

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# Above the browser's own chat cap (300k characters), so a normal setup never trims.
SETUP_DRAFT_MAX_BYTES = 10_000_000
# Each page counts as one entry however often it saves, and a page that only
# opens a setup saves nothing, so this covers many tabs and devices.
SETUP_DRAFT_KEPT_WRITERS = 50
# A page renews its edit lease more often than this; a closed page frees it this long after.
SETUP_DRAFT_LOCK_SECONDS = 30
# The client id of an agent turn's lease. A page id cannot hold a ':', so no page can pose as the agent.
AGENT_CLIENT_ID = "agent:turn"
# The client id of a phone turn's lease. Its fields are in the server's draft, while the fields of any other turn
# are only in the open page until that page saves.
PHONE_TURN_CLIENT_ID = "agent:phone-turn"
AGENT_CLIENT_IDS = frozenset({AGENT_CLIENT_ID, PHONE_TURN_CLIENT_ID})
CLIENT_ID_PATTERN = r"^[A-Za-z0-9_-]+$"
CLIENT_ID_MAX_LENGTH = 64
# A browser page names itself with this prefix (``newPageWriter`` in setup-draft-sync.ts), on the web and in the Mac
# app. A phone must use another one: the server saves the agent's fields beside a phone's lease, not a page's.
PAGE_WRITER_PREFIX = "page-"
# The client ids of server submits start with this; the ':' keeps pages from posing as one.
SUBMIT_CLIENT_PREFIX = "submit:"
# A submit renews its lease while its setup check runs, so a crash frees the setup this soon.
SUBMIT_LEASE_SECONDS = 60
# The agent tools that write the chat's setup draft on the server. A turn that
# calls one holds the edit lease, so no page writes over the agent's setup. A
# tool that only returns a wizard_state patch does not: the page saves that patch.
SETUP_DRAFT_WRITE_TOOLS = frozenset({"start_optimization"})
# The turn's heartbeat renews the agent's lease; the margin covers one late beat.
AGENT_SETUP_LEASE_SECONDS = ACTIVITY_BEAT_SECONDS + 30

ConversationQuery = Annotated[
    str, Query(min_length=1, max_length=36, description="The chat whose setup draft the call reads or changes.")
]
WriterQuery = Annotated[
    str | None,
    Query(
        min_length=1,
        max_length=CLIENT_ID_MAX_LENGTH,
        pattern=CLIENT_ID_PATTERN,
        description=(
            "A random id of the browser page that writes. It is also the page's edit lease id, so it must"
            " hold the live edit lease when there is one."
        ),
    ),
]


# left_at is stored as BIGINT, so a larger value must fail validation, not the write.
class SetupDraft(BaseModel):
    """A run-wizard setup the user left, with its setup chat."""

    left_at: int = Field(
        ge=0, le=2**63 - 1, description="When the user last changed or left the setup, in epoch milliseconds."
    )
    values: dict[str, str] = Field(description="Raw text of the tab's setup keys, by key, without the setup chat.")
    chat: dict[str, Any] | None = Field(
        default=None, description="The setup chat as id, kicked screens and messages; oldest messages go first."
    )
    staged_dataset_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=36,
        description="The staged upload the setup uses; the staged-dataset sweep keeps it while the draft exists.",
    )

    @model_validator(mode="after")
    def refuse_unstorable(self) -> SetupDraft:
        """Refuse text and numbers the database cannot store, so they fail as a 422, not the write.

        Returns:
            The draft unchanged.

        Raises:
            ValueError: When a string holds a NUL or a lone surrogate, or a number is not finite.
        """
        if not _storable([self.values, self.chat, self.staged_dataset_id]):
            raise ValueError("setup draft holds a NUL, a lone surrogate or a non-finite number")
        return self


# The response puts the draft beside its revision, so a stale caller can
# learn the current revision and send again.
class SetupDraftSlot(BaseModel):
    """The caller's setup draft slot: its revision, the draft it holds, and whether this call changed it."""

    revision: int = Field(ge=0, description="The slot's revision; a save or delete must name it to change the slot.")
    changed: bool = Field(description="True when this call wrote the draft or the delete; false when it was stale.")
    draft: SetupDraft | None = Field(description="The stored draft, or null when there is none or it was deleted.")
    # A page tells its own earlier save from another page's setup by these two.
    writer: str | None = Field(
        default=None, description="The page whose save made this revision, or null when unknown or deleted."
    )
    seq: int | None = Field(default=None, description="That page's count for the save, or null when unknown.")


class SetupDraftLockRequest(BaseModel):
    """Take or renew the edit lease on a chat's setup draft."""

    conversation_id: str = Field(min_length=1, max_length=36, description="The chat whose setup the page edits.")
    writer: str = Field(
        min_length=1,
        max_length=CLIENT_ID_MAX_LENGTH,
        pattern=CLIENT_ID_PATTERN,
        description="A random id of the browser page that edits; the page sends the same id as `writer` on its saves.",
    )
    take_over: bool = Field(
        default=False, description="Move a live lease of another page to this page; an agent turn's lease stays."
    )


class SetupDraftLock(BaseModel):
    """The edit lease on a chat's setup draft after a lock call."""

    held: bool = Field(description="True when the calling page holds the lease now.")
    holder: str | None = Field(description="The client that holds the live lease, or null when nobody does.")
    agent: bool = Field(description="True when an agent turn holds the lease.")
    expires_at: datetime | None = Field(description="When the live lease ends unless renewed, or null.")


def _storable(value: Any) -> bool:
    """Tell whether Postgres JSONB and VARCHAR can hold a value.

    Args:
        value: A JSON value from the request.

    Returns:
        False when a string or key holds a NUL or a lone surrogate, or a number is NaN or infinite.
    """
    if isinstance(value, str):
        if "\x00" in value:
            return False
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_storable(key) and _storable(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_storable(item) for item in value)
    return True


def _size(value: Any) -> int:
    """Return the size of ``value`` as compact UTF-8 JSON, in bytes.

    Args:
        value: Any JSON-serializable value.

    Returns:
        The encoded size in bytes.
    """
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _fit_chat(values: dict[str, str], chat: dict[str, Any] | None) -> dict[str, Any] | None:
    """Cut the chat so the draft fits ``SETUP_DRAFT_MAX_BYTES``, newest messages kept.

    Args:
        values: The setup's keys, which are never cut.
        chat: The setup chat, or ``None``.

    Returns:
        The chat, whole or without its oldest messages.

    Raises:
        DomainError: 413 when the draft is too large even with no chat messages.
    """
    room = SETUP_DRAFT_MAX_BYTES - _size({"values": values, "chat": None})
    if chat is None or _size(chat) - _size(None) <= room:
        if room < 0:
            raise DomainError("wizard.setup_draft.too_large", status=413)
        return chat
    messages = chat.get("messages")
    messages = messages if isinstance(messages, list) else []
    room -= _size({**chat, "messages": []}) - _size(None)
    if room < 0:
        raise DomainError("wizard.setup_draft.too_large", status=413)
    start = len(messages)
    while start > 0:
        cost = _size(messages[start - 1]) + 1
        if cost > room:
            break
        room -= cost
        start -= 1
    return {**chat, "messages": messages[start:]}


def _stored_size(values: dict[str, str], chat: dict[str, Any] | None) -> int:
    """Return the bytes a draft counts in the storage budget.

    Args:
        values: The setup's keys.
        chat: The setup chat, or ``None``.

    Returns:
        The size of both, as compact UTF-8 JSON.
    """
    return json_byte_size(values) + json_byte_size(chat)


def _slot(row: SetupDraftModel | None, *, changed: bool) -> SetupDraftSlot:
    """Render the caller's slot.

    Args:
        row: The stored row, or ``None``.
        changed: Whether this call wrote the row.

    Returns:
        The slot as the browser reads it, with the page and count of the save
        that made the current revision when the row still lists it.
    """
    if row is None:
        return SetupDraftSlot(revision=0, changed=changed, draft=None)
    draft = (
        None
        if row.deleted
        else SetupDraft(
            left_at=row.left_at, values=row.draft_values, chat=row.chat, staged_dataset_id=row.staged_dataset_id
        )
    )
    made = next((entry for entry in row.saves or [] if entry[2] == row.revision), None) if draft else None
    return SetupDraftSlot(
        revision=row.revision,
        changed=changed,
        draft=draft,
        writer=made[0] if made else None,
        seq=made[1] if made else None,
    )


def _slot_for(user: AuthenticatedUser, row: SetupDraftModel | None, *, changed: bool) -> SetupDraftSlot:
    """Render the caller's slot, without credentials for a phone.

    Args:
        user: The caller.
        row: The stored row, or ``None``.
        changed: Whether this call wrote the row.

    Returns:
        The slot that this caller may read.
    """
    slot = _slot(row, changed=changed)
    if user.phone and slot.draft is not None:
        slot.draft.values = phone_draft_values(slot.draft.values)
    return slot


def _aware(moment: datetime) -> datetime:
    """Read a naive timestamp as UTC, so SQLite and Postgres rows compare alike.

    Args:
        moment: A stored time.

    Returns:
        The time with a time zone.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _holder(row: SetupDraftModel | None, now: datetime) -> str | None:
    """Return the client that holds the row's live edit lease.

    Args:
        row: The stored row, or ``None``.
        now: The current time.

    Returns:
        The holder's client id, or ``None`` when no lease is live.
    """
    if row is None or row.lock_client_id is None or row.lock_expires_at is None:
        return None
    return row.lock_client_id if _aware(row.lock_expires_at) > now else None


def keeps_own_setup(holder: str | None) -> bool:
    """Tell whether a phone turn must leave the draft to the client that holds the lease.

    Args:
        holder: The holder of the live edit lease, or ``None``.

    Returns:
        True for an open page, a web or Mac turn, whose fields wait in its
        page, and a submit.
    """
    return holder == AGENT_CLIENT_ID or (holder or "").startswith((PAGE_WRITER_PREFIX, SUBMIT_CLIENT_PREFIX))


def _check_lock(row: SetupDraftModel | None, client_id: str | None) -> None:
    """Refuse a write from a client that does not hold the live edit lease.

    Args:
        row: The locked row, or ``None``.
        client_id: The writing client, or ``None`` when it named none.

    Raises:
        DomainError: ``wizard.setup_draft.locked`` (409) when another client holds the lease.
    """
    holder = _holder(row, datetime.now(UTC))
    if holder is not None and holder != client_id:
        raise DomainError("wizard.setup_draft.locked", status=409)


def _locked_chat(session: Session, conversation_id: str) -> AgentConversationModel | None:
    """Read the chat under ``FOR KEY SHARE`` so it cannot be deleted until the session ends.

    The draft row's foreign key needs the chat to exist when the row is
    inserted; this lock blocks a delete of the chat but no other update of it.
    SQLite ignores the lock.

    Args:
        session: Open ORM session.
        conversation_id: The chat.

    Returns:
        The chat, or ``None`` when it does not exist.
    """
    # ``read`` is needed: ``key_share`` alone compiles to FOR NO KEY UPDATE,
    # which blocks every plain update of the chat.
    return session.get(AgentConversationModel, conversation_id, with_for_update={"read": True, "key_share": True})


def _own_chat(session: Session, username: str, conversation_id: str) -> None:
    """Refuse a chat the caller does not own, and keep it from a delete until the session ends.

    Args:
        session: Open ORM session.
        username: The caller.
        conversation_id: The chat the call names.

    Raises:
        DomainError: ``agent.conversation.not_found`` (404) when the chat is
            unknown or belongs to another account.
    """
    chat = _locked_chat(session, conversation_id)
    if chat is None or chat.username != username:
        raise DomainError("agent.conversation.not_found", status=404)


def _empty_row(username: str, conversation_id: str) -> SetupDraftModel:
    """Build a slot row with no draft at revision 0, as a missing row reads.

    Args:
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        The new row, not yet added to a session.
    """
    return SetupDraftModel(
        username=username,
        conversation_id=conversation_id,
        left_at=0,
        draft_values={},
        chat=None,
        revision=0,
        deleted=True,
        saves=[],
        evicted_revision=0,
        deleted_revision=0,
    )


def _insert_empty_row(session: Session, username: str, conversation_id: str) -> None:
    """Insert the chat's empty slot row unless a row exists, also one that another write inserts now.

    The insert waits for a concurrent insert of the same row and then does
    nothing, so the locked read after it always finds the row.

    Args:
        session: Open ORM session.
        username: The chat's owner.
        conversation_id: The chat, which the caller locked with ``_locked_chat``.
    """
    insert = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    empty = _empty_row(username, conversation_id)
    # A None leaves the column to its default, so ``updated_at`` gets the time.
    values = {
        column.key: value
        for column in SetupDraftModel.__table__.columns
        if (value := getattr(empty, column.key)) is not None
    }
    session.execute(insert(SetupDraftModel).values(values).on_conflict_do_nothing())


def _take_lease(
    session: Session, username: str, conversation_id: str, client_id: str, seconds: float, *, take_over: bool
) -> tuple[SetupDraftModel | None, bool]:
    """Give ``client_id`` the chat's edit lease when it is free, its own, or may be taken over.

    The row lock holds to the commit, so two pages cannot both take a free lease.
    No client takes over an agent turn's lease; only the agent renews it. No
    client, also not the agent, takes over the lease of a submit.

    Args:
        session: Open ORM session.
        username: The chat's owner.
        conversation_id: The chat.
        client_id: The client that asks.
        seconds: How long the lease lasts unless renewed.
        take_over: Whether to move another page's live lease.

    Returns:
        The row, not yet committed and with only its key and lease columns
        loaded, and whether the client holds the lease now.
    """
    _insert_empty_row(session, username, conversation_id)
    # populate_existing: the session may hold an older copy of the row, and the
    # holder check must read the row as the lock found it. A page renews every few
    # seconds and a draft can hold megabytes, so this reads only the lease.
    row = session.get(
        SetupDraftModel,
        (username, conversation_id),
        options=[load_only(SetupDraftModel.lock_client_id, SetupDraftModel.lock_expires_at)],
        with_for_update=True,
        populate_existing=True,
    )
    assert row is not None
    now = datetime.now(UTC)
    holder = _holder(row, now)
    fixed = holder is not None and (holder in AGENT_CLIENT_IDS or holder.startswith(SUBMIT_CLIENT_PREFIX))
    if holder is not None and holder != client_id and (not take_over or fixed):
        return row, False
    row.lock_client_id = client_id
    row.lock_expires_at = now + timedelta(seconds=seconds)
    return row, True


def _lock_state(row: SetupDraftModel | None, client_id: str) -> SetupDraftLock:
    """Render the edit lease as a page reads it.

    Args:
        row: The stored row, or ``None``.
        client_id: The page that asked.

    Returns:
        The lease state.
    """
    holder = _holder(row, datetime.now(UTC))
    expires_at = _aware(row.lock_expires_at) if row is not None and holder and row.lock_expires_at else None
    return SetupDraftLock(
        held=holder == client_id, holder=holder, agent=holder in AGENT_CLIENT_IDS, expires_at=expires_at
    )


def _revision(row: SetupDraftModel | None) -> int:
    """Return the slot's current revision; a missing row is revision 0.

    Args:
        row: The stored row, or ``None``.

    Returns:
        The revision.
    """
    return 0 if row is None else row.revision


def _mark_deleted(row: SetupDraftModel) -> None:
    """Turn a row into a deleted mark with the next revision, so an older save cannot bring the setup back.

    Args:
        row: The locked row, changed in place.
    """
    row.revision += 1
    row.draft_values = {}
    row.chat = None
    row.staged_dataset_id = None
    row.deleted = True
    row.deleted_revision = row.revision
    row.updated_at = datetime.now(UTC)


def _check_phone_writer(user: AuthenticatedUser, writer: str | None) -> None:
    """Refuse a phone that names itself as a page of the web or Mac app.

    The server saves nothing beside the lease of a page, so the setup of the
    phone's agent would not be saved.

    Args:
        user: The caller.
        writer: The caller's edit lease id, or ``None``.

    Raises:
        DomainError: 403 ``auth.phone_route_not_allowed``.
    """
    if user.phone and (writer or "").startswith(PAGE_WRITER_PREFIX):
        raise DomainError("auth.phone_route_not_allowed", status=403)


def _copy_is_stale(row: SetupDraftModel | None, writer: str | None, seq: int | None, copy_base: int) -> bool:
    """Tell whether a browser copy sent again must not change the slot.

    Args:
        row: The stored row, or ``None``.
        writer: The page that made the copy's save, or ``None``.
        seq: The page's count for that save, or ``None``.
        copy_base: The revision the copy builds on.

    Returns:
        True when the copy's save already landed, or may have landed and left
        the list, or a delete came after its base.
    """
    if row is None:
        return False
    counts = [s for w, s, _ in row.saves if w == writer]
    if not counts:
        # The page left the list or never saved; a copy older than the last page
        # that left may hold a save that landed, so it never undoes later edits.
        return copy_base < row.evicted_revision or row.deleted_revision > copy_base
    landed = seq is not None and max(counts) >= seq
    return landed or row.deleted_revision > copy_base


def _with_save(saves: list[list[Any]] | None, writer: str, seq: int, revision: int) -> tuple[list[list[Any]], int]:
    """Record a page's save, keeping only the latest pages.

    Args:
        saves: The row's [writer, seq, revision] entries, oldest first, or ``None`` on a new row.
        writer: The page that sent the save.
        seq: The page's count for the save.
        revision: The revision the save makes.

    Returns:
        The new entries, with this page last, and the highest revision of a
        page that left the list, or 0.
    """
    saves = saves or []
    # A page's saves can land out of order; the higher count already covers the lower.
    last = max((s for w, s, _ in saves if w == writer), default=0)
    kept = [*[entry for entry in saves if entry[0] != writer], [writer, max(seq, last), revision]]
    dropped = kept[:-SETUP_DRAFT_KEPT_WRITERS]
    return kept[-SETUP_DRAFT_KEPT_WRITERS:], max((r for _, _, r in dropped), default=0)


def create_setup_draft_router(*, job_store) -> APIRouter:
    """Build the caller-scoped setup draft router.

    Args:
        job_store: Job-store instance whose ORM engine keeps the drafts and
            that resolves the caller's storage budget.

    Returns:
        A router with get, put and delete operations for a chat's draft, and
        the lock operation for its edit lease.
    """
    router = APIRouter()

    @router.get(
        "/wizard/setup-draft",
        response_model=SetupDraftSlot,
        operation_id="get_setup_draft",
        summary="Read the caller's left run-wizard setup",
    )
    def get_setup_draft(user: AuthenticatedUserDep, conversation_id: ConversationQuery) -> SetupDraftSlot:
        """Return the chat's slot; its draft is null when there is none.

        Args:
            user: Authenticated caller.
            conversation_id: The caller's chat.

        Returns:
            The slot.

        Raises:
            DomainError: 404 when the caller does not own the chat.
        """
        with Session(job_store.engine) as session:
            _own_chat(session, user.username, conversation_id)
            return _slot_for(user, session.get(SetupDraftModel, (user.username, conversation_id)), changed=False)

    @router.put(
        "/wizard/setup-draft",
        response_model=SetupDraftSlot,
        operation_id="put_setup_draft",
        summary="Replace the caller's left run-wizard setup",
    )
    def put_setup_draft(
        body: SetupDraft,
        user: AuthenticatedUserDep,
        conversation_id: ConversationQuery,
        base_revision: Annotated[int, Query(ge=0, description="The slot revision the caller last read.")],
        writer: WriterQuery = None,
        seq: Annotated[
            int | None, Query(ge=1, description="The page's count of saves; a later save counts higher.")
        ] = None,
        copy_base: Annotated[
            int | None,
            Query(ge=0, description="Set when the save is a browser copy sent again: the revision the copy builds on."),
        ] = None,
    ) -> SetupDraftSlot:
        """Store the chat's draft when ``base_revision`` is still current.

        Args:
            body: The setup to keep.
            user: Authenticated caller.
            conversation_id: The caller's chat.
            base_revision: The revision the caller last read.
            writer: The page that saves and its edit lease id, or ``None``.
            seq: The page's count for this save, or ``None``.
            copy_base: The revision a browser copy builds on, or ``None`` for a normal save.

        Returns:
            The slot after the call; ``changed`` is false when the revision
            was stale or a copy sent again was stale, and the slot is then the
            current one.

        Raises:
            DomainError: ``user.storage.quota_exceeded`` (409) when a larger
                draft would push the caller past their storage budget,
                ``wizard.setup_draft.locked`` (409) when another client holds
                the edit lease, 403 ``auth.phone_route_not_allowed`` when a
                phone adds a part that a phone may not use or sends a page's
                id as ``writer``, and 404 when the caller does not own the chat.
        """

        def write(session: Session) -> tuple[SetupDraftModel | None, bool]:
            """Apply the body to the caller's row when the revision still matches.

            The row lock holds from the revision check to the commit, so two
            calls from the same revision cannot both write, and the budget
            check sees the size the write replaces.

            Args:
                session: Open ORM session.

            Returns:
                The row, not yet committed, and whether it changed.
            """
            _check_phone_writer(user, writer)
            _own_chat(session, user.username, conversation_id)
            row = session.get(SetupDraftModel, (user.username, conversation_id), with_for_update=True)
            # A phone's turn saves on the server, so the phone may save beside it: each write reads the current draft
            # under the row lock, and a stale one changes nothing. Any other turn's fields wait in its open page.
            if not (user.phone and _holder(row, datetime.now(UTC)) == PHONE_TURN_CLIENT_ID):
                _check_lock(row, writer)
            if _revision(row) != base_revision:
                return row, False
            if copy_base is not None and _copy_is_stale(row, writer, seq, copy_base):
                return row, False
            values = body.values
            if user.phone:
                stored = {} if row is None or row.deleted else row.draft_values
                check_phone_draft(values, stored)
                values = keep_hidden_parts(values, stored)
            chat = _fit_chat(values, body.chat)
            new_size = _stored_size(values, chat)
            old_size = 0 if row is None or row.deleted else _stored_size(row.draft_values, row.chat)
            if new_size > old_size:
                enforce_storage_quota(job_store, user.username, incoming_bytes=new_size - old_size)
            if row is None:
                row = SetupDraftModel(username=user.username, conversation_id=conversation_id, revision=0)
                session.add(row)
            row.revision = base_revision + 1
            row.left_at = body.left_at
            row.draft_values = values
            row.chat = chat
            row.staged_dataset_id = body.staged_dataset_id
            row.deleted = False
            if writer is not None and seq is not None:
                row.saves, evicted = _with_save(row.saves, writer, seq, row.revision)
                row.evicted_revision = max(row.evicted_revision or 0, evicted)
            row.updated_at = datetime.now(UTC)
            return row, True

        return _commit(job_store.engine, write, lambda row, changed: _slot_for(user, row, changed=changed))

    @router.delete(
        "/wizard/setup-draft",
        response_model=SetupDraftSlot,
        operation_id="delete_setup_draft",
        summary="Delete the caller's left run-wizard setup",
    )
    def delete_setup_draft(
        user: AuthenticatedUserDep,
        conversation_id: ConversationQuery,
        revision: Annotated[int, Query(ge=0, description="The slot revision the caller last read.")],
        writer: WriterQuery = None,
    ) -> SetupDraftSlot:
        """Delete the chat's draft when ``revision`` is still current.

        A draft another device saved after the caller's read stays. The row
        stays as a deleted mark with a new revision, so a save sent before
        the delete is refused. The next sweep may then purge the draft's upload.

        Args:
            user: Authenticated caller.
            conversation_id: The caller's chat.
            revision: The revision the caller last read.
            writer: The page that deletes and its edit lease id, or ``None``.

        Returns:
            The slot after the call; ``changed`` is false when it was stale.

        Raises:
            DomainError: ``wizard.setup_draft.locked`` (409) when another
                client holds the edit lease, and 404 when the caller does not
                own the chat.
        """

        def write(session: Session) -> tuple[SetupDraftModel | None, bool]:
            """Turn the caller's row into a deleted mark when the revision still matches.

            Args:
                session: Open ORM session.

            Returns:
                The row, not yet committed, and whether it changed.
            """
            _own_chat(session, user.username, conversation_id)
            row = session.get(SetupDraftModel, (user.username, conversation_id), with_for_update=True)
            _check_lock(row, writer)
            if _revision(row) != revision:
                return row, False
            if row is None:
                row = SetupDraftModel(username=user.username, conversation_id=conversation_id, left_at=0)
                session.add(row)
            row.revision = revision
            _mark_deleted(row)
            return row, True

        return _commit(job_store.engine, write)

    @router.post(
        "/wizard/setup-draft/lock",
        response_model=SetupDraftLock,
        operation_id="lock_setup_draft",
        summary="Take, renew or take over the edit lease on a chat's setup",
    )
    def lock_setup_draft(body: SetupDraftLockRequest, user: AuthenticatedUserDep) -> SetupDraftLock:
        """Give the page the chat's edit lease for ``SETUP_DRAFT_LOCK_SECONDS`` when it may have it.

        A page gets the lease when nobody holds it, when it holds it already
        (a renewal), or with ``take_over`` when another page holds it. An agent
        turn's lease stays until the turn ends.

        Args:
            body: The chat, the page and whether to take over.
            user: Authenticated caller.

        Returns:
            The lease after the call; ``held`` is false when another client keeps it.

        Raises:
            DomainError: 404 when the caller does not own the chat, and 403
                ``auth.phone_route_not_allowed`` when a phone sends a page's id.
        """
        _check_phone_writer(user, body.writer)

        def write(session: Session) -> tuple[SetupDraftModel | None, bool]:
            """Take the lease on the caller's row.

            Args:
                session: Open ORM session.

            Returns:
                The row, not yet committed, and whether the page holds the lease.
            """
            _own_chat(session, user.username, body.conversation_id)
            return _take_lease(
                session,
                user.username,
                body.conversation_id,
                body.writer,
                SETUP_DRAFT_LOCK_SECONDS,
                take_over=body.take_over,
            )

        return _commit(job_store.engine, write, lambda row, _changed: _lock_state(row, body.writer))

    return router


def _commit(
    engine,
    write: Callable[[Session], tuple[SetupDraftModel | None, bool]],
    render: Callable[[SetupDraftModel | None, bool], Any] = lambda row, changed: _slot(row, changed=changed),
) -> Any:
    """Run ``write`` in a session and commit, once more when a first write raced.

    Args:
        engine: The ORM engine that keeps the drafts.
        write: Applies the call to the row and returns it and whether it changed.
        render: Turns the committed row and the change flag into the response.

    Returns:
        The response after the commit.
    """
    # The response shows the row as this call left it under the lock. A read after
    # the commit would load the whole draft again and could show a later write.
    with Session(engine, expire_on_commit=False) as session:
        row, changed = write(session)
        try:
            session.commit()
        except IntegrityError:
            # A missing row has nothing to lock, so two first writes can race to
            # insert it; the later one then sees the row and is stale.
            session.rollback()
            row, changed = write(session)
            session.commit()
        return render(row, changed)


def save_chat_setup_draft(session: Session, username: str, conversation_id: str, draft: dict, *, job_store: Any) -> int:
    """Store an agent's setup as the chat's draft and raise its revision.

    This checks no lease and no base revision: an open page's next save from
    the older revision is stale and reloads. This write leaves the edit lease
    alone. The turn that calls a tool in ``SETUP_DRAFT_WRITE_TOOLS`` takes the
    lease for the agent, renews it and frees it when it ends. A tool thread
    that outlives a cancelled turn so cannot take a lease that no turn frees.
    The caller commits the session.

    Args:
        session: Open ORM session; the caller commits it.
        username: The chat's owner.
        conversation_id: The chat.
        draft: The setup in the ``SetupDraft`` shape (``left_at``, ``values``,
            ``chat``, ``staged_dataset_id``).
        job_store: The store that resolves the owner's storage budget.

    Returns:
        The draft's new revision.

    Raises:
        DomainError: 404 when ``username`` does not own the chat; 413 when the
            setup is too large even with no chat messages;
            ``user.storage.quota_exceeded`` (409) when a larger draft would
            push the owner past their storage budget.
        pydantic.ValidationError: When ``draft`` is not a valid setup.
    """
    body = SetupDraft.model_validate(draft)
    chat = _fit_chat(body.values, body.chat)
    new_size = _stored_size(body.values, chat)
    _own_chat(session, username, conversation_id)
    # The turn's lease hold can insert the row at the same moment; this insert
    # waits for it instead of failing the save on a duplicate key.
    _insert_empty_row(session, username, conversation_id)
    row = session.get(SetupDraftModel, (username, conversation_id), with_for_update=True, populate_existing=True)
    assert row is not None
    old_size = 0 if row.deleted else _stored_size(row.draft_values, row.chat)
    if new_size > old_size:
        enforce_storage_quota(job_store, username, incoming_bytes=new_size - old_size)
    row.revision = row.revision + 1
    row.left_at = body.left_at
    row.draft_values = body.values
    row.chat = chat
    row.staged_dataset_id = body.staged_dataset_id
    row.deleted = False
    row.updated_at = datetime.now(UTC)
    session.flush()
    return row.revision


def load_chat_setup_draft(session: Session, username: str, conversation_id: str) -> dict | None:
    """Read the chat's draft in the ``SetupDraft`` shape, with its revision.

    Args:
        session: Open ORM session.
        username: The chat's owner.
        conversation_id: The chat.

    Returns:
        ``left_at``, ``values``, ``chat``, ``staged_dataset_id`` and
        ``revision``, or ``None`` when the chat has no draft.
    """
    row = session.get(SetupDraftModel, (username, conversation_id))
    if row is None or row.deleted:
        return None
    return {
        "left_at": row.left_at,
        "values": row.draft_values,
        "chat": row.chat,
        "staged_dataset_id": row.staged_dataset_id,
        "revision": row.revision,
    }


def hold_agent_setup_lock(
    engine: Engine, conversation_id: str, seconds: float, client_id: str = AGENT_CLIENT_ID
) -> None:
    """Take or renew the chat's edit lease for an agent turn.

    A page's lease gives way to a web or Mac turn, whose fields reach that
    page. A phone turn takes only a free lease.

    Args:
        engine: The ORM engine that keeps the drafts.
        conversation_id: The turn's chat.
        seconds: How long the lease lasts unless renewed.
        client_id: One of ``AGENT_CLIENT_IDS``.
    """

    def write(session: Session) -> tuple[SetupDraftModel | None, bool]:
        """Take the lease on the chat owner's row.

        Args:
            session: Open ORM session.

        Returns:
            The row, not yet committed, and whether the turn holds the lease.
        """
        chat = _locked_chat(session, conversation_id)
        if chat is None:
            return None, False
        take_over = client_id == AGENT_CLIENT_ID
        return _take_lease(session, chat.username, conversation_id, client_id, seconds, take_over=take_over)

    _commit(engine, write, lambda _row, changed: changed)


def release_agent_setup_lock(engine: Engine, conversation_id: str, client_id: str = AGENT_CLIENT_ID) -> None:
    """End an agent turn's edit lease on the chat; any other client's lease stays.

    Args:
        engine: The ORM engine that keeps the drafts.
        conversation_id: The turn's chat.
        client_id: The id that the turn held the lease under.
    """
    with Session(engine) as session:
        session.execute(
            update(SetupDraftModel)
            .where(SetupDraftModel.conversation_id == conversation_id, SetupDraftModel.lock_client_id == client_id)
            .values(lock_client_id=None, lock_expires_at=None)
        )
        session.commit()


def claim_setup_submit(
    engine: Engine, username: str, conversation_id: str, *, revision: int, writer: str | None, client_id: str
) -> dict[str, Any]:
    """Take the edit lease for a submit only while the draft is still at the reviewed revision.

    One conditional update checks the revision and the lease and takes the
    lease, so two submits cannot both claim one draft, and no page saves over
    the setup while its run starts.

    Args:
        engine: The ORM engine that keeps the drafts.
        username: The caller.
        conversation_id: The caller's chat.
        revision: The revision the person reviewed.
        writer: The caller's own edit lease id, or ``None``.
        client_id: The submit's lease id, which starts with ``SUBMIT_CLIENT_PREFIX``.

    Returns:
        The draft at that revision, as ``load_chat_setup_draft`` gives it.

    Raises:
        DomainError: 404 when the caller does not own the chat; 409
            ``wizard.setup_draft.changed`` when the draft is gone or has another
            revision, ``wizard.setup_draft.submitting`` when another submit
            holds it, and ``wizard.setup_draft.locked`` when another client edits it.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        _own_chat(session, username, conversation_id)
        free = or_(
            SetupDraftModel.lock_client_id.is_(None),
            SetupDraftModel.lock_expires_at.is_(None),
            SetupDraftModel.lock_expires_at <= now,
            SetupDraftModel.lock_client_id == writer,
            # A phone turn saves in this draft, so the reviewed revision has all its fields. Its later write waits
            # for the row and then sees the submit.
            SetupDraftModel.lock_client_id == PHONE_TURN_CLIENT_ID,
        )
        claimed = session.execute(
            update(SetupDraftModel)
            .where(
                SetupDraftModel.username == username,
                SetupDraftModel.conversation_id == conversation_id,
                SetupDraftModel.revision == revision,
                SetupDraftModel.deleted.is_(False),
                free,
            )
            .values(lock_client_id=client_id, lock_expires_at=now + timedelta(seconds=SUBMIT_LEASE_SECONDS))
            .returning(SetupDraftModel.revision),
            execution_options={"synchronize_session": False},
        ).first()
        if claimed is not None:
            draft = load_chat_setup_draft(session, username, conversation_id)
            assert draft is not None
            session.commit()
            return draft
        row = session.get(SetupDraftModel, (username, conversation_id))
        if row is None or row.deleted or row.revision != revision:
            raise DomainError("wizard.setup_draft.changed", status=409)
        holder = _holder(row, now)
        # A lease that ended since the update belonged to a submit or a page that is done; a retry gets through.
        if holder is None or holder.startswith(SUBMIT_CLIENT_PREFIX):
            raise DomainError("wizard.setup_draft.submitting", status=409)
        raise DomainError("wizard.setup_draft.locked", status=409)


def renew_setup_submit(engine: Engine, username: str, conversation_id: str, client_id: str) -> None:
    """Extend a submit's lease while its run starts.

    Args:
        engine: The ORM engine that keeps the drafts.
        username: The chat's owner.
        conversation_id: The chat.
        client_id: The submit's lease id; another holder's lease stays as it is.
    """
    with Session(engine) as session:
        session.execute(
            update(SetupDraftModel)
            .where(
                SetupDraftModel.username == username,
                SetupDraftModel.conversation_id == conversation_id,
                SetupDraftModel.lock_client_id == client_id,
            )
            .values(lock_expires_at=datetime.now(UTC) + timedelta(seconds=SUBMIT_LEASE_SECONDS))
        )
        session.commit()


def finish_setup_submit(
    engine: Engine, username: str, conversation_id: str, *, revision: int, client_id: str | None, submitted: bool
) -> None:
    """Free a submit's lease, and delete the draft that became a run.

    A draft that changed after the submit read it stays: the run does not hold
    that change. A replay calls this with no lease, to finish a delete that the
    first submit could not.

    Args:
        engine: The ORM engine that keeps the drafts.
        username: The chat's owner.
        conversation_id: The chat.
        revision: The revision the run was built from.
        client_id: The submit's lease id, or ``None`` when it holds none.
        submitted: Whether the run started.
    """
    with Session(engine) as session:
        row = session.get(SetupDraftModel, (username, conversation_id), with_for_update=True)
        if row is None:
            return
        if submitted and not row.deleted and row.revision == revision:
            _mark_deleted(row)
        if client_id is not None and row.lock_client_id == client_id:
            row.lock_client_id = None
            row.lock_expires_at = None
        session.commit()
