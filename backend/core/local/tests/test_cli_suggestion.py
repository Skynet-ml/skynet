"""Tests for the suggested next message of a host CLI chat."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from core.local import cli_accounts, cli_suggestion
from core.local.cli_accounts import FIRST, AccountError, CliAccount
from core.local.cli_turn_runner import CliTurnReply

_MESSAGES = [{"role": "system", "content": "rules"}, {"role": "user", "content": "chat"}]


_CHOOSE = cli_accounts.choose


def _ask(cli: str, chat: Path) -> str:
    """Ask for the suggestion after a turn of a chat.

    Args:
        cli: The turn's CLI.
        chat: The chat's folder.

    Returns:
        The suggestion.
    """
    cli_suggestion.turn_runs(chat, cli, "m", "work")
    return cli_suggestion.ask(_MESSAGES, chat)


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record the turns instead of starting a CLI, with an account that has no limit.

    Args:
        monkeypatch: Replaces the runner and the account.

    Returns:
        The arguments of each turn.
    """
    seen: list[dict[str, Any]] = []

    def run_turn(cli: str, model: str, prompt: str, **kwargs: Any) -> CliTurnReply:
        """Record a turn and answer.

        Args:
            cli: The CLI.
            model: The model.
            prompt: The prompt.
            **kwargs: The other arguments.

        Returns:
            The reply.
        """
        files = list(Path(kwargs["workdir"]).iterdir())
        seen.append({"cli": cli, "model": model, "prompt": prompt, "files": files, **kwargs})
        return CliTurnReply(text="Run the tests", model=model)

    monkeypatch.setattr(cli_suggestion.cli_turn_runner, "run_turn", run_turn)
    _use_account(monkeypatch, CliAccount("work", "codex-cli", "Work"))
    return seen


def _use_account(monkeypatch: pytest.MonkeyPatch, account: CliAccount | AccountError) -> None:
    """Set the account that each chat uses.

    Args:
        monkeypatch: Replaces the choice.
        account: The account, or the error of the choice.
    """

    def choose(*_: Any) -> CliAccount:
        """Return the account.

        Args:
            *_: The CLI, the pick and the chat's folder.

        Returns:
            The account.

        Raises:
            AccountError: The configured error.
        """
        if isinstance(account, AccountError):
            raise account
        return account

    monkeypatch.setattr(cli_accounts, "choose", choose)


@pytest.mark.parametrize(("cli", "effort"), [("codex-cli", "low"), ("pi", "off")])
def test_a_suggestion_runs_apart_from_the_chat_with_no_tools(
    turns: list[dict[str, Any]], tmp_path: Path, cli: str, effort: str
) -> None:
    """The turn has no tools, no MCP server, an empty folder, the chat's account, and writes nothing in the chat.

    Args:
        turns: The recorded turns.
        tmp_path: The chat's folder.
        cli: The CLI.
        effort: Its lowest effort.
    """
    session = tmp_path / "cli-session.json"
    session.write_text('{"id": "thr_1"}')
    assert _ask(cli, tmp_path) == "Run the tests"
    [turn] = turns
    assert (turn["cli"], turn["model"], turn["prompt"], turn["system"]) == (cli, "m", "chat", "rules")
    assert (turn["tools"], turn["effort"], turn["account"], turn["files"]) == (False, effort, "work", [])
    assert not turn["setup"].mcp_servers
    assert not Path(turn["workdir"]).exists()
    assert [path.name for path in tmp_path.iterdir()] == [session.name]
    assert session.read_text() == '{"id": "thr_1"}'


@pytest.mark.parametrize("cli", ["fx", "kiro", "antigravity", "copilot", "muse", "acp:cursor", "acp:devin"])
def test_a_cli_with_no_switch_against_tools_runs_strictly(
    turns: list[dict[str, Any]], tmp_path: Path, cli: str
) -> None:
    """The runner refuses each permission and ends the turn at a tool call, and only a CLI with the switch goes without.

    Args:
        turns: The recorded turns.
        tmp_path: The chat's folder.
        cli: The CLI.
    """
    assert _ask(cli, tmp_path) == "Run the tests"
    assert _ask("codex-cli", tmp_path) == "Run the tests"
    strict, free = turns
    assert (strict["tools"], strict["strict"], strict["effort"], strict["files"]) == (False, True, "low", [])
    assert strict["timeout"] == 30
    assert not Path(strict["workdir"]).exists()
    assert free["strict"] is False


@pytest.mark.parametrize("cli", ["claude-code", "acp:any"])
def test_a_cli_that_cannot_run_apart_from_the_chat_runs_nothing(
    turns: list[dict[str, Any]], tmp_path: Path, cli: str
) -> None:
    """Claude Code writes its own suggestion, and an unknown agent has no sign-in inside the sandbox.

    Args:
        turns: The recorded turns.
        tmp_path: The chat's folder.
        cli: The CLI.
    """
    assert _ask(cli, tmp_path) == ""
    assert turns == []


