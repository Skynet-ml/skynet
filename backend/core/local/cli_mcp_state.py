"""Keep the switch of the CLI-control MCP server, and what each chat runs with. [INTERNAL]

The file ``<local state dir>/cli-mcp.json`` holds ``enabled`` and, for each chat
that an outside agent started or set up, its permission mode, model and effort.
The app stores no permission mode of a chat, so the MCP server reads it from
here. A missing or damaged file reads as off, with no chats.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from ..config import settings
from ..safe_paths import replace_file

STATE_FILE = "cli-mcp.json"
_MAX_CHATS = 500
_lock = threading.Lock()


def _read() -> dict[str, Any]:
    """Read the state file.

    Returns:
        ``{"enabled": bool, "chats": {id: {...}}}``.
    """
    data: Any = None
    if settings.local_state_dir:
        try:
            data = json.loads((Path(settings.local_state_dir) / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            data = None
    if not isinstance(data, dict):
        data = {}
    chats = data.get("chats")
    return {
        "enabled": data.get("enabled") is True,
        "chats": {key: value for key, value in chats.items() if isinstance(value, dict)}
        if isinstance(chats, dict)
        else {},
    }


def _write(state: dict[str, Any]) -> None:
    """Replace the state file.

    Args:
        state: The whole state.
    """
    file = Path(settings.local_state_dir) / STATE_FILE
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    replace_file(tmp, file)


def is_enabled() -> bool:
    """Tell whether the user turned the CLI-control MCP server on."""
    return bool(settings.local_mode) and _read()["enabled"]


def set_enabled(enabled: bool) -> None:
    """Turn the CLI-control MCP server on or off.

    Args:
        enabled: The new state of the switch.
    """
    with _lock:
        _write({**_read(), "enabled": enabled})


def chat_settings(conversation_id: str) -> dict[str, Any]:
    """Return what an outside agent last set for a chat.

    Args:
        conversation_id: The chat.

    Returns:
        ``mode``, ``model``, ``effort`` and ``message_id`` as far as they are known, else an empty dict.
    """
    return _read()["chats"].get(conversation_id, {})


def update_chat(conversation_id: str, **values: Any) -> dict[str, Any]:
    """Change what a chat runs with. The newest chats stay when there are too many.

    Args:
        conversation_id: The chat.
        **values: The settings to change.

    Returns:
        The chat's settings after the change.
    """
    with _lock:
        state = _read()
        chats = state["chats"]
        entry = {**chats.pop(conversation_id, {}), **values}
        chats[conversation_id] = entry
        state["chats"] = dict(list(chats.items())[-_MAX_CHATS:])
        _write(state)
    return entry
