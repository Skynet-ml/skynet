"""Dictation for a linked Mac app through the user's hosted Skynet account.

The Mac app ships no provider key. A linked app asks hosted for the transcript,
or for the single-use key that opens one live stream.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.engine import Engine

from ..api.errors import DomainError
from . import hosted_link, hosted_proxy

logger = logging.getLogger(__name__)


def ask_hosted(
    engine: Engine | None, username: str, path: str, *, body: bytes = b"", content_type: str = ""
) -> dict[str, Any] | None:
    """Post one dictation call to hosted with the linked account.

    Args:
        engine: Local database, or ``None`` when the store has none.
        username: The local user.
        path: The hosted dictation path, without the leading slash.
        body: The request body.
        content_type: The body's content type, or ``""`` for an empty body.

    Returns:
        The hosted JSON answer, or ``None`` when the Mac is not linked or
        hosted refused the call or could not answer it.
    """
    if engine is None or hosted_link.link_status(engine, username) is None:
        return None
    headers = {"content-type": content_type} if content_type else {}
    try:
        answer = hosted_proxy.forward(engine, username, "POST", path, "", headers, body)
        try:
            if answer.status != 200:
                logger.warning("Hosted dictation answered %s", answer.status)
                return None
            payload = json.loads(b"".join(answer.chunks()))
        finally:
            answer.close()
    except (DomainError, ValueError) as exc:
        logger.warning("Hosted dictation failed (%s)", type(exc).__name__)
        return None
    return payload if isinstance(payload, dict) else None
