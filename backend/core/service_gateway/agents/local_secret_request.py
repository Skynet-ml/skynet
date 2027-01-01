"""The ``request_secret`` tool of a CLI chat on this Mac.

It asks the user for one value, or for several in one card, and gives the agent
a one-use reference or an owner-only file. The value goes from the card to
:mod:`core.local.chat_secrets` and never passes through this module. A call that
gives a ``name`` still shows the card of :mod:`.secret_request`, which saves a
secret on the user's account for one host.

Ported from T3 Code (``packages/contracts/src/orchestratorMcp.ts`` and
``apps/server/src/mcp/toolkits/environment``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import dspy

from ...local.chat_secrets import DELIVERY_FILE, DELIVERY_REF, ChatSecrets
from .secret_request import SECRET_REQUEST_TOOL, secret_request_result

DEFAULT_TIMEOUT_MS = 600_000
MIN_TIMEOUT_MS = 1000
MAX_TIMEOUT_MS = 3_600_000
_FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
_FIELD_KEYS = {"name", "label", "placeholder", "secret", "optional"}
_MAX_FIELDS = 8
_MAX_TEXT = {"label": 80, "reason": 500, "placeholder": 200, "clientRequestId": 200, "url": 2000}
_ARGUMENTS = {
    "label": "What the user must give, in a few words, e.g. 'Linear API key'.",
    "reason": "Why you need it and what it will be used for, in one short line in the reply language.",
    "url": "Optional http or https page where the user can get it. The card shows it as a button.",
    "placeholder": "Optional example of the format. Never a real value.",
    "delivery": "'secretRef' (default) or 'file'.",
    "fields": (
        "Only with delivery 'file': 1 to 8 values in one card, each {name, label, placeholder?, secret?, optional?}. "
        "secret false shows what the user types, e.g. for a user name."
    ),
    "timeoutMs": "How long the card waits: 1000 to 3600000. The default is 600000, ten minutes.",
    "clientRequestId": "Optional id of your own. A retry with the same id returns the first result with no new card.",
    "name": "Only for a secret of the user's Skynet account: its environment variable name.",
    "purpose": "Only with name: what the secret is for, in one short line.",
    "host": "Only with name: the bare host the secret goes to, or empty for a name in a local folder's .env.",
}


@dataclass(frozen=True)
class ChatSecretScope:
    """The chat that a turn's secrets belong to."""

    store: ChatSecrets
    owner: str
    conversation_id: str


def known_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only the tool's own arguments, so a value in another one never reaches the chat's record.

    Args:
        arguments: What the agent sent.

    Returns:
        The arguments that the tool has.
    """
    return {key: value for key, value in arguments.items() if key in _ARGUMENTS}


def asks_for_account_secret(arguments: Mapping[str, Any]) -> bool:
    """Tell whether a call wants a secret of the user's Skynet account.

    Args:
        arguments: The call's arguments.

    Returns:
        Whether it names one.
    """
    return bool(arguments.get("name"))


def local_request_problem(arguments: Mapping[str, Any]) -> str | None:
    """Check a call before its card shows.

    Args:
        arguments: The call's arguments.

    Returns:
        What to fix, for the agent, or ``None`` when the card can show.
    """
    for key in ("label", "reason"):
        if not str(arguments.get(key) or "").strip():
            return f"Not shown: give a {key}."
    for key, limit in _MAX_TEXT.items():
        if len(str(arguments.get(key) or "")) > limit:
            return f"Not shown: {key} can have at most {limit} characters."
    if (url := arguments.get("url")) and not _is_web_page(str(url)):
        return "Not shown: url must be an http or https address."
    delivery = arguments.get("delivery") or DELIVERY_REF
    if delivery not in (DELIVERY_REF, DELIVERY_FILE):
        return "Not shown: delivery must be 'secretRef' or 'file'."
    timeout = arguments.get("timeoutMs")
    if timeout is not None and (
        isinstance(timeout, bool) or not isinstance(timeout, int) or not MIN_TIMEOUT_MS <= timeout <= MAX_TIMEOUT_MS
    ):
        return f"Not shown: timeoutMs must be a whole number from {MIN_TIMEOUT_MS} to {MAX_TIMEOUT_MS}."
    fields = arguments.get("fields")
    if not fields:
        return None
    if delivery != DELIVERY_FILE:
        return "Not shown: fields need delivery 'file'."
    return _fields_problem(fields)


def _is_web_page(url: str) -> bool:
    """Tell whether an address is a web page that the card may open.

    Args:
        url: The address.

    Returns:
        Whether it is one, with no sign-in in it.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc


