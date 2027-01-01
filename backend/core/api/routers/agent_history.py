"""CRUD routes for persisted generalist-agent conversations. [INTERNAL]

Backs the agent panel's history drawer. Each user owns their own threads;
ownership is enforced on every read and write by comparing the
authenticated principal to the row's ``username``. The companion writer
that *populates* these tables lives in :mod:`generalist_agent` — this
router only reads, renames, pins, binds to a repository or local folder,
and archives.

A run keeps the setup chat that created it (``jobs.conversation_id``), and
:func:`conversation_detail` builds that chat for ``GET /optimizations/{id}/chat``.
Only the chat's own user reads it unmasked, admins read it masked, and anyone
else, also a new owner after a transfer, gets 404.

Hidden from the public Scalar reference — wizard-internal flow.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import ColumnElement, func, or_, select, text, tuple_
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased, defer, load_only

from ...config import settings
from ...constants import WAKE_MARK
from ...local import chat_checkpoints, chat_worktrees
from ...local.chat_providers.kept_clis import LOST_CLI_CLOSED, open_background_calls
from ...local.cli_accounts import AccountError, copy_choices
from ...local.picked_folders import is_picked
from ...local.worktrees import WorktreeError
from ...models import (
    BulkDeleteByIdsRequest,
    BulkDeleteByIdsResponse,
    BulkDeleteByIdsSkipped,
)
from ...service_gateway.agents.attachment_sandbox import (
    local_workspace,
    rewrite_paths,
    sandbox_lifetime_seconds,
)
from ...service_gateway.agents.background_calls import (
    as_utc,
    command_session_id,
    command_tables,
    left_work_running,
    mark_changed,
    running_background_count,
)
from ...service_gateway.agents.chat_pull_requests import others_could_write
from ...service_gateway.agents.chat_stop import stop_deleted_chat
from ...service_gateway.agents.chat_storage_hold import PaidSnapshots
from ...service_gateway.agents.chat_workspace import drop_snapshots
from ...service_gateway.agents.chat_workspace_group import MAX_EXTRA_REPOSITORIES
from ...service_gateway.agents.cli_turn import (
    CLI_FORK_FILE,
    CLI_SESSION_FILE,
    cli_turn_running,
    read_cli_file,
    runs_in_background,
)
from ...service_gateway.agents.command_groups import crashed_calls
from ...service_gateway.agents.generalist import ASK_USER_TOOL, cli_scratch_folder
from ...service_gateway.agents.late_helpers import open_late_calls
from ...service_gateway.agents.local_command_runner import LOST_APP_CLOSED, LOST_TIME_LIMIT
from ...service_gateway.agents.subagents import SUBAGENT_TOOL, lost_calls
from ...service_gateway.embedding_pipeline.embeddings import get_embedder
from ...storage.artifacts import release_conversation_artifacts
from ...storage.code_state import restore_lost_calls
from ...storage.models import (
    AgentCodeCallModel,
    AgentConversationModel,
    AgentMessageModel,
    AgentScratchFileModel,
    ChatForkModel,
    ChatMediaModel,
    ChatScheduleModel,
    ChatWorktreeModel,
    JobModel,
)
from ...storage.scratch_files import carry_scratch_files
from ...storage.tree_purge import purge_chats
from ...worker.chat_schedules import delete_chat_schedules, lock_chats, schedule_marks
from ..auth import AuthenticatedUser, get_authenticated_user
from ..chat_access import may_continue
from ..errors import DomainError
from ..model_router import is_hosted_key_pick
from ._chat_window import WITHOUT_TRAINING
from ._helpers import enforce_storage_quota
from .chat_environments import usable_environment
from .chat_media import attach_media_to_chat, tool_media_ids
from .connectors import local_folder
from .late_subagents import (
    AUTHOR_KEY,
    author_mark,
    late_work_runs,
    oldest_late_reply,
    with_lost_ends,
    without_author,
)

logger = logging.getLogger(__name__)

_WORDS = re.compile(r"\w+")
_HYPHENATED = re.compile(r"\w+(?:-\w+)+")
# SQL trims only the space by default. These are all the characters that str.strip() removes;
# U+3000 is the last one, and a test checks that.
_WHITESPACE = "".join(char for char in map(chr, range(0x3001)) if char.isspace())

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
MAX_LIST = 100
DEFAULT_LIST = 50
MAX_MESSAGE_PAGE = 200
LOCAL_PROVIDER = "local"
# The end that a fork gives the copy of a call whose work still runs for the source chat.
_LOST_SOURCE_CHAT = "stays_in_source"
ACTIVITY_WORKING = "working"
ACTIVITY_APPROVAL = "approval"
ACTIVITY_QUESTION = "question"
# A live turn rewrites ``activity_at`` every ACTIVITY_BEAT_SECONDS. A working or
# approval state with no write for ACTIVITY_STALE_SECONDS belongs to a turn that
# crashed or lost its stream, so the list reads it as idle. A question waits
# for the user, so it never goes stale; the next turn replaces it. A turn
# that ran at the same time as another turn of the chat stores its end state
# with an ``activity_at`` ACTIVITY_STALE_SECONDS in the future: the other turn
# may still run, so the chat counts as busy until that time.
ACTIVITY_BEAT_SECONDS = 30
ACTIVITY_STALE_SECONDS = 90
# On the user row of a turn from its start to its end. The turn has the id of that row.
TURN_RUNS_KEY = "turn_runs"
TURN_ID_TEXT = (
    "The id of the reader's own turn that runs now, in a chat that they own; else null. A client can follow the "
    "events of a turn that was sent with ``detach``. The events route answers 410 for another turn."
)
ENVIRONMENT_ID_TEXT = "The environment of the chat's sandboxes, or null for the owner's default."
EXTRA_REPOSITORIES_TEXT = "The GitHub repositories that the user added to the chat's own one."
FORKED_FROM_TEXT = "The chat that this one is a fork of, or null. Only the owner sees it."
MAX_TITLE = 200
_FORK_SUFFIX = " fork"


# The repository or local folder a chat is about. A ``local`` binding names the
# folder in ``repo_path``; a host binding names ``owner/name`` in ``repository``.
# A local chat with ``env_mode`` "worktree" works in a worktree of that folder: the one in
# ``worktree_path``, or a new one from ``worktree_base``. Git gives ``worktree_branch``.
class ConversationWorkspace(BaseModel):
    repo_provider: Literal["github", "gitlab", "local"]
    repository: str | None = Field(default=None, max_length=255)
    repo_path: str | None = Field(default=None, max_length=4096)
    repo_branch: str | None = Field(default=None, max_length=255)
    env_mode: Literal["local", "worktree"] | None = None
    worktree_path: str | None = Field(default=None, max_length=4096)
    worktree_branch: str | None = Field(default=None, max_length=255)
    worktree_base: str | None = Field(default=None, max_length=255)
    worktree_from_origin: bool | None = None

    @model_validator(mode="after")
    def _one_source(self) -> ConversationWorkspace:
        """Keep exactly the source field that the provider uses, stripped, and the branch of a repository.

        Returns:
            The binding with its source field and branch stripped.

        Raises:
            ValueError: When the provider's source field is blank, the other
                field is set, or a local folder has a branch.
        """
        local = self.repo_provider == LOCAL_PROVIDER
        used, unused = ("repo_path", "repository") if local else ("repository", "repo_path")
        value = (getattr(self, used) or "").strip()
        if not value:
            raise ValueError(f"{used} is required for repo_provider {self.repo_provider!r}")
        if getattr(self, unused) is not None:
            raise ValueError(f"{unused} must be null for repo_provider {self.repo_provider!r}")
        setattr(self, used, value)
        # A folder has no branch to pick; a blank branch is the repository's default branch.
        branch = (self.repo_branch or "").strip()
        if local and branch:
            raise ValueError("repo_branch must be null for repo_provider 'local'")
        self.repo_branch = branch or None
        if self.env_mode == "worktree" and not local:
            raise ValueError("env_mode 'worktree' needs repo_provider 'local'")
        in_worktree = self.env_mode == "worktree"
        self.worktree_path = (in_worktree and self.worktree_path) or None
        self.worktree_branch = (in_worktree and self.worktree_branch) or None
        self.worktree_base = (in_worktree and self.worktree_base) or None
        self.worktree_from_origin = self.worktree_from_origin if in_worktree else None
        return self


# A GitHub repository that the user added to the chat's own one.
class ExtraRepository(BaseModel):
    # The name becomes a part of the host's address and of a folder name, so "." and ".." must not pass.
    repository: str = Field(max_length=140, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_-]*/\.{0,2}[A-Za-z0-9_-][A-Za-z0-9._-]*$")
    repo_branch: str | None = Field(default=None, max_length=255)


# The source of a fork. ``id`` is null when the owner has no such chat any more; ``title`` is then its last known
# title. ``user_turns`` counts the user messages that the fork took over.
class ForkSource(BaseModel):
    id: str | None
    title: str
    user_turns: int


class ConversationSummary(BaseModel):
    """List-row projection of an agent conversation."""

    id: str
    title: str
    pinned: bool
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    preview: str | None = Field(default=None, description="Trimmed first user message.")
    workspace: ConversationWorkspace | None = None
    environment_id: str | None = Field(default=None, description=ENVIRONMENT_ID_TEXT)
    extra_repositories: list[ExtraRepository] | None = Field(default=None, description=EXTRA_REPOSITORIES_TEXT)
    activity: Literal["idle", "working", "waiting"] = Field(
        default="idle", description="What the chat's latest turn does now; waiting means it needs the user."
    )
    last_seen_at: datetime | None = Field(default=None, description="When the owner last read the chat.")
    background_running: int = Field(
        default=0, description="Commands and CLI tasks that still run after their tool call; the desktop app only."
    )
    schedule: Literal["active", "needs_user"] | None = Field(
        default=None,
        description="Whether a loop or a scheduled run is set up on the chat, and whether it needs the user.",
    )
    start_mark: str | None = Field(
        default=None,
        description="Changes with each start step of the running turn's sandbox; null when no sandbox starts in it.",
    )
    turn_id: str | None = Field(default=None, description=TURN_ID_TEXT)
    forked_from: ForkSource | None = Field(default=None, description=FORKED_FROM_TEXT)


class PaneTab(BaseModel):
    """One open tab of the chat pane."""

    id: str = Field(min_length=1, max_length=200)
    # A free string: a kind this server does not know stays, so a newer client keeps its tabs.
    kind: str = Field(min_length=1, max_length=32)
    ref: str | None = Field(default=None, max_length=512)
    pinned: bool = False
    preview: bool = False


class PaneTabs(BaseModel):
    """The chat pane's open tabs and the active one, as the client last saved them."""

    tabs: list[PaneTab] = Field(default_factory=list, max_length=50)
    # Not checked against ``tabs``: a fixed tab of the pane can be active and is not in the list.
    active: str | None = Field(default=None, max_length=200)


