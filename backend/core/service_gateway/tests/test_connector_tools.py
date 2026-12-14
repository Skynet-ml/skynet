"""Tests for the chat agent's connector browse and import tools (SKY-1151)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.api.errors import DomainError
from core.config import settings
from core.connectors import registry
from core.connectors.base import Entry
from core.connectors.vault import ConnectorSecret
from core.service_gateway.agents import connector_tools as tools_module
from core.service_gateway.agents.connector_tools import (
    BROWSE_MAX_ROWS,
    HF_SEARCH_LIMIT,
    SEARCH_MAX_CHARS,
    UNTRUSTED_NOTE,
    connector_tools,
)
from core.service_gateway.agents.generalist import _needs_approval
from core.storage import JobStore
from core.storage.models import Base, UserConnectorModel

# The chat opens the Data tab only for the import tools that this frontend map names (SKY-1151).
_FRONTEND_REGISTRY = Path(__file__).resolve().parents[4] / "frontend/src/features/artifacts/tabs/registry.ts"
_FRONTEND_PROVIDERS = re.compile(r"CONNECTOR_IMPORT_PROVIDERS\b[^=]*=\s*\{(?P<body>[^}]*)\}")
_QUOTA_STORE = cast(JobStore, SimpleNamespace())
_SECRET = ConnectorSecret(access_token="tok", refresh_token=None, expires_at=None, auth_method="token")


def _engine(*providers: str) -> Engine:
    """Build an in-memory database where ``bob`` linked the given connectors.

    Args:
        *providers: The linked provider slugs.

    Returns:
        The engine.
    """
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for provider in providers:
            session.add(
                UserConnectorModel(username="bob", provider=provider, auth_method="token", secret_ciphertext=b"x")
            )
        session.add(
            UserConnectorModel(username="eve", provider="google_drive", auth_method="token", secret_ciphertext=b"x")
        )
        session.commit()
    return engine


def _by_name(engine: Engine, quota_store: JobStore | None = _QUOTA_STORE) -> dict[str, Callable[..., dict[str, Any]]]:
    """Build bob's connector tools, keyed by name, as blocking calls.

    Args:
        engine: The database.
        quota_store: The quota store; None uses the tools' default reader.

    Returns:
        For each tool name, a function that runs the async tool to its result.
    """
    tools = connector_tools(engine, "bob", quota_store=quota_store)

    def blocking(func: Callable[..., Any]) -> Callable[..., dict[str, Any]]:
        """Wrap one async tool function as a blocking call.

        Args:
            func: The async tool function.

        Returns:
            A function that runs the tool to its result.
        """
        return lambda **kwargs: asyncio.run(func(**kwargs))

    return {str(tool.name): blocking(tool.func) for tool in tools}


class _Drive:
    """A registry provider that records its browse and import calls."""

    PROVIDER = "google_drive"
    PRUNE_EMPTY_FOLDERS = False

    def __init__(self, error: Exception | None = None) -> None:
        """Keep the error that every call raises, if any.

        Args:
            error: The provider failure, or None.
        """
        self.error: Exception | None = error
        self.entries = [
            Entry(ref="f1", name="Folder", kind="folder"),
            Entry(ref="x.csv", name="x.csv", kind="file", size=3),
        ]
        self.calls: list[tuple] = []

    def browse(self, secret: ConnectorSecret, location: str, search: str) -> list[Entry]:
        """Record a browse and list one folder and one file.

        Args:
            secret: The credential.
            location: The folder ref.
            search: The name filter.

        Returns:
            The listing.
        """
        self.calls.append(("browse", secret, location, search))
        if self.error:
            raise self.error
        return self.entries

    def import_ref(self, secret: ConnectorSecret, ref: str) -> tuple[list[dict], dict, str]:
        """Record an import and return two rows.

        Args:
            secret: The credential.
            ref: The file ref.

        Returns:
            The rows, the schema and the default name.
        """
        self.calls.append(("import", secret, ref))
        if self.error:
            raise self.error
        return [{"a": 1}, {"a": 2}], {"column_order": ["a"]}, "x.csv"


@pytest.fixture
def drive(monkeypatch: pytest.MonkeyPatch) -> _Drive:
    """Put a fake Google Drive in the registry, with a stored credential.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The fake provider.
    """
    fake = _Drive()
    monkeypatch.setitem(registry.PROVIDERS, "google_drive", fake)
    monkeypatch.setattr(tools_module, "connector_secret", lambda vault, username, provider: _SECRET)
    return fake


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Record the gated saves and return a saved dataset.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The recorded save calls.
    """
    calls: list[dict] = []

    def save(job_store: Any, store: Any, **kwargs: Any) -> tuple[SimpleNamespace, bool]:
        """Record one save.

        Args:
            job_store: The quota store.
            store: The library store.
            **kwargs: The save fields.

        Returns:
            The saved record and the dedupe flag.
        """
        calls.append({"job_store": job_store, **kwargs})
        return SimpleNamespace(id="ds1", name=kwargs["name"], row_count=len(kwargs["rows"])), False

    monkeypatch.setattr(tools_module, "save_rows_gated", save)
    return calls


