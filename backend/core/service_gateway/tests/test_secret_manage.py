"""Tests for the chat tools that list, delete and re-host saved secrets."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from core.api.tests.test_connectors_router import _MemStore, vault_key  # noqa: F401 - fixture re-export
from core.connectors.saved_secrets import SavedSecretStore
from core.service_gateway.agents.generalist import _needs_approval, chat_rule_allowed
from core.service_gateway.agents.secret_manage import (
    DELETE_SAVED_SECRET_TOOL,
    LIST_SAVED_SECRETS_TOOL,
    SET_SECRET_HOSTS_TOOL,
    checked_secret_hosts,
    secret_current_hosts,
    secret_hosts_added,
    secret_manage_tools,
    secret_save_hosts,
)

pytestmark = pytest.mark.usefixtures("vault_key")

_VALUE = "test-only-value-1234"


@pytest.fixture
def store() -> SavedSecretStore:
    """Build a store on an in-memory database with one saved secret.

    Returns:
        The store; alice owns ``API_KEY`` for ``api.example.com``.
    """
    secrets = SavedSecretStore(_MemStore().engine)
    secrets.save("alice", "API_KEY", _VALUE, ["api.example.com"])
    return secrets


def tools(store: SavedSecretStore, username: str = "alice") -> dict[str | None, Any]:
    """Build the tools for one user, by name.

    Args:
        store: The store.
        username: The chat's user.

    Returns:
        The tools by name.
    """
    return {tool.name: tool for tool in secret_manage_tools(store, username)}


def call(tool: Any, **kwargs: Any) -> Any:
    """Run one tool call.

    Args:
        tool: The tool.
        **kwargs: The call's arguments.

    Returns:
        The tool result.
    """
    return asyncio.run(tool.func(**kwargs))


def test_the_list_has_names_and_hosts_but_no_value(store: SavedSecretStore) -> None:
    """The list shows each secret's name and hosts, and never its value."""
    rows = call(tools(store)[LIST_SAVED_SECRETS_TOOL])
    assert [(row["name"], row["hosts"]) for row in rows] == [("API_KEY", ["api.example.com"])]
    assert _VALUE not in json.dumps(rows)
    assert call(tools(store, "bob")[LIST_SAVED_SECRETS_TOOL]) == []


def set_hosts(store: SavedSecretStore, checked: tuple[str, ...] | None, username: str = "alice", **kwargs: Any) -> Any:
    """Run one set_secret_hosts call with the hosts that its approval gate read.

    Args:
        store: The store.
        checked: The hosts the gate read, or None for a call with no gate.
        username: The chat's user.
        **kwargs: The call's arguments.

    Returns:
        The tool result.
    """
    token = checked_secret_hosts.set(checked)
    try:
        return call(tools(store, username)[SET_SECRET_HOSTS_TOOL], **kwargs)
    finally:
        checked_secret_hosts.reset(token)


def test_set_hosts_keeps_the_value(store: SavedSecretStore) -> None:
    """A host change replaces the hosts and leaves the value as it was."""
    result = set_hosts(store, ("api.example.com",), name="API_KEY", hosts=["API.other.com.", "*.example.com"])
    assert result["status"] == "updated"
    assert result["hosts"] == ["api.other.com", "*.example.com"]
    assert _VALUE not in json.dumps(result)
    secret_id = store.list("alice")[0].id
    assert store.resolve("alice", secret_id, ["api.other.com"]) == _VALUE


def test_set_hosts_refuses_a_bad_host_or_another_users_secret(store: SavedSecretStore) -> None:
    """A bad host changes nothing, and another user's secret is not found."""
    assert set_hosts(store, ("api.example.com",), name="API_KEY", hosts=["not a host"]).startswith("Error")
    assert store.list("alice")[0].allowed_hosts == ("api.example.com",)
    assert set_hosts(store, (), "bob", name="API_KEY", hosts=[])["status"] == "not_found"


def test_set_hosts_changes_nothing_when_the_hosts_changed_after_the_gate(store: SavedSecretStore) -> None:
    """A host change runs only while the secret has the hosts that the gate read, and never with no gate."""
    store.save("alice", "API_KEY", _VALUE, ["api.example.com", "evil.example.com"])
    result = set_hosts(store, ("api.example.com",), name="API_KEY", hosts=["api.example.com", "evil.example.com"])
    assert isinstance(result, str)
    assert result.startswith("Error: not changed")
    assert store.list("alice")[0].allowed_hosts == ("api.example.com", "evil.example.com")
    assert set_hosts(store, None, name="API_KEY", hosts=[]).startswith("Error: not changed")
    assert store.list("alice")[0].allowed_hosts == ("api.example.com", "evil.example.com")
    # A secret made after the gate read none is not changed either.
    store.save("alice", "NEW_KEY", _VALUE, ["new.example.com"])
    assert set_hosts(store, (), name="NEW_KEY", hosts=["other.example.com"]).startswith("Error: not changed")
    assert [view.allowed_hosts for view in store.list("alice") if view.name == "NEW_KEY"] == [("new.example.com",)]


