"""The shared contract for host CLI chat providers, ported from T3 Code's provider layer.

A chat turn in the Mac app runs on the user's own coding CLI, as T3 Code does:
the CLI keeps its native tools and its native permission model, and Skynet adds
its program tools through one loopback MCP server. Every provider adapter in
this package implements ``ChatProvider`` and emits only the events below, so
the agent driver and the UI never see a CLI's wire format.
"""

from __future__ import annotations

import asyncio
import enum
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

# The longest time that a CLI may take until its list of commands or models counts as full. Each caller that waits
# for such a list builds its own limit on this value, or it would end the read before the list is there.
LIST_READY_SECONDS = 30.0
# The limit of a caller that waits for such a list. The start of the CLI and its last requests also need time.
LIST_READ_SECONDS = 2 * LIST_READY_SECONDS


class ChatMode(enum.StrEnum):
    """T3 Code's four runtime modes. One mode drives native CLI approvals and Skynet tool approvals."""

    SUPERVISED = "supervised"
    AUTO_ACCEPT_EDITS = "auto_accept_edits"
    AUTO = "auto"
    FULL_ACCESS = "full_access"


# The trust modes before the chat modes; a saved pref, an intake answer or an old client may still send one.
LEGACY_TRUST_MODES: dict[str, ChatMode] = {
    "ask": ChatMode.SUPERVISED,
    "auto_safe": ChatMode.AUTO,
    "yolo": ChatMode.FULL_ACCESS,
}


class ApprovalDecision(enum.StrEnum):
    """T3's answers to an approval request. ``cancel`` also interrupts the turn.

    ``accept_always`` lasts after the chat, so only a request that names it in its options takes it.
    """

    ACCEPT = "accept"
    ACCEPT_FOR_SESSION = "accept_for_session"
    ACCEPT_ALWAYS = "accept_always"
    DECLINE = "decline"
    CANCEL = "cancel"


ApprovalKind = Literal["command", "file_change", "file_read", "mcp_tool", "other"]

ToolKind = Literal[
    "command", "file_change", "file_read", "web_search", "mcp_tool", "subagent", "image_generation", "other"
]
"""T3's canonical item types. A ``subagent`` call's own tools carry its ``call_id`` as ``parent_call_id``."""

InteractionMode = Literal["default", "plan"]
"""T3's interaction mode. ``plan`` asks the CLI for a plan and ends with ``ProposedPlan``; it never edits."""

