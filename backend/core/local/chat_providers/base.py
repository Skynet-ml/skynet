"""The shared contract for host CLI chat providers, ported from T3 Code's provider layer.

A chat turn in the Mac app runs on the user's own coding CLI, as T3 Code does:
the CLI keeps its native tools and its native permission model, and Skynet adds
its program tools through one loopback MCP server. Every provider adapter in
this package implements ``ChatProvider`` and emits only the events below, so
the agent driver and the UI never see a CLI's wire format.
"""

from __future__ import annotations

import enum
import math
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol


class ChatMode(enum.StrEnum):
    """T3 Code's four runtime modes. One mode drives native CLI approvals and Skynet tool approvals."""

    SUPERVISED = "supervised"
    AUTO_ACCEPT_EDITS = "auto_accept_edits"
    AUTO = "auto"
    FULL_ACCESS = "full_access"


class ApprovalDecision(enum.StrEnum):
    """T3's four answers to an approval request. ``cancel`` also interrupts the turn."""

    ACCEPT = "accept"
    ACCEPT_FOR_SESSION = "accept_for_session"
    DECLINE = "decline"
    CANCEL = "cancel"


ApprovalKind = Literal["command", "file_change", "file_read", "mcp_tool", "other"]

ToolKind = Literal["command", "file_change", "file_read", "web_search", "mcp_tool", "subagent", "other"]
"""T3's canonical item types. A ``subagent`` call's own tools carry its ``call_id`` as ``parent_call_id``."""

InteractionMode = Literal["default", "plan"]
"""T3's interaction mode. ``plan`` asks the CLI for a plan and ends with ``ProposedPlan``; it never edits."""

PROVIDER_CAPABILITIES = frozenset(
    {
        "attachments",
        "effort",
        "fast_mode",
        "fork",
        "interrupt",
        "plan_mode",
        "replay_rollback",
        "rollback",
        "steer",
        "stop_subagent",
        "user_input",
    }
)
"""The optional features a provider can declare in ``ProviderFactory.capabilities``; the UI hides the rest."""

ROLLBACK_CAPABILITIES = frozenset({"replay_rollback", "rollback"})
"""T3's ``canRollbackThread``: ``rollback`` truncates the CLI's session, ``replay_rollback`` replays the kept turns.

A provider with neither (T3's Muse) refuses an edit of an earlier turn.
"""

SubagentOutcome = Literal["completed", "cancelled", "failed"]
"""How a stopped subagent ended, as T3's ``ProviderAdapterSubagentOutcome`` status."""


@dataclass(frozen=True)
class McpEndpoint:
    """Skynet's loopback MCP server for one turn (Streamable HTTP, bearer token).

    Never log ``token``.
    """

    name: str
    url: str
    token: str

    def headers(self) -> dict[str, str]:
        """Return the HTTP headers the CLI must send.

        Returns:
            The Authorization header.
        """
        return {"Authorization": f"Bearer {self.token}"}


@dataclass(frozen=True)
class Attachment:
    """A file the user attached to the turn, already on disk."""

    path: Path
    name: str
    mime_type: str


@dataclass(frozen=True)
class TurnOptions:
    """The composer's per-turn model options, as T3 passes them. ``None`` keeps the CLI's default.

    Attributes:
        effort: The reasoning-effort level, in the CLI's own words (for example ``high``).
        thinking: Whether extended thinking is on, for CLIs that switch it rather than grade it.
        fast_mode: Whether the CLI's fast mode is on.
        service_tier: The CLI's service tier (for example Codex ``flex`` or ``priority``).
    """

    effort: str | None = None
    thinking: bool | None = None
    fast_mode: bool = False
    service_tier: str | None = None


