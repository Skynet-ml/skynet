"""Tests for the save half of the chat's dataset import (SKY-1242)."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from core.api.errors import DomainError
from core.config import settings
from core.connectors.dataset_mcp import PROVIDERS, UNTRUSTED_NOTE
from core.service_gateway.agents import connector_tools as tools_module
from core.service_gateway.agents.connector_tools import DATASET_IMPORT_TOOLS, NAME_MAX_CHARS, save_import
from core.storage import JobStore
from core.storage.models import Base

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
    """The frontend's import provider map names exactly the providers that can get an import tool."""
    source = _FRONTEND_REGISTRY.read_text(encoding="utf-8")
    match = _FRONTEND_PROVIDERS.search(source)
    assert match, f"CONNECTOR_IMPORT_PROVIDERS not found in {_FRONTEND_REGISTRY}"
    frontend = set(re.findall(r"^\s*\"?(\w+)\"?\s*:", match["body"], flags=re.MULTILINE))
    assert frontend, f"CONNECTOR_IMPORT_PROVIDERS in {_FRONTEND_REGISTRY} names no provider"
    assert {f"{provider}_import" for provider in frontend} == DATASET_IMPORT_TOOLS
    assert frontend == set(PROVIDERS)
