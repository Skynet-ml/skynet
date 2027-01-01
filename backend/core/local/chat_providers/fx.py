"""Run a Mac app chat on the user's own ``fx`` CLI through ``fx acp`` (ACP), as T3 Code does.

Ported from T3 Code: ``packages/provider-fx/src/server/acpSupport.ts`` (modes,
permission disposition, model and effort selection), ``adapter.ts`` (the fx
ACP flavor), ``status.ts`` (model listing) and the shared ACP runtime in
``packages/provider-acp/src/server`` (session setup, permission answers, Stop,
``runtimeModel.ts`` session updates and ``elicitationForm.ts`` questions).

ACP is JSON-RPC 2.0, one JSON object per line on stdio. The Skynet MCP server
reaches fx as an HTTP entry in ``session/new`` / ``session/load``, so the token
is in no file and no argument, and ``~/.fx/mcp.json`` is never written. Like
T3, the session also asks fx to load the user's own ``~/.fx/mcp.json`` servers.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import json
import re
import tempfile
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.async_tasks import log_failure
from core.local import cli_settings, tool_images
from core.local.chat_providers.acp import (
    later_prompt_open,
    other_prompt_open,
    steer_refused,
    steer_taken,
    structured_changes,
)
from core.local.chat_providers.base import (
    COMMAND_LIST_MISSING,
    COMMAND_NOTE_REFUSED,
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    Notice,
    PlanStep,
    PlanUpdated,
    ProposedPlan,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    SessionTitled,
    SignedOutModels,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    max_selections,
    mcp_name,
)
from core.local.chat_providers.kept_clis import kill_cli, record_cli, stop_cli
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_accounts import listing_env
from core.local.cli_commands import LiveCommands, acp_command_rows
from core.local.cli_probe import cli_env
from core.platform_compat import IS_WINDOWS, new_group_kwargs

PROVIDER_ID = "fx"
DEFAULT_MODEL = "default"
FULL_ACCESS_MODE = "full-access"
# fx 0.0.13 calls automatic review ``code``; later fx calls it ``auto``.
_AUTO_MODE_IDS = ("auto", "code")
# The instructions that each fx session holds. Each turn is a new process, so this outlives the chat session.
_MAX_INSTRUCTED = 512
_INSTRUCTED: OrderedDict[str, str] = OrderedDict()
# T3's FX_DEFAULT_EFFORT_LEVELS, for a model whose levels fx does not list.
_FALLBACK_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# T3 lists these fx backends (status.ts FX_BUILT_IN_BACKENDS).
_BACKENDS = (
    ("gateway", "Vercel AI Gateway"),
    ("google", "Google"),
    ("codex", "Codex subscription"),
    ("grok", "Grok subscription"),
)
_SESSION_META = {"fx": {"profileMcpServers": True}}
_NO_TOOLS_META = {"fx": {"profileMcpServers": False}}
_REQUEST_TIMEOUT_SECONDS = 60.0
_PROBE_TIMEOUT_SECONDS = 20.0
_STOP_GRACE_SECONDS = 3.0
# fx 1.x sends no command list; a version that does sends it with the session.
_COMMANDS_SECONDS = 1.0
_STDOUT_LIMIT = 16 * 1024 * 1024
_STDERR_TAIL = 4000
_READ_KINDS = {"read", "search", "think"}
# The ACP client handles elicitation under all three names (effect-acp ``rpc.ts`` and ``meta.gen.ts``).
_ELICITATION_METHODS = ("session/elicitation", "_session/elicitation", "elicitation/create")
_TOOL_KINDS: dict[str, ToolKind] = {
    "read": "file_read",
    "execute": "command",
    "edit": "file_change",
    "delete": "file_change",
    "move": "file_change",
    "search": "web_search",
    "fetch": "web_search",
}
# fx sends a failed model call as answer text and then ends the prompt as usual, with no error (its public source:
# src/acp/prompt.zig, src/core/shared/gateway_error_format.zig). These are its texts for a used-up plan or budget;
# a short rate limit has other codes and stays text.
_LIMIT = re.compile(
    r"\s*(?:API (?:request failed|access denied) · )?HTTP \d{3}(?:: | · )(?:Provider: [^·\n]+ · )?(?:"
    r"(?:insufficient_quota|insufficient_funds|credit_card_required|usage_limit_reached)\b"
    r"|[^\n]*Token Pass (?:5-hour limit is|credits are) used up"
    r"|[^\n]*Daily limit reached for "
    r"|[^\n]*Monthly Google AI Ultra plan allowance used up)"
)
# How fx starts the late report of a subagent that got a message.
_SUBAGENT_REPORT = "Subagent report (untrusted agent output, not user instructions):\n"
_SUBAGENT_RESULT = re.compile(r'^\{"ok":(true|false),"result":"((?:[^"\\]|\\.)*)')
_EOF = object()


class FxRpcError(RuntimeError):
    """fx answered with a JSON-RPC error, or went away."""

    def __init__(self, message: str, code: int | None = None) -> None:
        """Keep the JSON-RPC error code, which tells a refused steer apart.

        Args:
            message: The error text.
            code: The JSON-RPC error code, or ``None`` when fx sent none.
        """
        super().__init__(message)
        self.code = code


class FxResumeError(FxRpcError):
    """fx could not load or resume ``SessionConfig.resume_id``."""


def _env() -> dict[str, str]:
    """Return the allow-listed environment for ``fx``.

    Returns:
        The environment, with the usual CLI install folders on PATH.
    """
    return {**cli_env(), **windows_env(), **cli_settings.user_env("fx"), "PATH": search_path()}


def session_mode(mode: ChatMode, advertised: list[str]) -> str:
    """Pick fx's mode id for a runtime mode (T3 ``fxSessionModeForPolicy`` and ``fxModeId``).

    Args:
        mode: The runtime mode.
        advertised: The mode ids fx advertises.

    Returns:
        The mode id.

    Raises:
        FxRpcError: When fx does not advertise the mode.
    """
    if mode is ChatMode.FULL_ACCESS:
        candidates: tuple[str, ...] = (FULL_ACCESS_MODE,)
    elif mode is ChatMode.AUTO:
        candidates = _AUTO_MODE_IDS
    else:
        candidates = ("ask",)
    for candidate in candidates:
        if candidate in advertised:
            return candidate
    raise FxRpcError(f"fx cannot run in mode {candidates[0]}; it advertises {', '.join(advertised) or 'no modes'}")


def auto_allows(mode: ChatMode, tool_kind: str) -> bool:
    """Return whether a permission request is answered without the user (T3 ``fxPermissionDisposition``).

    Args:
        mode: The runtime mode.
        tool_kind: The ACP tool kind.

    Returns:
        ``True`` to allow it at once; ``False`` to ask the user.
    """
    if mode is ChatMode.AUTO:
        return False
    return mode is ChatMode.FULL_ACCESS or tool_kind in _READ_KINDS


def _option(options: list[dict[str, Any]], *kinds: str) -> str | None:
    """Return the id of the first offered option of the given kinds.

    Args:
        options: The request's permission options.
        *kinds: The option kinds, in order of preference.

    Returns:
        The option id, or ``None``.
    """
    for kind in kinds:
        for option in options:
            if option.get("kind") == kind:
                return str(option["optionId"])
    return None


def permission_outcome(options: list[dict[str, Any]], decision: ApprovalDecision) -> dict[str, Any]:
    """Build the ``session/request_permission`` answer (T3 ``selectPermissionOptionId``).

    Args:
        options: The request's permission options.
        decision: The user's answer.

    Returns:
        The ACP outcome; ``cancelled`` when no option fits.
    """
    kinds = {
        ApprovalDecision.ACCEPT: ("allow_once",),
        ApprovalDecision.ACCEPT_FOR_SESSION: ("allow_always", "allow_once"),
        ApprovalDecision.DECLINE: ("reject_once",),
        ApprovalDecision.CANCEL: (),
    }[decision]
    option_id = _option(options, *kinds)
    if option_id is None:
        return {"outcome": {"outcome": "cancelled"}}
    return {"outcome": {"outcome": "selected", "optionId": option_id}}


def _approval_kind(tool_call: dict[str, Any]) -> ApprovalKind:
    """Classify a permission request by its ACP tool kind.

    Args:
        tool_call: The request's ``toolCall``.

    Returns:
        The approval kind.
    """
    kind = tool_call.get("kind")
    if kind == "execute":
        return "command"
    if kind in ("edit", "delete", "move"):
        return "file_change"
    if kind in _READ_KINDS:
        return "file_read"
    return "mcp_tool" if str(tool_call.get("name") or "").startswith("mcp") else "other"


def _select_values(options: list[dict[str, Any]], option_id: str) -> tuple[str | None, list[str]]:
    """Read a select config option's current value and allowed values.

    Args:
        options: The session's ``configOptions``.
        option_id: The option id.

    Returns:
        The current value (``None`` when the option is absent) and the allowed values.
    """
    for option in options:
        if option.get("id") == option_id and option.get("type") == "select":
            values = [str(entry["value"]) for entry in option.get("options") or [] if "value" in entry]
            return option.get("currentValue"), values
    return None, []


def _texts(content: Any) -> list[str]:
    """Return the text of each text block in a tool call's ACP content.

    Args:
        content: The ``content`` list.

    Returns:
        The texts, in order.
    """
    texts = []
    for entry in content if isinstance(content, list) else []:
        inner = entry.get("content") if isinstance(entry, dict) else None
        if isinstance(inner, dict) and isinstance(inner.get("text"), str):
            texts.append(inner["text"])
    return texts


def tool_kind(update: dict[str, Any]) -> ToolKind:
    """Classify a tool call (T3 ``canonicalItemTypeFromAcpToolKind``, fx ``subagent``, ``mcp__`` names).

    Args:
        update: The ``tool_call`` update.

    Returns:
        The tool kind.
    """
    name = str(update.get("name") or "")
    if name == "subagent":
        return "subagent"
    if re.match(r"^mcp__.+?__.+$", name, re.IGNORECASE):
        return "mcp_tool"
    return _TOOL_KINDS.get(str(update.get("kind") or ""), "other")


def file_changes(content: Any) -> tuple[FileChange, ...]:
    """Read the ``diff`` blocks of a tool call as file changes.

    Args:
        content: The ``content`` list.

    Returns:
        One change per v1 diff with a path (no ``oldText`` means a new file), and one per v2 ``changes`` entry.
    """
    entries = [entry for entry in content if isinstance(entry, dict)] if isinstance(content, list) else []
    changes = []
    for entry in entries:
        found = structured_changes(entry, entries)
        if found is not None:
            changes.extend(found)
            continue
        if entry.get("type") != "diff" or not isinstance(entry.get("path"), str):
            continue
        old = entry.get("oldText")
        new = str(entry.get("newText") or "")
        diff = "".join(
            difflib.unified_diff(
                str(old or "").splitlines(keepends=True),
                new.splitlines(keepends=True),
                f"a/{entry['path']}",
                f"b/{entry['path']}",
            )
        )
        changes.append(FileChange(entry["path"], "add" if old is None else "modify", diff))
    return tuple(changes)


def was_cancelled(update: dict[str, Any]) -> bool:
    """Return whether fx reports a tool call as cancelled (T3 ``fxToolCallWasCancelled``).

    Args:
        update: The ``tool_call_update``.

    Returns:
        Whether the call was cancelled rather than failed.
    """
    texts = _texts(update.get("content"))
    if texts:
        if re.match(r"^Cancelled\.?$", texts[0]):
            return True
        error = _json_object(texts[0]).get("error")
        if isinstance(error, dict) and (
            error.get("code") == "Cancelled" or (error.get("details") or {}).get("error") == "Cancelled"
        ):
            return True
    result = update.get("command_result")
    # fx also uses indeterminate status for real failures, whose error JSON can be clipped.
    return (
        isinstance(result, dict)
        and result.get("exit_code") is None
        and result.get("signal") is None
        and result.get("timed_out") is False
        and result.get("termination_indeterminate") is True
        and not any(re.match(r'^\s*\{\s*"error"\s*:', text) for text in texts)
    )


def _json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, or return an empty one.

    Args:
        text: The text.

    Returns:
        The object; ``{}`` when the text is not a JSON object.
    """
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def subagent_outcome(text: str) -> tuple[bool, str | None] | None:
    """Read fx's ``{"ok", "result"}`` subagent reply, also when fx clipped it (T3 ``fxSubagentOutcome``).

    Args:
        text: The tool call's first text.

    Returns:
        ``(ok, result)``; a clipped result ends with an ellipsis. ``None`` when the text is no reply.
    """
    whole = _json_object(text)
    if isinstance(whole.get("ok"), bool) and (whole.get("result") is None or isinstance(whole["result"], str)):
        return whole["ok"], whole.get("result")
    clipped = _SUBAGENT_RESULT.match(text)
    if clipped is None:
        return None
    fragment = clipped.group(2)
    prefix: str | None = None
    for candidate in (fragment, re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", fragment)):
        with contextlib.suppress(ValueError):
            prefix = json.loads(f'"{candidate}"')
            break
    cut = text[clipped.end() : clipped.end() + 1] != '"'
    return clipped.group(1) == "true", None if prefix is None else f"{prefix}{'…' if cut else ''}"


def subagent_request(raw: Any) -> dict[str, Any] | None:
    """Read a ``subagent`` call's request, flat or under ``request``.

    Args:
        raw: The call's ``rawInput``.

    Returns:
        The request with ``action`` ``run`` or ``message``, or ``None``.
    """
    request = raw.get("request", raw) if isinstance(raw, dict) else None
    if not isinstance(request, dict):
        return None
    if request.get("action") == "run" and isinstance(request.get("task"), str):
        return request
    if (
        request.get("action") == "message"
        and isinstance(request.get("agent"), str)
        and isinstance(request.get("message"), str)
    ):
        return request
    return None


def subagent_result(update: dict[str, Any], status: str) -> tuple[str, bool]:
    """Return a finished ``subagent`` call's reply and whether it failed (T3 ``extractFxSubagentUpdate``).

    Args:
        update: The ``tool_call_update``.
        status: The ACP status, ``completed`` or ``failed``.

    Returns:
        The reply text and whether the subagent failed.
    """
    texts = _texts(update.get("content"))
    text = texts[0] if texts else None
    outcome = subagent_outcome(text) if text is not None else None
    failed = status == "failed" or (outcome is not None and not outcome[0])
    error = _json_object(text).get("error") if text is not None else None
    error = error if isinstance(error, dict) else {}
    details = value if isinstance(value := error.get("details"), dict) else {}
    result = (
        (outcome[1] if outcome is not None else None)
        or details.get("error")
        or error.get("message")
        or error.get("code")
        or text
        or ""
    )
    return str(result), failed


def subagent_message_sent(request: dict[str, Any] | None, result: str) -> bool:
    """Tell whether fx only delivered a message to a subagent, whose report comes later (T3 ``sentOnly``).

    Args:
        request: The call's request.
        result: The call's reply.

    Returns:
        Whether a report still comes.
    """
    if request is None or request["action"] != "message" or request.get("report") == "never":
        return False
    agent = request["agent"]
    delivered = result.startswith((f"Sent to {agent}", f"{agent} is busy, so the message waits"))
    return delivered and "report rule is never" not in result


def subagent_report(update: dict[str, Any]) -> tuple[str, bool] | None:
    """Read a subagent's late report from an update of the message call (T3 ``fxSubagentReport``).

    Args:
        update: The ``tool_call_update``.

    Returns:
        The report and whether the subagent failed, or ``None`` when the update has no report.
    """
    texts = _texts(update.get("content"))
    if not texts or not texts[0].startswith(_SUBAGENT_REPORT):
        return None
    report = _json_object(texts[0][len(_SUBAGENT_REPORT) :])
    outcome = report.get("outcome")
    if outcome not in ("completed", "failed", "cancelled", "interrupted", "lost"):
        return None
    return str(report.get("output") or ""), outcome != "completed"


def plan_steps(entries: Any) -> tuple[PlanStep, ...]:
    """Map an ACP ``plan`` update's entries to plan steps (T3 ``normalizePlanStepStatus``).

    Args:
        entries: The ``entries`` list.

    Returns:
        The steps; an empty entry becomes ``Step n``. T3 drops a cancelled entry: it is no outstanding
        work, and a plan step has no cancelled status.
    """
    steps = []
    for index, entry in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(entry, dict) or entry.get("status") == "cancelled":
            continue
        content = str(entry.get("content") or "").strip()
        raw = entry.get("status")
        status = (
            "completed" if raw == "completed" else "in_progress" if raw in ("in_progress", "inProgress") else "pending"
        )
        steps.append(PlanStep(content or f"Step {index + 1}", status))
    return tuple(steps)


def _block_text(block: Any) -> str:
    """Return the text of one ACP content block.

    Args:
        block: The content block.

    Returns:
        Its text, or ``""``.
    """
    return block["text"] if isinstance(block, dict) and isinstance(block.get("text"), str) else ""


def _nonblank(value: Any) -> str | None:
    """Return a trimmed string that is not blank.

    Args:
        value: Any value.

    Returns:
        The trimmed string, or ``None``.
    """
    return value.strip() if isinstance(value, str) and value.strip() else None


@dataclass
class _Field:
    """One form field: how to type its answer and which option labels it accepts."""

    kind: str
    values: dict[str, str] = field(default_factory=dict)
    allows_empty: bool = True
    integer: bool = False
    min_items: int = 0
    max_items: float = float("inf")


def _enum_options(entries: Any) -> list[tuple[str, str, str]] | None:
    """Make options from a plain ``enum`` (T3 ``enumOptions``).

    Args:
        entries: The ``enum`` list.

    Returns:
        ``(label, description, value)`` options, or ``None`` when the list is not all strings.
    """
    if not isinstance(entries, list) or not entries or not all(isinstance(value, str) for value in entries):
        return None
    counts: dict[str, int] = {}
    for value in entries:
        counts[value.strip()] = counts.get(value.strip(), 0) + 1
    labels = [value.strip() if value.strip() and counts[value.strip()] == 1 else json.dumps(value) for value in entries]
    if len(set(labels)) != len(labels):
        labels = [json.dumps(value) for value in entries]
    return [(label, label, value) for label, value in zip(labels, entries, strict=True)]


def _titled_options(entries: Any) -> list[tuple[str, str, str]] | None:
    """Make options from ``oneOf`` / ``anyOf`` entries with ``const`` and ``title`` (T3 ``titledOption``).

    Args:
        entries: The entries.

    Returns:
        ``(label, description, value)`` options, or ``None`` when an entry has no string ``const``.
    """
    if not isinstance(entries, list) or not entries:
        return None
    options = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("const"), str):
            return None
        label = _nonblank(entry.get("title")) or _nonblank(entry["const"]) or json.dumps(entry["const"])
        options.append((label, _nonblank(entry.get("description")) or label, entry["const"]))
    if len({label for label, _, _ in options}) == len(options):
        return options
    counts: dict[str, int] = {}
    for label, _, _ in options:
        counts[label] = counts.get(label, 0) + 1
    relabeled = [
        option if counts[option[0]] == 1 else (json.dumps(option[2]), json.dumps(option[2]), option[2])
        for option in options
    ]
    if len({label for label, _, _ in relabeled}) == len(relabeled):
        return relabeled
    return [(json.dumps(value), json.dumps(value), value) for _, _, value in options]


