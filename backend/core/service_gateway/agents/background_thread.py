"""Start the background threads and timers of a chat, also in a process at its thread limit (SKY-1403)."""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


def start_thread(thread: threading.Thread, *, or_run: bool = False) -> bool:
    """Start background work of a chat; a process at its thread limit logs the failure, and the caller goes on.

    Args:
        thread: The thread or timer.
        or_run: Whether to do the work here when the thread cannot start, because nothing does it later.

    Returns:
        Whether the thread started.
    """
    try:
        thread.start()
        return True
    except Exception as error:
        logger.warning("The thread %s did not start: %s", thread.name, type(error).__name__)
    if or_run:
        try:
            thread.run()
        except Exception as error:
            logger.warning("The work of the thread %s failed: %s", thread.name, type(error).__name__)
    return False
