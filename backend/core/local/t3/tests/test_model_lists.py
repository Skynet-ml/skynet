"""Tests of the favorites, hidden models and model order that the chat engine keeps."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local import cli_accounts, cli_settings
from core.local.t3 import model_lists
from core.local.t3.client import T3Client, T3DisconnectedError


class FakeEngine(T3Client):
    """Keeps the lists in memory, as the engine keeps them in its settings."""

    def __init__(self) -> None:
        """Start with lists that nobody chose."""
        self.favorites: list[dict[str, str]] | None = None
        self.accounts: list[dict[str, Any]] | None = None
        self.calls: list[tuple[Any, ...]] = []
        self.while_setting: Callable[[], None] | None = None

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Answer one call as the engine does.

        Args:
            group: The method's group.
            method: The method.
            *args: Its arguments.

        Returns:
            The lists for ``lists``, otherwise nothing.
        """
        assert group == "models"
        if method == "lists":
            return {"favorites": self.favorites, "accounts": self.accounts}
        self.calls.append((method, *args))
        if method == "copyLists":
            rows = args[0]
            if self.favorites is None:
                self.favorites = [
                    {"account": row["account"], "model": model} for row in rows for model in row["favorites"]
                ]
            if self.accounts is None:
                self.accounts = [{key: row[key] for key in ("account", "hidden", "order")} for row in rows]
            return None
        account, changed = args
        if "favorites" in changed:
            kept = [row for row in self.favorites or [] if row["account"] != account]
            self.favorites = [*kept, *({"account": account, "model": model} for model in changed["favorites"])]
        row = next((row for row in self.accounts or [] if row["account"] == account), None)
        row = row or {"account": account, "hidden": [], "order": []}
        row.update({key: changed[key] for key in ("hidden", "order") if key in changed})
        self.accounts = [*(other for other in self.accounts or [] if other["account"] != account), row]
        if self.while_setting:
            self.while_setting()
        return None


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the settings and the accounts in a temporary folder.

    Args:
        tmp_path: The folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))


def _save(provider_id: str = "codex-cli", **values: list[str]) -> None:
    """Save model lists as the screen does.

    Args:
        provider_id: The CLI.
        **values: The lists by field key.
    """
    cli_settings.save_settings(provider_id, {"values": values})


def _sent_before() -> None:
    """Make the settings file one from before the engine had the lists: nothing is marked."""
    for provider_id, values in cli_settings.unsent_lists().items():
        cli_settings.mark_lists_sent(provider_id, values)


def _off() -> Any:
    """Refuse as an engine that is off."""
    raise T3DisconnectedError("disconnected", "off", reason="off")


async def test_the_lists_of_the_file_reach_the_engine_once() -> None:
    """Each account of the CLI gets them, and a second start copies nothing."""
    work = f"claudeAgent-{cli_accounts.add('claude-code').id}"
    _save("claude-code", favoriteModels=["opus"], hiddenModels=["haiku"])
    _sent_before()
    engine = FakeEngine()
    await model_lists.sync(engine)
    assert engine.favorites == [{"account": "claudeAgent", "model": "opus"}, {"account": work, "model": "opus"}]
    assert engine.accounts == [
        {"account": "claudeAgent", "hidden": ["haiku"], "order": []},
        {"account": work, "hidden": ["haiku"], "order": []},
    ]
    assert [call[0] for call in engine.calls] == ["copyLists"]
    await model_lists.sync(engine)
    assert len(engine.calls) == 1


async def test_the_copy_keeps_the_lists_that_the_engine_has() -> None:
    """A list that the user chose in the engine is newer than the file."""
    _save(favoriteModels=["old"])
    _sent_before()
    engine = FakeEngine()
    engine.favorites = [{"account": "codex", "model": "new"}]
    engine.accounts = [{"account": "codex", "hidden": ["h"], "order": ["o"]}]
    shown = await model_lists.engine_lists("codex-cli", lambda: engine)
    assert shown == {"favoriteModels": ["new"], "hiddenModels": ["h"], "modelOrder": ["o"]}
    assert engine.calls == []


async def test_a_change_from_while_the_engine_was_off_is_sent_later() -> None:
    """The file counts while the engine is off. Then the engine gets only the changed list."""
    engine = FakeEngine()
    engine.favorites = [{"account": "codex", "model": "before"}]
    engine.accounts = [{"account": "codex", "hidden": ["h"], "order": []}]
    _save(favoriteModels=["after"])
    assert await model_lists.engine_lists("codex-cli", _off) is None
    shown = await model_lists.engine_lists("codex-cli", lambda: engine)
    assert shown == {"favoriteModels": ["after"], "hiddenModels": ["h"], "modelOrder": []}
    assert engine.calls == [("setLists", "codex", {"favorites": ["after"]})]
    assert cli_settings.unsent_lists() == {}


async def test_a_change_during_the_send_is_sent_next() -> None:
    """The newer list stays marked until the engine has it."""
    engine = FakeEngine()
    engine.favorites, engine.accounts = [], []
    _save(favoriteModels=["one"])

    def change() -> None:
        """Save a newer list one time."""
        engine.while_setting = None
        _save(favoriteModels=["two"])

    engine.while_setting = change
    await model_lists.sync(engine)
    assert cli_settings.unsent_lists() == {"codex-cli": {"favoriteModels": ["two"]}}
    await model_lists.sync(engine)
    assert engine.favorites == [{"account": "codex", "model": "two"}]
    assert cli_settings.unsent_lists() == {}


async def test_a_removed_cli_takes_its_lists_from_the_engine() -> None:
    """The engine gets empty lists, and the file keeps no entry after that."""
    engine = FakeEngine()
    _save(favoriteModels=["one"], modelOrder=["one", "two"])
    await model_lists.sync(engine)
    cli_settings.forget("codex-cli")
    shown = await model_lists.engine_lists("codex-cli", lambda: engine)
    assert shown == {"favoriteModels": [], "hiddenModels": [], "modelOrder": []}
    assert cli_settings.saved_providers() == []


async def test_a_removed_cli_still_sends_the_lists_that_were_cleared_before() -> None:
    """A list that the user cleared with the engine off stays cleared, also after two resets."""
    engine = FakeEngine()
    _save(favoriteModels=["one"])
    await model_lists.sync(engine)
    _save(favoriteModels=[])
    cli_settings.forget("codex-cli")
    cli_settings.forget("codex-cli")
    shown = await model_lists.engine_lists("codex-cli", lambda: engine)
    assert shown == {"favoriteModels": [], "hiddenModels": [], "modelOrder": []}
    assert cli_settings.saved_providers() == []


async def test_a_cli_that_the_engine_does_not_have_keeps_its_file() -> None:
    """The engine is not asked for it."""
    assert await model_lists.engine_lists("no-such-cli", _off) is None
