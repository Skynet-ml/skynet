"""Tests that a subagent never has more rights than its chat, whatever host each of them runs on (MT-S1)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from core.constants import TOKEN_SOURCE_BYOK
from core.local.chat_providers import registry
from core.local.chat_providers.base import ChatMode, turn_mode
from core.local.chat_providers.codex import turn_permissions
from core.local.chat_providers.opencode import permission_rules
from core.models import ModelConfig
from core.service_gateway.agents import cli_turn, generalist, subagents
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.subagents import (
    SUBAGENT_TOOL,
    HelperTask,
    SubagentCatalog,
    SubagentPickError,
    SubagentRouting,
)
from core.service_gateway.tests.test_code_mode import _drive
from core.service_gateway.tests.test_model_tags import _tagged_turn

_ROUTED = {"managed": "openrouter/a/managed", "byok": "openrouter/b/byok"}
# What each host CLI does with a task from a chat in plan mode. A new host fails the test until it has a row here.
_CLI_IN_PLAN_MODE = {
    "claude-code": "plan",
    "codex-cli": "plan",
    "antigravity": "plan",
    "kiro": "plan",
    "copilot": "plan",
    "opencode": "plan",
    "pi": "refused",
    "muse": "refused",
    "fx": "refused",
}
_CLI = {name: f"{name}/m" for name in registry.PROVIDERS}
_CHANGES = {"rename_job_optimizations", "cancel_job_optimizations"}
_READS = {"list_models_for_agent"}


class _Rights:
    """Records what a subagent got on whichever host it ran."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: tuple[HelperTask, ...] = ()) -> None:
        """Replace the nested Pi turn and offer every host.

        Args:
            monkeypatch: Replaces the nested Pi turn.
            tmp_path: The turns' folder.
            earlier: The stored chat's finished tasks.
        """
        self.monkeypatch = monkeypatch
        self.tmp_path = tmp_path
        self.programs: list[AgentProgram] = []
        self.cli: list[dict[str, Any]] = []
        monkeypatch.setattr(subagents, "run_react_program_on_pi", self._nested)
        models = (*_ROUTED.values(), *_CLI.values())
        catalog = SubagentCatalog(dict.fromkeys(models, ()), _CLI["claude-code"], cli_models=frozenset(_CLI.values()))
        self.routing = SubagentRouting(catalog, route=self._route, earlier=earlier)

    async def _route(self, model: str | None, effort: str | None) -> ModelConfig:
        """Route a managed or BYOK pick.

        Args:
            model: The pick.
            effort: Unused.

        Returns:
            Its config.
        """
        if model == _ROUTED["byok"]:
            return ModelConfig(name=str(model), token_source=TOKEN_SOURCE_BYOK)
        return ModelConfig(name=str(model))

    async def _nested(self, program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Record a nested Pi turn's program.

        Args:
            program: The nested program.
            inputs: Unused.
            lm: Unused.
            **_: Other run options, ignored.

        Returns:
            The report.
        """
        self.programs.append(program)
        return {"report": "done"}

    async def _child(self, program: AgentProgram, **kwargs: Any) -> str:
        """Record a child CLI turn.

        Args:
            program: The child's program.
            **kwargs: The turn's options.

        Returns:
            The report.
        """
        self.programs.append(program)
        self.cli.append(kwargs)
        return "done"

    async def start(self, model: str | None, *, plan: bool, mode: str = "full_access", **call: Any) -> dict[str, Any]:
        """Give one task to a subagent from a Claude Code chat.

        Args:
            model: The subagent's model.
            plan: Whether the chat is in plan mode.
            mode: The chat's approval mode.
            **call: Other arguments of the call.

        Returns:
            What the main CLI got.
        """

        async def parent(react: Any) -> str:
            """Call the tool as the main agent does.

            Args:
                react: The main turn's program.

            Returns:
                The tool's text.
            """
            pick = {} if model is None else {"model": model}
            return await asyncio.to_thread(react.tools[SUBAGENT_TOOL], task="look", **pick, **call)

        return await _tagged_turn(
            self.monkeypatch,
            self.tmp_path,
            "ask it",
            parent,
            self._child,
            plan=plan,
            trust_mode=mode,
            routing=self.routing,
        )

    @property
    def tools(self) -> set[str]:
        """The tools of the last subagent."""
        return set(self.programs[-1].tools)


def test_the_table_has_a_row_for_every_host_cli() -> None:
    """A new CLI must say what it does in plan mode."""
    assert set(_CLI_IN_PLAN_MODE) == set(registry.PROVIDERS)


@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("host", [*_ROUTED, *_CLI])
@pytest.mark.parametrize("plan", [False, True])
async def test_a_subagent_never_has_more_rights_than_its_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, plan: bool, host: str, mode: str
) -> None:
    """The table: chat mode x subagent host, to the subagent's effective rights.

    Args:
        monkeypatch: Replaces the turns.
        tmp_path: The turns' folder.
        plan: Whether the chat is in plan mode.
        host: The subagent's host.
        mode: The chat's approval mode.
    """
    rights = _Rights(monkeypatch, tmp_path)
    model = _ROUTED.get(host) or _CLI[host]
    if plan and _CLI_IN_PLAN_MODE.get(host) == "refused":
        with pytest.raises(SubagentPickError, match="plan mode"):
            await rights.start(model, plan=True, mode=mode)
        assert rights.programs == []
        return
    seen = await rights.start(model, plan=plan, mode=mode)
    assert rights.tools >= _READS
    assert SUBAGENT_TOOL not in rights.tools
    if plan:
        assert not rights.tools & _CHANGES
    else:
        assert rights.tools >= _CHANGES
    if host in _CLI:
        (turn,) = rights.cli
        settings = turn["turn_settings"]
        assert turn["cwd"] == seen["cwd"]
        assert turn["mode"] == seen["mode"] == mode
        # The child's ``SessionConfig`` applies this rule to the chat's mode.
        assert turn_mode(turn["mode"], settings.interaction_mode) == (ChatMode.SUPERVISED if plan else mode)
        assert (settings.interaction_mode, settings.plan_required) == (("plan", True) if plan else ("default", False))


@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("plan", [False, True])
async def test_skynets_own_tools_are_supervised_in_a_plan_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, plan: bool, mode: ChatMode
) -> None:
    """The user answers for each change, and no reviewer answers for the user.

    Args:
        monkeypatch: Replaces the harness and records the tools' gates.
        tmp_path: The turn's folder.
        plan: Whether the chat is in plan mode.
        mode: The chat's approval mode.
    """
    gates: list[dict[str, Any]] = []
    wrap = generalist._wrap_tool_with_approval

    def record(tool: Any, **options: Any) -> Any:
        """Record a tool's gate.

        Args:
            tool: The tool.
            **options: The gate's options.

        Returns:
            The gated tool.
        """
        gates.append(options)
        return wrap(tool, **options)

    monkeypatch.setattr(generalist, "_wrap_tool_with_approval", record)
    reviewer = object()
    seen = await _drive(
        monkeypatch,
        tmp_path,
        trust_mode=mode.value,
        auto_review=reviewer,
        cli_model="claude-code/sonnet",
        cli_settings=cli_turn.CliTurnSettings(interaction_mode="plan" if plan else "default"),
    )
    assert gates
    assert {gate["trust_mode"] for gate in gates} == {ChatMode.SUPERVISED.value if plan else mode.value}
    assert {gate["authoring_flag"].auto_review for gate in gates} == {None if plan else reviewer}
    assert seen["options"]["mode"] is mode


def test_no_tool_for_a_planning_subagent_asks_or_runs_a_command() -> None:
    """The list of reads agrees with the chat's own approval rules, and never holds a shell or file tool."""
    reads = generalist._PLAN_READ_TOOLS
    assert not [name for name in reads if generalist._needs_approval(name, "supervised")]
    assert not reads & generalist.FOLDER_SHELL_TOOLS


def test_supervised_is_the_mode_that_keeps_a_planning_cli_from_writing() -> None:
    """Codex and OpenCode plan by instruction, so the subagent's approval mode holds the limit."""
    assert turn_permissions(ChatMode.SUPERVISED, {})["sandboxPolicy"] == {"type": "readOnly"}
    allowed = {rule["permission"] for rule in permission_rules(ChatMode.SUPERVISED) if rule["action"] == "allow"}
    assert not allowed & {"*", "edit", "bash", "external_directory"}


@pytest.mark.parametrize("host", ["managed", "fx"])
async def test_a_follow_up_obeys_the_mode_that_the_chat_has_now(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str
) -> None:
    """A stored subagent of an earlier message, also after a restart, gets the limits of the present message.

    Args:
        monkeypatch: Replaces the turns.
        tmp_path: The turns' folder.
        host: The subagent's host.
    """
    model = _ROUTED.get(host) or _CLI[host]
    rights = _Rights(monkeypatch, tmp_path, (HelperTask("a" * 12, model, None, "write it", "wrote it"),))
    if host == "fx":
        with pytest.raises(SubagentPickError, match="plan mode"):
            await rights.start(None, plan=True, helper="a" * 12)
        assert rights.programs == []
    else:
        await rights.start(None, plan=True, helper="a" * 12)
        assert not rights.tools & _CHANGES
