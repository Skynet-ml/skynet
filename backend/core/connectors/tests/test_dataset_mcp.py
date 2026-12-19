"""Test the in-process MCP server of a dataset connector (SKY-1240)."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.billing.mcp_broker import McpEndpointAuthError, McpToolsBroker
from core.billing.mcp_oauth_client import KIND_DATASET, REGISTRATION_NONE
from core.billing.mcp_server_presets import DATASET_AUTO_APPROVALS
from core.billing.tests.test_mcp_oauth_client import connections  # noqa: F401
from core.connectors import dataset_mcp, registry
from core.connectors.base import Entry
from core.connectors.vault import ConnectorSecret, ConnectorVault
from core.storage.models import McpServerConnectionModel, UserConnectorModel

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


@pytest.fixture(autouse=True)
def _fake_kaggle_is_a_dataset_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the fake ``kaggle`` slug as a dataset provider; the real Kaggle is an MCP preset now (SKY-1293).

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(dataset_mcp, "PROVIDERS", dataset_mcp.PROVIDERS | {"kaggle"})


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
    assert dataset_mcp.dataset_provider("dataset", "github") is None
    assert dataset_mcp.dataset_provider("dataset", "gitlab") is None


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


def test_failure_message_adds_the_reconnect_step_only_for_a_dead_credential() -> None:
    """A dead credential asks for a reconnect; any other failure keeps the plain message."""
    expired, expired_reconnect = dataset_mcp.failure_message("kaggle", DomainError("connectors.expired", status=401))
    bad_ref, bad_ref_reconnect = dataset_mcp.failure_message(
        "kaggle", DomainError("connectors.invalid_ref", status=422)
    )

    assert expired_reconnect is True
    assert expired.endswith("Settings, Connectors.")
    assert bad_ref_reconnect is False
    assert "reconnect" not in bad_ref


@pytest.mark.parametrize("ref", ["", None, 7, "x" * (dataset_mcp.REF_MAX_CHARS + 1)])
def test_load_item_refuses_a_bad_ref(connections: Any, ref: Any) -> None:  # noqa: F811
    """Refuse a bad ref before any provider read."""
    with pytest.raises(DomainError) as caught:
        dataset_mcp.load_item(ConnectorVault(connections), "alice", "kaggle", ref)

    assert caught.value.code == "connectors.invalid_ref"


def test_an_unlinked_provider_asks_for_a_reconnect(connections: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Tell the agent to ask the user to reconnect when no credential is stored."""
    monkeypatch.setitem(registry.PROVIDERS, "kaggle", _fake_provider([]))
    broker = dataset_mcp.DatasetToolsBroker(connections, "alice", "kaggle", check_admission=lambda: None)

    result = _rpc(broker, "tools/call", {"name": "dataset_browse", "arguments": {}})

    assert result["isError"] is True
    assert _payload(result)["reconnect"] is True
    assert dataset_mcp.is_linked(connections, "alice", "kaggle") is False


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("dataset_browse", {}),
        ("dataset_browse", {"path": "user/data"}),
        ("dataset_preview", {"ref": "user/data/default/train"}),
        ("dataset_read", {"ref": "user/data/default/train"}),
    ],
)
def test_an_unlinked_hugging_face_account_is_not_connected(
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    """Ask for a reconnect, and make no anonymous Hub call, when the Hugging Face link is gone."""
    calls: list[str] = []
    for name in ("search_datasets", "list_splits", "preview_rows", "import_split"):
        monkeypatch.setattr(dataset_mcp.hf, name, lambda *args, name=name: calls.append(name))

    result = dataset_mcp.call_tool(connections, "alice", "huggingface", tool, arguments)

    assert (_payload(result)["code"], _payload(result)["reconnect"]) == ("connectors.not_connected", True)
    assert "Hugging Face" in _payload(result)["message"]
    assert calls == []
    with pytest.raises(dataset_mcp.DatasetCredentialError):
        dataset_mcp.call_tool(connections, "alice", "huggingface", tool, arguments, reconnect_errors=True)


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
        self.address = "203.0.113.1"
        self.timeout_seconds = 5.0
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


def _spoil_ciphertext(engine: Any, username: str, provider: str) -> None:
    """Replace a stored credential with bytes that no longer decrypt.

    Args:
        engine: The test database engine.
        username: The owner.
        provider: The provider slug.
    """
    with Session(engine) as session:
        session.query(UserConnectorModel).filter_by(username=username, provider=provider).update(
            {"secret_ciphertext": b"not-a-fernet-token"}
        )
        session.commit()


def test_a_provider_fault_is_a_generic_error_without_the_secret(
    linked: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Hide the text of an unexpected provider error from the model and from the log."""
    engine, _ = linked

    def explode(secret: ConnectorSecret, ref: str) -> Any:
        """Fail with the credential in the error text."""
        raise RuntimeError(f"upstream rejected {secret.access_token}")

    monkeypatch.setattr(registry.PROVIDERS["kaggle"], "import_ref", explode)
    broker = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: None)

    with caplog.at_level(logging.DEBUG):
        result = _rpc(broker, "tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}})

    assert result["isError"] is True
    assert (_payload(result)["code"], _payload(result)["reconnect"]) == ("connectors.unreachable", False)
    assert "HTTP" not in _payload(result)["message"]
    assert SECRET not in json.dumps(result)
    assert SECRET not in caplog.text
    assert "RuntimeError" in caplog.text


def test_a_bad_ref_does_not_ask_for_a_reconnect(linked: Any) -> None:
    """Keep ``reconnect`` false for an error that is not about the credential."""
    engine, _ = linked

    result = dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "missing"})

    assert _payload(result)["reconnect"] is False
    assert "reconnect" not in _payload(result)["message"].lower()


def test_a_dead_credential_raises_only_when_the_caller_asks(linked: Any) -> None:
    """Raise the reconnect error for the proxy, and return a reconnect result for a run."""
    engine, _ = linked
    _spoil_ciphertext(engine, "alice", "kaggle")

    result = dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "a"})
    with pytest.raises(dataset_mcp.DatasetCredentialError, match="Kaggle") as raised:
        dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "a"}, reconnect_errors=True)

    assert (_payload(result)["code"], _payload(result)["reconnect"]) == ("connectors.reconnect_required", True)
    assert raised.value.__cause__ is None
    assert isinstance(raised.value, McpEndpointAuthError)
    assert raised.value.insufficient_scope is False


def test_a_dead_credential_marks_the_dataset_row_until_a_new_link(linked: Any) -> None:
    """Mark only the dataset row ``needs_auth``, only when the call raises, until a new link."""
    engine, _ = linked
    dataset_mcp.link_connection(engine, "alice", "kaggle")
    _remote_row(engine, "kaggle-mcp", "kaggle", {})
    _spoil_ciphertext(engine, "alice", "kaggle")

    dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "a"})
    quiet = _connection_rows(engine, "alice")
    with pytest.raises(dataset_mcp.DatasetCredentialError):
        dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "a"}, reconnect_errors=True)
    marked = _connection_rows(engine, "alice")
    dataset_mcp.link_connection(engine, "alice", "kaggle")
    relinked = _connection_rows(engine, "alice")["kaggle"]

    assert (quiet["kaggle"].status, quiet["kaggle"].last_error) == ("connected", None)
    assert (marked["kaggle"].status, marked["kaggle"].last_error) == ("needs_auth", "mcp_connection.reauth_required")
    assert (relinked.status, relinked.last_error) == ("connected", None)
    assert marked["kaggle-mcp"].status == "connected"


def test_an_undecryptable_credential_still_counts_as_linked(linked: Any) -> None:
    """Tell that a provider is linked without a decrypt, so its tools can ask for a reconnect."""
    engine, _ = linked
    _spoil_ciphertext(engine, "alice", "kaggle")

    assert dataset_mcp.is_linked(engine, "alice", "kaggle") is True


def test_a_page_stops_before_the_character_cap(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop a page of wide rows at the cap, and replace a row wider than the cap with a placeholder."""
    engine, _ = linked
    wide = "x" * (dataset_mcp.READ_MAX_CHARS // 3)
    rows = [{"id": index, "text": wide} for index in range(5)]
    huge = [{"id": 0, "text": "y" * (dataset_mcp.READ_MAX_CHARS + 1)}, {"id": 1, "text": "small"}]

    def import_ref(secret: ConnectorSecret, ref: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        """Return the wide rows or the huge row."""
        return (huge if ref == "huge" else rows), {}, "a"

    monkeypatch.setattr(registry.PROVIDERS["kaggle"], "import_ref", import_ref)

    page = _payload(dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "wide"}))
    single = _payload(dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "huge"}))

    assert (page["row_count"], page["next_offset"]) == (2, 2)
    assert single["rows"] == [
        {dataset_mcp.TOO_LARGE_KEY: True, "chars": len(json.dumps(huge[0]))},
        {"id": 1, "text": "small"},
    ]
    assert "y" * 1000 not in json.dumps(single)


