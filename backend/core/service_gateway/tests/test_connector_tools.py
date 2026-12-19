"""Tests for the save half of the chat's dataset import (SKY-1242)."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.api.errors import DomainError
from core.billing.mcp_oauth_client import STATUS_NEEDS_AUTH
from core.config import settings
from core.connectors import dataset_mcp
from core.connectors.dataset_mcp import PROVIDERS, READ_MAX_CHARS, READ_MAX_ROWS, UNTRUSTED_NOTE, link_connection
from core.service_gateway.agents import connector_tools as tools_module
from core.service_gateway.agents.connector_tools import (
    DATASET_IMPORT_TOOLS,
    NAME_MAX_CHARS,
    SAVE_TOOL,
    import_item,
    linked_providers,
    save_import,
    save_rows,
)
from core.storage import JobStore
from core.storage.models import Base, McpServerConnectionModel, UserConnectorModel

# The chat opens the Data tab only for the import tools that this frontend map names (SKY-1151).
_FRONTEND_REGISTRY = Path(__file__).resolve().parents[4] / "frontend/src/features/artifacts/tabs/registry.ts"
_FRONTEND_PROVIDERS = re.compile(r"CONNECTOR_IMPORT_PROVIDERS\b[^=]*=\s*\{(?P<body>[^}]*)\}")
_QUOTA_STORE = cast(JobStore, SimpleNamespace())


def _engine() -> Engine:
    """Build an in-memory app database.

    Returns:
        The engine.
    """
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Record the gated saves and return a saved dataset.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The recorded keyword arguments of each save.
    """
    calls: list[dict] = []

    def fake_save(job_store: Any, library: Any, **kwargs: Any) -> tuple[Any, bool]:
        """Record one gated save.

        Args:
            job_store: The quota store.
            library: The library store.
            **kwargs: The save fields.

        Returns:
            The saved record and the dedupe flag.
        """
        calls.append({"job_store": job_store, **kwargs})
        return SimpleNamespace(id="ds1", name=kwargs["name"], row_count=len(kwargs["rows"])), False

    monkeypatch.setattr(tools_module, "save_rows_gated", fake_save)
    return calls


def test_save_import_saves_through_the_gated_save_and_queues_the_data_tab(saved: list[dict]) -> None:
    """The rows go through ``save_rows_gated``, and the result asks for the Data tab as a preview."""
    rows = [{"q": 1}, {"q": 2}]
    result = save_import(_engine(), "bob", "notion", "Notion · Tasks", rows, {"q": {}}, quota_store=_QUOTA_STORE)

    assert saved == [
        {
            "job_store": _QUOTA_STORE,
            "owner": "bob",
            "name": "Notion · Tasks",
            "source": "notion",
            "rows": rows,
            "column_schema": {"q": {}},
        }
    ]
    assert result == {
        "status": "queued",
        "tab": {"kind": "data", "ref": "ds1", "preview": True},
        "dataset_id": "ds1",
        "name": "Notion · Tasks",
        "provider": "Notion",
        "row_count": 2,
        "deduplicated": False,
        "untrusted": UNTRUSTED_NOTE,
    }


def test_save_import_cuts_the_name_to_the_library_bound(saved: list[dict]) -> None:
    """A long ref gives a long default name; the library keeps at most 255 characters."""
    save_import(_engine(), "bob", "notion", "n" * 400, [{"q": 1}], {}, quota_store=_QUOTA_STORE)

    assert len(saved[0]["name"]) == NAME_MAX_CHARS


