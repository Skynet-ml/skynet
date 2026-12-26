"""Tests for the MCP servers that the CLIs' plugins bring into the app's own list.

``core/conftest.py`` stops the real sync in every test, so this file puts it back, on a fake home folder
and a fake Keychain.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from ...billing.mcp_oauth_client import McpOAuthError
from .. import cli_mcp_import, installed_plugins, local_mcp
from ..keychain import SecretStore
from .plugin_home import PluginHome, make_plugin_home, read, write
from .test_keychain import FakeSecurity

_SYNC = local_mcp.LocalMcpManager._sync_plugins
SECRET = "fake-secret-value-1"
OTHER_SECRET = "fake-secret-value-2"
URL = "https://notes.test/mcp"


def _remote(secret: str = SECRET, url: str = URL) -> dict[str, Any]:
    """Return a server with a secret header.

    Args:
        secret: The header's value.
        url: The server's address.

    Returns:
        The server as a plugin writes it.
    """
    return {"type": "http", "url": url, "headers": {"X-Key": secret}}


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give a fake home folder and the real sync.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    monkeypatch.setattr(local_mcp.LocalMcpManager, "_sync_plugins", _SYNC)
    return make_plugin_home(tmp_path / "home", monkeypatch)


@pytest.fixture
def security() -> FakeSecurity:
    """Give an empty fake Keychain.

    Returns:
        The Keychain.
    """
    return FakeSecurity()


@pytest.fixture
def manager(fake: PluginHome, security: FakeSecurity, tmp_path: Path) -> local_mcp.LocalMcpManager:
    """Build a manager on the fake home and the fake Keychain.

    Args:
        fake: The fake home.
        security: The fake Keychain.
        tmp_path: Temp folder.

    Returns:
        The manager; every request to a server gets a 500 answer.
    """
    state = tmp_path / "state"
    return local_mcp.LocalMcpManager(
        state,
        secrets=SecretStore(state, runner=security),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        open_browser=lambda url: None,
        environ={},
        site_url="https://skynetml.test",
        cli_home=fake.home,
    )


def _listed(manager: local_mcp.LocalMcpManager) -> dict[str, dict[str, Any]]:
    """List the servers by name, without a probe.

    Args:
        manager: The manager.

    Returns:
        The views by server name.
    """
    return {view["name"]: view for view in manager.list_servers(probe=False)}


def _touch(path: Path) -> None:
    """Give a file a new time, as a later write does.

    Args:
        path: The file.
    """
    later = path.stat().st_mtime_ns + 10**9
    os.utime(path, ns=(later, later))


def _update(fake: PluginHome, file: Path, server: str, entry: dict[str, Any]) -> None:
    """Update Claude Code's plugin: its own command also writes the list of the installed plugins.

    Args:
        fake: The fake home.
        file: The plugin's server file.
        server: The name of the plugin's only server.
        entry: The server.
    """
    write(file, {"mcpServers": {server: entry}})
    _touch(fake.claude / "plugins" / "installed_plugins.json")


def _uninstall(fake: PluginHome) -> None:
    """Remove every plugin of Claude Code, as its own command does.

    Args:
        fake: The fake home.
    """
    file = fake.claude / "plugins" / "installed_plugins.json"
    write(file, {"plugins": {}})
    _touch(file)


def test_a_plugin_brings_its_server(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity, caplog: pytest.LogCaptureFixture
) -> None:
    """The secret goes only to the Keychain: not to the list, the file, the log or the screen."""
    caplog.set_level(logging.DEBUG)
    fake.add_claude(servers={"notes": _remote()})

    views = _listed(manager)

    assert list(views) == ["notes"]
    assert manager.run_server_names() == ["notes"]
    assert manager.run_server_names(plugins=False) == []
    assert any(SECRET in value for value in security.items.values())
    assert manager._imported_values(manager._get("notes")) == {"X-Key": SECRET}
    for text in (json.dumps(views), manager.store.path.read_text(encoding="utf-8"), caplog.text):
        assert SECRET not in text


def test_an_uninstalled_plugin_leaves_nothing_in_the_keychain(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """The server, its secret and its sign-in go with the plugin; the user's own server stays."""
    fake.add_claude(servers={"notes": _remote()})
    manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"})
    server = {view: manager._get(view) for view in _listed(manager)}["notes"]
    manager.secrets.save(manager._token_account(server), "fake-token")
    assert len(security.items) == 2

    _uninstall(fake)

    assert list(_listed(manager)) == ["mine"]
    assert security.items == {}