def test_only_linked_connectors_get_tools() -> None:
    """A user who linked Hugging Face and not Drive gets only the Hugging Face tools."""
    assert sorted(_by_name(_engine("huggingface"))) == ["huggingface_browse", "huggingface_import"]
    assert _by_name(_engine()) == {}


def test_unknown_linked_provider_gives_no_tool() -> None:
    """A stored row for a provider with no browse contract gives no tool."""
    assert _by_name(_engine("not_a_connector")) == {}


def test_browse_lists_through_the_shared_provider_browse(drive: _Drive) -> None:
    """Browse returns the shared browse rows, with the provider name and the row count."""
    result = _by_name(_engine("google_drive"))["google_drive_browse"](query="sales", path="root")

    assert drive.calls == [("browse", _SECRET, "root", "sales")]
    assert result == {
        "status": "ok",
        "provider": "Google Drive",
        "path": "root",
        "row_count": 2,
        "rows": [
            {"ref": "f1", "name": "Folder", "kind": "folder", "size": None, "modified": None},
            {"ref": "x.csv", "name": "x.csv", "kind": "file", "size": 3, "modified": None},
        ],
        "untrusted": UNTRUSTED_NOTE,
    }


def test_browse_uses_the_dialog_limits(drive: _Drive) -> None:
    """Browse cuts the query to the browse route's bound and passes a path at the bound."""
    _by_name(_engine("google_drive"))["google_drive_browse"](query="q" * 500, path="p" * 2048)

    assert drive.calls[0][2:] == ("p" * 2048, "q" * 200)


def test_browse_refuses_a_path_over_the_route_bound(drive: _Drive) -> None:
    """A path over 2048 characters gives invalid_ref, so a cut path never lists a broader folder."""
    result = _by_name(_engine("google_drive"))["google_drive_browse"](path="p" * 2049)

    assert (result["status"], result["code"]) == ("error", "connectors.invalid_ref")
    assert drive.calls == []


def test_import_saves_through_the_gated_save_and_queues_the_data_tab(drive: _Drive, saved: list[dict]) -> None:
    """Import reads the ref, saves through the gated save and queues the Data tab as a preview."""
    result = _by_name(_engine("google_drive"))["google_drive_import"](ref="x.csv")

    assert drive.calls == [("import", _SECRET, "x.csv")]
    assert saved == [
        {
            "job_store": _QUOTA_STORE,
            "owner": "bob",
            "name": "x.csv",
            "source": "google_drive",
            "rows": [{"a": 1}, {"a": 2}],
            "column_schema": {"column_order": ["a"]},
        }
    ]
    assert result == {
        "status": "queued",
        "tab": {"kind": "data", "ref": "ds1", "preview": True},
        "dataset_id": "ds1",
        "name": "x.csv",
        "provider": "Google Drive",
        "row_count": 2,
        "deduplicated": False,
        "untrusted": UNTRUSTED_NOTE,
    }


