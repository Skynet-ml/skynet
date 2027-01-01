"""SSE endpoint for the generalist agent that drives the Skynet wizard. [INTERNAL]

One streaming POST that emits reasoning / tool / message events (framed by
``_helpers.sse_from_events``), plus a companion confirm POST so the client can
respond to ``pending_approval`` events (the SSE channel is server → client
only). With ``detach``, a server task runs the turn and the response only
follows it, as any other client can (:mod:`.turn_events`).

Persistence: when the caller is authenticated and ``job_store`` was wired
in at router construction, every turn is mirrored into the
``agent_conversations`` / ``agent_messages`` tables. The first emitted SSE
event is ``conversation_meta`` carrying the canonical conversation id so
new threads materialise without a separate round-trip.

All endpoints are hidden from the public Scalar reference (none are in
``_SCALAR_PUBLIC_PATHS``) — wizard-internal flow.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import dataclasses
import hashlib
import json
import logging
import re
import shlex
import threading
import time
import traceback
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import AsyncGeneratorType
from typing import Annotated, Any, Literal, NamedTuple, cast
from uuid import UUID, uuid4, uuid5

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    NonNegativeInt,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy import (
    ColumnElement,
    Engine,
    and_,
    delete,
    exists,
    func,
    literal,
    null,
    or_,
    select,
    type_coerce,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from ...async_tasks import keep_until_closed, log_failure
from ...billing import ProviderKeyVault
from ...billing.credential_safety import credential_fragments, redact_secret_value
from ...billing.metering import estimate_run_cents, meter_llm_run
from ...config import settings
from ...connectors import github, repo_hosts
from ...connectors.oauth import refresh_outage
from ...connectors.vault import ConnectorVault
from ...constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ...constants import WAKE_MARK as _WAKE_MARK
from ...i18n_en import t_en
from ...local import (
    chat_worktrees,
    cli_accounts,
    cli_busy,
    cli_quota,
    cli_suggestion,
    command_sandbox,
    turn_checkpoints,
)
from ...local.chat_providers import registry
from ...local.chat_providers.base import LEGACY_TRUST_MODES, BackgroundEnded, Notice
from ...local.chat_providers.kept_clis import (
    LOST_CLI_CLOSED,
    LOST_TURN_ENDED,
    begins_own_turn,
    open_background_calls,
    woken,
)
from ...local.chat_providers.registry import is_host_cli_model
from ...local.cli_catalog import RetiredEffort
from ...local.managed_models import HOSTED_INFERENCE_KEY
from ...local.t3 import tools as engine_tools
from ...local.t3.turns import ChatBusyError, EngineRun, chat_summary, engine_started, open_backend_turn
from ...local.worktrees import WorktreeError
from ...models import ModelConfig
from ...notifications.catalog import APPROVAL_NEEDED, QUESTION
from ...service_gateway.agents import compaction
from ...service_gateway.agents.approval_choices import DECLINE_NOTE_MAX_CHARS, ApprovalScope, post_approval_choice
from ...service_gateway.agents.attachment_sandbox import (
    EXEC_COMMAND_TOOL,
    SandboxCommandRunner,
    attachment_path,
    charge_chat_sandbox,
    chat_command_tools,
    chat_runner,
    command_tools,
    local_workspace,
    rewrite_paths,
)
from ...service_gateway.agents.auto_review import (
    AUTO_REVIEW_TIMEOUT_SECONDS,
    runs_decisions,
    send_byok_review,
    send_chat_review,
    send_hosted_review,
    send_protected_review,
)
from ...service_gateway.agents.background_calls import (
    add_reply_notice,
    as_utc,
    command_tables,
    end_background_call,
    ended_payload,
    left_work_running,
    note_cli_ends,
    save_command_ends,
)
from ...service_gateway.agents.chat_environment import had_variables
from ...service_gateway.agents.chat_pull_requests import FollowedPull, others_could_write
from ...service_gateway.agents.chat_start_steps import START_STEPS_EVENT
from ...service_gateway.agents.chat_stop import (
    TurnCause,
    TurnEnd,
    background_end,
    stop_deleted_chat,
    stop_turn,
    stoppable_turn,
)
from ...service_gateway.agents.chat_title import with_title_event, write_chat_title
from ...service_gateway.agents.chat_workspace_group import MAX_EXTRA_REPOSITORIES
from ...service_gateway.agents.cli_turn import (
    CLI_SESSION_FILE,
    AttachedFile,
    CliTurnSettings,
    InputAnswers,
    background_end_data,
    chat_lock,
    cli_schedules,
    forget_cli_session,
    get_subagent_stops,
    notice_data,
    read_cli_file,
    rollback_refused,
    running_cli_calls,
    runs_in_background,
    stop_cli_background_call,
    stop_cli_schedules,
)
from ...service_gateway.agents.code import _reply_language
from ...service_gateway.agents.command_groups import crashed_calls
from ...service_gateway.agents.feedback import FeedbackTarget
from ...service_gateway.agents.generalist import (
    ASK_USER_TOOL,
    CHAT_RULES_MAX_TOOLS,
    FORM_RESULT_TOOLS,
    PROVIDER_QUOTA_CODE,
    ThinkingTrail,
    TrustMode,
    TurnContext,
    WizardState,
    _repo_checkout,
    approval_key,
    build_byok_review_lm,
    build_hosted_suggest_lm,
    build_local_suggest_lm,
    build_turn_lm,
    expire_wake_cards,
    fallback_summary,
    get_approval_registry,
    get_user_input_registry,
    run_generalist_agent,
)
from ...service_gateway.agents.late_helpers import LateTurn, ResultWake, late_turns, open_late_calls
from ...service_gateway.agents.local_command_runner import LOST_APP_CLOSED, STOPPED_BY_USER, chat_deleted
from ...service_gateway.agents.model_text import mark_model_text, split_model_text
from ...service_gateway.agents.next_prompt import suggest_next_prompt
from ...service_gateway.agents.schedule_tools import SCHEDULE_CALL_PREFIX, ScheduleTarget
from ...service_gateway.agents.steering import (
    STEER_APPLIED_EVENT,
    STEER_KEY_MAX_CHARS,
    STEER_TEXT_MAX_CHARS,
    SteerInputError,
    SteerLimitError,
    get_steer_store,
)
from ...service_gateway.agents.subagent_runs import (
    SUBAGENT_BEGAN_EVENT,
    SUBAGENT_COLLECTED_EVENT,
    SUBAGENT_NOTICES_EVENT,
    SUBAGENT_WAITING_EVENT,
    SubagentNotice,
    cut_utf16,
)
from ...service_gateway.agents.subagents import (
    STOPPED_REPORT,
    SUBAGENT_TOOL,
    HelperTask,
    StopUnconfirmedError,
    SubagentCatalog,
    SubagentHeadroom,
    SubagentPickError,
    SubagentRouting,
    build_catalog,
    lost_calls,
    resolve_pick,
    stored_helpers,
    stored_notices,
)
from ...service_gateway.agents.subagents import get_subagent_stops as get_pi_subagent_stops
from ...service_gateway.agents.web_skills import has_skill_files
from ...service_gateway.agents.workspace_tools import SOURCE_FIELDS
from ...service_gateway.embedding_pipeline import queue_conversation_embed
from ...service_gateway.language_models import OwnKeyLM, usage_by_model_from_history
from ...storage.artifacts import make_storable
from ...storage.code_state import CodeState, fold_calls, mark_rewound, restore_lost_calls
from ...storage.models import AgentConversationModel, AgentMessageModel, ChatMediaModel, SetupDraftModel
from ...worker.chat_restart import RestartContinuer, RunningTurn
from ...worker.chat_schedule_runner import BUSY_CODE, ChatScheduleRunner, OnEvent
from ...worker.chat_schedules import ClaimedRun, chat_has_run, note_user_turn, valid_timezone
from ...worker.pull_request_follow_up import PullRequestFollowUpRunner, hide_quotes
from ..agent_engine import engine_agent_model
from ..auth import AuthenticatedUser, get_authenticated_user, is_api_token
from ..chat_access import may_continue
from ..errors import DomainError
from ..local_model_menu import local_menu_models, menu_sees_images
from ..model_catalog import ReasoningEffort, catalog_snapshot, get_byok_catalog_cached, get_catalog_cached
from ..model_fast_mode import with_fast_mode
from ..model_router import (
    effective_reasoning_effort,
    is_hosted_key_pick,
    keyed_custom_pick,
    metering_token_source,
    route_agent_model,
    route_local_byok_model,
)
from ..remote_mcp_routes import session_token
from ..suggest_model import hosted_suggest_model
from ._chat_window import misses_newest_turn, misses_scheduled_turn, stored_window
from ._helpers import (
    _lms_by_source,
    enforce_llm_balance,
    enforce_storage_quota,
    sse_from_events,
    stream_with_llm_metering,
)
from .agent_history import (
    ACTIVITY_APPROVAL,
    ACTIVITY_BEAT_SECONDS,
    ACTIVITY_QUESTION,
    ACTIVITY_STALE_SECONDS,
    ACTIVITY_WORKING,
    LOCAL_PROVIDER,
    TURN_RUNS_KEY,
    ConversationWorkspace,
    ExtraRepository,
    _owns,
    _public_stats,
    add_repositories,
    bind_workspace,
    bind_worktree,
    ends_on_question,
    follow_up_must_wait,
    is_steer,
    kept_session_index,
    row_activity,
    row_workspace,
    turn_may_run,
    unanswered_helpers,
)
from .agent_instructions import load_agent_instructions
from .billing import byok_catalog_for_user
from .chat_environments import usable_environment
from .chat_media import (
    MAX_MEDIA_PER_MESSAGE,
    MAX_MODEL_IMAGE_BYTES,
    attach_media_to_chat,
    load_media_data,
    load_owned_media,
    media_copy_bytes,
    store_tool_image,
    tool_media_ids,
)
from .chat_turns import chat_turns
from .connectors import connector_secret
from .late_subagents import (
    AUTHOR_KEY,
    CHAINED_KEY,
    LateSubagents,
    OwnRow,
    author_mark,
    beat_now,
    bill_late_helper,
    chat_rows,
    chat_writers,
    forget_deleted_turns,
    late_cents,
    late_work_runs,
    nested_calls,
    own_rows,
    rows_while_open,
    show_paused,
    summary_author,
    wake_permit,
    with_lost_ends,
)
from .local_runtime import require_local_mode
from .setup_draft import (
    AGENT_SETUP_LEASE_SECONDS,
    SETUP_DRAFT_WRITE_TOOLS,
    hold_agent_setup_lock,
    release_agent_setup_lock,
)
from .turn_events import (
    TURN_END,
    TurnLog,
    TurnNotices,
    join_running_turn,
    owns_turn,
    read_chat_notices,
    tell_held_answer,
    tell_held_answer_without_work,
    uses_turn_log,
)

logger = logging.getLogger(__name__)
# A suggestion has a larger prompt than a thinking label, and on a CLI engine a
# process start alone takes 3-7 s, so the label's 8 s limit made every CLI
# suggestion time out. The CLI side stops its run at 25 s.
# The chat title call uses this timeout too (_ai_title → _next_prompt_lm).
# Keep in sync with TITLE_RELOAD_GAPS_MS in frontend/src/features/agent-panel/lib/title-reload.ts.
_SUGGEST_TIMEOUT_SECONDS = 30.0
# A BYOK turn's catalog entry, by (username, model), with its ``time.monotonic()``. The user's BYOK
# catalog reads the key vault each time, and does not cache a custom endpoint that lists no models, so
# without this each turn could ask that endpoint again before its stream starts (SKY-1334).
_BYOK_ENTRY_TTL_SECONDS = 60.0
_byok_entry_cache: dict[tuple[str, str], tuple[float, Any]] = {}
# Turns read the cache in worker threads.
_byok_entry_lock = threading.Lock()
# How long the background task of a stopped turn waits for its context report. A Pi turn reports in
# its ``finally`` as soon as the cancel lands, so this only caps a turn that is slow to stop.
_STOPPED_REPORT_SECONDS = 5.0
# The tasks that store a stopped turn's late context report; the loop keeps only weak references.
_stopped_context_tasks: set[asyncio.Task[None]] = set()
# How long a turn waits for its BYOK catalog entry before its stream starts. A cold entry asks the
# vendor's /models; urlopen's 4 s limit does not cover a slow DNS lookup, and an offline Mac app would
# wait on it at the start of each turn. The lookup ends in the background and fills the caches.
_BYOK_LIMITS_WAIT_SECONDS = 1.5
_byok_limits_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="byok-limits")

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The title column's size. The UI cuts long titles on screen, so the stored title
# keeps the whole first message and a wider sidebar shows more of it.
TITLE_MAX_CHARS = 200
# Composer blocks for attached files and long pastes (frontend
# ``shared/ui/agent/pasted-text.ts``); their bodies are not the user's words.
_COMPOSER_BLOCK_RE = re.compile(
    r'<pasted_text>.*?</pasted_text>|<attached_file name="([^"]*)"(?: id="[^"]*")?>.*?</attached_file>', re.DOTALL
)
# Hidden setup wizard turns (frontend ``features/agent-panel/lib/screen-agent.ts``).
# The kickoff holds no user words; a Back turn carries the agent's request.
_WIZARD_KICKOFF_MARK = "[The wizard opened this screen; I typed nothing.]"
_WIZARD_BACK_MARK = "[The wizard went back to this screen for your request; I typed nothing.]"
# As long as the web app's own session token (``BACKEND_AUTH_TOKEN_TTL_SECONDS`` in ``shared/lib/auth.ts``).
_WAKE_TOKEN_SECONDS = 900
# A turn has no time limit of its own, and its tools send the turn's first token to the end. A token of the web app
# lives for minutes, and one unanswered approval alone takes that long.
_DETACHED_TOKEN_SECONDS = 24 * 60 * 60
# How often a detached turn looks for a Stop that another API process stored. The user sees it within 2 seconds.
_STORED_STOP_SECONDS = 1.0
# A client that did not start a turn stops and steers it with this and the turn's id, in place of the steer key.
_TURN_KEY_PREFIX = "turn:"
# On a detached turn's user row: the steer key that this stands for.
_STEER_KEY = "steer_key"
# On the user row of a send that failed before its turn ran. The same send may then start the turn.
_UNSTARTED_KEY = "turn_unstarted"
# A chat that a send creates gets its id from the send's own id, so a repeated send meets the same chat.
_NEW_CHATS = UUID("0b8a5d0c-6f0f-4c5e-9d5e-3f1f6d9b7a14")
# How long a repeated send waits for the log of a turn that starts now, and how often it looks.
_FIRST_TURN_SECONDS = 15.0
_FIRST_TURN_LOOK_SECONDS = 0.2
# The turns that run without their client, so each task needs a reference until it ends.
_DETACHED_TASKS: set[asyncio.Task[None]] = set()
_WAKE_FAILED = "Claude Code did not finish its reply to a background task that ended."
# A wake turn runs with no client, so its task needs a reference until it ends.
_WAKE_TASKS: set[asyncio.Task[Any]] = set()
# The chats, each with the user who started the subagents, whose main agent waits for a turn with their
# results. One turn takes every result that is there, so a user waits for one turn at most in a chat.
_RESULT_WAKES: dict[tuple[str, str], ResultWake] = {}
# How long a result waits before it looks again whether the chat's running turn ended.
_RESULT_WAKE_SECONDS = 1.0
# The saves of background ends that no turn waits for. A quit waits for them.
_END_SAVES: set[asyncio.Task[Any]] = set()
# The chats whose next prompt already names the work that an earlier process of the app lost.
_LOST_WORK_TOLD: set[str] = set()
_LOST_WORK_ROWS = 10

# T3's limits for the text that a new CLI session gets of an earlier one: the end of each command's output,
# and 16,000 tokens for all of them.
_COMMAND_OUTPUT_CHARS = 2_000
_COMMAND_RESULTS_CHARS = 64_000
# A longer first message (a pasted file) would take the room of newer turns.
_FIRST_REQUEST_TOKENS = 4_000

NEXT_PROMPT_MAX_TURNS = 100
NEXT_PROMPT_MAX_ACTIONS = 20


# One tool call an earlier assistant turn made, as the panel recorded it.
class ChatToolCall(BaseModel):
    tool: str = Field(..., max_length=200, description="MCP tool name.")
    status: str = Field(default="done", max_length=40, description="'done' or 'error'.")
    result: str | None = Field(
        default=None, description="Tool result text, in full. Compaction clears old results near the context window."
    )


_OptionText = Annotated[str, StringConstraints(min_length=1, max_length=200)]
# A model option's value: a choice's id, or the state of an on/off option.
ModelOptions = dict[_OptionText, StrictBool | _OptionText]


# One model or CLI that the user tagged in a message, as the model picker lists it.
class ModelTag(BaseModel):
    value: str = Field(..., min_length=1, max_length=200, description="The model id, as the model picker sends it.")
    label: str = Field(..., min_length=1, max_length=200, description="The model's name, as the message shows it.")
    effort: ReasoningEffort | RetiredEffort | Literal["persistent"] | None = Field(
        default=None,
        description="The reasoning effort the user chose for the model, or null for the model's default.",
    )
    at: list[tuple[NonNegativeInt, NonNegativeInt]] | None = Field(
        default=None,
        max_length=1000,
        description=(
            "The start and end of each place of the tag in the message, in UTF-16 units. Only the chat view reads "
            "it. The server does not compare it with the message: the view ignores a place that does not hold the tag."
        ),
    )


def _clean_offsets(text: str) -> list[int]:
    """Map each place in a text to its place in the text that :func:`make_storable` returns.

    Args:
        text: The text as it came in.

    Returns:
        The new place of each code point, and of the end.
    """
    offsets, high = [0], False
    for char in text:
        if char == "\x00":
            offsets.append(offsets[-1])
            continue
        # The two halves of a split character become one.
        joined = high and "\udc00" <= char <= "\udfff"
        offsets.append(offsets[-1] + (not joined))
        high = "\ud800" <= char <= "\udbff"
    return offsets


def _storable_message(data: Any, text_field: str, *fields: str) -> Any:
    """Clean the texts of a chat request, so the model reads the same text that the chat stores.

    PostgreSQL cannot hold a NUL or half a character. The ids stay as they are: two different ids must not
    become one.

    Args:
        data: The raw input of the request model.
        text_field: The field with the message, whose ``model_parts`` move with its text.
        fields: The other fields that hold text.

    Returns:
        The input with clean texts.
    """
    if not isinstance(data, dict):
        return data
    clean = {**data, **{field: make_storable(data[field]) for field in (text_field, *fields) if field in data}}
    text, parts = data.get(text_field), data.get("model_parts")
    if isinstance(text, str) and clean[text_field] != text and isinstance(parts, list):
        offsets = _clean_offsets(text)
        clean["model_parts"] = [
            [offsets[at] if isinstance(at, int) and 0 <= at < len(offsets) else at for at in part]
            if isinstance(part, list | tuple)
            else part
            for part in parts
        ]
    return clean


class ChatTurn(BaseModel):
    """A single prior turn in the agent conversation."""

    role: str = Field(..., description="'user' or 'assistant'.")
    content: str = Field(..., description="Message text.")
    id: int | None = Field(
        default=None,
        description="The saved message id, when the chat is saved. A compaction is stored on the user message with this id.",
    )
    tool_calls: list[ChatToolCall] = Field(
        default_factory=list,
        description="Assistant turns only: the tool calls that turn made, oldest first.",
    )
    media: list[dict[str, str]] = Field(
        default_factory=list,
        description="User turns only: the ``{name, kind}`` of each file the turn attached.",
    )
    model_parts: list[tuple[int, int]] = Field(
        default_factory=list,
        description="User turns only: the ``[start, end]`` places in the content that the user did not write.",
    )

    @model_validator(mode="before")
    @classmethod
    def _keep_storable_text(cls, data: Any) -> Any:
        """Clean the message's text before a check reads it.

        Args:
            data: The raw input.

        Returns:
            The input with text that can be stored.
        """
        return _storable_message(data, "content")


def history_for_agent(turns: list[ChatTurn]) -> list[dict[str, Any]]:
    """Copy each prior turn in full and attach each assistant turn's tool trace.

    No turn is cut here. The history is re-sent in full every turn, and
    ``agents.compaction`` alone bounds it: it clears old tool results first,
    then summarizes old turns.

    Without the trace the model only sees its own prose from earlier turns, so
    it cannot tell which id a past submit returned or why a past call failed.
    A user turn's files go only as a short note with their kind and name: the
    bytes went with that turn, and resending them would fill the context. A
    ``document`` gets no note: its text is already in the turn's content.

    Args:
        turns: The client-supplied prior turns, oldest first.

    Returns:
        One ``{role, content}`` dict for each turn, each assistant turn that
        called tools carrying a ``tools`` list, and each user turn with text
        that the user did not write its ``model_parts``.
    """
    history: list[dict[str, Any]] = []
    for turn in turns:
        content = turn.content
        noted = [item for item in turn.media if item.get("kind") != "document"] if turn.role == "user" else []
        if noted:
            notes = " ".join(f"[{item.get('kind', 'file')}: {item.get('name', '')}]" for item in noted)
            content = f"{content}\n{notes}" if content else notes
        entry: dict[str, Any] = {"role": turn.role, "content": content}
        if turn.role == "user" and turn.model_parts:
            entry["model_parts"] = turn.model_parts
        if turn.role == "assistant" and turn.tool_calls:
            entry["tools"] = [
                {
                    "tool": call.tool,
                    "status": call.status,
                    "result": call.result or "",
                }
                for call in turn.tool_calls
            ]
        history.append(entry)
    return history


class GeneralistAgentRequest(BaseModel):
    """Input for a single generalist-agent turn."""

    user_message: str = Field(..., description="The user's latest message.")
    chat_history: list[ChatTurn] = Field(default_factory=list, description="Prior {role, content} turns.")
    wizard_state: dict = Field(
        default_factory=dict,
        description=(
            "Snapshot of the wizard: ``{dataset_ready, columns_configured, "
            "signature_code, metric_code, model_configured, staged_dataset_id}``."
        ),
    )
    trust_mode: Annotated[
        TrustMode,
        BeforeValidator(
            # A list or dict is not hashable; it must reach the Literal check, which gives a 422.
            lambda value: LEGACY_TRUST_MODES.get(value, value) if isinstance(value, str) else value
        ),
    ] = Field(
        default="supervised",
        description=(
            "The chat mode. 'supervised' (confirm every gated tool), 'auto_accept_edits' (confirm "
            "commands and destructive tools only), 'auto' (confirm destructive tools only), "
            "'full_access' (never confirm). It also sets a host CLI's own approvals. The legacy "
            "'ask', 'auto_safe' and 'yolo' read as 'supervised', 'auto' and 'full_access'."
        ),
    )
    code_mode: bool = Field(
        default=False,
        description=(
            "Whether the model may call its tools from a script, so only the script's output enters "
            "the context. It applies to managed and own-key models, and to subagents on such a model, also in "
            "a host CLI chat. A host CLI model turns on the CLI's own code mode instead, where Skynet knows "
            "how. A setup screen ignores it."
        ),
    )
    prompt_suggestions: bool | None = Field(
        default=None,
        description=(
            "Whether the user's Chat setting for suggested messages is on, so Claude Code writes one after the turn. "
            "Without it, the Mac app uses what the last message sent. Only a Claude Code chat reads it."
        ),
    )
    command_sandbox: bool = Field(
        default=False,
        description=(
            "Whether the commands that a managed or own-key model runs on the user's computer run in the OS sandbox. "
            "A host CLI uses its own sandbox settings instead. A hosted chat ignores it."
        ),
    )
    chat_allowed_tools: list[Annotated[str, Field(max_length=128)]] = Field(
        default_factory=list,
        max_length=CHAT_RULES_MAX_TOOLS,
        description=(
            "Exact tool names the user allowed for this chat. The server ignores every name that a chat "
            "rule may not cover, such as the tools that spend the balance."
        ),
    )
    conversation_id: str | None = Field(
        default=None,
        description=(
            "Optional id of an existing thread to append to. When absent the "
            "server creates a new conversation and emits its id via the "
            "``conversation_meta`` SSE event before any other event."
        ),
    )
    regenerate: bool = Field(
        default=False,
        description=(
            "Replace the conversation's final user/assistant turn when its user text equals "
            "``user_message``; otherwise append the turn. With ``edit_user_text``, apply only "
            "when the edited turn is not found."
        ),
    )
    edit_user_text: str | None = Field(
        default=None,
        description=(
            "Original text of the user turn that this message edits. The stored copy of that turn and "
            "every later message of the conversation are deleted before the new turn is saved."
        ),
    )
    edit_user_occurrence: int = Field(
        default=0,
        ge=0,
        description=(
            "How many earlier user turns in the chat have the same text as the edited turn. It selects "
            "the edited turn when several stored turns share its text."
        ),
    )
    seen_message_id: int | None = Field(
        default=None,
        description=(
            "The newest saved message id that the client showed when the user sent this message. The server "
            "refuses the turn with 409 when a scheduled run stored a newer message in the chat."
        ),
    )
    locale: str | None = Field(
        default=None,
        description=(
            "UI locale code of the client (e.g. 'he', 'en', 'fr-CA'). Sets "
            "the language of the agent's replies; unknown or missing falls "
            "back to Hebrew."
        ),
    )
    model: str | None = Field(
        default=None,
        description=(
            "LiteLLM id of the catalog model to run this turn on (the "
            "composer's model menu). Absent runs the catalog's best-value "
            "default model."
        ),
    )
    reasoning_effort: ReasoningEffort | RetiredEffort | Literal["persistent"] | None = Field(
        default=None,
        description=(
            "Explicit reasoning-effort level for the chosen model; absent keeps the model's default. "
            "A hosted model runs ``ultra``, ``ultrathink``, ``ultracode`` and ``persistent`` at its top level; a local "
            "CLI gets a level that it offers."
        ),
    )
    fast_mode: bool = Field(
        default=False,
        description=(
            "Run this turn in fast mode on a supported local CLI or OpenRouter priority endpoint. "
            "Unsupported models ignore this flag."
        ),
    )
    model_options: ModelOptions = Field(
        default_factory=dict,
        max_length=16,
        description=(
            "The picked values of the model's own options, by option id, as the model menu lists them in ``options``. "
            "Only a local CLI reads them, and it ignores an option or a value that the model does not have."
        ),
    )
    ultrafast_mode: bool = Field(
        default=False,
        description=(
            "Run this turn on the model's OpenRouter Ultrafast endpoint; it wins over fast mode. "
            "A model with no Ultrafast endpoint runs at the standard tier."
        ),
    )
    interaction_mode: Literal["default", "plan"] = Field(
        default="default",
        description=(
            "``plan`` asks a host CLI that supports plan mode to propose a plan and change nothing. "
            "Other models ignore it."
        ),
    )
    timezone: str | None = Field(
        default=None,
        max_length=64,
        description="IANA time zone of the client. The chat's schedules run in it; missing or unknown means UTC.",
    )
    cli_account: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "Account id for a host CLI with several accounts. The chat keeps it. Absent uses the chat's "
            "account, else the default account."
        ),
    )
    subagent_accounts: dict[str, str] = Field(
        default_factory=dict,
        max_length=16,
        description=(
            "The user's account pick of each host CLI, by provider id. A subagent on a CLI that does not run the "
            "turn uses it. Empty means that the account is not known, and refuses such a subagent."
        ),
    )
    steer_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=STEER_KEY_MAX_CHARS,
        description=(
            "Client-chosen key for this turn. Messages posted to "
            "``/optimizations/agent-steer`` under it while the turn runs reach "
            "the agent at its next step, announced by a ``steer_applied`` event."
        ),
    )
    persist: bool = Field(
        default=True,
        description=(
            "Save the turn as a conversation. False runs the turn without saving: the server ignores "
            "``conversation_id``, ``regenerate`` and the edit fields, stores no row and emits no "
            "``conversation_meta`` event. The setup wizard's chat sends False."
        ),
    )
    compaction_summary: str | None = Field(
        default=None,
        max_length=compaction.SUMMARY_MAX_CHARS,
        description=(
            "Summary of the turns before ``chat_history`` from the chat's latest compaction. The "
            "agent gets it in place of those turns, and the next compaction updates it."
        ),
    )
    media_ids: list[str] = Field(
        default_factory=list,
        max_length=MAX_MEDIA_PER_MESSAGE,
        description=(
            "Ids from ``POST /agent/media`` of the images, video, audio and document originals attached "
            "to this message. The model sees the images when it accepts image input. Every other "
            "image, video and audio file is a reference, listed in a ``media_notice`` event. A document "
            "original is the attached file: the message names its path, and the agent reads it with commands."
        ),
    )
    media_cards: dict[str, Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]] = Field(
        default_factory=dict,
        max_length=MAX_MEDIA_PER_MESSAGE,
        description=(
            "Maps a document original's id in ``media_ids`` to the ``id`` of its file block in the "
            "message. The stored turn keeps it as the media item's ``card``, so the viewer links the "
            "original to its file after a reload."
        ),
    )
    workspace: ConversationWorkspace | None = Field(
        default=None,
        description=(
            "The repository or local folder the chat is about. The server stores it only when this "
            "turn creates the conversation; later turns keep the stored binding. A local folder "
            "binding needs the desktop app and a folder the user picked in it."
        ),
    )
    environment_id: str | None = Field(
        default=None,
        max_length=36,
        description=(
            "The environment that the chat's sandboxes start with; null means the default one. The server "
            "stores it only when this turn creates the conversation."
        ),
    )
    extra_repositories: list[ExtraRepository] = Field(
        default_factory=list,
        max_length=MAX_EXTRA_REPOSITORIES,
        description=(
            "The GitHub repositories that the user added to the one in ``workspace``. The server stores "
            "them only when this turn creates the conversation."
        ),
    )

    model_tags: list[ModelTag] = Field(
        default_factory=list,
        description=(
            "The models the user tagged in this message. The chat's model gives each one its part as a "
            "subagent. The stored turn keeps them."
        ),
    )
    model_parts: list[tuple[int, int]] = Field(
        default_factory=list,
        description=(
            "The ``[start, end]`` places in ``user_message``, in code points, that the user did not write: a quoted "
            "question, a plan, a form label. No name in them starts a command or loads a file or a skill. The stored "
            "turn keeps them."
        ),
    )
    detach: bool = Field(
        default=False,
        description=(
            "Whether the turn goes on when the client leaves. Its events then have an ``id``, and ``turn_end`` is the "
            "last one. ``conversation_meta`` names the ``turn_id`` with which the chat's owner can follow the turn "
            "again. It always needs a ``steer_key``. Stop and steer also take ``turn:<turn_id>`` as the key of such a "
            "turn. A turn that is not saved, and the desktop app, end with their client all the same."
        ),
    )
    client_turn_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{16,64}$",
        description=(
            "Random id that the client gives this message, for example a UUID. A second request with the same id in "
            "the same chat, or with no ``conversation_id`` when the first one had none, starts and charges no turn: "
            "it returns the first turn. A client that lost the reply to its request sends the same request again. "
            "A turn that is not saved ignores it."
        ),
    )
    history: Literal["stored"] | None = Field(
        default=None,
        description=(
            "``stored`` builds the model's history from the saved chat, as the web app does from the messages on "
            "view. ``chat_history`` and ``compaction_summary`` are then not allowed, and the turn has to be saved."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _keep_storable_text(cls, data: Any) -> Any:
        """Clean the message's text before a check reads it.

        Args:
            data: The raw input.

        Returns:
            The input with text that can be stored.
        """
        return _storable_message(
            data, "user_message", "edit_user_text", "model_tags", "compaction_summary", "wizard_state"
        )

    @model_validator(mode="after")
    def _cards_name_sent_media(self) -> GeneralistAgentRequest:
        """Refuse a card link for a file that the message does not send.

        Returns:
            The request.

        Raises:
            ValueError: A ``media_cards`` key is not in ``media_ids``.
        """
        if not set(self.media_cards) <= set(self.media_ids):
            raise ValueError("media_cards keys must be in media_ids.")
        return self

    @model_validator(mode="after")
    def _one_history(self) -> GeneralistAgentRequest:
        """Refuse a stored history next to one of the client's own, or without a saved chat.

        Returns:
            The request.

        Raises:
            ValueError: ``history`` comes with a field that it does not allow.
        """
        if self.history is not None and (
            "chat_history" in self.model_fields_set or self.compaction_summary is not None or not self.persist
        ):
            raise ValueError("history does not go with chat_history, compaction_summary or persist=false.")
        return self

    @model_validator(mode="after")
    def _stop_reaches_a_detached_turn(self) -> GeneralistAgentRequest:
        """Refuse a turn that goes on without its client and that Stop cannot find.

        Returns:
            The request.

        Raises:
            ValueError: ``detach`` is set without a ``steer_key``.
        """
        if self.detach and self.steer_key is None:
            raise ValueError("detach needs a steer_key.")
        return self


# Input for a compaction the user asked for with /compact.
class CompactChatRequest(BaseModel):
    chat_history: list[ChatTurn] = Field(..., description="The turns after the latest compaction, oldest first.")
    compaction_summary: str | None = Field(
        default=None, max_length=compaction.SUMMARY_MAX_CHARS, description="Summary from the chat's latest compaction."
    )
    instructions: str | None = Field(
        default=None, max_length=2000, description="What the summary should focus on (the /compact argument)."
    )
    conversation_id: str | None = Field(default=None, description="Saved conversation that stores the compaction.")
    model: str | None = Field(default=None, description="LiteLLM id of the chat's model; absent = default.")
    reasoning_effort: ReasoningEffort | RetiredEffort | Literal["persistent"] | None = Field(
        default=None, description="The chat's reasoning-effort level; absent keeps the model's default."
    )
    fast_mode: bool = Field(default=False, description="The chat's fast mode.")
    ultrafast_mode: bool = Field(default=False, description="The chat's Ultrafast mode.")

    @model_validator(mode="before")
    @classmethod
    def _keep_storable_text(cls, data: Any) -> Any:
        """Clean the texts before a check reads them.

        Args:
            data: The raw input.

        Returns:
            The input with text that can be stored.
        """
        return _storable_message(data, "instructions", "compaction_summary")


class ConfirmApprovalRequest(BaseModel):
    """Client → server reply to a ``pending_approval`` SSE event."""

    call_id: str = Field(..., max_length=24, description="The id carried by the pending_approval event.")
    approved: bool = Field(..., description="True to proceed with the tool, False to decline.")
    scope: ApprovalScope = Field(
        default="once",
        description=(
            "'conversation' also allows this tool for the rest of the chat, when a chat rule may cover it. "
            "'always' lets a host CLI that offered it keep the permission after the chat. "
            "'cancel' with approved=false declines a host CLI's request and stops its turn."
        ),
    )
    note: str | None = Field(
        default=None,
        max_length=DECLINE_NOTE_MAX_CHARS,
        description="What the user wrote with the decision. The agent reads it as user text.",
    )


class ConfirmApprovalResponse(BaseModel):
    """Ack for an approval confirm call."""

    resolved: bool


# The answers to a host CLI's questions, from a ``user_input_request`` event.
class AnswerInputRequest(BaseModel):
    call_id: str = Field(
        min_length=1, max_length=24, description="The ``request_id`` from the ``user_input_request`` event."
    )
    answers: dict[
        # Claude Code's question id is the whole question text.
        Annotated[str, StringConstraints(max_length=STEER_TEXT_MAX_CHARS)],
        Annotated[list[Annotated[str, StringConstraints(max_length=STEER_TEXT_MAX_CHARS)]], Field(max_length=50)],
    ] = Field(
        max_length=50,
        description="Maps each question's ``id`` to the picked option labels, or to the user's own text.",
    )
    attachments: dict[
        Annotated[str, StringConstraints(max_length=STEER_TEXT_MAX_CHARS)],
        Annotated[list[str], Field(max_length=MAX_MEDIA_PER_MESSAGE)],
    ] = Field(
        default_factory=dict,
        max_length=50,
        description=(
            "Maps a question's ``id`` to the ids from ``POST /agent/media`` of the files attached to its answer. "
            "The CLI gets each file's path with the answer. All the answers together take as many files as a message."
        ),
    )

    @model_validator(mode="after")
    def _limit_attachments(self) -> AnswerInputRequest:
        """Give the answers the file limit of one message.

        Returns:
            The request.

        Raises:
            ValueError: The answers have more files than one message takes.
        """
        if sum(map(len, self.attachments.values())) > MAX_MEDIA_PER_MESSAGE:
            raise ValueError(f"The answers can have {MAX_MEDIA_PER_MESSAGE} files at most.")
        return self


# The subagent call is the ``tool_start`` event's ``id`` (kind ``subagent``) of a host CLI turn.
class SubagentStopRequest(BaseModel):
    call_id: str = Field(min_length=1, max_length=200, description="The subagent's ``tool_start`` id.")
    conversation_id: str | None = Field(
        default=None,
        max_length=64,
        description="The chat; it lets the stop reach a command or work of an earlier turn.",
    )


_STEER_KEY_TEXT = "The turn's key, or ``turn:<turn_id>`` for a detached turn that the caller sent in their own chat."


# The key is the ``steer_key`` of the turn's own request, because a new chat has no id yet.
class TurnStopRequest(BaseModel):
    steer_key: str = Field(..., min_length=1, max_length=STEER_KEY_MAX_CHARS, description=_STEER_KEY_TEXT)


# T3's confirmed subagent outcome (``ProviderAdapterSubagentOutcome.status``).
class SubagentStopResponse(BaseModel):
    outcome: Literal["completed", "cancelled", "failed"]


# One prompt that the chat's CLI scheduled for itself. ``fires_at`` is in seconds since the epoch, and ``None``
# for a prompt that repeats; ``schedule`` is its rule in the CLI's words.
class CliSchedule(BaseModel):
    id: str
    prompt: str
    fires_at: float | None
    recurring: bool
    schedule: str


# ``prompts`` is ``None`` while a turn runs, when the CLI's schedules cannot be read.
class CliSchedulesResponse(BaseModel):
    prompts: list[CliSchedule] | None


class SteerMessageRequest(BaseModel):
    """A message for an agent turn that is still running."""

    steer_key: str = Field(..., min_length=1, max_length=STEER_KEY_MAX_CHARS, description=_STEER_KEY_TEXT)
    text: str = Field(..., min_length=1, max_length=STEER_TEXT_MAX_CHARS, description="The message text.")
    model_parts: list[tuple[int, int]] = Field(
        default_factory=list,
        description="The [start, end] places in text, in code points, that the user did not write.",
    )

    @model_validator(mode="before")
    @classmethod
    def _keep_storable_text(cls, data: Any) -> Any:
        """Clean the message's text before a check reads it.

        Args:
            data: The raw input.

        Returns:
            The input with text that can be stored.
        """
        return _storable_message(data, "text")


class SteerMessageResponse(BaseModel):
    """Ack for a steer message."""

    id: str


class SteerWithdrawRequest(BaseModel):
    """Take back the messages a finished turn never read."""

    steer_key: str = Field(..., min_length=1, max_length=STEER_KEY_MAX_CHARS, description=_STEER_KEY_TEXT)
    ids: list[str] | None = Field(
        default=None, max_length=100, description="Take back only these messages; omitted takes back every one."
    )


# Delivered ids preserve the outcome when a withdrawal response needs a retry.
class SteerWithdrawResponse(BaseModel):
    """Messages returned to the client, oldest first."""

    ids: list[str]
    delivered: list[str] = Field(default_factory=list, description="Ids already read by the agent, oldest first.")


class NextPromptTurn(BaseModel):
    """One turn of the conversation a next-message suggestion reads."""

    role: Literal["user", "assistant"] = Field(..., description="'user' or 'assistant'.")
    content: str = Field(..., description="Message text; the server clips long turns.")


class NextPromptRequest(BaseModel):
    """Input for one next-message suggestion."""

    turns: list[NextPromptTurn] = Field(
        ...,
        max_length=NEXT_PROMPT_MAX_TURNS,
        description="The conversation, oldest first; the last turn is the agent's.",
    )
    actions: list[str] = Field(
        default_factory=list,
        max_length=NEXT_PROMPT_MAX_ACTIONS,
        description="Short notes on what just happened (tool results, approvals, uploads), oldest first.",
    )
    locale: str | None = Field(default=None, description="UI locale code; sets the suggestion's language.")
    model: str | None = Field(
        default=None,
        description=(
            "The composer's model pick. The desktop app reads it to run the suggestion on the same engine, "
            "and the hosted app reads a saved key's pick to run it on that key."
        ),
    )
    conversation_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="The stored chat. The desktop app reads it to use the CLI account of that chat.",
    )


class NextPromptResponse(BaseModel):
    """The suggested next message, or an empty string when there is none."""

    suggestion: str


def _next_prompt_lm(job_store, username: str, model: str | None) -> tuple[Any | None, str]:
    """Build the small model a suggestion runs on; never the composer, interview or agent model.

    Hosted, it is the scored suggestion model (see
    :func:`~core.api.suggest_model.hosted_suggest_model`). In the Mac app, the
    composer pick only selects the engine; the suggestion runs on that
    engine's smallest model. A hosted pick of a saved key does the same on that key.

    Args:
        job_store: Job store whose engine holds the caller's engine setting and saved keys.
        username: The caller.
        model: The composer's model pick.

    Returns:
        ``(lm, token_source)``; ``lm`` is ``None`` when no model can run it.

    Raises:
        DomainError: When the Mac app's pick or a saved key's pick cannot be routed.
    """
    if not settings.local_mode and not is_hosted_key_pick(model):
        picked = hosted_suggest_model()
        lm = build_hosted_suggest_lm(picked, _SUGGEST_TIMEOUT_SECONDS) if picked else None
        return lm, TOKEN_SOURCE_MANAGED
    if is_host_cli_model(model):
        # A host CLI chat gets no model title, and :func:`_cli_next_prompt` runs its suggestion on the CLI.
        return None, TOKEN_SOURCE_MANAGED
    picked = engine_agent_model(job_store, username, model)
    config = route_local_byok_model(picked, job_store=job_store, username=username) or route_agent_model(picked)
    return build_local_suggest_lm(config, _SUGGEST_TIMEOUT_SECONDS), metering_token_source(config)


def _write_next_prompt(lm: Any, req: NextPromptRequest) -> str:
    """Ask a model for the suggestion.

    Args:
        lm: The model, called as a DSPy language model.
        req: The conversation and recent actions.

    Returns:
        The suggestion, or ``""``.
    """
    suggestion = suggest_next_prompt(
        lm,
        # The user can send the suggestion as an own message, so another person's text must not steer it.
        [(turn.role, hide_quotes(turn.content)) for turn in req.turns],
        [hide_quotes(action) for action in req.actions],
        _reply_language(req.locale),
    )
    return make_storable(suggestion)


def _cli_next_prompt(req: NextPromptRequest) -> str:
    """Write the suggestion of a host CLI chat on the CLI, model and account of its last turn, whose plan pays for it.

    Args:
        req: The conversation, recent actions and chat.

    Returns:
        The suggestion, or ``""``.
    """
    folder = local_workspace(req.conversation_id) if req.conversation_id else None
    try:
        return _write_next_prompt(lambda messages: [cli_suggestion.ask(messages, folder)], req)
    except Exception:
        logger.warning("next-message suggestion failed", exc_info=True)
        return ""


def next_prompt_suggestion(job_store, username: str, req: NextPromptRequest) -> str:
    """Write the user's likely next message, or ``""`` on any block or failure.

    A suggestion is optional help, so a blocked balance, an unroutable model
    or a failed call returns nothing instead of an error.

    Args:
        job_store: Job store whose engine backs billing.
        username: The caller, who pays for the call.
        req: The conversation and recent actions.

    Returns:
        The suggestion, or ``""``.
    """
    if not req.turns or req.turns[-1].role != "assistant" or not req.turns[-1].content.strip():
        return ""
    if settings.local_mode and is_host_cli_model(req.model):
        return _cli_next_prompt(req)
    try:
        if not is_hosted_key_pick(req.model):
            enforce_llm_balance(job_store, username)
        lm, token_source = _next_prompt_lm(job_store, username, req.model)
    except DomainError:
        return ""
    except Exception:
        logger.warning("next-message suggestion model unavailable", exc_info=True)
        return ""
    if lm is None:
        logger.info("next-message suggestion skipped: the engine has no model to run it")
        return ""
    logger.info("next-message suggestion on %s (%s)", getattr(lm, "model", "?"), token_source)
    try:
        return _write_next_prompt(lm, req)
    except Exception:
        logger.warning("next-message suggestion failed", exc_info=True)
        return ""
    finally:
        meter_llm_run(
            getattr(job_store, "engine", None),
            username,
            [lm],
            description="Agent suggestion",
            token_source=token_source,
        )


def _derive_title(user_message: str, media_name: str = "") -> str:
    """Auto-title a fresh conversation from the user's opening message.

    Keeps whitespace-collapsed text up to ``TITLE_MAX_CHARS``, with no
    ellipsis: the UI marks a cut on screen. Attached-file and
    pasted-text blocks are left out; a message with only files is titled
    from the first file's name. A message with no text and only media files
    is titled from the first media file's name. A setup wizard kickoff gives
    no title, and a wizard Back turn is titled from its request without the marker.

    Args:
        user_message: The first user turn's text.
        media_name: The name of the turn's first media file, if any.

    Returns:
        A short, single-line title suitable for the conversation header.
    """
    if user_message.lstrip().startswith(_WIZARD_KICKOFF_MARK):
        return ""
    user_message = user_message.lstrip().removeprefix(_WIZARD_BACK_MARK)
    typed = _COMPOSER_BLOCK_RE.sub(" ", user_message)
    if not typed.strip():
        files = [m.group(1) for m in _COMPOSER_BLOCK_RE.finditer(user_message) if m.group(1)]
        typed = files[0] if files else media_name
    collapsed = " ".join(typed.split())
    return collapsed[:TITLE_MAX_CHARS].rstrip()


@contextmanager
def _write_session(job_store, session: Session | None) -> Iterator[Session]:
    """Yield the caller's session, or a new one that commits when the block ends.

    A send passes one session to every step, so a failed step rolls back the
    new chat and the deleted turns with it.

    Args:
        job_store: Job-store instance whose engine backs a new session.
        session: The caller's open session, or None for a new one.

    Yields:
        The session to write in. The caller's session is flushed, not
        committed, so a later step in it sees these rows.
    """
    if session is not None:
        yield session
        session.flush()
        return
    with Session(job_store.engine) as own:
        yield own
        own.commit()


def _plain_chat_state(job_store, conversation_id: str | None, browser_state: WizardState) -> WizardState:
    """Give a plain chat's turn its stored environment in place of the browser's setup source.

    Args:
        job_store: The store whose engine holds the conversation.
        conversation_id: The chat of the turn; ``None`` for an unsaved chat.
        browser_state: The wizard fields the browser sent with the turn.

    Returns:
        The browser's fields without any source or draft field, with the chat's
        stored environment from :func:`_chat_environment` on top. An unbound
        chat with its own setup draft keeps the browser's fields unchanged.
    """
    environment = _chat_environment(job_store, conversation_id)
    if not environment and _has_setup_draft(job_store, conversation_id):
        # The chat's Setup tab can be closed while its setup lives on: the
        # browser's fields are then that setup, and dropping the repository
        # refuses every later setup write as out of order.
        return browser_state.copy()
    kept = {key: value for key, value in browser_state.items() if key not in SOURCE_FIELDS}
    return {**kept, **environment}


def _has_setup_draft(job_store, conversation_id: str | None) -> bool:
    """Tell whether a chat holds a setup draft that is not deleted.

    Args:
        job_store: The store whose engine holds the drafts.
        conversation_id: The chat of the turn; ``None`` for an unsaved chat.

    Returns:
        True when the chat has a live setup draft.
    """
    if not conversation_id:
        return False
    with Session(job_store.engine) as session:
        return (
            session.query(SetupDraftModel.conversation_id)
            .filter(SetupDraftModel.conversation_id == conversation_id, SetupDraftModel.deleted.is_(False))
            .first()
            is not None
        )


def _chat_environment(job_store, conversation_id: str | None) -> WizardState:
    """Read the folder or repository a plain chat works in, as wizard fields.

    The chat's stored binding is its environment: the user or the agent may
    change it between turns, so each turn reads it again.

    Args:
        job_store: The store whose engine holds the conversation.
        conversation_id: The chat of the turn; ``None`` for an unsaved chat.

    Returns:
        ``repo_provider`` with ``repo_path`` for a folder, or with
        ``repository`` and an optional ``repo_branch`` for a repository;
        empty for an unbound or unsaved chat, or one on a retired host.
    """
    if not conversation_id:
        return {}
    with Session(job_store.engine) as session:
        row = session.get(AgentConversationModel, conversation_id)
        if row is None or not row.repo_provider:
            return {}
        # A chat saved with a retired host reads as unbound, as in ``row_workspace`` (SKY-1322).
        if row.repo_provider != LOCAL_PROVIDER and row.repo_provider not in repo_hosts.HOSTS:
            return {}
        if row.repo_provider == LOCAL_PROVIDER:
            return {"repo_provider": LOCAL_PROVIDER, "repo_path": chat_worktrees.work_folder(session, row) or ""}
        fields: WizardState = {"repo_provider": row.repo_provider, "repository": row.repository or ""}
        if row.repo_branch:
            fields["repo_branch"] = row.repo_branch
        return fields


_WORKTREE_FIELDS = {"env_mode", "worktree_path", "worktree_branch", "worktree_base", "worktree_from_origin"}


def _change_chat_environment(
    job_store, conversation_id: str, username: str, raw: dict[str, Any] | None
) -> dict[str, Any]:
    """Store a chat's new folder or repository binding for the agent's ``set_environment`` tool.

    It runs the same checks as the chat PATCH: a folder needs the Mac app and
    a folder the user picked there. Unlike the PATCH, it never copies the scratch
    files into the folder: the agent writes there only through the gated workspace
    tools, so an agent-started move cannot put a file in the user's project.

    Args:
        job_store: The store whose engine holds the conversation.
        conversation_id: The chat of the turn.
        username: The chat's owner.
        raw: The new binding in the API's shape, or ``None`` to clear it.

    Returns:
        ``{"workspace": ...}`` with the stored binding (``None`` when cleared),
        or ``{"error": reason}`` that the agent reads.
    """
    try:
        # Only the user picks a worktree, so the agent's binding cannot name one.
        workspace = (
            ConversationWorkspace.model_validate({key: raw[key] for key in raw if key not in _WORKTREE_FIELDS})
            if raw is not None
            else None
        )
    except ValidationError as exc:
        return {"error": "; ".join(str(error["msg"]) for error in exc.errors())}
    with Session(job_store.engine) as session:
        row = session.get(AgentConversationModel, conversation_id)
        if row is None or row.username != username:
            return {"error": "The chat is not saved yet."}
        try:
            bind_workspace(row, workspace)
            bind_worktree(session, row, workspace)
        except DomainError as exc:
            if exc.code == "local.folder_not_picked":
                # The agent never reaches a folder the user did not open in the app.
                return {"error": "The user did not open this folder in the app. Ask them to open it in the picker."}
            return {"error": f"The environment cannot be set: {exc.code}."}
        session.commit()
    return {"workspace": workspace.model_dump(exclude=_WORKTREE_FIELDS) if workspace else None}


class TurnClaim(NamedTuple):
    """The owner a turn reads, and the ``working`` mark it writes with that read.

    ``overlaps`` is True when another turn of the chat may still run.
    """

    owner: str
    beat: datetime | None = None
    prior_activity: str | None = None
    prior_at: datetime | None = None
    overlaps: bool = False


# Not a request model: a scheduled turn comes from the runner, never from a client.
@dataclasses.dataclass(frozen=True)
class ScheduledTurn:
    """The claimed run that starts a turn, and who follows its events."""

    run: ClaimedRun
    on_event: OnEvent


def _turn_owner(
    job_store,
    conversation_id: str | None,
    username: str,
    attaches_media: bool,
    replaces_turns: bool = False,
    trust_mode: str | None = None,
    scheduled: bool = False,
    known_ends: bool = False,
    alone: bool = False,
) -> TurnClaim:
    """Return the owner of the chat a turn goes to, and refuse what an editor may not do.

    An editor's turn adds to the owner's chat and bills the editor's own
    wallet. It never uses the owner's command box, repository, folder or
    files (see the router's ``guest`` turn).

    The turn marks the chat ``working`` under the same row lock that an
    ownership transfer takes. So a transfer either sees this turn and refuses,
    or commits first and this read gets the new owner.

    Args:
        job_store: The store whose engine holds the conversation, or None.
        conversation_id: The chat of the turn; ``None`` for a new chat.
        username: The caller.
        attaches_media: True when the turn attaches files.
        replaces_turns: True when the turn edits a user message or
            regenerates a reply, which deletes stored turns.
        trust_mode: The permission mode of a user's own turn, which the
            chat's schedules may not exceed; ``None`` leaves them as they are.
        scheduled: True for a turn that a schedule starts, which never runs
            beside another turn of the chat.
        known_ends: True to also use what this process knows of its own turns
            (:mod:`.chat_turns`). A turn that runs here then holds the chat
            until it ends, also when its mark is stale. Overlapped turns that
            all ended here do not hold it. False uses only the chat's row.
        alone: True for a follow-up turn, which runs only in its owner's
            chat and never beside another turn.

    Returns:
        The chat owner's username, with the mark's heartbeat and the activity
        it replaced. A new or unknown chat gets ``username`` and no mark;
        :func:`_ensure_conversation` handles it.

    Raises:
        DomainError: 403 when the caller is neither the owner nor an editor,
            or when an editor attaches files, edits or regenerates a turn, or
            sends a turn to a chat bound to the owner's local folder; 409 when
            a scheduled turn meets another turn, or a user's turn a scheduled one;
            404 or 409 when an ``alone`` turn cannot run now.
    """
    if job_store is None or not conversation_id:
        return TurnClaim(username)
    with Session(job_store.engine) as session:
        row = session.scalars(
            select(AgentConversationModel)
            .where(AgentConversationModel.id == conversation_id)
            .with_for_update(key_share=True)
        ).first()
        if row is None and alone:
            raise DomainError("agent.conversation.not_found", status=404)
        if row is None:
            return TurnClaim(username)
        if alone and (row.username != username or follow_up_must_wait(row)):
            raise DomainError("agent.follow_up.busy", status=409)
        # A caller who may not send a turn must not mark the chat working:
        # that mark would block the owner's transfer.
        if not may_continue(session, row, username):
            raise DomainError("agent.conversation.forbidden", status=403)
        # The editor's files would be stored as theirs, out of the owner's
        # reach, an edit or a regenerate deletes the owner's history, and the
        # local folder is on the owner's computer.
        if row.username != username and (attaches_media or replaces_turns or row.repo_provider == LOCAL_PROVIDER):
            raise DomainError("agent.conversation.forbidden", status=403)
        running = turn_may_run(row)
        if running and scheduled:
            raise DomainError(BUSY_CODE, status=409)
        # A run's new chat is listed before its turn writes the first mark.
        if (running or (row.activity_at is None and not scheduled)) and chat_has_run(
            session, conversation_id, datetime.now(UTC)
        ):
            raise DomainError("agent.follow_up.busy" if alone else "agent.schedule.running", status=409)
        if trust_mode is not None:
            note_user_turn(session, username, conversation_id, trust_mode)
        overlaps = (chat_turns.may_run if known_ends else turn_may_run)(row)
        at = datetime.now(UTC)
        claim = TurnClaim(row.username, at, row.activity, row.activity_at, overlaps)
        if not claim.overlaps:
            # The new turn's own calls must never look like the ones of a turn that died.
            restore_lost_calls(session, conversation_id, partial(late_work_runs, session, conversation_id))
            _end_dead_marks(session, conversation_id)
        chat_turns.mark(row, at, at)
        row.activity = ACTIVITY_WORKING
        row.activity_at = claim.beat
        session.commit()
    return claim


def _end_dead_marks(session: Session, conversation_id: str) -> None:
    """Take the running mark from the turns of a chat in which none runs: their process died before it did so.

    Else such a turn looks like the running one as soon as the chat is busy again.

    Args:
        session: The open DB session, which holds the chat's lock.
        conversation_id: The chat.
    """
    marked = select(AgentMessageModel).where(
        AgentMessageModel.conversation_id == conversation_id,
        AgentMessageModel.role == "user",
        AgentMessageModel.router_metadata[TURN_RUNS_KEY].as_boolean().is_(True),
    )
    for message in session.scalars(marked.with_for_update()):
        _drop_turn_mark(message)


def _drop_turn_mark(message: AgentMessageModel) -> None:
    """Take the mark of a running turn from a user row.

    Args:
        message: The row, which its session locks: the turn's other writes replace the same value.
    """
    kept = {key: value for key, value in (message.router_metadata or {}).items() if key != TURN_RUNS_KEY}
    message.router_metadata = kept or None


def _newest_message_asks(session: Session, conversation_id: str) -> bool:
    """Tell whether the chat's newest stored message asks a question, as the app shows it.

    The hidden row of a wake turn does not count: a wake turn whose start
    fails frees its claim before that row is deleted.

    Args:
        session: The open DB session.
        conversation_id: The chat.

    Returns:
        Whether the newest message is an assistant reply that ends on a question.
    """
    newest = (
        select(AgentMessageModel.id)
        .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.content != _WAKE_MARK)
        .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
        .limit(1)
    )
    query = select(AgentMessageModel.role, AgentMessageModel.tool_calls).where(
        AgentMessageModel.id == newest.scalar_subquery()
    )
    if session.get_bind().dialect.name == "postgresql":
        # The calls of a reply can hold megabytes of results, so load them only when one of them is a question.
        query = query.where(AgentMessageModel.tool_calls.bool_op("@>")([{"tool": ASK_USER_TOOL}]))
    last = session.execute(query).first()
    return last is not None and ends_on_question(last.role, last.tool_calls)


def _release_turn_claim(job_store, conversation_id: str | None, claim: TurnClaim) -> None:
    """Put back the activity that a turn's mark replaced, when the turn stops before it streams; never raise.

    A question comes back only while the chat's newest message still asks
    it: the turn can stop after it stored the user's answer.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The turn's chat; ``None`` for a new chat, which has no mark.
        claim: The turn's claim. Nothing changes when a later turn owns the row.
    """
    if claim.beat is None or not conversation_id:
        return
    try:
        with Session(job_store.engine) as session:
            # The same row lock as the end write and a job notice, so a
            # notice cannot land between the read and the update.
            session.execute(
                select(AgentConversationModel.id)
                .where(AgentConversationModel.id == conversation_id)
                .with_for_update(key_share=True)
            )
            prior = claim.prior_activity
            if prior == ACTIVITY_QUESTION and not _newest_message_asks(session, conversation_id):
                prior = None
            session.execute(
                update(AgentConversationModel)
                .where(AgentConversationModel.id == conversation_id, AgentConversationModel.activity_at == claim.beat)
                .values(activity=prior, activity_at=claim.prior_at)
            )
            session.commit()
    except Exception:
        logger.exception("Failed to release the turn's activity mark")
    finally:
        chat_turns.end(conversation_id, claim.beat)


def _turn_order_lock(conversation_id: str) -> asyncio.Lock:
    """Return the lock that lets the turns of a Mac app chat store their rows in the order in which they run.

    It is not the CLI's own ``chat_lock``: a CLI turn takes that one while this one is held.

    Args:
        conversation_id: The stored chat.

    Returns:
        The chat's lock.
    """
    return chat_lock(local_workspace(conversation_id) / "turn-order")


async def _acquire_turn_order(order: asyncio.Lock, conversation_id: str) -> None:
    """Take a chat's turn order for a user's message.

    A turn that the CLI began by itself can hold it while a card waits, with no time limit. The user wrote
    instead of answering, so its cards expire as not approved, and the message runs next.

    Args:
        order: The lock of :func:`_turn_order_lock`.
        conversation_id: The stored chat.
    """

    async def expire() -> None:
        """Expire the cards again and again: that turn may still be in its setup."""
        while True:
            expire_wake_cards(conversation_id)
            await asyncio.sleep(1)

    expiring = asyncio.create_task(expire()) if order.locked() else None
    try:
        await order.acquire()
    finally:
        if expiring is not None:
            expiring.cancel()


def _cli_session_id(conversation_id: str) -> str:
    """Read the CLI session that a chat continues.

    Args:
        conversation_id: The stored chat.

    Returns:
        The session id, or an empty string.
    """
    session_id = (read_cli_file(local_workspace(conversation_id) / CLI_SESSION_FILE) or {}).get("resume_id")
    return session_id if isinstance(session_id, str) else ""


def _cli_began_a_turn(conversation_id: str) -> bool:
    """Tell whether the chat's kept CLI began a turn by itself that no turn streams yet.

    Args:
        conversation_id: The stored chat.

    Returns:
        Whether a wake turn has something to stream.
    """
    return woken(_cli_session_id(conversation_id))


def _left_account_provider(req: GeneralistAgentRequest) -> str | None:
    """Return the host CLI whose account a message changes for its chat.

    Args:
        req: The request. A rewind counts as no change: it takes back the reply that the old account owes.

    Returns:
        The provider id, or ``None`` when the chat stays on its account.
    """
    resolved = registry.resolve(req.model)
    if resolved is None or req.cli_account is None or req.conversation_id is None or _rewinds(req):
        return None
    provider_id = resolved[0].provider_id
    try:
        before = cli_accounts.recorded(provider_id, local_workspace(req.conversation_id))
    except cli_accounts.AccountError:
        # The damaged file names no account that a reply could run on.
        return None
    return None if before in (None, req.cli_account) else provider_id


def _turn_account(
    model: str | None,
    conversation_id: str | None,
    model_config: ModelConfig | None,
    engine: Any,
    username: str,
    *,
    guest: bool,
) -> dict[str, Any] | None:
    """Tell who pays for a turn's model calls, for the message details (SKY-1443).

    Args:
        model: The picked model.
        conversation_id: The stored chat, or ``None``.
        model_config: The turn's resolved config, or ``None`` off the own-key route.
        engine: The database engine, or ``None``.
        username: The account that runs the turn.
        guest: Whether the turn is an editor's in another person's chat. The owner reads the stored
            stats, so they then hold no name of the editor's key or account.

    Returns:
        ``kind`` (``managed``, ``own_key`` or ``cli``), with the provider and the names that are
        known; ``None`` when a read failed. It never holds a key or a part of one. The chat stores a CLI
        account by its ``id``, without the name and the email: see :func:`_without_account_names`.
    """
    try:
        resolved = registry.resolve(model)
        if resolved is not None:
            provider_id = resolved[0].provider_id
            account: dict[str, Any] = {"kind": "cli", "provider": provider_id}
            account_id = (
                cli_accounts.recorded(provider_id, local_workspace(conversation_id))
                if conversation_id and not guest
                else None
            )
            if account_id is not None:
                known = cli_quota.cached_account(provider_id, account_id) or {}
                used = cli_accounts.find(provider_id, account_id)
                # Each status check saves the email, so after a switch outside Skynet the last read of
                # the limits can still describe the old sign-in.
                if used.email and known.get("email") != used.email:
                    known = {}
                account |= {
                    "id": account_id,
                    "name": used.name or None,
                    "email": known.get("email") or used.email or None,
                    "plan": known.get("plan"),
                }
            return account
        if model_config is None or metering_token_source(model_config) != TOKEN_SOURCE_BYOK:
            return {"kind": "managed"}
        provider = model_config.byok_provider
        keys = [] if guest or engine is None else ProviderKeyVault(engine=engine).run_keys(username, verified_only=True)
        label = next((key.label for key in keys if key.provider == provider), None)
        return {"kind": "own_key", "provider": provider, "label": label}
    except Exception:
        # The details are only for display, so a failed read must not break the finished turn.
        logger.exception("Failed to read the account of a turn")
        return None


def _without_account_names(stats: dict[str, Any]) -> dict[str, Any]:
    """Leave the email and the name of the CLI account out of the stats that the chat stores.

    Only ``accounts.json`` and the local UI hold them. The stored chat can go to other readers. It keeps
    the account's id, from which the local UI finds the current email.

    Args:
        stats: The stats of a turn, as the client gets them.

    Returns:
        The stats to store.
    """
    account = stats.get("account")
    if not isinstance(account, dict):
        return stats
    kept = {key: value for key, value in account.items() if key not in ("name", "email")}
    return {**stats, "account": kept}


def _with_wake_replies(job_store, conversation_id: str, turns: list[ChatTurn]) -> list[ChatTurn]:
    """Add the replies that a chat's CLI began by itself and that the sending client did not show yet.

    A new session knows only this history, and such a reply can end while the message waits. The client can
    also have stopped the message before this one, so a reply can belong before the client's last message.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.
        turns: The client's earlier turns, oldest first.

    Returns:
        The turns with the missing replies in their stored order.
    """
    merged, at = list(turns), len(turns)

    def known(role: str, content: str) -> int | None:
        """Find a stored row in the client's turns before ``at``, down to the client's last message there.

        Args:
            role: The row's role.
            content: The row's text.

        Returns:
            The turn's place, or ``None``.
        """
        for place in range(at - 1, -1, -1):
            turn = merged[place]
            if turn.role == role and turn.content.strip() == content.strip():
                return place
            if turn.role == "user" and turn.content != _WAKE_MARK:
                break
        return None

    with Session(job_store.engine) as session:
        rows = session.execute(
            select(AgentMessageModel.role, AgentMessageModel.content)
            .where(AgentMessageModel.conversation_id == conversation_id)
            # A reply stored late has a higher id than the newer message, but an earlier time.
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
        )
        messages, reply = 0, ""
        for role, content in rows:
            if role != "user":
                reply = content or ""
                continue
            if content != _WAKE_MARK:
                place = known("user", content)
                at = at if place is None else place
                messages += 1
                if messages == 2 or at == 0:
                    break
            elif reply.strip():
                place = known("assistant", reply)
                if place is None:
                    merged.insert(at, ChatTurn(role="assistant", content=reply))
                else:
                    at = place
            reply = ""
    return merged


# The end of a stream whose chat was deleted while it ran. It is not ``agent.conversation.not_found``: that code
# says that no work began, so a setup chat sends the refused turn again by itself.
_CHAT_DELETED_EVENT = (
    'event: error\ndata: {"error": "This chat was deleted.", "code": "agent.conversation.deleted"}\n\n'
)

# The end of a stream that broke on the server. The page words it, as the exception's text is internal.
_FAILED_EVENT = "event: error\ndata: {}\n\n"


class _ChatStreamingResponse(StreamingResponse):
    """An SSE response of a chat's paid work, which the user's Stop or a delete of the chat ends."""

    def __init__(
        self,
        content: AsyncIterator[Any],
        conversation_id: str | None,
        stages: Sequence[AsyncIterator[dict[str, Any]]],
        turn_end: TurnEnd | None = None,
        **kwargs: Any,
    ) -> None:
        """Build the response.

        Args:
            content: The SSE body, or the plain events of a scheduled turn, which is never sent.
            conversation_id: The chat, or ``None`` when it is not stored.
            stages: The generators under the body that save, stop or charge the work, in the order to close them.
            turn_end: Gets the cause when the client leaves or the user stops the turn.
            **kwargs: The :class:`StreamingResponse` options.
        """
        super().__init__(content, **kwargs)
        self.conversation_id = conversation_id
        self.turn_end = turn_end or TurnEnd()
        self._stages: list[AsyncIterator[Any]] = [content, *stages]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response until it ends, the client leaves or the turn is stopped, then close it.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        started = ended = told_end = False

        async def tracked(message: Message) -> None:
            """Send one message, and note how far the response is.

            Args:
                message: The ASGI message.
            """
            nonlocal started, ended, told_end
            started = True
            told_end = told_end or message.get("body", b"").startswith((b"event: done\n", b"event: error\n"))
            ended = message["type"] == "http.response.body" and not message.get("more_body", False)
            await send(message)

        async def watched() -> Message:
            """Receive one message, and note when the client leaves.

            Returns:
                The ASGI message.
            """
            message = await receive()
            if message["type"] == "http.disconnect":
                self.turn_end.record("connection_lost")
            return message

        try:
            with stoppable_turn(self.conversation_id, self.turn_end) as stop:
                await super().__call__(scope, watched, tracked)
            if stop.cancelled_caught and not ended:
                # The client did not leave, so its stream gets a normal end and not a broken connection.
                with contextlib.suppress(OSError):
                    if not started:
                        await send(
                            {"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers}
                        )
                    # The page that shows the chat can be another one than the page that deleted it.
                    deleted = self.conversation_id is not None and chat_deleted(self.conversation_id)
                    body = _CHAT_DELETED_EVENT.encode() if deleted else b""
                    await send({"type": "http.response.body", "body": body, "more_body": False})
        except Exception:
            # Without an end event, the page would show a lost connection for a turn that is stored as failed.
            if started and not told_end:
                with contextlib.suppress(OSError):
                    await send({"type": "http.response.body", "body": _FAILED_EVENT.encode(), "more_body": False})
            raise
        finally:
            await self.close()

    async def close(self) -> None:
        """Close the stages that the stop left open.

        A stop that lands in an outer stage never reaches the inner ones. Python then closes
        them only when it collects them, so the charge would come late or not at all.
        The body itself waits for the step that a stop cancels (:func:`cancel_and_wait`).
        """
        keep_until_closed(asyncio.current_task())
        with anyio.CancelScope(shield=True):
            for stage in self._stages:
                # A step that did not end within the wait of ``cancel_and_wait`` still runs its stages.
                # They get the cancel, and each one saves and charges when that step ends.
                if not isinstance(stage, AsyncGeneratorType) or stage.ag_running:
                    continue
                try:
                    await stage.aclose()
                except Exception:
                    logger.exception("Failed to close a stage of the chat's stream")


class _TurnStreamingResponse(_ChatStreamingResponse):
    """A turn's SSE response that runs ``on_close`` when it ends, also when the send fails."""

    def __init__(
        self,
        content: AsyncIterator[Any],
        conversation_id: str | None,
        stages: Sequence[AsyncIterator[dict[str, Any]]],
        on_close: Callable[[], Awaitable[None]],
        turn_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Build the response.

        Args:
            content: As in :class:`_ChatStreamingResponse`.
            conversation_id: The chat, or ``None`` when it is not stored.
            stages: As in :class:`_ChatStreamingResponse`.
            on_close: Runs once the response ends or fails.
            turn_id: The turn's id, or ``None`` when it is not stored.
            **kwargs: The :class:`StreamingResponse` options.
        """
        super().__init__(content, conversation_id, stages, **kwargs)
        self.turn_id = turn_id
        self._on_close = on_close
        self._last_steps: list[Callable[[], None]] = []

    def then(self, step: Callable[[], None]) -> None:
        """Run one more step when the response ends, after ``on_close``.

        Args:
            step: The step. It also runs when ``on_close`` fails.
        """
        self._last_steps.append(step)

    async def close(self) -> None:
        """Close the stages, then run ``on_close`` and the last steps.

        A disconnect before the first body read, or a header send that fails,
        never starts the body, so the body's own ``finally`` never runs.
        """
        try:
            await super().close()
            await self._on_close()
        finally:
            while self._last_steps:
                self._last_steps.pop()()


async def _watch_stored_stop(turn_end: TurnEnd) -> None:
    """End a detached turn within 2 seconds when another API process stored the user's Stop.

    Args:
        turn_end: The turn's end, with its owner and key.
    """
    if turn_end.steer_key is None:
        return
    stops = get_pi_subagent_stops()
    while True:
        await asyncio.sleep(_STORED_STOP_SECONDS)
        if await asyncio.to_thread(stops.take_stored_stop, turn_end.steer_key, turn_end.owner):
            stop_turn(turn_end.owner, turn_end.steer_key)
            return


async def _run_detached(response: _TurnStreamingResponse, log: TurnLog) -> None:
    """Run a turn to its end with no client, and write its events to its log.

    The turn ends on the same path as with a client: the response saves, charges and frees everything. Only
    its receiver is another one.

    Args:
        response: The turn.
        log: Its log.
    """

    async def receive() -> Message:
        """Wait forever: no client can leave.

        Returns:
            Never.
        """
        return await asyncio.Future()

    async def send(message: Message) -> None:
        """Write one event to the log.

        Args:
            message: The ASGI message.
        """
        text = message.get("body", b"").decode()
        # Each follower gets keep-alive comments of its own.
        if text and not text.startswith(":"):
            log.append(text)

    writing = asyncio.create_task(log.write())
    stopping = asyncio.create_task(_watch_stored_stop(response.turn_end))
    try:
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    except Exception as error:
        # Without the error's own text, which can hold the user's words.
        frames = "".join(traceback.format_tb(error.__traceback__))
        logger.log(logging.ERROR, "A detached chat turn failed: %s\n%s", type(error).__name__, frames)
    finally:
        stopping.cancel()
        # After the response, so a client that reads it finds the reply saved and charged.
        log.append(TURN_END)
        await asyncio.wait({writing})


def _detach(response: _TurnStreamingResponse, turn_id: str) -> StreamingResponse:
    """Give a turn to a task of its own, and answer its client with the turn's events.

    Args:
        response: The turn, which did not start.
        turn_id: Its id.

    Returns:
        The response that follows the turn.
    """
    response.turn_end.detached = True
    log = TurnLog(turn_id)
    follower = log.follow()
    task = asyncio.create_task(_run_detached(response, log))
    _DETACHED_TASKS.add(task)
    task.add_done_callback(_DETACHED_TASKS.discard)
    return follower


def _saved_times(before: datetime | None, after: datetime) -> dict[str, str | None]:
    """Name the chat's saved time before and after one write, for the turn's events.

    A tab shows this write only on top of the state it had. So it moves its own
    time to ``updated_at`` only when that time is ``updated_from``.

    Args:
        before: The chat's ``updated_at`` that the write replaced; ``None`` for a new chat.
        after: The ``updated_at`` that the write stored.

    Returns:
        The event fields ``updated_from`` and ``updated_at``.
    """
    return {
        "updated_from": as_utc(before).isoformat() if before else None,
        "updated_at": as_utc(after).isoformat(),
    }


def _ensure_conversation(
    job_store,
    conversation_id: str | None,
    username: str,
    user_message: str,
    media_name: str = "",
    session: Session | None = None,
    workspace: ConversationWorkspace | None = None,
    schedule_title: str | None = None,
    environment_id: str | None = None,
    extra_repositories: Sequence[ExtraRepository] = (),
    by_user: bool = True,
    new_id: str | None = None,
) -> tuple[str, str]:
    """Create a new conversation row when one isn't supplied; touch existing rows.

    A fresh conversation gets an auto-derived title from the user's first
    message; an existing one keeps its (possibly user-renamed) title and only
    has ``updated_at`` bumped.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: Optional caller-supplied conversation id.
        username: Authenticated principal that owns the row.
        user_message: First user message (used for auto-title on creation).
        media_name: The first media file's name; it titles a message with no text.
        session: The caller's open session; None opens one and commits it.
        workspace: The repository or local folder binding a new conversation
            gets; an existing conversation keeps its own.
        schedule_title: The schedule's title on a scheduled turn. It names a
            new chat, and the chat stays unread: the user did not write.
        environment_id: The caller's environment for a new conversation.
        extra_repositories: The repositories added to a new conversation's own one.
        by_user: False for a follow-up turn, which the user did not read.
        new_id: The id of a new chat; ``None`` for a random one.

    Returns:
        ``(conversation_id, title)`` — the id is freshly generated when input
        was ``None``; ``title`` is the post-state value.

    Raises:
        DomainError: 403 when ``conversation_id`` exists and the caller is
            neither its owner nor an editor; 404 when an explicit id is unknown or the caller
            has no such environment; 400 when a local folder binding is refused (see ``bind_workspace``)
            or an added repository does not fit the chat.
    """
    now = datetime.now(UTC)
    with _write_session(job_store, session) as session:
        if conversation_id:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None:
                raise DomainError("agent.conversation.not_found", status=404)
            if not may_continue(session, row, username):
                raise DomainError("agent.conversation.forbidden", status=403)
            row.updated_at = cast(Any, now)
            if row.username == username and schedule_title is None and by_user:
                # The owner's own message: they read the chat to write it.
                row.last_seen_at = cast(Any, now)
                # An archived chat pauses its schedules, so a chat in use again must not stay archived.
                row.archived_at = None
            return cast(str, row.id), cast(str, row.title)
        new_id = new_id or str(uuid4())
        title = schedule_title or _derive_title(user_message, media_name)
        row = AgentConversationModel(
            id=new_id,
            username=username,
            title=title,
            pinned=False,
            archived_at=None,
            created_at=now,
            updated_at=now,
            last_seen_at=now if schedule_title is None else None,
        )
        bind_workspace(row, workspace)
        add_repositories(row, extra_repositories)
        if environment_id is not None:
            row.environment_id = usable_environment(session, username, environment_id).id
        session.add(row)
        if workspace is not None and workspace.env_mode == "worktree":
            bind_worktree(session, row, workspace)
        return new_id, title


def _chat_code_mode(session: Session, conversation_id: str, wanted: bool) -> bool:
    """Return whether a chat runs in code mode, and fix it at the chat's first message.

    Args:
        session: The open session; the caller commits it.
        conversation_id: The chat.
        wanted: What the message asks for. It counts only for a chat with no mode yet.

    Returns:
        The chat's mode.
    """
    row = session.get(AgentConversationModel, conversation_id)
    if row is None:
        return wanted
    if row.code_mode is None:
        row.code_mode = wanted
    return bool(row.code_mode)


def _save_ai_title(job_store, conversation_id: str, cut_title: str, title: str) -> bool:
    """Replace the cut title with the model's title, unless the user renamed the chat.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The new conversation.
        cut_title: The title cut from the first message, stored at creation.
        title: The model's title.

    Returns:
        Whether the title was saved.
    """
    with Session(job_store.engine) as session:
        # Compare and set in one statement: a rename that lands while the
        # model writes changes the row, so the update matches nothing.
        saved = (
            session.query(AgentConversationModel)
            .filter(AgentConversationModel.id == conversation_id, AgentConversationModel.title == cut_title)
            .update({AgentConversationModel.title: title}, synchronize_session=False)
        )
        session.commit()
    return saved == 1


def _typed_words(user_message: str) -> str:
    """Keep the words the user typed: no composer blocks and no setup wizard back mark.

    Args:
        user_message: The first user message.

    Returns:
        The typed words, whitespace collapsed.
    """
    return " ".join(_COMPOSER_BLOCK_RE.sub(" ", user_message.lstrip().removeprefix(_WIZARD_BACK_MARK)).split())


def _ai_title(
    job_store, username: str, model: str | None, conversation_id: str, user_message: str, cut_title: str
) -> str:
    """Write and save a model title for a new chat; ``""`` on any block or failure.

    It runs on the next-message suggestion's small model, with the same
    balance gate, BYOK routing and metering, so the cut title stays when
    anything blocks it.

    Args:
        job_store: Job store whose engine backs billing and the conversation row.
        username: The caller, who pays for the call.
        model: The composer's model pick; the Mac app and a saved key's pick read it.
        conversation_id: The new conversation.
        user_message: The first user message.
        cut_title: The title cut from the first message.

    Returns:
        The saved title, or ``""`` when the cut title stays.
    """
    typed = _typed_words(user_message)
    if not typed:
        return ""
    try:
        if not is_hosted_key_pick(model):
            enforce_llm_balance(job_store, username)
        lm, token_source = _next_prompt_lm(job_store, username, model)
    except DomainError:
        return ""
    except Exception:
        logger.warning("chat title model unavailable", exc_info=True)
        return ""
    if lm is None:
        return ""
    try:
        title = make_storable(write_chat_title(lm, typed))
    except Exception:
        logger.warning("chat title failed", exc_info=True)
        title = ""
    finally:
        meter_llm_run(
            getattr(job_store, "engine", None),
            username,
            [lm],
            description="Agent chat title",
            token_source=token_source,
        )
    if not title or title == cut_title:
        return ""
    try:
        return title if _save_ai_title(job_store, conversation_id, cut_title, title) else ""
    except Exception:
        logger.warning("chat title save failed", exc_info=True)
        return ""


# Holds each running title task so the event loop does not drop it when the
# stream that started it closes first; the thread still saves the title.
_TITLE_TASKS: set[asyncio.Future[str]] = set()


def _start_title_task(
    job_store, username: str, model: str | None, conversation_id: str, user_message: str, cut_title: str
) -> asyncio.Future[str]:
    """Start :func:`_ai_title` in a worker thread, in parallel with the turn.

    Args:
        job_store: Job store whose engine backs billing and the conversation row.
        username: The caller.
        model: The composer's model pick.
        conversation_id: The new conversation.
        user_message: The first user message.
        cut_title: The title cut from the first message.

    Returns:
        The task; it resolves to the saved title or ``""``.
    """
    task = asyncio.ensure_future(
        asyncio.to_thread(_ai_title, job_store, username, model, conversation_id, user_message, cut_title)
    )
    _TITLE_TASKS.add(task)
    task.add_done_callback(_TITLE_TASKS.discard)
    return task


def _cli_title_task(
    job_store, conversation_id: str, cut_title: str
) -> tuple[asyncio.Future[str], Callable[[str], Awaitable[None]]]:
    """Make the title task of a new host CLI chat, which the CLI itself names.

    A CLI that names its session reports the title in the turn, so the title costs no Skynet model call.

    Args:
        job_store: Job store whose engine backs the conversation row.
        conversation_id: The new conversation.
        cut_title: The title cut from the first message.

    Returns:
        The task, which resolves to the saved title or ``""``, and the callback that saves
        the CLI's title. The callback runs on the turn's event loop.
    """
    task: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _TITLE_TASKS.add(task)
    task.add_done_callback(_TITLE_TASKS.discard)

    async def on_title(raw: str) -> None:
        """Save the CLI's title unless the user renamed the chat, and resolve the task.

        Args:
            raw: The CLI's title.
        """
        title = " ".join(make_storable(raw).split())[:TITLE_MAX_CHARS].rstrip()
        saved = ""
        if title and title != cut_title:
            try:
                if await asyncio.to_thread(_save_ai_title, job_store, conversation_id, cut_title, title):
                    saved = title
            except Exception:
                logger.warning("chat title save failed", exc_info=True)
        if not task.done():
            task.set_result(saved)

    return task, on_title


async def _end_title_task(
    source: AsyncIterator[dict[str, Any]], title_task: asyncio.Future[str]
) -> AsyncIterator[dict[str, Any]]:
    """Pass ``source`` through; when it ends, a CLI that wrote no title leaves the cut title.

    Args:
        source: The turn's event stream.
        title_task: The CLI title task.

    Yields:
        The source events.
    """
    try:
        async for item in source:
            yield item
    finally:
        if not title_task.done():
            title_task.set_result("")


def _persist_user_turn(
    job_store,
    conversation_id: str,
    content: str,
    *,
    steer: bool = False,
    compaction: dict[str, Any] | None = None,
    media: list[ChatMediaModel] | None = None,
    cards: dict[str, str] | None = None,
    replaced: bool = False,
    copy_bytes: int | None = None,
    model_tags: list[dict[str, Any]] | None = None,
    model_parts: Sequence[Sequence[int]] | None = None,
    scheduled: dict[str, str] | None = None,
    author: str | None = None,
    chained: bool = False,
    client_turn_id: str | None = None,
    steer_key: str | None = None,
    session: Session | None = None,
) -> int:
    """Insert the user's message into ``agent_messages``.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: Owning conversation id.
        content: User message text as received from the client. Its file
            paths are changed to name the chat's own copies of the files.
        steer: True for a message sent while a turn runs. A run's setup chat
            keeps a steer as part of that turn, not as a later turn.
        compaction: The compaction entry of the turn this message replaces, if any.
        media: The caller's attached files. The row names them, so a reload
            shows them again. The conversation holds its own rows for them, so
            deleting the chat deletes them and never touches another chat.
        cards: The file block id that each document original belongs to, by
            the caller's media id.
        replaced: True when this message replaces stored turns (an edit or a
            regenerate). The files that only those turns named are deleted.
        copy_bytes: The file copy bytes that the caller already checked
            against the storage quota; None checks the quota here.
        model_tags: The models the user tagged in the message.
        scheduled: The ``{id, title}`` of the schedule that sent the message, not the user.
        model_parts: The ``[start, end]`` places in ``content`` that the user did not write.
        author: Who sends the message, since an editor also writes in the owner's chat. The chat's
            reads never return it.
        chained: Whether Skynet starts the turn by itself for subagents that such a turn started.
        client_turn_id: The id that the client gave the send. No other row of the chat has it.
        steer_key: The key of a detached turn, for a client that knows only the turn.
        session: The caller's open session; None opens one and commits it.

    Returns:
        The id of the new row.

    Raises:
        DomainError: 409 when copies of the files would go over the storage
            quota, and 409 ``agent.media.changed`` when the files changed after
            the caller checked the quota.
        HTTPException: 404 when an attached file is deleted before it attaches.
    """
    metadata: dict[str, Any] = {"steer": True} if steer else {TURN_RUNS_KEY: True}
    if compaction:
        metadata["compaction"] = compaction
    if author:
        metadata[AUTHOR_KEY] = author_mark(author)
    if chained:
        metadata[CHAINED_KEY] = True
    if steer_key:
        metadata[_STEER_KEY] = steer_key
    if model_tags:
        metadata["model_tags"] = model_tags
    if scheduled:
        metadata["scheduled"] = scheduled
    if model_parts:
        # A chat file's new id is as long as its old one, so the paths' new ids below move no place.
        metadata["model_parts"] = [list(part) for part in model_parts]
    with _write_session(job_store, session) as session:
        if media:
            held = attach_media_to_chat(
                session, job_store, media[0].username, [row.id for row in media], conversation_id, copy_bytes
            )
            # A file deleted after the send loaded it must fail the send, not
            # store a turn that names a missing file.
            if any(row.id not in held for row in media):
                raise HTTPException(status_code=404, detail="Attachment not found.")
            metadata["media"] = [
                {"id": held[row.id], "name": row.filename, "kind": row.kind}
                | ({"card": cards[row.id]} if row.kind == "document" and row.id in (cards or {}) else {})
                for row in media
            ]
            content = rewrite_paths(content, held)
        if replaced:
            _free_unnamed_media(session, conversation_id, {item["id"] for item in metadata.get("media", [])})
        message = AgentMessageModel(
            conversation_id=conversation_id,
            role="user",
            content=content,
            tool_calls=None,
            model=None,
            router_metadata=metadata or None,
            client_turn_id=client_turn_id,
            created_at=datetime.now(UTC),
        )
        session.add(message)
        session.flush()
        return message.id


class _RepeatedSendError(Exception):
    """The chat already has the message of this send, so the send starts no turn."""


def _stored_send(session: Session, conversation_id: str | None, client_turn_id: str) -> AgentMessageModel | None:
    """Find the message that an earlier request with the same id stored.

    Args:
        session: The open session.
        conversation_id: The chat.
        client_turn_id: The send's id.

    Returns:
        The message, or ``None``.
    """
    return session.scalar(
        select(AgentMessageModel).where(
            AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.client_turn_id == client_turn_id
        )
    )


def _never_ran(message: AgentMessageModel) -> bool:
    """Tell whether a send failed after it stored its message and before its turn ran.

    Args:
        message: The message.

    Returns:
        Whether it did.
    """
    return bool((message.router_metadata or {}).get(_UNSTARTED_KEY))


def _new_chat_id(username: str, client_turn_id: str) -> str:
    """Return the id of the chat that a send creates.

    The primary key then lets only one of two equal sends create it. The username keeps the chats of two
    users apart.

    Args:
        username: The user.
        client_turn_id: The send's id.

    Returns:
        The id.
    """
    return str(uuid5(_NEW_CHATS, f"{username}\n{client_turn_id}"))


class _FirstSend(NamedTuple):
    """What an earlier request with the same id left: its chat, and its turn if that one ran.

    ``logs`` tells whether that turn is one that writes its events to a log.
    """

    conversation_id: str
    turn_id: str | None = None
    runs: bool = False
    logs: bool = False


def _first_send(engine: Engine, conversation_id: str | None, client_turn_id: str, username: str) -> _FirstSend | None:
    """Look for an earlier request with the same id.

    Args:
        engine: The chat database.
        conversation_id: The chat of the send, or ``None`` for a new one.
        client_turn_id: The send's id.
        username: The caller.

    Returns:
        What it left, or ``None`` when the send is the first one.

    Raises:
        DomainError: 403 when the caller may not write in the chat, or another user sent the message.
    """
    chat_id = conversation_id or _new_chat_id(username, client_turn_id)
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, chat_id)
        if chat is None:
            return None
        if not may_continue(session, chat, username):
            raise DomainError("agent.conversation.forbidden", status=403)
        message = _stored_send(session, chat_id, client_turn_id)
        if message is None or _never_ran(message):
            return _FirstSend(chat_id)
        metadata = message.router_metadata or {}
        if metadata.get(AUTHOR_KEY) != author_mark(username):
            raise DomainError("agent.conversation.forbidden", status=403)
        # A new chat has no heartbeat before its turn writes one. A process that died leaves the mark of the turn.
        fresh = datetime.now(UTC) - as_utc(message.created_at) < timedelta(seconds=ACTIVITY_STALE_SECONDS)
        runs = bool(metadata.get(TURN_RUNS_KEY)) and (fresh or turn_may_run(chat))
        return _FirstSend(chat_id, str(message.id), runs, _STEER_KEY in metadata)


def _turn_key(engine: Engine | None, key: str, username: str) -> str:
    """Resolve the key with which a client stops or steers a turn.

    Args:
        engine: The chat database.
        key: The turn's steer key, or ``turn:<turn_id>``.
        username: The caller.

    Returns:
        The turn's steer key. A key that names no turn that the caller sent in their own chat comes back
        unchanged, and it reaches nothing.
    """
    turn_id = key.removeprefix(_TURN_KEY_PREFIX)
    if engine is None or turn_id == key or not owns_turn(engine, turn_id, username):
        return key
    with Session(engine) as session:
        message = session.get(AgentMessageModel, int(turn_id))
        return (message.router_metadata or {}).get(_STEER_KEY, key) if message is not None else key


def _may_have_helpers(session: Session, conversation_id: str) -> bool:
    """Tell whether a chat can hold a subagent call, without a read of the chat's calls.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        ``False`` only when no row has one. Always ``True`` on SQLite, which has no such JSON operators.
    """
    if session.get_bind().dialect.name != "postgresql":
        return True
    # A turn with no reply yet, or that a crash ended, has its calls on its user row.
    found = or_(
        type_coerce(AgentMessageModel.tool_calls, JSONB).contains([{"tool": SUBAGENT_TOOL}]),
        type_coerce(AgentMessageModel.router_metadata, JSONB).has_key("helpers"),
    )
    return bool(session.scalar(select(exists().where(AgentMessageModel.conversation_id == conversation_id, found))))


def _with_key_models(calls: list[Any], reply_model: str | None) -> list[Any]:
    """Name the key of the subagents that ran on an own-key reply's own model.

    An older reply stored them under the model's plain id, which now means the hosted model.

    Args:
        calls: The reply's stored calls.
        reply_model: The reply's stored model pick.

    Returns:
        The calls, where a subagent on the reply's own model has the reply's keyed pick.
    """
    if not is_hosted_key_pick(reply_model):
        return calls
    named = []
    for call in calls:
        payload = call.get("payload") if isinstance(call, dict) else None
        arguments = payload.get("arguments") if isinstance(payload, dict) else None
        if (
            isinstance(payload, dict)
            and isinstance(arguments, dict)
            and arguments.get("model") == str(reply_model).partition("::")[2]
        ):
            call = {**call, "payload": {**payload, "arguments": {**arguments, "model": reply_model}}}
        named.append(call)
    return named


def _chat_helpers(
    engine: Engine | None, conversation_id: str, username: str, *, away: bool = False
) -> tuple[tuple[HelperTask, ...], tuple[SubagentNotice, ...]]:
    """Read the finished subagent tasks of a stored chat, and the ends that its main agent did not get.

    Args:
        engine: The database engine, or ``None`` when the store has none.
        conversation_id: The chat's id.
        username: Whose turn asks. The ends of another user's subagents wait for that user's next
            message, unless that user can no longer write in the chat.
        away: Whether Skynet starts the turn by itself. It then reads only :func:`own_rows`, whether or
            not another user can still write.

    Returns:
        The tasks and the ends, oldest first; none when the chat cannot be read, so the turn still runs.
    """
    if engine is None:
        return (), ()
    # Read before the rows: a subagent leaves this list only after its end is stored.
    live = open_late_calls(conversation_id)
    try:
        with Session(engine) as session:
            if not _may_have_helpers(session, conversation_id):
                return (), ()
            rows = chat_rows(session, conversation_id)
            chat = session.get(AgentConversationModel, conversation_id)
            writers = chat_writers(session, chat) if chat is not None else set()
            others = {author_mark(writer) for writer in writers - {username}}
    except Exception:
        logger.exception("Failed to read the chat's finished subagents")
        return (), ()
    # The rows of :func:`own_rows` have no model.
    models = [row.model for row in rows]
    if away:
        # An empty row keeps the place of what is left out, and whose message a reply answers.
        rows = [
            own or OwnRow(row.role, "", None, {k: v for k, v in (row.router_metadata or {}).items() if k == AUTHOR_KEY})
            for row, own in zip(rows, own_rows(rows, username), strict=True)
        ]
    lost = unanswered_helpers(rows)
    calls: list[Any] = []
    told: set[str] = set()
    author: str | None = None

    def add(found: list[Any], author: str | None) -> None:
        """Take the calls of a turn.

        Args:
            found: The calls.
            author: The mark of the user whose message the turn answers.
        """
        calls.extend(found)
        if author in others:
            told.update(str(call.get("id")) for call in found)

    for index, row in enumerate(rows):
        if index in lost:
            add(lost[index], author)
        if row.role == "assistant" and isinstance(row.tool_calls, list):
            # A reply that stands after a newer message names whom it answers.
            by = (row.router_metadata or {}).get(AUTHOR_KEY, author)
            ended = with_lost_ends(row.tool_calls, row.router_metadata, live) or []
            add(_with_key_models(ended, models[index]), by)
        elif row.role == "user" and isinstance(row.router_metadata, dict):
            told.update(row.router_metadata.get("helper_notices") or ())
        if row.role == "user" and not (row.router_metadata or {}).get("steer"):
            author = (row.router_metadata or {}).get(AUTHOR_KEY)
    if len(rows) in lost:
        add(lost[len(rows)], author)
    return stored_helpers(calls), tuple(notice for notice in stored_notices(calls) if notice.call_id not in told)


def _stored_history(engine: Engine, conversation_id: str, username: str) -> tuple[list[ChatTurn], str | None]:
    """Read a chat's prior turns as the panel sends them with a message.

    Skynet starts a turn by itself when a late subagent ends, and no panel sends the history then.
    Keep in sync with ``chatWindow`` in frontend/src/features/agent-panel/lib/compaction.ts.

    Args:
        engine: The database engine.
        conversation_id: The chat.
        username: Whose rights the turn has. It gets the entries of :func:`own_rows` only.

    Returns:
        The turns from the latest compaction on, oldest first, and that compaction's summary.
    """
    with Session(engine) as session:
        rows = chat_rows(session, conversation_id)
    turns: list[ChatTurn] = []
    summary: str | None = None
    for row, own in zip(rows, own_rows(rows, username), strict=True):
        if own is None:
            continue
        metadata = own.router_metadata
        if metadata.get("compaction"):
            turns, summary = [], metadata["compaction"].get("summary")
        user = own.role == "user"
        media = [{"name": item["name"], "kind": item["kind"]} for item in metadata.get("media") or ()] if user else []
        if not (own.content or "").strip() and not media:
            continue
        turns.append(
            ChatTurn(
                role=own.role,
                content=own.content,
                id=row.id,
                media=media,
                model_parts=(metadata.get("model_parts") or []) if user else [],
                tool_calls=[]
                if user
                else [
                    ChatToolCall(
                        tool=call["tool"],
                        status="error" if call.get("status") == "error" else "done",
                        result=json.dumps(call["payload"]["result"], ensure_ascii=False)
                        if "result" in (call.get("payload") or {})
                        else None,
                    )
                    for call in own.tool_calls or ()
                    if call.get("tool") != "submit" and call.get("status") != "running"
                ],
            )
        )
    return turns, summary


def _command_results(engine: Engine, conversation_id: str, username: str) -> dict[int, list[str]]:
    """Read what the newest commands of a chat printed, for a CLI session that does not hold them.

    As T3's handoff: a command keeps the end of its output, because its verdict stands there, and all of
    them together stay small, so they never crowd out the conversation.

    Args:
        engine: The database engine.
        conversation_id: The chat.
        username: Whose rights the turn has. It gets the entries of :func:`own_rows` only.

    Returns:
        The texts by the id of the reply that ran the commands, oldest first.
    """
    with Session(engine) as session:
        rows = chat_rows(session, conversation_id)
    found: dict[int, list[str]] = {}
    room = _COMMAND_RESULTS_CHARS
    for row, own in reversed(list(zip(rows, own_rows(rows, username), strict=True))):
        calls = own.tool_calls or () if own is not None and own.role == "assistant" else ()
        for call in reversed(calls):
            payload = call.get("payload") or {}
            command = (payload.get("arguments") or {}).get("command")
            ran = payload.get("kind") == "command" or call.get("tool") == EXEC_COMMAND_TOOL
            if not ran or payload.get("parentId") or not command or call.get("status") == "running":
                continue
            line = shlex.join(map(str, command)) if isinstance(command, list) else str(command)
            result = payload.get("result")
            output = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False) if result else ""
            if len(output) > _COMMAND_OUTPUT_CHARS:
                output = f"[truncated]\n{output[-_COMMAND_OUTPUT_CHARS:]}"
            text = f"Command: {line[:_COMMAND_OUTPUT_CHARS]}\nExit code: {payload.get('exitCode', 'unknown')}\n{output}"
            room -= len(text)
            if room < 0:
                return found
            found.setdefault(row.id, []).insert(0, text)
    return found


def _tell_lost_work(engine: Engine, conversation_id: str, username: str) -> None:
    """Hold the work that ended with an earlier process of the app for the chat's next prompt, as T3 does.

    An end that this process sees goes to the prompt from memory, so only a chat's first turn in a process has
    to read the rows. Work that the user or the agent stopped has another end than ``lost``.

    Args:
        engine: The database engine.
        conversation_id: The chat.
        username: Whose rights the turn has. It hears of the work in :func:`own_rows` only.
    """
    if conversation_id in _LOST_WORK_TOLD:
        return
    with Session(engine) as session:
        rows = chat_rows(session, conversation_id)
        replied = session.scalar(
            select(func.max(AgentMessageModel.created_at)).where(
                AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "assistant"
            )
        )
    # Only after the read, so a read that fails leaves the work for the next turn.
    _LOST_WORK_TOLD.add(conversation_id)
    if replied is None:
        return
    # A later reply came from a turn that heard of every earlier end.
    told = as_utc(replied).timestamp() * 1000
    known = open_background_calls() | running_cli_calls(conversation_id)
    known |= {held.call_id for table in command_tables(conversation_id) for held in table.held() if held.call_id}
    crashed = crashed_calls()
    lost = []
    for own in own_rows(rows, username):
        for call in own.tool_calls or () if own is not None and own.role == "assistant" else ():
            payload = call.get("payload") or {}
            if not left_work_running(call) or payload.get("late") or call.get("id") in known:
                continue
            reason = payload.get("backgroundReason")
            if not payload.get("backgroundEnd"):
                reason = LOST_APP_CLOSED if call.get("id") in crashed else LOST_CLI_CLOSED
                end = {
                    "backgroundEnd": "lost",
                    "backgroundEndedAt": int(time.time() * 1000),
                    "backgroundReason": reason,
                }
                end_background_call(engine, conversation_id, call["id"], end)
            elif payload["backgroundEnd"] != "lost" or (payload.get("backgroundEndedAt") or 0) <= told:
                continue
            arguments = payload.get("arguments") or {}
            command = arguments.get("command") or arguments.get("cmd") or arguments.get("description")
            title = shlex.join(map(str, command)) if isinstance(command, list) else str(command or "background work")
            lost.append(BackgroundEnded(call["id"], "lost", reason=reason, title=title))
    note_cli_ends(conversation_id, lost[-_LOST_WORK_ROWS:])


def _with_gap_note(full: list[dict[str, Any]], kept: list[dict[str, Any]], summary: str | None) -> list[dict[str, Any]]:
    """Say what a cut history leaves out, and keep the first request, which tells what the chat is about.

    Args:
        full: All history entries, oldest first.
        kept: The newest entries that fit.
        summary: The summary that stands before ``full``. It already tells the first request.

    Returns:
        ``kept`` itself when nothing is left out, else the first request, a note, and ``kept``.
    """
    gone = len(full) - len(kept)
    if not gone:
        return kept
    first = [] if summary or compaction.entry_tokens(full[0]) > _FIRST_REQUEST_TOKENS else [full[0]]
    left = gone - len(first)
    note = {"role": "assistant", "content": f"[{left} earlier messages are not here, because they do not fit.]"}
    return [*first, *([note] if left else []), *kept]


class _ChatWorksError(Exception):
    """Another turn of the chat started after the check of a turn that Skynet starts by itself."""


def _chat_works(engine: Engine, conversation_id: str, known_ends: bool = False) -> bool | None:
    """Tell whether a turn of a chat runs now, in any process.

    Args:
        engine: The database engine.
        conversation_id: The chat.
        known_ends: As for :func:`_turn_owner`.

    Returns:
        Whether one runs, or ``None`` when the chat is gone.
    """
    with Session(engine) as session:
        row = session.get(AgentConversationModel, conversation_id)
        return None if row is None else (chat_turns.may_run if known_ends else turn_may_run)(row)


def _wake_for_results(engine: Engine, late: LateTurn) -> None:
    """Start the chat's turn for the results of its late subagents, unless one waits already.

    Args:
        engine: The chat database.
        late: The turn that started a subagent which ended.
    """
    chat = late.conversation_id
    key = (chat, late.owner)
    if late.wake is None or key in _RESULT_WAKES:
        return
    _RESULT_WAKES[key] = late.wake

    async def run() -> None:
        """Wait for the chat's running turn, then start the turn as the chat's latest message set it."""
        order = _turn_order_lock(chat)
        waits = True
        try:
            while True:
                model = _RESULT_WAKES[key].model
                resolved = registry.resolve(model) if is_host_cli_model(model) else None
                if resolved is not None:
                    # An update refuses turns, and nothing would start this one again.
                    await cli_busy.wait_for_update(resolved[0].provider_id)
                await order.acquire()
                try:
                    works = await asyncio.to_thread(_chat_works, engine, chat, not is_host_cli_model(model))
                except BaseException:
                    order.release()
                    raise
                if not works:
                    break
                order.release()
                await asyncio.sleep(_RESULT_WAKE_SECONDS)
            # A result from now on needs a turn of its own.
            wake = _RESULT_WAKES.pop(key)
            waits = False
            if works is None:
                order.release()
                return
            await wake.start(order)
        except _ChatWorksError:
            await asyncio.sleep(_RESULT_WAKE_SECONDS)
            _wake_for_results(engine, late)
        except Exception:
            # The results stay unread, so the next message brings them.
            logger.exception("The turn for the subagents' results failed")
        finally:
            # Once this one started, the entry belongs to the wake of a later result.
            if waits:
                _RESULT_WAKES.pop(key, None)

    task = asyncio.get_running_loop().create_task(run())
    _WAKE_TASKS.add(task)
    task.add_done_callback(_WAKE_TASKS.discard)


def _free_unnamed_media(session: Session, conversation_id: str, keep: set[str]) -> None:
    """Delete the chat's files that no stored turn names any more.

    An edit or a regenerate deletes the turns that named the old files, so
    without this the files stay, and count against storage, until the chat goes.

    Args:
        session: The open session; the caller commits it.
        conversation_id: The chat to clean.
        keep: The ids that the new, not yet flushed, turn names.
    """
    held = set(session.scalars(select(ChatMediaModel.id).where(ChatMediaModel.conversation_id == conversation_id)))
    if not held - keep:
        return
    turns = session.execute(
        select(AgentMessageModel.router_metadata, AgentMessageModel.tool_calls).where(
            AgentMessageModel.conversation_id == conversation_id
        )
    )
    named = set(keep)
    for meta, calls in turns:
        named.update(tool_media_ids(calls))
        media = meta.get("media") if isinstance(meta, dict) else None
        if isinstance(media, list):
            named.update(item.get("id") for item in media if isinstance(item, dict))
    unnamed = held - named
    if unnamed:
        session.execute(delete(ChatMediaModel).where(ChatMediaModel.id.in_(unnamed)))


def _from_message_on(message: Any) -> ColumnElement[bool]:
    """Match a message and every message after it in the chat's order.

    A reply that is stored late has a newer id than the message it stands before, so the id alone is not the order.

    Args:
        message: The first message, with its ``id`` and ``created_at``.

    Returns:
        The condition; the caller adds the chat.
    """
    return or_(
        AgentMessageModel.created_at > message.created_at,
        and_(AgentMessageModel.created_at == message.created_at, AgentMessageModel.id >= message.id),
    )


def _discard_latest_turn(
    job_store,
    conversation_id: str,
    only_if_text: str | None = None,
    only_if_media: list[str] | None = None,
    session: Session | None = None,
) -> dict[str, Any] | None:
    """Delete the final persisted user turn and every response after it.

    The regenerate UI replaces the latest assistant response in memory. Remove
    the matching persisted suffix before saving its replacement so reopening
    the conversation does not reveal duplicate copies of the same turn. A
    user-only suffix is also removed, which covers retrying a failed stream
    before an assistant row was written.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: Conversation whose latest turn should be replaced.
        only_if_text: When set, delete nothing unless the latest user turn has
            exactly this text.
        only_if_media: When set, delete nothing unless the latest user turn
            names exactly these file ids, in order. Messages with only files
            all have empty text, so the text alone cannot tell them apart.
        session: The caller's open session; None opens one and commits it.

    Returns:
        The compaction entry stored on the deleted user turn, so its
        replacement keeps the summary and its cost; ``None`` when it had none.
    """
    with _write_session(job_store, session) as session:
        latest_user = (
            session.query(AgentMessageModel)
            .filter(
                AgentMessageModel.conversation_id == conversation_id,
                AgentMessageModel.role == "user",
                # A wake turn holds no user words, so it is never the turn that the user sends again.
                AgentMessageModel.content != _WAKE_MARK,
            )
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
            .first()
        )
        if latest_user is None or (only_if_text is not None and latest_user.content != only_if_text):
            return None
        metadata = latest_user.router_metadata or {}
        if only_if_media is not None and [item.get("id") for item in metadata.get("media", [])] != only_if_media:
            return None
        entry = metadata.get("compaction")
        session.query(AgentMessageModel).filter(
            AgentMessageModel.conversation_id == conversation_id,
            _from_message_on(latest_user),
        ).delete(synchronize_session=False)
        return entry


def _discard_from_user_turn(
    job_store, conversation_id: str, user_text: str, occurrence: int, session: Session | None = None
) -> tuple[bool, dict[str, Any] | None]:
    """Delete the stored copy of the edited user turn and every message after it.

    Edit-and-resend keeps only the turns before the edited one in memory, so the
    stored history must lose the same suffix; otherwise a reload shows the old
    turn and its replies with the edited copy appended after them. The turn is
    found by its text, not its position: the chat can show turns that were never
    stored (a send refused before it was saved), and the store can hold steered
    turns that never reached the chat. When a missing turn shares the edited
    text, no stored turn matches and nothing is deleted, never a wrong turn.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: Conversation whose history is cut.
        user_text: Original text of the edited turn.
        occurrence: How many earlier chat user turns have the same text.
        session: The caller's open session; None opens one and commits it.

    Returns:
        Whether a stored turn matched and was deleted with its suffix, and the
        compaction entry stored on that turn: its summary covers only earlier
        turns, so the edited copy keeps it.
    """
    with _write_session(job_store, session) as session:
        edited = (
            session.query(AgentMessageModel.id, AgentMessageModel.created_at, AgentMessageModel.router_metadata)
            .filter(
                AgentMessageModel.conversation_id == conversation_id,
                AgentMessageModel.role == "user",
                AgentMessageModel.content == user_text,
            )
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
            .offset(occurrence)
            .first()
        )
        if edited is None:
            return False, None
        session.query(AgentMessageModel).filter(
            AgentMessageModel.conversation_id == conversation_id,
            _from_message_on(edited),
        ).delete(synchronize_session=False)
        return True, (edited.router_metadata or {}).get("compaction")


@dataclasses.dataclass
class _ReplyPart:
    """A part of a turn's reply. A message that the user sends during the turn closes one, as in the open chat.

    Attributes:
        steer_id: The stored message that closed the part, or ``None`` for the last part.
        content: The text.
        metadata: What the part shows besides its text, calls and reasoning.
        calls: How many calls the turn had when the part closed.
        thoughts: How many reasoning rows the turn had then.
        tool_calls: The part's calls, once the turn is stored.
        message_id: The part's row, once it is stored.
    """

    steer_id: int | None
    content: str
    metadata: dict[str, Any]
    calls: int
    thoughts: int
    tool_calls: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    message_id: int | None = None


def _persist_assistant_turn(
    job_store,
    conversation_id: str,
    content: str,
    tool_calls: list[dict[str, Any]],
    model: str | None,
    *,
    wizard_state_before: dict[str, Any] | None = None,
    wizard_state_after: dict[str, Any] | None = None,
    allowed_tools: list[str] | None = None,
    tool_schema_hashes: dict[str, str] | None = None,
    router_metadata: dict[str, Any] | None = None,
    saved_times: dict[str, str | None] | None = None,
    user_message_id: int | None = None,
    earlier: Sequence[_ReplyPart] = (),
    steer_id: int | None = None,
    payer: str | None = None,
) -> int | None:
    """Insert the assistant's completed turn (with tool-call payloads).

    Called once, from the SSE wrapper, when the upstream ``done`` event fires.
    ``tool_calls`` carries the fully-resolved tool history accumulated from
    the ``tool_start`` / ``tool_end`` SSE events so the frontend can rehydrate
    the panel from this row alone.

    The user can send again before this write, for example when another API
    task holds the turn that a stop ends. The reply then takes its place before
    the new message, and a reply whose own message is gone is not stored.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: Owning conversation id.
        content: Final assistant message text.
        tool_calls: Accumulated tool-call records (matching ``AgentToolCall``).
        model: Model identifier reported by the agent runtime, when known.
        wizard_state_before: Wizard snapshot at turn start (training metadata).
        wizard_state_after: Wizard snapshot at turn end (training metadata).
        allowed_tools: Tool names exposed to the agent this turn.
        tool_schema_hashes: ``{tool_name: sha256(schema_json)}`` snapshot.
        router_metadata: OpenRouter upstream id + served-by host + latency.
            ``None`` until the runtime captures it (see spec §4).
        saved_times: Receives the write's ``_saved_times`` once the reply is stored.
        user_message_id: The user message that the turn answers, when it is stored.
        earlier: The parts before this one. Each is stored before the message that closed it and gets its row id.
            When that message is gone, the user ran the chat again from there, so nothing after the part is stored.
        steer_id: The message that closed this part, when nothing came after it.
        payer: Whose account and wallet paid for the turn. The stats keep them only while this user owns the chat.

    Returns:
        The new message's id, or ``None`` when the chat, the answered message or an earlier part's message was
        deleted and the message is not stored.
    """
    with Session(job_store.engine) as session:
        # Locked, so a delete that runs now either finds this message or is seen here.
        row = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        if row is None:
            return None
        if router_metadata and "stats" in router_metadata and not _owns(row, payer):
            # An editor paid, or a transfer came before this save.
            router_metadata = {**router_metadata, "stats": _public_stats(router_metadata["stats"])}
        before = row.updated_at
        # Read under the lock, so a later write always has a later time.
        now = datetime.now(UTC)
        asked: Sequence[AgentMessageModel] = []
        if user_message_id is not None:
            # A new message takes the same lock, so its row is here or comes later than this reply.
            asked = session.scalars(
                select(AgentMessageModel)
                .where(
                    AgentMessageModel.conversation_id == conversation_id,
                    AgentMessageModel.role == "user",
                    AgentMessageModel.id >= user_message_id,
                )
                .order_by(AgentMessageModel.id)
            ).all()
            if not asked or asked[0].id != user_message_id:
                return None
        steers: dict[int | None, AgentMessageModel] = {row.id: row for row in asked if is_steer(row)}
        newer = [row for row in asked[1:] if not is_steer(row)]

        def _place(opened: int, closed: int | None, metadata: dict[str, Any] | None) -> dict[str, Any]:
            """Place a part of the reply before the message that closed it, or else before the next turn.

            Args:
                opened: The message that the part comes after.
                closed: The message that closed the part, if any.
                metadata: The part's metadata.

            Returns:
                The time and the metadata of the part's row.
            """
            before = steers.get(closed) or next((row for row in newer if row.id > opened), None)
            if newer and (before is None or before.id > newer[0].id):
                # Another user can have sent the message that now stands before this row. Also an unknown
                # author is stored, so that the row never counts as the other user's.
                metadata = {**(metadata or {}), AUTHOR_KEY: (asked[0].router_metadata or {}).get(AUTHOR_KEY)}
            at = before.created_at - timedelta(microseconds=1) if before is not None else now
            return {"created_at": at, "router_metadata": metadata or None}

        added: list[AgentMessageModel] = []
        opened = user_message_id or 0
        for part in earlier:
            added.append(
                AgentMessageModel(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=part.content,
                    tool_calls=fold_calls(session, conversation_id, part.tool_calls) or None,
                    **_place(opened, part.steer_id, part.metadata),
                )
            )
            if part.steer_id not in steers:
                break
            opened = cast(int, part.steer_id)
        cut = any(part.steer_id not in steers for part in earlier)
        message = AgentMessageModel(
            conversation_id=conversation_id,
            role="assistant",
            content=content,
            tool_calls=fold_calls(session, conversation_id, tool_calls) or None,
            model=model,
            wizard_state_before=wizard_state_before,
            wizard_state_after=wizard_state_after,
            allowed_tools=allowed_tools,
            tool_schema_hashes=tool_schema_hashes,
            **_place(opened, steer_id, router_metadata),
        )
        session.add_all(added if cut else [*added, message])
        row.updated_at = cast(Any, now)
        # The commit expires the rows, so an id read after it loads the whole reply back.
        session.flush()
        stored_ids = [stored.id for stored in added]
        message_id = None if cut else message.id
        session.commit()
        # Only now: a part must not name a row that a failed commit did not store.
        for part, stored_id in zip(earlier, stored_ids, strict=False):
            part.message_id = stored_id
    if saved_times is not None:
        saved_times.update(_saved_times(before, now))
    # Refresh the haystack embedding so the next search hit reflects the
    # turn we just persisted. Runs on a daemon thread and is best-effort —
    # the startup backfill heals any failures on the next deploy.
    queue_conversation_embed(conversation_id, engine=job_store.engine)
    return message_id


def _save_late_metadata(job_store, message_id: int, updates: dict[str, Any], *, payer: str | None = None) -> None:
    """Replace keys of a saved message's metadata that arrive after the message is stored.

    Labels and stats arrive after a turn's ``done``; a CLI turn's ``cli_session`` index
    goes on its user message while the turn runs.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        message_id: The message the metadata belongs to.
        updates: The keys to replace, e.g. ``thinking`` or ``cli_session``. ``stats`` updates the stored
            stats.
        payer: Whose account and wallet paid for the turn. The stats keep them only while this user owns the chat.
    """
    with Session(job_store.engine) as session:
        chat = None
        if "stats" in updates:
            # The chat is idle since ``done``, so a transfer can run now. It locks the chat before its messages.
            chat = session.scalar(
                select(AgentConversationModel)
                .join(AgentMessageModel, AgentMessageModel.conversation_id == AgentConversationModel.id)
                .where(AgentMessageModel.id == message_id)
                .with_for_update(key_share=True, of=AgentConversationModel)
            )
            if chat is None:
                return
        # Another save can replace the same value, so this one reads it again under a lock.
        message = session.get(AgentMessageModel, message_id, with_for_update=True, populate_existing=True)
        if message is None:
            return
        stored = message.router_metadata or {}
        if chat is not None:
            stats = {**(stored.get("stats") or {}), **updates["stats"]}
            # After a transfer there and back, the values that the first one removed stay away.
            keep = _owns(chat, payer) and not stats.get("private")
            updates = {**updates, "stats": stats if keep else _public_stats(stats)}
        message.router_metadata = {**stored, **make_storable(updates)}
        session.commit()


def _require_own_chat(job_store, conversation_id: str, username: str) -> None:
    """Refuse a request about a chat that is not the caller's.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.
        username: The caller.

    Raises:
        HTTPException: 404 for an unknown chat, 403 for another user's chat.
    """
    with Session(job_store.engine) as session:
        owner = session.scalar(
            select(AgentConversationModel.username).where(AgentConversationModel.id == conversation_id)
        )
    if owner is None:
        raise HTTPException(status_code=404, detail="No such chat.")
    if owner != username:
        raise HTTPException(status_code=403, detail="This chat belongs to another user.")


def _follows_wake_turn(job_store, conversation_id: str, user_message_id: int) -> bool:
    """Tell whether the turn before a user message is a wake turn, which the sending client may not show yet.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.
        user_message_id: The message's row.

    Returns:
        Whether the user row before it holds the wake mark.
    """
    with Session(job_store.engine) as session:
        before = session.scalar(
            select(AgentMessageModel.content)
            .where(
                AgentMessageModel.conversation_id == conversation_id,
                AgentMessageModel.role == "user",
                AgentMessageModel.id < user_message_id,
            )
            .order_by(AgentMessageModel.id.desc())
            .limit(1)
        )
    return before == _WAKE_MARK


def _end_turn_mark(job_store, user_message_id: int, *, unstarted: bool = False) -> None:
    """Take the mark of a running turn from its user row; never raise.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        user_message_id: The row.
        unstarted: Whether the turn never ran, so the same send may start it.
    """
    try:
        with Session(job_store.engine) as session:
            message = session.get(AgentMessageModel, user_message_id, with_for_update=True)
            if message is None:
                return
            _drop_turn_mark(message)
            if unstarted and message.client_turn_id is not None:
                message.router_metadata = {**(message.router_metadata or {}), _UNSTARTED_KEY: True}
            session.commit()
    except Exception:
        logger.exception("Failed to store that the turn ended")


def _delete_message(job_store, message_id: int) -> None:
    """Delete one stored message.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        message_id: The message.
    """
    with Session(job_store.engine) as session:
        session.execute(delete(AgentMessageModel).where(AgentMessageModel.id == message_id))
        session.commit()


def _drop_unmade_turn(job_store, conversation_id: str, message_id: int, *, new_chat: bool) -> None:
    """Take back the user message of a turn that got no worktree; never raise.

    The client puts the message back into the composer.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.
        message_id: The turn's user message.
        new_chat: Whether this same request created the chat. Only then an empty chat goes too.
    """
    try:
        with Session(job_store.engine) as session:
            session.execute(delete(AgentMessageModel).where(AgentMessageModel.id == message_id))
            if new_chat:
                left = session.scalar(
                    select(AgentMessageModel.id).where(AgentMessageModel.conversation_id == conversation_id).limit(1)
                )
                if left is None:
                    record = chat_worktrees.get(session, conversation_id)
                    if record is not None:
                        session.delete(record)
                    session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == conversation_id))
            session.commit()
    except Exception:
        logger.exception("Failed to take back a turn that got no worktree")


def _delete_unanswered_wake(job_store, conversation_id: str) -> None:
    """Delete a chat's last message when it is the hidden row of a wake turn, which then has no reply.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat. The caller holds its turn order, so no wake turn of it runs.
    """
    with Session(job_store.engine) as session:
        last = session.scalar(
            select(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == conversation_id)
            .order_by(AgentMessageModel.id.desc())
            .limit(1)
        )
        if last is not None and last.role == "user" and last.content == _WAKE_MARK:
            session.delete(last)
            session.commit()


def _labelled(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give every row without a label one cut from its reasoning.

    A stream dropped before its last labels arrived would otherwise save
    rows that reopen without one.

    Args:
        rows: The turn's thinking rows.

    Returns:
        The rows, each with a ``summary`` when its reasoning has any text.
    """
    out = []
    for row in rows:
        if not row.get("summary"):
            label = fallback_summary(str(row.get("reasoning") or ""))
            if label:
                row = {**row, "summary": label}
        out.append(row)
    return out


def _write_activity(
    job_store,
    conversation_id: str,
    activity: str | None,
    at: datetime,
    own: list[datetime],
    overlaps: bool,
    ending: bool,
) -> bool:
    """Store a turn's activity state and heartbeat.

    Several turns of one chat can run at the same time, and the row holds
    one state. So a running turn always writes its state. An ending turn
    leaves another turn's live mark in place. When the turn overlapped
    another turn, its end state gets a future ``activity_at``
    (:func:`turn_may_run`): the other turn may still run and write its next
    beat in that time.

    The app shows a question only while the asking reply is the chat's last
    message (frontend ``askedChoices``). So an end state is a question
    exactly when the chat's newest stored message asks one, whichever turn
    ends. Such a question also replaces another turn's mark: the turn
    cannot tell a live mark from the last beat of a turn that ended. A
    later beat of the other turn replaces the question.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The turn's conversation.
        activity: The new state of a running turn. An end state comes from
            the chat's newest message.
        at: The heartbeat time to store.
        own: Every heartbeat this turn tried to write, the oldest first. A
            write can commit and still raise, so the turn cannot know which
            of them landed.
        overlaps: Whether the turn already knows of another turn of the chat.
        ending: Whether this is the turn's end state.

    Returns:
        Whether the turn knows of another turn of the chat after this write:
        ``overlaps``, or a heartbeat on the row that this turn did not write.
    """
    with Session(job_store.engine) as session:
        row = session.scalars(
            select(AgentConversationModel)
            .where(AgentConversationModel.id == conversation_id)
            .with_for_update(key_share=True)
        ).first()
        if row is None:
            if not ending:
                # Another server process can delete the chat, and only this one can stop the turn.
                stop_deleted_chat(conversation_id)
            return overlaps
        stored = row.activity_at.replace(tzinfo=row.activity_at.tzinfo or UTC) if row.activity_at else None
        foreign = stored is not None and stored not in own
        overlaps = overlaps or foreign
        asks = ending and _newest_message_asks(session, conversation_id)
        if ending:
            activity = ACTIVITY_QUESTION if asks else None
        mark = at + timedelta(seconds=ACTIVITY_STALE_SECONDS) if ending and overlaps else at
        chat_turns.mark(row, own[0], mark)
        if ending and foreign and not asks and row.activity != ACTIVITY_QUESTION and row_activity(row) != "idle":
            return overlaps
        row.activity = activity
        row.activity_at = mark
        session.commit()
    return overlaps


def _chat_exists(job_store, conversation_id: str) -> bool:
    """Tell whether a chat is still stored.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.

    Returns:
        Whether its row exists.
    """
    with Session(job_store.engine) as session:
        return session.get(AgentConversationModel, conversation_id) is not None


def _stop_if_deleted(job_store, conversation_id: str) -> bool:
    """Stop a chat's work when another server process deleted the chat.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat, which existed when the work began.

    Returns:
        Whether the chat is gone.
    """
    if _chat_exists(job_store, conversation_id):
        return False
    stop_deleted_chat(conversation_id)
    return True


async def _while_chat_exists(
    source: AsyncIterator[dict[str, Any]], job_store, conversation_id: str
) -> AsyncIterator[dict[str, Any]]:
    """Pass ``source`` through, and stop it at the next heartbeat after another server process deletes the chat.

    A turn's activity heartbeat does this for a turn. This is for paid work
    that writes no activity.

    Args:
        source: The work's events.
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The chat.

    Yields:
        The source events.
    """

    async def watch() -> None:
        """Look for the chat now and at every heartbeat."""
        while True:
            try:
                if await asyncio.to_thread(_stop_if_deleted, job_store, conversation_id):
                    return
            except Exception:
                logger.exception("Failed to look for the chat")
            await asyncio.sleep(ACTIVITY_BEAT_SECONDS)

    watch_task = asyncio.create_task(watch())
    try:
        async for event in source:
            yield event
    finally:
        watch_task.cancel()


class _TurnEnds:
    """The ends of background work that a turn's kept CLI reports outside the turn's stream.

    An end is stored on the call that started the work, and that call can be in the reply of the turn that
    still runs. So the ends wait here until the turn has stored its reply, or never will. A notice about a
    reply that was lost with the CLI waits with them, and goes to the chat's last reply: its call id is ``None``.
    """

    def __init__(self, engine: Engine, conversation_id: str, turn_end: TurnEnd | None = None) -> None:
        """Hold the ends of one turn.

        Args:
            engine: The chat database.
            conversation_id: The stored chat.
            turn_end: Why the turn ended. An app close also ends the turn's CLI, so its work is lost with the app.
        """
        self._turn_end = turn_end or TurnEnd()
        self._engine = engine
        self._conversation_id = conversation_id
        # ``None`` once the reply is saved or never will be. Only the event loop changes it, so no end falls between.
        self._held: list[tuple[str | None, dict[str, Any]]] | None = []

    def record(self, ends: list[BackgroundEnded | Notice]) -> None:
        """Take ends from the CLI: hold them while the turn runs, and save them after it.

        Args:
            ends: The ended work, and the notice about a lost reply.
        """
        now = int(time.time() * 1000)
        rows: list[tuple[str | None, dict[str, Any]]] = []
        # After the turn, its cause does not explain how a kept CLI ends.
        cause = self._turn_end.cause if self._held is not None else None
        state, reason = background_end(cause) if cause else (None, None)
        for ended in ends:
            if isinstance(ended, Notice):
                rows.append((None, {**notice_data(ended), "at": now}))
                continue
            if state == "lost" and ended.reason in (LOST_CLI_CLOSED, LOST_TURN_ENDED):
                ended = dataclasses.replace(ended, reason=reason)
            data = background_end_data(ended)
            call_id, outcome = data.pop("id"), data.pop("outcome")
            rows.append((call_id, {"backgroundEnd": outcome, "backgroundEndedAt": now, **data}))
        note_cli_ends(self._conversation_id, [end for end in ends if isinstance(end, BackgroundEnded)])
        if self._held is not None:
            self._held.extend(rows)
        else:
            self._save_soon(rows)
            if any(isinstance(end, BackgroundEnded) and end.outcome == "lost" for end in ends):
                # The CLI is gone, so it starts no turn with the results.
                tell_held_answer(self._conversation_id)
            else:
                task = asyncio.get_running_loop().create_task(self._tell_without_results())
                _WAKE_TASKS.add(task)
                task.add_done_callback(_WAKE_TASKS.discard)
                task.add_done_callback(log_failure)

    async def _tell_without_results(self) -> None:
        """Tell a held answer when the CLI begins no turn about the ended work, as after a stop by the person."""
        if not await begins_own_turn(_cli_session_id(self._conversation_id)):
            await tell_held_answer_without_work(self._conversation_id)

    def held(self) -> list[dict[str, Any]]:
        """Read the held ends, for a turn that fails: its reply is stored only after its stream.

        Returns:
            Their stream events.
        """
        return self._events(self._held or [])

    async def take(self) -> list[dict[str, Any]]:
        """Save the held ends, once the turn's reply is stored.

        Returns:
            The stream events of the saved ends, for the client that still reads the turn.
        """
        rows, self._held = self._held or [], None
        return self._events(await _finish_in_thread(self._save, rows)) if rows else []

    def release(self) -> None:
        """Save what is still held when the turn's stream ends; an end whose reply is not stored is dropped."""
        rows, self._held = self._held, None
        if rows:
            self._save_soon(rows)

    @staticmethod
    def _events(rows: list[tuple[str | None, dict[str, Any]]]) -> list[dict[str, Any]]:
        """Word ends as the stream's events.

        Args:
            rows: The call ids and their ends.

        Returns:
            The events.
        """
        return [
            {"event": "provider_notice", "data": end}
            if call_id is None
            else {"event": "background_end", "data": {"id": call_id, **end}}
            for call_id, end in rows
        ]

    def _save(self, rows: list[tuple[str | None, dict[str, Any]]]) -> list[tuple[str | None, dict[str, Any]]]:
        """Store each end on the call that started the work, and a notice on the last reply; never raise.

        Args:
            rows: The call ids and their ends.

        Returns:
            The ends whose call is in a stored reply.
        """
        saved = []
        for call_id, end in rows:
            try:
                if (
                    add_reply_notice(self._engine, self._conversation_id, end)
                    if call_id is None
                    else end_background_call(self._engine, self._conversation_id, call_id, end)
                ):
                    saved.append((call_id, end))
            except Exception:
                logger.exception("The end of the background work was not saved")
        return saved

    def _save_soon(self, rows: list[tuple[str | None, dict[str, Any]]]) -> None:
        """Save off the event loop, with nobody that waits.

        Args:
            rows: The call ids and their ends.
        """
        task = asyncio.get_running_loop().create_task(asyncio.to_thread(self._save, rows))
        _END_SAVES.add(task)
        task.add_done_callback(_END_SAVES.discard)


async def finish_end_saves(seconds: float) -> None:
    """Wait for the saves of background ends when the app quits, because the process can end right after its lifespan.

    Args:
        seconds: The longest wait.
    """
    # A kept CLI tells its chat in the loop's next step, and that starts the save.
    await asyncio.sleep(0)
    if _END_SAVES:
        await asyncio.wait(_END_SAVES, timeout=seconds)


async def _wrap_with_persistence(
    source: AsyncIterator[dict[str, Any]],
    *,
    job_store,
    conversation_id: str | None,
    title: str | None,
    wizard_state_before: dict[str, Any] | None = None,
    user_message_id: int | None = None,
    steer_ids: dict[str, int] | None = None,
    claimed_beat: datetime | None = None,
    claim_overlaps: bool = False,
    on_start: Callable[[], None] | None = None,
    proposes_plan: bool = False,
    stopped_context: Callable[[], Awaitable[dict[str, Any] | None]] | None = None,
    cli_model: str | None = None,
    wake: bool = False,
    on_saved: Callable[[], None] | None = None,
    background_ends: _TurnEnds | None = None,
    saved_times: dict[str, str | None] | None = None,
    late_subagents: LateSubagents | None = None,
    turn_end: TurnEnd | None = None,
    on_end: Callable[[TurnCause | None, bool], None] | None = None,
    turn_id: str | None = None,
    turn_notices: TurnNotices | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Mirror upstream SSE events, accumulate state, persist on ``done``.

    Prepended with one ``conversation_meta`` event when persistence is on so
    the client can stash the canonical id (especially for newly-created
    threads). Accumulates the assistant text and every settled tool-call so a
    single ``agent_messages`` row captures the whole turn.

    Also captures the four training-metadata fields the optimize CLI needs
    (training_ground_SPEC.md §4): ``wizard_state_before`` from the caller,
    ``allowed_tools`` and ``tool_schema_hashes`` from the runtime's
    ``turn_metadata`` event, and ``wizard_state_after`` by merging each
    tool's ``result.wizard_state`` patch onto the running snapshot. Forwards
    only the tool names of ``turn_metadata``, as ``tool_names``; the CLI's own
    ``tool_names`` are stored as ``router_metadata["cli_tools"]``. The private ``context_state`` event is
    dropped the same way and stored as ``router_metadata["context"]``.

    Args:
        source: Upstream async event stream from ``run_generalist_agent``.
        job_store: Job-store, or ``None`` when persistence is disabled.
        conversation_id: Persisted conversation id, or ``None`` to passthrough.
        title: Current conversation title (emitted in ``conversation_meta``).
        wizard_state_before: Wizard snapshot the caller handed to the agent
            this turn — persisted verbatim alongside the row.
        user_message_id: The saved row of the turn's user message. The client
            sends it back with that message, so a compaction finds its row.
        steer_ids: The saved row of each steered text, by text; each
            ``steer_applied`` event takes its id from here.
        claimed_beat: The ``working`` heartbeat that :func:`_turn_owner`
            wrote for this turn, or ``None`` when it wrote none.
        claim_overlaps: Whether another turn of the chat may have run at the
            claim (:attr:`TurnClaim.overlaps`).
        on_start: Called when the stream starts. From then on, this
            generator's ``finally`` settles the turn's activity.
        proposes_plan: Whether the turn ran in plan mode, so its plan is a
            proposal that the user can run after a reload too.
        stopped_context: Stops the turn and returns its last context state,
            for a reply that the stream's close salvages; or ``None``.
        cli_model: A host CLI turn's model pick, stored with the window the
            CLI reports; ``None`` for other turns.
        wake: Whether the turn streams what a kept CLI began by itself. Such a
            turn with no output stores no reply, because the user asked nothing.
        on_saved: Called at the end when the turn's complete reply is in the
            chat, also when a cut kept its ``done`` event from going out.
        background_ends: The ends that wait for this turn's reply, or ``None``.
        saved_times: The ``_saved_times`` of the user turn's write, or ``None``.
        late_subagents: Stores the ends of the subagents that work on after the reply.
        turn_end: Why the turn ended. A cut-off turn stores its open calls by it.
        on_end: Gets the cause of the turn's end, ``None`` for a complete turn, and whether it waited for the user.
        turn_id: The id with which a client can follow the turn again, or ``None`` when none can.
        turn_notices: Tells the person that the chat waits or is done, or ``None`` when the turn tells nobody.

    Yields:
        The same ``{event, data}`` mappings the SSE serializer expects, with
        the leading ``conversation_meta`` envelope when persistence is active.
    """
    # No await comes between this call and the ``try`` below, so a turn whose
    # stream starts always settles its activity there.
    if on_start is not None:
        on_start()
    turn_end = turn_end or TurnEnd()
    assistant_buf: list[str] = []
    tool_calls: dict[str, dict[str, Any]] = {}
    tool_order: list[str] = []
    # Tool calls started so far under each subagent, which places its stored text among them.
    child_tools: dict[str, int] = {}
    model_used: str | None = None
    served_model_used: str | None = None
    turn_stats: dict[str, Any] | None = None
    plan: str | None = None
    context_state: dict[str, Any] | None = None
    thinking = ThinkingTrail()
    # T3 stores each notice as a turn item, so a reload keeps its place among the calls.
    notices: list[dict[str, Any]] = []
    # The CLI's progress text and its last to-do list, which the panel shows apart from the reply.
    commentary = ""
    # The same text cut at the tool calls, so a reload heads each step group with its own part.
    narration: list[dict[str, Any]] = []
    todos: dict[str, Any] | None = None
    # The parts that a message of the user closed. The values above belong to the part after them.
    parts: list[_ReplyPart] = []
    allowed_tools: list[str] | None = None
    cli_tools: list[str] = []
    tool_schema_hashes: dict[str, str] | None = None
    wizard_state_after: dict[str, Any] = dict(wizard_state_before) if wizard_state_before else {}
    persisted = False
    finished: str | None = None
    saved_message_id: int | None = None
    reply_times: dict[str, str | None] = {}
    late_labels = False
    late_stats: dict[str, Any] | None = None
    late_notices = False
    # Every write of this turn rewrites the row (see ``_write_activity``), so
    # the chat stays busy while any of its turns runs. Activity writes run in
    # threads that a cancel does not stop: this lock orders them, each write
    # stores the latest state, and a beat that starts after the end write
    # writes nothing.
    tracking = bool(conversation_id and job_store is not None)
    activity_state: str | None = ACTIVITY_WORKING
    own_beats: list[datetime] = [claimed_beat or datetime.now(UTC)]
    if tracking and conversation_id is not None:
        chat_turns.begin(conversation_id, own_beats[0])
    overlaps = claim_overlaps
    activity_lock = threading.Lock()
    activity_closed = False
    beat_task: asyncio.Task[None] | None = None
    # The agent's edit lease on the chat's setup (SKY-1148). Lease writes run in
    # threads that a cancel does not stop, so this lock orders them, and a renew
    # that starts after the release writes nothing.
    lease_lock = threading.Lock()
    lease_started = False
    lease_closed = False

    def _hold_lease_sync() -> None:
        """Take or renew the agent's setup lease unless the turn released it."""
        with lease_lock:
            if lease_closed or conversation_id is None:
                return
            hold_agent_setup_lock(job_store.engine, conversation_id, AGENT_SETUP_LEASE_SECONDS)

    def _release_lease_sync() -> None:
        """Release the agent's setup lease once; later renews write nothing.

        It runs also when the first hold failed: it frees only an agent lease,
        so it never moves a page's lease.
        """
        nonlocal lease_closed
        with lease_lock:
            lease_closed = True
            if conversation_id is not None:
                release_agent_setup_lock(job_store.engine, conversation_id)

    async def _hold_lease() -> None:
        """Take or renew the agent's setup lease; never raise."""
        try:
            await asyncio.to_thread(_hold_lease_sync)
        except Exception:
            logger.exception("Failed to hold the agent's setup lease")

    def _store_activity_sync(ending: bool) -> None:
        """Store the turn's current state, or its end state once; later writes store nothing.

        Args:
            ending: Whether this is the turn's end write. The chat's newest
                message then decides the stored state.
        """
        nonlocal overlaps, activity_closed
        with activity_lock:
            if activity_closed or conversation_id is None:
                return
            activity_closed = ending
            at = datetime.now(UTC)
            own_beats.append(at)
            try:
                overlaps = _write_activity(job_store, conversation_id, activity_state, at, own_beats, overlaps, ending)
            except Exception:
                # The write can commit and still raise. Then the row holds
                # this turn's beat, and the other turn's heartbeat that the
                # write saw is lost. So the turn ends as an overlapped turn.
                overlaps = True
                raise
            finally:
                if ending:
                    chat_turns.end(conversation_id, own_beats[0])

    async def _mark(state: str | None) -> None:
        """Store ``state`` as the chat's activity; never raise.

        Args:
            state: The new state, or ``None`` for idle.
        """
        nonlocal activity_state
        activity_state = state
        if not tracking:
            return
        try:
            await asyncio.to_thread(_store_activity_sync, False)
        except Exception:
            logger.exception("Failed to store the chat's activity")

    async def _beat() -> None:
        """Rewrite the activity heartbeat while the turn runs."""
        while True:
            await asyncio.sleep(ACTIVITY_BEAT_SECONDS)
            await _mark(activity_state)
            if lease_started:
                await _hold_lease()

    def _settle_sync(release: bool, end_activity: bool) -> None:
        """Free the agent's setup lease and store the turn's end activity; never raise.

        Args:
            release: Whether the turn took the lease.
            end_activity: Whether the turn tracks the chat's activity.
        """
        if release:
            try:
                _release_lease_sync()
            except Exception:
                logger.exception("Failed to release the agent's setup lease")
        if end_activity:
            if user_message_id is not None:
                _end_turn_mark(job_store, user_message_id)
            if on_end is not None:
                # An app that closes also marks a turn whose reply is complete.
                on_end(None if finished is not None else turn_end.cause, activity_state == ACTIVITY_APPROVAL)
            try:
                _store_activity_sync(True)
            except Exception:
                logger.exception("Failed to store the chat's end activity")

    async def _settle() -> None:
        """Stop the heartbeat, free the setup lease and store the turn's end state; runs also when cancelled."""
        nonlocal tracking
        if beat_task is not None:
            beat_task.cancel()
        # A cancel can land while the first hold still runs in its thread, so
        # the release keys on the start: it waits for that hold, then frees it.
        release = lease_started and not lease_closed
        end_activity = tracking
        tracking = False
        if not (release or end_activity):
            return
        # One awaited call: a disconnect cancels the stream's anyio scope again
        # at every await, so a second await here would never run.
        await _finish_in_thread(_settle_sync, release, end_activity)

    async def _save_on_user_row(updates: dict[str, Any]) -> None:
        """Store metadata on the turn's user row while the turn runs; never raise for a failed write.

        Args:
            updates: The keys to replace.
        """
        if user_message_id is None or job_store is None:
            return
        try:
            await _finish_in_thread(_save_late_metadata, job_store, user_message_id, updates)
        except Exception:
            logger.exception("Failed to save the turn's %s on its message", ", ".join(updates))

    async def _save_helpers() -> None:
        """Keep the turn's subagents on its user row, so they survive a crash before the reply is stored."""
        if not persisted:
            helpers = [tool_calls[tid] for tid in tool_order if tool_calls[tid]["tool"] == SUBAGENT_TOOL]
            await _save_on_user_row({"helpers": copy.deepcopy(helpers)})

    def _end_cause() -> TurnCause:
        """Return why the cut-off turn ended; it can read the database.

        Returns:
            The recorded cause. A turn with no cause was only cut off: nothing proves that the app closed.
        """
        if (
            turn_end.cause not in ("stopped", "failed")
            and turn_end.steer_key
            and not settings.local_mode
            # The user's Stop came to another API task. The client closes its connection only after that
            # task answers, so the stop came before the disconnect that this task saw.
            and get_pi_subagent_stops().take_stored_stop(turn_end.steer_key, turn_end.owner)
        ):
            return "stopped"
        turn_end.record("connection_lost")
        return turn_end.cause or "connection_lost"

    def _close_part(steer_id: int | None, content: str) -> _ReplyPart:
        """Return the part of the reply that is open now.

        Args:
            steer_id: The stored message that closes it, or ``None`` at the turn's end.
            content: Its text.

        Returns:
            The part.
        """
        shown = {
            "plan": plan,
            "proposed_plan": proposes_plan and plan is not None,
            "commentary": commentary,
            "narration": narration,
            "todos": todos,
            "notices": notices,
        }
        return _ReplyPart(steer_id, content, shown, len(tool_order), len(thinking.rows()))

    def _is_empty(part: _ReplyPart) -> bool:
        """Tell whether the open part shows no work, so the open chat has no bubble for it.

        Args:
            part: The part, which is not in ``parts``.

        Returns:
            Whether it has no text, call, reasoning, plan or commentary.
        """
        calls, thoughts = (parts[-1].calls, parts[-1].thoughts) if parts else (0, 0)
        worked = part.calls > calls or part.thoughts > thoughts
        return not (part.content.strip() or worked or part.metadata["plan"] or part.metadata["commentary"])

    def _thinking_of(index: int) -> list[dict[str, Any]]:
        """Return the reasoning rows of one part of the stored reply, placed among the part's own calls.

        Args:
            index: The part's place in ``parts``.

        Returns:
            The rows.
        """
        calls, first = (parts[index - 1].calls, parts[index - 1].thoughts) if index else (0, 0)
        before = sum(not tool_calls[tid]["payload"].get("parentId") for tid in tool_order[:calls])
        rows = thinking.rows()[first : parts[index].thoughts if index < len(parts) - 1 else None]
        return _labelled([{**row, "toolsBefore": row["toolsBefore"] - before} for row in rows])

    async def _do_persist(content: str, cut_off: bool = False) -> None:
        """Write the accumulated turn exactly once; never raise.

        The synchronous psycopg2 write is offloaded to a worker thread so it
        does not block the event loop while the SSE stream is still draining.

        Args:
            content: Final assistant message text for the row.
            cut_off: Whether the turn ended without ``done``, so its open calls get their end here.
        """
        nonlocal persisted, notices
        if persisted or not (conversation_id and job_store is not None):
            return
        if wake and not content.strip() and not tool_calls and not parts:
            return
        # Set first: a cancel that lands during the write must not let the
        # salvage in ``finally`` write the turn a second time.
        persisted = True
        if parts:
            # ``done`` repeats the text of the earlier parts.
            said = "".join(part.content for part in parts)
            rest = content[len(said) :].lstrip() if content.startswith(said) and not cut_off else content
            content = "".join(assistant_buf) or rest
        reply = _close_part(None, content)
        if parts and todos is None and _is_empty(reply):
            # Nothing came after the last message, so the part before it ends the reply.
            reply = parts.pop()
            reply.metadata["notices"].extend(notices)
            notices = reply.metadata["notices"]
        parts.append(reply)
        listed = next((part.metadata for part in reversed(parts) if part.metadata["todos"] is not None), None)
        if listed is not None:
            listed["todos"] = _ended_todos(listed["todos"], cut_off)
        stopped = _mark_stopped(tool_calls)
        known: set[str] = set()
        open_ids = late_subagents.open_ids() if late_subagents is not None else ()
        if cut_off:
            held = background_ends.held() if background_ends is not None else []
            known = {end["data"]["id"] for end in held} | open_background_calls()
        ordered_tools = [tool_calls[tid] for tid in tool_order if tid in tool_calls]
        # The part of each call. A subagent's calls stay with the subagent, also after a message of the user.
        homes: dict[str, int] = {}
        for number, tid in enumerate(tool_order):
            own_part = sum(number >= part.calls for part in parts[:-1])
            homes[tid] = homes.get(tool_calls[tid]["payload"].get("parentId"), own_part)

        def _persist() -> None:
            """Store the row, and keep its id also when a cancel ends the wait for the thread."""
            nonlocal saved_message_id
            if cut_off:
                # In this thread, because a cancelled turn cannot wait for a second one.
                cause, ended_at = _end_cause(), int(datetime.now(UTC).timestamp() * 1000)
                if cause == "stopped" and late_subagents is not None:
                    late_subagents.stop()
                late_ids = {*open_ids, *nested_calls(ordered_tools, open_ids)}
                scripts: set[str] = set()
                for call in ordered_tools:
                    payload = call.get("payload") or {}
                    if payload.get("kind") == "code" or payload.get("parentId") in scripts:
                        scripts.add(call["id"])
                    if call["id"] in late_ids:
                        # These subagents outlive the reply, so their own end comes later.
                        continue
                    end = "stopped" if call["id"] in stopped else cause
                    _end_cut_call(call, end, ended_at, known, in_script=call["id"] in scripts)
            try:
                saved_message_id = reply.message_id = _store_reply()
            except Exception:
                helpers = [call for call in ordered_tools if call["tool"] == SUBAGENT_TOOL]
                if helpers and user_message_id is not None:
                    # The chat shows them from the user row when the reply is missing.
                    _save_late_metadata(job_store, user_message_id, {"helpers": helpers})
                raise
            # A command can end before the row that holds its call exists.
            save_command_ends(conversation_id)

        def _store_reply() -> int | None:
            """Store the turn's reply.

            Returns:
                The id of its row.
            """
            calls = rows_while_open(ordered_tools, open_ids)
            for index, part in enumerate(parts):
                part.tool_calls = [call for call in calls if homes[call["id"]] == index]
                started = tool_order[parts[index - 1].calls if index else 0 :]
                for said in part.metadata["narration"]:
                    # The row does not hold the calls of an earlier part's subagent.
                    said["toolsBefore"] = sum(homes[tid] == index for tid in started[: said["toolsBefore"]])
                shown = {**part.metadata, "thinking": _thinking_of(index)}
                if part is not reply:
                    # A new run of a later message deletes the last part, and the next turn needs the measure.
                    shown["context"] = context_state
                part.metadata = {key: value for key, value in shown.items() if value} | beat_now(
                    call_id for call_id in open_ids if homes.get(call_id) == index
                )
            return _persist_assistant_turn(
                job_store,
                conversation_id,
                reply.content,
                reply.tool_calls,
                model_used,
                wizard_state_before=wizard_state_before,
                wizard_state_after=wizard_state_after or None,
                allowed_tools=allowed_tools,
                tool_schema_hashes=tool_schema_hashes,
                router_metadata={
                    key: value
                    for key, value in (
                        ("served_model", served_model_used),
                        ("stats", turn_stats),
                        ("context", context_state),
                        ("cli_tools", cli_tools),
                        # Whose connectors the turn had; the chat can get another owner later.
                        ("tools_user", (cli_tools or allowed_tools) and turn_end.owner),
                    )
                    if value
                }
                | reply.metadata
                or None,
                saved_times=reply_times,
                user_message_id=user_message_id,
                earlier=parts[:-1],
                steer_id=reply.steer_id,
                payer=turn_end.owner,
            )

        try:
            await _finish_in_thread(_persist)
        except Exception:
            logger.exception("Failed to persist assistant turn")
            return
        finally:
            if late_subagents is not None:
                rows = {call["id"]: part.message_id for part in parts for call in part.tool_calls}
                late_subagents.stored(rows, tool_calls)
                if not cut_off:
                    late_subagents.wake_for_missed(saved_message_id, ordered_tools)
        if any(call["tool"] == SUBAGENT_TOOL for call in ordered_tools):
            await _save_on_user_row({"helpers": None})

    try:
        if conversation_id and job_store is not None:
            meta: dict[str, Any] = {"conversation_id": conversation_id, "title": title or "", **(saved_times or {})}
            if user_message_id is not None:
                meta["user_message_id"] = user_message_id
                if settings.local_mode and await asyncio.to_thread(
                    _follows_wake_turn, job_store, conversation_id, user_message_id
                ):
                    meta["after_wake"] = True
            if turn_id is not None:
                meta["turn_id"] = turn_id
            yield {"event": "conversation_meta", "data": meta}
        await _mark(ACTIVITY_WORKING)
        if tracking:
            beat_task = asyncio.create_task(_beat())
        waiting_cards: set[tuple[bool, Any]] = set()
        async for raw_event in source:
            # The browser stream and the stored turn cannot hold a NUL or a lone surrogate.
            event = make_storable(raw_event)
            name = event.get("event")
            data = event.get("data") or {}
            thinking.observe(event)
            # A CLI question waits on the user as an approval does. Several cards can wait at once,
            # so the chat works again only when the last one is answered.
            if name in ("pending_approval", "user_input_request"):
                waiting_cards.add((name == "user_input_request", data.get("request_id") or data.get("id")))
                if turn_notices is not None:
                    turn_notices.waits(
                        QUESTION if name == "user_input_request" else APPROVAL_NEEDED,
                        str(data.get("request_id") or data.get("id")),
                    )
                await _mark(ACTIVITY_APPROVAL)
            elif name in ("approval_resolved", "approval_expired", "user_input_resolved") or (
                # A stopped subagent ends its waiting call with no resolve event, while the turn goes on.
                name == "tool_end" and (False, data.get("id")) in waiting_cards
            ):
                waiting_cards.discard((name == "user_input_resolved", data.get("request_id") or data.get("id")))
                if turn_notices is not None:
                    turn_notices.answered(str(data.get("request_id") or data.get("id")))
                if not waiting_cards:
                    await _mark(ACTIVITY_WORKING)
            parent = data.get("parent_id")
            if name in ("message_patch", "reasoning_patch") and isinstance(parent, str) and parent:
                _add_transcript(
                    tool_calls.get(parent),
                    name,
                    data,
                    child_tools.get(parent, 0),
                )
            if name == "message_patch":
                chunk = data.get("chunk")
                replace = data.get("replace")
                cut = replace if isinstance(replace, int) and replace > 0 else 0
                # A subagent's text is in its card, and commentary is not the reply.
                if isinstance(chunk, str) and not parent:
                    if data.get("phase") == "commentary":
                        commentary = cut_utf16(commentary, cut) + chunk
                        _add_narration(narration, chunk, cut, len(tool_order) - (parts[-1].calls if parts else 0))
                    else:
                        if cut:
                            assistant_buf[:] = [cut_utf16("".join(assistant_buf), cut)]
                        assistant_buf.append(chunk)
            elif name == "message_reset":
                # The text so far prefaced a tool call; salvaging it on a
                # dropped stream would persist narration as the reply.
                assistant_buf.clear()
            elif name == "plan":
                raw_plan = data.get("text")
                if isinstance(raw_plan, str) and raw_plan.strip():
                    plan = raw_plan.strip()
            elif name == "context_state":
                # The next turn reads the measured system and tool tokens from the reply's row (SKY-1334).
                context_state = dict(data) if isinstance(data, dict) else None
                continue
            elif name == "context_usage" and not data.get("live") and context_state is None and cli_model is not None:
                # A host CLI sends no context_state; its next replay is trimmed to the window it reported.
                # Only a CLI turn stores it: a Pi turn closed before its context_state keeps the
                # stopped-turn salvage. ``turn_model`` stops a switch to another CLI from trimming to this window.
                cli_window = data.get("context_window")
                if isinstance(cli_window, int) and not isinstance(cli_window, bool) and cli_window > 0:
                    context_state = {"cli_window": cli_window, "turn_model": cli_model}
            elif name == "turn_metadata":
                raw_allowed = data.get("allowed_tools")
                if isinstance(raw_allowed, list):
                    allowed_tools = [str(t) for t in raw_allowed]
                raw_hashes = data.get("tool_schema_hashes")
                if isinstance(raw_hashes, dict):
                    tool_schema_hashes = {str(k): str(v) for k, v in raw_hashes.items()}
                # The envelope stays internal; the chat reads only the names, to draw them in the agent's text.
                yield {"event": "tool_names", "data": {"names": allowed_tools or []}}
                continue
            elif name == "tool_names":
                cli_tools = sorted({*cli_tools, *(str(tool) for tool in data["names"])})
            elif name == "cli_session":
                # A fork reads the CLI session's turn index from the turn's user row.
                if user_message_id is not None and job_store is not None:
                    try:
                        await _finish_in_thread(
                            _save_late_metadata, job_store, user_message_id, {"cli_session": dict(data)}
                        )
                    except Exception:
                        logger.exception("Failed to save the turn's CLI session index")
                continue
            elif name == SUBAGENT_COLLECTED_EVENT:
                collected = tool_calls.get(str(data.get("id", "")))
                if collected is not None:
                    collected["payload"].pop("uncollected", None)
                    await _save_helpers()
                continue
            elif name == SUBAGENT_BEGAN_EVENT:
                begun = tool_calls.get(str(data.get("id", "")))
                if begun is not None:
                    begun["payload"].pop("not_started", None)
                    await _save_helpers()
                continue
            elif name == SUBAGENT_WAITING_EVENT:
                queued = tool_calls.get(str(data.get("id", "")))
                if queued is not None:
                    _set_waiting(queued, data)
                    await _save_helpers()
            elif name == START_STEPS_EVENT:
                # On the user row, as no reply is stored while the sandbox starts, or after it failed.
                await _save_on_user_row({"start_steps": data.get("steps")})
            elif name == SUBAGENT_NOTICES_EVENT:
                await _save_on_user_row({"helper_notices": list(data.get("ids") or ())})
                continue
            elif name == STEER_APPLIED_EVENT:
                # The router stored the steer before the agent read it. The
                # client sends the id back with the turn, so a later compaction
                # that keeps from this message can store on it.
                steer_id = steer_ids.pop(data.get("text"), None) if steer_ids is not None else None
                if steer_id is not None:
                    event = {**event, "data": {**data, "message_id": steer_id}}
                    part = _close_part(steer_id, "".join(assistant_buf))
                    if user_message_id is not None and not _is_empty(part):
                        parts.append(part)
                        assistant_buf.clear()
                        plan, commentary, narration, todos, notices = None, "", [], None, []
            elif name == "tool_start":
                tid = str(data.get("id", ""))
                # The tool's thread may write before this hold lands; the draft's
                # revision then makes an open page's older save stale.
                if data.get("tool") in SETUP_DRAFT_WRITE_TOOLS and not lease_started and job_store is not None:
                    lease_started = True
                    await _hold_lease()
                if tid:
                    tool_calls[tid] = _open_call(tid, data)
                    tool_order.append(tid)
                    if isinstance(parent, str) and parent:
                        child_tools[parent] = child_tools.get(parent, 0) + 1
                    elif data.get("uncollected"):
                        tool_calls[tid]["payload"]["uncollected"] = True
                        if data.get("not_started"):
                            tool_calls[tid]["payload"]["not_started"] = True
                        await _save_helpers()
            elif name == "tool_end":
                tid = str(data.get("id", ""))
                existing = tool_calls.get(tid)
                if existing is not None:
                    payload = _close_call(existing, data)
                    # A connector or a CLI can name its tool and its result fields as it likes.
                    if data.get("own") is True and data.get("status") == "ok" and data.get("tool") in FORM_RESULT_TOOLS:
                        _merge_wizard_patch(wizard_state_after, payload["result"])
                    if "uncollected" in payload:
                        await _save_helpers()
            elif name == "background_end":
                call_id = str(data.get("id", ""))
                end = {
                    "backgroundEnd": data.get("outcome"),
                    "backgroundEndedAt": int(time.time() * 1000),
                    **{key: value for key, value in data.items() if key.startswith("background")},
                }
                ended = tool_calls.get(call_id)
                if ended is not None:
                    if not left_work_running(ended):
                        continue
                    ended["payload"] = ended_payload(ended.get("payload") or {}, end, child_tools.get(call_id, 0))
                elif conversation_id is None or job_store is None:
                    continue
                else:
                    # The call belongs to an earlier turn's reply.
                    try:
                        if not await asyncio.to_thread(
                            end_background_call, job_store.engine, conversation_id, call_id, end
                        ):
                            continue
                    except Exception:
                        logger.exception("Failed to store the end of the chat's background work")
                event = {**event, "data": {"id": call_id, **end}}
            elif name == "done":
                final_text = data.get("assistant_message")
                finished = final_text if isinstance(final_text, str) and final_text else "".join(assistant_buf)
                raw_model = data.get("model")
                model_used = raw_model if isinstance(raw_model, str) and raw_model else None
                raw_served = data.get("served_model")
                served_model_used = raw_served if isinstance(raw_served, str) and raw_served else None
                raw_stats = data.get("stats")
                turn_stats = _without_account_names(raw_stats) if isinstance(raw_stats, dict) else None
                # A stop that the CLI still confirms decides whether its row is saved as stopped. Only here:
                # the salvage after a cancel cannot wait, as its scope cancels every await.
                await _wait_for_pending_stops(tool_calls)
                await _do_persist(finished)
                await _settle()
                if turn_notices is not None and saved_message_id is not None:
                    calls = parts[-1].tool_calls
                    asked = [call["id"] for call in calls if call["tool"] == ASK_USER_TOOL and call["status"] == "done"]
                    turn_notices.finished(saved_message_id, asked[-1] if ends_on_question("assistant", calls) else None)
                if background_ends is not None:
                    # Before ``done``: the client ignores what comes after it.
                    for end_event in await background_ends.take():
                        yield end_event
                event = {**event, "data": {**data, **reply_times}}
            elif name == "error":
                turn_end.record("failed")
                if wake:
                    # Perhaps no client follows this turn, so a notice tells the user.
                    notices.append(
                        {
                            "level": "warning",
                            "kind": "other",
                            "message": f"{_WAKE_FAILED} {data.get('error') or ''}".strip(),
                            "at": int(datetime.now(UTC).timestamp() * 1000),
                        }
                    )
                if background_ends is not None:
                    for end_event in background_ends.held():
                        yield end_event
            elif name == "thinking_summary" and persisted:
                late_labels = True
            elif name == "turn_stats" and persisted and isinstance(data.get("stats"), dict):
                late_stats = _without_account_names(data["stats"])
            elif name == "todo_update":
                # A list the CLI removed leaves the panel, as an empty one does.
                steps = [] if data.get("status") == "superseded" else data.get("steps", [])
                todos = {"explanation": data.get("explanation", ""), "steps": steps}
            elif name == "provider_notice" or (name == "compaction" and data.get("source") == "cli"):
                # The panel words a CLI compaction from its kind, in the viewer's language.
                notice = data if name == "provider_notice" else {"level": "info", "kind": "compaction", "message": ""}
                notices.append({**notice, "at": int(datetime.now(UTC).timestamp() * 1000)})
                late_notices = late_notices or persisted
            yield event
        if not persisted:
            # Without ``done``, the work itself broke off.
            turn_end.record("failed")
    except Exception:
        turn_end.record("failed")
        raise
    finally:
        if turn_notices is not None:
            turn_notices.end(turn_end.cause == "stopped")
        try:
            for index, part in enumerate(parts if persisted else ()):
                late: dict[str, Any] = {"thinking": _thinking_of(index)} if late_labels else {}
                if late_stats and part is parts[-1]:
                    late["stats"] = late_stats
                if late_notices and part is parts[-1]:
                    late["notices"] = notices
                if late and part.message_id is not None and job_store is not None:
                    try:
                        await asyncio.to_thread(
                            _save_late_metadata, job_store, part.message_id, late, payer=turn_end.owner
                        )
                    except Exception:
                        logger.exception("Failed to save the turn's late labels and stats")
            # The frontend tears down the SSE stream the moment ``submit_job_run_post``
            # succeeds, so ``done`` often never arrives and the wrapped generator is
            # closed (GeneratorExit / CancelledError). Salvage the turn here when it
            # carries real content; an empty greeting turn writes nothing.
            # A subagent counts while it still runs: its work is in the user's folder.
            if not persisted and (
                finished
                or assistant_buf
                or parts
                or (todos and todos["steps"])
                or any(c["status"] in ("done", "error") or c["tool"] == SUBAGENT_TOOL for c in tool_calls.values())
            ):
                try:
                    await _do_persist(finished or "".join(assistant_buf), cut_off=True)
                finally:
                    if context_state is None and stopped_context is not None and saved_message_id is not None:
                        # The reply is saved first: the user can send again at once after a stop, and a reply
                        # saved after the stop's wait would sort after the new message (SKY-1334).
                        saved = [part.message_id for part in parts if part.message_id is not None]
                        task = asyncio.create_task(_store_stopped_context(job_store, saved, stopped_context))
                        _stopped_context_tasks.add(task)
                        task.add_done_callback(_stopped_context_tasks.discard)
            if wake and not persisted and user_message_id is not None and job_store is not None:
                # The hidden row has no reply, so nothing in the chat needs it.
                try:
                    await _finish_in_thread(_delete_message, job_store, user_message_id)
                except Exception:
                    logger.exception("Failed to delete the wake turn's empty row")
                for notice in notices:
                    # The turn has no row for them, so the chat's last reply shows them.
                    if notice.get("level") != "info" and conversation_id is not None:
                        try:
                            await _finish_in_thread(add_reply_notice, job_store.engine, conversation_id, notice)
                        except Exception:
                            logger.exception("Failed to save the wake turn's notice")
        finally:
            if background_ends is not None:
                background_ends.release()
            if late_subagents is not None:
                # Only the first call counts: this one is for a turn that stored no reply.
                late_subagents.stored({}, tool_calls)
            # Last, and also when a cancel stops the steps above: on a cancelled
            # stream it re-raises the cancel once it ends.
            if on_saved is not None and finished is not None and saved_message_id is not None:
                on_saved()
            await _settle()


def _end_cut_call(
    call: dict[str, Any],
    cause: TurnCause,
    ended_at: int,
    known: Collection[str] = (),
    in_script: bool = False,
) -> None:
    """Give a call that was open at the end of its turn the state and reason that the turn's cause means.

    A call the close cut off never ends. Stored as running, a wizard write
    locked the reloaded wizard's fields for good. A subagent and a command
    also say whether the user stopped them or Skynet stopped watching them.
    A script and its other calls did not fail: they end as stopped, as in the
    live panel. So does an image that the user stopped.

    Args:
        call: The stored call; changed in place. One that has its own end keeps it.
        cause: Why the turn ended.
        ended_at: The end time in epoch ms.
        known: The calls whose background work still runs, or has an end that waits for this reply.
        in_script: Whether the call is a script of code mode or ran inside one.
    """
    payload = call.get("payload") or {}
    state, reason = background_end(cause)
    if call["status"] != "running":
        if runs_in_background(call) and not payload.get("backgroundEnd") and call["id"] not in known:
            # The work of a CLI that lives only as long as its turn.
            call["payload"] = {
                **payload,
                "backgroundEnd": "lost",
                "backgroundEndedAt": ended_at,
                "backgroundReason": reason if state == "lost" else LOST_CLI_CLOSED,
            }
        return
    subagent = call["tool"] == SUBAGENT_TOOL or payload.get("kind") == "subagent"
    command = call["tool"] == EXEC_COMMAND_TOOL or payload.get("kind") == "command"
    if subagent and state == "lost" and reason:
        # The same end as after a crash, when no reply is stored.
        call.update(lost_calls([call], reason)[0])
        return
    call["endedAt"] = ended_at
    made_image = payload.get("kind") == "image_generation" and state == "stopped"
    if made_image or (in_script and not (subagent or command)):
        call["status"] = "done"
        call["payload"] = {**payload, "stopped": True}
        return
    if state == "failed" or not (subagent or command):
        call["status"] = "error"
        return
    call["status"] = "done"
    if subagent:
        call["payload"] = {**payload, "result": STOPPED_REPORT, "stopped": True}
        return
    # The panel shows a command's end by these keys only on background work.
    call["payload"] = {
        **payload,
        "background": True,
        "backgroundEnd": state,
        "backgroundReason": reason,
        "backgroundEndedAt": ended_at,
    }


def _add_narration(narration: list[dict[str, Any]], chunk: str, cut: int, tools_before: int) -> None:
    """Add a commentary chunk to the part it belongs to, as the panel's ``appendNarration`` does.

    Args:
        narration: The turn's parts so far, each ``{text, toolsBefore}``; changed in place.
        chunk: The commentary text.
        cut: The UTF-16 units at the end of the last part that the chunk replaces.
        tools_before: How many tool calls the turn started before this chunk.
    """
    last = narration[-1] if narration else None
    if last is not None and (cut or last["toolsBefore"] == tools_before):
        last["text"] = cut_utf16(last["text"], cut) + chunk
    else:
        narration.append({"text": chunk, "toolsBefore": tools_before})


# The subagents whose stop the CLI confirmed, so their stored row says "stopped" after a reload.
# A local CLI's own tool_end cannot say it, and it often comes before the confirmation, so the
# saved turn reads this set when it is written, not at the tool_end. The values are confirm times:
# a confirmation that no saved turn takes (its turn ended first) leaves after _STOPPED_TTL_SECONDS,
# a day, far longer than a chat turn runs.
_STOPPED_CALLS: dict[str, float] = {}
# The stops that wait for the CLI's answer, by call id; the saved turn waits for them.
_PENDING_STOPS: dict[str, int] = {}
_STOPPED_LOCK = threading.Lock()
_STOPPED_TTL_SECONDS = 86_400.0
# Longer than the CLI registry's wait for an outcome, so a stop's answer comes before the save.
_PENDING_STOP_WAIT_SECONDS = 6.0
_PENDING_STOP_POLL_SECONDS = 0.05


def _take_stopped(call_id: str) -> bool:
    """Tell whether a stop request stopped a call, and forget it.

    Args:
        call_id: The call's ``tool_start`` id.

    Returns:
        True when the stop route recorded the call.
    """
    with _STOPPED_LOCK:
        return _STOPPED_CALLS.pop(call_id, None) is not None


def _confirm_stopped(call_id: str) -> None:
    """Record a stop that the CLI confirmed, and forget confirmations that no saved turn took.

    Args:
        call_id: The call's ``tool_start`` id.
    """
    now = time.monotonic()
    with _STOPPED_LOCK:
        for old in [key for key, at in _STOPPED_CALLS.items() if now - at > _STOPPED_TTL_SECONDS]:
            del _STOPPED_CALLS[old]
        _STOPPED_CALLS[call_id] = now


async def _wait_for_pending_stops(tool_calls: dict[str, dict[str, Any]]) -> None:
    """Wait, for a bounded time, until no stop of the turn's calls waits for the CLI's answer.

    Args:
        tool_calls: The turn's stored calls, by id.
    """
    deadline = time.monotonic() + _PENDING_STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        with _STOPPED_LOCK:
            if not any(call_id in _PENDING_STOPS for call_id in tool_calls):
                return
        await asyncio.sleep(_PENDING_STOP_POLL_SECONDS)


def _mark_stopped(tool_calls: dict[str, dict[str, Any]]) -> set[str]:
    """Mark the turn's calls whose stop the CLI confirmed as stopped, as the live panel does.

    Args:
        tool_calls: The turn's stored calls, by id; changed in place.

    Returns:
        The ids of all calls with a confirmed stop, also of one that still reads as running.
    """
    stopped = {call_id for call_id in tool_calls if _take_stopped(call_id)}
    for call_id in stopped:
        call = tool_calls[call_id]
        if call["status"] != "running":
            call["status"] = "done"
            call["payload"] = {**(call.get("payload") or {}), "stopped": True}
    return stopped


def _add_transcript(call: dict[str, Any] | None, name: str, data: dict[str, Any], tools: int) -> None:
    """Add one text or thinking chunk of a subagent to its stored transcript.

    The transcript lets a reloaded chat show the subagent's text and thinking
    between its tool rows, as they ran. Each entry is ``{"kind": "text" |
    "thinking", "text", "at", "end", "tools"}``; ``tools`` counts the
    subagent's tool calls that started before the entry, so the rows keep
    their place among the stored calls.

    Args:
        call: The stored subagent call, or ``None`` when its row is unknown; an ended call keeps its transcript.
        name: ``message_patch`` or ``reasoning_patch``.
        data: The event's data.
        tools: The subagent's tool calls so far.
    """
    # As the live panel: a chunk that the cancelled nested turn sends after the row ended is dropped.
    chunk = data.get("chunk")
    if call is None or call.get("status") != "running" or not isinstance(chunk, str):
        return
    entries: list[dict[str, Any]] = call["payload"].setdefault("transcript", [])
    kind = "text" if name == "message_patch" else "thinking"
    replace = data.get("replace")
    cut = replace if isinstance(replace, int) and replace > 0 else 0
    # As the live panel: an empty chunk that takes nothing back changes nothing.
    if not chunk and not cut:
        return
    now = int(datetime.now(UTC).timestamp() * 1000)
    last = entries[-1] if entries else None
    if last is not None and last["kind"] == kind and last["tools"] == tools:
        last["text"] = cut_utf16(last["text"], cut) + chunk
        last["end"] = now
    elif chunk:
        entries.append({"kind": kind, "text": chunk, "at": now, "end": now, "tools": tools})


def _open_call(call_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Return the row of a call that starts now.

    Args:
        call_id: The call's id.
        data: The ``tool_start`` data.

    Returns:
        The row.
    """
    return {
        "id": call_id,
        "tool": data.get("tool", ""),
        "reason": data.get("reason", ""),
        "status": "running",
        "startedAt": int(datetime.now(UTC).timestamp() * 1000),
        "endedAt": None,
        "payload": {"arguments": data.get("arguments", {}), **_card_start(data)},
    }


def _close_call(call: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """End a call's row.

    Args:
        call: The row; changed in place.
        data: The ``tool_end`` data.

    Returns:
        The row's payload.
    """
    # A stopped subagent is not a failure: the parent gets its report and goes on.
    stopped = data.get("status") == "stopped"
    call["status"] = "done" if data.get("status") == "ok" or stopped else "error"
    call["endedAt"] = int(datetime.now(UTC).timestamp() * 1000)
    payload = {**(call.get("payload") or {}), "result": data.get("result")}
    if stopped:
        payload["stopped"] = True
    payload |= _card_end(data)
    # A reply that leaves the subagent open ends only its call, and the wait is told one time.
    if not payload.get("background"):
        payload.pop("waiting", None)
    call["payload"] = payload
    return payload


def _set_waiting(call: dict[str, Any], data: dict[str, Any]) -> None:
    """Store whether a subagent waits for free memory on the server.

    Args:
        call: The subagent's row; changed in place.
        data: The event's data.
    """
    if data.get("waiting"):
        call["payload"]["waiting"] = True
    else:
        call["payload"].pop("waiting", None)


def _fold_late_event(calls: dict[str, dict[str, Any]], event: dict[str, Any]) -> None:
    """Add one event of a late subagent to its rows, as the turn's own stream does.

    Args:
        calls: The rows by id; changed in place.
        event: The stream event.
    """
    name, data = event.get("event"), event.get("data") or {}
    call_id, parent = str(data.get("id", "")), data.get("parent_id")
    call = calls.get(call_id)
    if name in ("message_patch", "reasoning_patch") and isinstance(parent, str):
        tools = sum((row.get("payload") or {}).get("parentId") == parent for row in calls.values())
        _add_transcript(calls.get(parent), name, data, tools)
    elif name == "tool_start" and call_id:
        calls[call_id] = _open_call(call_id, data)
    elif call is None:
        return
    elif name == "tool_end":
        _close_call(call, data)
    elif name == SUBAGENT_COLLECTED_EVENT:
        call["payload"].pop("uncollected", None)
    elif name == SUBAGENT_BEGAN_EVENT:
        call["payload"].pop("not_started", None)
    elif name == SUBAGENT_WAITING_EVENT:
        _set_waiting(call, data)


def _card_start(data: dict[str, Any]) -> dict[str, Any]:
    """Return a CLI call's card fields from its ``tool_start``, in the panel's payload shape.

    Args:
        data: The ``tool_start`` data.

    Returns:
        ``kind``, ``parentId`` and ``stoppable`` when the event has them.
    """
    texts = {"kind": data.get("kind"), "parentId": data.get("parent_id")}
    fields: dict[str, Any] = {key: value for key, value in texts.items() if isinstance(value, str) and value}
    # Stored, so a reloaded row offers the same Stop as the live one.
    if isinstance(data.get("stoppable"), bool):
        fields["stoppable"] = data["stoppable"]
    return fields


def _card_end(data: dict[str, Any]) -> dict[str, Any]:
    """Return a CLI call's card fields from its ``tool_end``, in the panel's payload shape.

    Args:
        data: The ``tool_end`` data.

    Returns:
        ``changes``, ``media``, ``exitCode``, ``background``, ``stoppable``, ``startFailure`` and a script's ``outcome``
        when the event has them.
    """
    fields: dict[str, Any] = {}
    changes = [
        {
            "path": c["path"],
            "change": str(c.get("change") or "modify"),
            "diff": str(c.get("diff") or ""),
            **({"oldPath": c["old_path"]} if isinstance(c.get("old_path"), str) and c["old_path"] else {}),
        }
        for c in data.get("changes") or []
        if isinstance(c, dict) and isinstance(c.get("path"), str) and c["path"]
    ]
    if changes:
        fields["changes"] = changes
    if data.get("media"):
        fields["media"] = data["media"]
    exit_code = data.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        fields["exitCode"] = exit_code
    if data.get("background") is True:
        fields["background"] = True
    if data.get("stoppable") is False:
        fields["stoppable"] = False
    if isinstance(data.get("outcome"), dict):
        fields["outcome"] = data["outcome"]
    if isinstance(data.get("startFailure"), str):
        fields["startFailure"] = data["startFailure"]
    return fields


def _missing_keys(entries: list[Any]) -> dict[str, str]:
    """List the BYOK registry models whose provider has no saved key, each with its provider.

    Args:
        entries: The Mac app's subagent catalogue rows.

    Returns:
        The missing models.
    """
    providers = {entry.provider for entry in entries}
    return {
        entry.value: entry.provider for entry in get_byok_catalog_cached().models if entry.provider not in providers
    }


def _listed_accounts(chat_folder: Path | None, picks: Mapping[str, str | None]) -> dict[str, str]:
    """Return a chat's accounts of the CLIs whose models depend on the account, in the order that a turn uses.

    Args:
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.
        picks: The accounts that the user picked for this message, by provider id.

    Returns:
        The account ids by provider id. A CLI is absent when the chat has no account for it or its file
        cannot be read. The turn of a subagent on that CLI then gives the error.
    """
    accounts = {}
    for provider_id in registry.BY_ACCOUNT:
        try:
            account = picks.get(provider_id) or cli_accounts.recorded(provider_id, chat_folder)
        except cli_accounts.AccountError:
            continue
        if account:
            accounts[provider_id] = account
    return accounts


def _own_key_rows(engine: Any, username: str) -> list[Any]:
    """List the models that the subagents of a hosted own-key turn can run on the user's saved keys.

    The user's catalog can ask the providers for their models, so a slow answer gives no rows for this turn. A
    later turn reads the cached answer.

    Args:
        engine: The database engine of the key vault.
        username: The person who sent the message and owns the keys.

    Returns:
        The catalogue rows, each with the id that :func:`route_local_byok_model` runs on its key.
    """
    lookup = _byok_limits_pool.submit(
        byok_catalog_for_user, ProviderKeyVault(engine=engine), username, endpoint_models=True
    )
    try:
        catalog = lookup.result(timeout=_BYOK_LIMITS_WAIT_SECONDS)
    except TimeoutError:
        logger.warning("The BYOK catalog of %s is slow; the subagents get no other model of the saved keys", username)
        return []
    rows = []
    for row in catalog.models:
        provider = row.byok_provider
        if row.available and provider:
            name = row.value.removeprefix(keyed_custom_pick(provider, ""))
            rows.append(row.model_copy(update={"value": keyed_custom_pick(provider, name)}))
    return rows


async def _subagent_catalog(
    model_config: ModelConfig,
    engine: Any,
    username: str,
    *,
    fresh_cli: bool = True,
    chat_folder: Path | None = None,
    picks: Mapping[str, str | None] | None = None,
    tagged: Sequence[str] = (),
) -> SubagentCatalog:
    """Build the subagent catalogue of a chat turn.

    Each subagent LM is metered under its own source. On the server a turn on
    Skynet credit lists the hosted models. A turn on the user's own key also
    lists the models of every saved key, each under an id that names the key: the
    chat stores that id, so a later follow-up cannot move to another payer. The
    hosted row of the turn's own model is left out, because older replies stored
    their subagents on the key under that plain id. In the Mac app the
    catalogue is the composer's Local menu, one-to-one: the host CLIs, the
    saved keys' models and, with a linked account, Managed (SKY-1373). A
    BYOK registry model whose provider has no saved key is left out, and a
    pick of it names the missing key.

    Args:
        model_config: The parent turn's model config.
        engine: The job store's engine, or ``None`` with no job store.
        username: The caller, who owns the keys.
        fresh_cli: Whether to list the host CLIs again, or use the rows of the last listing.
        chat_folder: The chat's folder, whose accounts the models of the CLIs follow.
        picks: The accounts that the user picked for this message, by provider id.
        tagged: The models that the user tagged in the message.

    Returns:
        The catalogue.
    """
    effort = model_config.extra.get("reasoning_effort")
    parent_effort = effort if isinstance(effort, str) else None
    if not settings.local_mode or engine is None:
        catalog = await asyncio.to_thread(get_catalog_cached)
        entries = [entry for entry in catalog.models if entry.available]
        if not settings.local_mode and engine is not None and metering_token_source(model_config) == TOKEN_SOURCE_BYOK:
            rows = await asyncio.to_thread(_own_key_rows, engine, username)
            entries = [*rows, *(entry for entry in entries if entry.value != model_config.name)]
            own = keyed_custom_pick(str(model_config.byok_provider), model_config.name)
            return build_catalog(entries, own, parent_effort)
        return build_catalog(entries, model_config.name, parent_effort)
    accounts = await asyncio.to_thread(_listed_accounts, chat_folder, picks or {})
    entries = await local_menu_models(engine, username, fresh_cli=fresh_cli, accounts=accounts, tagged=tagged)
    missing = await asyncio.to_thread(_missing_keys, entries)
    cli_models = [entry.value for entry in entries if is_host_cli_model(entry.value)]
    # build_catalog always adds the parent; a CLI parent that the list misses (a failed or
    # slow model list, a provider turned off) must still run as a CLI, never through a route.
    if is_host_cli_model(model_config.name):
        cli_models.append(model_config.name)
    return build_catalog(entries, model_config.name, parent_effort, missing, cli_models)


async def _turn_subagent_catalog(
    model_config: ModelConfig,
    engine: Any,
    username: str,
    offered: bool,
    *,
    tagged: Sequence[str] = (),
    chat_folder: Path | None = None,
    picks: Mapping[str, str | None] | None = None,
) -> SubagentCatalog | None:
    """Build a turn's subagent catalogue, or none when the turn gets no subagent tool.

    In the Mac app the build can call a provider's ``/models``. It does not
    list the host CLIs again: a listing can take many seconds, and this
    catalogue is only the tool's hint, as each subagent call reads the models
    again. Only a tagged model that the last listing misses lists its own CLI
    alone, once for each account: that listing can be of another account, and
    the turn's note would say that the model cannot run. A turn that cannot offer subagents skips the build, and a failed
    build costs the turn only its subagent tool.

    Args:
        model_config: The parent turn's model config.
        engine: The job store's engine, or ``None`` with no job store.
        username: The caller, who owns the keys.
        offered: Whether the turn can offer the subagent tool.
        tagged: The models that the user tagged in the message.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.
        picks: The accounts that the user picked for this message, by provider id.

    Returns:
        The catalogue, or ``None`` when the turn offers no subagent tool.
    """
    if not offered:
        return None
    try:
        return await _subagent_catalog(
            model_config,
            engine,
            username,
            fresh_cli=False,
            chat_folder=chat_folder,
            picks=picks,
            tagged=tagged,
        )
    except Exception:
        logger.warning("Could not build the subagent catalogue; this turn offers no subagent tool", exc_info=True)
        return None


def _with_subagent_effort(config: ModelConfig, catalog: SubagentCatalog, model: str, effort: str | None) -> ModelConfig:
    """Set a subagent's effort as the subagent's own catalogue allows it.

    The parent's route snaps an effort onto the hosted catalogue's ladder. In
    the Mac app the subagent's catalogue is the BYOK one, so a valid BYOK
    effort could change without a word. The subagent's effort is checked on
    its own catalogue and is never replaced.

    Args:
        config: The subagent's routed model config.
        catalog: The chat's subagent catalogue.
        model: The subagent's model.
        effort: The subagent's effort, or ``None`` for the model's default.

    Returns:
        The config with the checked effort; unchanged for no effort.

    Raises:
        SubagentPickError: When the catalogue does not allow the model or the effort.
    """
    _, checked = resolve_pick(catalog, model, effort)
    if not checked:
        return config
    return config.model_copy(update={"extra": {**config.extra, "reasoning_effort": checked}})


async def _subagent_config(
    turn_config: Callable[[str | None, str | None, bool], Awaitable[ModelConfig]],
    parent: ModelConfig,
    parent_standard: ModelConfig,
    catalog: SubagentCatalog,
    model: str,
    effort: str | None,
) -> ModelConfig:
    """Route a subagent's checked pick the way the parent turn is routed.

    Args:
        turn_config: Routes a model pick, an effort and the fast-mode switch
            for the caller, as the parent turn's route does.
        parent: The parent turn's model config, at its speed tier.
        parent_standard: The parent turn's model config at the standard tier.
        catalog: The chat's subagent catalogue; it checks the effort.
        model: The subagent's model, from the chat's catalogue.
        effort: The subagent's effort, or ``None`` for the model's default.

    Returns:
        The subagent's model config, at the standard speed tier.

    Raises:
        SubagentPickError: When the model runs on a host CLI, when the
            route refuses the model, when the catalogue refuses the effort,
            or, on the server, when a turn on Skynet credit picks a model of
            a saved key: only a turn on an own key lists those.
    """
    # A host CLI model runs as a child CLI turn; a route, hold and meter of it would bill a model call that never runs.
    if is_host_cli_model(model):
        raise SubagentPickError(f"Model {model!r} runs on a coding CLI, so Skynet cannot route a subagent to it.")
    if model == catalog.parent_model:
        # The parent's name is a routed id: a server default or a custom endpoint's
        # stripped name may not route again, and the parent already runs on it.
        routed = parent_standard.model_copy(
            update={"extra": {key: value for key, value in parent_standard.extra.items() if key != "reasoning_effort"}}
        )
    else:
        try:
            # No effort here: the parent's route snaps it onto the hosted ladder.
            routed = await turn_config(model, None, False)
        except DomainError as error:
            raise SubagentPickError(f"This chat cannot run model {model!r}: {error.detail}") from error
    config = _with_subagent_effort(routed, catalog, model, effort)
    # Each subagent LM is metered under its own source (stream_with_llm_metering), and _subagent_hold holds
    # wallet headroom for a managed one. The events of a turn on credit do not hide the text of a saved key.
    if (
        not settings.local_mode
        and metering_token_source(parent) == TOKEN_SOURCE_MANAGED
        and metering_token_source(config) != TOKEN_SOURCE_MANAGED
    ):
        raise SubagentPickError(
            f"Model {model!r} bills another way than this chat's model. Pick a model your chat's plan serves."
        )
    return config


def _subagent_hold(headroom: SubagentHeadroom, config: ModelConfig) -> contextlib.AbstractContextManager[Any]:
    """Hold a managed subagent's wallet headroom while it runs.

    Args:
        headroom: The turn's subagent headroom.
        config: The subagent's routed model config.

    Returns:
        The hold; it yields the balance check for each model call of the
        subagent. A BYOK model call bills the user's own key, so it holds
        nothing and yields no check.
    """
    if metering_token_source(config) != TOKEN_SOURCE_MANAGED:
        return contextlib.nullcontext()
    return headroom.hold()


def _catalog_entry(model_name: str) -> Any:
    """Find a model in the managed catalog, then in the BYOK catalog.

    A BYOK vendor id (for example ``anthropic/...``) is often only in the
    BYOK catalog, and the managed catalog is ``None`` until the boot prewarm
    lands (SKY-1334).

    Args:
        model_name: The LiteLLM id the turn runs on.

    Returns:
        The catalog entry, or ``None`` when no catalog lists the model (for
        example a custom-endpoint model).
    """
    for catalog in (catalog_snapshot(), get_byok_catalog_cached()):
        entry = next((m for m in catalog.models if m.value == model_name), None) if catalog else None
        if entry is not None:
            return entry
    return None


def _context_window(model_name: str) -> int | None:
    """Read a model's context window from the model catalog.

    Managed models get it from OpenRouter, BYOK models from the static BYOK
    catalog. A vendor-reported window comes only through ``_byok_user_entry``
    (SKY-1334).

    Args:
        model_name: The LiteLLM id the turn runs on.

    Returns:
        The catalog's ``max_input_tokens``, or ``None`` when the window is
        unknown: the event then has no window, and compaction uses
        ``DEFAULT_CONTEXT_WINDOW``.
    """
    entry = _catalog_entry(model_name)
    return entry.max_input_tokens if entry and entry.max_input_tokens else None


def _max_output_tokens(model_name: str) -> int | None:
    """Read a model's output limit from the model catalog.

    Args:
        model_name: The LiteLLM id the turn runs on.

    Returns:
        The catalog's ``max_output_tokens``, or ``None`` when unknown.
    """
    entry = _catalog_entry(model_name)
    return entry.max_output_tokens if entry and entry.max_output_tokens else None


def _byok_user_entry(engine: Any, username: str, model_name: str) -> Any:
    """Find a model in the user's narrowed BYOK catalog, the one the billing route lists.

    That catalog puts the vendor listing's window on each model; the static
    BYOK table has none for a model that LiteLLM's registry does not size
    (SKY-1334). The result, also a missing entry, is kept for
    :data:`_BYOK_ENTRY_TTL_SECONDS` for each user and model, so the turns of
    one chat do not read the vault or ask the vendor again.

    Args:
        engine: The database engine of the key vault, or ``None``.
        username: The caller, whose verified keys narrow the catalog.
        model_name: The LiteLLM id the turn runs on.

    Returns:
        The catalog entry, or ``None`` when the catalog does not list the
        model or cannot be read.
    """
    if engine is None:
        return None
    now = time.monotonic()
    with _byok_entry_lock:
        hit = _byok_entry_cache.get((username, model_name))
    if hit is not None and now - hit[0] < _BYOK_ENTRY_TTL_SECONDS:
        return hit[1]
    try:
        catalog = byok_catalog_for_user(ProviderKeyVault(engine=engine), username)
    except Exception:
        # The window only sizes the meter and compaction; the static table stands in.
        logger.warning("Could not read the BYOK catalog of %s", username, exc_info=True)
        return None
    entry = next((m for m in catalog.models if m.value == model_name), None)
    with _byok_entry_lock:
        for key in [key for key, (at, _old) in _byok_entry_cache.items() if now - at >= _BYOK_ENTRY_TTL_SECONDS]:
            del _byok_entry_cache[key]
        # A missing entry is kept too: it is the case that the user's catalog does not cache.
        _byok_entry_cache[(username, model_name)] = (now, entry)
    return entry


def _turn_limits(engine: Any, username: str, model_config: ModelConfig) -> tuple[int | None, int | None]:
    """Read the context window and output limit of a turn's model.

    A BYOK turn takes them from the user's narrowed BYOK catalog first, then
    from the static catalogs; other turns read the static catalogs only. A
    BYOK lookup that takes more than :data:`_BYOK_LIMITS_WAIT_SECONDS` gives
    the static values, and a later turn reads the lookup's cached result.

    Args:
        engine: The database engine of the key vault, or ``None``.
        username: The caller.
        model_config: The turn's routed model config.

    Returns:
        ``(window, max_output)``; each is ``None`` when unknown.
    """
    name = model_config.name
    entry = None
    if model_config.token_source == TOKEN_SOURCE_BYOK:
        lookup = _byok_limits_pool.submit(_byok_user_entry, engine, username, name)
        try:
            entry = lookup.result(timeout=_BYOK_LIMITS_WAIT_SECONDS)
        except TimeoutError:
            logger.warning("The BYOK catalog of %s is slow; the turn uses the static limits", username)
    window = entry.max_input_tokens if entry and entry.max_input_tokens else _context_window(name)
    max_output = entry.max_output_tokens if entry and entry.max_output_tokens else _max_output_tokens(name)
    return window, max_output


def _summary_key(summary: str | None) -> str | None:
    """Fingerprint the chat's compaction summary, so a new summary forces a new context measure.

    Args:
        summary: The summary that stands in for older turns, if any.

    Returns:
        A short hash, or ``None`` with no summary.
    """
    return hashlib.sha256(summary.encode()).hexdigest()[:16] if summary else None


def _count(value: Any) -> int | None:
    """Return ``value`` when it is a token count: an int of 0 or more, and not a bool.

    Args:
        value: A field of a ``context_usage`` event.

    Returns:
        The count, or ``None``.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _ring_total(data: Any) -> int | None:
    """Count the total that the chat's context ring shows for a ``context_usage`` report (SKY-1355).

    The ring shows the larger of the reported total and the sum of the
    reported rows (``contextPanel`` in ``context-usage.ts``).

    Args:
        data: The ``context_usage`` event data.

    Returns:
        The shown total, or ``None`` when the report has no total.
    """
    used = _count(data.get("used_tokens")) if isinstance(data, dict) else None
    if used is None:
        return None
    rows = data.get("rows")
    split = sum(
        tokens
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row["id"]
        and (tokens := _count(row.get("tokens"))) is not None
    )
    return max(used, split)


def _shown_before(state: dict[str, Any] | None, estimate: int) -> int:
    """Pick a compaction's ``tokens_before``: the ring's last total, else the estimate (SKY-1355).

    The live marker shows the ring's total, so the saved entry must show it
    too, or the number changes after a reload.

    Args:
        state: The last reply's context state when it applies to this
            compaction (the same model and summary), else ``None``.
        estimate: The router's estimate of the prompt tokens.

    Returns:
        The reported total of the last turn, or ``estimate`` when none was reported.
    """
    reported = _count(state.get("reported_tokens")) if state else None
    return estimate if reported is None else reported


def _ended_todos(todos: dict[str, Any], cut_off: bool) -> dict[str, Any]:
    """Close a turn's to-do list for storage.

    Args:
        todos: The list, ``{explanation, steps}``.
        cut_off: Whether the turn ended without ``done``.

    Returns:
        The list with ``cut_short`` after a cut. After a normal end, a last
        step that is the only open one is completed: the model leaves it so.
    """
    if cut_off:
        return {**todos, "cut_short": True}
    steps = todos["steps"]
    open_steps = [step for step in steps if step.get("status") != "completed"]
    if len(open_steps) == 1 and open_steps[0] is steps[-1] and steps[-1].get("status") == "in_progress":
        return {**todos, "steps": [*steps[:-1], {**steps[-1], "status": "completed"}]}
    return todos


def _last_todos(engine: Engine, conversation_id: str, username: str) -> dict[str, Any] | None:
    """Read the to-do list that the chat saved last.

    Args:
        engine: The database engine.
        conversation_id: The chat.
        username: Whose turn reads it. It gets the lists of :func:`own_rows` only.

    Returns:
        The latest ``{explanation, steps}``, or ``None``.
    """
    with Session(engine) as session:
        # The whole metadata: for :func:`own_rows` an empty author is not the same as no author.
        rows = session.execute(
            select(
                AgentMessageModel.role,
                literal("").label("content"),
                null().label("tool_calls"),
                AgentMessageModel.router_metadata,
            )
            .where(AgentMessageModel.conversation_id == conversation_id)
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
        ).all()
    for own in reversed(own_rows(rows, username)):
        todos = own.router_metadata.get("todos") if own is not None and own.router_metadata else None
        if isinstance(todos, dict):
            return todos
    return None


def _last_context_state(job_store, conversation_id: str, username: str | None = None) -> dict[str, Any] | None:
    """Read the context state that the chat's latest reply stored (SKY-1334).

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The saved conversation.
        username: The caller, for a route that has not checked the chat's
            access yet; ``None`` when the route already checked it.

    Returns:
        The latest assistant row's ``router_metadata["context"]``, or ``None``;
        also ``None`` when ``username`` may not continue the chat.
    """
    with Session(job_store.engine) as session:
        if username is not None:
            owner = session.get(AgentConversationModel, conversation_id)
            if owner is None or not may_continue(session, owner, username):
                return None
        meta = session.scalars(
            select(AgentMessageModel.router_metadata)
            .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "assistant")
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
            .limit(1)
        ).first()
    state = meta.get("context") if isinstance(meta, dict) else None
    return state if isinstance(state, dict) else None


def _sees_images(model_config: ModelConfig) -> bool:
    """Tell whether a turn's model accepts image input.

    Args:
        model_config: The turn's resolved model config.

    Returns:
        ``True`` when the catalog marks the model as a vision model.
    """
    if not settings.local_mode and metering_token_source(model_config) == TOKEN_SOURCE_BYOK:
        # A vendor's own model id is only in the BYOK catalog.
        return bool((entry := _catalog_entry(model_config.name)) and entry.supports_vision)
    # An own endpoint can use the name of a menu model for another model.
    own_endpoint = metering_token_source(model_config) == TOKEN_SOURCE_BYOK and model_config.base_url
    if not own_endpoint and (known := menu_sees_images(model_config.name)) is not None:
        return known
    catalog = catalog_snapshot()
    entry = next((m for m in catalog.models if m.value == model_config.name), None) if catalog else None
    return bool(entry and entry.supports_vision)


def _split_media(media: list[ChatMediaModel], sees_images: bool) -> tuple[list[ChatMediaModel], list[ChatMediaModel]]:
    """Split a message's media into model image input and reference-only files.

    Args:
        media: The message's owned media rows, in order.
        sees_images: Whether the turn's model accepts image input.

    Returns:
        ``(images, references)``: the images the model sees, and the files it
        only gets named. Images past ``MAX_MODEL_IMAGE_BYTES`` in total are
        references. A ``document`` is in neither list: the message already
        names its workspace path, where the agent reads it with commands.
    """
    images: list[ChatMediaModel] = []
    references: list[ChatMediaModel] = []
    image_bytes = 0
    for row in media:
        if row.kind == "document":
            continue
        if sees_images and row.kind == "image" and image_bytes + row.byte_size <= MAX_MODEL_IMAGE_BYTES:
            image_bytes += row.byte_size
            images.append(row)
        else:
            references.append(row)
    return images, references


def _image_data_uris(engine: Any, images: list[ChatMediaModel]) -> list[str]:
    """Read the bytes of the images the model sees, as data URIs.

    Args:
        engine: The SQLAlchemy engine.
        images: The image rows from ``_split_media``, in order.

    Returns:
        One ``data:`` URI for each image that is still stored, in order.
    """
    data = load_media_data(engine, [row.id for row in images])
    # A file deleted after the rows loaded drops out instead of failing the turn.
    return [
        f"data:{row.mime_type};base64,{base64.b64encode(data[row.id]).decode('ascii')}"
        for row in images
        if row.id in data
    ]


def _with_media_references(
    user_message: str, references: list[ChatMediaModel], held: dict[str, str] | None = None
) -> str:
    """Name the files the model cannot view in the message the agent reads.

    Args:
        user_message: The user's text.
        references: The files the model only gets named.
        held: Maps each sent file id to the chat's copy, when the agent can
            read the chat's files with ``exec_command``; None when it cannot.

    Returns:
        The text with one note for each reference file, or the text unchanged.
    """
    notes = [
        (
            f"[Attached {row.kind} file: {row.filename}, at {attachment_path(held.get(row.id, row.id), row.filename)}. "
            "You cannot view it, but you can read it with exec_command.]"
            if held is not None
            else f"[Attached {row.kind} file: {row.filename}. You cannot view this file. Tell the user that you "
            "cannot see it, and use it only as a reference.]"
        )
        for row in references
    ]
    return "\n\n".join([user_message, *notes]) if notes else user_message


def _rewinds(req: GeneralistAgentRequest) -> bool:
    """Tell whether a turn takes back stored turns, so a host CLI must rewind its session.

    The server counts the CLI's own turns from the stored session index, so the edit and
    regenerate fields are the whole signal.

    Args:
        req: The turn request.

    Returns:
        ``True`` for an edit or a regenerate.
    """
    return req.edit_user_text is not None or req.regenerate


def _cli_settings(engine: Any, req: GeneralistAgentRequest, media: list[ChatMediaModel]) -> CliTurnSettings:
    """Collect a host CLI turn's composer options and attached files.

    Args:
        engine: The database engine that holds the files.
        req: The turn request.
        media: The message's owned media rows, in order.

    Returns:
        The settings the CLI turn applies where its provider supports them.
    """
    data = load_media_data(engine, [row.id for row in media]) if media else {}
    title = None
    if engine is not None and req.conversation_id:
        with Session(engine) as session:
            title = session.scalar(
                select(AgentConversationModel.title).where(AgentConversationModel.id == req.conversation_id)
            )
    return CliTurnSettings(
        title=title or "",
        effort=req.reasoning_effort,
        fast_mode=req.fast_mode,
        model_options=req.model_options,
        interaction_mode=req.interaction_mode,
        code_mode=req.code_mode,
        prompt_suggestions=cli_suggestion.wanted(req.prompt_suggestions),
        account=req.cli_account,
        rewind=_rewinds(req),
        files=tuple(AttachedFile(row.filename, row.mime_type, data[row.id]) for row in media if row.id in data),
    )


def _needs_sandbox(
    job_store, req: GeneralistAgentRequest, wizard_state: WizardState, media: list[ChatMediaModel]
) -> bool:
    """Tell whether a turn on a saved key cannot do its work without the chat's sandbox.

    Args:
        job_store: The store whose engine holds the chat.
        req: The turn request.
        wizard_state: The wizard fields that the browser sent.
        media: The message's files.

    Returns:
        ``True`` with a document, which only a command reads, or with a repository that the chat works on. Any
        other turn starts, and a command in it still needs a wallet hold before its sandbox opens.
    """
    if any(row.kind == "document" for row in media):
        return True
    if "wizard_screen" in wizard_state:
        return _repo_checkout(dict(wizard_state)) is not None
    if req.workspace is not None and req.conversation_id is None:
        return _repo_checkout(req.workspace.model_dump()) is not None
    chat = req.conversation_id if req.persist else None
    return _repo_checkout(dict(_plain_chat_state(job_store, chat, wizard_state))) is not None


def _own_key_of(config: ModelConfig) -> str:
    """Return the saved key that a config calls with.

    Args:
        config: The routed config.

    Returns:
        The key; empty for a model on credit.
    """
    return str(config.extra.get("api_key") or "") if config.token_source == TOKEN_SOURCE_BYOK else ""


def _without_keys(event: dict[str, Any], keys: set[str]) -> dict[str, Any]:
    """Remove the text of saved keys from an event.

    Args:
        event: The stream event.
        keys: The keys.

    Returns:
        A copy of the event with no key in it.
    """
    fragments = {part for key in keys for part in credential_fragments(key)}
    # A key can hold a shorter one, so the longest goes first.
    return redact_secret_value(event, sorted(fragments, key=len, reverse=True))


async def _own_key_events(
    events: AsyncIterator[dict[str, Any]], pick: str, config: ModelConfig, usage_sink: list[Any], keys: set[str]
) -> AsyncIterator[dict[str, Any]]:
    """Adapt the events of a hosted turn that runs on the user's saved key (SKY-1708).

    Args:
        events: The turn's events.
        pick: The ``<provider>::<model>`` pick of the message.
        config: The turn's config, with the key.
        usage_sink: The turn's model clients, which tell whether the key's call failed.
        keys: Every saved key that the turn uses. It grows when a subagent starts on another key.

    Yields:
        The same events with no text of these keys. ``done`` names the pick, so the stored reply does too, and
        an error of the turn's key names its provider.
    """
    async with contextlib.aclosing(cast(AsyncGenerator[dict[str, Any]], events)) as stream:
        async for event in stream:
            event = _without_keys(event, keys)
            data = event.get("data") or {}
            if event.get("event") == "done" and "model" in data:
                event = {**event, "data": {**data, "model": pick}}
            elif event.get("event") == "compaction_error":
                event = {**event, "data": {**data, "provider": config.byok_provider}}
            elif (
                event.get("event") == "error"
                # Any other code names a problem of the message or the model, not of the key.
                and data.get("code") in (None, "capacity", PROVIDER_QUOTA_CODE)
                and any(
                    lm.usage_totals.own_key_failed
                    for lm in usage_sink
                    if isinstance(lm, OwnKeyLM) and not getattr(lm, "side_call", False)
                )
            ):
                params = {"provider": config.byok_provider, "reason": data["error"]}
                # The chat waits and retries after a capacity error, so that code stays.
                code = data.get("code") if data.get("code") == "capacity" else "agent.own_key.failed"
                text = t_en("agent.own_key.failed", **params)
                event = {**event, "data": {**data, "code": code, "error": text, "params": params}}
            yield event


def _auto_review_sender(
    model_config: ModelConfig, username: str, engine: Any
) -> Callable[[dict[str, Any]], bytes] | None:
    """Choose who pays for the review of a turn's Auto calls: the same source that pays for the turn.

    A managed web review reserves on the wallet before it runs. A managed Mac
    review goes through the linked account, which does the same on the hosted
    server. A BYOK review runs on the user's own key and charges no wallet.
    Skynet never pays.

    Args:
        model_config: The turn's resolved model.
        username: The wallet owner.
        engine: The database engine of the wallet, or of the Mac's account link, or ``None``.

    Returns:
        The sender bound to the payer, or ``None`` when no payer can run a review. Auto then asks the user.
    """
    if settings.local_mode and model_config.extra.get(HOSTED_INFERENCE_KEY):
        return partial(send_hosted_review, engine, username) if engine is not None else None
    if model_config.token_source == TOKEN_SOURCE_BYOK:
        api_key = model_config.extra.get("api_key")
        if api_key and runs_decisions(model_config):
            return partial(send_byok_review, str(api_key))
        # Any other endpoint: the turn's own model reviews. It is built at the review, where an endpoint that
        # cannot run it asks the user and does not end the turn.
        return lambda request: send_chat_review(
            build_byok_review_lm(model_config, AUTO_REVIEW_TIMEOUT_SECONDS), request
        )
    if (
        metering_token_source(model_config) != TOKEN_SOURCE_MANAGED
        or model_config.token_source not in (None, TOKEN_SOURCE_MANAGED)
        or settings.local_mode
        or settings.openrouter_api_key is None
        or engine is None
    ):
        return None
    return partial(send_protected_review, engine, username, settings.openrouter_api_key.get_secret_value())


def _readable_texts(engine: Any, conversation_id: str | None, texts: list[str]) -> list[str]:
    """Take the quotes of pull request follow-ups out of a chat's messages when the chat has or had saved variables.

    Such a quote can come from before the first variable, and its writer could ask the agent for a variable.

    Args:
        engine: The SQLAlchemy engine, or None with no database.
        conversation_id: The saved conversation, if any.
        texts: The messages that the agent would read.

    Returns:
        The messages that it may read, in the same order.
    """
    hidden = [hide_quotes(text) for text in texts]
    if engine is None or not conversation_id or hidden == texts:
        return texts
    with Session(engine) as session:
        owner = session.scalar(
            select(AgentConversationModel.username).where(AgentConversationModel.id == conversation_id)
        )
    return hidden if owner is None or had_variables(engine, owner, conversation_id) else texts


def _sole_author(engine: Engine, conversation_id: str, username: str) -> str | None:
    """Tell whether the sender of a turn wrote every message of the chat.

    A vendor may count a chat only when each author allows it (SKY-1333). This asks for the simplest safe
    case: a private chat with one author.

    Args:
        engine: The SQLAlchemy engine.
        conversation_id: The saved conversation.
        username: The sender.

    Returns:
        The sender, or None when another person wrote or could write in the chat, or that is not known.
    """
    mark = AgentMessageModel.router_metadata[AUTHOR_KEY].as_string()
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, conversation_id)
        if chat is None or chat.username != username or others_could_write(session, conversation_id):
            return None
        # Older messages have no mark, and an editor who left before the chat kept a record could have sent one.
        unknown = select(AgentMessageModel.id).where(
            AgentMessageModel.conversation_id == conversation_id,
            AgentMessageModel.role == "user",
            or_(mark.is_(None), mark != author_mark(username)),
        )
        return None if session.scalar(unknown.limit(1)) is not None else username


def _with_texts(turns: list[ChatTurn], texts: list[str]) -> list[ChatTurn]:
    """Copy turns with other texts.

    Args:
        turns: The turns.
        texts: The text of each turn.

    Returns:
        The copies.
    """
    return [turn.model_copy(update={"content": text}) for turn, text in zip(turns, texts, strict=True)]


def _anchor_by_text(
    turns: list[ChatTurn], cut: int, newest_id: int | None
) -> tuple[str, int | None, int | None, int, int]:
    """Describe the first kept user message for a lookup by text, when the client sent no id for it.

    A message has no id in the browser when its stream stopped before
    ``conversation_meta``, but also when the server never saved it (a refused
    turn, or a stream that failed first). So the search has two bounds: the
    nearest earlier turn with an id, and the nearest later kept user message
    with an id (or the turn's own new row). The browser's messages with the
    same text and no id inside those bounds give the number of rows the
    search must find. A different number means one of them was never saved,
    and the entry is not stored rather than stored on the wrong row.

    Args:
        turns: The client's chat history.
        cut: The index of the first kept turn.
        newest_id: The saved row of the turn's new user message, if any.

    Returns:
        ``(text, after_id, before_id, skip, prior)``: the message text, the id
        the row must be above and the id it must be below (``None`` for no
        bound), how many newer matching rows to skip, and how many older
        matching messages with no id the browser has inside the bounds.
    """
    text = turns[cut].content
    before_id, skip = newest_id, 0
    for turn in turns[cut + 1 :]:
        if turn.role != "user":
            continue
        if turn.id is not None:
            before_id = turn.id
            break
        if turn.content == text:
            skip += 1
    after_id, prior = None, 0
    for turn in reversed(turns[:cut]):
        if turn.id is not None:
            after_id = turn.id
            break
        if turn.role == "user" and turn.content == text:
            prior += 1
    return text, after_id, before_id, skip, prior


def _save_compaction(
    job_store,
    conversation_id: str,
    username: str,
    anchor_id: int | None,
    entry: dict[str, Any],
    by_text: tuple[str, int | None, int | None, int, int] | None = None,
    away: bool = False,
) -> None:
    """Store a compaction on the first user message it keeps.

    A reopened chat then sends history from that message on, with the summary.
    The client sends each saved message's id, so the row is found by id: the
    same text ("yes") can be in the chat more than once. A message with no id
    is found by its text, with ``by_text``.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The saved conversation.
        username: The caller, who paid for the summary; a chat they may not continue is left alone.
        anchor_id: The id of the first kept user message, or ``None`` when the
            client did not send it.
        entry: The compaction entry, as the ``compaction`` event carries it. Its cost is stored only for the
            chat's owner.
        by_text: The ``_anchor_by_text`` lookup, used when ``anchor_id`` is ``None``.
        away: Whether Skynet started the turn by itself. Its history leaves out what is not the user's
            own, so such a summary would lose that part of the chat, and is not stored.
    """
    with Session(job_store.engine) as session:
        # Locked, so a transfer either finds this cost or is seen here.
        owner = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        if owner is None or not may_continue(session, owner, username):
            return
        if "cents" in entry and not _owns(owner, username):
            entry = {**entry, "cents": None}
        if anchor_id is None and by_text is not None:
            text, after_id, before_id, skip, prior = by_text
            query = session.query(AgentMessageModel.id).filter(
                AgentMessageModel.conversation_id == conversation_id,
                AgentMessageModel.role == "user",
                AgentMessageModel.content == text,
            )
            if after_id is not None:
                query = query.filter(AgentMessageModel.id > after_id)
            if before_id is not None:
                query = query.filter(AgentMessageModel.id < before_id)
            found = [row.id for row in query.order_by(AgentMessageModel.id.desc()).all()]
            # A count that differs from the browser's means a message there was
            # never saved, so no offset names the anchor row with certainty.
            anchor_id = found[skip] if len(found) == prior + 1 + skip else None
        row = (
            session.get(AgentMessageModel, anchor_id, with_for_update=True, populate_existing=True)
            if anchor_id is not None
            else None
        )
        if row is None or row.conversation_id != conversation_id or row.role != "user":
            logger.warning("No user message %s to store the compaction on in %s", anchor_id, conversation_id)
            return
        author = summary_author(chat_rows(session, conversation_id), row, username)
        if away and author is None:
            return
        signed = {**entry, AUTHOR_KEY: author} if author else entry
        row.router_metadata = {**(row.router_metadata or {}), "compaction": signed}
        session.commit()


def _add_side_cents(
    job_store, conversation_id: str, username: str, cents: float, message_id: int | None = None
) -> None:
    """Add the cost of a summary call that stored no compaction to a saved message.

    The chat's cost counts these cents once, from ``side_cents``, so /session
    shows them after a reload.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        conversation_id: The saved conversation.
        username: The caller, who paid; a chat that they do not own is left alone.
        cents: The call's cost in cents.
        message_id: The message to add them to; ``None`` picks the latest message.
    """
    with Session(job_store.engine) as session:
        # Locked, so a transfer either finds this cost or is seen here.
        owner = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        if owner is None or not _owns(owner, username):
            return
        query = session.query(AgentMessageModel).filter(AgentMessageModel.conversation_id == conversation_id)
        if message_id is not None:
            query = query.filter(AgentMessageModel.id == message_id)
        query = query.order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
        row = query.with_for_update().populate_existing().first()
        if row is None:
            return
        meta = row.router_metadata or {}
        row.router_metadata = {**meta, "side_cents": float(meta.get("side_cents") or 0) + cents}
        session.commit()


async def _store_stopped_context(
    job_store, message_ids: Sequence[int], stopped_context: Callable[[], Awaitable[dict[str, Any] | None]]
) -> None:
    """Add a stopped turn's late context report to its saved reply (SKY-1334).

    Without it the next turn measures the system prompt and tools again.

    Args:
        job_store: Job-store instance whose engine backs the DB session.
        message_ids: The rows of the salvaged reply's parts.
        stopped_context: Stops the turn and returns its last context state.
    """
    try:
        state = await stopped_context()
        for message_id in message_ids if state else ():
            await asyncio.to_thread(_save_late_metadata, job_store, message_id, {"context": state})
    except Exception:
        logger.exception("Could not store the stopped turn's context state")


async def _stop_for_context(turn_context: TurnContext) -> dict[str, Any] | None:
    """Cancel a turn whose stream closed, and wait a short time for its context report (SKY-1334).

    The closed stream would cancel the turn later anyway; the turn emits its
    context report in its ``finally``, so the wait lets the report land. The
    background task :func:`_store_stopped_context` calls this outside the
    request's cancel scope, and :func:`_followed_by_schedule` shields the call.
    So a plain wait is enough for both. A turn that the closed stream already stopped gets no
    second cancel (:meth:`TurnContext.stop`).

    Args:
        turn_context: The turn's task and its last context state.

    Returns:
        The last ``context_state`` the turn emitted, or ``None``.
    """
    task = turn_context.task
    if task is not None and not task.done():
        turn_context.stop()
        await asyncio.wait({task}, timeout=_STOPPED_REPORT_SECONDS)
    return turn_context.state


async def _finish_in_thread(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run ``func`` in a worker thread, and wait for it to end also when the caller is cancelled.

    The stream's metering reads the LM usage when the stream closes. A model
    call still running in its thread then would record its usage after the
    debit, so the user would get the call for free.

    Args:
        func: The blocking call.
        *args: Its positional arguments.
        **kwargs: Its keyword arguments.

    Returns:
        What ``func`` returns.
    """
    future = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        # StreamingResponse cancels an anyio scope on disconnect, and that scope
        # cancels again at every await: without the shield the loop below spins
        # a core until the thread ends. The loop still absorbs plain task.cancel().
        with anyio.CancelScope(shield=True):
            while not future.done():
                try:
                    await asyncio.wait({future})
                except asyncio.CancelledError:
                    continue
        if not future.cancelled():
            future.exception()
        raise


async def _compaction_events(
    *,
    model_config: ModelConfig,
    usage_sink: list,
    turns: list[ChatTurn],
    previous_summary: str | None,
    instructions: str | None,
    window: int | None,
    compact_window: int,
    tokens_before: int,
    kept_history: list[dict[str, Any]],
    user_message: str,
    reason: str,
    result: dict[str, Any],
    save: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    overhead: int = 0,
    max_output: int | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one compaction and stream its ``compaction_start`` and ``compaction`` events.

    The summary runs on the turn's own model, and its LM joins the turn's
    usage sink, so ``stream_with_llm_metering`` reserves, debits and reports
    it with the turn, under the same BYOK rules.

    Args:
        model_config: The turn's resolved model config.
        usage_sink: The turn's usage sink.
        turns: The chat turns to summarize, oldest first.
        previous_summary: The summary from the chat's latest compaction, if any.
        instructions: What the summary should focus on, if anything.
        window: The model's context window, or ``None`` when unknown; only the
            entry's ``context_window`` shows it.
        compact_window: The window that the turn's clearing and compaction use:
            ``window``, or ``DEFAULT_CONTEXT_WINDOW`` when it is unknown.
        tokens_before: The prompt tokens before the compaction: the ring's last
            reported total, or else the estimate after old tool results are
            cleared, as the next turn would send them.
        kept_history: The history entries that stay after the cut, with their
            tool results in full: ``tokens_after`` clears them as the next turn does.
        user_message: The new user message, or ``""`` for no new turn.
        reason: ``"threshold"`` or ``"manual"``.
        result: Filled with ``summary`` and ``entry`` on success. A call that
            stores no entry (it failed, or the stream stopped) sets
            ``lost_cents`` to its cost instead.
        save: Stores the entry before the ``compaction`` event goes out, so a
            stop after that event keeps the summary and its cost.
        overhead: The measured system prompt and tool tokens, which
            ``tokens_after`` adds as ``tokens_before`` does.
        max_output: The model's output limit, or ``None`` when unknown; the
            next turn clears tool results with it, so ``tokens_after`` does too.

    Yields:
        ``compaction_start``, then ``compaction`` with the entry, or
        ``compaction_error`` with the failed call's ``cents``.
    """
    token_source = metering_token_source(model_config)

    def cost(lm: Any) -> float | None:
        """Price the summary call.

        Args:
            lm: The summary LM.

        Returns:
            The call's cents, or ``None`` when it reported no usage.
        """
        return estimate_run_cents([lm], token_source) if usage_by_model_from_history(lm) else None

    yield {
        "event": "compaction_start",
        "data": {
            "reason": reason,
            "summarized_turns": len(turns),
            "kept_turns": len(kept_history),
            "tokens_before": tokens_before,
        },
    }
    lm: Any = None
    try:
        lm = build_turn_lm(model_config)
        lm.side_call = True
        usage_sink.append(lm)
        summary = await _finish_in_thread(
            compaction.summarize,
            lm,
            # The chat keeps the summary after a variable is saved, so it must never hold a comment's text.
            [{**turn.model_dump(), "content": hide_quotes(turn.content)} for turn in turns],
            previous_summary=previous_summary,
            instructions=instructions,
            window=compact_window,
        )
        summary = make_storable(summary)
    except asyncio.CancelledError:
        if lm is not None:
            result["lost_cents"] = cost(lm)
        raise
    except Exception:
        logger.exception("Chat compaction failed")
        cents = cost(lm) if lm is not None else None
        result["lost_cents"] = cents
        yield {"event": "compaction_error", "data": {"reason": reason, "cents": cents}}
        return
    breakdown = usage_by_model_from_history(lm)
    entry = {
        "summary": summary,
        "reason": reason,
        "summarized_turns": len(turns),
        "kept_turns": len(kept_history),
        "tokens_before": tokens_before,
        # The chat's context meter and the next turn clear old tool results the same way (SKY-1330).
        "tokens_after": compaction.context_tokens(
            compaction.clear_tool_results(
                kept_history, user_message, summary, compact_window, overhead=overhead, max_output=max_output
            ),
            user_message,
            summary,
            overhead,
        ),
        # The chat counts the notice's numbers with the window that applied then (SKY-1330).
        "context_window": window,
        "input_tokens": sum(pair[0] for pair in breakdown.values()) if breakdown else None,
        "output_tokens": sum(pair[1] for pair in breakdown.values()) if breakdown else None,
        "cents": cost(lm),
        "created_at": datetime.now(UTC).isoformat(),
    }
    result["summary"] = summary
    result["entry"] = entry
    if save is not None:
        await save(entry)
    yield {"event": "compaction", "data": entry}


def _merge_wizard_patch(state: dict[str, Any], result: Any) -> None:
    """Merge a tool result's ``wizard_state`` patch into the running state.

    Tools that mutate the wizard (``update_wizard_state``,
    ``set_column_roles``, …) echo the validated patch under
    ``result.wizard_state``. We treat the patch as a shallow overlay so the
    persisted ``wizard_state_after`` reflects every change the agent
    successfully made this turn. ``workspace_files`` is the exception: a
    file tool's patch holds only the file it wrote, so it merges into the
    map. Tool results that don't carry the field leave the state untouched.

    Args:
        state: Running ``wizard_state_after`` buffer; mutated in place.
        result: Raw tool result payload from the ``tool_end`` SSE event.
    """
    if not isinstance(result, dict):
        return
    patch = result.get("wizard_state")
    if not isinstance(patch, dict):
        return
    for key, value in patch.items():
        current = state.get(str(key))
        if key == "workspace_files" and isinstance(value, dict) and isinstance(current, dict):
            state[str(key)] = {**current, **value}
        else:
            state[str(key)] = value


def _wake_authorization(
    username: str, authorization: str | None, link_id: str | None = None, seconds: int = _WAKE_TOKEN_SECONDS
) -> str | None:
    """Return a header the platform tools of a turn without a client can use.

    Background work can run for hours, and the web app's session token of the message
    that started it lives for minutes, so the wake turn signs a new one for the account.

    Args:
        username: The account the chat's turn ran for.
        authorization: The bearer header of the message that started the work.
        link_id: The Mac link that sent the message, or ``None`` for the web app.
        seconds: How long a new token is valid.

    Returns:
        A new session header, or ``authorization`` when it is a personal access token.
    """
    token = (authorization or "").removeprefix("Bearer ").strip()
    if is_api_token(token) or settings.backend_auth_secret is None:
        return authorization
    secret = settings.backend_auth_secret.get_secret_value()
    return f"Bearer {session_token(username, secret, seconds=seconds, link_id=link_id)}"


async def _followed_by_schedule(
    events: AsyncIterator[dict[str, Any]], on_event: OnEvent, cents: Callable[[float], float], turn_context: TurnContext
) -> AsyncIterator[dict[str, Any]]:
    """Show a scheduled turn's events to its run, and its cost also when the turn stops early.

    Args:
        events: The turn's events.
        on_event: Gets each event.
        cents: Tells what the turn cost so far, from the dollars that a host CLI reported.
        turn_context: The turn's task.

    Yields:
        The same events.
    """
    cli_cost_usd = 0.0
    try:
        async with contextlib.aclosing(cast(AsyncGenerator[dict[str, Any]], events)) as stream:
            async for event in stream:
                data = event.get("data")
                if event.get("event") == "context_usage" and isinstance(data, dict) and not data.get("parent_id"):
                    cost = data.get("cost_usd")
                    cli_cost_usd = cost if isinstance(cost, int | float) else cli_cost_usd
                on_event(event)
                yield event
    finally:
        try:
            # A stopped turn's last model call reports its usage only when the turn's own task ends.
            # A delete of the chat cancels again at every await, so the wait needs the shield.
            with anyio.CancelScope(shield=True):
                await _stop_for_context(turn_context)
        finally:
            on_event({"event": "turn_stats", "data": {"stats": {"cents": cents(cli_cost_usd)}}})


def create_generalist_agent_router(
    *,
    job_store=None,
    schedule_runner: ChatScheduleRunner | None = None,
    follow_up_runner: PullRequestFollowUpRunner | None = None,
    restart_continuer: RestartContinuer | None = None,
) -> APIRouter:
    """Mount the ``/optimizations/generalist-agent`` SSE + confirm endpoints.

    Args:
        job_store: Optional job-store whose engine backs conversation
            persistence. When ``None``, the SSE endpoint streams without
            writing anything (legacy behavior).
        schedule_runner: Gets this router's turn start, so a scheduled turn runs as a user's turn does.
        follow_up_runner: Gets this router's turn start, so a follow-up turn
            runs, is billed and is stored as a user's turn.
        restart_continuer: Notes the running CLI turns, and gets this router's
            turn start for the turns that an app restart cut.

    Returns:
        A configured :class:`APIRouter` with the generalist-agent endpoints attached.
    """
    router = APIRouter()

    # The shared DB engine backs cross-replica approval handoff: a confirm
    # that lands on a replica that doesn't hold the stream's in-process future
    # persists the decision for the owning replica's poll loop.
    engine = getattr(job_store, "engine", None) if job_store is not None else None
    if engine is not None:
        get_approval_registry().bind_engine(engine)
        get_steer_store().bind_engine(engine)
        # The Mac app's stop route stops a subagent in process, so the database read each second is waste.
        if not settings.local_mode:
            get_pi_subagent_stops().bind_engine(engine)
        else:
            engine_tools.configure(
                engine, lambda name: _wake_authorization(name, None, seconds=engine_tools.AUTHORIZATION_SECONDS)
            )

    async def _turn_model_config(
        username: str,
        model: str | None,
        reasoning_effort: str | None,
        fast_mode: bool,
        ultrafast_mode: bool = False,
    ) -> ModelConfig:
        """Resolve the model config of a chat turn or a compaction.

        Args:
            username: The caller.
            model: The composer's model pick, or ``None``.
            reasoning_effort: The composer's effort pick, or ``None``.
            fast_mode: The composer's fast-mode switch.
            ultrafast_mode: The composer's Ultrafast choice.

        Returns:
            The routed model config, with effort and the speed tier applied.

        Raises:
            DomainError: When a host CLI pick comes outside the Mac app.
        """
        _, config = await _turn_model_configs(username, model, reasoning_effort, fast_mode, ultrafast_mode)
        return config

    async def _turn_model_configs(
        username: str,
        model: str | None,
        reasoning_effort: str | None,
        fast_mode: bool,
        ultrafast_mode: bool = False,
    ) -> tuple[ModelConfig, ModelConfig]:
        """Resolve a chat turn's model config at the standard tier and at the picked speed tier.

        Args:
            username: The caller.
            model: The composer's model pick, or ``None``.
            reasoning_effort: The composer's effort pick, or ``None``.
            fast_mode: The composer's fast-mode switch.
            ultrafast_mode: The composer's Ultrafast choice.

        Returns:
            The routed config with effort at the standard tier, and the same
            config with the picked speed tier applied.

        Raises:
            DomainError: When a host CLI pick comes outside the Mac app.
        """
        if is_host_cli_model(model):
            # The user's own CLI runs the turn (SKY-1286); only the Mac app has one.
            if not settings.local_mode:
                raise DomainError("models.unknown_model", status=422)
            # The CLI checks the effort itself; the hosted catalog does not list its models.
            cli_config = ModelConfig(
                name=str(model).strip(), extra={"reasoning_effort": reasoning_effort} if reasoning_effort else {}
            )
            return cli_config, cli_config
        picked = await asyncio.to_thread(engine_agent_model, job_store, username, model)
        # A cold model catalog builds on the calling thread, so the catalog
        # reads below run off the event loop (SKY-603).
        model_config = await asyncio.to_thread(
            route_local_byok_model, picked, job_store=job_store, username=username
        ) or await asyncio.to_thread(route_agent_model, picked)
        # Only Codex has ``persistent``, so a hosted model runs it at its top level.
        wanted = "max" if reasoning_effort == "persistent" else reasoning_effort
        effort = await asyncio.to_thread(effective_reasoning_effort, model_config.name, wanted)
        if effort:
            model_config = model_config.model_copy(update={"extra": {**model_config.extra, "reasoning_effort": effort}})
        return model_config, await asyncio.to_thread(with_fast_mode, model_config, fast_mode, ultrafast_mode)

    async def _save_compaction_safely(
        conversation_id: str,
        anchor_id: int | None,
        entry: dict[str, Any],
        username: str,
        by_text: tuple[str, int | None, int | None, int, int] | None = None,
        away: bool = False,
    ) -> None:
        """Store a compaction entry off the event loop; log and go on when the write fails.

        Waits for the write also when the stream is cancelled, so a stop just
        after the summary keeps it.

        Args:
            conversation_id: The saved conversation.
            anchor_id: The id of the first kept user message; ``None`` when the
                client did not send it, so the row is found by ``by_text``.
            entry: The compaction entry.
            username: The caller.
            by_text: The ``_anchor_by_text`` lookup for a message with no id.
            away: Whether Skynet started the turn by itself.
        """
        try:
            await _finish_in_thread(
                _save_compaction, job_store, conversation_id, username, anchor_id, entry, by_text, away
            )
        except Exception:
            logger.exception("Failed to save the chat compaction")

    async def _save_side_cents_safely(
        conversation_id: str | None, result: dict[str, Any], username: str, message_id: int | None = None
    ) -> None:
        """Store the cost of a summary call that stored no compaction; log and go on when the write fails.

        Waits for the write also when the stream is cancelled, so a stopped
        turn keeps the cost in /session.

        Args:
            conversation_id: The saved conversation, or ``None`` for an unsaved chat.
            result: The ``_compaction_events`` result; only ``lost_cents`` is read.
            username: The caller.
            message_id: The message to store the cost on; ``None`` picks the latest message.
        """
        cents = result.get("lost_cents")
        if not cents or not conversation_id or job_store is None:
            return
        try:
            await _finish_in_thread(_add_side_cents, job_store, conversation_id, username, cents, message_id)
        except Exception:
            logger.exception("Failed to save the summary call's cost")

    @router.post(
        "/optimizations/generalist-agent",
        summary="Stream generalist-agent events for one user turn",
    )
    async def generalist_agent(
        req: GeneralistAgentRequest,
        current_user: AuthenticatedUserDep,
        authorization: str | None = Header(default=None),
    ) -> Response:
        """Stream the generalist agent's reasoning, tool calls, and reply as SSE.

        Event types: ``conversation_meta`` (only when persistence is on),
        ``reasoning_patch``, ``tool_start``, ``tool_end``, ``status_patch``,
        ``pending_approval``, ``approval_resolved``, ``message_patch``,
        ``message_reset``, ``media_notice`` (the attached files the model cannot
        view), ``account_switched`` (the turn moved to another CLI account that
        has quota), ``done``, ``error``.

        A request that repeats the ``client_turn_id`` of an earlier one starts no turn and
        costs nothing. The answer depends on the first turn:

        * It runs and writes its events (``detach``): the same stream as
          ``GET /optimizations/generalist-agent/turns/{turn_id}/events``, from the first event.
        * Else: a JSON object ``{"conversation_id": "...", "turn_id": "...", "state": "..."}``.
          ``state`` is ``finished``, or ``running`` for a turn whose events nobody can follow.
          The client loads the conversation, which holds the reply of a finished turn.

        A client tells the two apart by ``Content-Type``. When the first request failed before its
        turn ran, the repeated one starts the turn.

        Args:
            req: Request body with user message, chat history, wizard
                snapshot, trust mode, and optional ``conversation_id``.
            current_user: The authenticated caller. Required — the route 401s
                before any streaming or LLM work when auth is missing/invalid,
                and persisted conversations are attributed to this user.
            authorization: Caller's bearer token, forwarded into the agent's
                MCP session so its tool calls authenticate against
                ``get_authenticated_user`` on the same FastAPI app.

        Returns:
            Server-Sent Events, or the JSON object above.
        """
        send_id = req.client_turn_id
        if send_id is None or engine is None or not req.persist:
            return await _answer(req, current_user, authorization)
        new_chat = req.conversation_id is None
        while True:
            # Before the balance check, so the answer to a repeated send does not depend on what is left.
            first = await asyncio.to_thread(_first_send, engine, req.conversation_id, send_id, current_user.username)
            if first is not None and first.turn_id is not None:
                answer = await _joined(engine, first, send_id, current_user.username)
                if isinstance(answer, Response):
                    return answer
                first = answer
            if first is not None and req.conversation_id is None:
                # The first send created its chat and failed.
                req = req.model_copy(update={"conversation_id": first.conversation_id})
            # An equal send can store its message after the look. Then the next look finds it.
            with contextlib.suppress(_RepeatedSendError):
                return await _answer(req, current_user, authorization, new_chat=new_chat)

    async def _joined(engine: Engine, first: _FirstSend, client_turn_id: str, username: str) -> Response | _FirstSend:
        """Answer a repeated send with its first turn.

        Args:
            engine: The chat database.
            first: The first turn.
            client_turn_id: The send's id.
            username: The caller.

        Returns:
            The response, or what the first send left when it failed before its turn ran.
        """
        # The turn stores its message some time before it has a log.
        looks_until = time.monotonic() + _FIRST_TURN_SECONDS
        while first.runs and first.logs:
            if (response := await join_running_turn(str(first.turn_id))) is not None:
                return response
            if time.monotonic() > looks_until:
                break
            await asyncio.sleep(_FIRST_TURN_LOOK_SECONDS)
            again = await asyncio.to_thread(_first_send, engine, first.conversation_id, client_turn_id, username)
            if again is None or again.turn_id is None:
                return again or first
            first = again
        state = "running" if first.runs else "finished"
        return JSONResponse({"conversation_id": first.conversation_id, "turn_id": first.turn_id, "state": state})

    async def _answer(
        req: GeneralistAgentRequest,
        current_user: AuthenticatedUser,
        authorization: str | None,
        *,
        new_chat: bool = False,
    ) -> StreamingResponse:
        """Start a user's turn and stream it.

        Args:
            req: The request of :func:`generalist_agent`.
            current_user: The authenticated caller.
            authorization: The caller's bearer token.
            new_chat: Whether the client sent a new chat, also when an earlier try already made it.

        Returns:
            The stream.
        """
        # A message without the setting, as of an old window, must not store the default as the user's "off".
        if settings.local_mode and "command_sandbox" in req.model_fields_set:
            await asyncio.to_thread(command_sandbox.remember, req.command_sandbox)
        # A turn of a new chat takes its lock in _start_turn, as soon as the chat has an id.
        held: list[asyncio.Lock] = []
        try:
            if settings.local_mode and req.persist and req.conversation_id:
                order = _turn_order_lock(req.conversation_id)
                await _acquire_turn_order(order, req.conversation_id)
                held.append(order)
                left = await asyncio.to_thread(_left_account_provider, req)
                # The old account's reply is a turn of its own, with its own row, limit and account lock. An
                # update refuses this message at once, so it waits for nothing.
                while (
                    left is not None
                    and not cli_busy.is_updating(left)
                    and await begins_own_turn(_cli_session_id(req.conversation_id))
                ):
                    held.pop().release()
                    await asyncio.sleep(0)
                    await _acquire_turn_order(order, req.conversation_id)
                    held.append(order)
                if left is None and _cli_began_a_turn(req.conversation_id):
                    # That turn began before this message, so its wake turn stores its rows first.
                    held.pop().release()
                    await asyncio.sleep(0)
                    await _acquire_turn_order(order, req.conversation_id)
                    held.append(order)
                elif left is not None and job_store is not None:
                    history = await asyncio.to_thread(
                        _with_wake_replies, job_store, req.conversation_id, req.chat_history
                    )
                    req = req.model_copy(update={"chat_history": history})
            response = await _start_turn(req, current_user, authorization, held, new_chat=new_chat)
            if held and not is_host_cli_model(req.model):
                # Only a CLI can begin a turn by itself, so only a CLI turn holds the chat until it ends.
                # The start forgets the CLI session, so the next CLI turn waits for it.
                held.pop().release()
        except BaseException:
            for lock in held:
                lock.release()
            raise
        for lock in held:
            response.then(lock.release)
        if uses_turn_log(req.detach) and response.turn_id is not None:
            return _detach(response, response.turn_id)
        return response

    async def _start_turn(
        req: GeneralistAgentRequest,
        current_user: AuthenticatedUser,
        authorization: str | None,
        held: list[asyncio.Lock],
        schedule: ScheduledTurn | None = None,
        *,
        follow_up: FollowedPull | None = None,
        away: bool = False,
        chained: bool = False,
        new_chat: bool = False,
    ) -> _TurnStreamingResponse:
        """Store a turn's user row and build the response that streams the turn.

        Args:
            req: The request of :func:`generalist_agent`.
            current_user: The authenticated caller.
            authorization: The caller's bearer token.
            held: The turn-order locks that the caller frees when the turn ends. A CLI turn that
                creates its chat adds the new chat's lock.
            schedule: The scheduled run that starts the turn, when no user message does.
            follow_up: The pull request whose events started the turn, when no message did.
            away: Whether Skynet starts the turn by itself, for the results of late subagents.
            chained: Whether a turn that Skynet started by itself started all of these subagents.
            new_chat: As in :func:`_answer`.

        Returns:
            The response. The turn runs while its body is read.
        """

        def _wake_starter(conversation_id: str) -> Callable[[], asyncio.Task[None]]:
            """Bind the start of the turn that streams what the chat's kept CLI began by itself.

            Claude Code ends a turn while its background subagents run, and begins a new turn by
            itself when they end. That turn is stored as this chat's next reply, as in Claude Code.

            Args:
                conversation_id: The stored chat.

            Returns:
                The callback the kept CLI calls when it begins a turn by itself. It returns the turn's task.
            """
            wake_req = req.model_copy(
                update={
                    "user_message": _WAKE_MARK,
                    "conversation_id": conversation_id,
                    "chat_history": [],
                    # Both belong to the user's own message.
                    "client_turn_id": None,
                    "history": None,
                    "media_ids": [],
                    "model_tags": [],
                    "model_parts": [],
                    "regenerate": False,
                    "edit_user_text": None,
                    # The chat can have switched since; its own record decides.
                    "cli_account": None,
                    # So does the setting for suggestions: the last message decides.
                    "prompt_suggestions": None,
                }
            )

            async def run() -> None:
                """Run the wake turn and store its reply, after the chat's running turn ends.

                It stores nothing when another turn already took what the CLI began.
                """
                try:
                    resolved = registry.resolve(req.model)
                    if resolved is not None:
                        # An update refuses turns, and nothing would start this one again. It waits before the
                        # lock, so a message sent meanwhile still gets its refusal at once.
                        await cli_busy.wait_for_update(resolved[0].provider_id)
                    async with _turn_order_lock(conversation_id):
                        if not _cli_began_a_turn(conversation_id):
                            return
                        try:
                            response = await _start_turn(
                                # Stop finds the turn by this key, also after a reload.
                                wake_req.model_copy(update={"steer_key": uuid4().hex}),
                                current_user,
                                _wake_authorization(current_user.username, authorization, current_user.link_id),
                                [],
                            )
                        except BaseException:
                            # The start can fail after it stores the hidden row, and no stream then removes it.
                            await _finish_in_thread(_delete_unanswered_wake, job_store, conversation_id)
                            raise
                        # No client started this turn, so a client joins its log, and the app's end stops it.
                        response.turn_end.detached = True
                        await _run_detached(response, TurnLog(response.turn_id or uuid4().hex))
                except Exception:
                    logger.exception("The background work's reply failed")
                # A turn that stored its reply took the held answer. A failed one leaves it.
                await tell_held_answer_without_work(conversation_id)

            def start() -> asyncio.Task[None]:
                """Start the wake turn on the event loop.

                Returns:
                    Its task.
                """
                task = asyncio.get_running_loop().create_task(run())
                _WAKE_TASKS.add(task)
                task.add_done_callback(_WAKE_TASKS.discard)
                return task

            return start

        async def _wake_with_results(conversation_id: str, engine: Engine, order: asyncio.Lock) -> None:
            """Run one turn for every subagent result that the main agent did not get.

            Args:
                conversation_id: The stored chat.
                engine: The chat database.
                order: The chat's turn order, held. It is freed as after a message.
            """
            held = [order]
            try:
                _, ends = await asyncio.to_thread(
                    _chat_helpers, engine, conversation_id, current_user.username, away=True
                )
                pending = {end.call_id for end in ends if end.state != "stopped"}
                if not pending:
                    # The turn that ran meanwhile took the results, or the user stopped the subagents.
                    return
                history, summary = await asyncio.to_thread(
                    _stored_history, engine, conversation_id, current_user.username
                )
                # Checked after the history is read, so the turn reads no text that the check did not see.
                permit = await asyncio.to_thread(wake_permit, engine, conversation_id, current_user.username, pending)
                if permit == "paused":
                    await asyncio.to_thread(show_paused, engine, conversation_id)
                if permit in ("paused", "refused"):
                    # The results stay unread, so the user's next message brings them.
                    return
                wake_req = req.model_copy(
                    update={
                        "user_message": _WAKE_MARK,
                        "conversation_id": conversation_id,
                        "chat_history": history,
                        "compaction_summary": summary,
                        # No client asked for this turn, so nobody follows it.
                        "detach": False,
                        "client_turn_id": None,
                        "history": None,
                        "media_ids": [],
                        "model_tags": [],
                        "model_parts": [],
                        "regenerate": False,
                        "edit_user_text": None,
                        # The chat can have switched since; its own record decides.
                        "cli_account": None,
                        # So does the setting for suggestions: the last message decides.
                        "prompt_suggestions": None,
                    }
                )
                try:
                    response = await _start_turn(
                        wake_req,
                        current_user,
                        _wake_authorization(current_user.username, authorization, current_user.link_id),
                        [],
                        away=True,
                        chained=permit == "chained",
                    )
                except _ChatWorksError:
                    raise
                except DomainError as exc:
                    if exc.code == "agent.schedule.running":
                        # The scheduled run holds the chat, and it refused before the hidden row was stored.
                        raise _ChatWorksError from exc
                    await _finish_in_thread(_delete_unanswered_wake, job_store, conversation_id)
                    raise
                except BaseException:
                    # The start can fail after it stores the hidden row, and no stream then removes it.
                    await _finish_in_thread(_delete_unanswered_wake, job_store, conversation_id)
                    raise
                if not is_host_cli_model(req.model):
                    # As for a message: only a CLI turn holds the chat until it ends.
                    held.pop().release()
                try:
                    with stoppable_turn(conversation_id, response.turn_end):
                        async for _ in response.body_iterator:
                            pass
                finally:
                    await response.close()
            finally:
                for lock in held:
                    lock.release()

        # The kept CLI began this turn by itself. Nobody sent it, so the user follows its log to answer its cards.
        woken = req.user_message == _WAKE_MARK and not away
        logged = uses_turn_log(req.detach) or woken
        sandbox: bool | None = req.command_sandbox
        if settings.local_mode and (schedule is not None or req.user_message == _WAKE_MARK):
            # No window sent this turn's request, so it holds no setting, or the one of hours ago.
            sandbox = await asyncio.to_thread(command_sandbox.remembered)

        saved_times: dict[str, str | None] = {}

        def _setup_turn() -> tuple[str | None, str | None, int | None, dict[str, str], tuple[str, int] | None]:
            """Persist the user turn off the event loop.

            Runs the blocking conversation upsert and user-message insert in a
            worker thread so the single event loop is not stalled before the SSE
            stream starts. Auth is already enforced by the route dependency, so
            the turn is always attributed to ``current_user``. A conversation
            ``DomainError`` (403/404), the storage quota ``DomainError`` (409),
            the ``agent.media.changed`` ``DomainError`` (409), the attachment
            404 ``HTTPException`` and a repeated send propagate.

            Returns:
                ``(conversation_id, title, user_message_id, held, keep)``. ``held`` maps
                each attached file id to the id that the chat stores. ``keep`` is the
                host CLI session index of the turns that a rewind keeps, or ``None``.
                All ``None`` and an empty map when persistence is off (no ``job_store``
                or ``persist`` is False) or failed non-fatally.
            """
            if job_store is None or not req.persist:
                return None, None, None, {}, None
            new_id = _new_chat_id(current_user.username, req.client_turn_id) if req.client_turn_id else None
            try:
                # Check the quota for file copies before a new chat is created and
                # before an edit deletes turns, so a refused copy leaves no empty
                # chat and never loses the turns it would replace. A new chat has
                # no id yet, so every file that another chat holds is a copy.
                copied = media_copy_bytes(media, req.conversation_id)
                if copied:
                    enforce_storage_quota(job_store, current_user.username, copied)
                # One transaction holds the new chat, the deleted turns and the
                # new turn. A file deleted before the attach locks it fails the
                # send and rolls back all of them. The quota measure above
                # sweeps in its own transaction, so it must run before this one.
                with Session(job_store.engine) as session:
                    # Locked, so no end of background work lands unseen between this read and the write.
                    before = session.scalar(
                        select(AgentConversationModel.updated_at)
                        .where(AgentConversationModel.id == req.conversation_id)
                        .with_for_update(key_share=True)
                    )
                    # The lock above holds an equal send back until this one is stored.
                    earlier = (
                        _stored_send(session, req.conversation_id or new_id, req.client_turn_id)
                        if req.client_turn_id
                        else None
                    )
                    if earlier is not None and not _never_ran(earlier):
                        raise _RepeatedSendError
                    cid, ttl = _ensure_conversation(
                        job_store,
                        req.conversation_id,
                        current_user.username,
                        req.user_message,
                        media[0].filename if media else "",
                        session=session,
                        workspace=req.workspace,
                        schedule_title=schedule.run.title if schedule else None,
                        environment_id=req.environment_id,
                        extra_repositories=req.extra_repositories,
                        by_user=follow_up is None,
                        new_id=new_id,
                    )
                    # A scheduled turn runs without code mode, so it leaves a new chat's mode open.
                    if schedule is None and not is_host_cli_model(req.model):
                        req.code_mode = _chat_code_mode(session, cid, req.code_mode)
                    carried = None
                    # A wake turn sends no history: its CLI session holds the chat.
                    guarded = schedule is None and follow_up is None and req.user_message != _WAKE_MARK
                    seen = req.seen_message_id
                    # Before the discard, so an edit never deletes a run that the user did not see.
                    if guarded and seen is not None and misses_scheduled_turn(session, cid, seen):
                        raise DomainError("agent.schedule.running", status=409)
                    # The discard deletes the rows, so the steers are read first.
                    steers = (
                        {
                            m.id
                            for m in session.query(AgentMessageModel)
                            .filter(AgentMessageModel.conversation_id == cid)
                            .all()
                            if is_steer(m)
                        }
                        if _rewinds(req)
                        else set()
                    )
                    if earlier is not None:
                        # The send failed after it had replaced the old turns, so only its own message goes.
                        carried = (earlier.router_metadata or {}).get("compaction")
                        session.delete(earlier)
                        session.flush()
                    elif req.edit_user_text is not None:
                        found, carried = _discard_from_user_turn(
                            job_store, cid, req.edit_user_text, req.edit_user_occurrence, session=session
                        )
                        # A retry of an edit the server saved, but whose
                        # conversation_meta never reached the client, finds no old
                        # turn. Replace the saved edit only when it is the latest
                        # turn, so a missing target never deletes another turn.
                        if not found and req.regenerate:
                            carried = _discard_latest_turn(
                                job_store,
                                cid,
                                only_if_text=req.user_message,
                                only_if_media=[row.id for row in media],
                                session=session,
                            )
                    elif req.regenerate:
                        # A retry of a send refused before it was stored also
                        # sends regenerate; the text and file check keeps the previous turn.
                        carried = _discard_latest_turn(
                            job_store,
                            cid,
                            only_if_text=req.user_message,
                            only_if_media=[row.id for row in media],
                            session=session,
                        )
                    known = {turn.id for turn in req.chat_history}
                    if schedule is not None and misses_newest_turn(session, cid, known):
                        raise DomainError(BUSY_CODE, status=409)
                    # The runner keeps the events, and the next sweep reads the chat again.
                    if follow_up is not None and misses_newest_turn(session, cid, known):
                        raise DomainError("agent.follow_up.busy", status=409)
                    # An older client sends only its cut history, so its check follows the discard. The
                    # summary of a replaced message covers every run before that message.
                    if guarded and seen is None and carried is None and req.history is None:
                        shown = max((turn.id or 0 for turn in req.chat_history), default=0)
                        if misses_scheduled_turn(session, cid, shown):
                            raise DomainError("agent.schedule.running", status=409)
                    keep = None
                    if _rewinds(req):
                        # Also when no stored turn matched: the client cut the history that the model reads.
                        mark_rewound(session, cid)
                        # T3 counts provider turns: the CLI drops what came after the last kept
                        # turn's own session index, not one turn per shown user message.
                        kept = (
                            session.query(AgentMessageModel)
                            .filter(AgentMessageModel.conversation_id == cid)
                            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
                            .all()
                        )
                        keep = kept_session_index(kept, not steers <= {m.id for m in kept})
                        # T3's CommandPolicy.ensureRollback refuses before the edit deletes any stored turn: the
                        # refusal rolls back this transaction. The claim checked the caller's access, so the chat id
                        # names the caller's own chat folder.
                        if req.conversation_id and rollback_refused(
                            req.model, local_workspace(req.conversation_id) / CLI_SESSION_FILE, keep
                        ):
                            raise DomainError("agent.cli.rollback_unavailable", status=422)
                    user_message_id = _persist_user_turn(
                        job_store,
                        cid,
                        req.user_message,
                        compaction=carried,
                        media=media,
                        cards=req.media_cards,
                        replaced=req.edit_user_text is not None or req.regenerate,
                        copy_bytes=copied,
                        model_tags=model_tags,
                        scheduled={"id": schedule.run.schedule_id, "title": schedule.run.title} if schedule else None,
                        model_parts=req.model_parts,
                        author=current_user.username,
                        chained=chained,
                        client_turn_id=req.client_turn_id,
                        steer_key=req.steer_key if logged else None,
                        session=session,
                    )
                    if req.history is not None:
                        # With the new message, as a summary can be on it. The message itself is no history.
                        turns, req.compaction_summary = stored_window(session, cid)
                        req.chat_history = [ChatTurn(**turn) for turn in turns if turn["id"] != user_message_id]
                    # The turn names the chat's own copy of each file, in the
                    # order of ``media``.
                    stored = session.get(AgentMessageModel, user_message_id).router_metadata or {}
                    held = {row.id: item["id"] for row, item in zip(media, stored.get("media", []), strict=True)}
                    chat = session.get(AgentConversationModel, cid)
                    after = chat.updated_at if chat else None
                    session.commit()
                if after:
                    saved_times.update(_saved_times(before, after))
            except (DomainError, HTTPException, _RepeatedSendError):
                raise
            except Exception as error:
                if req.client_turn_id and isinstance(error, IntegrityError):
                    with Session(job_store.engine) as session:
                        if _stored_send(session, req.conversation_id or new_id, req.client_turn_id) is not None:
                            raise _RepeatedSendError from error
                logger.exception("Failed to persist user turn")
                if req.client_turn_id or req.history is not None:
                    # Nothing would stop a second turn for this send, and its stored history is not there.
                    raise HTTPException(status_code=503, detail="The message was not saved. Send it again.") from error
                return None, None, None, {}, None
            return cid, ttl, user_message_id, held, keep

        cli_turn = is_host_cli_model(req.model)
        own_key = is_hosted_key_pick(req.model)
        if not cli_turn and not own_key:
            # A host CLI turn spends no Skynet credit, so it needs no balance. A turn on a saved key needs
            # one only for its sandbox, which is checked below.
            await asyncio.to_thread(
                enforce_llm_balance,
                job_store,
                current_user.username,
                spent_cents=late_cents(current_user.username),
            )
        claim = await asyncio.to_thread(
            _turn_owner,
            job_store,
            req.conversation_id if req.persist else None,
            current_user.username,
            bool(req.media_ids),
            req.edit_user_text is not None or req.regenerate,
            None if schedule or follow_up or req.user_message == _WAKE_MARK else req.trust_mode,
            schedule is not None,
            away and not is_host_cli_model(req.model),
            alone=follow_up is not None,
        )
        if away and claim.overlaps:
            await _finish_in_thread(_release_turn_claim, job_store, req.conversation_id, claim)
            raise _ChatWorksError
        owner = claim.owner
        # The claim's ``working`` mark keeps an ownership transfer out until the
        # persistence wrapper takes it over; a turn that stops before then puts it
        # back, here or in the response when the stream never starts.
        user_message_id: int | None = None
        try:
            # An editor's turn gets no tool that reaches the owner's command box, repository binding, folder,
            # files, saved secrets or connectors: the chat's runner is keyed by the chat, not by the caller.
            guest = owner != current_user.username

            wizard_state: WizardState = {**req.wizard_state}  # type: ignore[typeddict-item]
            standard_config, model_config = await _turn_model_configs(
                current_user.username, req.model, req.reasoning_effort, req.fast_mode, req.ultrafast_mode
            )
            window, max_output = await asyncio.to_thread(_turn_limits, engine, current_user.username, model_config)
            # The account of a message belongs to the CLI of its model.
            turn_cli = (req.model or "").partition("/")[0]
            account_picks = {**req.subagent_accounts, turn_cli: req.cli_account}
            subagent_catalog = await _turn_subagent_catalog(
                model_config,
                engine,
                current_user.username,
                # The same gate as run_generalist_agent's subagent tool. A host CLI turn gets the
                # tool too: its subagents run on the picker's models, host CLIs included.
                wizard_state.get("wizard_screen") is None,
                tagged=[tag.value for tag in req.model_tags],
                chat_folder=local_workspace(req.conversation_id)
                if settings.local_mode and req.conversation_id
                else None,
                picks=account_picks,
            )
            # An editor's turn in a shared chat keeps the editor's own instructions out of the owner's chat.
            custom_instructions = (
                await asyncio.to_thread(load_agent_instructions, engine, current_user.username)
                if engine is not None and not guest
                else ""
            )
            usage_sink: list = []
            used_keys = {_own_key_of(model_config)} if own_key else set()

            async def subagent_config(catalog: SubagentCatalog, model: str, effort: str | None) -> ModelConfig:
                """Route a subagent's pick, and note its key before its first event.

                The model clients cannot tell the keys: the ones of a late subagent leave the turn with the reply.

                Args:
                    catalog: The subagent catalogue.
                    model: The subagent's model.
                    effort: The subagent's effort, or ``None`` for the model's default.

                Returns:
                    The subagent's model config.
                """
                config = await _subagent_config(
                    partial(_turn_model_config, current_user.username),
                    model_config,
                    standard_config,
                    catalog,
                    model,
                    effort,
                )
                if own_key:
                    used_keys.add(_own_key_of(config))
                return config

            def subagent_balance(held_cents: int) -> None:
                """Refuse a subagent when the balance, less the turn's spend and held headroom, is below the minimum.

                Args:
                    held_cents: The headroom that the turn's running subagents hold.

                Raises:
                    SubagentPickError: When the rest is below the minimum.
                """
                # The turn checks the balance once and bills at its end, so each
                # managed subagent checks again with the turn's spend so far.
                try:
                    # The subagents of earlier replies bill at their own end, so this turn's spend leaves them out.
                    late = late_cents(current_user.username, hold=max(1, settings.interactive_min_balance_cents))
                    # The calls on the user's own keys charge no wallet.
                    by_source = _lms_by_source(usage_sink, metering_token_source(model_config))
                    spent = estimate_run_cents(by_source.get(TOKEN_SOURCE_MANAGED, []))
                    enforce_llm_balance(
                        job_store,
                        current_user.username,
                        spent_cents=spent + held_cents + late,
                    )
                except DomainError as error:
                    raise SubagentPickError(
                        "The balance is too low to start another subagent in this turn. Do the task yourself."
                    ) from error

            # Each running subagent holds the minimum turn balance, as the turn itself needs it to start.
            headroom = SubagentHeadroom(subagent_balance, max(1, settings.interactive_min_balance_cents))

            def subagent_routing(catalog: SubagentCatalog) -> SubagentRouting:
                """Route the subagents of this turn on one catalogue.

                Args:
                    catalog: The subagent catalogue.

                Returns:
                    The routing.
                """
                return SubagentRouting(
                    catalog=catalog,
                    route=partial(subagent_config, catalog),
                    hold=partial(_subagent_hold, headroom),
                    accounts=req.subagent_accounts,
                )

            async def refreshed_subagents() -> SubagentRouting:
                """Route a subagent on the model picker's models as they are now.

                Returns:
                    The routing on the current catalogue.

                Raises:
                    SubagentPickError: When the models cannot be read.
                """
                try:
                    # The subagent's own rule: on the turn's own CLI the record of the stored chat, which a new
                    # chat has only since this turn began, else the pick.
                    catalog = await _subagent_catalog(
                        model_config,
                        engine,
                        current_user.username,
                        chat_folder=local_workspace(feedback_target.conversation_id) if feedback_target else None,
                        picks={**account_picks, turn_cli: None} if feedback_target else account_picks,
                    )
                except Exception as error:
                    logger.warning("Could not read the model picker's models for a subagent", exc_info=True)
                    raise SubagentPickError(
                        "Could not read the model picker's models. Try again, or do the task yourself."
                    ) from error
                return subagent_routing(catalog)

            model_tags = [tag.model_dump(mode="json", exclude_none=True) for tag in req.model_tags]
            subagents = None
            if subagent_catalog is not None:
                subagents = subagent_routing(subagent_catalog)
                if settings.local_mode and engine is not None:
                    # The Mac app's picker can change during a turn: each subagent call reads it again.
                    subagents = dataclasses.replace(subagents, refresh=refreshed_subagents)
            if req.media_ids and engine is None:
                raise HTTPException(status_code=503, detail="Chat media storage is not available.")
            media = (
                await asyncio.to_thread(load_owned_media, engine, current_user.username, req.media_ids)
                if req.media_ids
                else []
            )
            # A host CLI reads every attached file from disk, so no file is a reference it cannot see.
            image_rows, media_references = (
                ([], []) if cli_turn else _split_media(media, await asyncio.to_thread(_sees_images, model_config))
            )
            images = await asyncio.to_thread(_image_data_uris, engine, image_rows) if image_rows else []
            cli_settings = await asyncio.to_thread(_cli_settings, engine, req, media) if cli_turn else None
            if own_key and not guest and await asyncio.to_thread(_needs_sandbox, job_store, req, wizard_state, media):
                await asyncio.to_thread(
                    enforce_llm_balance,
                    job_store,
                    current_user.username,
                    spent_cents=late_cents(current_user.username),
                )
            # Model routing can refuse the turn with a 4xx. Store nothing before it
            # passes: the client gets no conversation_meta for a refused turn and
            # would resend it as a new edit.
            # A CLI rewind waits for a turn of the chat that still stops, so its refusal reads the session
            # that turn writes, before the edit deletes any stored turn.
            store_lock = (
                chat_lock(local_workspace(req.conversation_id) / CLI_SESSION_FILE)
                if cli_turn and _rewinds(req) and req.persist and req.conversation_id and settings.local_mode
                else contextlib.nullcontext()
            )
            async with store_lock:
                conversation_id, title, user_message_id, held_media, keep = await asyncio.to_thread(_setup_turn)
            if conversation_id and req.conversation_id and schedule is None and follow_up is None and not away:
                # Who writes in the chat saw what it told. After the message is stored, as ``_settled`` needs it, and
                # before the turn runs, so its own items stay unread.
                await asyncio.to_thread(read_chat_notices, current_user.username, conversation_id)
            if uses_turn_log(req.detach) and user_message_id is not None:
                # The turn can outlive the caller's token. A turn that is not stored ends with its client.
                authorization = _wake_authorization(
                    current_user.username, authorization, current_user.link_id, _DETACHED_TOKEN_SECONDS
                )
            if (
                settings.local_mode
                and conversation_id
                and schedule is None
                and req.user_message != _WAKE_MARK
                and not guest
                and not chat_deleted(conversation_id)
            ):
                # Only the app's window holds the picks, and it can be closed when a scheduled run starts.
                await asyncio.to_thread(
                    cli_accounts.keep_picks, req.subagent_accounts, local_workspace(conversation_id)
                )
            late_turn: LateTurn | None = None
            if subagents is not None and conversation_id and engine is not None and _rewinds(req):
                await asyncio.to_thread(forget_deleted_turns, engine, conversation_id)
            # A scheduled run ends with its turn, so it waits for its subagents. A follow-up turn starts none, and
            # its model and rights must not replace those of the owner's latest message.
            if (
                subagents is not None
                and conversation_id
                and engine is not None
                and schedule is None
                and follow_up is None
            ):
                late_turn = LateTurn(conversation_id, current_user.username, owner)
                late_turn.token_source = metering_token_source(model_config)
                late_turn.wake = ResultWake(
                    current_user.username, req.model, partial(_wake_with_results, conversation_id, engine)
                )
                # A result wakes the main agent as the chat's latest message set it: its model, effort and rights.
                for turn in late_turns(conversation_id):
                    if turn.owner == current_user.username:
                        turn.wake = late_turn.wake
                if (conversation_id, current_user.username) in _RESULT_WAKES:
                    _RESULT_WAKES[conversation_id, current_user.username] = late_turn.wake
            if subagents is not None and conversation_id and req.conversation_id:
                # Read after the turn is stored: an edit deletes the subagents of the turns it replaces.
                earlier, ended = await asyncio.to_thread(
                    _chat_helpers, engine, conversation_id, current_user.username, away=away
                )
                # A turn marks the results that it reads, and those of the owner wait for the owner's next turn.
                subagents = dataclasses.replace(subagents, earlier=earlier, notices=ended if follow_up is None else ())
            if cli_turn and conversation_id and not req.conversation_id and settings.local_mode:
                # The kept CLI can begin a turn of its own while this first turn still ends, so the wake turn waits here.
                order = _turn_order_lock(conversation_id)
                await order.acquire()
                held.append(order)
            if not cli_turn and req.persist and req.conversation_id and settings.local_mode:
                # A resumed CLI session holds only the turns that it ran, so a turn on another
                # model, or its edit, leaves it behind the chat; the next CLI turn replays the chat.
                # The forget runs once the turn is stored, so a refused turn keeps the session.
                await forget_cli_session(local_workspace(req.conversation_id) / CLI_SESSION_FILE)
            turn_end = TurnEnd(owner=current_user.username, steer_key=req.steer_key)
            turn_ends: _TurnEnds | None = None
            if cli_settings is not None:
                wakes = bool(conversation_id) and req.persist and settings.local_mode and not guest
                if wakes and conversation_id and job_store is not None:
                    turn_ends = _TurnEnds(job_store.engine, conversation_id, turn_end)
                cli_settings = dataclasses.replace(
                    cli_settings,
                    keep=keep,
                    wake=woken,
                    on_wake=_wake_starter(conversation_id) if wakes and conversation_id else None,
                    on_background_end=turn_ends.record if turn_ends is not None else None,
                    store_image=partial(store_tool_image, job_store, current_user.username, conversation_id)
                    if engine is not None
                    else None,
                )
            if "wizard_screen" not in wizard_state:
                # A plain chat works in its stored environment; the setup screens send their own source.
                # An editor's turn gets no environment: the stored binding is the owner's.
                wizard_state = await asyncio.to_thread(
                    _plain_chat_state, job_store, None if guest else conversation_id, wizard_state
                )
            file_runner, file_tools = (
                (None, []) if guest else await asyncio.to_thread(chat_command_tools, engine, owner, conversation_id)
            )
            if file_runner is None and conversation_id and not settings.local_mode and _repo_checkout(wizard_state):
                # A setup chat's checkout (SKY-945) uses the chat's box with no attached file. The turn takes the
                # same cached runner here, so its shown cost holds the box time it debits.
                file_runner = None if guest else chat_runner(engine, owner, conversation_id)
            if (
                file_runner is None
                and not guest
                and conversation_id
                and not settings.local_mode
                and "wizard_screen" not in wizard_state
                and await asyncio.to_thread(has_skill_files, engine, owner)
            ):
                # The scripts of the owner's skills run in the chat's box too, so the turn charges it (SKY-1404).
                file_runner = chat_runner(engine, owner, conversation_id)
            if isinstance(file_runner, SandboxCommandRunner):
                file_runner.start_turn()
            agent_message = _with_media_references(
                rewrite_paths(req.user_message, held_media), media_references, held_media if file_tools else None
            )
            if not conversation_id:
                await asyncio.to_thread(_release_turn_claim, job_store, req.conversation_id, claim)
        except BaseException:
            if user_message_id is not None:
                await _finish_in_thread(_end_turn_mark, job_store, user_message_id, unstarted=True)
            if claim.beat is not None:
                await _finish_in_thread(_release_turn_claim, job_store, req.conversation_id, claim)
            raise
        # A new chat gets a model title in parallel with the turn. The setup
        # wizard kickoff has no cut title and gets no model title either.
        title_task: asyncio.Future[str] | None = None
        cli_title = False
        # An earlier try can have made the chat. The user can have named it since then.
        named = not (new_chat and title == _derive_title(req.user_message, media[0].filename if media else ""))
        if conversation_id and title and (not req.conversation_id or not named) and schedule is None:
            # A message with only media files gives the model the file name to title.
            first_message = req.user_message if req.user_message.strip() else title
            if cli_settings is not None:
                title_task, on_title = _cli_title_task(job_store, conversation_id, title)
                cli_settings = dataclasses.replace(
                    cli_settings, title_message=_typed_words(first_message) or title, on_title=on_title
                )
                cli_title = True
            else:
                title_task = _start_title_task(
                    job_store, current_user.username, req.model, conversation_id, first_message, title
                )
        auto_review_send = _auto_review_sender(model_config, current_user.username, getattr(job_store, "engine", None))
        compaction_cents: float | None = None
        sandbox_cents = 0
        turn_context = TurnContext()
        sent_state: dict[str, Any] = {}
        steer_ids: dict[str, int] = {}
        # The agent offers its stored-chat tools (scratch files, checkout box, Mac shell and folder, connectors,
        # saved secrets) only with a target, so an editor's turn gets none of them.
        feedback_target = (
            FeedbackTarget(
                engine=engine,
                username=current_user.username,
                conversation_id=conversation_id,
                user_message_id=user_message_id,
            )
            if engine is not None and conversation_id and user_message_id is not None and not guest
            else None
        )

        # The setup screens' chat is not saved, a guest never spends the owner's money, and a host CLI
        # has its own schedules. A schedule would outlive an API token and run with wider rights than it.
        schedule_target = (
            ScheduleTarget(
                engine=engine,
                username=current_user.username,
                conversation_id=conversation_id,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                trust_mode=req.trust_mode,
                locale=req.locale,
                timezone=valid_timezone(schedule.run.timezone if schedule else req.timezone),
                run=schedule.run if schedule else None,
            )
            if engine is not None
            and conversation_id
            and not guest
            and not cli_turn
            and not is_api_token((authorization or "").removeprefix("Bearer ").strip())
            and wizard_state.get("wizard_screen") is None
            else None
        )

        def _store_steer(text: str) -> None:
            """Store a steered user message before the agent reads it.

            The row must exist before the steer reaches the prompt, so a
            ``send_feedback`` call about the steer keys its report on it.

            Args:
                text: The steered text, with the app's marks.
            """
            # Clear the target first: if the store fails, a complaint in the
            # steer must give "not sent", not land on the previous message.
            if feedback_target is not None:
                feedback_target.user_message_id = None
            clean, parts = split_model_text(text)
            message_id = _persist_user_turn(
                job_store,
                cast(str, conversation_id),
                clean,
                steer=True,
                model_parts=parts,
                author=current_user.username,
            )
            steer_ids[clean] = message_id
            if feedback_target is not None:
                feedback_target.user_message_id = message_id

        def _github_token() -> str | None:
            """Load the caller's token for the run's repository host, for the coding agent's reads.

            Returns:
                The token, or ``None`` without a database.

            Raises:
                DomainError: The host is not linked, the link expired, or the host did not answer the
                    token refresh. The texts for the user need to know which.
            """
            if engine is None:
                return None
            provider = str(wizard_state.get("repo_provider") or github.PROVIDER)
            try:
                return connector_secret(ConnectorVault(engine), current_user.username, provider).access_token
            except DomainError as error:
                if (outage := refresh_outage(error)) is not None:
                    raise outage from error
                raise

        async def _turn_source() -> AsyncIterator[dict[str, Any]]:
            """Clear old tool results, then compact, when the prompt nears the context window; then run the turn.

            Yields:
                The compaction events, if any, then the agent's events.
            """
            nonlocal compaction_cents, sent_state
            texts = [*(turn.content for turn in req.chat_history), agent_message]
            *texts, own_text = await asyncio.to_thread(_readable_texts, engine, conversation_id, texts)
            if follow_up is not None:
                # Its quotes are this turn's own, and the follow-up decided what they show.
                own_text = agent_message
            elif schedule is not None or req.user_message == _WAKE_MARK:
                # No user started this turn and it has the owner's tools, so no text of another person may steer it.
                texts = [hide_quotes(text) for text in texts]
            # Other people wrote a quoted text, so a turn that reads one runs no command with a saved variable, also
            # when the user saves the first one while the turn runs. The next turn reads no quote then.
            command_variables = follow_up is None and not any(hide_quotes(text) != text for text in [*texts, own_text])
            shell = file_tools
            if file_runner is not None and shell and not command_variables:
                shell = command_tools(file_runner, variables=False)
            turns = _with_texts(req.chat_history, texts)
            full_history = history_for_agent(turns)
            summary = req.compaction_summary
            history = full_history
            context_state: dict[str, Any] | None = None
            if settings.local_mode and conversation_id and job_store is not None:
                await asyncio.to_thread(_tell_lost_work, job_store.engine, conversation_id, current_user.username)
            todos = (
                await asyncio.to_thread(_last_todos, job_store.engine, conversation_id, current_user.username)
                if conversation_id and job_store is not None
                else None
            )
            last = (
                await asyncio.to_thread(_last_context_state, job_store, conversation_id)
                if conversation_id and job_store is not None
                else None
            )
            if cli_turn:
                # A host CLI compacts its own context and makes no paid summary call here (SKY-1334). Its
                # replay still drops the oldest turns to fit the window the CLI reported last.
                reported = last.get("cli_window") if last and last.get("turn_model") == model_config.name else None
                cli_window = (
                    reported
                    if isinstance(reported, int) and not isinstance(reported, bool)
                    else window or compaction.DEFAULT_CONTEXT_WINDOW
                )
                limits = {"overhead": compaction.UNMEASURED_OVERHEAD_TOKENS, "max_output": max_output}
                history = compaction.clear_tool_results(full_history, req.user_message, summary, cli_window, **limits)
                if conversation_id and job_store is not None:
                    commands = await asyncio.to_thread(
                        _command_results, job_store.engine, conversation_id, current_user.username
                    )
                    history = [
                        {**entry, "commands": commands[turn.id]} if turn.id in commands else entry
                        for turn, entry in zip(req.chat_history, history, strict=True)
                    ]
                fitted = compaction.fit_history(history, req.user_message, summary, cli_window, **limits)
                history = _with_gap_note(history, fitted, summary)
            else:
                # The stored measure counts tokens with the last turn's model; another model's tokenizer and
                # system prompt differ, so a model switch measures again (SKY-1334).
                if last and last.get("turn_model") != model_config.name:
                    last = None
                measured = last.get("system_and_tools") if last else None
                overhead = measured if isinstance(measured, int) else compaction.UNMEASURED_OVERHEAD_TOKENS
                # A new summary changes the messages, so the next call measures the context again.
                context_state = last if last and last.get("summary") == _summary_key(summary) else None
                limits = {"overhead": overhead, "max_output": max_output}
                # A model that no catalog lists (a custom endpoint, or before the catalog loads) still
                # compacts; the event keeps ``window`` None, so the chat shows no percent (SKY-1334).
                compact_window = window or compaction.DEFAULT_CONTEXT_WINDOW
                history = compaction.clear_tool_results(
                    full_history, req.user_message, summary, compact_window, **limits
                )
                tokens = compaction.compared_tokens(history, req.user_message, summary, overhead=overhead, last=last)
                cut = 0
                if compaction.should_compact(tokens, compact_window, max_output):
                    cut = compaction.manual_cut(history, compaction.keep_tokens(compact_window))
                    # A summary that frees almost nothing would run again on every
                    # turn of a small window; fit_history below drops turns instead.
                    if not compaction.shrinks_prompt(history, cut):
                        cut = 0
                if cut > 0:
                    result: dict[str, Any] = {}
                    anchor_id = req.chat_history[cut].id
                    by_text = _anchor_by_text(req.chat_history, cut, user_message_id) if anchor_id is None else None
                    try:
                        async for event in _compaction_events(
                            model_config=model_config,
                            usage_sink=usage_sink,
                            turns=turns[:cut],
                            previous_summary=summary,
                            instructions=None,
                            window=window,
                            compact_window=compact_window,
                            tokens_before=_shown_before(context_state, tokens),
                            kept_history=full_history[cut:],
                            user_message=req.user_message,
                            reason="threshold",
                            result=result,
                            save=(
                                partial(
                                    _save_compaction_safely,
                                    conversation_id,
                                    anchor_id,
                                    username=current_user.username,
                                    by_text=by_text,
                                    away=away,
                                )
                                if conversation_id and job_store is not None
                                else None
                            ),
                            overhead=overhead,
                            max_output=max_output,
                        ):
                            yield event
                    finally:
                        # The turn's stats include a failed call too; the chat counts it from side_cents.
                        compaction_cents = result.get("lost_cents")
                        await _save_side_cents_safely(conversation_id, result, current_user.username, user_message_id)
                    if "summary" in result:
                        compaction_cents = result["entry"]["cents"]
                        summary = result["summary"]
                        context_state = None
                        # The summary frees room, so the kept turns may get their cleared results back.
                        history = compaction.clear_tool_results(
                            full_history[cut:], req.user_message, summary, compact_window, **limits
                        )
                if compaction.should_compact(
                    compaction.context_tokens(history, req.user_message, summary, overhead),
                    compact_window,
                    max_output,
                ):
                    # A failed summary, or one large recent turn, would still
                    # overflow the window; the oldest turns go so the turn can run.
                    history = compaction.fit_history(history, req.user_message, summary, compact_window, **limits)
            # The next turn's compaction check corrects the measured total by how these messages change.
            sent_state = {
                "messages_estimate": compaction.context_tokens(history, req.user_message, summary),
                "summary": _summary_key(summary),
                "turn_model": model_config.name,
            }
            reported: int | None = None
            if media_references:
                reference_ids = [held_media.get(row.id, row.id) for row in media_references]
                yield {"event": "media_notice", "data": {"reference_ids": reference_ids}}
            async for event in run_generalist_agent(
                wizard_state=wizard_state,
                chat_history=compaction.history_with_summary(summary, history),
                user_message=own_text,
                trust_mode=req.trust_mode,
                auth_header=authorization,
                approval_owner=current_user.username,
                locale=req.locale,
                model_config=model_config,
                usage_sink=usage_sink,
                steer_key=req.steer_key,
                github_token=_github_token,
                feedback_target=feedback_target,
                on_steer=_store_steer if conversation_id and job_store is not None else None,
                images=images or None,
                chat_allowed_tools=req.chat_allowed_tools,
                auto_review_send=auto_review_send,
                file_tools=shell or None,
                change_environment=(
                    partial(_change_chat_environment, job_store, conversation_id, current_user.username)
                    if conversation_id and job_store is not None and not guest
                    else None
                ),
                cli_settings=cli_settings,
                context_window=window,
                max_output_tokens=max_output,
                context_state=context_state,
                turn_context=turn_context,
                subagents=subagents,
                code_mode=req.code_mode,
                command_sandbox=sandbox,
                # An editor's turn is stored in the owner's chat too, so its changes have the same record.
                code_journal=CodeState(engine, conversation_id, owner)
                if engine is not None and conversation_id and user_message_id is not None
                else None,
                late=late_turn,
                away=away,
                model_tags=[tag.model_dump(exclude={"at"}, exclude_none=True) for tag in req.model_tags],
                model_parts=req.model_parts,
                schedule=schedule_target,
                custom_instructions=custom_instructions,
                todos=todos,
                todo_counts=(last or {}).get("todo"),
                follow_up=follow_up,
                # The turn's own quotes, and a history that the browser sent for no saved chat, have unknown authors.
                sole_author=partial(_sole_author, engine, conversation_id, current_user.username)
                if engine is not None
                and conversation_id
                and command_variables
                and (req.conversation_id or not (req.chat_history or req.compaction_summary))
                else None,
                command_variables=command_variables,
            ):
                if event.get("event") == "context_usage":
                    reported = _ring_total(event.get("data"))
                if event.get("event") == "context_state" and isinstance(event.get("data"), dict):
                    # A later compaction shows the ring's total as its "before" count (SKY-1355).
                    shown = {"reported_tokens": reported} if reported is not None else {}
                    event = {"event": "context_state", "data": {**event["data"], **sent_state, **shown}}
                yield event

        async def _turn_in_folder() -> AsyncIterator[dict[str, Any]]:
            """Make the chat's worktree when it needs one, then run the turn between two file checkpoints.

            Yields:
                The worktree's progress, then the turn's events; or one error when the worktree cannot be used.
            """
            plain = settings.local_mode and not guest and "wizard_screen" not in wizard_state
            if not plain or not conversation_id or engine is None:
                async for event in _turn_source():
                    yield event
                return
            try:
                async for step in chat_worktrees.prepare(engine, conversation_id, req.user_message):
                    if isinstance(step, Path):
                        wizard_state["repo_path"] = str(step)
                    else:
                        yield {"event": "provider_notice", "data": {"level": "info", "kind": "other", "message": step}}
            except WorktreeError as error:
                if user_message_id is not None:
                    by_user = schedule is None and follow_up is None and req.user_message != _WAKE_MARK
                    if by_user and not _rewinds(req):
                        await _finish_in_thread(
                            _drop_unmade_turn,
                            job_store,
                            conversation_id,
                            user_message_id,
                            new_chat=req.conversation_id is None,
                        )
                    else:
                        await _finish_in_thread(_end_turn_mark, job_store, user_message_id, unstarted=True)
                yield {"event": "error", "data": {"code": error.code, "error": str(error)}}
                return
            folder = wizard_state.get("repo_path") if wizard_state.get("repo_provider") == LOCAL_PROVIDER else None
            checkpoints = bool(
                cli_turn
                and folder
                and user_message_id is not None
                and await turn_checkpoints.before_turn(engine, conversation_id, user_message_id, Path(folder))
            )
            try:
                async for event in _turn_source():
                    yield event
            finally:
                if checkpoints and folder and user_message_id is not None:
                    lock = chat_lock(local_workspace(conversation_id) / CLI_SESSION_FILE)
                    turn_checkpoints.after_turn(engine, conversation_id, user_message_id, Path(folder), lock, is_steer)

        async def _charge_sandbox() -> int:
            """Settle the chat's file workspace for this turn.

            Returns:
                The cents charged.
            """
            if file_runner is None or not conversation_id:
                return 0

            def _charge() -> None:
                """Charge and keep the cents in one step: a cancel drops the thread's return value."""
                nonlocal sandbox_cents
                sandbox_cents = charge_chat_sandbox(file_runner)

            await _finish_in_thread(_charge)
            return sandbox_cents

        async def _bill_late(call_id: str, lms: list[Any]) -> None:
            """Charge a subagent that ended after the reply: its model use and its time in the chat's box.

            Args:
                call_id: The subagent's call. The box's wallet hold settles the box time without a key for it.
                lms: Its model clients.
            """
            if late_turn is not None and engine is not None:
                await _finish_in_thread(bill_late_helper, engine, late_turn, lms)
            if file_runner is not None:
                await _finish_in_thread(charge_chat_sandbox, file_runner)

        async def _with_sandbox_charge(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
            """Debit the chat's file workspace after the turn, also when the turn stops early.

            Args:
                events: The metered turn events.

            Yields:
                The same events, then a ``turn_stats`` whose cents include the
                workspace charge, so the shown cost is what gets debited.
            """
            stats: dict[str, Any] | None = None
            charged = False
            try:
                async for event in events:
                    data = event.get("data")
                    if event.get("event") in ("done", "turn_stats") and isinstance(data, dict):
                        stats = data.get("stats") if isinstance(data.get("stats"), dict) else stats
                    yield event
                charged = True
                cents = await _charge_sandbox()
                if cents and stats is not None:
                    yield {
                        "event": "turn_stats",
                        "data": {"stats": {**stats, "cents": (stats.get("cents") or 0) + cents}},
                    }
            finally:
                if not charged:
                    await _charge_sandbox()

        async def _with_compaction_cents(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
            """Mark the part of the turn's cost that the compaction's summary call took.

            The turn's stats include that call. The chat's cost then counts each
            compaction once, from its entry, also when the turn stops before
            ``done``.

            Args:
                events: The metered turn events.

            Yields:
                The events; ``done`` and ``turn_stats`` stats gain ``compaction_cents``.
            """
            async for event in events:
                data = event.get("data")
                stats = data.get("stats") if isinstance(data, dict) else None
                if (
                    compaction_cents is not None
                    and event.get("event") in ("done", "turn_stats")
                    and isinstance(stats, dict)
                ):
                    event = {**event, "data": {**data, "stats": {**stats, "compaction_cents": compaction_cents}}}
                yield event

        async def _stopped_context() -> dict[str, Any] | None:
            """Stop the turn and return its last context state, with the state the router sent.

            Returns:
                The state the reply stores, or ``None`` when the turn reported none.
            """
            state = await _stop_for_context(turn_context)
            return {**state, **sent_state} if state else None

        # The id of the user row, so any API process finds the turn's chat and owner by it.
        turn_id = str(user_message_id) if user_message_id is not None else None
        stream_started = threading.Event()
        source = _turn_in_folder()
        if own_key:
            source = _own_key_events(source, str(req.model).strip(), model_config, usage_sink, used_keys)
        metered = stream_with_llm_metering(
            source,
            job_store=job_store,
            username=current_user.username,
            description="Agent chat",
            usage_sink=usage_sink,
            token_source=metering_token_source(model_config),
            cli_turn=cli_turn,
            account=lambda: _turn_account(
                req.model, conversation_id, model_config, engine, current_user.username, guest=guest
            ),
        )
        charged = _with_sandbox_charge(metered)
        on_end = None
        if (
            restart_continuer is not None
            and cli_turn
            and settings.local_mode
            and conversation_id
            and user_message_id is not None
            and schedule is None
            and follow_up is None
            and not away
            and not guest
        ):
            await asyncio.to_thread(
                restart_continuer.note_start,
                conversation_id,
                current_user.username,
                user_message_id,
                req.model_dump(mode="json"),
            )
            noted_chat, continuer = conversation_id, restart_continuer

            def on_end(cause: TurnCause | None, waiting: bool) -> None:
                """Take the turn from the restart journal.

                Args:
                    cause: Why the turn ended, or ``None`` for a complete turn.
                    waiting: Whether it waited for the user.
                """
                continuer.note_end(noted_chat, cause, waiting=waiting)

        wrapped = persisted = _wrap_with_persistence(
            _with_compaction_cents(charged),
            job_store=job_store,
            conversation_id=conversation_id,
            title=title,
            wizard_state_before=dict(wizard_state),
            user_message_id=user_message_id,
            steer_ids=steer_ids,
            claimed_beat=claim.beat,
            claim_overlaps=claim.overlaps,
            on_start=stream_started.set,
            proposes_plan=cli_settings is not None and cli_settings.interaction_mode == "plan",
            # A CLI turn emits no context_state, so a stop has nothing to wait for.
            stopped_context=None if cli_turn else _stopped_context,
            cli_model=model_config.name if cli_turn else None,
            wake=away or (cli_settings is not None and cli_settings.wake),
            on_saved=partial(schedule.on_event, {"event": "done", "data": {}}) if schedule is not None else None,
            late_subagents=(
                LateSubagents(
                    late_turn,
                    engine,
                    # These events do not pass through _own_key_events.
                    fold=lambda calls, event: _fold_late_event(calls, _without_keys(event, used_keys)),
                    bill=_bill_late,
                    wake=partial(_wake_for_results, engine, late_turn),
                )
                if late_turn is not None and conversation_id and engine is not None
                else None
            ),
            background_ends=turn_ends,
            saved_times=saved_times,
            turn_end=turn_end,
            on_end=on_end,
            # Clients that do not send ``detach`` compare on the stream as it was, and their turn has no events to follow.
            # Only the chat's owner can follow a turn.
            turn_id=turn_id if logged and not guest else None,
            # Only a turn with a log knows who follows it, also an editor's, whose own request follows it. The others
            # tell nobody: an attached turn has its client, and nobody waits for one with subagent results.
            turn_notices=(
                TurnNotices(turn_id, conversation_id, current_user.username)
                if turn_id is not None and conversation_id and logged
                else None
            ),
        )
        if title_task is not None and conversation_id:
            if cli_title:
                wrapped = _end_title_task(wrapped, title_task)
            wrapped = with_title_event(wrapped, title_task, conversation_id, title or "")

        def _scheduled_cents(cli_cost_usd: float) -> float:
            """Return the turn's cost for its schedule's daily limit.

            The list price also for the user's own key: the limit guards that spend too, which Skynet never bills.

            Args:
                cli_cost_usd: The dollars that a host CLI reported.

            Returns:
                The cents of the model calls and the workspace.
            """
            cents = estimate_run_cents(usage_sink)
            # As in the metering: tracked calls already hold the cost, unless a CLI ran the turn's own calls.
            return cents + sandbox_cents + (cli_cost_usd * 100 if cli_turn or not cents else 0)

        body: AsyncIterator[Any]
        if schedule is not None:
            # The run reads the events themselves, in its own task: a cancel then ends the turn, and
            # reports its cost, before the run stores its result. The SSE stream would not wait for that.
            body = _followed_by_schedule(wrapped, schedule.on_event, _scheduled_cents, turn_context)
        else:
            body = sse_from_events(wrapped)

        async def _release_unstarted() -> None:
            """Put back the claim when the stream never started, so its wrapper never took the claim over."""
            if stream_started.is_set():
                return
            if on_end is not None:
                await _finish_in_thread(on_end, None, False)
            if user_message_id is not None:
                await _finish_in_thread(_end_turn_mark, job_store, user_message_id, unstarted=True)
            if claim.beat is not None:
                await _finish_in_thread(_release_turn_claim, job_store, req.conversation_id, claim)

        return _TurnStreamingResponse(
            body,
            conversation_id,
            # The reply is saved first, and the agent stops before the metering reads its usage.
            (persisted, source, metered, charged),
            _release_unstarted,
            turn_id,
            turn_end=turn_end,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    async def _start_scheduled_turn(run: ClaimedRun, on_event: OnEvent) -> _TurnStreamingResponse | EngineRun:
        """Start a claimed run as the chat's next turn, or as the first turn of a new chat.

        Args:
            run: The claimed run.
            on_event: Gets each event of the turn.

        Returns:
            The response. The turn runs while its body is read.

        Raises:
            DomainError: 409 ``agent.schedule.busy`` when another turn of the chat runs, and what a user's turn raises.
        """

        def read_chat() -> tuple[list[dict[str, Any]], str | None, ConversationWorkspace | None]:
            """Read the history the turn continues, or the workspace its new chat gets.

            Returns:
                The turns, the compaction summary and the new chat's workspace.
            """
            with Session(engine) as session:
                if run.conversation_id is not None:
                    return *stored_window(session, run.conversation_id), None
                home = session.get(AgentConversationModel, run.home_conversation_id)
                if home is None:
                    return [], None, None
                return [], None, row_workspace(home, chat_worktrees.get(session, home.id))

        async def start() -> _TurnStreamingResponse:
            """Build the request from the stored chat and start it.

            Returns:
                The response.
            """
            history, summary, workspace = await asyncio.to_thread(read_chat)
            # A new chat has no accounts of its own, so the chat that holds the schedule decides.
            home_chat = run.conversation_id or run.home_conversation_id
            picks = (
                await asyncio.to_thread(cli_accounts.subagent_picks, local_workspace(home_chat))
                if settings.local_mode
                else {}
            )
            req = GeneralistAgentRequest(
                user_message=run.prompt,
                # Only the agent's schedule tools write a prompt, so no command in it runs (SKY-1424).
                model_parts=[(0, len(run.prompt))],
                chat_history=history,
                trust_mode=cast(TrustMode, run.trust_mode),
                conversation_id=run.conversation_id,
                locale=run.locale,
                model=run.model,
                reasoning_effort=cast(ReasoningEffort | None, run.reasoning_effort),
                compaction_summary=summary,
                timezone=run.timezone,
                workspace=workspace,
                subagent_accounts=picks,
            )
            user = AuthenticatedUser(run.username, "user", ())
            return await _start_turn(
                req, user, _wake_authorization(run.username, None), [], schedule=ScheduledTurn(run, on_event)
            )

        if settings.local_mode:
            try:
                engine_turn = await open_backend_turn(
                    run.username,
                    run.prompt,
                    chat_id=run.conversation_id,
                    pick=run.model,
                    effort=run.reasoning_effort,
                    trust_mode=run.trust_mode,
                    home_id=run.home_conversation_id,
                    title=run.title,
                    on_event=on_event,
                )
            except ChatBusyError as exc:
                raise DomainError(BUSY_CODE, status=409) from exc
            if engine_turn is not None:
                return engine_turn
        if not settings.local_mode or run.conversation_id is None:
            return await start()
        order = _turn_order_lock(run.conversation_id)
        # A CLI turn holds the lock until it ends, and its rows come first.
        if order.locked() or _cli_began_a_turn(run.conversation_id):
            raise DomainError(BUSY_CODE, status=409)
        async with order:
            return await start()

    if schedule_runner is not None:
        schedule_runner.start_turn = _start_scheduled_turn

    @router.post(
        "/optimizations/generalist-agent/compact",
        summary="Stream the compaction of an agent chat",
    )
    async def compact_chat(req: CompactChatRequest, current_user: AuthenticatedUserDep) -> StreamingResponse:
        """Summarize a chat's older turns on request (``/compact``), as SSE.

        Event types: ``compaction_start``, then ``compaction`` or
        ``compaction_error``, then ``done`` with the call's ``stats``; or one
        ``error`` with code ``nothing_to_compact`` when the chat is too short.

        Args:
            req: The chat history after the latest compaction, its summary,
                the user's focus instructions and the composer's model.
            current_user: The authenticated caller, who pays for the summary call.

        Returns:
            A :class:`StreamingResponse` of Server-Sent Events.

        Raises:
            DomainError: 422 for a host CLI pick: the summary would be a
                Skynet model call, and that chat makes none; 404 for a chat
                that is not stored any more, as for a turn.
        """
        if is_host_cli_model(req.model):
            raise DomainError("models.unknown_model", status=422)
        stored_chat = req.conversation_id if job_store is not None else None
        if stored_chat and not await asyncio.to_thread(_chat_exists, job_store, stored_chat):
            raise DomainError("agent.conversation.not_found", status=404)
        if not is_hosted_key_pick(req.model):
            await asyncio.to_thread(enforce_llm_balance, job_store, current_user.username)
        model_config = await _turn_model_config(
            current_user.username, req.model, req.reasoning_effort, req.fast_mode, req.ultrafast_mode
        )
        window, max_output = await asyncio.to_thread(_turn_limits, engine, current_user.username, model_config)
        usage_sink: list = []

        async def _source() -> AsyncIterator[dict[str, Any]]:
            """Run the compaction and end the stream with ``done``.

            Yields:
                The compaction events, then ``done``.
            """
            last = (
                await asyncio.to_thread(_last_context_state, job_store, req.conversation_id, current_user.username)
                if req.conversation_id and job_store is not None
                else None
            )
            if last and last.get("turn_model") != model_config.name:
                last = None
            measured = last.get("system_and_tools") if last else None
            # The same overhead as the automatic check, so the notice matches the context meter (SKY-1334).
            overhead = measured if isinstance(measured, int) else compaction.UNMEASURED_OVERHEAD_TOKENS
            texts = [turn.content for turn in req.chat_history]
            turns = _with_texts(
                req.chat_history, await asyncio.to_thread(_readable_texts, engine, req.conversation_id, texts)
            )
            history = history_for_agent(turns)
            # As in the turn: a model with no known window compacts at the default window (SKY-1334).
            compact_window = window or compaction.DEFAULT_CONTEXT_WINDOW
            cut = compaction.manual_cut(history, compaction.keep_tokens(compact_window))
            if cut == 0:
                yield {"event": "error", "data": {"code": "nothing_to_compact"}}
                return
            result: dict[str, Any] = {}
            try:
                async for event in _compaction_events(
                    model_config=model_config,
                    usage_sink=usage_sink,
                    turns=turns[:cut],
                    previous_summary=req.compaction_summary,
                    instructions=req.instructions,
                    window=window,
                    compact_window=compact_window,
                    tokens_before=_shown_before(
                        # The ring's total counts the messages under the summary that the last reply used.
                        last if last and last.get("summary") == _summary_key(req.compaction_summary) else None,
                        compaction.context_tokens(
                            compaction.clear_tool_results(
                                history,
                                "",
                                req.compaction_summary,
                                compact_window,
                                overhead=overhead,
                                max_output=max_output,
                            ),
                            "",
                            req.compaction_summary,
                            overhead,
                        ),
                    ),
                    kept_history=history[cut:],
                    user_message="",
                    reason="manual",
                    result=result,
                    save=(
                        partial(
                            _save_compaction_safely,
                            req.conversation_id,
                            req.chat_history[cut].id,
                            username=current_user.username,
                            by_text=(
                                _anchor_by_text(req.chat_history, cut, None)
                                if req.chat_history[cut].id is None
                                else None
                            ),
                        )
                        if req.conversation_id and job_store is not None
                        else None
                    ),
                    overhead=overhead,
                    max_output=max_output,
                ):
                    yield event
            finally:
                await _save_side_cents_safely(req.conversation_id, result, current_user.username)
            yield {"event": "done", "data": {}}

        source = _source()
        if is_hosted_key_pick(req.model):
            keys = {_own_key_of(model_config)}
            source = _own_key_events(source, str(req.model).strip(), model_config, usage_sink, keys)
        watched = _while_chat_exists(source, job_store, stored_chat) if stored_chat else source
        metered = stream_with_llm_metering(
            watched,
            job_store=job_store,
            username=current_user.username,
            description="Agent chat compaction",
            usage_sink=usage_sink,
            token_source=metering_token_source(model_config),
        )
        return _ChatStreamingResponse(
            sse_from_events(metered),
            req.conversation_id,
            (source, watched, metered),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        )

    @router.post(
        "/optimizations/generalist-agent/confirm",
        response_model=ConfirmApprovalResponse,
        summary="Resolve a pending generalist-agent approval",
    )
    def confirm_approval(
        req: ConfirmApprovalRequest, current_user: AuthenticatedUserDep, request: Request
    ) -> ConfirmApprovalResponse:
        """Resolve an outstanding approval from the client.

        Args:
            req: Confirm payload with the ``call_id`` and approval boolean.
            current_user: The authenticated caller. Pending approvals are keyed
                to the stream's owner, so a confirm from any other account
                addresses a different key and cannot resolve this one.
            request: Carries how the caller signed in.

        Returns:
            A :class:`ConfirmApprovalResponse` with ``resolved=True`` on success.

        Raises:
            DomainError: 403 when an API token approves a schedule; 404 when the call id is unknown locally and no durable
                store is bound (store-less deployments) — the client surfaces
                it as a UI warning. With a store, an unmatched confirm is
                persisted for the replica that owns the stream to pick up.
        """
        if (
            req.approved
            and req.call_id.startswith(SCHEDULE_CALL_PREFIX)
            and getattr(request.state, "auth_channel", None) == "api_token"
        ):
            raise DomainError("agent.schedule.session_required", status=403)
        # The extras go first, so the waiting tool finds them as soon as the decision lands.
        post_approval_choice(current_user.username, req.call_id, req.scope, req.note)
        resolved = get_approval_registry().resolve_or_persist(
            approval_key(req.call_id, current_user.username), req.approved
        )
        if not resolved:
            raise DomainError("agent.approval.unknown_call_id", status=404)
        return ConfirmApprovalResponse(resolved=True)

    @router.post(
        "/optimizations/generalist-agent/input",
        # The host CLI turns run only in the Mac app; a hosted server keeps only the four chat modes.
        dependencies=[Depends(require_local_mode)],
        response_model=ConfirmApprovalResponse,
        summary="Answer a host CLI's questions",
    )
    def answer_input(req: AnswerInputRequest, current_user: AuthenticatedUserDep) -> ConfirmApprovalResponse:
        """Give a waiting host CLI question its answers.

        Args:
            req: The question's ``call_id`` and the answers by question id.
            current_user: The authenticated caller; only the turn's owner can answer.

        Returns:
            A :class:`ConfirmApprovalResponse` with ``resolved=True``.

        Raises:
            HTTPException: 404 when no question waits under the id, 422 when a
                file is missing or not the caller's, 403 when another user's
                turn asked it, 503 when the media store is not available.
        """
        files: dict[str, tuple[AttachedFile, ...]] = {}
        if wanted := [media_id for ids in req.attachments.values() for media_id in ids]:
            engine = getattr(job_store, "engine", None)
            if engine is None:
                raise HTTPException(status_code=503, detail="Chat media storage is not available.")
            try:
                rows = {row.id: row for row in load_owned_media(engine, current_user.username, wanted)}
            except HTTPException as exc:
                # A 404 tells the card that the question is gone, but here only a file is.
                raise HTTPException(status_code=422, detail="An attached file is not available.") from exc
            data = load_media_data(engine, list(rows))
            if rows.keys() - data.keys():
                raise HTTPException(status_code=422, detail="An attached file is not available.")
            files = {
                question: tuple(
                    AttachedFile(rows[media_id].filename, rows[media_id].mime_type, data[media_id])
                    for media_id in ids
                )
                for question, ids in req.attachments.items()
                if ids
            }
        outcome = get_user_input_registry().resolve(
            req.call_id, current_user.username, InputAnswers(req.answers, files)
        )
        # Plain HTTP errors: the Mac app's question card shows its own text, so no catalog code is needed.
        if outcome == "unknown":
            raise HTTPException(status_code=404, detail="No question waits under this id.")
        if outcome == "forbidden":
            raise HTTPException(status_code=403, detail="This question belongs to another user.")
        return ConfirmApprovalResponse(resolved=True)

    @router.post(
        "/optimizations/generalist-agent/stop",
        status_code=204,
        summary="Stop a running agent turn",
    )
    async def stop_running_turn(req: TurnStopRequest, current_user: AuthenticatedUserDep) -> None:
        """Stop the caller's turn, so its open work is stored as stopped by the user.

        A client that only closes its connection leaves the turn too, but then
        the server cannot tell a Stop from a closed app or a lost network. A
        turn that ended already needs no stop, so an unknown key is no error.

        Args:
            req: The turn's key.
            current_user: The authenticated caller; only their own turns stop.
        """
        key = await asyncio.to_thread(_turn_key, engine, req.steer_key, current_user.username)
        if not stop_turn(current_user.username, key) and not settings.local_mode:
            await asyncio.to_thread(get_pi_subagent_stops().store_turn_stop, key, current_user.username)

    @router.post(
        "/optimizations/generalist-agent/subagent-stop",
        response_model=SubagentStopResponse,
        summary="Stop one subagent of a chat turn",
    )
    async def stop_subagent(req: SubagentStopRequest, current_user: AuthenticatedUserDep) -> SubagentStopResponse:
        """Stop one running subagent and return its outcome, as T3's ``stopSubagent`` does.

        With a chat id it also stops a command that the chat left running, and
        the background work that the chat's CLI runs between turns.

        Args:
            req: The ``tool_start`` id of the subagent or of the call that started the work.
            current_user: The authenticated caller; only the turn's owner can stop it.

        Returns:
            The subagent's confirmed outcome.

        Raises:
            HTTPException: 404 when no stoppable subagent runs under the id, 403
                when another user's turn in this API task runs it (in another task, such a
                stop never matches and gets 404), 409 when the CLI gave no outcome in time.
            DomainError: 404 outside local mode, for an id that no remote Pi subagent and no command has.
        """
        # A remote Pi subagent runs in this process in every mode; host CLI turns only in the Mac app.
        pi_status = get_pi_subagent_stops().stop(req.call_id, current_user.username)
        if pi_status == "forbidden":
            raise HTTPException(status_code=403, detail="This subagent belongs to another user.")
        if pi_status == "stopped":
            return SubagentStopResponse(outcome="cancelled")
        if req.conversation_id is not None:
            await asyncio.to_thread(_require_own_chat, job_store, req.conversation_id, current_user.username)
            for table in command_tables(req.conversation_id):
                command = table.find_call(req.call_id)
                if command is None:
                    continue
                if not await asyncio.to_thread(table.stop_and_wait, command, STOPPED_BY_USER):
                    raise HTTPException(status_code=409, detail="The command did not confirm the stop.")
                ended = command.end()["backgroundEnd"]
                return SubagentStopResponse(outcome="failed" if ended == "lost" else ended)
        # Another API task may run the subagent or the command; it takes the stop from the shared store. The wait is async,
        # so stops for ended or unknown ids hold no worker thread.
        if not settings.local_mode:
            try:
                taken = await get_pi_subagent_stops().stop_elsewhere(req.call_id, current_user.username)
            except StopUnconfirmedError as exc:
                raise HTTPException(status_code=409, detail="The command did not confirm the stop.") from exc
            if taken:
                return SubagentStopResponse(outcome="cancelled")
        require_local_mode()
        with _STOPPED_LOCK:
            _PENDING_STOPS[req.call_id] = _PENDING_STOPS.get(req.call_id, 0) + 1
        try:
            status, outcome = await asyncio.to_thread(get_subagent_stops().stop, req.call_id, current_user.username)
            if outcome == "cancelled":
                _confirm_stopped(req.call_id)
        finally:
            with _STOPPED_LOCK:
                left = _PENDING_STOPS.pop(req.call_id) - 1
                if left:
                    _PENDING_STOPS[req.call_id] = left
        if status == "unknown" and req.conversation_id is not None:
            outcome = await stop_cli_background_call(req.conversation_id, req.call_id)
            if outcome is not None or req.call_id in open_background_calls():
                status = "stopped"
        # Plain HTTP errors, as the question route: the Mac app's card shows its own text.
        if status == "unknown":
            raise HTTPException(status_code=404, detail="No subagent that can stop runs under this id.")
        if status == "forbidden":
            raise HTTPException(status_code=403, detail="This subagent belongs to another user.")
        if outcome is None:
            raise HTTPException(status_code=409, detail="The CLI did not confirm the subagent stop.")
        return SubagentStopResponse(outcome=outcome)

    @router.get(
        "/optimizations/generalist-agent/cli-schedules",
        response_model=CliSchedulesResponse,
        summary="List the prompts that a chat's CLI scheduled for itself",
    )
    def list_cli_schedules(conversation_id: str, current_user: AuthenticatedUserDep) -> CliSchedulesResponse:
        """Return the prompts that Claude Code will send itself in this chat.

        Args:
            conversation_id: The chat.
            current_user: The authenticated caller, who owns the chat.

        Returns:
            The prompts.
        """
        require_local_mode()
        _require_own_chat(job_store, conversation_id, current_user.username)
        prompts = cli_schedules(conversation_id)
        return CliSchedulesResponse(
            prompts=None
            if prompts is None
            else [
                CliSchedule(
                    id=prompt.id,
                    prompt=prompt.prompt,
                    fires_at=prompt.fires_at,
                    recurring=prompt.recurring,
                    schedule=prompt.schedule,
                )
                for prompt in prompts
            ]
        )

    @router.delete(
        "/optimizations/generalist-agent/cli-schedules",
        status_code=204,
        summary="Cancel the prompts that a chat's CLI scheduled for itself",
    )
    def delete_cli_schedules(conversation_id: str, current_user: AuthenticatedUserDep) -> None:
        """End the chat's CLI, which cancels all the prompts that it scheduled and its other background work.

        Args:
            conversation_id: The chat.
            current_user: The authenticated caller, who owns the chat.

        Raises:
            HTTPException: 409 while a turn of the chat runs.
        """
        require_local_mode()
        _require_own_chat(job_store, conversation_id, current_user.username)
        if not stop_cli_schedules(conversation_id):
            raise HTTPException(status_code=409, detail="A turn of this chat runs.")

    @router.post(
        "/optimizations/agent-steer",
        response_model=SteerMessageResponse,
        summary="Send a message into a running agent turn",
    )
    def post_steer(req: SteerMessageRequest, current_user: AuthenticatedUserDep) -> SteerMessageResponse:
        """Store a message for the caller's turn running under ``steer_key``.

        The turn reads it at its next step and announces that with a
        ``steer_applied`` event. Works for the generalist agent and the code,
        black-box and workflow assistants.

        Args:
            req: The turn's key and the message.
            current_user: The authenticated caller; only turns that they started read it.

        Returns:
            The stored message's id.

        Raises:
            HTTPException: Text cannot fit the turn (422).
            DomainError: The pending allowance is full (429).
        """
        try:
            message_id = get_steer_store().post(
                current_user.username,
                _turn_key(engine, req.steer_key, current_user.username),
                mark_model_text(req.text, req.model_parts),
            )
        except SteerInputError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SteerLimitError as exc:
            raise DomainError("agent.steer_pending_full", status=429) from exc
        return SteerMessageResponse(id=message_id)

    @router.post(
        "/optimizations/agent-steer/withdraw",
        response_model=SteerWithdrawResponse,
        summary="Take back steer messages a turn never read",
    )
    def withdraw_steer(req: SteerWithdrawRequest, current_user: AuthenticatedUserDep) -> SteerWithdrawResponse:
        """Take back messages the turn under ``steer_key`` has not read.

        Called when the turn ends, and when the user deletes, edits or
        reorders a steered message; each message goes either to the turn or
        back here, never both.

        Args:
            req: The turn's key, and optionally which messages to take back.
            current_user: The authenticated caller.

        Returns:
            Newly withdrawn ids and ids already read by the agent.
        """
        ids, delivered = get_steer_store().withdraw(
            current_user.username, _turn_key(engine, req.steer_key, current_user.username), req.ids
        )
        return SteerWithdrawResponse(ids=ids, delivered=delivered)

    @router.post(
        "/optimizations/agent-suggest",
        response_model=NextPromptResponse,
        summary="Suggest the user's next message to an agent",
    )
    async def suggest_next_message(req: NextPromptRequest, current_user: AuthenticatedUserDep) -> NextPromptResponse:
        """Suggest what the user would likely send next, for the composer's Tab-to-accept hint.

        Works for every agent composer: the generalist agent, the screen
        interviews and the code assistants. Runs on the
        small model that labels thinking, metered like it, and returns an
        empty suggestion instead of an error when anything blocks it. In a
        host CLI chat it runs on that CLI and its plan instead.

        Args:
            req: The conversation, recent actions, locale and model pick.
            current_user: The authenticated caller, who pays for the call.

        Returns:
            The suggestion, or an empty one.
        """
        suggestion = await asyncio.to_thread(next_prompt_suggestion, job_store, current_user.username, req)
        return NextPromptResponse(suggestion=suggestion)

    async def _start_follow_up_turn(pull: FollowedPull, message: str) -> _TurnStreamingResponse | EngineRun:
        """Start the turn for a followed pull request's new events, as the chat's owner.

        Args:
            pull: The pull request.
            message: The turn's message.

        Returns:
            The response. The turn runs while its body is read.

        Raises:
            DomainError: 409 ``agent.follow_up.busy`` when another turn of the chat runs, and what a user's turn raises.
        """

        def read_window() -> tuple[list[dict[str, Any]], str | None]:
            """Read the chat off the event loop.

            Returns:
                As in :func:`stored_window`.
            """
            with Session(engine) as session:
                return stored_window(session, pull.conversation_id)

        async def start() -> _TurnStreamingResponse:
            """Build the request from the stored chat and start it.

            Returns:
                The response.
            """
            turns, summary = await asyncio.to_thread(read_window)
            picks = (
                await asyncio.to_thread(cli_accounts.subagent_picks, local_workspace(pull.conversation_id))
                if settings.local_mode
                else {}
            )
            req = GeneralistAgentRequest.model_validate(
                {
                    **pull.options,
                    "user_message": message,
                    "chat_history": turns,
                    "compaction_summary": summary,
                    "conversation_id": pull.conversation_id,
                    "subagent_accounts": picks,
                }
            )
            user = AuthenticatedUser(pull.username, "user", ())
            return await _start_turn(req, user, _wake_authorization(pull.username, None), [], follow_up=pull)

        if not settings.local_mode:
            return await start()
        try:
            engine_turn = await open_backend_turn(
                pull.username,
                message,
                chat_id=pull.conversation_id,
                pick=pull.options.get("model"),
                effort=pull.options.get("reasoning_effort"),
                trust_mode=pull.options.get("trust_mode"),
            )
        except ChatBusyError as exc:
            raise DomainError("agent.follow_up.busy", status=409) from exc
        if engine_turn is not None:
            return engine_turn
        order = _turn_order_lock(pull.conversation_id)
        # The runner keeps the events after this code and tries again at its next sweep.
        if order.locked() or _cli_began_a_turn(pull.conversation_id):
            raise DomainError("agent.follow_up.busy", status=409)
        async with order:
            return await start()

    if follow_up_runner is not None:
        follow_up_runner.start_turn = _start_follow_up_turn

    async def _start_cut_turn(turn: RunningTurn, message: str) -> _TurnStreamingResponse | EngineRun:
        """Start the turn that continues one an app restart cut, as the chat's owner.

        Args:
            turn: The cut turn.
            message: The turn's message.

        Returns:
            The response. The turn runs while its body is read.

        Raises:
            DomainError: 409 when another turn of the chat runs, and what a user's turn raises.
        """

        def read_window() -> tuple[list[dict[str, Any]], str | None]:
            """Read the chat off the event loop.

            Returns:
                As in :func:`stored_window`.
            """
            with Session(engine) as session:
                return stored_window(session, turn.conversation_id)

        # The engine continues its own turns after a crash, so a turn from here would run the work twice.
        try:
            await engine_started()
            if await chat_summary(turn.conversation_id) is not None:
                raise DomainError(BUSY_CODE, status=409)
            engine_turn = await open_backend_turn(
                turn.username,
                message,
                chat_id=turn.conversation_id,
                pick=turn.options.get("model"),
                effort=turn.options.get("reasoning_effort"),
                trust_mode=turn.options.get("trust_mode"),
                options=turn.options.get("model_options"),
                account_id=turn.options.get("cli_account"),
                fast=bool(turn.options.get("fast_mode")),
                interaction_mode=turn.options.get("interaction_mode"),
            )
        except ChatBusyError as exc:
            raise DomainError(BUSY_CODE, status=409) from exc
        if engine_turn is not None:
            return engine_turn
        order = _turn_order_lock(turn.conversation_id)
        if order.locked() or _cli_began_a_turn(turn.conversation_id):
            raise DomainError(BUSY_CODE, status=409)
        async with order:
            turns, summary = await asyncio.to_thread(read_window)
            req = GeneralistAgentRequest.model_validate(
                {
                    **turn.options,
                    "user_message": message,
                    # Skynet writes the message, so no command in it runs.
                    "model_parts": [(0, len(message))],
                    "chat_history": turns,
                    "compaction_summary": summary,
                    "conversation_id": turn.conversation_id,
                }
            )
            user = AuthenticatedUser(turn.username, "user", ())
            return await _start_turn(req, user, _wake_authorization(turn.username, None), [])

    if restart_continuer is not None:
        restart_continuer.start_turn = _start_cut_turn

    return router