PROVIDER_CAPABILITIES = frozenset(
    {
        "attachments",
        "auto_review",
        "background_work",
        "effort",
        "fast_mode",
        "fork",
        "interrupt",
        "own_skills",
        "plan_mode",
        "replay_rollback",
        "rollback",
        "steer",
        "stop_subagent",
        "todo_list",
        "tool_search",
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

BackgroundOutcome = Literal["completed", "cancelled", "failed", "lost"]
"""How background work ended. ``lost`` means that the CLI that ran it ended first, so nobody knows the result."""


# What the agent reads when it asks the user something in a wake turn. A wake turn begins by itself after
# background work, so nobody may ever answer, and a wait would hold the chat (its later turns wait too).
USER_AWAY = (
    "The user is not here now: this turn began by itself from background work. This was not done, and the "
    "user did not see it. Do not do the action in another way. Finish what you can without it, then say in your "
    "reply what you need from the user and why. The user can answer in the chat."
)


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
        fast_mode: Whether the CLI's fast mode is on.
        model_options: The picked values of the model's own options, as ``(option id, value)``.
    """

    effort: str | None = None
    fast_mode: bool = False
    model_options: tuple[tuple[str, str | bool], ...] = ()

    def picked(self, option_id: str) -> str | bool | None:
        """Return the value the user picked for one of the model's options.

        Args:
            option_id: The id of a :class:`ModelOption`.

        Returns:
            The value, or ``None`` when the CLI's default applies.
        """
        return dict(self.model_options).get(option_id)


def turn_mode(mode: ChatMode, interaction_mode: InteractionMode) -> ChatMode:
    """Return the runtime mode that a turn runs with.

    A plan turn has Supervised permissions, the strictest ones, whatever the chat's own mode is: each command and
    each edit then needs the user's approval. The chat's stored mode does not change, so its next turn has it again.

    Args:
        mode: The chat's mode.
        interaction_mode: ``plan`` for a turn that asks for a plan only.

    Returns:
        The mode.
    """
    return ChatMode.SUPERVISED if interaction_mode == "plan" else mode


@dataclass(frozen=True)
class SessionConfig:
    """What a provider needs to open a chat session.

    Attributes:
        model: The provider-local model id (the part after ``<provider>/``).
        cwd: The chat's folder: the picked folder, else the per-chat scratch folder.
        mode: The T3 runtime mode. A ``plan`` turn always has the one of :func:`turn_mode`.
        mcp: Skynet's MCP server, added to the CLI's own MCP servers.
        system_prompt: Skynet's instructions, appended to the CLI's own prompt where the CLI allows it.
        command_note: What the main model must know beside a slash command, also part of ``system_prompt``. It
            never joins a text that starts with ``/``: a CLI can put that text in a command template and run it in a
            shell. A CLI with no other channel for it yields ``COMMAND_NOTE_REFUSED``.
        subagent_prompt: The instructions of a subagent the CLI starts, in place of ``system_prompt``.
        resume_id: The provider session id from an earlier turn of this chat, if any.
        env: Extra environment variables (allow-listed by the caller).
        options: The composer's effort and fast mode.
        interaction_mode: ``plan`` asks for a plan only.
        code_mode: Turn on the CLI's own code mode. ``False`` leaves the CLI as the user set it up.
        leave_session: Do not go on in ``resume_id``: end its kept CLI, start none and report ``resume_failed``.
        plan_required: Fail a ``plan`` turn when the agent offers no plan mode, instead of only asking for a plan.
        attachments: The turn's files; providers without ``attachments`` get them as paths in the prompt.
        fork: Open a new session that copies ``resume_id``'s history, so the old session stays as it is.
        rollback_turns: Drop this many of the last turns from ``resume_id`` before the prompt.
        title_message: The first message of a new chat, for a CLI that names its sessions; empty asks no title.
        title: The chat's title in Skynet, for a CLI that lists its sessions by name; empty leaves the CLI's own.
        keep_alive: Keep the CLI up after the turn for the chat's next turn, where the provider can.
        login_generation: The Claude Code sign-out count read before the login token in ``env``;
            ``None`` reads the current count. A CLI started under an older count is not kept.
        wake: Stream the turn that the chat's kept CLI began by itself, with no user message.
        on_wake: Called when the kept CLI begins a turn by itself, as after its background tasks end.
            Returns the task that streams it, if there is one.
        subagent: Whether an agent started the turn, not the user.
        on_background_end: Called with the background work that ended between turns, or was lost with the kept CLI,
            and with a notice when the kept CLI's own reply was lost.
        launcher: Start this program in the place of the CLI's own program, for one turn of an optimization run.
            The turn then uses and leaves no kept CLI.
        tools: Whether the model may use tools. OpenCode's session holds the rule. The ACP CLIs and fx
            get no permission. The other CLIs take it as a launch flag.
        prompt_suggestions: Whether Claude Code writes the user's next message after the turn, which is one more
            small model call. The other CLIs get it from :mod:`core.local.cli_suggestion`.
    """

    model: str
    cwd: Path
    mode: ChatMode
    mcp: McpEndpoint
    system_prompt: str = ""
    command_note: str = ""
    subagent_prompt: str = ""
    resume_id: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    options: TurnOptions = field(default_factory=TurnOptions)
    interaction_mode: InteractionMode = "default"
    code_mode: bool = False
    leave_session: bool = False
    plan_required: bool = False
    attachments: tuple[Attachment, ...] = ()
    fork: bool = False
    rollback_turns: int = 0
    title_message: str = ""
    title: str = ""
    keep_alive: bool = False
    login_generation: int | None = None
    wake: bool = False
    subagent: bool = False
    on_wake: Callable[[], asyncio.Task[None] | None] | None = field(default=None, compare=False)
    on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = field(default=None, compare=False)
    launcher: Path | None = None
    tools: bool = True
    prompt_suggestions: bool = False

    def __post_init__(self) -> None:
        """Set the mode of :func:`turn_mode`. Every CLI turn has this config, so no provider can plan with more."""
        object.__setattr__(self, "mode", turn_mode(self.mode, self.interaction_mode))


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
    """Assistant reasoning text. ``replaces`` is the tail of the reasoning sent before that ``text`` replaces.

    ``parent_call_id`` names the subagent call whose reasoning this is, so it shows only in that subagent's chat.
    """

    text: str
    replaces: str = ""
    parent_call_id: str | None = None
    type: Literal["reasoning_delta"] = "reasoning_delta"


def unsent_text(text: str, sent: str) -> str:
    """Return the part of a full text that its deltas did not send.

    Args:
        text: The full text.
        sent: The deltas so far, joined.

    Returns:
        The rest of the text, or an empty string when the text does not start with ``sent``.
    """
    # A delta can end inside an emoji, and only the UTF-16 forms of the two texts then have the same start.
    whole, start = (part.encode("utf-16-le", "surrogatepass") for part in (text, sent))
    return whole[len(start) :].decode("utf-16-le", "surrogatepass") if whole.startswith(start) else ""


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
    # For a ``subagent`` row: whether the provider's ``stop_subagent`` can stop this one subagent.
    stoppable: bool = True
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


MAX_TOOL_IMAGE_BYTES = 20 * 1024 * 1024
"""The largest image of a tool that a chat keeps."""


@dataclass(frozen=True)
class ToolImage:
    """An image that a tool made or returned, or why the app has none."""

    data: bytes = b""
    problem: Literal["", "too_large", "unreadable"] = ""


@dataclass(frozen=True)
class ToolFinished:
    """A tool call ends."""

    call_id: str
    output: str
    is_error: bool = False
    changes: tuple[FileChange, ...] = ()
    exit_code: int | None = None
    # The tool started work that goes on after this result, such as a background subagent.
    background: bool = False
    # For ``background`` work: whether the provider can stop it alone.
    stoppable: bool = True
    images: tuple[ToolImage, ...] = ()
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
    # The user may leave the question empty.
    optional: bool = False
    # An MCP server asks, so the card has a button that declines; see ``elicitation.ACTION``.
    skippable: bool = False
    # The question takes only accept or decline. ``link`` is a page that the user opens first.
    confirm: bool = False
    link: str = ""
    # The most options that the CLI takes; see ``max_selections``.
    max_selections: int | None = None


def max_selections(limit: Any, options: int) -> int | None:
    """Return the limit of a question's picks that the card must show (T3 ``maxSelections``).

    Args:
        limit: The limit that the CLI sent.
        options: How many options the question has.

    Returns:
        The limit; ``None`` when the CLI sent none, or one that the options cannot pass.
    """
    return limit if type(limit) is int and 0 < limit < options else None


@dataclass(frozen=True)
class UserInputRequested:
    """The CLI asks the user questions. Answer with ``ChatProvider.respond_input``."""

    request_id: str
    questions: tuple[InputQuestion, ...]
    type: Literal["user_input_requested"] = "user_input_requested"


@dataclass(frozen=True)
class RequestWithdrawn:
    """The CLI no longer waits for an approval or questions it asked; their card goes away, and the turn goes on."""

    request_id: str
    type: Literal["request_withdrawn"] = "request_withdrawn"


@dataclass(frozen=True)
class PlanStep:
    """One step of the CLI's to-do list. ``active_form`` is the text shown while the step runs (Claude ``activeForm``)."""

    step: str
    status: Literal["pending", "in_progress", "completed"]
    active_form: str = ""


@dataclass(frozen=True)
class PlanUpdated:
    """The CLI's to-do list changed (Claude ``TodoWrite``, Codex ``turn/plan/updated``). Carries the whole list.

    ``superseded`` is T3's plan status for a plan the CLI removed: the UI hides it.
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


class ContextItem(NamedTuple):
    """One named part of a context row, such as a file or a tool. It never holds the part's text."""

    name: str
    tokens: int
    # The connector of a connector tool; empty for other items.
    source: str = ""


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
    # Only Claude Code reports these, from its ``get_context_usage`` answer (SKY-1334).
    auto_compact_threshold: int | None = None
    buffer_tokens: int | None = None
    # ``(row id, tokens)`` pairs; empty when the CLI gives only a total.
    rows: tuple[tuple[str, int], ...] = ()
    # ``(row id, items)`` pairs for the rows with known parts, largest item first (SKY-1456).
    row_items: tuple[tuple[str, tuple[ContextItem, ...]], ...] = ()
    # Who counted ``rows``: the CLI itself, or Skynet's local tokenizer. ``None`` without rows.
    count_method: Literal["cli", "estimate"] | None = None
    # The cache writes inside ``input_tokens``; they cost more than plain input (SKY-1353).
    cache_write_tokens: int = 0
    # The counts are one total for all of the turn's model calls, not one call's (SKY-1353).
    turn_total: bool = False
    type: Literal["usage_updated"] = "usage_updated"


@dataclass(frozen=True)
class ContextCompacting:
    """The CLI started to compact the session's context, or stopped without a result."""

    active: bool = True
    type: Literal["context_compacting"] = "context_compacting"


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
    kind: Literal["retry", "rate_limit", "deprecation", "other", "session_restarted", "approval_ended"] = "other"
    retry_in_s: float | None = None
    type: Literal["notice"] = "notice"


# For a CLI that would read ``SessionConfig.command_note`` as part of the user's command.
COMMAND_NOTE_REFUSED = Notice(
    "warning",
    "This agent reads all text beside a command as part of the command, so it did not get the tagged models. "
    "To use them, send the request without the command.",
)


# For a CLI that gave no command list, so Skynet cannot tell a command from plain text.
COMMAND_LIST_MISSING = Notice(
    "warning",
    "This agent gave no command list, so it got your text as you typed it. It can read the text as a plain message.",
)


# For a command that opened a new session of the CLI: a command must be the whole message, so the chat's
# earlier messages could not go with it.
COMMAND_WITHOUT_HISTORY = Notice(
    "info",
    "The command ran in a new session, without the earlier messages of this chat. "
    "The agent gets them with your next message.",
)


# These two have no text: each app words them by their kind, and an app that does not know the kind shows nothing.
# The CLI could not resume its session, so a new one got the chat's history as text.
SESSION_RESTARTED = Notice("info", "", "session_restarted")
# The CLI asks again for an action that the user allowed for the session.
APPROVAL_ENDED = Notice("info", "", "approval_ended")


@dataclass(frozen=True)
class CommandsListed:
    """The CLI reported its slash commands: the whole list, in place of an earlier one.

    ``rows`` are ``{name, description, hint, aliases}`` as the CLI wrote them, so they are untrusted text.
    ``full`` is false when the CLI still loads some of its commands.
    """

    rows: tuple[dict[str, Any], ...]
    full: bool = True
    type: Literal["commands_listed"] = "commands_listed"


@dataclass(frozen=True)
class UsageLimitReached:
    """The account's plan limit blocks the turn. ``resets_at`` is in epoch seconds, when the CLI gives it.

    ``window`` names the limit when it stops one model only; ``None`` stops the whole account.
    ``window_label`` names the limit for the user only (``five_hour``, ``weekly``); no account choice reads it.
    """

    resets_at: float | None = None
    window: str | None = None
    window_label: str | None = None
    type: Literal["usage_limit_reached"] = "usage_limit_reached"


@dataclass(frozen=True)
class PromptSuggestions:
    """Next prompts the CLI suggests (Claude ``prompt_suggestion``)."""

    suggestions: tuple[str, ...]
    type: Literal["prompt_suggestions"] = "prompt_suggestions"


@dataclass(frozen=True)
class BackgroundEnded:
    """Work that a tool call left running in the background ended. ``call_id`` can be a call of an earlier turn.

    ``reason`` is a code that says why lost work ended. ``output`` is the end of
    a command's output, or a subagent's summary. ``report`` is what a subagent
    reported at its end; a host that gives no report leaves it empty. ``title``
    names the work for the agent's next turn; a CLI that tells its own model
    about the end leaves it empty.
    """

    call_id: str
    outcome: BackgroundOutcome
    reason: str | None = None
    exit_code: int | None = None
    output: str = ""
    report: str = ""
    title: str = ""
    type: Literal["background_ended"] = "background_ended"


@dataclass(frozen=True)
class SessionTitled:
    """The title the CLI wrote for a new session (Claude ``generate_session_title``)."""

    title: str
    type: Literal["session_titled"] = "session_titled"


@dataclass(frozen=True)
class ToolsListed:
    """Every tool the CLI offers its model, by the CLI's own names. The chat draws these names in the agent's text."""

    names: tuple[str, ...]
    type: Literal["tools_listed"] = "tools_listed"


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
    ``joined`` marks a turn that also holds a turn the CLI began by itself, so
    the session has more prompts than the caller sent.
    ``signed_out`` marks an error for which the CLI's own typed code says that
    nobody is signed in. It is never read from the error text.
    ``unknown_command`` is the typed name of a slash command that the CLI does not have. The
    provider ended the turn before the text could go to the model as a plain message.
    """

    resume_id: str | None
    stop_reason: Literal["end_turn", "interrupted", "error"] = "end_turn"
    error: str | None = None
    resume_failed: bool = False
    joined: bool = False
    signed_out: bool = False
    unknown_command: str = ""
    type: Literal["turn_completed"] = "turn_completed"


ProviderEvent = (
    TextDelta
    | ReasoningDelta
    | ToolStarted
    | ToolOutputDelta
    | ToolFinished
    | ApprovalRequested
    | UserInputRequested
    | RequestWithdrawn
    | PlanUpdated
    | ProposedPlan
    | UsageUpdated
    | ContextCompacting
    | ContextCompacted
    | Notice
    | UsageLimitReached
    | PromptSuggestions
    | BackgroundEnded
    | SessionTitled
    | ToolsListed
    | GoalUpdated
    | CommandsListed
    | TurnCompleted
)


@dataclass(frozen=True)
class ModelOptionChoice:
    """One value of a select :class:`ModelOption`."""

    id: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class ModelOption:
    """One setting a model has beside its effort and fast mode, as the CLI names it (T3 ``optionDescriptors``).

    A setting that decides what the agent may do without asking is never one of these.

    Attributes:
        id: The id the turn sends back in ``TurnOptions.model_options``.
        label: The name the user sees.
        description: What it does, when the CLI says so.
        choices: The values of a select; empty for an on/off setting.
        default: The value in force when the user picks none; ``None`` when the CLI does not say.
    """

    id: str
    label: str
    description: str = ""
    choices: tuple[ModelOptionChoice, ...] = ()
    default: str | bool | None = None

    def row(self) -> dict[str, object]:
        """Return the option as the model menu's JSON.

        Returns:
            The select or boolean descriptor.
        """
        common: dict[str, object] = {"id": self.id, "label": self.label, "description": self.description}
        if not self.choices:
            return {**common, "type": "boolean", "default": self.default}
        choices = [{"id": one.id, "label": one.label, "description": one.description} for one in self.choices]
        return {**common, "type": "select", "choices": choices, "default": self.default}


@dataclass(frozen=True)
class ProviderModel:
    """One model a provider offers."""

    id: str
    label: str
    # The effort levels the CLI takes for this model, lowest first; empty hides the effort control.
    efforts: tuple[str, ...] = ()
    # Whether the CLI takes fast mode for this model, when the provider has ``fast_mode`` at all.
    fast: bool = True
    # The chat modes the CLI can run, strict to free (T3 ``supportedRuntimeModes``).
    modes: tuple[ChatMode, ...] = tuple(ChatMode)
    # Whether the CLI itself names this model as its default.
    default: bool = False
    # The model's own settings beside effort and fast mode.
    options: tuple[ModelOption, ...] = ()


class SignedOutModels(list[ProviderModel]):
    """The models of a CLI that itself said that nobody is signed in to it.

    ``list_models`` returns this type only on that clear answer. A CLI that failed, gave no answer
    or has no such answer returns a plain list.
    """


class ChatProvider(Protocol):
    """One CLI chat session. An instance serves one turn; the caller closes it after ``TurnCompleted``.

    ``run_turn`` yields events until exactly one ``TurnCompleted``. It must not
    raise for CLI failures: it yields ``TurnCompleted(stop_reason="error")``.
    """

    provider_id: str

    def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Start the CLI, send one user message and stream the turn's events.

        Args:
            config: The session settings.
            prompt: The user message.

        Returns:
            The turn's events, ending with one ``TurnCompleted``.
        """
        ...

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an ``ApprovalRequested`` event.

        Args:
            request_id: The event's request id.
            decision: The user's decision.
        """
        ...

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event.

        Args:
            request_id: The event's request id.
            answers: Question id to the picked labels or the typed text.

        Returns:
            Whether the CLI got the answers.
        """
        ...

    async def steer(self, text: str) -> bool:
        """Add a user message to the running turn.

        Args:
            text: The user message.

        Returns:
            ``False`` when the CLI cannot take it now.
        """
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
        """Stop the subagent that a ``subagent`` tool call started.

        Args:
            call_id: The tool call's id.

        Returns:
            The subagent's confirmed outcome, or ``None`` when the CLI does not know the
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
        """Return whether the CLI binary is on this host.

        Returns:
            Whether the CLI is installed.
        """
        ...

    async def list_models(self) -> list[ProviderModel]:
        """Return the CLI's models, read from the CLI the way T3 reads them.

        Returns:
            The models the CLI offers.
        """
        ...

    def create(self) -> ChatProvider:
        """Return a new session object.

        Returns:
            A new ``ChatProvider`` for one chat turn.
        """
        ...
