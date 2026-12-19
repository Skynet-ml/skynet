"""Tests for the Pi harness effort levels: the spec declares them, and each one reaches Pi unchanged."""

from __future__ import annotations

import json

import litellm
import pytest

from core.models.blackbox import BLACKBOX_HARNESS_PI

from ..harness import GatewayConfig
from ..harnesses import REGISTRY
from ..harnesses.pi import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_MAX_TOKENS,
    PI_EFFORTS,
    PI_PACKAGE,
    PI_RESOLVE_BEFORE,
    PI_VERSION,
    SPEC,
    model_limits,
)

_GATEWAY = GatewayConfig(url="https://gw.example/v1", api_key="k")
_MODELS_FILE = "pi/models.json"


def test_spec_declares_every_pinned_pi_thinking_level() -> None:
    """Pi 1.10.0 has one thinking level for each Skynet level, so the spec offers all seven."""
    assert REGISTRY[BLACKBOX_HARNESS_PI] is SPEC
    assert SPEC.supported_efforts == PI_EFFORTS == ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@pytest.mark.parametrize("effort", PI_EFFORTS)
def test_declared_effort_reaches_the_gateway_unchanged(effort: str) -> None:
    """Each level selects its own Pi level and maps back to the same wire value, so Pi neither clamps nor remaps it.

    Args:
        effort: A declared Skynet level.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    pi_level = "off" if effort == "none" else effort
    assert entry["thinkingLevelMap"] == {pi_level: effort}
    assert f'--model "$ASCENT_MODEL:{pi_level}"' in launch.run_command


@pytest.mark.parametrize("effort", [None, ""])
def test_no_effort_keeps_the_pi_default(effort: str | None) -> None:
    """No effort sends no level map and no thinking suffix, so Pi keeps its default.

    Args:
        effort: No choice.
    """
    launch = SPEC.launch("m", _GATEWAY, reasoning_effort=effort)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    assert "thinkingLevelMap" not in entry
    assert entry["reasoning"] is False
    assert '--model "$ASCENT_MODEL"' in launch.run_command


def test_known_model_gets_its_limits_from_the_model_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that the table knows gets its own context window in models.json (SKY-1170).

    Args:
        monkeypatch: Puts one model into LiteLLM's table.
    """
    monkeypatch.setitem(
        litellm.model_cost, "openrouter/lab/big-window", {"max_input_tokens": 1_000_000, "max_output_tokens": 8_000}
    )

    launch = SPEC.launch("lab/big-window", _GATEWAY, reasoning_effort=None)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    assert (entry["contextWindow"], entry["maxTokens"]) == (1_000_000, 8_000)


def test_output_limit_above_the_cap_keeps_max_tokens_at_32000(monkeypatch: pytest.MonkeyPatch) -> None:
    """A table output limit above 32,000 keeps ``maxTokens`` at 32,000, so the gateway keeps its providers.

    Args:
        monkeypatch: Puts one model with a large output limit into LiteLLM's table.
    """
    monkeypatch.setitem(
        litellm.model_cost, "openrouter/lab/long-reply", {"max_input_tokens": 262_144, "max_output_tokens": 235_929}
    )

    launch = SPEC.launch("lab/long-reply", _GATEWAY, reasoning_effort=None)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    assert (entry["contextWindow"], entry["maxTokens"]) == (262_144, DEFAULT_MAX_TOKENS)
    assert DEFAULT_MAX_TOKENS == 32_000


def test_openrouter_entry_wins_over_the_direct_provider_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed route names an OpenRouter slug, so the OpenRouter entry is the one read.

    Args:
        monkeypatch: Puts both entries of one model into LiteLLM's table.
    """
    monkeypatch.setitem(litellm.model_cost, "lab/both", {"max_input_tokens": 100_000, "max_output_tokens": 100_000})
    monkeypatch.setitem(
        litellm.model_cost, "openrouter/lab/both", {"max_input_tokens": 160_000, "max_output_tokens": 16_384}
    )

    assert model_limits("lab/both") == (160_000, 16_384)
    assert model_limits("openrouter/lab/both") == (160_000, 16_384)


def test_unknown_model_keeps_the_old_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that the table does not know, or gives no window for, keeps 200,000 and 32,000.

    Args:
        monkeypatch: Puts one entry with no usable window into LiteLLM's table.
    """
    monkeypatch.setitem(litellm.model_cost, "openrouter/lab/no-window", {"max_output_tokens": 8_000})
    monkeypatch.setitem(litellm.model_cost, "openrouter/lab/no-output", {"max_input_tokens": 50_000})

    launch = SPEC.launch("lab/not-in-the-table", _GATEWAY, reasoning_effort=None)

    entry = json.loads(launch.files[_MODELS_FILE])["providers"]["app"]["models"][0]
    assert (entry["contextWindow"], entry["maxTokens"]) == (200_000, 32_000)
    assert (DEFAULT_CONTEXT_WINDOW, DEFAULT_MAX_TOKENS) == (200_000, 32_000)
    assert model_limits("lab/no-window") == (200_000, 32_000)
    assert model_limits("lab/no-output") == (50_000, 32_000)


def test_fallback_install_resolves_a_fixed_tree() -> None:
    """Pi 1.10.0 has no shrinkwrap, so the fallback install pins its resolution time and every launch gets one tree."""
    install = SPEC.launch("m", _GATEWAY).install_command

    assert install is not None
    assert f"--before={PI_RESOLVE_BEFORE} {PI_PACKAGE}@{PI_VERSION}" in install
    assert f'[ "$(pi --version 2>/dev/null)" = "{PI_VERSION}" ] ||' in install
