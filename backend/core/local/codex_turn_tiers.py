"""Keep the service tier of each Codex turn that Skynet starts.

Codex does not always write the tier into its session file, and then the turn looks like one at the standard
price. T3 Code looks such a turn up in its own database. Skynet does not save the native turn id there, so it
appends one line for each turn to a file in its local state folder: the native thread and turn, the model, and
the tier. It holds no text of the chat.

The match rules follow T3 Code (``CodexUsageHistory.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

_FILE = "codex-turn-tiers.jsonl"


def tiers_file(state_dir: str | Path) -> Path:
    """Return the file that holds the tiers.

    Args:
        state_dir: Skynet's local state folder.

    Returns:
        The file, which can be missing.
    """
    return Path(state_dir) / _FILE


def note_turn(state_dir: str | Path | None, thread: str, turn: str, model: str | None, tier: str | None) -> None:
    """Save the tier of a turn that Codex accepted. A failure never stops the turn.

    Args:
        state_dir: Skynet's local state folder; without one nothing is saved.
        thread: Codex's id of the thread.
        turn: Codex's id of the turn.
        model: The model that the turn asked for.
        tier: The ``serviceTier`` that the turn asked for, or ``None`` for the standard one.
    """
    if not state_dir or not thread or not model:
        return
    line = json.dumps({"thread": thread, "turn": turn, "model": model, "tier": tier}) + "\n"
    try:
        # One append for each line, so the turns of two chats cannot mix.
        file = os.open(tiers_file(state_dir), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(file, line.encode())
        finally:
            os.close(file)
    except OSError as error:
        logger.warning("The Codex turn's speed tier was not saved: %s", type(error).__name__)


def read_tiers(state_dir: str | Path) -> dict[tuple[str, str, str], str | None]:
    """Read the saved tiers.

    Args:
        state_dir: Skynet's local state folder.

    Returns:
        The tier by thread, turn and model. A turn id with more than one line is left out, because
        its tier is not certain.
    """
    try:
        text = tiers_file(state_dir).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    turns: dict[str, tuple[tuple[str, str, str], str | None] | None] = {}
    for line in text.splitlines():
        try:
            row = json.loads(line)
            thread, turn, model, tier = row["thread"], row["turn"], row["model"], row["tier"]
        except (ValueError, KeyError, TypeError):
            continue
        if all(isinstance(value, str) for value in (thread, turn, model)):
            turns[turn] = None if turn in turns else ((thread, turn, model), tier)
    return dict(found for found in turns.values() if found is not None)