@dataclass(frozen=True)
class SessionConfig:
    """What a provider needs to open a chat session.

    Attributes:
        model: The provider-local model id (the part after ``<provider>/``).
        cwd: The chat's folder: the picked folder, else the per-chat scratch folder.
        mode: The T3 runtime mode.
        mcp: Skynet's MCP server, added to the CLI's own MCP servers.
        system_prompt: Skynet's instructions, appended to the CLI's own prompt where the CLI allows it.
        resume_id: The provider session id from an earlier turn of this chat, if any.
        env: Extra environment variables (allow-listed by the caller).
        options: The composer's effort, thinking, fast mode and service tier.
        interaction_mode: ``plan`` asks for a plan only.
        attachments: The turn's files; providers without ``attachments`` get them as paths in the prompt.
        fork: Open a new session that copies ``resume_id``'s history, so the old session stays as it is.
        rollback_turns: Drop this many of the last turns from ``resume_id`` before the prompt.
    """

    model: str
    cwd: Path
    mode: ChatMode
    mcp: McpEndpoint
    system_prompt: str = ""
    resume_id: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    options: TurnOptions = field(default_factory=TurnOptions)
    interaction_mode: InteractionMode = "default"
    attachments: tuple[Attachment, ...] = ()
    fork: bool = False
    rollback_turns: int = 0


@dataclass(frozen=True)
class TextDelta:
    """Assistant text. ``phase`` is T3's text phase: ``commentary`` between tools, ``final`` for the answer.

    ``None`` means the CLI does not say; the driver then treats text before a tool as commentary.
    ``replaces`` is the tail of the text sent before that ``text`` replaces, for a CLI that restarts
    or corrects a text block (T3's Pi stream items).
    """

    text: str
    phase: Literal["commentary", "final"] | None = None
    parent_call_id: str | None = None
    replaces: str = ""
    type: Literal["text_delta"] = "text_delta"


@dataclass(frozen=True)
class ReasoningDelta:
    """Assistant reasoning text. ``replaces`` is the tail of the reasoning sent before that ``text`` replaces."""

    text: str
    replaces: str = ""
    type: Literal["reasoning_delta"] = "reasoning_delta"


def mcp_name(name: str) -> tuple[str, str]:
    """Split a CLI's ``mcp__<server>__<tool>`` tool name (Claude Code's form) into its server and tool.

    Args:
        name: The tool name that the CLI reports.

    Returns:
        The server and the tool, or two empty strings for a name in another form.
    """
    server, sep, tool = name.removeprefix("mcp__").partition("__")
    return (server, tool) if name.startswith("mcp__") and sep and server and tool else ("", "")


@dataclass(frozen=True)
class ToolStarted:
    """A native or MCP tool call starts. ``name`` is the CLI's tool name; ``title`` is a short human label."""

    call_id: str
    name: str
    title: str
    input: dict[str, Any]
    kind: ToolKind = "other"
    parent_call_id: str | None = None
    # The MCP server and tool from the CLI protocol's own metadata, never from the tool's arguments; empty when unknown.
    mcp_server: str = ""
    mcp_tool: str = ""
    type: Literal["tool_started"] = "tool_started"


@dataclass(frozen=True)
class ToolOutputDelta:
    """Live output of a running tool, for example a command's stdout."""

    call_id: str
    text: str
    type: Literal["tool_output_delta"] = "tool_output_delta"


@dataclass(frozen=True)
class FileChange:
    """One file a tool changed. ``diff`` is a unified diff, empty when the CLI gives none.

    A ``move`` or ``copy`` keeps T3's ``oldPath`` in ``old_path``; ``path`` is the new path.
    """

    path: str
    change: Literal["add", "modify", "delete", "move", "copy"]
    diff: str = ""
    old_path: str = ""


@dataclass(frozen=True)
class ToolFinished:
    """A tool call ends."""

    call_id: str
    output: str
    is_error: bool = False
    changes: tuple[FileChange, ...] = ()
    exit_code: int | None = None
    type: Literal["tool_finished"] = "tool_finished"


@dataclass(frozen=True)
class ApprovalRequested:
    """The CLI asks the user to approve an action. Answer it with ``ChatProvider.respond``."""

    request_id: str
    kind: ApprovalKind
    title: str
    detail: str
    input: dict[str, Any]
    reason: str = ""
    session_scope: bool = True
    # The decisions the CLI offers (T3 ``museApprovalOptions``); empty means all four.
    options: tuple[ApprovalDecision, ...] = ()
    # A warning on the accept-for-session answer only (T3 ``antigravityApprovalOptions``).
    session_warning: str = ""
    # The MCP server and tool from the CLI protocol's own metadata, never from the tool's arguments; empty when unknown.
    mcp_server: str = ""
    mcp_tool: str = ""
    type: Literal["approval_requested"] = "approval_requested"


