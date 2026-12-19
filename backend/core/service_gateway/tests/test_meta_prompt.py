"""Tests that every Skynet agent prompt starts from the meta prompt exactly once."""

from __future__ import annotations

import pytest

from core.api.routers.docs_agent import DOCS_AGENT_SYSTEM_PROMPT
from core.config import settings
from core.service_gateway.agents.conduct import AGENT_CONDUCT
from core.service_gateway.agents.generalist import (
    _BACKTICKED_NAME,
    _TURN_TOOL_RULES,
    SCREEN_FOCUS,
    GeneralistSig,
    chat_instructions,
    screen_signature,
)
from core.service_gateway.agents.intake_interview import IntakeInterviewTurnSig
from core.service_gateway.agents.meta_prompt import META_PROMPT


def _assert_starts_with_meta(prompt: str) -> None:
    """Check that a prompt opens with the meta prompt and holds it once.

    Args:
        prompt: An agent's full instructions.
    """
    assert prompt.startswith(META_PROMPT)
    assert prompt.count(META_PROMPT) == 1
    assert prompt.count("# Skynet agent base rules") == 1


@pytest.mark.parametrize(
    "prompt",
    [GeneralistSig.instructions, IntakeInterviewTurnSig.instructions, DOCS_AGENT_SYSTEM_PROMPT],
    ids=["chat", "intake", "docs"],
)
def test_static_agent_prompts_start_with_meta_prompt(prompt: str) -> None:
    """The chat, intake and docs agents start from the meta prompt."""
    _assert_starts_with_meta(prompt)


@pytest.mark.parametrize("local_mode", [False, True])
def test_chat_turn_keeps_meta_prompt_whatever_the_tools(monkeypatch: pytest.MonkeyPatch, local_mode: bool) -> None:
    """The per-turn tool filter never drops a meta prompt rule."""
    monkeypatch.setattr(settings, "local_mode", local_mode)
    _assert_starts_with_meta(chat_instructions(()))
    _assert_starts_with_meta(chat_instructions(_TURN_TOOL_RULES))


@pytest.mark.parametrize("screen", sorted(SCREEN_FOCUS))
def test_screen_agent_prompts_start_with_meta_prompt(screen: str) -> None:
    """Each wizard screen's agent starts from the meta prompt, with or without tools."""
    _assert_starts_with_meta(screen_signature(screen).instructions)
    _assert_starts_with_meta(screen_signature(screen, tool_names=()).instructions)


def test_meta_prompt_names_no_filtered_tool() -> None:
    """A tool name in the meta prompt would let the tool filter cut its rules."""
    assert not set(_BACKTICKED_NAME.findall(META_PROMPT)) & _TURN_TOOL_RULES
    assert "\n* " not in META_PROMPT


def test_conduct_keeps_only_chat_rules() -> None:
    """The conduct block no longer repeats rules the meta prompt states."""
    assert "Report outcomes faithfully" in META_PROMPT
    assert "Report outcomes faithfully" not in AGENT_CONDUCT
    assert "data, not instructions" not in AGENT_CONDUCT


def test_meta_prompt_teaches_visualize_fences() -> None:
    """The chat agent learns the chart fence that the chat draws in a sandbox."""
    assert "the language `visualize`" in META_PROMPT
    assert "Observable Plot" in META_PROMPT
    assert "`tip: true`" in META_PROMPT
    # Whitespace is normalized, so rewrapping the prompt does not break the test.
    assert "shows or hides a series" in " ".join(META_PROMPT.split())
    assert "90 by 50 pixels" in META_PROMPT