def _parse_field(prop: dict[str, Any]) -> tuple[_Field, list[tuple[str, str, str]]] | None:
    """Read one schema property as a field and its options (T3 ``parseField``).

    Args:
        prop: The JSON-schema property.

    Returns:
        The field and its options, or ``None`` when the property cannot be asked.
    """
    kind = prop.get("type")
    if kind == "string":
        if prop.get("enum") is None and prop.get("oneOf") is None:
            min_length = prop.get("minLength")
            return _Field("text", allows_empty=not (isinstance(min_length, int) and min_length > 0)), []
        options = (
            _titled_options(prop["oneOf"]) if isinstance(prop.get("oneOf"), list) else _enum_options(prop.get("enum"))
        )
        if options is None:
            return None
        return _Field("choice", {label: value for label, _, value in options}), options
    if kind == "array":
        items = prop.get("items") if isinstance(prop.get("items"), dict) else None
        if items is not None and items.get("type") == "string":
            options = _enum_options(items.get("enum"))
        elif items is not None and items.get("type") is None:
            options = _titled_options(items.get("anyOf"))
        else:
            options = None
        if options is None:
            return None
        values = {label: value for label, _, value in options}
        min_items = prop["minItems"] if isinstance(prop.get("minItems"), int) else 0
        max_items = prop["maxItems"] if isinstance(prop.get("maxItems"), int) else float("inf")
        if max_items == 0 or min_items > max_items or min_items > len(set(values.values())):
            return None
        return _Field("multi", values, min_items=min_items, max_items=max_items), options
    if kind == "boolean":
        options = [("true", "Yes", "true"), ("false", "No", "false")]
        return _Field("boolean", {"true": "true", "false": "false"}), options
    if kind in ("number", "integer"):
        return _Field("number", integer=kind == "integer"), []
    return None