@dataclass(frozen=True)
class InputOption:
    """One answer the CLI offers for a question."""

    label: str
    description: str = ""


@dataclass(frozen=True)
class InputQuestion:
    """One question the CLI asks the user (Claude ``AskUserQuestion``, Codex ``request_user_input``)."""

    id: str
    question: str
    header: str = ""
    options: tuple[InputOption, ...] = ()
    multi_select: bool = False


@dataclass(frozen=True)
class UserInputRequested:
    """The CLI asks the user questions. Answer with ``ChatProvider.respond_input``."""

    request_id: str
    questions: tuple[InputQuestion, ...]
    type: Literal["user_input_requested"] = "user_input_requested"


@dataclass(frozen=True)
class PlanStep:
    """One step of the CLI's to-do list."""

    step: str
    status: Literal["pending", "in_progress", "completed"]


@dataclass(frozen=True)
class PlanUpdated:
    """The CLI's to-do list changed (Claude ``TodoWrite``, Codex ``turn/plan/updated``). Carries the whole list.

    ``superseded`` is T3's plan status for a plan the CLI removed: the UI keeps
    the last steps but shows the plan as no longer current.
    """

    steps: tuple[PlanStep, ...]
    explanation: str = ""
    status: Literal["active", "superseded"] = "active"
    type: Literal["plan_updated"] = "plan_updated"


@dataclass(frozen=True)
class ProposedPlan:
    """The plan a ``plan`` interaction-mode turn proposes, as markdown."""

    markdown: str
    type: Literal["proposed_plan"] = "proposed_plan"


@dataclass(frozen=True)
class UsageUpdated:
    """Token use so far in this session, as T3's ``ThreadTokenUsageSnapshot``. ``None`` means not reported."""

    used_tokens: int
    context_window: int | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_usd: float | None = None
    type: Literal["usage_updated"] = "usage_updated"


@dataclass(frozen=True)
class UsageWindow:
    """One account usage-limit window, as T3's ``ServerProviderUsageWindow``. ``used_percent`` is 0 to 100."""

    id: str
    kind: Literal["session", "weekly", "monthly", "other"]
    label: str
    used_percent: float
    resets_at: str | None = None
    window_duration_mins: int | None = None


@dataclass(frozen=True)
class UsageLimitsUpdated:
    """The account's usage limits changed (T3 ``onUsageLimits``). Carries only the windows that changed.

    ``plan`` is the account tier when the CLI names one (T3's ``authLabel``).
    """

    windows: tuple[UsageWindow, ...]
    plan: str = ""
    type: Literal["usage_limits_updated"] = "usage_limits_updated"


