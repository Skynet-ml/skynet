"""Keep the service tier of each Codex turn that Skynet starts.

Codex does not always write the tier into its session file, and then the turn looks like one at the standard
price. For a turn of the chat engine, Skynet looks it up in the engine's database, as T3 Code does. For a turn
that Skynet starts itself, it appends one line to a file in its local state folder: the native thread and turn,
the model, and the tier. It holds no text of the chat.

The match rules follow T3 Code (``CodexUsageHistory.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)

_FILE = "codex-turn-tiers.jsonl"
# The first running event of an attempt precedes any later change of the chat's model choice.
_ENGINE_TURNS = """
WITH matched AS MATERIALIZED (
  SELECT
    attempt.thread_id AS thread_id,
    attempt.run_id AS run_id,
    attempt.attempt_id AS attempt_id,
    json_extract(attempt.payload_json, '$.nativeThreadId') AS native_thread,
    json_extract(turn.payload_json, '$.nativeTurnRef.nativeId') AS native_turn
  FROM orchestration_v2_projection_provider_turns AS turn
  LEFT JOIN orchestration_v2_projection_run_attempts AS attempt
    ON attempt.attempt_id = turn.run_attempt_id
    AND attempt.thread_id = turn.thread_id
    AND attempt.provider_thread_id = turn.provider_thread_id
  WHERE json_extract(turn.payload_json, '$.nativeTurnRef.driver') = 'codex'
    AND json_extract(turn.payload_json, '$.nativeTurnRef.nativeId') IN (SELECT value FROM json_each(?))
),
streams AS MATERIALIZED (SELECT DISTINCT thread_id FROM matched WHERE thread_id IS NOT NULL),
running AS MATERIALIZED (
  SELECT
    event.stream_id AS thread_id,
    json_extract(event.payload_json, '$.id') AS run_id,
    json_extract(event.payload_json, '$.activeAttemptId') AS attempt_id,
    json_extract(event.payload_json, '$.modelSelection') AS selection,
    ROW_NUMBER() OVER (
      PARTITION BY
        event.stream_id,
        json_extract(event.payload_json, '$.id'),
        json_extract(event.payload_json, '$.activeAttemptId')
      ORDER BY event.sequence
    ) AS place
  FROM streams
  CROSS JOIN orchestration_events AS event
  WHERE event.aggregate_kind = 'thread'
    AND event.stream_id = streams.thread_id
    AND event.application_event_version = 2
    AND event.event_type = 'run.updated'
    AND json_extract(event.payload_json, '$.status') = 'running'
)
SELECT matched.native_thread, matched.native_turn, running.selection
FROM matched
LEFT JOIN running
  ON running.thread_id = matched.thread_id
  AND running.run_id = matched.run_id
  AND running.attempt_id = matched.attempt_id
  AND running.place = 1
"""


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


def engine_database(data_dir: str | Path) -> Path:
    """Return the chat engine's database.

    Args:
        data_dir: The engine's data folder.

    Returns:
        The file, which can be missing.
    """
    return Path(data_dir) / "userdata" / "statev2.sqlite"


def read_engine_tiers(data_dir: str | Path, turns: Iterable[str]) -> dict[tuple[str, str, str], str | None]:
    """Read the tiers of the turns that the chat engine started. It opens the engine's database only to read.

    Args:
        data_dir: The engine's data folder.
        turns: Codex's ids of the turns.

    Returns:
        The tier by thread, turn and model. A turn id with more than one row is left out, because
        its tier is not certain. Empty when the database does not answer.
    """
    try:
        path = engine_database(data_dir).resolve()
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.1)) as database:
            rows = database.execute(_ENGINE_TURNS, (json.dumps(sorted(set(turns))),)).fetchall()
    except (OSError, sqlite3.Error) as error:
        logger.warning("The chat engine's Codex speed tiers were not read: %s", type(error).__name__)
        return {}
    found: dict[str, tuple[tuple[str, str, str], str | None] | None] = {}
    for thread, turn, selection in rows:
        chosen = None if turn in found else _choice(selection)
        found[turn] = ((thread, turn, chosen[0]), chosen[1]) if thread and chosen else None
    return dict(one for one in found.values() if one is not None)


def _choice(selection: str | None) -> tuple[str, str | None] | None:
    """Read the model and the tier of one saved model choice.

    Args:
        selection: The choice as JSON text.

    Returns:
        The model and its ``serviceTier``, or ``None`` when the choice does not tell them.
    """
    try:
        choice = json.loads(selection or "null")
        model, options = choice["model"], choice.get("options") or []
        tiers = [option["value"] for option in options if option["id"] == "serviceTier"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(model, str) or not all(isinstance(tier, str) for tier in tiers):
        return None
    return model, tiers[0] if tiers else None
