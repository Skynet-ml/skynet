"""Run a Mac app chat on the GitHub Copilot CLI (``copilot --acp``), as T3 Code does.

Ported from T3 Code ``packages/provider-acp-registry`` (``copilotAcp.ts`` and
the Copilot registry flavor): the launch command, the ``plan`` client
capability, ``alwaysSetModel``, HTTP MCP servers and the restart after a lost
session (``isCopilotLostSessionError``), the subagent tool calls
(``extractCopilotSubagentUpdate``), the routing of a subagent's text and
tools under its task item, the MCP and search identity of its tools, the end
of background tasks, compactions, and the end of a turn at ``assistant.idle``
(``makeCopilotSubagentRouting``). Copilot sets no session mode; the client
policy answers its approvals from the chat mode.
"""

from __future__ import annotations

from typing import Any

from core.local import cli_settings
from core.local.chat_providers.acp import AcpChatProvider, AcpError, AcpProviderFactory
from core.local.chat_providers.base import (
    ContextCompacted,
    ProviderEvent,
    ToolFinished,
    ToolKind,
    TurnCompleted,
    UsageLimitReached,
)
from core.local.claude_code import search_path
from core.local.cli_probe import cli_env

_META_KEY = "github.com/copilot"
_SESSION_EVENT = "github.com/copilot/sessionEvent"
# T3 ``copilotClientCapabilitiesMeta``: the opt-in raw feed that names each chunk's subagent task.
_CLIENT_META = {
    _META_KEY: {
        "events": [
            "subagent.started",
            "subagent.completed",
            "subagent.failed",
            "assistant.message_delta",
            "assistant.reasoning_delta",
            "session.compaction_complete",
            "assistant.turn_start",
            "assistant.idle",
            "tool.execution_start",
            "session.error",
        ]
    }
}
# The codes for a used-up plan. A rate limit is one too when its code starts with ``user_``: it names the
# allowance that ran out (T3 ``turnFailure``). Another rate limit and ``capacity`` pass after a short time.
_LIMIT_CODES = frozenset(
    {
        "quota_exceeded",
        "session_quota_exceeded",
        "free_quota_exceeded",
        "overage_limit_reached",
        "billing_not_configured",
        "additional_spend_limit_reached",
    }
)
_SEARCH_TOOLS = {"glob", "grep", "rg"}
_DELTA_KINDS = {"agent_message_chunk": "assistant.message_delta", "agent_thought_chunk": "assistant.reasoning_delta"}


def _is_background(tool: dict[str, Any] | None) -> bool:
    """Tell whether a tool call launches a background subagent task.

    Args:
        tool: The tracked tool call, or ``None``.

    Returns:
        Whether its input is a task in ``background`` mode.
    """
    raw = tool.get("rawInput") if tool is not None else None
    return isinstance(raw, dict) and isinstance(raw.get("agent_type"), str) and raw.get("mode") == "background"