def test_browse_pages_a_long_level(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Page a level of more than one page with offset and next_offset, so no entry is lost."""
    engine, _ = linked
    entries = [Entry(ref=f"f{index}.csv", name=f"f{index}.csv", kind="file") for index in range(250)]
    monkeypatch.setattr(registry.PROVIDERS["kaggle"], "browse", lambda _secret, _location, _search: entries)

    def browse(arguments: dict[str, Any]) -> dict[str, Any]:
        """Run the browse tool.

        Args:
            arguments: The tool arguments.

        Returns:
            The payload.
        """
        return _payload(dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_browse", arguments))

    first = browse({})
    last = browse({"offset": 200})
    small = browse({"offset": 10, "limit": 5})

    assert (first["row_count"], first["truncated"], first["next_offset"]) == (100, True, 100)
    assert [row["ref"] for row in last["rows"]] == [f"f{index}.csv" for index in range(200, 250)]
    assert "next_offset" not in last
    assert "truncated" not in last
    assert ([row["ref"] for row in small["rows"]], small["next_offset"]) == ([f"f{i}.csv" for i in range(10, 15)], 15)


def test_every_read_page_carries_the_same_row_hash(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each page a hash of all the rows, so a reader sees a change between pages."""
    engine, _ = linked

    def read(offset: int) -> dict[str, Any]:
        """Read one page of two rows.

        Args:
            offset: The first row.

        Returns:
            The payload.
        """
        arguments = {"ref": "a", "offset": offset, "limit": 2}
        return _payload(dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", arguments))

    first, second = read(0), read(2)
    monkeypatch.setattr(
        registry.PROVIDERS["kaggle"], "import_ref", lambda _secret, _ref: (list(reversed(ROWS)), {"id": "int"}, "a")
    )
    moved = read(2)

    assert isinstance(first["rows_digest"], str)
    assert first["rows_digest"] == second["rows_digest"]
    assert moved["rows_digest"] != first["rows_digest"]


def test_the_broker_sets_every_base_attribute(linked: Any) -> None:
    """Set each attribute that the base broker's ``__init__`` sets, with no remote and with one."""
    engine, _ = linked
    base = McpToolsBroker("http://127.0.0.1/mcp", check_admission=lambda: None, allow_private=True)
    local = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: None)
    shared = dataset_mcp.DatasetToolsBroker(
        engine, "alice", "kaggle", check_admission=lambda: None, remote=_FakeRemote()
    )

    assert set(vars(base)) <= set(vars(local))
    assert set(vars(base)) <= set(vars(shared))


def test_a_passed_deadline_stops_a_dataset_tool_before_it_starts(linked: Any) -> None:
    """Refuse a dataset tool after the deadline, and leave the admission check to ``dispatch``."""
    engine, calls = linked
    checks: list[int] = []
    broker = dataset_mcp.DatasetToolsBroker(engine, "alice", "kaggle", check_admission=lambda: checks.append(1))
    params = {"name": "dataset_read", "arguments": {"ref": "a"}}

    with pytest.raises(ValueError, match="could not complete"):
        broker._run_request("tools/call", params, expires=time.monotonic() - 1)
    broker._run_request("tools/call", params, expires=time.monotonic() + 60)

    assert checks == []
    assert calls == [("import", "a")]


def _connection_rows(engine: Any, username: str) -> dict[str, Any]:
    """Read a user's connections by name.

    Args:
        engine: The test database engine.
        username: The owner.

    Returns:
        The rows by name.
    """
    with Session(engine) as session:
        rows = session.query(McpServerConnectionModel).filter_by(username=username).all()
        session.expunge_all()
    return {row.name: row for row in rows}


def _remote_row(
    engine: Any, name: str, preset: str | None, approvals: dict[str, str], *, finished: bool = True
) -> None:
    """Store a remote connection for alice.

    Args:
        engine: The test database engine.
        name: The connection name.
        preset: The preset slug, or ``None``.
        approvals: The tool approvals.
        finished: Whether its sign-in finished; an unfinished one has no credentials.
    """
    with Session(engine) as session:
        session.add(
            McpServerConnectionModel(
                username="alice",
                name=name,
                title=name,
                preset=preset,
                server_url="https://x.example/mcp",
                status="connected" if finished else "pending",
                tool_approvals=approvals,
                credentials_encrypted="sealed" if finished else None,
                pending_state_hash=None if finished else "state-hash",
            )
        )
        session.commit()


def test_link_connection_adds_one_dataset_row(connections: Any) -> None:  # noqa: F811
    """Add an enabled dataset row with ``auto`` approvals once, and skip an unknown provider."""
    dataset_mcp.link_connection(connections, "alice", "kaggle")
    dataset_mcp.link_connection(connections, "alice", "kaggle")
    dataset_mcp.link_connection(connections, "alice", "unknown")

    rows = _connection_rows(connections, "alice")
    assert set(rows) == {"kaggle"}
    row = rows["kaggle"]
    assert (row.kind, row.preset, row.server_url, row.status, row.enabled) == (
        KIND_DATASET,
        "kaggle",
        "",
        "connected",
        True,
    )
    assert row.client_registration == REGISTRATION_NONE
    assert row.tool_approvals == DATASET_AUTO_APPROVALS


def test_link_connection_keeps_a_remote_row_and_the_users_modes(
    connections: Any,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Merge the approvals into a remote Notion row, and add no row next to a name clash."""
    _remote_row(connections, "work-notion", "notion", {"dataset_read": "prompt", "search": "auto"})
    _remote_row(connections, "kaggle", None, {})

    with caplog.at_level(logging.WARNING):
        dataset_mcp.link_connection(connections, "alice", "notion")
        dataset_mcp.link_connection(connections, "alice", "kaggle")

    rows = _connection_rows(connections, "alice")
    assert set(rows) == {"work-notion", "kaggle"}
    assert rows["work-notion"].tool_approvals == {
        **DATASET_AUTO_APPROVALS,
        "dataset_read": "prompt",
        "search": "auto",
    }
    assert rows["kaggle"].kind == "remote"
    assert rows["kaggle"].tool_approvals == {}
    assert "serves another server" in caplog.text


def test_unlink_connection_deletes_only_the_dataset_row(connections: Any) -> None:  # noqa: F811
    """Delete the dataset row of a provider, keep a remote row, and accept a second unlink."""
    dataset_mcp.link_connection(connections, "alice", "kaggle")
    _remote_row(connections, "notion", "notion", {})

    dataset_mcp.unlink_connection(connections, "alice", "kaggle")
    dataset_mcp.unlink_connection(connections, "alice", "kaggle")
    dataset_mcp.unlink_connection(connections, "alice", "notion")

    assert set(_connection_rows(connections, "alice")) == {"notion"}


def test_link_connection_does_not_count_an_unfinished_preset_sign_in(connections: Any) -> None:  # noqa: F811
    """Add the dataset row when the only Notion row under another name is a sign-in that never finished."""
    _remote_row(connections, "work-notion", "notion", {}, finished=False)

    dataset_mcp.link_connection(connections, "alice", "notion")

    rows = _connection_rows(connections, "alice")
    assert set(rows) == {"work-notion", "notion"}
    assert (rows["work-notion"].kind, rows["work-notion"].tool_approvals) == ("remote", {})
    assert (rows["notion"].kind, rows["notion"].tool_approvals) == (KIND_DATASET, DATASET_AUTO_APPROVALS)


def test_link_connection_turns_an_unfinished_sign_in_on_the_provider_name_into_its_dataset_row(
    connections: Any,  # noqa: F811
) -> None:
    """Make the provider's dataset row from its unfinished preset sign-in, and keep the pending state."""
    _remote_row(connections, "notion", "notion", {}, finished=False)

    dataset_mcp.link_connection(connections, "alice", "notion")

    row = _connection_rows(connections, "alice")["notion"]
    assert (row.kind, row.server_url, row.status, row.client_registration, row.tool_approvals) == (
        KIND_DATASET,
        "",
        "connected",
        REGISTRATION_NONE,
        DATASET_AUTO_APPROVALS,
    )
    assert row.pending_state_hash == "state-hash"


def test_a_whole_read_answers_every_row_with_one_provider_read(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A read with ``all`` reads the provider once and answers every row, even past one page."""
    engine, calls = linked
    monkeypatch.setattr(dataset_mcp, "READ_MAX_ROWS", 2)

    result = dataset_mcp.call_tool(
        engine, "alice", "kaggle", "dataset_read", {"ref": "a", "all": True}, whole_reads=True
    )

    payload = _payload(result)
    assert (payload["rows"], payload["num_rows_total"], payload["name"]) == (ROWS, len(ROWS), "a")
    assert "next_offset" not in payload
    assert payload["rows_digest"] == hashlib.sha256(json.dumps(ROWS, ensure_ascii=False).encode()).hexdigest()
    assert calls == [("import", "a")]
    assert dataset_mcp._whole_reads == {}


def test_a_second_whole_read_of_a_user_gets_a_page(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold one whole read for each user at a time; a second one answers a page, and a failed one frees its place."""
    engine, _ = linked

    def read() -> dict[str, Any]:
        """Ask for a whole read of the item.

        Returns:
            The payload.
        """
        return _payload(
            dataset_mcp.call_tool(
                engine, "alice", "kaggle", "dataset_read", {"ref": "a", "limit": 2, "all": True}, whole_reads=True
            )
        )

    assert dataset_mcp._take_whole_read("alice")
    try:
        busy = read()
    finally:
        dataset_mcp._end_whole_read("alice")
    cap = dataset_mcp.settings.dataset_max_file_bytes
    monkeypatch.setattr(dataset_mcp.settings, "dataset_max_file_bytes", 10)
    refused = read()
    monkeypatch.setattr(dataset_mcp.settings, "dataset_max_file_bytes", cap)
    whole = read()

    assert (busy["rows"], busy["next_offset"]) == (ROWS[:2], 2)
    assert refused["code"] == "connectors.import_too_large"
    assert (whole["rows"], "next_offset" in whole) == (ROWS, False)
    assert dataset_mcp._whole_reads == {}


def test_all_is_ignored_without_whole_reads(linked: Any) -> None:
    """A model or web caller that sends ``all`` still gets one page."""
    engine, _ = linked

    result = dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_read", {"ref": "a", "limit": 2, "all": True})

    assert (_payload(result)["rows"], _payload(result)["next_offset"]) == (ROWS[:2], 2)


def test_a_whole_read_over_the_file_cap_is_refused(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a whole read larger than the library's file cap, and send no row."""
    engine, _ = linked
    monkeypatch.setattr(dataset_mcp.settings, "dataset_max_file_bytes", 10)

    result = dataset_mcp.call_tool(
        engine, "alice", "kaggle", "dataset_read", {"ref": "a", "all": True}, whole_reads=True
    )

    assert result["isError"] is True
    assert _payload(result)["code"] == "connectors.import_too_large"
    assert "row 0" not in json.dumps(result)


def test_browse_keeps_the_location_link(linked: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider with a web link to the level gives it in the browse answer."""
    engine, _ = linked
    module = registry.PROVIDERS["kaggle"]
    monkeypatch.setattr(module, "web_url", lambda _secret, location: f"https://kaggle.test/{location}", raising=False)

    result = dataset_mcp.call_tool(engine, "alice", "kaggle", "dataset_browse", {"path": "owner/"})

    assert _payload(result)["location_url"] == "https://kaggle.test/owner/"


def test_a_hub_search_and_split_list_keep_the_hub_details(connections: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """A Hub search keeps the asked limit and the dataset details; a split row keeps its counts."""
    ConnectorVault(connections).save(
        "alice", "huggingface", access_token="hf-t", auth_method="token", account_label="a"
    )
    sizes: list[int] = []
    available = [dataset_mcp.HF_SEARCH_MAX]

    def search(_token: str, _query: str, limit: int) -> list[dict[str, Any]]:
        """Answer a Hub search.

        Args:
            _token: The Hub token.
            _query: The search text.
            limit: The most results.

        Returns:
            The datasets.
        """
        sizes.append(limit)
        count = min(limit, available[0])
        return [{"id": f"o/s{index}", "downloads": index, "likes": 1, "author": "o"} for index in range(count)]

    monkeypatch.setattr(dataset_mcp.hf, "search_datasets", search)
    split = {"config": "default", "split": "train", "num_rows": 7, "num_bytes": 90}
    monkeypatch.setattr(dataset_mcp.hf, "list_splits", lambda _token, _path: [split])

    found = _payload(
        dataset_mcp.call_tool(connections, "alice", "huggingface", "dataset_browse", {"query": "s", "limit": 100})
    )
    default = _payload(dataset_mcp.call_tool(connections, "alice", "huggingface", "dataset_browse", {"query": "s"}))
    splits = _payload(dataset_mcp.call_tool(connections, "alice", "huggingface", "dataset_browse", {"path": "o/s"}))
    available[0] = 99
    short = _payload(
        dataset_mcp.call_tool(connections, "alice", "huggingface", "dataset_browse", {"query": "s", "limit": 100})
    )

    assert (found["row_count"], default["row_count"], short["row_count"]) == (100, dataset_mcp.HF_SEARCH_LIMIT, 99)
    assert sizes == [100, dataset_mcp.HF_SEARCH_LIMIT + 1, 100]
    # The Hub caps a search at 100, so a full answer may hide more datasets.
    assert (found.get("truncated"), default.get("truncated"), short.get("truncated")) == (True, True, None)
    assert found["rows"][3] == {
        "ref": "o/s3",
        "name": "o/s3",
        "kind": "folder",
        "size": None,
        "modified": None,
        "author": "o",
        "downloads": 3,
        "likes": 1,
    }
    assert splits["rows"][0]["ref"] == "o/s/default/train"
    assert (splits["rows"][0]["num_rows"], splits["rows"][0]["num_bytes"]) == (7, 90)


def test_load_item_refuses_a_malformed_hub_ref_before_the_token_lookup(
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bad Hugging Face ref fails without a vault read or a token refresh.

    Args:
        connections: The connections fixture, for a real vault.
        monkeypatch: Pytest's patching fixture.
    """

    def _no_lookup(*_args: object) -> None:
        pytest.fail("the token was looked up")

    monkeypatch.setattr(dataset_mcp, "_hf_token", _no_lookup)
    with pytest.raises(DomainError) as raised:
        dataset_mcp.load_item(ConnectorVault(connections), "alice", "huggingface", "a/b")
    assert raised.value.code == "connectors.invalid_ref"