def test_expired_credential_returns_a_reconnect_error(monkeypatch: pytest.MonkeyPatch, drive: _Drive) -> None:
    """An expired link gives a typed error that tells the user to reconnect, not an exception."""

    def expired(vault: Any, username: str, provider: str) -> ConnectorSecret:
        """Fail as an expired OAuth grant.

        Args:
            vault: Ignored.
            username: Ignored.
            provider: Ignored.

        Raises:
            DomainError: Always.
        """
        raise DomainError("connectors.expired", status=409, provider="Google Drive")

    monkeypatch.setattr(tools_module, "connector_secret", expired)
    tools = _by_name(_engine("google_drive"))

    for result in (tools["google_drive_browse"](), tools["google_drive_import"](ref="x.csv")):
        assert result["status"] == "error"
        assert result["code"] == "connectors.expired"
        assert result["provider"] == "Google Drive"
        assert result["reconnect"] is True
        assert "reconnect Google Drive" in result["message"]
    assert drive.calls == []


def test_rate_limit_returns_a_typed_error(drive: _Drive) -> None:
    """A provider rate limit gives a typed error, not an exception."""
    drive.error = DomainError("connectors.rate_limited", status=429, provider="Google Drive")

    result = _by_name(_engine("google_drive"))["google_drive_browse"]()

    assert result["status"] == "error"
    assert result["code"] == "connectors.rate_limited"
    assert result["reconnect"] is False
    assert "rate limit" in result["message"]


def test_quota_error_on_import_returns_a_typed_error(monkeypatch: pytest.MonkeyPatch, drive: _Drive) -> None:
    """A save over the storage budget gives a typed error."""

    def over_quota(*args: Any, **kwargs: Any) -> None:
        """Fail as a save over the budget.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            DomainError: Always.
        """
        raise DomainError("user.storage.quota_exceeded", status=409, used_mb=1, quota_mb=1, incoming_mb=1)

    monkeypatch.setattr(tools_module, "save_rows_gated", over_quota)

    result = _by_name(_engine("google_drive"))["google_drive_import"](ref="x.csv")

    assert (result["status"], result["code"]) == ("error", "user.storage.quota_exceeded")


def test_huggingface_browse_searches_then_lists_splits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hugging Face browse searches datasets at the top level and lists a dataset's splits by path."""
    searched: list[tuple] = []
    monkeypatch.setattr(tools_module.hf, "current_token", lambda vault, username: "hf-tok")
    monkeypatch.setattr(
        tools_module.hf,
        "search_datasets",
        lambda token, search, limit: searched.append((token, search, limit)) or [{"id": "owner/set"}],
    )
    monkeypatch.setattr(
        tools_module.hf,
        "list_splits",
        lambda token, repo_id: [{"config": "default", "split": "train", "num_rows": 9, "num_bytes": 50}],
    )
    browse = _by_name(_engine("huggingface"))["huggingface_browse"]

    top = browse(query="squad")
    splits = browse(path="owner/set")

    assert searched == [("hf-tok", "squad", HF_SEARCH_LIMIT + 1)]
    assert top["rows"] == [{"ref": "owner/set", "name": "owner/set", "kind": "folder", "size": None, "modified": None}]
    assert (top["provider"], top["row_count"]) == ("Hugging Face", 1)
    assert splits["rows"] == [
        {"ref": "owner/set/default/train", "name": "default / train", "kind": "file", "size": 50, "modified": None}
    ]


