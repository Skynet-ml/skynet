"""One-call approvals of connector tools, from a chat on the Mac to the hosted MCP proxy.

The hosted proxy runs only the tools that need no person, because its callers
cannot show a prompt. A chat on the Mac can. When a person approves a call
there, the Mac app asks hosted for an approval and sends it with that call.

An approval is a random secret. Hosted stores only its hash, bound to the user
and to one digest of the chat, the connection, the tool and the exact arguments.
It works once and for ``LIFETIME`` only. The proxy uses it up when the call
arrives, so a call that then fails needs a new click.

Hosted cannot see the click. It trusts the Mac app's desktop token for it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..storage.models import McpCallApprovalModel
from .mcp_oauth_client import DEFAULT_MODE_KEY, connections_engine

APPROVAL_HEADER = "X-Skynet-Call-Approval"
CHAT_HEADER = "X-Skynet-Chat"
# The Mac sends the call right after it gets the approval.
LIFETIME = timedelta(seconds=60)


def arguments_hash(arguments: dict[str, Any] | None) -> str:
    """Hash the arguments of one tool call; the order of the keys does not matter.

    Args:
        arguments: The tool arguments.

    Returns:
        The SHA-256 hex digest of their canonical JSON.
    """
    canonical = json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _digest(*texts: str) -> str:
    """Hash the texts of a request for storage and comparison.

    PostgreSQL refuses a NUL and UTF-8 refuses a lone surrogate, and a caller can
    send both. The ASCII form of JSON holds every text, so the digest never fails.

    Args:
        *texts: The texts, in a fixed order.

    Returns:
        The SHA-256 hex digest.
    """
    return hashlib.sha256(json.dumps(texts).encode()).hexdigest()


def issue(username: str, conversation_id: str, connection_id: str, tool: str, arguments_digest: str) -> str:
    """Store one approval and return its secret.

    Args:
        username: The account.
        conversation_id: The chat in which the person approved.
        connection_id: The connection.
        tool: The tool name on the server.
        arguments_digest: The :func:`arguments_hash` of the call.

    Returns:
        The secret, which is stored nowhere.
    """
    secret = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with Session(connections_engine()) as session:
        session.execute(delete(McpCallApprovalModel).where(McpCallApprovalModel.expires_at <= now))
        session.add(
            McpCallApprovalModel(
                token_hash=_digest(secret),
                username=username,
                call_hash=_digest(conversation_id, connection_id, tool, arguments_digest),
                expires_at=now + LIFETIME,
            )
        )
        session.commit()
    return secret


def consume(
    secret: str, username: str, conversation_id: str, connection_id: str, tool: str, arguments: dict[str, Any] | None
) -> bool:
    """Use up the approval of one call.

    Args:
        secret: The secret that came with the call.
        username: The caller.
        conversation_id: The chat that the call names.
        connection_id: The connection.
        tool: The tool name on the server.
        arguments: The arguments of the call.

    Returns:
        True when an unused, unexpired approval matches the call in every field.
    """
    if tool == DEFAULT_MODE_KEY:
        return False
    # One DELETE is the check and the use, so only one of two parallel calls gets the row.
    with Session(connections_engine()) as session:
        used = session.execute(
            delete(McpCallApprovalModel)
            .where(
                McpCallApprovalModel.token_hash == _digest(secret),
                McpCallApprovalModel.username == username,
                McpCallApprovalModel.call_hash
                == _digest(conversation_id, connection_id, tool, arguments_hash(arguments)),
                McpCallApprovalModel.expires_at > datetime.now(UTC),
            )
            .returning(McpCallApprovalModel.token_hash),
            execution_options={"synchronize_session": False},
        ).all()
        session.commit()
    return len(used) == 1