class ConversationDetail(BaseModel):
    """Full conversation with ordered messages."""

    id: str
    title: str
    pinned: bool
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[ConversationMessage]
    workspace: ConversationWorkspace | None = None
    environment_id: str | None = Field(default=None, description=ENVIRONMENT_ID_TEXT)
    extra_repositories: list[ExtraRepository] | None = Field(default=None, description=EXTRA_REPOSITORIES_TEXT)
    pane_tabs: PaneTabs | None = Field(default=None, description="The chat pane's saved tabs, or null when none.")
    tool_names: list[str] = Field(default_factory=list, description="The offered tools that the chat's text names.")
    owned: bool = Field(description="Whether the reader owns the chat; the skills of a guest do not load in it.")
    # Absent and not null in a whole chat, whose body must stay as it was before pages.
    has_more: bool | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Whether the chat has older messages than this page. Only a read with ``limit`` has it.",
    )
    open_from: int | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="The messages from the one with this id on can still change, as a turn or a subagent works or left "
        "calls that come back later. Only a read with ``limit`` has it, and only until then. It does not cover the "
        "state of a background command.",
    )
    turn_id: str | None = Field(default=None, description=TURN_ID_TEXT)
    own_key_model: str | None = Field(
        default=None,
        description="The saved-key model of the chat's last reply, when the reader sent that turn.",
    )
    forked_from: ForkSource | None = Field(default=None, description=FORKED_FROM_TEXT)


class ConversationMessage(BaseModel):
    """One persisted turn — mirrors the frontend ``AgentMessage`` shape."""

    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    model: str | None = None
    # The concrete model behind an auto-routed turn, from router_metadata.
    served_model: str | None = None
    # Token usage, cost and timing of the turn, from router_metadata.
    stats: dict[str, Any] | None = None
    # What the agent said it would do that turn, from router_metadata.
    plan: str | None = None
    # Whether the plan came from a plan-mode turn, so the user can run it, from router_metadata.
    proposed_plan: bool | None = None
    # A host CLI's progress text and its last to-do list, from router_metadata.
    commentary: str | None = None
    # The schedule that sent this user turn by itself, ``{"id", "title"}``, from router_metadata.
    scheduled: dict[str, str] | None = None
    # True for a user message sent into a running turn, from router_metadata.
    steer: bool | None = None
    # The same text cut at the tool calls: ``{text, toolsBefore}`` per part, from router_metadata.
    narration: list[dict[str, Any]] | None = None
    todos: dict[str, Any] | None = None
    # The turn's thinking rows (reasoning, timing, summary), from router_metadata.
    thinking: list[dict[str, Any]] | None = None
    # The host CLI's notices with their arrival time ``at`` (ms), from router_metadata.
    notices: list[dict[str, Any]] | None = None
    # The chat compaction that starts at this user turn, from router_metadata.
    compaction: dict[str, Any] | None = None
    # The cost of summary calls that stored no compaction, from router_metadata.
    side_cents: float | None = None
    # The files attached to a user turn (id, name, kind), from router_metadata.
    media: list[dict[str, Any]] | None = None
    # The models tagged in a user turn (value, label), from router_metadata.
    model_tags: list[dict[str, Any]] | None = None
    # The [start, end] places in a user turn's content that the user did not write, from router_metadata.
    model_parts: list[list[int]] | None = None
    # How the chat's sandbox started in this user turn, from router_metadata. Only the owner gets it.
    start_steps: list[dict[str, Any]] | None = None
    # The row id; a compaction names the user message it starts at by this id.
    id: int | None = None
    created_at: datetime