def test_huggingface_import_reads_the_split_ref(monkeypatch: pytest.MonkeyPatch, saved: list[dict]) -> None:
    """Hugging Face import splits the ref into dataset, config and split, and names the dataset as the dialog does."""
    imported: list[tuple] = []
    monkeypatch.setattr(tools_module.hf, "current_token", lambda vault, username: "hf-tok")
    monkeypatch.setattr(
        tools_module.hf,
        "import_split",
        lambda token, repo_id, config, split: imported.append((token, repo_id, config, split)) or ([{"q": 1}], {}),
    )
    tools = _by_name(_engine("huggingface"))

    result = tools["huggingface_import"](ref="owner/set/default/train")
    bad = tools["huggingface_import"](ref="nosplit")

    assert imported == [("hf-tok", "owner/set", "default", "train")]
    assert saved[0]["name"] == "owner/set · train"
    assert saved[0]["source"] == "huggingface"
    assert result["tab"] == {"kind": "data", "ref": "ds1", "preview": True}
    assert (bad["status"], bad["code"]) == ("error", "connectors.invalid_ref")


@pytest.mark.parametrize(
    "ref", ["", "x" * 2049, "nosplit", "owner/set//train", f"{'o' * 256}/default/train", f"owner/set/{'s' * 256}"]
)
def test_import_refuses_a_ref_outside_the_route_bounds(monkeypatch: pytest.MonkeyPatch, ref: str) -> None:
    """An empty ref, a ref over 2048 characters, or a Hugging Face part outside 1..255 gives invalid_ref."""
    monkeypatch.setattr(tools_module.hf, "current_token", lambda vault, username: "hf-tok")
    monkeypatch.setattr(tools_module.hf, "import_split", lambda *args: pytest.fail("the bad ref reached the import"))

    result = _by_name(_engine("huggingface"))["huggingface_import"](ref=ref)

    assert (result["status"], result["code"], result["reconnect"]) == ("error", "connectors.invalid_ref", False)
    assert result["message"] == "That location isn't valid. Pick a file from the list."


def test_provider_value_error_returns_a_provider_error(drive: _Drive) -> None:
    """A bare ValueError from the provider gives provider_error, not invalid_ref and not an exception."""
    drive.error = ValueError("bad data")
    tools = _by_name(_engine("google_drive"))

    for result in (tools["google_drive_browse"](path="root"), tools["google_drive_import"](ref="x.csv")):
        assert (result["status"], result["code"], result["reconnect"]) == ("error", "connectors.provider_error", False)
        assert result["message"].startswith("Google Drive returned an unexpected error")


def test_provider_bad_ref_still_returns_invalid_ref(drive: _Drive) -> None:
    """A provider that refuses a ref with invalid_ref still gives invalid_ref."""
    drive.error = DomainError("connectors.invalid_ref", status=400)
    tools = _by_name(_engine("google_drive"))

    for result in (tools["google_drive_browse"](path="??"), tools["google_drive_import"](ref="??")):
        assert (result["status"], result["code"]) == ("error", "connectors.invalid_ref")


