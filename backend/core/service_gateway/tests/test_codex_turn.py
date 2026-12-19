"""Tests that the stored host CLI picks reach the real Claude Code and Codex providers.

The adapters have their own tests in ``core/local/tests``. These tests check
only that the chat's model picks resolve to them.
"""

from __future__ import annotations

import pytest

from core.local.chat_providers import registry


@pytest.mark.parametrize(
    ("pick", "provider_id", "model"),
    [
        ("codex-cli/gpt-5.5", "codex-cli", "gpt-5.5"),
        (" claude-code/claude-haiku-5-5", "claude-code", "claude-haiku-5-5"),
    ],
)
def test_a_stored_pick_resolves_to_its_provider(pick: str, provider_id: str, model: str) -> None:
    """A ``codex-cli/`` or ``claude-code/`` pick runs on that provider with the bare model id.

    Args:
        pick: The composer pick.
        provider_id: The provider it names.
        model: The provider-local model id.
    """
    resolved = registry.resolve(pick)
    assert resolved is not None
    factory, local_model = resolved
    assert (factory.provider_id, local_model) == (provider_id, model)


@pytest.mark.parametrize("pick", ["agy-x/m", "openrouter/openai/gpt-5", "codex-cli/", "", None])
def test_other_picks_are_not_host_cli_models(pick: str | None) -> None:
    """A pick with no registered provider prefix, or no model, is a hosted model.

    Args:
        pick: The composer pick.
    """
    assert registry.resolve(pick) is None