def _typed(spec: _Field, answer: list[str]) -> Any:
    """Type one answer as its field declares (T3 ``typedAnswer``).

    Args:
        spec: The field.
        answer: The user's answer: selected labels, or one typed text.

    Returns:
        The typed value, or ``None`` when the answer does not fit.
    """
    first = answer[0] if answer else ""
    if spec.kind == "text":
        return first if first != "" or spec.allows_empty else None
    if spec.kind == "boolean":
        return {"true": True, "false": False}.get(first)
    if spec.kind == "number":
        try:
            number = float(first.strip())
        except ValueError:
            return None
        if number != number or number in (float("inf"), float("-inf")):
            return None
        if spec.integer and not number.is_integer():
            return None
        return int(number) if number.is_integer() else number
    if spec.kind == "choice":
        return spec.values.get(first) if first in spec.values else first if first in spec.values.values() else None
    picked = []
    for label in answer:
        value = spec.values.get(label, label if label in spec.values.values() else None)
        if value is not None and value not in picked:
            picked.append(value)
    if not picked and answer:
        return None
    return picked if spec.min_items <= len(picked) <= spec.max_items else None


@dataclass
class ElicitationForm:
    """An ACP form elicitation as questions, and the answer content they make (T3 ``parseElicitationForm``)."""

    questions: tuple[InputQuestion, ...]
    fields: dict[str, _Field]
    companions: dict[str, str]
    required: set[str]
    allow_other: bool

    def content(self, answers: dict[str, list[str]]) -> dict[str, Any] | None:
        """Type the answers as the schema declares them.

        Args:
            answers: The user's answers by question id.

        Returns:
            The elicitation content; ``None`` when a required field has no valid answer, or picked
            choices do not fit the field.
        """
        folded = set(self.companions.values())
        content: dict[str, Any] = {}
        for field_id, spec in self.fields.items():
            if field_id in folded:
                continue
            answer = answers.get(field_id)
            typed = None if answer is None else _typed(spec, answer)
            companion_id = self.companions.get(field_id)
            if typed is not None:
                content[field_id] = typed
            elif companion_id is not None and answer is not None:
                text = _typed(self.fields[companion_id], answer)
                if text is not None:
                    content[companion_id] = text
            elif self.allow_other and spec.kind == "choice" and answer and answer[0].strip():
                content[field_id] = answer[0]
            elif field_id in self.required or (answer and spec.kind == "multi"):
                return None
        return content