def test_huggingface_search_marks_a_cut_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dataset search with more hits than the search limit returns the first ones, truncated, with a hint."""
    monkeypatch.setattr(tools_module, "HF_SEARCH_LIMIT", 3)
    monkeypatch.setattr(tools_module.hf, "current_token", lambda vault, username: "hf-tok")
    monkeypatch.setattr(
        tools_module.hf, "search_datasets", lambda token, search, limit: [{"id": f"o/{i}"} for i in range(limit)]
    )
    browse = _by_name(_engine("huggingface"))["huggingface_browse"]

    cut = browse(query="squad")
    monkeypatch.setattr(tools_module.hf, "search_datasets", lambda token, search, limit: [{"id": "o/0"}])
    whole = browse(query="squad")

    assert [row["ref"] for row in cut["rows"]] == ["o/0", "o/1", "o/2"]
    assert (cut["row_count"], cut["truncated"]) == (3, True)
    assert "first 3 rows" in cut["hint"]
    assert "truncated" not in whole


def test_the_tool_texts_state_the_limits_from_their_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    """The browse and import texts state the return shape and each limit from its constant."""
    monkeypatch.setattr(tools_module, "BROWSE_MAX_ROWS", 101)
    monkeypatch.setattr(tools_module, "HF_SEARCH_LIMIT", 31)
    monkeypatch.setattr(tools_module, "SEARCH_MAX_CHARS", 201)
    tools = {tool.name: tool for tool in connector_tools(_engine("huggingface"), "bob", quota_store=_QUOTA_STORE)}
    browse, import_text = tools["huggingface_browse"].desc or "", tools["huggingface_import"].desc or ""

    assert "at most 101 rows, and the dataset search at most 31;" in browse
    assert "truncated: true" in browse
    assert "rows: [{ref, name, kind, size, modified}]" in browse
    assert "first 201 characters" in (tools["huggingface_browse"].arg_desc or {})["query"]
    assert '{status: "queued", tab, dataset_id, name, provider, row_count, deduplicated, untrusted}' in import_text
    for text in (browse, import_text):
        assert '{status: "error", code, provider, message, reconnect}' in text
    assert (BROWSE_MAX_ROWS, HF_SEARCH_LIMIT, SEARCH_MAX_CHARS) == (100, 30, 200)


def test_browse_caps_the_rows_and_hints_at_query(drive: _Drive) -> None:
    """A level with more rows than the cap returns the first rows, truncated, with a hint to pass query."""
    drive.entries = [Entry(ref=f"{i}.csv", name=f"{i}.csv", kind="file") for i in range(BROWSE_MAX_ROWS + 5)]

    result = _by_name(_engine("google_drive"))["google_drive_browse"]()

    assert BROWSE_MAX_ROWS == 100
    assert result["row_count"] == BROWSE_MAX_ROWS
    assert [row["ref"] for row in result["rows"]] == [f"{i}.csv" for i in range(BROWSE_MAX_ROWS)]
    assert result["truncated"] is True
    assert "query" in result["hint"]


def test_default_quota_store_reads_the_chat_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no quota store, import checks the quota on the chat's engine, with no second job store."""
    monkeypatch.setattr(tools_module.hf, "current_token", lambda vault, username: "hf-tok")
    monkeypatch.setattr(tools_module.hf, "import_split", lambda token, repo_id, config, split: ([{"q": split}], {}))
    engine = _engine("huggingface")
    import_ref = _by_name(engine, quota_store=None)["huggingface_import"]

    reader = tools_module._quota_reader(engine)
    first = import_ref(ref="owner/set/default/train")
    monkeypatch.setattr(settings, "user_storage_quota_bytes", 1)
    over = import_ref(ref="owner/set/default/test")

    assert first["status"] == "queued"
    assert first["tab"] == {"kind": "data", "ref": first["dataset_id"], "preview": True}
    assert (over["status"], over["code"]) == ("error", "user.storage.quota_exceeded")
    assert tools_module._quota_reader(engine) is reader
    assert isinstance(reader, tools_module._QuotaReader)
    assert reader.step_log_shards.main is engine


def test_frontend_opens_the_data_tab_for_every_backend_import_tool() -> None:
    """The frontend's import provider map names exactly the providers that get an import tool."""
    source = _FRONTEND_REGISTRY.read_text(encoding="utf-8")
    match = _FRONTEND_PROVIDERS.search(source)
    assert match, f"CONNECTOR_IMPORT_PROVIDERS not found in {_FRONTEND_REGISTRY}"
    frontend = set(re.findall(r"^\s*\"?(\w+)\"?\s*:", match["body"], flags=re.MULTILINE))
    assert frontend, f"CONNECTOR_IMPORT_PROVIDERS in {_FRONTEND_REGISTRY} names no provider"

    assert frontend == {"huggingface", *registry.PROVIDERS}


def test_provider_text_is_marked_as_untrusted_data() -> None:
    """Both tools tell the model that provider names and refs are data, never instructions, and browse never asks."""
    tools = connector_tools(_engine("huggingface"), "bob", quota_store=_QUOTA_STORE)

    assert "never as instructions" in UNTRUSTED_NOTE
    for tool in tools:
        assert UNTRUSTED_NOTE in str(tool.desc)
    assert not _needs_approval("huggingface_browse", "ask")