class ConversationPatchRequest(BaseModel):
    """Partial update — at least one of ``title`` or ``pinned`` required."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    pinned: bool | None = None
    # Explicit null unbinds the chat; an absent field keeps its binding.
    workspace: ConversationWorkspace | None = None
    # Replaces the saved tabs; an explicit null clears them. A tab change is not chat activity.
    pane_tabs: PaneTabs | None = None
    # The caller's environment for the chat's next sandbox; an explicit null goes back to the default one.
    environment_id: str | None = Field(default=None, max_length=36)
    # Replaces the added repositories; an explicit null removes them all.
    extra_repositories: list[ExtraRepository] | None = Field(default=None, max_length=MAX_EXTRA_REPOSITORIES)


# Fork keeps every turn before the user turn with this 0-based number.
class ConversationForkRequest(BaseModel):
    user_turns: int = Field(ge=0)


# The patch fields that can be sent as null.
_OWNER_FIELDS = {"workspace", "pane_tabs", "environment_id", "extra_repositories"}


_ChatView = TypeVar("_ChatView", ConversationSummary, ConversationDetail)


def _owns(row: AgentConversationModel, reader: str | None) -> bool:
    """Tell whether the reader owns the chat.

    Args:
        row: The chat.
        reader: Who gets the answer, or None for a view that nobody owns.

    Returns:
        True for the owner.
    """
    return reader is not None and reader.strip().lower() == row.username.strip().lower()


def _for_reader(view: _ChatView, row: AgentConversationModel, reader: str | None) -> _ChatView:
    """Keep the owner's private fields only for the owner.

    Args:
        view: The projected chat.
        row: The chat that it shows.
        reader: Who gets the answer, or None for a view that shows them to nobody.

    Returns:
        The same view for the owner, else one without the repository binding,
        the environment, the mark of the sandbox start, the running turn, the
        source of a fork and the pane tabs (which can hold a local path).
    """
    if _owns(row, reader):
        return view
    private = {"workspace", "environment_id", "extra_repositories", "start_mark", "pane_tabs", "turn_id", "forked_from"}
    hidden = private & type(view).model_fields.keys()
    return view.model_copy(update=dict.fromkeys(hidden))


def _row_to_summary(
    row: AgentConversationModel,
    preview: str | None,
    reader: str,
    start_mark: str | None = None,
    schedule: Literal["active", "needs_user"] | None = None,
    turn_id: str | None = None,
    forked_from: ForkSource | None = None,
    worktree: ChatWorktreeModel | None = None,
) -> ConversationSummary:
    """Project an ORM row + optional preview text into the list-response shape.

    Args:
        row: Loaded ``AgentConversationModel``.
        preview: First user message text (already truncated), or ``None``.
        reader: Who gets the answer; only the owner gets the private fields.
        start_mark: The chat's mark from :func:`_running_turns`.
        schedule: The mark of the chat's schedules, or ``None``.
        turn_id: The chat's running turn from :func:`_running_turns`.
        forked_from: The chat's source from :func:`_fork_sources`.
        worktree: The chat's worktree record, or ``None``.

    Returns:
        The serializable summary the route returns.
    """
    summary = ConversationSummary(
        id=cast(str, row.id),
        title=cast(str, row.title),
        pinned=cast(bool, row.pinned),
        archived_at=cast("datetime | None", row.archived_at),
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
        preview=preview,
        workspace=row_workspace(row, worktree),
        environment_id=row.environment_id,
        extra_repositories=row_extra_repositories(row) or None,
        activity=row_activity(row),
        background_running=running_background_count(row.id),
        last_seen_at=row.last_seen_at,
        schedule=schedule,
        start_mark=start_mark,
        turn_id=turn_id,
        forked_from=forked_from,
    )
    return _for_reader(summary, row, reader)


def _offers_choices(question: Any) -> bool:
    """Tell whether one asked question offers two or more labelled options.

    Args:
        question: One ``{"question", "options", ...}`` entry of an ``ask_user`` result.

    Returns:
        Whether the user can pick an answer for it.
    """
    options = question.get("options") if isinstance(question, dict) else None
    if not isinstance(options, list):
        return False
    labels = [o.get("label") for o in options if isinstance(o, dict)]
    return sum(1 for label in labels if isinstance(label, str) and label.strip()) >= 2


def _asked_question(calls: list[dict[str, Any]]) -> bool:
    """Tell whether a turn ends on questions with answers to pick; mirrors the frontend ``askedQuestions``.

    Args:
        calls: The turn's tool calls, in order.

    Returns:
        Whether the latest finished ``ask_user`` call offers a question with two or more labelled options.
    """
    call = next((c for c in reversed(calls) if c.get("tool") == ASK_USER_TOOL and c.get("status") == "done"), None)
    result = (call.get("payload") or {}).get("result") if call else None
    if not isinstance(result, dict):
        return False
    # Results stored before SKY-1198 hold one ``{"question", "options"}``.
    questions = result.get("questions")
    return any(_offers_choices(q) for q in (questions if isinstance(questions, list) else [result]))


def ends_on_question(role: str, tool_calls: list[dict[str, Any]] | None) -> bool:
    """Tell whether a chat whose newest message is this one waits on a question, as the app shows it.

    Args:
        role: The newest message's role.
        tool_calls: The newest message's tool calls.

    Returns:
        Whether the message is an assistant reply that ends on a question.
    """
    return role == "assistant" and _asked_question(tool_calls or [])


def row_activity(row: AgentConversationModel) -> Literal["idle", "working", "waiting"]:
    """Read what a conversation's latest turn does now.

    Args:
        row: Loaded ``AgentConversationModel``.

    Returns:
        ``waiting`` for a question or a fresh approval, ``working`` for a turn
        with a fresh heartbeat, else ``idle``.
    """
    if row.activity == ACTIVITY_QUESTION:
        return "waiting"
    if row.activity not in (ACTIVITY_WORKING, ACTIVITY_APPROVAL) or row.activity_at is None:
        return "idle"
    if datetime.now(UTC) - as_utc(row.activity_at) > timedelta(seconds=ACTIVITY_STALE_SECONDS):
        return "idle"
    return "waiting" if row.activity == ACTIVITY_APPROVAL else "working"


def turn_may_run(row: AgentConversationModel) -> bool:
    """Tell whether a turn of the chat may still run.

    Args:
        row: Loaded ``AgentConversationModel``.

    Returns:
        True for a working or approval state with a fresh heartbeat, and
        for an end state whose ``activity_at`` is still in the future.
    """
    if row.activity_at is not None and as_utc(row.activity_at) > datetime.now(UTC):
        return True
    return row.activity != ACTIVITY_QUESTION and row_activity(row) != "idle"


def follow_up_must_wait(row: AgentConversationModel) -> bool:
    """Tell whether a pull request's follow-up may not start a turn in the chat now.

    Args:
        row: Loaded ``AgentConversationModel``.

    Returns:
        True while a turn may run, and while the agent's question waits for the user: a turn that nobody
        asked for would remove the question.
    """
    return row.activity == ACTIVITY_QUESTION or turn_may_run(row)


def row_workspace(
    row: AgentConversationModel, worktree: ChatWorktreeModel | None = None
) -> ConversationWorkspace | None:
    """Read a conversation's repository or local folder binding.

    Args:
        row: Loaded ``AgentConversationModel``.
        worktree: The chat's worktree record; ``None`` for a chat that works in the folder itself.

    Returns:
        The binding, or ``None`` for an unbound chat or a host that Skynet no longer supports.
    """
    if not row.repo_provider:
        return None
    try:
        return ConversationWorkspace.model_validate(
            {
                "repo_provider": row.repo_provider,
                "repository": row.repository,
                "repo_path": row.repo_path,
                "repo_branch": row.repo_branch,
            }
            | (
                {
                    "env_mode": "worktree",
                    "worktree_path": worktree.worktree_path,
                    "worktree_branch": worktree.branch,
                    "worktree_base": worktree.base,
                    "worktree_from_origin": worktree.from_origin,
                }
                if worktree is not None and row.repo_provider == LOCAL_PROVIDER
                else {}
            )
        )
    except ValidationError:
        # A chat saved with a retired host must still load and list.
        return None


def bind_workspace(row: AgentConversationModel, workspace: ConversationWorkspace | None) -> None:
    """Store a conversation's binding, or clear it, after the local folder check.

    The binding only names the source. The agent's file tools check the
    folder again on every read, so storing it gives no file access.

    Args:
        row: The conversation to bind; the caller commits it.
        workspace: The new binding, or ``None`` to unbind the chat.

    Raises:
        DomainError: 400 ``local.not_available`` for a local folder outside
            desktop local mode; 400 ``connectors.invalid_ref`` or
            ``local.folder_not_picked`` for a folder the app may not read.
    """
    if workspace is not None and workspace.repo_provider == LOCAL_PROVIDER:
        # The local folder routes answer 404 here; a 404 on a chat PATCH would read as an unknown chat.
        if not settings.local_mode:
            raise DomainError("local.not_available", status=400)
        local_folder(cast(str, workspace.repo_path))
    row.repo_provider = cast(Any, workspace.repo_provider if workspace else None)
    row.repository = cast(Any, workspace.repository if workspace else None)
    row.repo_path = cast(Any, workspace.repo_path if workspace else None)
    row.repo_branch = cast(Any, workspace.repo_branch if workspace else None)
    if row.repo_provider != "github":
        row.extra_repositories = None
    elif row.extra_repositories:
        # Two copies of one repository would open two pull requests for the same files.
        own = (row.repository or "").lower()
        row.extra_repositories = [
            extra.model_dump() for extra in row_extra_repositories(row) if extra.repository.lower() != own
        ] or None


def worktree_error(error: WorktreeError) -> DomainError:
    """Give the API error of a worktree failure.

    Args:
        error: The failure.

    Returns:
        The error, with the reason as its message.
    """
    status = {"agent.worktree.invalid": 422, "agent.worktree.create_failed": 502, "agent.worktree.remove_failed": 502}
    answer = DomainError(error.code, status=status.get(error.code, 409), message=error.message)
    answer.detail = error.message
    return answer


def bind_worktree(session: Session, row: AgentConversationModel, workspace: ConversationWorkspace | None) -> None:
    """Store where a local chat works: in its folder or in a worktree. Call it after :func:`bind_workspace`.

    A chat with messages keeps its place, because its CLI session belongs to that folder.

    Args:
        session: Active SQLAlchemy session that holds the row; the caller commits it.
        row: The conversation.
        workspace: The new binding, or ``None`` for an unbound chat.

    Raises:
        DomainError: 409 ``agent.workspace.locked`` for a change after the first message, and 422
            ``agent.worktree.invalid`` for a path that is not a worktree of the project.
    """
    wants = workspace is not None and workspace.env_mode == "worktree"
    record = chat_worktrees.get(session, row.id)
    if record is None and not wants:
        return
    if session.query(AgentMessageModel.id).filter(AgentMessageModel.conversation_id == row.id).first() is not None:
        kept = row_workspace(row, record) if record is not None and row.repo_path == record.project_path else None
        sent = workspace.model_dump(exclude={"worktree_branch"}, exclude_none=True) if workspace is not None else {}
        if kept is None or not sent or sent.items() - kept.model_dump().items():
            error = DomainError("agent.workspace.locked", status=409)
            error.detail = "The chat already works in its folder. Start a new chat to change it."
            raise error
        return
    try:
        chat_worktrees.bind(
            session,
            row.id,
            row.username,
            workspace.repo_path if workspace is not None and wants else None,
            path=workspace.worktree_path if workspace is not None else None,
            base=workspace.worktree_base if workspace is not None else None,
            from_origin=bool(workspace is not None and workspace.worktree_from_origin),
        )
    except WorktreeError as error:
        raise worktree_error(error) from error


def _drop_checkpoints(folders: Mapping[str, str]) -> None:
    """Drop the file checkpoints of deleted chats. A failure leaves only unused refs behind.

    Args:
        folders: The project folder of each deleted local chat. A worktree shares its refs.
    """
    for conversation_id, folder in folders.items():
        try:
            if is_picked(folder, settings.local_state_dir):
                asyncio.run(chat_checkpoints.delete(Path(folder), conversation_id))
        except (OSError, chat_checkpoints.CheckpointError):
            logger.warning("Could not drop the file checkpoints of a deleted chat", exc_info=True)


def _checkpoint_folder(row: AgentConversationModel) -> dict[str, str]:
    """Give the folder that can hold a chat's file checkpoints.

    Args:
        row: The conversation.

    Returns:
        The project folder by chat id; empty for a chat with no local folder.
    """
    local = settings.local_mode and row.repo_provider == LOCAL_PROVIDER and row.repo_path
    return {row.id: row.repo_path or ""} if local else {}


def row_extra_repositories(row: AgentConversationModel) -> list[ExtraRepository]:
    """Read the repositories that the user added to the chat's own one.

    Args:
        row: The conversation.

    Returns:
        The repositories in the user's order.
    """
    return [ExtraRepository.model_validate(extra) for extra in row.extra_repositories or []]


def add_repositories(row: AgentConversationModel, extras: Sequence[ExtraRepository]) -> None:
    """Replace the repositories that the user added to the chat's own one.

    The list only names them. Each turn asks the host again whether the user may read each one.

    Args:
        row: The conversation; the caller commits it.
        extras: The new list; an empty one removes them all.

    Raises:
        DomainError: 400 when the chat has no GitHub repository of its own, or a repository is there twice.
    """
    if extras and row.repo_provider != "github":
        raise DomainError("agent.conversation.extra_needs_github", status=400)
    names = [(row.repository or "").lower(), *(extra.repository.lower() for extra in extras)]
    for index, extra in enumerate(extras, start=1):
        if names[index] in names[:index]:
            raise DomainError("agent.conversation.extra_twice", status=400, repository=extra.repository)
    row.extra_repositories = [
        {"repository": extra.repository, "repo_branch": (extra.repo_branch or "").strip() or None} for extra in extras
    ] or None


def carry_scratch(engine: Any, conversation_id: str, workspace: ConversationWorkspace | None) -> dict[str, int] | None:
    """Copy a chat's scratch files into the local folder it was just bound to.

    Call it after :func:`bind_workspace` is committed. A repository cannot
    take the files, so they stay with the chat.

    Args:
        engine: The engine that holds the chat.
        conversation_id: The chat's id.
        workspace: The stored binding.

    Returns:
        The counts of :func:`carry_scratch_files`, or ``None`` for no local folder.
    """
    if workspace is None or workspace.repo_provider != LOCAL_PROVIDER:
        return None
    return carry_scratch_files(engine, conversation_id, local_folder(cast(str, workspace.repo_path)))


def create_agent_history_router(*, job_store) -> APIRouter:
    """Build the agent-history router.

    Args:
        job_store: Job-store instance whose ORM session backs the routes.

    Returns:
        A FastAPI ``APIRouter`` exposing list / get / patch / archive routes.
    """
    router = APIRouter()

    @router.get(
        "/agent/conversations",
        response_model=list[ConversationSummary],
        summary="List the caller's agent conversations",
    )
    def list_conversations(
        user: AuthenticatedUserDep,
        q: str | None = Query(
            default=None,
            max_length=200,
            description="Case-insensitive substring match against title or message content.",
        ),
        pinned: bool | None = Query(
            default=None,
            description="When set, filter to pinned (true) or unpinned (false) rows only.",
        ),
        previews: bool = Query(default=True, description="Set to false to leave every ``preview`` null."),
        limit: int = Query(default=DEFAULT_LIST, ge=1, le=MAX_LIST),
        offset: int = Query(default=0, ge=0),
    ) -> list[ConversationSummary]:
        """Return the caller's conversations, newest activity first.

        Pinned rows sort to the top regardless of ``updated_at`` so they
        stay visible as the user accumulates threads.

        Args:
            user: Authenticated caller; only their conversations are returned.
            q: Optional case-insensitive substring filter on title.
            pinned: Optional pinned/unpinned filter.
            previews: Whether to look up the first user message of each chat.
            limit: Page size, clamped to ``MAX_LIST``.
            offset: Number of rows to skip for paging.

        Returns:
            A list of ``ConversationSummary`` rows, pinned first then newest.
        """
        # The saved pane tabs can be large, and no list row shows them.
        no_tabs = defer(AgentConversationModel.pane_tabs)
        with Session(job_store.engine) as session:
            query_clean = (q or "").strip()
            if query_clean and _can_use_semantic_search(session, user.username):
                ranked_ids = _semantic_conversation_ids(
                    session, user.username, query_clean, pinned=pinned, cap=MAX_LIST * 2
                )
                if ranked_ids is not None:
                    page_ids = ranked_ids[offset : offset + limit]
                    if not page_ids:
                        return []
                    rows_by_id = {
                        cast(str, row.id): row
                        for row in session.query(AgentConversationModel)
                        .options(no_tabs)
                        .filter(AgentConversationModel.id.in_(page_ids))
                        .all()
                    }
                    ordered = [rows_by_id[i] for i in page_ids if i in rows_by_id]
                    texts = _fetch_previews(session, list(rows_by_id.keys())) if previews else {}
                    marks, turns = _running_turns(session, ordered, user.username)
                    schedules = schedule_marks(session, page_ids)
                    sources = _fork_sources(session, page_ids, user.username)
                    trees = chat_worktrees.load(session, page_ids)
                    return [
                        _row_to_summary(
                            r,
                            texts.get(r.id),
                            user.username,
                            marks.get(r.id),
                            schedules.get(r.id),
                            turns.get(r.id),
                            sources.get(r.id),
                            trees.get(r.id),
                        )
                        for r in ordered
                    ]
            query = (
                session.query(AgentConversationModel)
                .options(no_tabs)
                .filter(AgentConversationModel.username == user.username)
            )
            if pinned is not None:
                query = query.filter(AgentConversationModel.pinned == pinned)
            if query_clean:
                like = f"%{query_clean}%"
                matching_conv_ids = (
                    session.query(AgentMessageModel.conversation_id)
                    .filter(AgentMessageModel.content.ilike(like), AgentMessageModel.content != WAKE_MARK)
                    .distinct()
                    .subquery()
                )
                query = query.filter(
                    or_(
                        AgentConversationModel.title.ilike(like),
                        AgentConversationModel.id.in_(matching_conv_ids),
                    )
                )
            rows = (
                query.order_by(
                    AgentConversationModel.pinned.desc(),
                    AgentConversationModel.updated_at.desc(),
                )
                .offset(offset)
                .limit(limit)
                .all()
            )
            if not rows:
                return []
            ids = [cast(str, r.id) for r in rows]
            texts = _fetch_previews(session, ids) if previews else {}
            marks, turns = _running_turns(session, rows, user.username)
            schedules = schedule_marks(session, [r.id for r in rows])
            sources = _fork_sources(session, ids, user.username)
            trees = chat_worktrees.load(session, ids)
            return [
                _row_to_summary(
                    r,
                    texts.get(r.id),
                    user.username,
                    marks.get(r.id),
                    schedules.get(r.id),
                    turns.get(r.id),
                    sources.get(r.id),
                    trees.get(r.id),
                )
                for r in rows
            ]

    @router.get(
        "/agent/conversations/{conversation_id}",
        response_model=ConversationDetail,
        summary="Fetch a single conversation with its full message history",
    )
    def get_conversation(
        conversation_id: str,
        user: AuthenticatedUserDep,
        limit: Annotated[
            int | None,
            Query(ge=1, le=MAX_MESSAGE_PAGE, description="Return only this many of the newest stored messages."),
        ] = None,
        before_id: Annotated[
            int | None,
            # The largest id that the column can hold.
            Query(ge=1, le=2**31 - 1, description="With ``limit``: return only messages before the one with this id."),
        ] = None,
    ) -> ConversationDetail:
        """Return the named conversation and every persisted turn in order.

        With ``limit``, ``messages`` is one page and ``has_more`` tells whether older
        messages exist. The next page takes the first message's ``id`` as ``before_id``.
        A reply that Skynet lost has no ``id``. It follows its turn's last message
        and does not count in ``limit``. ``tool_names`` covers only the page.

        A page with ``open_from`` is not final: when that work ends, parts of a reply
        can take places between messages that the client has. When a later read has no
        ``open_from`` or a larger one, read again from the newest page down to the first
        message whose ``id`` is the old ``open_from`` or smaller.

        ``open_from`` does not cover a background command, which can run for hours. A page
        whose message has a call without an end shows its state at the read. Read that page
        again to see the state now.

        Args:
            conversation_id: UUID of the conversation to load.
            user: Authenticated caller; must own the conversation or hold
                its ``editor`` grant.
            limit: The most stored messages to return; None returns them all.
            before_id: The oldest message that the client has, which the page ends before.

        Returns:
            A ``ConversationDetail`` carrying the thread header plus messages
            ordered ``created_at`` ascending. An editor who is not the owner
            gets no ``workspace``, ``environment_id`` or ``pane_tabs``.

        Raises:
            DomainError: 404 when unknown, 403 when the caller may not open it,
                422 for ``before_id`` with no ``limit``, 404 when the chat has
                no message ``before_id``.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if not may_continue(session, row, user.username):
                raise DomainError("agent.conversation.forbidden", status=403)
            if before_id is not None and limit is None:
                raise DomainError("agent.conversation.before_id_requires_limit", status=422)
            if not turn_may_run(row) and restore_lost_calls(
                session, conversation_id, partial(late_work_runs, session, conversation_id)
            ):
                session.commit()
            detail = conversation_detail(
                session, row, reader=user.username, own=row.username == user.username, limit=limit, before_id=before_id
            )
            _end_lost_work(detail.id, detail.messages)
            return detail

    @router.patch(
        "/agent/conversations/{conversation_id}",
        response_model=ConversationSummary,
        summary="Rename, pin/unpin or bind a conversation",
    )
    def patch_conversation(
        conversation_id: str,
        req: ConversationPatchRequest,
        user: AuthenticatedUserDep,
        request: Request,
    ) -> ConversationSummary:
        """Patch ``title``, ``pinned``, ``workspace`` and/or ``pane_tabs`` on an owned conversation.

        Args:
            conversation_id: UUID of the conversation to patch.
            req: Partial update body; at least one field must be supplied.
                An explicit ``workspace: null`` unbinds the chat; an explicit
                ``pane_tabs: null`` clears the saved tabs.
            user: Authenticated caller; must own the row. A member with the
                ``editor`` grant may change only the title.
            request: The HTTP request, which tells whether a pairing link signed the browser in.

        Returns:
            The updated row projected as ``ConversationSummary``.

        Raises:
            DomainError: 422 when no field supplied, 404 when unknown,
                403 when the caller may not make the change, 400 when a local
                folder binding is refused (see :func:`bind_workspace`) or an
                added repository does not fit the chat.
        """
        sent = req.model_fields_set
        if req.title is None and req.pinned is None and not sent & _OWNER_FIELDS:
            raise DomainError("agent.conversation.patch_requires_field", status=422)
        # The environments and the repository connector belong to the owner's cloud account, which a pairing link
        # does not open.
        if getattr(request.state, "paired_scopes", None) is not None and (
            req.environment_id
            or req.extra_repositories
            or (req.workspace is not None and req.workspace.repo_provider != LOCAL_PROVIDER)
        ):
            raise DomainError("local.not_available", status=403)
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if row.username != user.username and (sent - {"title"} or not may_continue(session, row, user.username)):
                raise DomainError("agent.conversation.forbidden", status=403)
            if req.title is not None:
                row.title = cast(Any, req.title.strip())
            if req.pinned is not None:
                row.pinned = cast(Any, req.pinned)
            if "workspace" in req.model_fields_set:
                bind_workspace(row, req.workspace)
                bind_worktree(session, row, req.workspace)
            if "extra_repositories" in sent:
                add_repositories(row, req.extra_repositories or [])
            if "environment_id" in sent:
                row.environment_id = (
                    usable_environment(session, user.username, req.environment_id).id if req.environment_id else None
                )
            if "pane_tabs" in sent:
                row.pane_tabs = cast(Any, req.pane_tabs.model_dump() if req.pane_tabs is not None else None)
            # Saving the open tabs alone does not move the chat up the list or mark it changed.
            if req.title is not None or req.pinned is not None or sent & {"workspace", "extra_repositories"}:
                # A rename or pin is the user's own change: a read chat stays read.
                mark_changed(row)
            session.commit()
            session.refresh(row)
            if "workspace" in req.model_fields_set:
                carry_scratch(job_store.engine, conversation_id, req.workspace)
            marks, turns = _running_turns(session, [row], user.username)
            sources = _fork_sources(session, [row.id], user.username)
            return _row_to_summary(
                row,
                None,
                user.username,
                marks.get(row.id),
                turn_id=turns.get(row.id),
                forked_from=sources.get(row.id),
                worktree=chat_worktrees.get(session, row.id),
            )

    @router.post(
        "/agent/conversations/{conversation_id}/seen",
        status_code=204,
        summary="Mark a conversation read",
    )
    def mark_conversation_seen(conversation_id: str, user: AuthenticatedUserDep) -> None:
        """Store now as the time the owner last read the conversation.

        Args:
            conversation_id: UUID of the conversation the user read.
            user: Authenticated caller; must own the row or hold its
                ``editor`` grant.

        Raises:
            DomainError: 404 when unknown, 403 when the caller may not open it.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if row.username != user.username:
                if not may_continue(session, row, user.username):
                    raise DomainError("agent.conversation.forbidden", status=403)
                # The read mark is the owner's: an editor's read leaves it alone.
                return
            row.last_seen_at = cast(Any, datetime.now(UTC))
            session.commit()

    @router.delete(
        "/agent/conversations/{conversation_id}/seen",
        status_code=204,
        summary="Mark a conversation unread",
    )
    def mark_conversation_unseen(conversation_id: str, user: AuthenticatedUserDep) -> None:
        """Clear the owner's read mark, so every tab and device shows the chat unread.

        Args:
            conversation_id: UUID of the conversation to mark unread.
            user: Authenticated caller; must own the row or hold its
                ``editor`` grant.

        Raises:
            DomainError: 404 when unknown, 403 when the caller may not open it.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if row.username != user.username:
                if not may_continue(session, row, user.username):
                    raise DomainError("agent.conversation.forbidden", status=403)
                # The read mark is the owner's: an editor leaves it alone.
                return
            row.last_seen_at = None
            session.commit()

    @router.delete(
        "/agent/conversations/{conversation_id}",
        status_code=204,
        summary="Permanently delete a conversation and its messages",
    )
    def delete_conversation(conversation_id: str, user: AuthenticatedUserDep) -> None:
        """Delete an owned conversation row; messages cascade via FK.

        Args:
            conversation_id: UUID of the conversation to delete.
            user: Authenticated caller; must own the row.

        Raises:
            DomainError: 404 when unknown, 403 when the caller does not own it.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if row.username != user.username:
                raise DomainError("agent.conversation.forbidden", status=403)
            release_conversation_artifacts(session, [conversation_id])
            owner = lock_chats(session, AgentConversationModel.id == conversation_id).get(conversation_id)
            if owner is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if owner != user.username:
                raise DomainError("agent.conversation.forbidden", status=403)
            delete_chat_schedules(session, [conversation_id])
            _, _, snapshots = purge_chats(session, [conversation_id])
            chat_worktrees.forget_unmade(session, [conversation_id])
            folders = _checkpoint_folder(row)
            session.delete(row)
            session.commit()
        stop_deleted_chat(conversation_id)
        _drop_checkpoints(folders)
        drop_snapshots(snapshots, PaidSnapshots(job_store.engine, user.username))

    @router.post(
        "/agent/conversations/{conversation_id}/fork",
        response_model=ConversationSummary,
        summary="Copy the start of a conversation into a new conversation",
    )
    def fork_conversation(
        conversation_id: str,
        req: ConversationForkRequest,
        user: AuthenticatedUserDep,
    ) -> ConversationSummary:
        """Save a new conversation with copies of the turns before one user turn.

        Args:
            conversation_id: UUID of the source conversation.
            req: How many user turns, from the start, the fork keeps.
            user: Authenticated caller; must own the source conversation.

        Returns:
            The new conversation projected as ``ConversationSummary``.

        Raises:
            DomainError: 404 when unknown, 403 when the caller does not own it,
                409 ``agent.conversation.fork_running`` when a kept turn still runs,
                409 when the copies of its files would go over the storage quota,
                409 ``agent.media.changed`` when its files change during the fork,
                and 409 ``agent.conversation.fork_accounts`` when its CLI accounts cannot be copied.
            HTTPException: 404 when one of its files is deleted during the fork.
        """
        with Session(job_store.engine) as session:
            source = session.get(AgentConversationModel, conversation_id)
            if source is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if source.username != user.username:
                raise DomainError("agent.conversation.forbidden", status=403)
            msgs = (
                session.query(AgentMessageModel)
                .options(*WITHOUT_TRAINING)
                .filter(AgentMessageModel.conversation_id == source.id)
                .order_by(AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
                .all()
            )
            kept = turns_before_user_turn(msgs, req.user_turns)
            if turn_may_run(source) and any((m.router_metadata or {}).get(TURN_RUNS_KEY) for m in kept):
                raise DomainError("agent.conversation.fork_running", status=409)
            now = datetime.now(UTC)
            row = AgentConversationModel(
                id=str(uuid4()),
                username=user.username,
                title=_fork_title(source.title),
                pinned=False,
                archived_at=None,
                # A fork is about the same repository or folder as its source.
                repo_provider=source.repo_provider,
                repository=source.repository,
                repo_path=source.repo_path,
                repo_branch=source.repo_branch,
                environment_id=source.environment_id,
                extra_repositories=source.extra_repositories,
                had_other_writers=others_could_write(session, source.id),
                had_variables=source.had_variables,
                # The app shows the question of a last copied reply that asks one.
                activity=ACTIVITY_QUESTION if kept and ends_on_question(kept[-1].role, kept[-1].tool_calls) else None,
                created_at=now,
                updated_at=now,
                last_seen_at=now,
            )
            # The fork gets its own copies of the files, so deleting either
            # chat never removes a file that the other chat still shows. The
            # quota measure sweeps in its own transaction, so it runs before
            # the fork writes anything. The fork row is flushed before the
            # copies, because each copy names it.
            media_ids = [media_id for m in kept for media_id in _media_ids(m)]
            copied = sum(
                session.scalars(
                    select(ChatMediaModel.byte_size).where(
                        ChatMediaModel.id.in_(media_ids),
                        ChatMediaModel.username == user.username,
                        ChatMediaModel.conversation_id.is_not(None),
                    )
                )
            )
            if copied:
                enforce_storage_quota(job_store, user.username, copied)
            session.add(row)
            session.flush()
            _store_fork_source(session, source, row.id, sum(m.role == "user" for m in kept))
            chat_worktrees.inherit(session, source.id, row.id, user.username)
            held = attach_media_to_chat(session, job_store, user.username, media_ids, row.id, copied)
            # The wizard state stays on the source rows, so one turn never
            # counts twice in the training-ground export. The source chat paid
            # for its turns, so the copies carry no cost.
            session.add_all(
                AgentMessageModel(
                    conversation_id=row.id,
                    role=m.role,
                    # A copy's file paths name the fork's own copies of the files.
                    content=rewrite_paths(m.content, held),
                    tool_calls=calls,
                    model=m.model,
                    router_metadata=_fork_metadata(m.router_metadata, held),
                    allowed_tools=m.allowed_tools,
                    created_at=m.created_at,
                )
                for m, calls in zip(kept, _forked_tool_calls(source.id, kept, held), strict=True)
            )
            # The scratch store keys on the chat id, so the fork gets its own
            # copies of the files that its copied turns can name.
            session.add_all(
                AgentScratchFileModel(
                    conversation_id=row.id,
                    path=scratch.path,
                    content=scratch.content,
                    updated_at=scratch.updated_at,
                )
                for scratch in session.scalars(
                    select(AgentScratchFileModel).where(AgentScratchFileModel.conversation_id == source.id)
                ).all()
            )
            # Before the commit, so a fork that would lose its source's accounts leaves no chat.
            if settings.local_mode:
                _copy_accounts(conversation_id, row.id)
            session.commit()
            session.refresh(row)
            # Only the Mac app runs host CLIs; a hosted chat has no session file.
            if settings.local_mode:
                dropped_steer = any(is_steer(m) for m in msgs[len(kept) :])
                _copy_cli_session(conversation_id, row.id, kept_session_index(kept, dropped_steer))
            return _row_to_summary(
                row,
                _fetch_previews(session, [row.id]).get(row.id),
                user.username,
                forked_from=_fork_sources(session, [row.id], user.username).get(row.id),
                worktree=chat_worktrees.get(session, row.id),
            )

    @router.post(
        "/agent/conversations/bulk-delete",
        response_model=BulkDeleteByIdsResponse,
        summary="Delete many of the caller's conversations in one request",
    )
    def bulk_delete_conversations(body: BulkDeleteByIdsRequest, user: AuthenticatedUserDep) -> BulkDeleteByIdsResponse:
        """Delete a batch of the caller's conversations, reporting per-id outcomes.

        Duplicate ids are deduplicated. Ownership is enforced per id by
        ``username``: an id that is unknown or owned by someone else lands in
        ``skipped`` as ``not_found`` (the batch never 403s on one bad id);
        messages cascade via the FK on delete.

        Args:
            body: The bulk-delete request body carrying the conversation ids.
            user: Authenticated caller; only rows they own are deleted.

        Returns:
            A :class:`BulkDeleteByIdsResponse` listing deleted and skipped ids.
        """
        deleted: list[str] = []
        skipped: list[BulkDeleteByIdsSkipped] = []
        seen: set[str] = set()
        ordered_unique: list[str] = []
        for conversation_id in body.ids:
            if conversation_id in seen:
                continue
            seen.add(conversation_id)
            ordered_unique.append(conversation_id)
        if not ordered_unique:
            return BulkDeleteByIdsResponse(deleted=deleted, skipped=skipped)

        with Session(job_store.engine) as session:
            while True:
                owned = {
                    row.id: row
                    for row in session.query(AgentConversationModel).filter(
                        AgentConversationModel.id.in_(ordered_unique),
                        AgentConversationModel.username == user.username,
                    )
                }
                release_conversation_artifacts(session, list(owned))
                owners = lock_chats(session, AgentConversationModel.id.in_(list(owned)))
                if all(owner == user.username for owner in owners.values()):
                    break
                # A transfer won the lock: its chat stays and keeps its artifacts, so start again without it.
                session.rollback()
            delete_chat_schedules(session, list(owners))
            _, _, snapshots = purge_chats(session, list(owners))
            chat_worktrees.forget_unmade(session, list(owners))
            folders: dict[str, str] = {}
            for conversation_id in ordered_unique:
                row = owned.get(conversation_id)
                if row is None or conversation_id not in owners:
                    skipped.append(BulkDeleteByIdsSkipped(id=conversation_id, reason="not_found"))
                    continue
                folders |= _checkpoint_folder(row)
                session.delete(row)
                deleted.append(conversation_id)
            session.commit()
        for conversation_id in deleted:
            stop_deleted_chat(conversation_id)
        _drop_checkpoints(folders)
        drop_snapshots(snapshots, PaidSnapshots(job_store.engine, user.username))
        return BulkDeleteByIdsResponse(deleted=deleted, skipped=skipped)

    return router


def _forked_tool_calls(
    source_id: str, messages: Sequence[AgentMessageModel], held: Mapping[str, str]
) -> list[list[dict[str, Any]] | None]:
    """Copy the tool calls of a chat for its fork, with the ends of their background work that are known now.

    Work that is still open belongs to the source chat, which alone hears how it ends. The copy says so.

    Args:
        source_id: The source chat.
        messages: The source's stored turns that the fork keeps. They do not change.
        held: The fork's own file ids by the source's ids.

    Returns:
        The calls of each turn.
    """
    copies = [
        ConversationMessage(
            role=m.role,
            content="",
            tool_calls=m.tool_calls,
            created_at=m.created_at,
        )
        for m in messages
    ]
    _end_lost_work(source_id, copies)
    for copy in copies:
        for index, call in enumerate(copy.tool_calls or []):
            payload: dict[str, Any] = call.get("payload") or {}
            if copy.tool_calls and left_work_running(call) and not payload.get("backgroundEnd"):
                end: dict[str, Any] = {"backgroundEnd": "lost", "backgroundReason": _LOST_SOURCE_CHAT}
                payload = {**payload, **end}
                copy.tool_calls[index] = {**call, "payload": payload}
            if copy.tool_calls and payload.get("media"):
                media = [{**i, "id": held.get(i["id"], i["id"])} if i.get("id") else i for i in payload["media"]]
                copy.tool_calls[index] = {**call, "payload": {**payload, "media": media}}
    return [copy.tool_calls for copy in copies]


def _end_lost_work(conversation_id: str, messages: Sequence[ConversationMessage]) -> None:
    """Fill in how the background work of a chat stands when its rows have no stored end.

    A missing end names no cause. So a row says that the app closed only when the quit stored that, or when
    the crash record of its process proves it.

    Args:
        conversation_id: The chat.
        messages: Its turns, as the reader gets them. The stored rows do not change.
    """
    if settings.local_mode:
        _end_lost_background_calls(conversation_id, messages)
    _end_lost_shells(conversation_id, messages)


def _end_lost_background_calls(conversation_id: str, messages: Sequence[ConversationMessage]) -> None:
    """Show background work as lost when the CLI that ran it is gone and stored no end.

    Args:
        conversation_id: The chat.
        messages: Its turns, as the reader gets them. The stored rows do not change.
    """
    if cli_turn_running(local_workspace(conversation_id) / CLI_SESSION_FILE):
        return
    still_open = open_background_calls()
    crashed = crashed_calls()
    for message in messages:
        if message.tool_calls:
            message.tool_calls = [
                {
                    **call,
                    "payload": {
                        **(call.get("payload") or {}),
                        "backgroundEnd": "lost",
                        "backgroundReason": LOST_APP_CLOSED if call.get("id") in crashed else LOST_CLI_CLOSED,
                    },
                }
                if runs_in_background(call)
                # Skynet's own subagents are not the CLI's: ``with_lost_ends`` decides on them.
                and not (call.get("payload") or {}).get("late")
                and not (call.get("payload") or {}).get("backgroundEnd")
                and call.get("id") not in still_open
                else call
                for call in message.tool_calls
            ]


def _end_lost_shells(conversation_id: str, messages: Sequence[ConversationMessage]) -> None:
    """Fill in how a Skynet command stands when its row has no stored end.

    A command that this process runs gets its newest output and the time of
    it, so the panel can tell an older read by the agent. The Mac app is
    one process, so a command that no table holds is lost. On the web another
    process can hold the runner, so such a command counts as running until
    its box is surely gone: one box lifetime after its turn was saved.

    Args:
        conversation_id: The chat.
        messages: Its turns, as the reader gets them. The stored rows do not change.
    """
    sessions = {session.call_id: session for table in command_tables(conversation_id) for session in table.held()}
    crashed = crashed_calls()
    box_gone = datetime.now(UTC) - timedelta(seconds=sandbox_lifetime_seconds())
    for message in messages:
        calls = list(message.tool_calls or [])
        for index, call in enumerate(calls):
            payload = call.get("payload") or {}
            if command_session_id(call) is None or payload.get("backgroundEnd"):
                continue
            session = sessions.get(call.get("id"))
            if session is not None:
                # The time comes first, so the output holds everything that a read took before it.
                at = int(datetime.now(UTC).timestamp() * 1000)
                known = (
                    session.end()
                    if session.done
                    else {"backgroundOutputAt": at, "backgroundOutput": session.last_output()}
                )
            elif settings.local_mode:
                known = {"backgroundEnd": "lost"}
                if call.get("id") in crashed:
                    known["backgroundReason"] = LOST_APP_CLOSED
            elif _aware(message.created_at) < box_gone:
                known = {"backgroundEnd": "lost", "backgroundReason": LOST_TIME_LIMIT}
            else:
                continue
            calls[index] = {**call, "payload": {**payload, **known}}
        if calls:
            message.tool_calls = calls


def _lost_reply(calls: list[dict[str, Any]], last: AgentMessageModel) -> ConversationMessage:
    """Show the subagents of a turn that Skynet did not finish as a reply with no text.

    Args:
        calls: The turn's subagent calls.
        last: The turn's last stored row.

    Returns:
        The reply. It has no id, because no row stores it.
    """
    return ConversationMessage(role="assistant", content="", tool_calls=calls, created_at=last.created_at)


def _texts(value: object) -> Iterator[str]:
    """Yield every string in a stored value.

    Args:
        value: A string, list or dict.

    Yields:
        The strings, without the dict keys.
    """
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _texts(item)


def _named_tools(msgs: Sequence[AgentMessageModel], *, owner: str | None) -> list[str]:
    """Find the tools the chat offered its agent that the chat's own text names.

    Only these go out: a shared chat must not show which connectors its owner has.

    Args:
        msgs: The chat's stored turns.
        owner: The reader, when they own the chat; ``None`` for any other reader. A
            connector's tool counts by its short name only in the turns that the owner ran.

    Returns:
        The full tool names, sorted.
    """
    offered: set[str] = set()
    owners: set[str] = set()
    for m in msgs:
        meta = m.router_metadata if isinstance(m.router_metadata, dict) else {}
        names = {*(m.allowed_tools or []), *(meta.get("cli_tools") or [])}
        offered |= names
        if owner is not None and meta.get("tools_user") == owner:
            owners |= names
    if not offered:
        return []
    words: set[str] = set()
    for m in msgs:
        meta = m.router_metadata if isinstance(m.router_metadata, dict) else {}
        shown = [meta.get(key) for key in ("plan", "commentary", "narration", "thinking")]
        helpers = [call for call in m.tool_calls or [] if call.get("tool") == SUBAGENT_TOOL]
        for shown_text in _texts([m.content, *shown, helpers]):
            words.update(_WORDS.findall(shown_text))
            words.update(_HYPHENATED.findall(shown_text))
    # The text can name a connector's tool without the connector: "search" for "mcp__docs__search".
    # A plain word like that would show a reader another user's connector that the chat never named.
    # A turn with no stored user can come from before a transfer, so it needs the full name too.
    return sorted(name for name in offered if name in words or (name in owners and name.rsplit("__", 1)[-1] in words))


def _open_from(session: Session, row: AgentConversationModel) -> int | None:
    """Find the oldest message of a chat from which on the stored messages can still change.

    A background command is not part of it: it can run for hours, and its message shows that it runs.

    Args:
        session: Active SQLAlchemy session.
        row: The chat.

    Returns:
        The message's id, or None when only new messages at the end can come.
    """
    user_rows = select(func.min(AgentMessageModel.id)).where(
        AgentMessageModel.conversation_id == row.id, AgentMessageModel.role == "user"
    )
    found: list[int | None] = []
    # A turn whose process died leaves its mark, and only the chat's old heartbeat tells.
    if turn_may_run(row):
        runs = AgentMessageModel.router_metadata[TURN_RUNS_KEY].as_boolean()
        found.append(session.scalar(user_rows.where(runs.is_(True))))
    # A late subagent changes its stored reply. ``restore_lost_calls`` puts the calls of a dead turn at the time of
    # one of the open calls, once no turn and no subagent runs. The oldest call is a border that never moves back.
    first_call = session.scalar(
        select(func.min(AgentCodeCallModel.created_at)).where(AgentCodeCallModel.conversation_id == row.id)
    )
    times = [at for at in (first_call, oldest_late_reply(session, row.id)) if at is not None]
    if times:
        # The ids of the users' messages grow with their time, and those of replies do not.
        before = user_rows.with_only_columns(func.max(AgentMessageModel.id)).where(
            AgentMessageModel.created_at <= min(times)
        )
        found.append(session.scalar(before))
    return min((message for message in found if message is not None), default=None)


def _message_page(
    session: Session, shown: Sequence[ColumnElement[bool]], limit: int, before_id: int | None
) -> tuple[list[AgentMessageModel], dict[int, list[dict[str, Any]]], bool]:
    """Read one page of a chat's stored messages, and the lost replies that belong to it.

    A lost reply belongs to the page of the row that it follows. So each page starts with a
    stored row, whose id the client can send as the next ``before_id``.

    Args:
        session: Active SQLAlchemy session.
        shown: The conditions of the chat's rows that the reader sees.
        limit: The most stored rows to read.
        before_id: The row that the page ends before, or None for the newest page.

    Returns:
        The rows, oldest first, the subagent calls of each lost reply by the count of the page's
        rows before it, and whether the chat has older rows.

    Raises:
        DomainError: 404 when ``before_id`` is not one of the shown rows.
    """
    place = tuple_(AgentMessageModel.created_at, AgentMessageModel.id)
    oldest_first = (AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
    newest_first = (AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
    # What ``unanswered_helpers`` reads of a row.
    turn_facts = select(
        AgentMessageModel.created_at, AgentMessageModel.id, AgentMessageModel.role, AgentMessageModel.router_metadata
    ).where(*shown)
    query = select(AgentMessageModel).options(*WITHOUT_TRAINING).where(*shown)
    after = None
    if before_id is not None:
        after = session.execute(turn_facts.where(AgentMessageModel.id == before_id)).first()
        if after is None:
            raise DomainError("agent.conversation.message_not_found", status=404)
        query = query.where(place < (after.created_at, after.id))
    msgs = list(reversed(session.scalars(query.order_by(*newest_first).limit(limit)).all()))
    has_more = False
    # The page can start inside a turn, whose first row holds the calls of its lost reply.
    before: Sequence[Any] = ()
    if msgs:
        older = place < (msgs[0].created_at, msgs[0].id)
        # Only the id: a reply can hold megabytes of tool results.
        has_more = session.scalar(select(AgentMessageModel.id).where(*shown, older).limit(1)) is not None
    if has_more:
        turn = session.execute(
            select(AgentMessageModel.created_at, AgentMessageModel.id)
            .where(*shown, older, _starts_turn())
            .order_by(*newest_first)
            .limit(1)
        ).first()
        if turn is not None:
            before = session.execute(
                turn_facts.where(older, place >= (turn.created_at, turn.id)).order_by(*oldest_first)
            ).all()
    lost = unanswered_helpers([*before, *msgs, *([after] if after is not None else [])])
    page_lost = {index - len(before): calls for index, calls in lost.items() if 0 < index - len(before) <= len(msgs)}
    return msgs, page_lost, has_more


def conversation_detail(
    session: Session,
    row: AgentConversationModel,
    *,
    reader: str | None,
    run_started_at: datetime | None = None,
    own: bool = False,
    limit: int | None = None,
    before_id: int | None = None,
) -> ConversationDetail:
    """Serialize one conversation and every persisted turn in order, or one page of them.

    Args:
        session: Active SQLAlchemy session.
        row: The conversation, already access-checked by the caller.
        reader: Who gets the answer; only the owner gets the private fields.
            None hides them from the owner too.
        run_started_at: When a run's setup chat is read, the run's creation
            time. The chat then ends with the turn that started the run,
            including the agent's reply saved after it; later turns are left
            out.
        own: Whether the reader owns the chat.
        limit: The most stored turns of a page; None returns them all.
        before_id: With ``limit``, the row that the page ends before.

    Returns:
        The ``ConversationDetail`` with messages ordered ``created_at`` ascending.

    Raises:
        DomainError: 404 when the chat, up to the run, has no message ``before_id``.
    """
    # Read before the rows: a subagent leaves this list only after its end is stored.
    live = open_late_calls(row.id)
    # Also before the rows: a turn stores its reply before it takes its mark away, so rows without the reply
    # never come without the sign that the turn runs.
    open_from = _open_from(session, row) if limit is not None and run_started_at is None else None
    turn_id = _running_turns(session, [row], reader)[1].get(row.id) if run_started_at is None else None
    shown = [AgentMessageModel.conversation_id == row.id]
    if run_started_at is not None:
        shown += _until_run(session, row.id, _aware(run_started_at))
    has_more = None
    if limit is None:
        msgs = (
            session.query(AgentMessageModel)
            .options(*WITHOUT_TRAINING)
            .filter(*shown)
            .order_by(AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
            .all()
        )
        lost = unanswered_helpers(msgs)
    else:
        msgs, lost, has_more = _message_page(session, shown, limit, before_id)
    # A later row proves that the turn before it is over.
    if before_id is None and turn_may_run(row):
        lost.pop(len(msgs), None)
    messages = []
    owned = _owns(row, reader)
    payer = owned or own
    for index, m in enumerate(msgs):
        if index in lost:
            messages.append(_lost_reply(lost[index], msgs[index - 1]))
        meta = m.router_metadata if isinstance(m.router_metadata, dict) else {}
        messages.append(
            ConversationMessage(
                role=cast(str, m.role),
                content=cast(str, m.content),
                tool_calls=_without_records(with_lost_ends(m.tool_calls, meta, live)),
                model=cast("str | None", m.model),
                served_model=meta.get("served_model"),
                stats=meta.get("stats") if payer else _public_stats(meta.get("stats")),
                plan=meta.get("plan"),
                proposed_plan=meta.get("proposed_plan"),
                commentary=meta.get("commentary"),
                scheduled=meta.get("scheduled"),
                steer=is_steer(m) or None,
                narration=meta.get("narration"),
                todos=meta.get("todos"),
                thinking=meta.get("thinking"),
                notices=meta.get("notices"),
                compaction=_public_compaction(meta.get("compaction"), payer=payer),
                side_cents=meta.get("side_cents") if payer else None,
                media=meta.get("media"),
                model_tags=meta.get("model_tags"),
                model_parts=meta.get("model_parts"),
                # A failed setup step holds the output of the owner's own script.
                start_steps=meta.get("start_steps") if owned else None,
                id=cast(int, m.id),
                created_at=cast(datetime, m.created_at),
            )
        )
    if len(msgs) in lost:
        messages.append(_lost_reply(lost[len(msgs)], msgs[-1]))
    if run_started_at is not None:
        # An older page does not hold the last turn of the setup.
        last_at = session.scalar(select(func.max(AgentMessageModel.created_at)).where(*shown))
        # The owner's later pins, archives, bindings and turns are not part of this run's setup.
        return ConversationDetail(
            id=cast(str, row.id),
            title=cast(str, row.title),
            pinned=False,
            archived_at=None,
            created_at=cast(datetime, row.created_at),
            updated_at=last_at or row.created_at,
            messages=messages,
            tool_names=_named_tools(msgs, owner=row.username if own else None),
            owned=owned,
            has_more=has_more,
        )
    detail = ConversationDetail(
        id=cast(str, row.id),
        title=cast(str, row.title),
        pinned=cast(bool, row.pinned),
        archived_at=cast("datetime | None", row.archived_at),
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
        messages=messages,
        workspace=row_workspace(row, chat_worktrees.get(session, row.id)),
        environment_id=row.environment_id,
        extra_repositories=row_extra_repositories(row) or None,
        pane_tabs=_pane_tabs(row),
        tool_names=_named_tools(msgs, owner=row.username if own else None),
        owned=owned,
        has_more=has_more,
        turn_id=turn_id,
        open_from=open_from,
        own_key_model=_own_key_pick(session, row, msgs if limit is None else _last_reply(session, shown), reader),
        forked_from=_fork_sources(session, [row.id], row.username).get(row.id) if owned else None,
    )
    return _for_reader(detail, row, reader)


_PRIVATE_STATS = ("account", "cents", "compaction_cents", "own_key_usd", "cost_partial")


def _public_stats(stats: dict[str, Any] | None) -> dict[str, Any] | None:
    """Leave out who paid for a turn, and how much, for a reader who does not own the chat.

    Args:
        stats: A turn's stored stats.

    Returns:
        The rest of the stats. ``private`` tells the client that values are left out, not unknown.
    """
    if not stats or not any(key in stats for key in _PRIVATE_STATS):
        return stats
    return {**{key: value for key, value in stats.items() if key not in _PRIVATE_STATS}, "private": True}


def _public_compaction(compaction: dict[str, Any] | None, *, payer: bool) -> dict[str, Any] | None:
    """Return a stored compaction as a reader sees it.

    Args:
        compaction: The stored compaction.
        payer: Whether the reader owns the chat, and so sees its cost.

    Returns:
        The compaction without its author, and without its cost for another reader.
    """
    shown = without_author(compaction)
    return shown if payer or not isinstance(shown, dict) or "cents" not in shown else {**shown, "cents": None}


def _without_records(tool_calls: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Leave out the full record of a script's changes, which can hold thousands of calls.

    Args:
        tool_calls: The stored rows of a turn.

    Returns:
        The rows. ``outcome.more`` still counts the calls that have no row.
    """
    if not tool_calls:
        return tool_calls
    rows = []
    for row in tool_calls:
        payload = row.get("payload") or {}
        outcome = payload.get("outcome") or {}
        if "record" in outcome:
            shown = {key: value for key, value in outcome.items() if key != "record"}
            row = {**row, "payload": {**payload, "outcome": shown}}
        rows.append(row)
    return rows