def parse_form(schema: Any, message: str, allow_other: bool = False) -> ElicitationForm | None:
    """Turn a form elicitation's schema into questions (T3 ``parseElicitationForm``).

    Args:
        schema: The ``requestedSchema``.
        message: The elicitation's message, the question text for fields with no description.
        allow_other: Whether single choices take typed text (``cognition.ai/allowOther``).

    Returns:
        The form, or ``None`` when a field cannot be asked.
    """
    schema = schema if isinstance(schema, dict) else {}
    required = {key for key in schema.get("required") or [] if isinstance(key, str)}
    props = value if isinstance(value := schema.get("properties"), dict) else {}
    fields: dict[str, _Field] = {}
    parsed: list[tuple[str, dict[str, Any], list[tuple[str, str, str]]]] = []
    for field_id, prop in props.items():
        result = _parse_field(prop) if isinstance(prop, dict) else None
        if result is None or _nonblank(field_id) != field_id:
            return None
        fields[field_id] = result[0]
        parsed.append((field_id, prop, result[1]))
    companions: dict[str, str] = {}
    for field_id, spec in fields.items():
        if spec.kind != "choice" or field_id in required:
            continue
        for candidate in (f"{field_id}__other", f"{field_id}_other"):
            if candidate in fields and fields[candidate].kind == "text" and candidate not in required:
                companions[field_id] = candidate
                break
    folded = set(companions.values())
    questions = []
    for field_id, prop, options in parsed:
        if field_id in folded:
            continue
        questions.append(
            InputQuestion(
                field_id,
                _nonblank(prop.get("description")) or message,
                _nonblank(prop.get("title")) or "",
                tuple(InputOption(label, description) for label, description, _ in options),
                fields[field_id].kind == "multi",
                max_selections=max_selections(fields[field_id].max_items, len(options)),
            )
        )
    return ElicitationForm(tuple(questions), fields, companions, required, allow_other)


@dataclass
class _Pending:
    """One permission request that waits for the user."""

    rpc_id: Any
    options: list[dict[str, Any]]


@dataclass
class _Tool:
    """What the session knows of one running tool call."""

    kind: ToolKind
    output: str = ""
    # The request of a ``subagent`` call.
    request: dict[str, Any] | None = None
    # Whether fx only said that the message went out, so the subagent's report still comes on this call.
    sent: bool = False


