"""Tests for the check that a run's CLI passes before the run starts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.local import cli_session, run_clis
from core.local.chat_providers import registry
from core.local.cli_accounts import AccountError
from core.models.blackbox import CliSetup

_ALL_OFF = CliSetup(instructions=False, skills=False, hooks=False, mcp_servers=False)
_ONE_SERVER_OFF = CliSetup(mcp_servers_off=["docs"])


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show each CLI as installed and signed in, and start none.

    Args:
        monkeypatch: Replaces the providers and the sign-in check.
    """
    fakes = {
        name: SimpleNamespace(label=provider.label, available=lambda: True)
        for name, provider in registry.PROVIDERS.items()
    }
    monkeypatch.setattr(registry, "PROVIDERS", fakes)
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: True)
    monkeypatch.setattr(run_clis, "_listed_sign_ins", {})


@pytest.mark.parametrize(
    ("cli", "setup", "parts"),
    [
        ("claude-code", _ALL_OFF, None),
        ("claude-code", _ONE_SERVER_OFF, None),
        ("codex-cli", _ALL_OFF, "the global instructions"),
        ("codex-cli", _ONE_SERVER_OFF, None),
        ("pi", _ALL_OFF, None),
        ("pi", _ONE_SERVER_OFF, "single MCP servers"),
        ("opencode", _ALL_OFF, "the global instructions and skills and hooks and MCP servers"),
        ("acp:any-agent", CliSetup(hooks=False), "hooks"),
        ("opencode", CliSetup(), None),
        ("opencode", None, None),
    ],
)
def test_a_part_that_the_cli_cannot_turn_off_is_refused(cli: str, setup: CliSetup | None, parts: str | None) -> None:
    """The user hears which part stays on; Skynet never starts the run with it on in silence.

    Args:
        cli: The CLI.
        setup: The run's setup.
        parts: The parts in the message, or ``None`` when the CLI can leave them out.
    """
    problem = run_clis.cli_problem(cli, setup)
    if parts is None:
        assert problem is None
    else:
        assert problem is not None
        assert f" cannot turn off {parts} for one run." in problem


def test_a_cli_that_cannot_work_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown, missing or signed-out CLI, or a broken account, stops the run before it starts.

    Args:
        monkeypatch: Breaks the CLI in each of the ways.
    """
    assert run_clis.cli_problem("no-such-cli") == "Skynet does not know the CLI no-such-cli."
    monkeypatch.setattr(cli_session, "chat_sign_in", lambda _provider_id: False)
    assert "Sign in to " in (run_clis.cli_problem("codex-cli") or "")

    def broken(_provider_id: str) -> bool:
        """Fail as an account whose folder is gone.

        Args:
            _provider_id: Unused.

        Raises:
            AccountError: Always.
        """
        raise AccountError("removed", "gone")

    monkeypatch.setattr(cli_session, "chat_sign_in", broken)
    assert "account of your chats" in (run_clis.cli_problem("codex-cli") or "")
    monkeypatch.setitem(registry.PROVIDERS, "pi", SimpleNamespace(label="Pi", available=lambda: False))
    assert run_clis.cli_problem("pi") == "Pi is not installed on this Mac."
