"""Run a Mac app chat on the Kiro CLI (``kiro-cli acp``), as T3 Code does.

Ported from T3 Code ``packages/provider-kiro/src/server/``: ``acpSupport.ts``
(``KIRO_ACP_ARGS``, ``kiroAutopilotValue``, ``kiroPermissionDisposition``),
``constants.ts`` (``KIRO_SUPPORTED_RUNTIME_MODES``) and ``adapter.ts`` (the
hooks client capability, the late model option, ``kiroSteering`` and
``makeKiroSteeringNoteFilter``), and ``kiroApprovalOptions`` (Always allow only
without a one-time choice).

Kiro supports Supervised and Full access only; any other chat mode runs
Supervised, as in T3. Skynet's MCP server joins through the stdio bridge, as
T3's does.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from core.local import cli_settings
from core.local.chat_providers.acp import (
    AcpChatProvider,
    AcpError,
    AcpProviderFactory,
    Disposition,
    acp_disposition,
    option_choices,
    select_option,
)
from core.local.chat_providers.base import ApprovalDecision, ChatMode, ModelOption, ProviderModel, TurnOptions
from core.local.claude_code import search_path
from core.local.cli_probe import cli_env

_CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_CLAUDE_4_6_EFFORTS = ("low", "medium", "high", "max")
_GPT_5_6_EFFORTS = ("none", *_CLAUDE_EFFORTS)
# T3's KIRO_MODEL_EFFORT, from Kiro 2.32.0: a session names the levels of its current model only.
_MODEL_EFFORTS = {
    "claude-fable-5.1": _CLAUDE_EFFORTS,
    "claude-opus-5.5": _CLAUDE_EFFORTS,
    "claude-opus-5": _CLAUDE_EFFORTS,
    "claude-opus-4.8": _CLAUDE_EFFORTS,
    "claude-opus-4.7": _CLAUDE_EFFORTS,
    "claude-opus-4.6": _CLAUDE_4_6_EFFORTS,
    "claude-sonnet-5.5": _CLAUDE_EFFORTS,
    "claude-sonnet-5": _CLAUDE_EFFORTS,
    "claude-sonnet-4.6": _CLAUDE_4_6_EFFORTS,
    "gpt-5.6-sol": _GPT_5_6_EFFORTS,
    "gpt-5.6-terra": _GPT_5_6_EFFORTS,
    "gpt-5.6-luna": _GPT_5_6_EFFORTS,
    "kimi-k3": ("low", "high", "max"),
}
# A model that is newer than the table: its family and version.
_NEW_MODEL = re.compile(r"(claude-[a-z]+|gpt)-(\d+)(?:\.(\d+))?(?:-[a-z]+)?")
_EFFORT_OPTION = "effortLevel"
_AGENT_OPTION = "mode"
# T3's KIRO_MODEL_ADVERT_BOUND.
_MODEL_ADVERT_SECONDS = 2.0
_STEERING_NOTE = "[STEERING steer-"


def kiro_mode(mode: ChatMode) -> ChatMode:
    """Return the mode Kiro runs for a chat mode.

    Args:
        mode: The chat mode.

    Returns:
        ``FULL_ACCESS`` for Full access, else ``SUPERVISED``.
    """
    return ChatMode.FULL_ACCESS if mode is ChatMode.FULL_ACCESS else ChatMode.SUPERVISED


def model_efforts(model: str) -> tuple[str, ...]:
    """Return a model's thinking levels, also for a model that Kiro added after the table.

    Args:
        model: The model id from the session.

    Returns:
        The table's levels; a newer Claude or GPT model has the levels of its
        family, and any other model has none. Kiro refuses a wrong level and
        keeps its own, so the turn still runs.
    """
    if model in _MODEL_EFFORTS:
        return _MODEL_EFFORTS[model]
    if not (new := _NEW_MODEL.fullmatch(model)):
        return ()
    version = (int(new[2]), int(new[3] or 0))
    if new[1] == "gpt":
        return _GPT_5_6_EFFORTS if version > (5, 6) else ()
    return _CLAUDE_EFFORTS if version >= (5, 0) else ()


class _SteeringNoteFilter:
    """Drop the note for Kiro's own UI from a session's reply after a steer (T3 ``makeKiroSteeringNoteFilter``)."""

    def __init__(self) -> None:
        """Start with no held text, outside a note."""
        self._held = ""
        self._in_note = False

    def feed(self, text: str) -> str:
        """Take the next piece of the reply.

        Args:
            text: The piece.

        Returns:
            The text to show. An end that can be the start of a note waits for the next piece.
        """
        pending, self._held = self._held + text, ""
        visible = ""
        while pending:
            if self._in_note:
                _, end, pending = pending.partition("]")
                self._in_note = not end
                continue
            before, start, rest = pending.partition(_STEERING_NOTE)
            if start:
                visible += before.rstrip()
                pending = rest
                self._in_note = True
                continue
            longest = min(len(pending), len(_STEERING_NOTE) - 1)
            held = next((n for n in range(longest, 0, -1) if _STEERING_NOTE.startswith(pending[-n:])), 0)
            cut = len(pending) - held
            self._held = pending[cut:]
            return visible + pending[:cut]
        return visible


class KiroChatProvider(AcpChatProvider):
    """One chat session on ``kiro-cli acp``."""

    provider_id = "kiro"
    binary = "kiro-cli"
    # Kiro puts every MCP tool behind its own ``load_resource`` and shows the model only the tool names, so
    # Skynet's search hid the connectors: the model never saw the names inside that tool's description.
    capabilities = AcpChatProvider.capabilities | {"fork", "steer", "tool_search"}
    model_option_arrives_late = True
    # Its short rate limit says "Too many requests have been sent recently", and the plan's limit has no reset time.
    limit_texts = ("The monthly usage limit has been reached",)
    _wanted_model = ""

    def _reset(self) -> None:
        """Forget the process's state, also the steers that it read."""
        super()._reset()
        self._read_steers: set[str] = set()
        self._steer_news = asyncio.Event()
        self._note_filters: dict[Any, _SteeringNoteFilter] = {}

    def _queue_end(self, event: Any) -> None:
        """Queue an event of the turn's end and wake a steer that waits for Kiro to read it.

        Args:
            event: The event.
        """
        super()._queue_end(event)
        self._steer_news.set()

    async def steer(self, text: str) -> bool:
        """Queue a message for the running turn (T3 ``kiroSteering``).

        Kiro reads it at its next step and drops one that comes after the last step. T3 waits two seconds
        for that and then counts the message as taken, because its Stop waits for the steer; ours does not.

        Args:
            text: The message.

        Returns:
            ``False`` when the turn did not take the message, so it must go out as the next turn.
        """
        if not self._prompting or self._interrupting or self._turn_ended:
            return False
        try:
            result = await self._request("_session/steer", {"sessionId": self._session_id, "message": text})
        except AcpError:
            return False
        steer_id = result.get("messageId") if isinstance(result, dict) and result.get("queued") is True else None
        if not isinstance(steer_id, str):
            return False
        prompt = self._prompt_tasks[-1]
        # An exit of Kiro queues no end of the turn, but it fails the prompt.
        prompt.add_done_callback(lambda _prompt: self._steer_news.set())
        while steer_id not in self._read_steers and not prompt.done() and not self._turn_ended:
            self._steer_news.clear()
            await self._steer_news.wait()
        return steer_id in self._read_steers

    def normalize_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Note which steers Kiro read, and drop its steering note from the reply.

        Args:
            params: The notification params.

        Returns:
            The params to route.
        """
        update = params.get("update")
        if not isinstance(update, dict):
            return params
        session = params.get("sessionId")
        if update.get("sessionUpdate") == "session_info_update":
            meta = update.get("_meta")
            info = meta.get("kiro") if isinstance(meta, dict) else None
            info = info if isinstance(info, dict) else {}
            kind = info.get("kind")
            if kind == "steering_injected":
                self._note_filters[session] = _SteeringNoteFilter()
                self._read_steers.add(str(info.get("messageId")))
                self._steer_news.set()
            elif kind == "steering_cleared":
                self._note_filters.pop(session, None)
            return params
        note_filter, content = self._note_filters.get(session), update.get("content")
        if (
            note_filter is None
            or update.get("sessionUpdate") != "agent_message_chunk"
            or not isinstance(content, dict)
            or content.get("type") != "text"
            or not isinstance(content.get("text"), str)
        ):
            return params
        return {**params, "update": {**update, "content": {**content, "text": note_filter.feed(content["text"])}}}

    def supported_modes(self) -> tuple[ChatMode, ...]:
        """Return T3's ``KIRO_SUPPORTED_RUNTIME_MODES``.

        Returns:
            Supervised and Full access.
        """
        return (ChatMode.SUPERVISED, ChatMode.FULL_ACCESS)

    def _agent_option(self) -> dict[str, Any] | None:
        """Find Kiro's agent picker (T3 ``KIRO_AGENT_CONFIG_ID``).

        Returns:
            The session's option, or ``None``.
        """
        options = (option for option in self._config_options if isinstance(option, dict))
        return next((o for o in options if o.get("id") == _AGENT_OPTION and o.get("type") == "select"), None)

    async def _with_efforts(self, models: list[ProviderModel]) -> list[ProviderModel]:
        """Add the thinking levels from the table instead of the session, and the agent picker to every model.

        Args:
            models: The session's models.

        Returns:
            The models, each with the levels of :func:`model_efforts`.
        """
        modes = self.supported_modes()
        option = self._agent_option() or {}
        agents, current = option_choices(option), option.get("currentValue")
        # One agent is nothing to choose between.
        picker = (ModelOption("agent", "Agent", "", agents, current if isinstance(current, str) else None),)
        return [
            replace(model, efforts=model_efforts(model.id), modes=modes, options=picker if len(agents) > 1 else ())
            for model in models
        ]

    async def _apply_agent(self, options: TurnOptions) -> None:
        """Select the user's agent (T3 ``applyKiroAgent``).

        It goes out before the model, because a switch applies the agent's own model. The chat mode is written
        again after it, also when Kiro did not report a change, so an agent never brings its own ``autopilot``.

        Args:
            options: The turn's options.
        """
        picked, option = options.picked("agent"), self._agent_option()
        if option is None or not isinstance(picked, str) or option.get("currentValue") == picked:
            return
        if await self._set_option_value(_AGENT_OPTION, picked):
            for option in self._config_options:
                if isinstance(option, dict) and option.get("id") == "autopilot":
                    option["currentValue"] = None
            await self.apply_mode(self._mode)

    async def _apply_model(self, model: str) -> None:
        """Select the model and remember it for the effort write.

        Args:
            model: The model id; empty keeps the CLI default.
        """
        self._wanted_model = model
        await super()._apply_model(model)

    async def _apply_effort(self, effort: str | None) -> None:
        """Set ``effortLevel`` once Kiro reports the written model (T3 ``applyKiroEffort``).

        Kiro ignores the option before that and resets it on a model change.

        Args:
            effort: The effort, or ``None`` to keep Kiro's.
        """
        if not effort:
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_MODEL_ADVERT_SECONDS):
                while self._wanted_model and self._current_model() != self._wanted_model:
                    self._options_changed.clear()
                    await self._options_changed.wait()
        if self._wanted_model and self._current_model() != self._wanted_model:
            return
        # A refused level keeps Kiro's own and does not fail the turn.
        with contextlib.suppress(AcpError):
            await self._set_option_value(_EFFORT_OPTION, effort)

    def launch_args(self) -> list[str]:
        """Return the ``kiro-cli acp`` arguments.

        Returns:
            The arguments.
        """
        # T3 KIRO_ACP_ARGS: V3 is the engine T3 speaks; ``--auth-method=cli`` keeps tokens inside Kiro.
        return ["acp", "--agent-engine=v3", "--auth-method=cli"]

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment plus the user's variables for Kiro.

        Returns:
            The environment.
        """
        return {**cli_env(), **cli_settings.user_env(self.provider_id), "PATH": search_path()}

    def client_capabilities(self) -> dict[str, Any]:
        """Ask Kiro for its hook events, as T3 does.

        Returns:
            The capabilities.
        """
        return {**super().client_capabilities(), "_meta": {"kiro": {"hooks": {"enabled": True, "v2": True}}}}

    async def apply_mode(self, mode: ChatMode) -> None:
        """Set Kiro's ``autopilot`` option (T3 ``kiroAutopilotValue``); sessions start with it on.

        Args:
            mode: The chat mode.
        """
        await self._set_option_value("autopilot", "on" if kiro_mode(mode) is ChatMode.FULL_ACCESS else "off")

    def disposition(self, mode: ChatMode, cwd: Path, params: dict[str, Any]) -> Disposition:
        """Decide a permission request (T3 ``kiroPermissionDisposition``).

        Kiro's ``allow_always`` saves a consent rule for the whole workspace,
        so a policy approval without ``allow_once`` goes to the user.

        Args:
            mode: The chat mode.
            cwd: The chat folder.
            params: The request params.

        Returns:
            ``allow``, ``ask`` or ``deny``.
        """
        disposition = acp_disposition(kiro_mode(mode), cwd, params)
        options = params["options"] if isinstance(params.get("options"), list) else []
        offers_once = select_option(options, ApprovalDecision.ACCEPT) is not None
        return "ask" if disposition == "allow" and not offers_once else disposition

    def select_option(self, options: list[Any], decision: ApprovalDecision) -> str | None:
        """Prefer ``allow_once`` for Accept for session, since Kiro's ``allow_always`` outlives the chat.

        Args:
            options: The request's options.
            decision: The answer, not ``CANCEL``.

        Returns:
            The option id, or ``None``.
        """
        if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
            return select_option(options, ApprovalDecision.ACCEPT) or select_option(options, decision)
        return select_option(options, decision)

    def session_scope(self, options: list[Any]) -> bool:
        """Offer Always allow only when Kiro has no one-time choice (T3 ``kiroApprovalOptions``).

        Args:
            options: The answerable options.

        Returns:
            Whether approving for the session is a real choice.
        """
        offers_once = select_option(options, ApprovalDecision.ACCEPT) is not None
        return not offers_once and select_option(options, ApprovalDecision.ACCEPT_FOR_SESSION) is not None


PROVIDER = AcpProviderFactory(KiroChatProvider, "Kiro")
