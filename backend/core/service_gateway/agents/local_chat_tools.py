"""Tools of a stored Mac app chat: add an MCP server, and show the user a message in the middle of a turn.

Ported from T3 Code (``mcp/toolkits/environment`` and ``mcp/toolkits/message``), MIT License,
Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import dspy

from ...billing.mcp_oauth_client import McpOAuthError
from ...local import local_mcp
from ...local.chat_secrets import ChatSecretError
from .local_secret_request import ChatSecretScope

ADD_MCP_SERVER_TOOL = "add_mcp_server"
SEND_TO_USER_TOOL = "send_to_user"
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def _is_secret(value: Any) -> bool:
    """Tell whether a value names a one-use reference.

    Args:
        value: A value of the agent.

    Returns:
        Whether it is ``{secretRef, prefix?}``.
    """
    return (
        isinstance(value, dict)
        and value.keys() <= {"secretRef", "prefix"}
        and isinstance(value.get("secretRef"), str)
        and isinstance(value.get("prefix", ""), str)
    )


def _named_values_problem(values: dict[str, Any] | None, name_pattern: re.Pattern[str]) -> str | None:
    """Check variables or headers before a reference is used up.

    Args:
        values: The values by name.
        name_pattern: What a name looks like.

    Returns:
        What to fix, or ``None``.
    """
    for name, value in (values or {}).items():
        if not name_pattern.fullmatch(name):
            return "A name in env or headers is not valid."
        if not isinstance(value, str) and not _is_secret(value):
            return f"The value of {name} must be text or {{secretRef, prefix?}}."
    return None


def _oauth_problem(oauth: dict[str, Any] | None) -> str | None:
    """Check an OAuth client before a reference is used up.

    Args:
        oauth: The client.

    Returns:
        What to fix, or ``None``.
    """
    if not oauth:
        return None
    client_id = oauth.get("clientId")
    secret = oauth.get("clientSecret")
    if not oauth.keys() <= {"clientId", "clientSecret"} or not isinstance(client_id, str) or not client_id:
        return "oauth takes a clientId, and an optional clientSecret."
    if secret is not None and not (_is_secret(secret) and not secret.get("prefix")):
        return "clientSecret must be {secretRef}."
    return None


def _add_with_secrets(
    body: dict[str, Any], values: dict[str, Any], client_secret: dict[str, Any] | None, scope: ChatSecretScope | None
) -> None:
    """Add a server, and put its variables or headers and its client secret in the Keychain.

    The server joins the list turned off, so the list checks every field before a one-use reference is used up.
    When a later step fails, the server leaves the list again.

    Args:
        body: The server without its values.
        values: Its variables or headers.
        client_secret: The reference of its OAuth client secret.
        scope: The chat whose references may be used.

    Raises:
        McpOAuthError: When the list refuses the server.
        ChatSecretError: When a reference cannot be used or the Keychain takes no value.
    """
    manager = local_mcp.get_manager()
    if not values and client_secret is None:
        manager.add_server(body)
        return
    listed = {**body, "secret_names": list(values), "enabled": False}
    manager.add_server(listed)
    try:
        refs = [value["secretRef"] for value in (*values.values(), client_secret) if isinstance(value, dict)]
        if refs and scope is None:
            raise ChatSecretError("ref_unavailable")
        opened = iter(scope.store.consume(scope.owner, scope.conversation_id, refs) if scope and refs else [])
        plain = {
            name: value if isinstance(value, str) else value.get("prefix", "") + next(opened)
            for name, value in values.items()
        }
        # The HTTP client puts a header that it refuses in its error text.
        if body.get("url") and not all(value.isascii() and value.isprintable() for value in plain.values()):
            raise ChatSecretError("value_not_allowed_in_header")
        if not manager._save_imported(local_mcp.ServerConfig.model_validate(listed), plain):
            raise ChatSecretError("store_failed")
        changes: dict[str, Any] = {"enabled": True}
        if client_secret is not None:
            changes["oauth"] = {**body["oauth"], "client_secret": next(opened)}
        manager.update_server(body["name"], changes)
    except Exception:
        manager.remove_server(body["name"])
        raise


def add_mcp_server_tool(secret_scope: ChatSecretScope | None = None) -> dspy.Tool:
    """Build the tool that adds an MCP server to this Mac's list.

    It must ask in every mode: a command server runs a program on the user's computer.

    Args:
        secret_scope: The chat whose one-use secret references the tool may open.

    Returns:
        The tool, unwrapped.
    """

    async def add(
        name: str,
        url: str = "",
        command: str = "",
        args: list[str] | None = None,
        env: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        oauth: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Add one server.

        Args:
            name: The server's name.
            url: The address of a web server.
            command: The program of a local server.
            args: The program's arguments.
            env: The program's variables.
            headers: The web server's headers.
            oauth: The web server's own OAuth client.

        Returns:
            What was added, or an error.
        """
        if bool(url) == bool(command):
            return {"error": "Give a url for a web server, or a command for a local one. Not both."}
        if url and (args or env):
            return {"error": "Only a command takes args and env."}
        if command and (headers or oauth):
            return {"error": "Only a url takes headers and oauth."}
        problem = _named_values_problem(env, _ENV_NAME) or _named_values_problem(headers, _HEADER_NAME)
        if problem or (problem := _oauth_problem(oauth)):
            return {"error": problem}
        body: dict[str, Any] = (
            {"name": name, "type": "http", "url": url}
            if url
            else {"name": name, "type": "stdio", "command": command, "args": args or []}
        )
        if oauth:
            body["oauth"] = {"client_id": oauth["clientId"]}
        try:
            await asyncio.to_thread(
                _add_with_secrets, body, env or headers or {}, (oauth or {}).get("clientSecret"), secret_scope
            )
        except McpOAuthError as error:
            return {"error": f"The server was not added: {error.code}."}
        except ChatSecretError as error:
            return {"error": f"The server was not added: {error.reason}."}
        return {
            "added": name,
            "next": "The server's tools come with a later turn. If it needs a sign-in, the user gives it in the app's "
            "Connectors settings. Never ask for a key in the chat.",
        }

    return dspy.Tool(
        add,
        name=ADD_MCP_SERVER_TOOL,
        desc=(
            "Add an MCP server to the user's list on this computer, only when the user asks for it. The user sees "
            "the call and must approve it. Never put a key, token or password in a field as text"
            + (
                ": get a secretRef from request_secret, and give {secretRef: '...'} as the value. A failed call can "
                "use up the reference."
                if secret_scope
                else ". This tool opens no secretRef: a server that needs a secret takes another tool that opens one, "
                "or the user adds it in the app's Connectors settings."
            )
        ),
        arg_desc={
            "name": "A short name with letters, digits, - or _.",
            "url": "The http or https address of a web server. Leave it out for a local server.",
            "command": "The program that runs a local server. Leave it out for a web server.",
            "args": "The program's arguments, one item each. Never a secret.",
            "env": "Only with command: its variables by name. Each value is text, or {secretRef, prefix?} for a secret.",
            "headers": (
                "Only with url: its headers by name. Each value is text, or {secretRef, prefix?} for a secret, e.g. "
                "{'Authorization': {'secretRef': '...', 'prefix': 'Bearer '}}."
            ),
            "oauth": "Only with url, for a client that the user registered: {clientId, clientSecret?: {secretRef}}.",
        },
    )


def send_to_user_tool() -> dspy.Tool:
    """Build the tool that shows the user a message before the turn ends.

    Claude can shorten the text before a tool call to a summary, but it never shortens a tool's argument.

    Returns:
        The tool, unwrapped.
    """

    async def send(message: str) -> str:
        """Confirm the message; the chat shows it from the call itself.

        Args:
            message: The Markdown text.

        Returns:
            The confirmation.
        """
        return "Shown." if message.strip() else "The message is empty, so nothing shows."

    return dspy.Tool(
        send,
        name=SEND_TO_USER_TOOL,
        desc=(
            "Show the user a Markdown message in this chat, exactly as written, before your turn ends. Use it for "
            "content the user must read in full mid-turn, such as a draft, a code block, or what a question you are "
            "about to ask refers to."
        ),
        arg_desc={"message": "The Markdown text."},
    )