def test_a_gate_refusal_returns_a_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The size and quota gates answer as a typed error, and nothing is saved."""

    def over_quota(*args: Any, **kwargs: Any) -> None:
        """Refuse as the storage quota does.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            DomainError: Always.
        """
        raise DomainError("user.storage.quota_exceeded", status=409, used_mb=1, quota_mb=1, incoming_mb=1)

    monkeypatch.setattr(tools_module, "save_rows_gated", over_quota)

    result = save_import(_engine(), "bob", "huggingface", "x", [{"q": 1}], {}, quota_store=_QUOTA_STORE)

    assert (result["status"], result["code"], result["reconnect"]) == ("error", "user.storage.quota_exceeded", False)
    assert result["provider"] == "Hugging Face"
    assert result["message"]


def test_default_quota_store_reads_the_chat_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no quota store, the save checks the quota on the chat's engine, with no second job store."""
    engine = _engine()
    reader = tools_module._quota_reader(engine)

    first = save_import(engine, "bob", "huggingface", "a", [{"q": "train"}], {})
    monkeypatch.setattr(settings, "user_storage_quota_bytes", 1)
    over = save_import(engine, "bob", "huggingface", "b", [{"q": "test"}], {})

    assert first["status"] == "queued"
    assert first["tab"] == {"kind": "data", "ref": first["dataset_id"], "preview": True}
    assert (over["status"], over["code"]) == ("error", "user.storage.quota_exceeded")
    assert tools_module._quota_reader(engine) is reader
    assert isinstance(reader, tools_module._QuotaReader)
    assert reader.step_log_shards.main is engine


def test_frontend_opens_the_data_tab_for_every_backend_import_tool() -> None:
    """The frontend's import provider map names exactly the providers that can get an import tool, plus the save tool."""
    source = _FRONTEND_REGISTRY.read_text(encoding="utf-8")
    match = _FRONTEND_PROVIDERS.search(source)
    assert match, f"CONNECTOR_IMPORT_PROVIDERS not found in {_FRONTEND_REGISTRY}"
    frontend = set(re.findall(r"^\s*\"?(\w+)\"?\s*:", match["body"], flags=re.MULTILINE))
    assert frontend, f"CONNECTOR_IMPORT_PROVIDERS in {_FRONTEND_REGISTRY} names no provider"
    assert {f"{provider}_import" for provider in frontend} == DATASET_IMPORT_TOOLS - {SAVE_TOOL}
    assert frontend == set(PROVIDERS)
    assert f'"{SAVE_TOOL}"' in source


def test_linked_providers_lists_only_the_user_dataset_providers() -> None:
    """The local credential table decides which providers this process serves, per user."""
    engine = _engine()
    with Session(engine) as session:
        for username, provider in [("bob", "langfuse"), ("bob", "kaggle"), ("bob", "github"), ("ann", "notion")]:
            session.add(
                UserConnectorModel(username=username, provider=provider, auth_method="key", secret_ciphertext=b"x")
            )
        session.commit()

    # Kaggle and GitHub data now come from their MCP presets (SKY-1293), so an old credential serves no dataset tools.
    assert linked_providers(engine, "bob") == frozenset({"langfuse"})


def test_save_rows_saves_mcp_rows_through_the_gated_save(saved: list[dict]) -> None:
    """Rows from an MCP tool result go through the same gated save, with nested values kept as JSON text."""
    rows = [{"q": "a", "meta": {"k": 1}}, {"q": "b", "meta": [1, 2]}]

    result = save_rows(_engine(), "bob", "", rows)

    assert [(call["source"], call["name"], call["rows"]) for call in saved] == [
        ("mcp", "MCP result", [{"q": "a", "meta": '{"k": 1}'}, {"q": "b", "meta": "[1, 2]"}])
    ]
    assert (result["status"], result["provider"], result["row_count"]) == ("queued", "MCP", 2)


@pytest.mark.parametrize("rows", [[], "rows", [{"q": 1}, "row"], None])
def test_save_rows_refuses_rows_of_a_bad_shape(saved: list[dict], rows: Any) -> None:
    """Refuse anything but a non-empty list of objects, and save nothing."""
    result = save_rows(_engine(), "bob", "x", rows)

    assert (result["status"], result["code"]) == ("error", "connectors.invalid_rows")
    assert saved == []