def _pane_tabs(row: AgentConversationModel) -> PaneTabs | None:
    """Read the chat's saved pane tabs.

    Args:
        row: The conversation.

    Returns:
        The saved tabs, or ``None`` when none are saved or the stored value no
        longer fits the shape; a bad value must not break the chat's read.
    """
    if row.pane_tabs is None:
        return None
    try:
        return PaneTabs.model_validate(row.pane_tabs)
    except ValidationError:
        logger.warning("conversation %s has unreadable pane_tabs", row.id)
        return None


def _media_ids(m: AgentMessageModel) -> list[str]:
    """Return the ids of the files that one stored turn names.

    Args:
        m: A stored turn.

    Returns:
        The ids in ``router_metadata["media"]``, then those of the images of its tool calls.
    """
    meta = m.router_metadata
    media = meta.get("media") if isinstance(meta, dict) else None
    sent = media if isinstance(media, list) else []
    ids = [item["id"] for item in sent if isinstance(item, dict) and isinstance(item.get("id"), str)]
    return ids + tool_media_ids(m.tool_calls)


def kept_session_index(kept: list[AgentMessageModel], dropped_steer: bool) -> tuple[str, int] | None:
    """Return the CLI session turn index that a fork or a rewind keeps, as T3 counts provider turns.

    The index is on the last kept user turn that is not a steer; a steer runs
    inside the turn before it. A turn that ran on no CLI, or failed, has none.
    A dropped steer gives no index: the index counts the steer's whole turn,
    and OpenCode and Pi cut by user messages, where a steer is one more. With
    no index, the turn starts a new session with the whole kept history.

    Args:
        kept: The turns the fork or the rewind keeps, oldest first.
        dropped_steer: Whether a steer is among the dropped turns.

    Returns:
        The count's key and the session's completed turns at that point, or
        ``None`` when no kept turn has a trusted index.
    """
    if dropped_steer:
        return None
    for m in reversed(kept):
        meta = m.router_metadata if isinstance(m.router_metadata, dict) else {}
        if m.role != "user" or meta.get("steer"):
            continue
        index = meta.get("cli_session")
        if not isinstance(index, dict):
            return None
        session, turns = index.get("session"), index.get("turns")
        if isinstance(session, str) and isinstance(turns, int) and not isinstance(turns, bool) and turns >= 0:
            return session, turns
        return None
    return None