def _fields_problem(fields: Any) -> str | None:
    """Check the fields of a card.

    Args:
        fields: What the agent sent.

    Returns:
        What to fix, or ``None``.
    """
    if not isinstance(fields, list) or len(fields) > _MAX_FIELDS or not all(isinstance(row, dict) for row in fields):
        return f"Not shown: fields must be a list of 1 to {_MAX_FIELDS} objects."
    for row in fields:
        if not _FIELD_NAME.fullmatch(str(row.get("name") or "")) or not str(row.get("label") or "").strip():
            return "Not shown: each field needs a label and a name of letters, digits and _, starting with a letter."
        if not row.keys() <= _FIELD_KEYS:
            return "Not shown: a field has only name, label, placeholder, secret and optional."
        if any(not isinstance(row.get(key, False), bool) for key in ("secret", "optional")):
            return "Not shown: secret and optional are true or false."
        if any(len(str(row.get(key) or "")) > _MAX_TEXT[key] for key in ("label", "placeholder")):
            return "Not shown: a label or a placeholder of a field is too long."
    if len({row["name"] for row in fields}) != len(fields):
        return "Not shown: two fields have the same name."
    return None


def required_fields(arguments: Mapping[str, Any]) -> dict[str, bool]:
    """Return which fields the user must fill.

    Args:
        arguments: The checked arguments.

    Returns:
        Whether each field is required, by its name; empty for a card with one value.
    """
    return {row["name"]: not row.get("optional", False) for row in arguments.get("fields") or []}


def local_secret_request_tool() -> dspy.Tool:
    """Build the ``request_secret`` tool of a CLI chat on this Mac.

    The approval wrapper answers a call that asks for a value. The body runs
    only for a saved account secret.

    Returns:
        The tool, unwrapped.
    """

    async def request_secret(
        label: str = "",
        reason: str = "",
        url: str = "",
        placeholder: str = "",
        delivery: str = DELIVERY_REF,
        fields: list[dict[str, Any]] | None = None,
        timeoutMs: int = DEFAULT_TIMEOUT_MS,  # noqa: N803 - the agent sees the name
        clientRequestId: str = "",  # noqa: N803 - the agent sees the name
        name: str = "",
        purpose: str = "",
        host: str = "",
    ) -> Any:
        """Report the account secret the user saved in the card."""
        return secret_request_result(name, saved=True)

    return dspy.Tool(
        request_secret,
        name=SECRET_REQUEST_TOOL,
        desc=(
            "Ask the user for a key, token, PIN or password through a secure card. Give label and reason. Never ask "
            "for a secret in the chat, and never repeat one the user pasted. The call waits for the answer.\n"
            "delivery 'secretRef' (default): returns {status: 'saved', secretRef}. You never see the value. The "
            "reference works once, only in this chat, and only in Skynet's own tools, such as add_mcp_server.\n"
            "delivery 'file': returns {status: 'saved', file}, or files by field name. It is an owner-only file for "
            "your shell commands. Read it inside a command and never print, copy or commit it. Quote the path. "
            "Skynet deletes it after 24 hours.\n"
            "Another status is 'declined', 'cancelled' or 'timed_out', with a note on what to do.\n"
            "For a secret that a [services.<name>] entry of ascent.toml sends as ${NAME}, give only name, purpose "
            "and host. That saves it on the user's Skynet account and returns {name, status}."
        ),
        arg_desc=dict(_ARGUMENTS),
    )
