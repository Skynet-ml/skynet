"""Whether the person looks at the Mac app now.

Each window of the app says with its notification poll whether it has the
focus. An open chat in a window behind others follows its turn, but nobody
reads it there, so its notifications must still come. Kept in this process
only: the Mac app runs one API process. The hosted app has no such poll, so
there :func:`is_away` is always false.
"""

from __future__ import annotations

import threading
import time

# Chromium slows the poll of a hidden window to about one a minute. A window that is silent for longer is closed.
_FRESH_SECONDS = 90.0

_LOCK = threading.Lock()
# By user, then by window: whether it had the focus, and when it said so.
_WINDOWS: dict[str, dict[str, tuple[bool, float]]] = {}


def note_focus(username: str, window: str, focused: bool) -> None:
    """Keep what a window of the app says about its focus.

    Args:
        username: The signed-in local user.
        window: The window's own id.
        focused: Whether it has the focus.
    """
    now = time.monotonic()
    with _LOCK:
        fresh = {key: seen for key, seen in _WINDOWS.get(username, {}).items() if now - seen[1] < _FRESH_SECONDS}
        _WINDOWS[username] = {**fresh, window: (focused, now)}


def is_away(username: str) -> bool:
    """Tell whether the app is open and none of its windows has the focus.

    Args:
        username: The local user.

    Returns:
        True when each window that spoke lately is behind another app; false when none spoke.
    """
    now = time.monotonic()
    with _LOCK:
        fresh = [focused for focused, at in _WINDOWS.get(username, {}).values() if now - at < _FRESH_SECONDS]
    return bool(fresh) and not any(fresh)