def unanswered_helpers(rows: Sequence[Any]) -> dict[int, list[dict[str, Any]]]:
    """Find the subagents of turns that ended without a stored reply, because Skynet closed.

    While a turn runs, its subagent calls are on its user row; the reply's row replaces them.

    Args:
        rows: The chat's rows in order, each with ``role`` and ``router_metadata``.

    Returns:
        For each such turn, the index after its last row, and its calls with their true end.
    """
    found: dict[int, list[dict[str, Any]]] = {}
    calls: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        meta = row.router_metadata if isinstance(row.router_metadata, dict) else {}
        if row.role == "user" and meta.get("steer"):
            continue
        if row.role != "user" and AUTHOR_KEY in meta:
            # It answers an earlier message, not the one before it.
            continue
        if calls and row.role == "user":
            found[index] = calls
        helpers = meta.get("helpers")
        calls = lost_calls(helpers) if row.role == "user" and isinstance(helpers, list) else []
    if calls:
        found[len(rows)] = calls
    return found


def _last_reply(session: Session, shown: Sequence[ColumnElement[bool]]) -> list[AgentMessageModel]:
    """Read the rows of a chat that :func:`_own_key_pick` needs, as a page can miss them.

    Args:
        session: Active SQLAlchemy session.
        shown: The conditions of the chat's rows.

    Returns:
        The last reply that names a model, after the message that it answers.
    """
    place = tuple_(AgentMessageModel.created_at, AgentMessageModel.id)
    # A reply can hold megabytes of tool results.
    newest = (
        select(AgentMessageModel)
        .options(
            load_only(
                AgentMessageModel.created_at,
                AgentMessageModel.role,
                AgentMessageModel.model,
                AgentMessageModel.router_metadata,
            )
        )
        .where(*shown)
        .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
        .limit(1)
    )
    # An empty name counts as none, as in :func:`_own_key_pick`.
    reply = session.scalar(newest.where(AgentMessageModel.role == "assistant", AgentMessageModel.model != ""))
    if reply is None or not is_hosted_key_pick(reply.model):
        return []
    asked = session.scalar(newest.where(_starts_turn(), place < (reply.created_at, reply.id)))
    return [row for row in (asked, reply) if row is not None]