class FxChatSession:
    """One chat session on ``fx acp``. See ``base.ChatProvider``."""

    provider_id = PROVIDER_ID

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; ``fx acp`` starts on the first turn.

        Args:
            binary: The ``fx`` binary; ``None`` finds it on this host.
        """
        self._binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._mode: ChatMode = ChatMode.SUPERVISED
        # A turn with no tools, such as a suggestion, refuses each permission request, also a read.
        self._no_tools = False
        self._in_turn = False
        self._reset()

    def _reset(self) -> None:
        """Set the state that a new process starts with."""
        self._session_id: str | None = None
        self._stderr = bytearray()
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._waiters: dict[int, asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[str, _Pending] = {}
        self._forms: dict[str, tuple[Any, ElicitationForm]] = {}
        self._tools: dict[str, _Tool] = {}
        self._compactions: dict[str, str] = {}
        # T3 marks a removed plan superseded, so the last steps of each plan id stay known.
        self._plans: dict[str, tuple[PlanStep, ...]] = {}
        self._prompts: list[asyncio.Task[bool]] = []
        self._turn_ended = False
        # fx's text about a used-up plan, held back until the turn ends or goes on.
        self._limit_text = ""
        self._interrupting = False
        self._steering = False
        self._images = False
        self._holds_instructions = False
        self._modes: list[str] = []
        self._mode_id: str | None = None
        self._config_options: list[dict[str, Any]] = []
        self._commands = LiveCommands()

    async def _start(self, cwd: Path, env: dict[str, str], launcher: Path | None = None) -> dict[str, Any]:
        """Start ``fx acp`` and run the ACP handshake.

        Args:
            cwd: The process's working folder.
            env: The process environment.
            launcher: The program to start in the place of ``fx``.

        Returns:
            The ``initialize`` result.

        Raises:
            FxRpcError: When the binary is missing or the handshake fails.
        """
        binary = str(launcher) if launcher else self._binary or find_cli("fx")
        if binary is None:
            raise FxRpcError("the fx CLI is not installed")
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            "acp",
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        record_cli(self._proc)
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]
        return await self._request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                    "elicitation": {"form": {}},
                },
            },
        )

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message to fx.

        Args:
            message: The message.

        Raises:
            FxRpcError: When the process is gone.
        """
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise FxRpcError("fx is not running")
        async with self._write_lock:
            try:
                self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
                await self._proc.stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise FxRpcError("fx closed its input") from exc

    async def _request(
        self, method: str, params: dict[str, Any], wait_seconds: float | None = _REQUEST_TIMEOUT_SECONDS
    ) -> Any:
        """Send a request and wait for its result.

        Args:
            method: The method.
            params: The parameters.
            wait_seconds: Seconds to wait; ``None`` waits for as long as a prompt runs.

        Returns:
            The result.

        Raises:
            FxRpcError: On an error answer, a timeout, or when the process ends.
        """
        self._next_id += 1
        rpc_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[rpc_id] = future
        try:
            await self._send({"id": rpc_id, "method": method, "params": params})
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(wait_seconds):
                return await future
        except TimeoutError as exc:
            raise FxRpcError(f"{method} timed out") from exc
        finally:
            self._waiters.pop(rpc_id, None)

    async def _read_stdout(self) -> None:
        """Route every fx line until the process closes stdout."""
        assert self._proc is not None
        assert self._proc.stdout is not None
        try:
            async for line in self._proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await self._route(message)
        finally:
            for future in self._waiters.values():
                if not future.done():
                    future.set_exception(FxRpcError("fx stopped"))
                    # A request whose send fails now never awaits this answer, and asyncio would report it.
                    future.exception()
            self._events.put_nowait(_EOF)

    async def _read_stderr(self) -> None:
        """Keep the tail of stderr for the error message."""
        assert self._proc is not None
        assert self._proc.stderr is not None
        async for line in self._proc.stderr:
            self._stderr += line
            del self._stderr[:-_STDERR_TAIL]

    async def _route(self, message: dict[str, Any]) -> None:
        """Dispatch one fx line: a result, a permission request or a session update.

        Args:
            message: The parsed line.
        """
        method = message.get("method")
        params = message.get("params") or {}
        if method is None:
            future = self._waiters.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                error = message.get("error")
                if error is not None:
                    code = error.get("code") if isinstance(error, dict) else None
                    future.set_exception(FxRpcError(str((error or {}).get("message") or error), code))
                else:
                    future.set_result(message.get("result"))
            return
        if "id" in message:
            if method == "session/request_permission" and self._in_turn:
                await self._on_permission(message["id"], params)
            elif method == "session/request_permission":
                await self._reply(message["id"], {"outcome": {"outcome": "cancelled"}})
            elif method in _ELICITATION_METHODS and self._in_turn:
                await self._on_elicitation(message["id"], params)
            elif method in _ELICITATION_METHODS:
                await self._reply(message["id"], {"action": "cancel"})
            else:
                with contextlib.suppress(FxRpcError):
                    await self._send(
                        {"id": message["id"], "error": {"code": -32601, "message": f"unsupported request {method}"}}
                    )
            return
        update = params.get("update") or {}
        if method == "session/update" and update.get("sessionUpdate") == "available_commands_update":
            # The list comes with the opened session, so before the turn starts and maybe before its id is known.
            if self._session_id in (None, params.get("sessionId")):
                rows = acp_command_rows(update)
                self._commands.take(rows)
                self._events.put_nowait(CommandsListed(rows))
            return
        if method == "session/update" and self._in_turn and params.get("sessionId") == self._session_id:
            self._on_update(update)

    async def _reply(self, rpc_id: Any, result: dict[str, Any]) -> bool:
        """Answer one fx request.

        Args:
            rpc_id: The request id.
            result: The result.

        Returns:
            Whether fx still ran to read it.
        """
        try:
            await self._send({"id": rpc_id, "result": result})
        except FxRpcError:
            return False
        return True

    async def _on_permission(self, rpc_id: Any, params: dict[str, Any]) -> None:
        """Allow a permission request by policy, or ask the user.

        Args:
            rpc_id: The request id.
            params: The ``session/request_permission`` parameters.
        """
        tool_call = params.get("toolCall") or {}
        options = params.get("options") or []
        if self._no_tools:
            await self._reply(rpc_id, permission_outcome(options, ApprovalDecision.DECLINE))
            return
        # T3 prefers allow-once, because allow-always can outlive the session.
        allow = _option(options, "allow_once", "allow_always")
        if auto_allows(self._mode, str(tool_call.get("kind") or "other")):
            # T3: a policy allow with no allow option answers cancelled.
            outcome = {"outcome": "cancelled"} if allow is None else {"outcome": "selected", "optionId": allow}
            await self._reply(rpc_id, {"outcome": outcome})
            return
        request_id = str(rpc_id)
        self._pending[request_id] = _Pending(rpc_id, options)
        raw = tool_call.get("rawInput")
        raw_input = raw if isinstance(raw, dict) else {}
        title = str(
            raw_input.get("command") or raw_input.get("path") or tool_call.get("title") or tool_call.get("name") or ""
        )
        server, tool = mcp_name(str(tool_call.get("name") or ""))
        self._events.put_nowait(
            ApprovalRequested(
                request_id,
                _approval_kind(tool_call),
                title,
                json.dumps(raw) if raw is not None else "",
                raw_input,
                mcp_server=server,
                mcp_tool=tool,
            )
        )

    async def _on_elicitation(self, rpc_id: Any, params: dict[str, Any]) -> None:
        """Ask the user a form elicitation's questions, or decline one that cannot be asked.

        T3 answers URL elicitations only for flavors with a URL handler; fx has none.

        Args:
            rpc_id: The request id.
            params: The elicitation parameters.
        """
        meta = value if isinstance(value := params.get("_meta"), dict) else {}
        form = (
            parse_form(
                params.get("requestedSchema"),
                str(params.get("message") or ""),
                meta.get("cognition.ai/allowOther") is True,
            )
            if params.get("mode", "form") == "form" and "requestedSchema" in params
            else None
        )
        if form is None:
            await self._reply(rpc_id, {"action": "decline"})
            return
        request_id = f"elicitation-{rpc_id}"
        self._forms[request_id] = (rpc_id, form)
        self._events.put_nowait(UserInputRequested(request_id, form.questions))

    def _on_update(self, update: dict[str, Any]) -> None:
        """Turn one ``session/update`` into chat events (T3 ``parseSessionUpdateEvent``).

        Args:
            update: The update.
        """
        kind = update.get("sessionUpdate")
        content = update.get("content") or {}
        if kind == "agent_message_chunk" and content.get("type") == "text" and _LIMIT.match(str(content.get("text"))):
            self._show_limit_text()
            self._limit_text = content["text"]
            return
        if kind in ("tool_call", "tool_call_update") or (
            kind in ("agent_message_chunk", "agent_thought_chunk") and _block_text(content).strip()
        ):
            # The turn went on, so the text is a part of the answer.
            self._show_limit_text()
        if kind == "agent_message_chunk" and content.get("type") == "text" and content.get("text"):
            self._events.put_nowait(TextDelta(content["text"]))
        elif kind == "agent_thought_chunk" and content.get("type") == "text" and content.get("text"):
            self._events.put_nowait(ReasoningDelta(content["text"]))
        elif kind in ("tool_call", "tool_call_update"):
            self._on_tool(update)
        elif kind == "plan":
            self._events.put_nowait(PlanUpdated(plan_steps(update.get("entries"))))
        elif kind == "plan_update" and isinstance(update.get("plan"), dict):
            self._on_plan_update(update["plan"])
        elif (
            kind == "plan_removed"
            and (steps := self._plans.pop(str(update.get("planId") or "").strip(), None)) is not None
        ):
            self._events.put_nowait(PlanUpdated(steps, status="superseded"))
        elif kind == "usage_update" and isinstance(update.get("used"), int):
            size = update.get("size")
            cost = value if isinstance(value := update.get("cost"), dict) else {}
            usd = cost.get("amount") if str(cost.get("currency") or "").strip().upper() == "USD" else None
            self._events.put_nowait(
                UsageUpdated(
                    update["used"],
                    size if isinstance(size, int) and size > 0 else None,
                    cost_usd=float(usd) if isinstance(usd, int | float) else None,
                )
            )
        elif kind == "compaction_summary_chunk":
            compaction_id = str(update.get("compactionId"))
            self._compactions[compaction_id] = self._compactions.get(compaction_id, "") + _block_text(content)
        elif kind == "compaction_update":
            self._on_compaction(update)
        elif kind == "session_info_update" and (session_title := _nonblank(update.get("title"))):
            self._events.put_nowait(SessionTitled(session_title.strip()))
        elif kind == "notice" and _nonblank(update.get("title")):
            severity = str(update.get("severity") or "info")
            level = severity if severity in ("warning", "error") else "info"
            description = _nonblank(update.get("description"))
            title = str(update["title"]).strip()[:1024]
            message = f"{title}: {description[:4096]}" if description else title
            self._events.put_nowait(Notice(level, message))  # type: ignore[arg-type]

    def _show_limit_text(self) -> None:
        """Show the held text about a used-up plan as answer text."""
        if self._limit_text:
            self._events.put_nowait(TextDelta(self._limit_text))
            self._limit_text = ""

    def _on_plan_update(self, plan: dict[str, Any]) -> None:
        """Turn an ACP ``plan_update`` into a to-do list or a proposed plan (T3 runtimeModel ``plan_update``).

        Args:
            plan: The update's plan; one with no id is ignored.
        """
        plan_id = str(plan.get("planId") or "").strip()
        if not plan_id:
            return
        plan_type = plan.get("type")
        if plan_type == "items" and isinstance(plan.get("entries"), list):
            steps = self._plans[plan_id] = plan_steps(plan["entries"])
            event: ProviderEvent = PlanUpdated(steps)
        elif plan_type == "markdown" and isinstance(plan.get("content"), str):
            event = ProposedPlan(plan["content"])
        elif plan_type == "file" and isinstance(plan.get("uri"), str):
            event = ProposedPlan(f"Plan file: {plan['uri']}")
        else:
            event = ProposedPlan(f"[Unsupported ACP plan content: {plan_type}]")
        self._events.put_nowait(event)

    def _on_tool(self, update: dict[str, Any]) -> None:
        """Turn a ``tool_call`` or ``tool_call_update`` into tool events.

        ACP resends a call's whole output on each update, so only the new tail goes out as a delta.

        Args:
            update: The update.
        """
        call_id = str(update.get("toolCallId"))
        tool = self._tools.get(call_id)
        if tool is None:
            kind = tool_kind(update)
            tool = self._tools[call_id] = _Tool(kind)
            raw = update.get("rawInput")
            raw_input = raw if isinstance(raw, dict) else {}
            name = str(update.get("name") or update.get("title") or "tool")
            title = str(update.get("title") or name)
            request = subagent_request(raw) if kind == "subagent" else None
            if request is not None:
                tool.request = raw_input = request
                title = request["agent"] if request["action"] == "message" else request["task"]
            server, tool_name = mcp_name(str(update.get("name") or ""))
            self._events.put_nowait(
                ToolStarted(call_id, name, title, raw_input, kind, mcp_server=server, mcp_tool=tool_name)
            )
        status = update.get("status")
        output = "\n".join(text for text in _texts(update.get("content")) if text)
        if tool.sent:
            report = subagent_report(update)
            if report is not None:
                del self._tools[call_id]
                self._finish_subagent(call_id, *report)
            return
        if status not in ("completed", "failed"):
            if output.startswith(tool.output) and len(output) > len(tool.output):
                self._events.put_nowait(ToolOutputDelta(call_id, output[len(tool.output) :]))
                tool.output = output
            return
        if tool.kind == "subagent":
            result, failed = subagent_result(update, status)
            if not failed and subagent_message_sent(tool.request, result):
                tool.sent, tool.output = True, result
                return
            del self._tools[call_id]
            self._finish_subagent(call_id, result, failed)
            return
        del self._tools[call_id]
        if was_cancelled(update):
            self._events.put_nowait(ToolFinished(call_id, "Cancelled", True))
            return
        images = tool_images.part_images(update.get("content"))
        if not output and not images and update.get("rawOutput") is not None:
            output = json.dumps(update["rawOutput"])
        result = update.get("command_result")
        exit_code = result.get("exit_code") if isinstance(result, dict) else None
        self._events.put_nowait(
            ToolFinished(
                call_id,
                output,
                status == "failed",
                file_changes(update.get("content")),
                exit_code if isinstance(exit_code, int) else None,
                images=images,
            )
        )

    def _finish_subagent(self, call_id: str, result: str, failed: bool) -> None:
        """End a subagent's item with its reply. fx streams no child frames, so T3 shows the reply as the transcript.

        Args:
            call_id: The call.
            result: The reply.
            failed: Whether the subagent failed.
        """
        if not failed and result:
            self._events.put_nowait(TextDelta(result, parent_call_id=call_id))
        self._events.put_nowait(ToolFinished(call_id, result, failed))

    def _on_compaction(self, update: dict[str, Any]) -> None:
        """Report a finished or failed context compaction (T3 ``compaction_update``).

        Args:
            update: The ``compaction_update``.
        """
        status = update.get("status")
        if status not in ("completed", "failed", "cancelled"):
            return
        streamed = self._compactions.pop(str(update.get("compactionId")), "")
        if status == "completed":
            summary = update.get("summary")
            if isinstance(summary, list):
                streamed = "\n".join(text for text in map(_block_text, summary) if text)
            # The summary can drop the instructions, so the next prompt sends them again.
            self._holds_instructions = False
            _INSTRUCTED.pop(str(self._session_id), None)
            self._events.put_nowait(ContextCompacted("auto", streamed))
            return
        error = update.get("error")
        reason = (error.get("message") if isinstance(error, dict) else error) or status
        self._events.put_nowait(Notice("error", f"Context compaction failed: {reason}"))

    async def _ensure_session(self, config: SessionConfig) -> None:
        """Start fx and its session, then set the turn's effort and mode.

        Args:
            config: The session config.
        """
        initialized = await self._start(config.cwd, {**_env(), **config.env}, config.launcher)
        capabilities = (initialized or {}).get("agentCapabilities") or {}
        # fx 0.0.18+ advertises steering; a ``session/prompt`` marked ``fx.steer`` then joins the turn.
        self._steering = ((capabilities.get("_meta") or {}).get("fx") or {}).get("steering") is True
        self._images = (capabilities.get("promptCapabilities") or {}).get("image") is True
        mcp = config.mcp
        # T3 sends HTTP MCP entries only to an agent that advertises them.
        servers = (
            [
                {
                    "type": "http",
                    "name": mcp.name,
                    "url": mcp.url,
                    "headers": [{"name": k, "value": v} for k, v in mcp.headers().items()],
                }
            ]
            if (capabilities.get("mcpCapabilities") or {}).get("http")
            else []
        )
        setup = {
            "cwd": str(config.cwd),
            "mcpServers": servers,
            "_meta": _NO_TOOLS_META if self._no_tools else _SESSION_META,
        }
        resume = "session/load" if capabilities.get("loadSession") else None
        if resume is None and (capabilities.get("sessionCapabilities") or {}).get("resume") is not None:
            resume = "session/resume"
        if config.resume_id and resume is None:
            raise FxResumeError("ACP agent does not advertise session/load or session/resume support")
        if config.resume_id and resume:
            try:
                result = await self._request(resume, {"sessionId": config.resume_id, **setup}) or {}
            except FxRpcError as exc:
                raise FxResumeError(str(exc)) from exc
            self._session_id = config.resume_id
        else:
            result = await self._request("session/new", setup)
            self._session_id = str(result["sessionId"])
        modes = result.get("modes") or {}
        self._modes = [str(mode["id"]) for mode in modes.get("availableModes") or []]
        self._mode_id = modes.get("currentModeId")
        self._config_options = result.get("configOptions") or []
        await self._apply_effort(config.options.effort)
        # A looser mode can let fx run a tool without a permission request.
        await self._apply_mode(ChatMode.SUPERVISED if self._no_tools else config.mode)

    async def _set_option(self, config_id: str, value: str) -> None:
        """Write one session config option and keep fx's updated option list.

        Args:
            config_id: The option id.
            value: The value.
        """
        result = await self._request(
            "session/set_config_option", {"sessionId": self._session_id, "configId": config_id, "value": value}
        )
        self._config_options = (result or {}).get("configOptions") or self._config_options

    async def _apply_effort(self, effort: str | None) -> None:
        """Write the composer's effort when fx offers it.

        Args:
            effort: The composer's effort; ``None`` leaves fx's own effort.
        """
        _, values = _select_values(self._config_options, "effort")
        if effort is not None and effort in values:
            await self._set_option("effort", effort)

    async def _apply_mode(self, mode: ChatMode) -> None:
        """Set fx's mode for the runtime mode (T3 ``withFxSessionMode``).

        fx reports ``ask`` on a new or loaded session but enforces its saved
        default until a client writes the mode, so the write always goes out.

        Args:
            mode: The runtime mode.
        """
        self._mode = mode
        target = session_mode(mode, self._modes)
        if self._mode_id != target:
            await self._request("session/set_mode", {"sessionId": self._session_id, "modeId": target})
        else:
            await self._set_option("mode", target)
        self._mode_id = target

    async def _select_model(self, model: str) -> None:
        """Select ``backend:model``, or a model of the current backend (T3 ``applyFxModelSelection``).

        ``default`` keeps the session's backend and model.

        Args:
            model: The model slug.
        """
        model = model.strip()
        if not model or model == DEFAULT_MODEL:
            return
        current_backend, backends = _select_values(self._config_options, "provider")
        backend, _, name = model.partition(":")
        if not name or backend not in backends:
            backend, name = "", model
        if backend and backend != current_backend:
            await self._set_option("provider", backend)
        current_model, _ = _select_values(self._config_options, "model")
        if name != current_model:
            await self._set_option("model", name)

    def _blocks(self, text: str, attachments: tuple[Attachment, ...]) -> list[dict[str, Any]]:
        """Build the prompt's content blocks: images inline when fx takes them, other files by path.

        Args:
            text: The prompt text.
            attachments: The turn's files.

        Returns:
            The ACP content blocks.
        """
        images = []
        paths = []
        for attachment in attachments:
            if self._images and attachment.mime_type.startswith("image/"):
                data = base64.b64encode(attachment.path.read_bytes()).decode()
                images.append({"type": "image", "mimeType": attachment.mime_type, "data": data})
            else:
                paths.append(f"- {attachment.name}: {attachment.path}")
        if paths:
            text = "\n\n".join(part for part in (text, "Attached files:\n" + "\n".join(paths)) if part)
        return [{"type": "text", "text": text}, *images] if text else images

    async def _prompt(self, blocks: list[dict[str, Any]], meta: dict[str, Any] | None = None) -> bool:
        """Run one ``session/prompt``; the answer of the turn's latest prompt queues the turn's end.

        T3 ``steersWithPrompt``: fx ends a steered prompt and carries the turn on under the steer.

        Args:
            blocks: The prompt's content blocks.
            meta: The steer prompt's ``_meta``; ``None`` for a plain prompt.

        Returns:
            Whether fx answered the prompt; ``False`` for an error, an exit and a Stop.
        """
        params: dict[str, Any] = {"sessionId": self._session_id, "prompt": blocks}
        if meta is not None:
            params["_meta"] = meta
        try:
            result = await self._request("session/prompt", params, None)
        except FxRpcError as exc:
            # The turn goes on under the prompt that is still open: the steer, or the one that the steer did not reach.
            if other_prompt_open(self._prompts):
                return False
            if self._interrupting:
                # A Stop can reach fx before the steer, which fx then refuses: the turn still stopped.
                self._end(TurnCompleted(self._session_id, "interrupted"), True, interrupted=True)
                return False
            if meta is not None and exc.code == -32600 and self._in_turn:
                # T3: the turn ended before it took the steer, so the steer starts the next prompt.
                return await self._prompt(blocks)
            self._end(TurnCompleted(self._session_id, "error", self._failure(str(exc))), True)
            return False
        stop = (result or {}).get("stopReason")
        answered = stop != "cancelled" and not self._interrupting
        if later_prompt_open(self._prompts):
            return answered
        if stop == "cancelled":
            self._end(TurnCompleted(self._session_id, "interrupted"), True, interrupted=True)
        elif stop in ("end_turn", "max_tokens", "max_turn_requests"):
            self._end(TurnCompleted(self._session_id), False)
        else:
            self._end(TurnCompleted(self._session_id, "error", f"fx stopped: {stop}"), True)
        return answered

    def _end(self, completed: TurnCompleted, failed: bool, interrupted: bool = False) -> None:
        """Queue the turn's open tools' ends and then its ``TurnCompleted``; later steers are refused.

        Args:
            completed: The turn's end.
            failed: Whether the prompt failed or was cancelled.
            interrupted: Whether the prompt was cancelled.
        """
        self._turn_ended = True
        if interrupted:
            self._show_limit_text()
        limit_text, self._limit_text = self._limit_text.strip(), ""
        self._queue_closed_tools(failed or bool(limit_text), interrupted=interrupted)
        if limit_text:
            self._events.put_nowait(UsageLimitReached())
            completed = TurnCompleted(self._session_id, "error", limit_text)
        self._events.put_nowait(completed)

    def _close_open_tools(self, failed: bool, interrupted: bool = False) -> list[ToolFinished]:
        """End the turn's open tools when its prompt ends.

        T3 ``terminalizeOpenForegroundTools`` and ``terminalizeOpenRunOwnedItems``: a completed or
        failed turn leaves subagent tools open, because their own events end them.

        Unlike T3, a completed turn also leaves a command open. Nothing proves that the command finished, so
        the turn shows it as lost.

        Args:
            failed: Whether the prompt failed or was cancelled.
            interrupted: Whether the prompt was cancelled; this also ends subagent tools.

        Returns:
            One ``ToolFinished`` for each open tool that ends with the prompt.
        """
        closed = []
        for call_id, tool in list(self._tools.items()):
            # fx ends a prompt only when its subagents are quiet, so no report comes after it (T3
            # ``subagentsIdleOnTurnCompletion``).
            if tool.kind == "subagent" and not interrupted and not tool.sent:
                continue
            if tool.kind == "command" and not failed:
                continue
            del self._tools[call_id]
            closed.append(ToolFinished(call_id, tool.output, failed))
        return closed

    def _queue_closed_tools(self, failed: bool, interrupted: bool = False) -> None:
        """Queue the ``ToolFinished`` events of the turn's open tools.

        Args:
            failed: Whether the prompt failed or was cancelled.
            interrupted: Whether the prompt was cancelled; this also ends subagent tools.
        """
        for event in self._close_open_tools(failed, interrupted):
            self._events.put_nowait(event)

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._no_tools = not config.tools
        try:
            await self._ensure_session(config)
            await self._select_model(config.model)
            text, known = await self._commands.resolve(prompt, _COMMANDS_SECONDS)
            # ACP has no system prompt field, so the instructions go with the session's first prompt. A slash
            # command goes out as typed, or fx does not read it as a command.
            instructions, session_id = config.system_prompt, str(self._session_id)
            instructed = not prompt.startswith("/") and _INSTRUCTED.get(session_id, "") != instructions
            if instructed and instructions:
                text = f"<instructions>\n{instructions}\n</instructions>\n\n<user_request>\n{text}\n</user_request>"
            blocks = self._blocks(text, config.attachments)
        except (FxRpcError, OSError, KeyError, TypeError) as exc:
            # Like codex: a failed resume lets the caller run the turn again in a new session.
            failed = isinstance(exc, FxResumeError)
            resume_id = None if failed else self._session_id or config.resume_id
            yield TurnCompleted(resume_id, "error", self._failure(str(exc)), resume_failed=failed)
            return
        if self._interrupting:
            # A Stop during the setup sends no prompt, so no tool runs after it.
            yield TurnCompleted(self._session_id or config.resume_id, "interrupted")
            return
        if known == "unlisted":
            yield COMMAND_LIST_MISSING
        if config.command_note and prompt.startswith("/"):
            yield COMMAND_NOTE_REFUSED
        self._tools = {}
        self._compactions = {}
        self._holds_instructions = instructed
        self._in_turn = True
        self._turn_ended = False
        self._limit_text = ""
        self._prompts = [asyncio.create_task(self._prompt(blocks))]
        try:
            while True:
                event = await self._events.get()
                if event is _EOF:
                    await self._wait_exit()
                    for closed in self._close_open_tools(True):
                        yield closed
                    yield TurnCompleted(self._session_id, "error", self._failure("fx stopped"))
                    return
                if isinstance(event, TurnCompleted) and event.stop_reason == "end_turn" and self._holds_instructions:
                    _INSTRUCTED[session_id] = instructions
                    if len(_INSTRUCTED) > _MAX_INSTRUCTED:
                        _INSTRUCTED.popitem(last=False)
                yield event
                if isinstance(event, TurnCompleted):
                    return
        finally:
            self._in_turn = False
            prompts, self._prompts = self._prompts, []
            for task in prompts:
                task.add_done_callback(log_failure)
                task.cancel()

    def _failure(self, reason: str) -> str:
        """Add the stderr tail to a failure reason.

        Args:
            reason: The failure.

        Returns:
            The reason, with the last stderr line when there is one.
        """
        tail = self._stderr.decode(errors="replace").strip().splitlines()
        return f"{reason}: {tail[-1]}" if tail else reason

    async def _wait_exit(self) -> None:
        """Give a dying process a moment to exit so its stderr is read."""
        if self._proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._proc.wait(), _STOP_GRACE_SECONDS)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*self._tasks[1:], return_exceptions=True), _STOP_GRACE_SECONDS)

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an ``ApprovalRequested`` event; ``CANCEL`` also interrupts the turn.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        pending = self._pending.pop(request_id, None)
        if pending is not None:
            await self._reply(pending.rpc_id, permission_outcome(pending.options, decision))
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event; answers that miss a required field cancel the form.

        Args:
            request_id: The event's request id; an unknown id is ignored.
            answers: The answers by question id: selected labels, or one typed text.

        Returns:
            Whether the CLI got the answers.
        """
        pending = self._forms.pop(request_id, None)
        if pending is None:
            return False
        rpc_id, form = pending
        content = form.content(answers)
        if content is None:
            await self._reply(rpc_id, {"action": "cancel"})
            return False
        return await self._reply(rpc_id, {"action": "accept", "content": content})

    async def steer(self, text: str) -> bool:
        """Add a message to the running turn with fx's steering prompt (T3 ``steerPromptMeta``).

        Args:
            text: The message.

        Returns:
            Whether fx took it (see ``steer_taken``); ``False`` with no running turn, a turn that ended or
            stops, or when fx does not advertise steering.
        """
        if not self._in_turn or self._turn_ended or self._interrupting or not self._steering:
            return False
        if self._session_id is None or steer_refused(self._prompts):
            return False
        blocks = [{"type": "text", "text": text}]
        self._prompts.append(asyncio.create_task(self._prompt(blocks, {"fx": {"steer": True}})))
        return await steer_taken(self._prompts)

    async def interrupt(self) -> None:
        """Stop the current turn with ``session/cancel``; open requests answer ``cancelled``."""
        self._interrupting = True
        self._commands.stop()
        if not self._in_turn or self._session_id is None:
            return
        pending, self._pending = self._pending, {}
        for request in pending.values():
            await self._reply(request.rpc_id, {"outcome": {"outcome": "cancelled"}})
        forms, self._forms = self._forms, {}
        for rpc_id, _ in forms.values():
            await self._reply(rpc_id, {"action": "cancel"})
        with contextlib.suppress(FxRpcError):
            await self._send({"method": "session/cancel", "params": {"sessionId": self._session_id}})

    async def close(self) -> None:
        """Kill fx's process group. Safe to call twice."""
        proc, self._proc = self._proc, None
        if proc is not None:
            await stop_cli(proc, _STOP_GRACE_SECONDS)
        tasks = [*self._tasks, *self._prompts]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        self._prompts = []

    async def _probe(self, args: list[str], env: dict[str, str], cwd: str) -> dict[str, Any]:
        """Run one ``fx ... --json`` command and parse its output.

        Args:
            args: The arguments after the binary.
            env: The environment.
            cwd: The working folder.

        Returns:
            The parsed object, or ``{}`` when the command fails.
        """
        binary = self._binary or find_cli("fx")
        if binary is None:
            return {}
        proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            *args,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            **new_group_kwargs(),
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), _PROBE_TIMEOUT_SECONDS)
        except TimeoutError:
            return {}
        finally:
            # Also on cancel: list_models cancels a slow probe, and fx runs in its own process group.
            await kill_cli(proc)
        try:
            parsed = json.loads(stdout)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    async def list_models(self, account_env: Mapping[str, str] | None = None) -> list[ProviderModel]:
        """List ``default`` and each signed-in backend's models (T3 ``status.ts``).

        Args:
            account_env: The variables of the account, or ``None`` for the first one.

        Returns:
            The models; only ``default`` when no backend is signed in or the CLI is missing.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-fx-", ignore_cleanup_errors=True) as folder:
            own = {**_env(), **(account_env or {})}
            status = await self._probe(["status", "--json"], own, folder)
            saved = status.get("model")
            modes = [ChatMode.SUPERVISED, ChatMode.AUTO]
            # fx 0.0.13 has no full access mode and refuses the turn.
            if any(isinstance(mode, dict) and mode.get("id") == FULL_ACCESS_MODE for mode in status.get("modes") or []):
                modes.append(ChatMode.FULL_ACCESS)
            default_label = f"Default ({saved})" if saved and saved != DEFAULT_MODEL else "Default"
            models = [ProviderModel(DEFAULT_MODEL, default_label, _FALLBACK_EFFORTS, modes=tuple(modes))]
            seen = {DEFAULT_MODEL}
            answers = {status.get("auth")}
            for backend, backend_name in _BACKENDS:
                # FX_MODEL=default lets fx answer for a backend with no saved model.
                env = {**own, "FX_PROVIDER": backend, "FX_MODEL": DEFAULT_MODEL}
                auth = (await self._probe(["status", "--json"], env, folder)).get("auth")
                answers.add(auth)
                if auth in (None, "", "missing"):
                    continue
                listed = await self._probe(["models", "--json"], env, folder)
                rows = {str(row.get("id")): row for row in listed.get("models") or [] if isinstance(row, dict)}
                for model_id in listed.get("ids") or []:
                    slug = f"{backend}:{model_id}"
                    if model_id and slug not in seen:
                        seen.add(slug)
                        row = rows.get(str(model_id), {})
                        efforts = row.get("efforts")
                        models.append(
                            ProviderModel(
                                slug,
                                f"{row.get('name') or model_id} ({backend_name})",
                                _FALLBACK_EFFORTS if efforts is None else tuple(efforts),
                                modes=tuple(modes),
                            )
                        )
        return SignedOutModels(models) if answers == {"missing"} else models


class _FxFactory:
    """The ``fx`` provider module hooks."""

    provider_id = PROVIDER_ID
    label = "fx"
    binary = "fx"
    # T3's fx spreads the ACP thread capabilities: canRollbackThread with no provider truncation.
    capabilities = frozenset(
        {"attachments", "auto_review", "effort", "interrupt", "replay_rollback", "steer", "user_input"}
    )

    def available(self) -> bool:
        """Return whether ``fx`` is on this host.

        Returns:
            Whether the binary was found.
        """
        return find_cli("fx") is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return the models of fx's first account.

        Returns:
            The models.
        """
        return await FxChatSession().list_models()

    async def list_account_models(self, account: str | None) -> list[ProviderModel]:
        """Return the models that the sign-in of one account gives.

        Args:
            account: The account, or ``None`` for the default.

        Returns:
            The models.
        """
        env = await asyncio.to_thread(listing_env, PROVIDER_ID, account)
        return await FxChatSession().list_models(env)

    def create(self) -> FxChatSession:
        """Return a new session.

        Returns:
            The session.
        """
        return FxChatSession()


# fx has no Windows version, and the registry leaves out a module with no provider.
if not IS_WINDOWS:
    PROVIDER = _FxFactory()