def test_save_rows_refuses_more_rows_than_the_import_cap(saved: list[dict], monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the import row cap for rows the chat sends."""
    monkeypatch.setattr(settings, "connector_import_max_rows", 2)

    result = save_rows(_engine(), "bob", "x", [{"q": 1}, {"q": 2}, {"q": 3}])

    assert (result["status"], result["code"]) == ("error", "connectors.too_many_rows")
    assert saved == []


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake the Hugging Face reader and record each save.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The reader script and the recorded saves and reads.
    """
    record: dict[str, Any] = {"reads": [], "saves": [], "answer": ([{"q": 1}], {"q": {}})}

    def import_split(token: str, repo_id: str, config: str, split: str) -> tuple[list, dict]:
        """Answer one read from the script.

        Args:
            token: The token.
            repo_id: The dataset.
            config: The config.
            split: The split.

        Returns:
            The rows and the column schema.

        Raises:
            Exception: When the script holds one.
        """
        record["reads"].append((token, repo_id, config, split))
        if isinstance(record["answer"], Exception):
            raise record["answer"]
        return record["answer"]

    def save(engine: Any, username: str, provider: str, name: str, rows: list, column_schema: dict) -> dict:
        """Record one save.

        Args:
            engine: The chat's database.
            username: The account.
            provider: The provider slug.
            name: The dataset name.
            rows: The rows.
            column_schema: The column schema.

        Returns:
            A queued result.
        """
        record["saves"].append((provider, name, rows))
        return {"status": "queued"}

    monkeypatch.setattr(dataset_mcp.hf, "import_split", import_split)
    monkeypatch.setattr(dataset_mcp, "_hf_token", lambda vault, username: "hf-token")
    monkeypatch.setattr(tools_module, "save_import", save)
    return record


def test_import_item_reads_once_and_keeps_a_row_too_wide_for_one_read_page(reader: dict[str, Any]) -> None:
    """One unpaged read saves every row, a row over the read page bound included, under the reader's name."""
    wide = {"q": "x" * (READ_MAX_CHARS + 1)}
    reader["answer"] = ([wide, *({"q": index} for index in range(READ_MAX_ROWS + 5))], {"q": {}})

    result = import_item(_engine(), "bob", "huggingface", "owner/set/default/train", "")

    assert result == {"status": "queued"}
    assert reader["reads"] == [("hf-token", "owner/set", "default", "train")]
    provider, name, rows = reader["saves"][0]
    assert (provider, name, len(rows), rows[0]) == ("huggingface", "owner/set · train", READ_MAX_ROWS + 6, wide)


def test_import_item_gives_a_reconnect_error_for_a_dead_credential(reader: dict[str, Any]) -> None:
    """A reconnect code tells the model to send the user to the connectors settings, saves nothing and marks the connection."""
    reader["answer"] = DomainError("connectors.expired", status=401, provider="Hugging Face")
    engine = _engine()
    link_connection(engine, "bob", "huggingface")

    result = import_item(engine, "bob", "huggingface", "owner/set/default/train", "x")

    assert (result["status"], result["code"], result["reconnect"]) == ("error", "connectors.expired", True)
    assert "Settings, Connectors" in result["message"]
    assert reader["saves"] == []
    with Session(engine) as session:
        assert [row.status for row in session.query(McpServerConnectionModel)] == [STATUS_NEEDS_AUTH]


def test_import_item_hides_a_provider_fault(reader: dict[str, Any]) -> None:
    """An unexpected provider error gives the generic error, never its text, which can quote a credential."""
    reader["answer"] = ValueError("secret-token in the text")

    result = import_item(_engine(), "bob", "huggingface", "owner/set/default/train", "x")

    assert (result["code"], result["reconnect"]) == ("connectors.unreachable", False)
    assert "secret-token" not in result["message"]
    assert reader["saves"] == []