class CopilotChatProvider(AcpChatProvider):
    """One chat session on ``copilot --acp``."""

    provider_id = "copilot"
    binary = "copilot"
    # T3: Copilot CLI 1.0.105 rejects stdio MCP servers from the client.
    mcp_over_http = True
    accepts_unadvertised_http_mcp = True
    # T3: session/new reports a built-in default, not the model Copilot runs.
    always_set_model = True

    def launch_args(self) -> list[str]:
        """Return the Copilot ACP argument.

        Returns:
            The arguments.
        """
        return ["--acp"]

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment plus the user's variables for Copilot.

        Returns:
            The environment.
        """
        return {**cli_env(), **cli_settings.user_env(self.provider_id), "PATH": search_path()}

    def client_capabilities(self) -> dict[str, Any]:
        """Add the ``plan`` capability that T3's registry flavors send.

        Returns:
            The capabilities.
        """
        return {**super().client_capabilities(), "plan": {}, "_meta": _CLIENT_META}

    def _reset(self) -> None:
        """Clear the subagent routing with the rest of the process state."""
        super()._reset()
        # The last raw delta as (event type, text, task call id): it names the ACP chunk that follows.
        self._delta: tuple[str, str, str | None] | None = None
        self._task_by_agent: dict[str, str] = {}
        # T3 ``CopilotToolIdentity`` by call id: the MCP server and tool, or None for a search tool.
        self._tool_identity: dict[str, tuple[str, str] | None] = {}
        # Whether Copilot reported foreground work in this turn; only then can its idle end the turn.
        self._working = False
        # The message of the last ``session.error``, until Copilot works again.
        self._error: str | None = None

    def prompt_failure(self, error: AcpError) -> str:
        """Describe a failed prompt in Copilot's own words, which only its session event has in full.

        Args:
            error: The ``session/prompt`` error.

        Returns:
            The message.
        """
        return self._error or super().prompt_failure(error)

    async def watch_prompt_outcome(self) -> Any:
        """Prepare the check for a prompt that ends as usual after an error of the session.

        Returns:
            An async callable that returns the error's message or ``None``.
        """
        self._error = None

        async def check(_result: dict[str, Any]) -> str | None:
            """Return the error that Copilot did not recover from.

            Args:
                _result: The prompt's result.

            Returns:
                The message, or ``None``.
            """
            return self._error

        return check

    def notification_events(self, method: str, params: dict[str, Any]) -> list[ProviderEvent]:
        """Route and settle from the raw Copilot session events (T3 ``registerExtensions``).

        Args:
            method: The notification method.
            params: Its params.

        Returns:
            A background task's end or a compaction; the subagent routing only rewrites the ACP
            updates that follow.
        """
        if method != _SESSION_EVENT:
            return []
        kind, agent_id = params.get("type"), params.get("agentId")
        data = raw if isinstance(raw := params.get("data"), dict) else {}
        root = params.get("sessionId") == self._session_id
        if kind in ("assistant.message_delta", "assistant.reasoning_delta") and isinstance(
            data.get("deltaContent"), str
        ):
            # Copilot 1.0.114+ names a subagent's deltas only by agentId, without parentToolCallId.
            task = data.get("parentToolCallId")
            if not isinstance(task, str):
                task = self._task_by_agent.get(agent_id) if isinstance(agent_id, str) else None
            self._delta = (str(kind), data["deltaContent"], task)
        elif kind == "subagent.started" and isinstance(agent_id, str) and isinstance(data.get("toolCallId"), str):
            self._task_by_agent[agent_id] = data["toolCallId"]
        elif kind == "tool.execution_start" and isinstance(call_id := data.get("toolCallId"), str):
            server = data["mcpServerName"].strip() if isinstance(data.get("mcpServerName"), str) else ""
            tool = data["mcpToolName"].strip() if isinstance(data.get("mcpToolName"), str) else ""
            if server and tool:
                self._tool_identity[call_id] = (server, tool)
            elif data.get("toolName") in _SEARCH_TOOLS:
                self._tool_identity[call_id] = None
        elif kind in ("subagent.completed", "subagent.failed"):
            if isinstance(agent_id, str):
                self._task_by_agent.pop(agent_id, None)
            return self._finish_task(data, kind == "subagent.failed") if root else []
        # Copilot sends no ACP compaction_update; agentId marks a subagent's own compaction.
        # Older Copilot builds report a successful compaction without `outcome`.
        elif (
            kind == "session.compaction_complete"
            and root
            and agent_id is None
            and data.get("success") is True
            and data.get("outcome") in (None, "applied")
        ):
            return [ContextCompacted()]
        # The prompt's own error ends the turn; this event is the only one that names the limit.
        elif kind == "session.error" and root:
            message, code = data.get("message"), str(data.get("errorCode"))
            if agent_id is None and isinstance(message, str) and message.strip():
                self._error = message.strip()
            if (
                data.get("errorType") == "quota"
                or code in _LIMIT_CODES
                or (data.get("errorType") == "rate_limit" and code.startswith("user_"))
            ):
                return [UsageLimitReached()]
        # Copilot holds session/prompt while an attached async shell runs (github/copilot-cli#5293).
        elif kind in ("assistant.turn_start", "assistant.idle") and root and agent_id is None:
            self._report_foreground_work(kind == "assistant.idle", data.get("aborted") is True)
        return []

    def _finish_task(self, data: dict[str, Any], failed: bool) -> list[ProviderEvent]:
        """End a running task's subagent item (T3 ``finishSubagent``).

        As in T3, this also ends a foreground task, and its later tool result is dropped.

        Args:
            data: The ``subagent.completed`` or ``subagent.failed`` data.
            failed: Whether the subagent failed.

        Returns:
            The item's ``ToolFinished``, or nothing when no open task matches.
        """
        call_id = data.get("toolCallId")
        if not isinstance(call_id, str) or call_id in self._finished:
            return []
        tool = self._tools.get((str(self._session_id), call_id))
        if tool is None or self.tool_kind(tool) != "subagent":
            return []
        self._finished.add(call_id)
        error = data.get("error")
        return [ToolFinished(call_id, error if isinstance(error, str) else "", failed)]

    def _report_foreground_work(self, idle: bool, aborted: bool) -> None:
        """End the turn when Copilot goes idle after it started work in it (T3 ``reportForegroundWork``).

        Args:
            idle: Whether Copilot reported ``assistant.idle``, not ``assistant.turn_start``.
            aborted: Whether the event reports an aborted turn.
        """
        if aborted or not self._prompting or self._interrupting:
            return
        if not idle:
            self._working = True
            self._error = None
        elif self._working:
            # An idle from before this turn's work cannot end it: it needs a turn_start during this turn.
            self._working = False
            if self._error is not None:
                self._queue_closed_tools("failed")
                self._queue_end(TurnCompleted(self._session_id, "error", self._error))
                return
            self._end_turn("end_turn")

    def normalize_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Move a subagent's chunk or tool call into its task's child session (T3 ``normalizeSessionUpdate``).

        Args:
            params: The notification params.

        Returns:
            The params, with the child session id when a subagent sent the update.
        """
        update = raw if isinstance(raw := params.get("update"), dict) else {}
        kind = update.get("sessionUpdate")
        task: str | None = None
        if kind in _DELTA_KINDS:
            delta, self._delta = self._delta, None
            content = raw if isinstance(raw := update.get("content"), dict) else {}
            if delta is not None and delta[0] == _DELTA_KINDS[kind] and content.get("text") == delta[1]:
                task = delta[2]
        elif kind in ("tool_call", "tool_call_update"):
            meta = raw if isinstance(raw := update.get("_meta"), dict) else {}
            agent_id = raw.get("agentId") if isinstance(raw := meta.get(_META_KEY), dict) else None
            task = self._task_by_agent.get(agent_id) if isinstance(agent_id, str) else None
            call_id = update.get("toolCallId")
            if isinstance(call_id, str) and call_id in self._tool_identity:
                # Copilot's tool_call reports MCP calls and glob/grep as kind "read" under a flattened title.
                identity = self._tool_identity[call_id]
                if update.get("status") in ("completed", "failed"):
                    del self._tool_identity[call_id]
                fix = (
                    {"kind": "search"}
                    if identity is None
                    else {"_meta": {**meta, "serverId": identity[0], "toolName": identity[1]}}
                )
                params = {**params, "update": {**update, **fix}}
        if task is None:
            return params
        child = f"copilot-task:{task}"
        self._subagents[child] = task
        return {**params, "sessionId": child}

    def normalize_tool(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Keep a background task open after its launch (T3 ``extractCopilotSubagentUpdate``).

        Args:
            tool: The tracked tool call.

        Returns:
            The tool call; a completed background task stays in progress until ``subagent.completed``.
        """
        if tool.get("status") == "completed" and _is_background(tool):
            return {**tool, "status": "in_progress"}
        return tool

    def tool_kind(self, tool: dict[str, Any]) -> ToolKind:
        """Mark Copilot's task tool calls as subagent items (T3 ``extractCopilotSubagentUpdate``).

        Args:
            tool: The shown tool call.

        Returns:
            The item type.
        """
        raw = tool.get("rawInput")
        if isinstance(raw, dict) and isinstance(raw.get("agent_type"), str) and isinstance(raw.get("prompt"), str):
            return "subagent"
        return super().tool_kind(tool)


PROVIDER = AcpProviderFactory(CopilotChatProvider, "GitHub Copilot")
