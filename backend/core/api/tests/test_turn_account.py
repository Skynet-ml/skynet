"""Verify who the details of a chat message name as the payer (SKY-1443)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.engine import Engine

from ...config import settings
from ...local import cli_accounts, cli_quota
from ...models import ModelConfig
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ..routers import generalist_agent as agent_mod
from .test_generalist_persistence import _assistant_rows, _drain, wrapper_engine  # noqa: F401

_CLI_PICKS = [("claude-code/claude-haiku-5-5", "claude-code"), ("codex-cli/gpt-6.3-astra", "codex-cli")]


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use an empty state folder and a user with two named keys.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(cli_quota, "cached_account", lambda *_args: {"email": "user@example.com", "plan": "pro"})
    keys = [SimpleNamespace(provider="openai", label="Work"), SimpleNamespace(provider="anthropic", label="Home")]
    vault = SimpleNamespace(run_keys=lambda _username, **_options: keys)
    monkeypatch.setattr(agent_mod, "ProviderKeyVault", lambda *_args, **_options: vault)


def _account(model: str, config: ModelConfig | None = None, *, guest: bool = False) -> dict[str, Any] | None:
    """Read the payer of a turn in the stored chat ``c1``.

    Args:
        model: The picked model.
        config: The turn's resolved config.
        guest: Whether an editor sent the turn.

    Returns:
        The account of the turn's stats.
    """
    return agent_mod._turn_account(model, "c1", config, cast(Any, object()), "alice", guest=guest)


def _own_key(monkeypatch: pytest.MonkeyPatch) -> ModelConfig:
    """Return the config of a turn on the user's Anthropic key.

    Args:
        monkeypatch: Marks the config as an own-key route.

    Returns:
        The config.
    """
    monkeypatch.setattr(agent_mod, "metering_token_source", lambda _config: "byok")
    return cast(ModelConfig, SimpleNamespace(byok_provider="anthropic"))


@pytest.mark.parametrize(("pick", "provider"), _CLI_PICKS)
def test_a_cli_turn_names_the_account_of_its_chat(pick: str, provider: str) -> None:
    """The account is the one that the chat uses, with the email and plan of the last quota read.

    Args:
        pick: The picked model.
        provider: Its CLI provider.
    """
    folder = local_workspace("c1")
    folder.mkdir(parents=True)
    (folder / "cli-session.json").write_text(json.dumps({"provider": provider}))
    assert _account(pick) == {
        "kind": "cli",
        "provider": provider,
        "id": "first",
        "name": None,
        "email": "user@example.com",
        "plan": "pro",
    }
    # The chat's owner reads an editor's stored turn, so it does not name the editor's account.
    guest = _account(pick, guest=True)
    assert guest is not None
    assert not {"id", "name", "email", "plan"} & {key for key, value in guest.items() if value}


@pytest.mark.parametrize(
    ("saved", "plan"), [("user@example.com", "pro"), ("other@example.com", None)], ids=["same", "switched"]
)
def test_the_saved_email_wins_over_the_last_read_of_the_limits(saved: str, plan: str | None) -> None:
    """After a switch outside Skynet, the last read describes the old sign-in, so its email and plan do not show.

    Args:
        saved: The email that the last sign-in check saved.
        plan: The plan that the details show.
    """
    folder = local_workspace("c1")
    folder.mkdir(parents=True)
    (folder / "cli-session.json").write_text(json.dumps({"provider": "claude-code"}))
    cli_accounts.keep_email("claude-code", cli_accounts.FIRST, saved)
    account = _account("claude-code/claude-haiku-5-5")
    assert account is not None
    assert (account["email"], account["plan"]) == (saved, plan)


def test_an_own_key_turn_names_the_provider_and_the_label_of_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The label belongs to the key of the turn's own provider, and an editor's key stays unnamed.

    Args:
        monkeypatch: The patcher.
    """
    config = _own_key(monkeypatch)
    assert _account("anthropic/claude", config) == {"kind": "own_key", "provider": "anthropic", "label": "Home"}
    guest = _account("anthropic/claude", config, guest=True)
    assert guest is not None
    assert not guest.get("label")


def test_a_managed_turn_names_skynet_credits() -> None:
    """A turn off the own-key route runs on Skynet credits."""
    assert _account("openrouter/openai/gpt-6") == {"kind": "managed"}


@pytest.mark.parametrize("late", [False, True])
async def test_the_stored_chat_holds_no_email_of_a_cli_account(wrapper_engine: Engine, late: bool) -> None:  # noqa: F811
    """The local UI gets the email with the live turn; the stored chat keeps the account's id for a reload.

    Args:
        wrapper_engine: The chat's database.
        late: Whether the stats of the turn come again after its end.
    """
    folder = local_workspace("c1")
    folder.mkdir(parents=True)
    (folder / "cli-session.json").write_text(json.dumps({"provider": "claude-code"}))
    stats = {"cents": 3, "account": _account("claude-code/claude-haiku-5-5")}

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Reply and give the stats.

        Yields:
            The events of the turn.
        """
        yield {"event": "message_patch", "data": {"chunk": "Hi"}}
        yield {"event": "done", "data": {"assistant_message": "Hi", "model": "test-model", "stats": stats}}
        if late:
            yield {"event": "turn_stats", "data": {"stats": {**stats, "cents": 4}}}

    events = await _drain(turn(), wrapper_engine)
    live = [event["data"]["stats"]["account"]["email"] for event in events if "stats" in event["data"]]
    assert live == ["user@example.com"] * (1 + late)
    [row] = _assistant_rows(wrapper_engine)
    assert row.router_metadata is not None
    assert row.router_metadata["stats"] == {
        "cents": 4 if late else 3,
        "account": {"kind": "cli", "provider": "claude-code", "id": "first", "plan": "pro"},
    }
    assert "user@example.com" not in json.dumps(row.router_metadata)