def _own_key_pick(
    session: Session, row: AgentConversationModel, msgs: Sequence[AgentMessageModel], reader: str | None
) -> str | None:
    """Return the saved-key model that the reader's composer starts with in a chat.

    A key pick names a key of the person who sent the turn. In another
    person's composer it would fail, or bill that person's own key.

    Args:
        session: Active SQLAlchemy session.
        row: The conversation.
        msgs: Its stored rows, in order.
        reader: Who gets the answer, or None for a view that nobody owns.

    Returns:
        The pick of the last reply, or None when it ran on credit or when the
        reader is not known to be its sender.
    """
    last = next((i for i in reversed(range(len(msgs))) if msgs[i].role == "assistant" and msgs[i].model), None)
    if reader is None or last is None or not is_hosted_key_pick(msgs[last].model):
        return None
    sent = next((m for m in reversed(msgs[:last]) if m.role == "user" and not is_steer(m)), None)
    for message in (msgs[last], sent):
        meta = message.router_metadata if message is not None else None
        if isinstance(meta, dict) and AUTHOR_KEY in meta:
            # A late reply to an unsigned message carries an empty signature.
            if meta[AUTHOR_KEY] is None:
                break
            return msgs[last].model if meta[AUTHOR_KEY] == author_mark(reader) else None
    if _owns(row, reader) and not others_could_write(session, row.id):
        return msgs[last].model
    return None


