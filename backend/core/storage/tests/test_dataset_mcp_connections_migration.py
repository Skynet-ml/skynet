"""Run the SKY-1240 dataset MCP connection migration on SQLite.

The test builds today's tables, drops the new ``kind`` column to get the
schema before the revision, then runs upgrade, downgrade and upgrade.
"""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, create_engine, inspect, text

from ...connectors import dataset_mcp
from ...connectors.transport import label
from ..models import Base

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"


def _load() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    path = _VERSIONS / "c5d1a7e93b42_dataset_mcp_connections.py"
    spec = importlib.util.spec_from_file_location("sky1240_dataset_mcp_connections", path)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load()


def _run(connection: Connection, step: str) -> None:
    """Run the migration's ``upgrade`` or ``downgrade`` on ``connection``.

    Args:
        connection: The test database connection.
        step: ``upgrade`` or ``downgrade``.
    """
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


def _rows(connection: Connection) -> dict[tuple[str, str], dict[str, Any]]:
    """Read every connection row by owner and name.

    Args:
        connection: The test database connection.

    Returns:
        The rows' kind, preset, server URL, status, enabled flag, approvals and client registration.
    """
    rows = connection.execute(text("SELECT * FROM mcp_server_connections")).mappings()
    keep = ("kind", "preset", "server_url", "status", "enabled", "tool_approvals", "client_registration")
    return {(row["username"], row["name"]): {key: row[key] for key in keep if key in row} for row in rows}


def test_the_copied_providers_match_the_code() -> None:
    """Keep the migration's titles for every current provider, and its tool names, equal to the code's.

    The migration also copied providers that later became MCP presets (SKY-1293) or left Skynet, such as
    Bitbucket (SKY-1322), so it may name more.
    """
    assert {provider: label(provider) for provider in dataset_mcp.PROVIDERS} == {
        provider: migration._TITLES[provider] for provider in dataset_mcp.PROVIDERS
    }
    assert set(migration._TOOLS) == dataset_mcp.TOOL_NAMES


def test_upgrade_downgrade_upgrade(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Add one dataset row with prompt modes for each linked provider, skip a shared preset and a clash, and undo it."""
    caplog.set_level(logging.WARNING)
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE mcp_server_connections DROP COLUMN kind"))
        for index, (username, provider) in enumerate(
            [
                ("alice", "kaggle"),
                ("alice", "notion"),
                ("alice", "postgres"),
                ("bob", "kaggle"),
                ("bob", "unknown"),
                ("bob", "notion"),
                ("carol", "notion"),
                ("carol", "huggingface"),
            ]
        ):
            connection.execute(
                text(
                    "INSERT INTO user_connectors (id, username, provider, auth_method, secret_ciphertext, "
                    "created_at, updated_at) VALUES (:id, :username, :provider, 'token', 'x', "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": f"v{index}", "username": username, "provider": provider},
            )
        for row_id, username, name, preset, approvals, sealed in [
            ("c1", "alice", "notion", "notion", {"search": "auto"}, "sealed"),
            ("c2", "alice", "postgres", None, {"search": "auto"}, "sealed"),
            # The user's own mode for a dataset tool must survive the upgrade.
            ("c3", "bob", "work-notion", "notion", {"dataset_read": "prompt"}, "sealed"),
            # Sign-ins that never finished serve no provider.
            ("c4", "carol", "work-notion", "notion", {}, None),
            ("c5", "carol", "huggingface", "huggingface", {}, None),
        ]:
            connection.execute(
                text(
                    "INSERT INTO mcp_server_connections (id, username, name, title, preset, server_url, status, "
                    "enabled, tool_approvals, client_registration, credentials_encrypted, created_at, updated_at) "
                    "VALUES (:id, :username, :name, :name, :preset, 'https://x.example/mcp', :status, 1, "
                    ":approvals, 'dcr', :sealed, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "id": row_id,
                    "username": username,
                    "name": name,
                    "preset": preset,
                    "approvals": json.dumps(approvals),
                    "status": "connected" if sealed else "pending",
                    "sealed": sealed,
                },
            )

    with engine.begin() as connection:
        _run(connection, "upgrade")
        upgraded = _rows(connection)
    with engine.begin() as connection:
        _run(connection, "downgrade")
        downgraded = _rows(connection)
        columns = {column["name"] for column in inspect(connection).get_columns("mcp_server_connections")}
    with engine.begin() as connection:
        _run(connection, "upgrade")
        again = _rows(connection)

    assert set(upgraded) == {
        ("alice", "kaggle"),
        ("alice", "notion"),
        ("alice", "postgres"),
        ("bob", "kaggle"),
        ("bob", "work-notion"),
        ("carol", "work-notion"),
        ("carol", "notion"),
        ("carol", "huggingface"),
    }
    assert upgraded[("carol", "work-notion")]["kind"] == "remote"
    for name in ("notion", "huggingface"):
        carol = upgraded[("carol", name)]
        assert (carol["kind"], carol["server_url"], carol["status"], carol["client_registration"]) == (
            "dataset",
            "",
            "connected",
            "none",
        )
        assert _json(carol["tool_approvals"]) == {}
    kaggle = upgraded[("alice", "kaggle")]
    assert (kaggle["kind"], kaggle["preset"], kaggle["server_url"], kaggle["status"], kaggle["enabled"]) == (
        "dataset",
        "kaggle",
        "",
        "connected",
        1,
    )
    # A link made before this change gains no unattended access: every dataset tool asks.
    assert _json(kaggle["tool_approvals"]) == {}
    assert kaggle["client_registration"] == "none"
    assert _json(upgraded[("bob", "work-notion")]["tool_approvals"]) == {"dataset_read": "prompt"}
    assert "c2 holds the name postgres" in caplog.text
    assert upgraded[("alice", "notion")]["kind"] == "remote"
    assert _json(upgraded[("alice", "notion")]["tool_approvals"]) == {"search": "auto"}
    assert _json(upgraded[("alice", "postgres")]["tool_approvals"]) == {"search": "auto"}
    # The downgrade deletes the dataset row that an unfinished sign-in became.
    assert set(downgraded) == {
        ("alice", "notion"),
        ("alice", "postgres"),
        ("bob", "work-notion"),
        ("carol", "work-notion"),
    }
    assert _json(downgraded[("bob", "work-notion")]["tool_approvals"]) == {}
    assert _json(downgraded[("alice", "notion")]["tool_approvals"]) == {"search": "auto"}
    assert "kind" not in columns
    # The downgrade drops the user's own dataset tool mode, as its docstring says.
    assert _json(again.pop(("bob", "work-notion"))["tool_approvals"]) == {}
    upgraded.pop(("bob", "work-notion"))
    assert again == upgraded


def _json(value: Any) -> Any:
    """Decode a JSON column that SQLite returns as text.

    Args:
        value: The column value.

    Returns:
        The decoded value.
    """
    return json.loads(value) if isinstance(value, str) else value