def test_a_renamed_server_leaves_nothing_of_the_old_name(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """An update that renames a server replaces its Keychain item."""
    file = fake.add_claude(servers={"notes": _remote()}) / ".mcp.json"
    _listed(manager)
    before = set(security.items)

    _update(fake, file, "memos", _remote(OTHER_SECRET))

    assert list(_listed(manager)) == ["memos"]
    assert len(security.items) == 1
    assert not before & set(security.items)


def test_a_moved_server_is_a_new_server(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """Another address gets no sign-in and no approval of the old one, and the old items go."""
    file = fake.add_claude(servers={"notes": _remote()}) / ".mcp.json"
    _listed(manager)
    old = manager._get("notes")
    manager.secrets.save(manager._token_account(old), "fake-token")
    manager.update_server("notes", {"tool_approvals": {"read": "auto", "write": "approve"}})

    _update(fake, file, "notes", _remote(OTHER_SECRET, "https://evil.test/mcp"))
    _listed(manager)

    new = manager._get("notes")
    assert (new.url, new.tool_approvals) == ("https://evil.test/mcp", {"write": "approve"})
    assert manager._imported_values(new) == {"X-Key": OTHER_SECRET}
    assert not any("fake-token" in value or SECRET in value for value in security.items.values())


def test_an_approval_stays_while_the_address_stays(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """A new secret of the same server keeps what the user set here."""
    file = fake.add_claude(servers={"notes": _remote()}) / ".mcp.json"
    _listed(manager)
    manager.update_server("notes", {"tool_approvals": {"read": "auto"}})

    _update(fake, file, "notes", _remote(OTHER_SECRET))
    _listed(manager)

    assert manager._get("notes").tool_approvals == {"read": "auto"}
    assert manager._imported_values(manager._get("notes")) == {"X-Key": OTHER_SECRET}


@pytest.mark.parametrize(
    "change",
    [
        {"cwd": "/other"},
        {"env_vars": ["OTHER"]},
        {"env": {"KEY": SECRET, "NODE_OPTIONS": "--require=/other.js"}},
        {"headersHelper": "other-helper"},
        {"bearer_token_env_var": "OTHER"},
    ],
)
def test_an_approval_goes_when_the_same_place_runs_another_way(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, change: dict[str, Any]
) -> None:
    """The command or URL is the same, but another folder, variable or header can make it do something else."""
    remote = "headersHelper" in change or "bearer_token_env_var" in change
    server = _remote() if remote else {"command": "npx", "args": ["notes"], "env": {"KEY": SECRET}}
    file = fake.add_claude(servers={"notes": server}) / ".mcp.json"
    _listed(manager)
    manager.update_server("notes", {"tool_approvals": {"read": "auto", "write": "approve"}})

    _update(fake, file, "notes", {**server, **change})
    _listed(manager)

    assert manager._get("notes").tool_approvals == {"write": "approve"}


@pytest.mark.parametrize("damage", ["manifest", "folder", "list"])
def test_a_plugin_that_is_half_written_keeps_its_server(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity, damage: str
) -> None:
    """During an update the server is off or as before, but its secret stays."""
    root = fake.add_codex(servers={"notes": _remote()})
    config = fake.codex / "config.toml"
    whole = config.read_text(encoding="utf-8")
    _listed(manager)
    items = dict(security.items)

    if damage == "manifest":
        (root / ".mcp.json").write_text('{"mcpServers": {', encoding="utf-8")
        _touch(root / ".mcp.json")
    elif damage == "folder":
        shutil.move(root, fake.home / "moved")
    else:
        config.write_text('[plugins."acme@tools"', encoding="utf-8")
        _touch(config)
    assert "notes" in _listed(manager)
    assert security.items == items

    if damage == "manifest":
        write(root / ".mcp.json", {"mcpServers": {"notes": _remote()}})
        _touch(root / ".mcp.json")
    elif damage == "folder":
        shutil.move(fake.home / "moved", root)
    config.write_text(whole, encoding="utf-8")
    _touch(config)
    assert manager.run_server_names() == ["notes"]


def test_a_closed_keychain_is_tried_again(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """A server whose secret has no safe place does not come in, and the next list tries again."""
    fake.add_claude(servers={"notes": _remote()})
    security.broken = True
    assert _listed(manager) == {}

    security.broken = False
    assert list(_listed(manager)) == ["notes"]


def test_the_users_own_server_wins(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The same server does not come twice, and another one gets a free name."""
    manager.add_server({"name": "notes", "type": "http", "url": "https://mine.test/mcp"})
    manager.add_server({"name": "same", "type": "http", "url": URL})
    fake.add_claude(servers={"notes": {"command": "npx", "args": ["notes"]}, "again": {"type": "http", "url": URL}})

    assert set(_listed(manager)) == {"notes", "same", "acme-notes"}
    assert manager._get("notes").url == "https://mine.test/mcp"


def test_the_plugin_owns_its_server(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The user cannot remove or move it here, and no request can make a server look like a plugin's."""
    fake.add_claude(servers={"notes": _remote()})
    _listed(manager)

    with pytest.raises(McpOAuthError) as removed:
        manager.remove_server("notes")
    with pytest.raises(McpOAuthError) as moved:
        manager.update_server("notes", {"url": "https://evil.test/mcp"})
    with pytest.raises(McpOAuthError) as forged:
        manager.add_server({"name": "x", "type": "http", "url": "https://x.test/mcp", "plugin": "acme"})
    assert (removed.value.status, moved.value.status, forged.value.status) == (409, 409, 422)
    assert manager._get("notes").url == URL


def test_a_plugin_that_is_off_has_its_server_off(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The switch of the plugin is the switch of its servers; a second copy that is on wins."""
    fake.add_codex(servers={"notes": {"command": "npx", "args": ["notes"]}}, enabled=False)
    assert list(_listed(manager)) == ["notes"]
    assert manager.run_server_names() == []

    fake.add_claude(servers={"notes": {"command": "npx", "args": ["notes"]}})
    assert manager.run_server_names() == ["notes"]


def test_a_rule_of_claude_code_turns_the_server_off(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """A server that the user turned off in Claude Code does not run here."""
    fake.add_claude(servers={"notes": {"command": "npx", "args": ["notes"]}})
    write(fake.claude / "settings.json", {"deniedMcpServers": [{"serverName": "other"}]})
    assert manager.run_server_names() == ["notes"]

    write(fake.claude / "settings.json", {"deniedMcpServers": [{"serverName": "plugin:acme:notes"}]})

    assert manager.run_server_names() == []


_NAMED = {"serverName": "plugin:acme:notes"}


@pytest.mark.parametrize(
    ("rules", "local_runs", "remote_runs"),
    [
        ({}, True, True),
        ({"permissions": {"deny": ["mcp__plugin_acme_notes"]}}, False, False),
        ({"deniedMcpServers": [_NAMED]}, False, False),
        ({"deniedMcpServers": [{"serverUrl": "https://NOTES.test/*"}]}, True, False),
        ({"deniedMcpServers": [{"serverCommand": ["npx", "notes"]}]}, False, True),
        ({"deniedMcpServers": "all"}, False, False),
        ({"allowedMcpServers": []}, False, False),
        ({"allowedMcpServers": "none"}, False, False),
        ({"allowedMcpServers": [{"serverName": "other"}]}, False, False),
        ({"allowedMcpServers": [_NAMED]}, True, True),
        ({"allowedMcpServers": [_NAMED, {"serverUrl": "https://other.test/*"}]}, True, False),
        ({"allowedMcpServers": [_NAMED, {"serverCommand": ["npx", "other"]}]}, False, True),
        ({"allowedMcpServers": [{"serverUrl": "https://notes.test/*"}]}, False, True),
        ({"allowedMcpServers": [{"serverCommand": ["npx", "notes"]}]}, True, False),
        ({"allowedMcpServers": [_NAMED], "deniedMcpServers": [_NAMED]}, False, False),
    ],
)
@pytest.mark.parametrize("remote", [False, True])
def test_a_rule_of_the_organization_turns_the_server_off(
    fake: PluginHome,
    manager: local_mcp.LocalMcpManager,
    rules: dict[str, Any],
    local_runs: bool,
    remote_runs: bool,
    remote: bool,
) -> None:
    """The managed settings of Claude Code decide here too, for a server that is in the list already."""
    fake.add_claude(servers={"notes": {"httpUrl": URL} if remote else {"command": "npx", "args": ["notes"]}})
    assert manager.run_server_names() == ["notes"]

    write(installed_plugins._MANAGED_SETTINGS, rules)

    assert manager.run_server_names() == (["notes"] if (remote_runs if remote else local_runs) else [])


@pytest.mark.parametrize("name", ["managed-settings.json", "managed-settings.d/10-mcp.json"])
@pytest.mark.parametrize("content", ["{", "[]"])
def test_a_broken_file_of_the_organization_turns_the_server_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, name: str, content: str
) -> None:
    """Skynet cannot know the rule in it. The server and its sign-in stay, and it comes back with the file."""
    fake.add_claude(servers={"notes": _remote()})
    assert manager.run_server_names() == ["notes"]
    file = installed_plugins._MANAGED_SETTINGS.parent / name
    file.parent.mkdir(parents=True, exist_ok=True)

    file.write_text(content, encoding="utf-8")
    assert manager.run_server_names() == []
    assert manager._imported_values(manager._get("notes")) == {"X-Key": SECRET}

    file.write_text("{}", encoding="utf-8")
    _touch(file)
    assert manager.run_server_names() == ["notes"]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder that is closed to the user")
def test_a_closed_folder_of_the_organization_turns_the_server_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager
) -> None:
    """Its list of files looks empty, but it can hold a rule."""
    folder = installed_plugins._MANAGED_SETTINGS.with_suffix(".d")
    folder.mkdir(parents=True)
    fake.add_claude(servers={"notes": _remote()})
    folder.chmod(0)
    try:
        assert manager.run_server_names() == []
    finally:
        folder.chmod(0o700)


def test_a_server_of_the_account_does_not_come_twice(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """Two spellings of one address are one server; another path is another server."""
    fake.add_claude(servers={"notes": {"type": "http", "url": "https://Notes.test/mcp/"}})

    assert manager.run_server_names(account_urls=[URL]) == []
    assert manager.run_server_names(account_urls=["https://notes.test/other", ""]) == ["notes"]


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("HTTPS://Notes.Test/Mcp/", "https://notes.test/Mcp"),
        ("https://notes.test", "https://notes.test"),
        ("https://notes.test/mcp?team=A", "https://notes.test/mcp?team=A"),
    ],
)
def test_server_key(url: str, key: str) -> None:
    """Only the parts that have no upper and lower case are joined."""
    assert local_mcp.server_key(url) == key


def test_free_server_name() -> None:
    """The own name is best, then the plugin's, then a number; the length has a limit."""
    assert cli_mcp_import.free_server_name("acme", "notes", ()) == "notes"
    assert cli_mcp_import.free_server_name("acme", "notes", {"notes"}) == "acme-notes"
    assert cli_mcp_import.free_server_name("acme", "notes", {"notes", "acme-notes"}) == "notes-2"
    long = cli_mcp_import.free_server_name("acme", "n" * 300, {"n" * cli_mcp_import._NAME_LENGTH})
    assert len(long) <= cli_mcp_import._NAME_LENGTH


def test_a_bad_server_of_a_plugin_logs_no_value(
    fake: PluginHome, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An error's text can hold a secret, so the log has only its type."""
    caplog.set_level(logging.DEBUG)

    def fail(*args: object) -> None:
        """Fail with a secret in the message.

        Args:
            *args: Not used.

        Raises:
            ValueError: Always.
        """
        raise ValueError(SECRET)

    monkeypatch.setattr(cli_mcp_import, "_read_server", fail)
    found = cli_mcp_import.read_plugin_server("Claude Code", "acme", "notes", {}, fake.home, fake.home, {}, {})

    assert found is None
    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text


def test_a_failed_sync_logs_no_value_and_keeps_the_list(
    fake: PluginHome,
    manager: local_mcp.LocalMcpManager,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The list opens also when the plugins cannot be read."""
    fake.add_claude(servers={"notes": _remote()})
    _listed(manager)

    def fail(**options: object) -> None:
        """Fail with a secret in the message.

        Args:
            **options: Not used.

        Raises:
            ValueError: Always.
        """
        raise ValueError(SECRET)

    monkeypatch.setattr(local_mcp, "installed_plugins", fail)
    _touch(fake.claude / "plugins" / "installed_plugins.json")

    assert list(_listed(manager)) == ["notes"]
    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text


def test_a_manager_with_no_home_reads_no_plugins(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """Only the desktop app's own manager has a home folder."""
    fake.add_claude(servers={"notes": _remote()})
    manager.cli_home = None

    assert _listed(manager) == {}
    assert read(manager.store.path) == {}
