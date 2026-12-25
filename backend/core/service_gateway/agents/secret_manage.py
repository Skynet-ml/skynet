"""Chat tools that list, delete and re-host the user's saved secrets without values.

``list_saved_secrets`` reads names and hosts. ``delete_saved_secret`` and
``set_secret_hosts`` change the account, so the approval gate guards them by
trust mode: Ask mode asks, Auto-review judges the call (and asks when the
turn has no review), and Yolo runs it. A ``set_secret_hosts`` call that
adds a host asks in every trust mode
(:func:`secret_hosts_added`): a new host can receive the secret. The gate
hands the hosts it read to the tool (``checked_secret_hosts``), and the tool
changes them only while they are still the same. A
``save_secret_from_command`` call that sends its value to any host asks in
every trust mode too (:func:`secret_save_hosts`). No tool here reads or returns a value; to change a value the agent uses
``request_secret`` (the user types it) or ``save_secret_from_command``, which
both replace a saved secret of the same name.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import Any

import dspy

from ...api.errors import DomainError
from ...connectors.saved_secrets import SavedSecretStore, SavedSecretView, clean_allowed_hosts

LIST_SAVED_SECRETS_TOOL = "list_saved_secrets"
DELETE_SAVED_SECRET_TOOL = "delete_saved_secret"
SET_SECRET_HOSTS_TOOL = "set_secret_hosts"
# The hosts that the approval gate read for this set_secret_hosts call; None when no gate ran.
checked_secret_hosts: ContextVar[tuple[str, ...] | None] = ContextVar("checked_secret_hosts", default=None)

SECRET_MANAGE_PROMPT = """\
Managing saved secrets: list_saved_secrets shows the names and hosts, never \
values. delete_saved_secret removes one, and set_secret_hosts replaces the \
hosts a secret may go to. To change a secret's value, call request_secret \
(the user types it) or save_secret_from_command with the same name: the new \
value replaces the old one. request_secret saves only the one host you pass, \
so call set_secret_hosts afterwards when the secret had more hosts. \
save_secret_from_command keeps the secret's hosts and adds the host you pass."""


def _row(view: SavedSecretView) -> dict[str, Any]:
    """Describe one saved secret for the model, without its value.

    Args:
        view: The masked view.

    Returns:
        The name, the hosts and the last change time.
    """
    row = {"name": view.name, "hosts": list(view.allowed_hosts), "updated_at": view.updated_at.isoformat()}
    # Commands cannot read a network secret: the sandbox's network adds this header for its hosts.
    return {**row, "network_header": view.header} if view.header else row


def secret_current_hosts(store: SavedSecretStore, username: str, arguments: dict[str, Any]) -> tuple[str, ...]:
    """Read the hosts that the saved secret of a ``set_secret_hosts`` call has now.

    Args:
        store: The saved-secret store.
        username: The chat's user.
        arguments: The call's arguments, as the tool receives them.

    Returns:
        The secret's hosts, or an empty tuple when the user has no secret of that name.
    """
    name = str(arguments.get("name") or "").strip()
    return next((view.allowed_hosts for view in store.list(username) if view.name == name), ())


def secret_hosts_added(current: tuple[str, ...], arguments: dict[str, Any]) -> bool:
    """Tell whether a ``set_secret_hosts`` call gives a saved secret a host it did not have.

    Args:
        current: The secret's hosts now, from :func:`secret_current_hosts`.
        arguments: The call's arguments, as the tool receives them.

    Returns:
        True when the new list holds a host that is not in ``current``.
    """
    try:
        hosts = clean_allowed_hosts(list(arguments.get("hosts") or []))
    except ValueError:
        # The tool refuses the same list and changes nothing.
        return False
    return bool(set(hosts) - set(current))


def secret_save_hosts(store: SavedSecretStore, username: str, arguments: dict[str, Any]) -> tuple[str, ...]:
    """Name the hosts that a ``save_secret_from_command`` call sends the new value to.

    The save keeps the secret's current hosts and adds the call's host, so a
    new value for a secret that has a host reaches that host.

    Args:
        store: The saved-secret store.
        username: The chat's user.
        arguments: The call's arguments, as the tool receives them.

    Returns:
        The current hosts and the new host, or an empty tuple when the value reaches no host.
    """
    name = str(arguments.get("name") or "").strip()
    current = next((view.allowed_hosts for view in store.list(username) if view.name == name), ())
    host = str(arguments.get("host") or "").strip()
    try:
        added = clean_allowed_hosts([host]) if host else []
    except ValueError:
        # The tool refuses the same host and saves nothing.
        added = []
    return tuple(dict.fromkeys([*current, *added]))


def secret_manage_tools(store: SavedSecretStore, username: str) -> list[dspy.Tool]:
    """Build the list, delete and set-hosts tools for one user.

    Args:
        store: The saved-secret store.
        username: The chat's user.

    Returns:
        The three tools, unwrapped.
    """

    async def list_saved_secrets() -> Any:
        """List the user's saved secrets without values.

        Returns:
            One entry for each secret.
        """
        views = await asyncio.to_thread(store.list, username)
        return [_row(view) for view in views]

    def delete(name: str) -> dict[str, str]:
        """Delete the named secret.

        Args:
            name: The secret's name.

        Returns:
            The name and ``deleted`` or ``not_found``.
        """
        match = next((view for view in store.list(username) if view.name == name), None)
        removed = match is not None and store.remove(username, match.id)
        return {"name": name, "status": "deleted" if removed else "not_found"}

    async def delete_saved_secret(name: str) -> Any:
        """Delete one saved secret.

        Args:
            name: The secret's name.

        Returns:
            The name and ``deleted`` or ``not_found``.
        """
        return await asyncio.to_thread(delete, name.strip())

    def set_hosts(name: str, hosts: list[str]) -> dict[str, Any] | str:
        """Replace the named secret's hosts.

        Args:
            name: The secret's name.
            hosts: The new hosts.

        Returns:
            The secret without its value, or what to fix.
        """
        try:
            cleaned = clean_allowed_hosts(hosts)
        except ValueError as exc:
            return f"Error: not changed. {exc}"
        current = checked_secret_hosts.get()
        if current is None:
            return "Error: not changed. The approval check of the secret's hosts did not run."
        try:
            view = store.set_allowed_hosts(username, name, cleaned, current)
        except DomainError as exc:
            if exc.code == "secrets.network_only":
                return "Error: not changed. Only the user can change a network secret, in Settings."
            return {"name": name, "status": "not_found"}
        if view is None:
            return (
                "Error: not changed. The secret's hosts changed after the check. Call list_saved_secrets and try again."
            )
        return {**_row(view), "status": "updated"}

    async def set_secret_hosts(name: str, hosts: list[str]) -> Any:
        """Replace the hosts one saved secret may go to.

        Args:
            name: The secret's name.
            hosts: The new hosts.

        Returns:
            The secret without its value, or what to fix.
        """
        return await asyncio.to_thread(set_hosts, name.strip(), list(hosts))

    return [
        dspy.Tool(
            list_saved_secrets,
            name=LIST_SAVED_SECRETS_TOOL,
            desc=(
                "List the secrets saved on the user's account: each one's name, the hosts it may go to, and when "
                "it last changed. Values never come back."
            ),
        ),
        dspy.Tool(
            delete_saved_secret,
            name=DELETE_SAVED_SECRET_TOOL,
            desc="Delete one saved secret from the user's account. Returns {name, status}: 'deleted' or 'not_found'.",
            arg_desc={"name": "The secret's name, as list_saved_secrets shows it."},
        ),
        dspy.Tool(
            set_secret_hosts,
            name=SET_SECRET_HOSTS_TOOL,
            desc=(
                "Replace the hosts a saved secret may go to, and keep its value. Returns the secret without its "
                "value, or status 'not_found'. An empty list means the secret goes to no host."
            ),
            arg_desc={
                "name": "The secret's name, as list_saved_secrets shows it.",
                "hosts": "The full new list of hosts, e.g. ['api.openai.com'] or ['*.example.com'].",
            },
        ),
    ]


__all__ = [
    "DELETE_SAVED_SECRET_TOOL",
    "LIST_SAVED_SECRETS_TOOL",
    "SECRET_MANAGE_PROMPT",
    "SET_SECRET_HOSTS_TOOL",
    "checked_secret_hosts",
    "secret_current_hosts",
    "secret_hosts_added",
    "secret_manage_tools",
    "secret_save_hosts",
]
