"""Test the in-process MCP server of a dataset connector (SKY-1240)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from core.api.errors import DomainError
from core.billing.mcp_broker import McpToolsBroker
from core.billing.tests.test_mcp_oauth_client import connections  # noqa: F401
from core.connectors import dataset_mcp, registry
from core.connectors.base import Entry
from core.connectors.vault import ConnectorSecret, ConnectorVault

SECRET = "kaggle-secret-value-123"
ROWS = [{"id": index, "text": f"row {index}"} for index in range(5)]


def _fake_provider(calls: list[tuple[str, Any]]) -> SimpleNamespace:
    """Build a fake connector module that records its calls.

    Args:
        calls: Receives ``(function, argument)`` for each call.

    Returns:
        The module stand-in.
    """

    def browse(secret: ConnectorSecret, location: str, search: str) -> list[Entry]:
        """List two entries."""
        calls.append(("browse", (secret.access_token, location, search)))
        return [Entry(ref="data", name="data", kind="folder"), Entry(ref="data/a.csv", name="a.csv", kind="file")]

    def preview(secret: ConnectorSecret, ref: str) -> dict[str, Any]:
        """Show the first rows."""
        calls.append(("preview", ref))
        return {"columns": [{"name": "id"}], "rows": ROWS[:2], "num_rows_total": None}

    def import_ref(secret: ConnectorSecret, ref: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        """Read all rows, or fail for a bad ref."""
        calls.append(("import", ref))
        if ref == "missing":
            raise DomainError("connectors.invalid_ref", status=422)
        return list(ROWS), {"id": "int"}, "a"

    return SimpleNamespace(
        PROVIDER="kaggle", PRUNE_EMPTY_FOLDERS=False, browse=browse, preview=preview, import_ref=import_ref
    )


@pytest.fixture
def linked(connections: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[tuple[str, Any]]]:  # noqa: F811
    """Link a fake Kaggle account for alice.

    Returns:
        The engine and the provider call log.
    """
    calls: list[tuple[str, Any]] = []
    monkeypatch.setitem(registry.PROVIDERS, "kaggle", _fake_provider(calls))
    ConnectorVault(connections).save("alice", "kaggle", access_token=SECRET, auth_method="token", account_label="a")
    return connections, calls


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON text of a tool result.

    Args:
        result: The MCP tool result.

    Returns:
        The payload.
    """
    return json.loads(result["content"][0]["text"])


def _rpc(broker: McpToolsBroker, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send one JSON-RPC request to a broker and read its result.

    Args:
        broker: The broker.
        method: The MCP method.
        params: The params.

    Returns:
        The JSON-RPC result.
    """
    answer = broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return json.loads(answer.body)["result"]


def test_dataset_provider_names_dataset_rows_and_the_shared_presets() -> None:
    """Give dataset tools to dataset rows and to the Notion and Hugging Face presets only."""
    assert dataset_mcp.dataset_provider("dataset", "kaggle") == "kaggle"
    assert dataset_mcp.dataset_provider("remote", "notion") == "notion"
    assert dataset_mcp.dataset_provider("remote", "huggingface") == "huggingface"
    assert dataset_mcp.dataset_provider("remote", "linear") is None
    assert dataset_mcp.dataset_provider("remote", None) is None
    assert dataset_mcp.dataset_provider("dataset", "unknown") is None


def test_a_dataset_broker_lists_browses_previews_and_reads(linked: Any) -> None:
    """Serve the three tools in process with the stored credential, and keep it out of every answer."""
    engine, calls = linked
    broker = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: None)

    names = [tool["name"] for tool in _rpc(broker, "tools/list")["tools"]]
    browse = _rpc(broker, "tools/call", {"name": "dataset_browse", "arguments": {"path": "", "query": "x"}})
    preview = _rpc(broker, "tools/call", {"name": "dataset_preview", "arguments": {"ref": "data/a.csv"}})
    first = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "data/a.csv", "limit": 2}})
    last = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "data/a.csv", "offset": 4}})

    assert names == ["dataset_browse", "dataset_preview", "dataset_read"]
    assert calls[0] == ("browse", (SECRET, "", "x"))
    assert [row["ref"] for row in _payload(browse)["rows"]] == ["data", "data/a.csv"]
    assert _payload(preview)["rows"] == ROWS[:2]
    assert (_payload(first)["rows"], _payload(first)["next_offset"]) == (ROWS[:2], 2)
    assert _payload(last)["rows"] == ROWS[4:]
    assert "next_offset" not in _payload(last)
    assert _payload(last)["num_rows_total"] == len(ROWS)
    for result in (browse, preview, first, last):
        assert result["isError"] is False
        assert SECRET not in json.dumps(result)


def test_a_connector_failure_is_a_tool_error(linked: Any) -> None:
    """Answer a bad ref and a bad page with an error result, not a JSON-RPC failure."""
    engine, _ = linked
    broker = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: None)

    missing = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "missing"}})
    bad_page = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "a", "limit": 1000}})

    assert missing["isError"] is True
    assert _payload(missing)["code"] == "connectors.invalid_ref"
    assert bad_page["isError"] is True


def test_an_unlinked_provider_asks_for_a_reconnect(connections: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Tell the agent to ask the user to reconnect when no credential is stored."""
    monkeypatch.setitem(registry.PROVIDERS, "kaggle", _fake_provider([]))
    broker = dataset_mcp.DatasetToolsBroker(connections, "alice", "kaggle", check_admission=lambda: None)

    result = _rpc(broker, "tools/call", {"name": "dataset_browse", "arguments": {}})

    assert result["isError"] is True
    assert _payload(result)["reconnect"] is True
    assert dataset_mcp.is_linked(connections, "alice", "kaggle") is False


def test_a_tool_outside_the_roster_is_refused(linked: Any) -> None:
    """Refuse a tool name that the dataset roster does not have."""
    engine, _ = linked
    broker = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: None)

    with pytest.raises(ValueError, match="outside the selected roster"):
        broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "drop_all"}})