def is_steer(message: AgentMessageModel) -> bool:
    """Tell whether a stored row is a steer: a user message sent into a running turn.

    Args:
        message: The stored row.

    Returns:
        True for a steer row.
    """
    meta = message.router_metadata if isinstance(message.router_metadata, dict) else {}
    return message.role == "user" and bool(meta.get("steer"))


def _fork_title(title: str) -> str:
    """Name a fork after its source, as T3 does.

    Args:
        title: The source's title.

    Returns:
        The title with " fork" at its end, or the blank title of a source that has none.
    """
    return f"{title[: MAX_TITLE - len(_FORK_SUFFIX)].rstrip()}{_FORK_SUFFIX}" if title.strip() else title


def _store_fork_source(session: Session, source: AgentConversationModel, fork_id: str, user_turns: int) -> None:
    """Record which chat a new fork comes from.

    Args:
        session: The fork's open session, which already holds the new chat.
        source: The forked chat.
        fork_id: The new chat.
        user_turns: How many user messages the fork took over.
    """
    try:
        # A database without the migration has no table yet: the fork must still work, only without its source.
        with session.begin_nested():
            session.add(
                ChatForkModel(conversation_id=fork_id, source_id=source.id, title=source.title, user_turns=user_turns)
            )
    except SQLAlchemyError:
        logger.warning("Could not store the source of the fork %s", fork_id, exc_info=True)


def _fork_sources(session: Session, conversation_ids: Sequence[str], owner: str) -> dict[str, ForkSource]:
    """Read the sources of the chats that are forks.

    Args:
        session: Active SQLAlchemy session.
        conversation_ids: The chats.
        owner: Their owner; a source that this person does not own shows no id.

    Returns:
        By chat id: the source of each fork.
    """
    source = aliased(AgentConversationModel)
    try:
        # As above: with no table, no chat shows a source.
        with session.begin_nested():
            rows = session.execute(
                select(
                    ChatForkModel.conversation_id,
                    ChatForkModel.title,
                    ChatForkModel.user_turns,
                    source.id,
                    source.title,
                )
                .outerjoin(source, (source.id == ChatForkModel.source_id) & (source.username == owner))
                .where(ChatForkModel.conversation_id.in_(conversation_ids))
            ).all()
    except SQLAlchemyError:
        logger.warning("Could not read the sources of forked chats", exc_info=True)
        return {}
    return {
        chat: ForkSource(id=source_id, title=stored if source_id is None else title, user_turns=user_turns)
        for chat, stored, user_turns, source_id, title in rows
    }


def _copy_accounts(source_id: str, fork_id: str) -> None:
    """Give a fork the CLI accounts of its source, also when it gets no session copy.

    Args:
        source_id: The forked conversation.
        fork_id: The fork.

    Raises:
        DomainError: 409 when the source's file cannot be read or the copy cannot be written.
    """
    target = local_workspace(fork_id)
    try:
        copy_choices(local_workspace(source_id), target)
    except (AccountError, OSError) as error:
        shutil.rmtree(target, ignore_errors=True)
        raise DomainError("agent.conversation.fork_accounts", status=409) from error


def _copy_cli_session(source_id: str, fork_id: str, index: tuple[str, int] | None) -> None:
    """Give a fork a copy of its source chat's host CLI session file, and a fork marker.

    The marker (``CLI_FORK_FILE``) makes the fork's first CLI turn fork the
    source's session and keep its first ``index`` turns, so the CLI keeps its
    context up to the fork point and the source's session stays as it is. The
    marker names the source's session file, because the turn counts the
    source's turns when it runs. The session file and the marker are read
    together: when the file changes between the reads, a source turn ended,
    and the fork gets no copy. A source that ran in its own scratch folder
    gives the fork's scratch folder, so the fork never runs in the source's
    folder. With no copy, the fork's first turn starts a new session with the
    whole kept history, as T3 forks a busy thread.

    Args:
        source_id: The source chat.
        fork_id: The new chat.
        index: The count's key and the session turns the fork keeps, or ``None`` when no count is trusted.
    """
    if index is None:
        return
    source_file = local_workspace(source_id) / CLI_SESSION_FILE
    state = read_cli_file(source_file)
    source_marker = source_file.with_name(CLI_FORK_FILE)
    has_marker = source_marker.exists()
    pending = read_cli_file(source_marker) if has_marker else None
    if state is None or state != read_cli_file(source_file) or (has_marker and pending is None):
        return
    session, keep = index
    if state.get("session") != session:
        return
    source = str(source_file)
    if pending is not None and pending.get("resume_id") == state.get("resume_id"):
        # A fork of a fork that ran no turn: the copied session is still the first source's session.
        if pending.get("session") != session or not isinstance(pending.get("source"), str):
            return
        source = pending["source"]
    if state.get("cwd") == str(cli_scratch_folder(source_id)):
        state["cwd"] = str(cli_scratch_folder(fork_id))
    # A rewind that waits for the source's next turn; the marker's own cut already leaves those turns out.
    state.pop("rewound", None)
    target = local_workspace(fork_id) / CLI_SESSION_FILE
    marker = {"resume_id": state.get("resume_id"), "session": session, "keep_turns": keep, "source": source}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The marker goes first: a session file with no marker would resume the source's session.
        target.with_name(CLI_FORK_FILE).write_text(json.dumps(marker), encoding="utf-8")
        target.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        logger.warning("Could not copy the CLI session file of chat %s to its fork %s", source_id, fork_id)


def _fork_metadata(meta: Any, held: dict[str, str]) -> dict[str, Any] | None:
    """Copy one row's ``router_metadata`` for a fork, without the turn's cost.

    The compaction summary stays, because the fork's next turn needs it; only
    its cost goes. A turn that still runs, its subagents and the start of the
    sandbox belong to the source chat.

    Args:
        meta: The source row's ``router_metadata``.
        held: A map from each source file id to the fork's copy of it.

    Returns:
        The copy, or ``None`` when the source row has none.
    """
    if not isinstance(meta, dict):
        return None
    dropped = ("stats", "side_cents", "helpers", "start_steps", TURN_RUNS_KEY, AUTHOR_KEY)
    copy = {key: value for key, value in meta.items() if key not in dropped}
    if isinstance(copy.get("compaction"), dict):
        # As for the rows: the marks name the source chat's writers.
        copy["compaction"] = {**without_author(copy["compaction"]), "cents": None}
    if isinstance(copy.get("media"), list):
        copy["media"] = [
            {**item, "id": held.get(item.get("id"), item.get("id"))} if isinstance(item, dict) else item
            for item in copy["media"]
        ]
    return copy


