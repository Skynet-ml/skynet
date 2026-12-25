"""Load the app one time, so that each test server starts as a copy of a process that has it loaded.

Only the fork server of :mod:`server_process` imports this module. Nothing here may start a thread, an event loop or
a database engine, because a fork does not copy them in a usable state.
"""

from __future__ import annotations

import gc

import httpx  # noqa: F401
import uvicorn  # noqa: F401

from core.api import app  # noqa: F401
from core.api.tests import test_app_integration, test_generalist_persistence, test_late_reply_order  # noqa: F401

# Without this, each collection in a server walks the loaded app again and copies its memory pages.
gc.collect()
gc.freeze()