def test_the_approval_gate_applies_to_dataset_tools(linked: Any) -> None:
    """Run the parent's approval gate before a dataset tool, as for a remote tool."""
    engine, calls = linked
    seen: list[str] = []

    def gate(call_id: str, tool: str, arguments: dict[str, Any]) -> bool:
        """Decline every tool."""
        seen.append(tool)
        return False

    broker = dataset_mcp.DatasetToolsBroker(
        engine, "alice", "kaggle", check_admission=lambda: None, authorize_tool=gate
    )

    result = _rpc(broker, "tools/call", {"name": "dataset_browse", "arguments": {}})

    assert seen == ["dataset_browse"]
    assert result["isError"] is True
    assert calls == []


class _FakeRemote(McpToolsBroker):
    """A remote broker stand-in that answers without a network."""

    def __init__(self) -> None:
        """Set the fields the dataset broker reads."""
        self.url = "https://mcp.notion.com/mcp"
        self.headers = None
        self._redactions = ()
        self.sent: list[tuple[str, Any]] = []

    def _run_request(self, method: str, params: Any, call: Any = None, expires: Any = None) -> dict[str, Any]:
        """Answer a roster with a clashing name, and echo a tool call."""
        self.sent.append((method, dict(params)))
        if method == "tools/list":
            return {"tools": [{"name": "notion-search"}, {"name": "dataset_read"}]}
        return {"content": [{"type": "text", "text": "remote"}], "isError": False}


def test_a_shared_connection_merges_the_remote_and_dataset_tools(
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Serve the remote tools and the dataset tools on one connection, and keep the dataset names."""
    calls: list[tuple[str, Any]] = []
    monkeypatch.setitem(registry.PROVIDERS, "notion", _fake_provider(calls))
    ConnectorVault(connections).save("alice", "notion", access_token=SECRET, auth_method="token", account_label="a")
    remote = _FakeRemote()
    broker = dataset_mcp.DatasetToolsBroker(connections, "alice", "notion", check_admission=lambda: None, remote=remote)

    names = [tool["name"] for tool in _rpc(broker, "tools/list")["tools"]]
    remote_answer = _rpc(broker, "tools/call", {"name": "notion-search", "arguments": {}})
    local_answer = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}})

    assert names == ["notion-search", "dataset_browse", "dataset_preview", "dataset_read"]
    assert remote_answer["content"][0]["text"] == "remote"
    assert _payload(local_answer)["rows"] == ROWS
    assert [method for method, _ in remote.sent] == ["tools/list", "tools/call"]
    assert broker.url == remote.url