def turns_before_user_turn(msgs: list[AgentMessageModel], user_turns: int) -> list[AgentMessageModel]:
    """Return the ordered turns before the user turn with 0-based number ``user_turns``.

    Args:
        msgs: A conversation's turns, ordered oldest first.
        user_turns: How many user turns the result keeps.

    Returns:
        Every turn before that user turn, or all turns when it does not exist.
    """
    seen = 0
    for index, m in enumerate(msgs):
        if m.role != "user":
            continue
        if seen == user_turns:
            return msgs[:index]
        seen += 1
    return msgs


def _starts_turn() -> ColumnElement[bool]:
    """Match the stored rows that start a turn: a user message that is no steer.

    Returns:
        The SQL condition.
    """
    steer = AgentMessageModel.router_metadata["steer"].as_boolean()
    return (AgentMessageModel.role == "user") & steer.is_not(True)


def _until_run(session: Session, conversation_id: str, started: datetime) -> list[ColumnElement[bool]]:
    """Match the rows of a chat that belong to the run started at ``started``.

    The agent may save its reply to the turn that started the run after the
    run, so the chat ends at the first new user turn after the start. A steer
    sent while that turn runs is part of it, not a new turn.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The run's setup chat.
        started: The run's creation time, timezone-aware.

    Returns:
        The SQL conditions; none when the chat has no later turn.
    """
    later = session.execute(
        select(AgentMessageModel.created_at, AgentMessageModel.id)
        .where(
            AgentMessageModel.conversation_id == conversation_id,
            AgentMessageModel.created_at > started,
            _starts_turn(),
        )
        .order_by(AgentMessageModel.created_at.asc(), AgentMessageModel.id.asc())
        .limit(1)
    ).first()
    if later is None:
        return []
    return [tuple_(AgentMessageModel.created_at, AgentMessageModel.id) < (later.created_at, later.id)]


def _aware(moment: datetime) -> datetime:
    """Read a naive timestamp as UTC, so SQLite and Postgres rows compare alike."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def purge_stale_conversations(engine: Engine, *, threshold_days: int) -> int:
    """Delete unpinned conversations whose last activity is older than ``threshold_days``.

    Pinned conversations are preserved regardless of age — the user explicitly
    marked them as worth keeping. The setup chat of a run is preserved too,
    because the chat's own user and admins still read it from the run.
    The home chat of a schedule is preserved while the schedule can still run,
    and for ``threshold_days`` after its last change.
    Messages cascade via the ``ON DELETE CASCADE`` FK on
    :class:`AgentMessageModel.conversation_id`.

    Args:
        engine: SQLAlchemy engine the conversations table is bound to.
        threshold_days: Days of inactivity (``updated_at``) before a row is
            eligible for deletion.

    Returns:
        The number of conversation rows deleted in this sweep.
    """
    cutoff = datetime.now(UTC) - timedelta(days=threshold_days)
    with Session(engine) as session:
        stale = lock_chats(
            session,
            AgentConversationModel.pinned.is_(False),
            # NOT IN over a NULL matches nothing, so unbound runs stay out of the subquery.
            AgentConversationModel.id.not_in(
                session.query(JobModel.conversation_id).filter(JobModel.conversation_id.isnot(None))
            ),
            # A schedule works without a new message in its home chat: it may wait or write to new chats.
            AgentConversationModel.id.not_in(
                session.query(ChatScheduleModel.conversation_id).filter(
                    or_(ChatScheduleModel.status.in_(("active", "paused")), ChatScheduleModel.updated_at >= cutoff)
                )
            ),
            AgentConversationModel.updated_at < cutoff,
        )
        delete_chat_schedules(session, list(stale))
        deleted = (
            session.query(AgentConversationModel)
            .filter(AgentConversationModel.id.in_(list(stale)))
            .delete(synchronize_session=False)
        )
        session.commit()
    if deleted:
        logger.info("Purged %d stale agent conversation(s) older than %d days", deleted, threshold_days)
    return int(deleted)


def _vector_literal(vector: list[float]) -> str:
    """Format a Python float list as a pgvector text literal.

    Args:
        vector: The query embedding as a list of floats.

    Returns:
        The pgvector ``"[v1,v2,...]"`` literal — pgvector parses this on input.
    """
    return "[" + ",".join(f"{v:.7f}" for v in vector) + "]"


def _can_use_semantic_search(session: Session, username: str) -> bool:
    """Return whether the caller's owned conversations are fully embedded.

    Matches the dispatch shape in :func:`dashboard.search_optimizations`:
    semantic search is only used when every in-scope row has a vector, so
    a partially-embedded corpus stays fully searchable instead of silently
    dropping unembedded rows.

    Args:
        session: Active SQLAlchemy session.
        username: Authenticated caller; only their conversations are
            considered.

    Returns:
        True when ``settings.embeddings_enabled`` is true and no owned
        conversation lacks a usable embedding row.
    """
    if not settings.embeddings_enabled:
        return False
    try:
        row = session.execute(
            text(
                "SELECT 1 FROM agent_conversations c "
                "LEFT JOIN conversation_embeddings e ON e.conversation_id = c.id "
                "WHERE c.username = :username "
                "  AND (e.conversation_id IS NULL OR e.embedding_summary IS NULL) "
                "LIMIT 1"
            ),
            {"username": username},
        ).first()
        return row is None
    except Exception as exc:
        logger.warning("Conversation semantic-eligibility probe failed: %s", exc)
        return False


def _semantic_conversation_ids(
    session: Session,
    username: str,
    query: str,
    *,
    pinned: bool | None,
    cap: int,
) -> list[str] | None:
    """Rank the caller's conversations by pgvector cosine distance.

    Args:
        session: Active SQLAlchemy session.
        username: Authenticated caller; rows are filtered to this user.
        query: Pre-trimmed free-text query embedded as ``retrieval.query``.
        pinned: Optional pinned filter mirroring the route argument.
        cap: Maximum number of IDs to return (covers paging).

    Returns:
        Ordered conversation IDs (most similar first), or ``None`` when
        the embedder is unavailable or the ranked query fails — the caller
        should fall back to lexical in either case.
    """
    embedder = get_embedder()
    if not embedder.available():
        return None
    vector = embedder.encode(query, task="retrieval.query", user=username)
    if vector is None:
        return None
    params: dict[str, Any] = {
        "username": username,
        "query_vec": _vector_literal(vector),
        "limit": cap,
    }
    where_parts = [
        "c.username = :username",
        "e.embedding_summary IS NOT NULL",
    ]
    if pinned is not None:
        where_parts.append("c.pinned = :pinned")
        params["pinned"] = pinned
    where_sql = " AND ".join(where_parts)
    try:
        rows = (
            session.execute(
                text(
                    "SELECT c.id "
                    "FROM agent_conversations c "
                    "INNER JOIN conversation_embeddings e ON e.conversation_id = c.id "
                    f"WHERE {where_sql} "
                    "ORDER BY e.embedding_summary <=> CAST(:query_vec AS vector) ASC, "
                    "         c.updated_at DESC "
                    "LIMIT :limit"
                ),
                params,
            )
            .mappings()
            .all()
        )
    except Exception as exc:
        logger.warning("Semantic conversation search failed: %s", exc)
        return None
    return [str(row["id"]) for row in rows]


def _fetch_previews(session: Session, conversation_ids: list[str]) -> dict[str, str]:
    """Look up the first user-message text for each conversation, batched.

    The list view shows a short preview next to the title so users can tell
    threads apart before clicking. The database trims and cuts the text, and
    stops at the first message that is not blank, so a poll of the list never
    loads the full messages.

    Args:
        session: Active SQLAlchemy session.
        conversation_ids: Conversation IDs whose previews to fetch.

    Returns:
        ``{conversation_id: trimmed_preview}`` — conversations with no
        user turn yet are omitted.
    """
    if not conversation_ids:
        return {}
    trimmed = func.rtrim(func.ltrim(AgentMessageModel.content, _WHITESPACE), _WHITESPACE)
    # One LIMIT 1 lookup per chat uses the (conversation_id, created_at) index.
    # A window function would read the text of every message, and one more sort
    # column would make PostgreSQL also read the next message.
    preview = (
        select(func.substr(trimmed, 1, 200))
        .where(
            AgentMessageModel.conversation_id == AgentConversationModel.id,
            AgentMessageModel.role == "user",
            trimmed != "",
        )
        .order_by(AgentMessageModel.created_at.asc())
        .limit(1)
        .scalar_subquery()
    )
    rows = session.execute(
        select(AgentConversationModel.id, preview).where(AgentConversationModel.id.in_(conversation_ids))
    )
    return {cid: text_start for cid, text_start in rows if text_start is not None}


def _running_turns(
    session: Session, rows: Sequence[AgentConversationModel], reader: str | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Find the running turn of each listed chat, on any API process, and mark the start of its sandbox.

    Only a busy chat has either, so a list with no such chat sends no query, and any number of them
    share one. A mark tells a tab when to read the chat again. It holds the turn's message id, so two
    turns never share a mark, and a digest in place of the steps, whose failure text can be long.

    Args:
        session: Active SQLAlchemy session.
        rows: The listed chats.
        reader: Who gets the answer; only the owner may see the steps.

    Returns:
        By chat id: the mark of each chat whose running turn starts a sandbox, and the newest running turn of the
        reader.
    """
    # A turn whose process died leaves its row marked, and only the chat's old heartbeat tells.
    busy = [row.id for row in rows if turn_may_run(row)]
    if not busy:
        return {}, {}
    working = {row.id for row in rows if row_activity(row) == "working" and _owns(row, reader)}
    meta = AgentMessageModel.router_metadata
    # A steer is a later message of the same turn, and the turn keeps its steps on its first one.
    turns = (
        select(func.max(AgentMessageModel.id))
        .where(
            AgentMessageModel.conversation_id.in_(busy),
            AgentMessageModel.role == "user",
            meta["steer"].as_boolean().is_not(True),
        )
        .group_by(AgentMessageModel.conversation_id)
    )
    # The newest turn can end before an older one that overlaps it. Only the sender can follow a turn.
    running = turns.where(
        meta[TURN_RUNS_KEY].as_boolean().is_(True), meta[AUTHOR_KEY].as_string() == author_mark(reader or "")
    )
    found = session.execute(
        select(
            AgentMessageModel.conversation_id,
            AgentMessageModel.id,
            meta["start_steps"],
            AgentMessageModel.id.in_(running),
        )
        .where(or_(AgentMessageModel.id.in_(turns), AgentMessageModel.id.in_(running)))
        .order_by(AgentMessageModel.id)
    )
    marks: dict[str, str] = {}
    turn_ids: dict[str, str] = {}
    for chat, message, steps, runs in found:
        marks.pop(chat, None)
        if steps and chat in working:
            digest = hashlib.sha256(json.dumps(steps, sort_keys=True).encode()).hexdigest()[:16]
            marks[chat] = f"{message}:{digest}"
        if runs:
            turn_ids[chat] = str(message)
    return marks, turn_ids