@pytest.mark.parametrize(
    "account",
    [
        CliAccount("work", "codex-cli", "Work", limited_until=time.time() + 3600),
        CliAccount("work", "codex-cli", "Work", window_limits={"weekly": time.time() + 3600}),
        AccountError("removed"),
    ],
)
def test_an_account_at_its_limit_makes_no_call(
    turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, account: CliAccount | AccountError
) -> None:
    """A limited or missing account gives no suggestion, and no other account pays.

    Args:
        turns: The recorded turns.
        monkeypatch: Sets the account.
        tmp_path: The chat's folder.
        account: The chat's account.
    """
    _use_account(monkeypatch, account)
    assert _ask("codex-cli", tmp_path) == ""
    assert turns == []


@pytest.mark.parametrize("cli", [cli for cli in cli_accounts.VENDORS if cli != "claude-code"])
@pytest.mark.parametrize("added", [False, True])
def test_a_suggestion_uses_the_account_of_the_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, turns: list[dict[str, Any]], cli: str, added: bool
) -> None:
    """The turn's account pays, also when new chats use another one, and at its limit nobody does.

    Args:
        monkeypatch: Uses the real choice of an account, in a test folder.
        tmp_path: The test's folder.
        turns: The recorded turns.
        tmp_path: The chat's folder.
        cli: The CLI.
        added: Whether the turn ran on the added account.
    """
    monkeypatch.setattr(cli_accounts, "choose", _CHOOSE)
    monkeypatch.setattr(cli_accounts.settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    work = cli_accounts.add(cli).id
    account, other = (work, FIRST) if added else (FIRST, work)
    chat = tmp_path / "chat"
    cli_suggestion.turn_runs(chat, cli, "old", other)
    cli_suggestion.turn_runs(chat, cli, "m", account)
    assert cli_suggestion.ask(_MESSAGES, chat) == "Run the tests"
    assert [(turn["cli"], turn["model"], turn["account"]) for turn in turns] == [(cli, "m", account)]
    cli_accounts.mark_limited(cli, account, time.time() + 600)
    assert cli_suggestion.ask(_MESSAGES, chat) == ""
    assert len(turns) == 1


def test_a_chat_with_no_known_turn_makes_no_call(turns: list[dict[str, Any]], tmp_path: Path) -> None:
    """Skynet does not guess the CLI or the account, for example after a restart of the app.

    Args:
        turns: The recorded turns.
        tmp_path: A chat's folder.
    """
    assert cli_suggestion.ask(_MESSAGES, tmp_path) == ""
    assert cli_suggestion.ask(_MESSAGES, None) == ""
    assert turns == []


def test_a_failed_turn_gives_no_suggestion(
    turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A limit, an error or a timeout of the CLI is an empty suggestion, also with a part of the text.

    Args:
        turns: Sets the account.
        monkeypatch: Makes the turn fail.
        tmp_path: The chat's folder.
    """
    reply = CliTurnReply(text="Run", model="m", error="usage limit reached")
    monkeypatch.setattr(cli_suggestion.cli_turn_runner, "run_turn", lambda *_, **__: reply)
    assert _ask("codex-cli", tmp_path) == ""


@pytest.mark.parametrize("newer", [False, True])
def test_the_next_message_or_a_newer_suggestion_ends_a_running_one(
    turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, newer: bool
) -> None:
    """A chat never has two running suggestions, and none after the user sends a message.

    Args:
        turns: Sets the account.
        monkeypatch: Makes the first turn wait.
        tmp_path: The chat's folder.
        newer: Whether a newer suggestion ends it, and not a message.
    """
    started = threading.Event()
    answers: list[str] = []

    def run_turn(*_: Any, cancel: threading.Event, **__: Any) -> CliTurnReply:
        """Wait in the first turn until something ends it.

        Args:
            *_: The CLI, the model and the prompt.
            cancel: Ends the turn.
            **__: The other arguments.

        Returns:
            The reply.
        """
        if not started.is_set():
            started.set()
            assert cancel.wait(10)
            return CliTurnReply(text="old", cancelled=True)
        return CliTurnReply(text="new")

    monkeypatch.setattr(cli_suggestion.cli_turn_runner, "run_turn", run_turn)
    first = threading.Thread(target=lambda: answers.append(_ask("pi", tmp_path)))
    first.start()
    assert started.wait(10)
    cli_suggestion.stop(tmp_path / "other-chat")
    assert first.is_alive()
    if newer:
        assert _ask("pi", tmp_path) == "new"
    else:
        cli_suggestion.stop(tmp_path)
    first.join(10)
    assert answers == [""]
    assert cli_suggestion._running == {}


def test_a_turn_without_a_window_uses_what_the_last_message_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A scheduled turn starts its CLI as the user's last message did, and asks nothing before one came.

    Args:
        monkeypatch: Starts with no message.
    """
    monkeypatch.setattr(cli_suggestion, "_wanted", False)
    assert cli_suggestion.wanted(None) is False
    assert cli_suggestion.wanted(True) is True
    assert cli_suggestion.wanted(None) is True
    assert cli_suggestion.wanted(False) is False
    assert cli_suggestion.wanted(None) is False