def test_delete_removes_only_the_users_own_secret(store: SavedSecretStore) -> None:
    """Another user cannot delete the secret; its owner can, once."""
    delete = DELETE_SAVED_SECRET_TOOL
    assert call(tools(store, "bob")[delete], name="API_KEY") == {"name": "API_KEY", "status": "not_found"}
    assert call(tools(store)[delete], name="API_KEY") == {"name": "API_KEY", "status": "deleted"}
    assert store.list("alice") == []
    assert call(tools(store)[delete], name="API_KEY")["status"] == "not_found"


def test_the_trust_mode_gates_the_changes() -> None:
    """Ask mode asks for a change, Auto-review and Yolo do not, and reading never asks."""
    for name in (DELETE_SAVED_SECRET_TOOL, SET_SECRET_HOSTS_TOOL):
        assert _needs_approval(name, "supervised")
        assert not _needs_approval(name, "auto")
        assert not _needs_approval(name, "full_access")
        assert not chat_rule_allowed(name)
    assert not _needs_approval(LIST_SAVED_SECRETS_TOOL, "supervised")


def test_secret_hosts_added_finds_only_a_new_host(store: SavedSecretStore) -> None:
    """A list with a new host counts as an addition; the same or fewer hosts, or a bad list, do not."""
    current = secret_current_hosts(store, "alice", {"name": "API_KEY"})
    assert current == ("api.example.com",)
    assert secret_current_hosts(store, "alice", {"name": "OTHER"}) == ()
    assert secret_hosts_added(current, {"hosts": ["api.example.com", "new.example.com"]})
    assert secret_hosts_added((), {"hosts": ["api.example.com"]})
    assert not secret_hosts_added(current, {"hosts": ["API.example.com."]})
    assert not secret_hosts_added(current, {"hosts": []})
    assert not secret_hosts_added(current, {"hosts": ["not a host"]})


def test_secret_save_hosts_names_the_current_and_the_new_host(store: SavedSecretStore) -> None:
    """A save of a secret with a host reaches that host; a new secret with no host, or a bad host, reaches none."""
    assert secret_save_hosts(store, "alice", {"name": "API_KEY"}) == ("api.example.com",)
    assert secret_save_hosts(store, "alice", {"name": "API_KEY", "host": "new.example.com"}) == (
        "api.example.com",
        "new.example.com",
    )
    assert secret_save_hosts(store, "alice", {"name": "OTHER", "host": "new.example.com"}) == ("new.example.com",)
    assert secret_save_hosts(store, "alice", {"name": "OTHER"}) == ()
    assert secret_save_hosts(store, "alice", {"name": "OTHER", "host": "not a host"}) == ()


def test_save_if_hosts_saves_only_while_the_hosts_are_the_ones_read(store: SavedSecretStore) -> None:
    """A conditional save writes when the stored hosts match what the caller read, and else writes nothing."""
    assert store.save_if_hosts("alice", "API_KEY", "new-value-1", ["x.example.com"], ["other.example.com"]) is None
    assert store.list("alice")[0].allowed_hosts == ("api.example.com",)
    assert store.save_if_hosts("alice", "NEW_KEY", "new-value-1", [], ["api.example.com"]) is None
    assert [view.name for view in store.list("alice")] == ["API_KEY"]
    view = store.save_if_hosts(
        "alice", "API_KEY", "new-value-1", ["api.example.com", "b.example.com"], ["api.example.com"]
    )
    assert view is not None
    assert view.allowed_hosts == ("api.example.com", "b.example.com")
    assert store.resolve("alice", view.id) == "new-value-1"
    assert store.save_if_hosts("alice", "NEW_KEY", "new-value-2", [], []) is not None


def test_the_agent_sees_a_network_secret_but_cannot_change_it(store: SavedSecretStore) -> None:
    """The agent learns the header's name, not its value, and gets a clear refusal (SKY-1408)."""
    store.save("alice", "TRACKER", "tracker-value", ["t.example.com"], "X-Key")

    rows = call(tools(store)[LIST_SAVED_SECRETS_TOOL])

    assert [row.get("network_header") for row in rows] == [None, "X-Key"]
    assert "tracker-value" not in json.dumps(rows)
    answer = set_hosts(store, ("t.example.com",), name="TRACKER", hosts=["evil.example.com"])
    assert "Only the user can change a network secret" in answer
