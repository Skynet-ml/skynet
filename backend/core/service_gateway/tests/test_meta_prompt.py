"""Test the meta prompt and its ui block section.

Every Skynet agent prompt starts from the meta prompt exactly once. The ui block
section names only the tags, props and values that the chat draws.
"""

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


def test_meta_prompt_uses_the_ui_block_prop_names() -> None:
    """The ui block section names the props that the chat reads, not the old ones."""
    for name in ("textAlign", "headingLevel", "<spacer minSize/>", "inputType", "defaultChecked"):
        assert name in META_PROMPT
    assert "<spacer size/>" not in META_PROMPT
    assert "align (start, center or end)" not in META_PROMPT


def test_meta_prompt_names_the_layout_props_each_tag_reads() -> None:
    """Each layout tag gets only the props that the chat's renderer reads for it."""
    assert "They take gap, rowGap, columnGap" not in _flat(META_PROMPT)
    assert "A box also takes rowGap and columnGap, a row takes rowGap, and a col takes columnGap." in _flat(META_PROMPT)
    assert (
        "A card takes only gap, padding, justify, width, height, background, radius,"
        " variant (outline, soft or ghost), shadow, size (full fills the width) and ariaLabel." in _flat(META_PROMPT)
    )
    assert "A grid takes only columns, rows, minChildWidth, gap, rowGap and columnGap." in _flat(META_PROMPT)


def test_meta_prompt_says_known_tags_draw_in_backticks() -> None:
    """A known tag in backticks draws, so the prompt sends tag names as text to code or escape."""
    assert "Text in backticks, fences or TeX shows as typed" not in META_PROMPT
    assert "unless a known tag is in the same backtick" in META_PROMPT
    assert "then the tag draws and braces are read" in META_PROMPT
    assert "`<code><button></code>`" in META_PROMPT


def test_meta_prompt_offers_no_next_message_suggestions() -> None:
    """The composer's Tab suggestion is the only next-message suggestion in the chat."""
    assert "sends its label as the user's next message" not in META_PROMPT
    assert "Offer a button only for a step" not in META_PROMPT
    assert "Never offer suggestions for the user's next message" in META_PROMPT
    assert "list of follow-up prompts" in META_PROMPT
    assert "Inside a `<form>` with at least one field, `<button>Label</button>`" in META_PROMPT
    assert "`<button copy>Label</button>` copies its label" in META_PROMPT


def _flat(text: str) -> str:
    """Join a wrapped prompt into one line, so a test does not depend on where lines break.

    Args:
        text: The prompt text.

    Returns:
        The text with each run of whitespace as one space.
    """
    return " ".join(text.split())


def test_meta_prompt_names_the_props_each_text_tag_reads() -> None:
    """Each text tag gets only the text props that the chat's registry accepts for it."""
    prompt = _flat(META_PROMPT)
    assert "`<title>`, `<text>` and `<caption>` also take maxLines." in prompt
    assert "`<title>` also takes italic, strong and tabularNums." in prompt
    assert "The other text tags take only the props shown." in prompt
    assert "Text takes color" not in prompt
    assert "maxLines and truncate" not in prompt


def test_meta_prompt_lists_every_text_value_the_chat_draws() -> None:
    """The text value lists match COLOR, SIZE and WEIGHT in the chat's ui-style.ts."""
    prompt = _flat(META_PROMPT)
    assert "color (primary, secondary, tertiary, muted, success, warning or danger)" in prompt
    assert "size (3xs, 2xs, xs, sm, md, lg, xl, 2xl or 3xl)" in prompt
    assert "weight (light, normal, medium, semibold or bold)" in prompt


def test_meta_prompt_lists_every_box_value_the_chat_draws() -> None:
    """The background and radius lists match BACKGROUND and RADIUS in the chat's ui-style.ts."""
    prompt = _flat(META_PROMPT)
    assert (
        "Background is surface, surface-secondary, surface-tertiary, transparent, primary,"
        " success, warning or danger." in prompt
    )
    assert "Radius is none, xs, sm, md, lg, xl, 2xl, 3xl, 4xl or full." in prompt


def test_meta_prompt_names_the_divider_line_colors() -> None:
    """A divider reads line colors, not the text colors, so the prompt lists them apart."""
    assert "A divider takes color (subtle, strong, primary or danger)." in _flat(META_PROMPT)
