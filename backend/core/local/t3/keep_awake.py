"""The switch that keeps the computer awake while a chat works.

Two parts hold the sleep: the desktop app, which reads this switch, and the chat engine, which has its own setting.
The switch here is the truth, so a new engine gets it at each start.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from ...config import settings
from ...safe_paths import replace_file
from .client import T3Client

SETTINGS_FILE = "keep-awake.json"


def is_enabled() -> bool:
    """Tell whether a working chat keeps the computer awake.

    Returns:
        The user's choice; True when the user made none.
    """
    try:
        stored = json.loads((Path(settings.local_state_dir) / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(stored, dict) or stored.get("enabled") is not False


def set_enabled(enabled: bool) -> None:
    """Store whether a working chat keeps the computer awake.

    Args:
        enabled: The user's choice.
    """
    path = Path(settings.local_state_dir) / SETTINGS_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{SETTINGS_FILE}.{uuid4().hex}")
    try:
        draft.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
        replace_file(draft, path)
    finally:
        draft.unlink(missing_ok=True)


async def sync(client: T3Client) -> None:
    """Give the engine the stored switch.

    Args:
        client: The client of the engine.
    """
    await client.call("keepAwake", "set", is_enabled())
