"""Tests for the settings that an organization deploys for Claude Code."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from .. import claude_policy
from .plugin_home import write

A, B, C = ({"serverName": name} for name in "abc")
LOCK = "allowManagedMcpServersOnly"


def _settings(tmp_path: Path, remote: dict[str, Any] | None, *system: dict[str, Any]) -> dict[str, Any]:
    """Write the sources and read them back.

    Args:
        tmp_path: Temp folder.
        remote: The server-managed settings.
        *system: The main file of the system folder, then the files next to it.

    Returns:
        The settings that apply.
    """
    names = ["managed-settings.json", "managed-settings.d/10.json", "managed-settings.d/20.json"]
    for name, content in zip(names, system, strict=False):
        write(tmp_path / "system" / name, content)
    if remote is not None:
        write(tmp_path / "account" / "remote-settings.json", remote)
    settings, complete = claude_policy.managed_settings(tmp_path / "system", tmp_path / "account")
    assert complete
    return dict(settings)


def test_no_file_is_no_policy(tmp_path: Path) -> None:
    """A Mac with no organization has no rule."""
    assert _settings(tmp_path, None) == {}


def test_the_files_of_the_system_folder_merge(tmp_path: Path) -> None:
    """Lists join, a later value wins, and a hidden file does not count."""
    write(tmp_path / "system" / "managed-settings.d" / ".30.json", {"model": "hidden"})
    settings = _settings(
        tmp_path, None, {"allowedMcpServers": [A], "model": "x"}, {"allowedMcpServers": [B]}, {"model": "y"}
    )
    assert (settings["allowedMcpServers"], settings["model"]) == ([A, B], "y")


@pytest.mark.parametrize(
    ("remote", "system", "allowed"),
    [
        ({"allowedMcpServers": [A]}, {"allowedMcpServers": [B]}, [A]),
        ({"model": "x"}, {"allowedMcpServers": [B]}, None),
        ({}, {"allowedMcpServers": [B]}, [B]),
        ({"model": None}, {"allowedMcpServers": [B]}, [B]),
        ({"wslInheritsWindowsSettings": True}, {"allowedMcpServers": [B]}, [B]),
        ({"managedSourcesBehavior": "merge", "model": "x"}, {"allowedMcpServers": [B]}, [B]),
        ({"managedSourcesBehavior": "merge", "allowedMcpServers": [A]}, {"allowedMcpServers": [B]}, [A]),
        ({"model": "x"}, {LOCK: True, "allowedMcpServers": [B]}, [B]),
    ],
)
def test_the_first_source_with_a_policy_wins(
    tmp_path: Path, remote: dict[str, Any], system: dict[str, Any], allowed: list[Any] | None
) -> None:
    """The server-managed settings come first. The two join only when the first one asks for it."""
    assert _settings(tmp_path, remote, system).get("allowedMcpServers") == allowed


def test_each_source_can_deny(tmp_path: Path) -> None:
    """A denied server, the lock and the variables of a lower source count too."""
    remote = {"deniedMcpServers": [A], "env": {"HOST": "first"}}
    system = {"deniedMcpServers": [B], "env": {"HOST": "second", "OTHER": "x"}, LOCK: True}
    settings = _settings(tmp_path, remote, system)
    assert sorted(rule["serverName"] for rule in settings["deniedMcpServers"]) == ["a", "b"]
    assert settings["env"] == {"HOST": "first", "OTHER": "x"}
    assert settings[LOCK] is True


@pytest.mark.parametrize(
    ("value", "locked"), [(True, True), ("yes", True), (False, False), ("false", False), (None, False)]
)
def test_a_lock_that_cannot_be_read_is_a_lock(tmp_path: Path, value: object, locked: bool) -> None:
    """Only a clear no opens it."""
    assert _settings(tmp_path, None, {LOCK: value, "model": "x"})[LOCK] is locked
