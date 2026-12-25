"""Keep the Mac app's command sandbox setting for the turns that no message starts.

The setting lives in the app's window, which sends it with each message. A scheduled turn
and the turn that reports background work have no window, so they use what the user's last
message of any chat sent, from ``<local_state_dir>/command-sandbox.json``. A development
backend can run without that folder, and then the process keeps it.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from ..config import settings

SETTING_FILE = "command-sandbox.json"

# The setting of a process without a state folder.
_without_folder: bool | None = None

# Two messages at once: the later one must compare with what the earlier one wrote.
_writing = threading.Lock()


def remember(on: bool) -> None:
    """Keep the setting that a message sent, without the Mac app's state folder only until the process ends.

    Args:
        on: Whether the message's commands run in the sandbox.
    """
    global _without_folder
    if not settings.local_state_dir:
        _without_folder = on
        return
    with _writing:
        if remembered() is on:
            return
        path = Path(settings.local_state_dir) / SETTING_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
        tmp = Path(name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(json.dumps({"on": on}))
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def remembered() -> bool | None:
    """Return the setting that the user's last message sent.

    Returns:
        The setting, or ``None`` when no message stored one or the file cannot be read.
    """
    if not settings.local_state_dir:
        return _without_folder
    try:
        data = json.loads((Path(settings.local_state_dir) / SETTING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    on = data.get("on") if isinstance(data, dict) else None
    return on if isinstance(on, bool) else None