def usage_window(
    id: str,
    kind: Literal["session", "weekly", "monthly", "other"],
    label: str,
    used_percent: float,
    resets_at: object = None,
    window_duration_mins: int | None = None,
) -> UsageWindow:
    """Build a usage window from CLI numbers, as T3's ``clampPercent`` and ``isoFromEpochSeconds`` do.

    Args:
        id: The window id.
        kind: The window kind.
        label: The window label.
        used_percent: The used share, clamped to 0 to 100; not finite counts as 0.
        resets_at: The reset time in epoch seconds; anything else that is not positive means unknown.
        window_duration_mins: The window length.

    Returns:
        The window.
    """
    used = max(0.0, min(100.0, used_percent)) if math.isfinite(used_percent) else 0.0
    reset = None
    if (
        isinstance(resets_at, int | float)
        and not isinstance(resets_at, bool)
        and math.isfinite(resets_at)
        and resets_at > 0
    ):
        reset = datetime.fromtimestamp(resets_at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return UsageWindow(id, kind, label, used, reset, window_duration_mins)


@dataclass(frozen=True)
class ContextCompacted:
    """The CLI compacted the session's context."""

    trigger: Literal["auto", "manual"] = "auto"
    summary: str = ""
    type: Literal["context_compacted"] = "context_compacted"


@dataclass(frozen=True)
class Notice:
    """A retry, rate limit, warning or error the CLI reports while the turn goes on."""

    level: Literal["info", "warning", "error"]
    message: str
    kind: Literal["retry", "rate_limit", "deprecation", "other"] = "other"
    retry_in_s: float | None = None
    type: Literal["notice"] = "notice"


@dataclass(frozen=True)
class PromptSuggestions:
    """Next prompts the CLI suggests (Claude ``prompt_suggestion``)."""

    suggestions: tuple[str, ...]
    type: Literal["prompt_suggestions"] = "prompt_suggestions"


@dataclass(frozen=True)
class GoalUpdated:
    """The session's goal changed (Codex goals). ``status`` is the CLI's own word."""

    objective: str
    status: str
    type: Literal["goal_updated"] = "goal_updated"


@dataclass(frozen=True)
class TurnCompleted:
    """The turn ended. ``resume_id`` continues the session on the next turn.

    ``resume_failed`` marks an error before the prompt was sent: the provider
    could not resume, fork or roll back ``SessionConfig.resume_id``. The caller
    can then run the turn again in a new session with the whole history.
    """

    resume_id: str | None
    stop_reason: Literal["end_turn", "interrupted", "error"] = "end_turn"
    error: str | None = None
    resume_failed: bool = False
    type: Literal["turn_completed"] = "turn_completed"


ProviderEvent = (
    TextDelta
    | ReasoningDelta
    | ToolStarted
    | ToolOutputDelta
    | ToolFinished
    | ApprovalRequested
    | UserInputRequested
    | PlanUpdated
    | ProposedPlan
    | UsageUpdated
    | UsageLimitsUpdated
    | ContextCompacted
    | Notice
    | PromptSuggestions
    | GoalUpdated
    | TurnCompleted
)


@dataclass(frozen=True)
class ProviderModel:
    """One model a provider offers."""

    id: str
    label: str


class ChatProvider(Protocol):
    """One CLI chat session. An instance serves one turn; the caller closes it after ``TurnCompleted``.

    ``run_turn`` yields events until exactly one ``TurnCompleted``. It must not
    raise for CLI failures: it yields ``TurnCompleted(stop_reason="error")``.
    """

    provider_id: str

    def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Start the CLI (or reuse it), send one user message and stream the turn's events."""
        ...

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an ``ApprovalRequested`` event."""
        ...

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> None:
        """Answer a ``UserInputRequested`` event: question id to the picked labels or the typed text."""
        ...

    async def steer(self, text: str) -> bool:
        """Add a user message to the running turn. Return ``False`` when the CLI cannot take it now."""
        ...

    async def interrupt(self) -> None:
        """Stop the current turn. ``run_turn`` then ends with ``stop_reason="interrupted"``."""
        ...

    async def close(self) -> None:
        """Stop the CLI process and its process group. Safe to call twice."""
        ...


class SubagentStopper(Protocol):
    """A session that can stop one subagent while the turn goes on (capability ``stop_subagent``)."""

    async def stop_subagent(self, call_id: str) -> SubagentOutcome | None:
        """Stop the subagent that the ``subagent`` tool call ``call_id`` started.

        Return the subagent's confirmed outcome, or ``None`` when the CLI does not know the
        subagent or does not confirm the stop in time.
        """
        ...


class ProviderFactory(Protocol):
    """Module-level hooks each adapter module exports as ``PROVIDER``."""

    provider_id: str
    label: str
    binary: str
    capabilities: frozenset[str]
    """A subset of ``PROVIDER_CAPABILITIES``."""

    def available(self) -> bool:
        """Return whether the CLI binary is on this host."""
        ...

    async def list_models(self) -> list[ProviderModel]:
        """Return the CLI's models, read from the CLI the way T3 reads them."""
        ...

    def create(self) -> ChatProvider:
        """Return a new session object."""
        ...
