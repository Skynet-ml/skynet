"""A rewind of a chat reaches the CLI's own session on the chat's next turn (``rewind_cli_session``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core.local.chat_providers import registry
from core.local.chat_providers.base import TurnCompleted
from core.service_gateway.agents import cli_turn
from core.service_gateway.tests.test_cli_turn_features import _HISTORY, _events, _fork_chat, _install, _turn


def _session(folder: Path, **more: Any) -> Path:
    """Store a CLI session of five turns.

    Args:
        folder: The chat's folder.
        **more: Extra fields of the session file.

    Returns:
        The session file.
    """
    state = {"provider": "fake", "cwd": str(folder), "resume_id": "s-1", "session": "k", "turns": 5}
    file = folder / cli_turn.CLI_SESSION_FILE
    file.write_text(json.dumps(state | more), encoding="utf-8")
    return file


@pytest.mark.parametrize("provider", ["claude-code", "codex-cli", "opencode"])
@pytest.mark.parametrize("cuts", [(3,), (3, 1), (1, 3)], ids=["once", "twice", "never-back-up"])
async def test_the_turn_after_a_rewind_cuts_the_session_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, cuts: tuple[int, ...]
) -> None:
    """The CLI rolls back its own session to the last kept turn, also after several rewinds.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        provider: The CLI whose features the fake declares.
        cuts: The kept turns of each rewind.
    """
    capabilities = registry.PROVIDERS[provider].capabilities
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")), capabilities)
    file = _session(tmp_path)
    for keep in cuts:
        cli_turn.rewind_cli_session(file, ("k", keep))
    await _turn(tmp_path, [], history=_HISTORY)
    first = factory.sessions[0].configs[0]
    assert (first.resume_id, first.rollback_turns) == ("s-1", 5 - min(cuts))
    assert "earlier question" not in factory.sessions[0].prompts[0]

    stored = json.loads(file.read_text())
    assert "rewound" not in stored
    assert stored["turns"] == min(cuts) + 1
    await _turn(tmp_path, [], history=_HISTORY)
    assert factory.sessions[1].configs[0].rollback_turns == 0


async def test_the_turn_after_a_rewind_replays_the_kept_chat_without_a_cli_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A CLI that cannot cut its session gets a new one with the kept turns, never the old one.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-2")), frozenset({"replay_rollback"}))
    cli_turn.rewind_cli_session(_session(tmp_path), ("k", 2))
    await _turn(tmp_path, [], history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.rollback_turns) == (None, 0)
    assert "earlier question" in factory.sessions[0].prompts[0]


@pytest.mark.parametrize("keep", [None, ("other", 2), ("k", 6)], ids=["start", "other-session", "too-many"])
def test_a_rewind_with_no_trusted_place_forgets_the_session(tmp_path: Path, keep: tuple[str, int] | None) -> None:
    """With no session the next turn starts a new one, so the removed turns are gone.

    Args:
        tmp_path: The chat's folder.
        keep: The kept turns' session index.
    """
    file = _session(tmp_path)
    cli_turn.rewind_cli_session(file, keep)
    assert not file.exists()


async def test_a_rewind_of_a_new_fork_moves_the_forks_cut(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A fork that ran no turn yet forks its source at the rewound place.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="child")), frozenset({"fork", "rollback"}))
    _fork_chat(tmp_path, 3)
    cli_turn.rewind_cli_session(tmp_path / cli_turn.CLI_SESSION_FILE, ("k", 1))
    await _turn(tmp_path, [], history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.fork, config.rollback_turns) == ("parent", True, 4)
