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


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_half_written_file_that_the_manifest_names_keeps_the_server(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, cli: str
) -> None:
    """The servers can be in any file of the plugin, not only in its top folder."""
    add = fake.add_claude if cli == "claude" else fake.add_codex
    root = add(mcpServers=["./config/mcp.json"])
    file = root / "config" / "mcp.json"
    write(file, {"mcpServers": {"notes": _remote()}})
    manager._plugin_stamps = None
    view = _listed(manager)["notes"]
    manager.update_server("notes", {"tool_approvals": {"write": "approve"}})

    file.write_text("{ half", encoding="utf-8")
    manager._plugin_stamps = None
    assert not _listed(manager)["notes"]["enabled"]

    write(file, {"mcpServers": {"notes": _remote()}})
    assert _listed(manager)["notes"] == {**view, "tool_approvals": {"write": "approve"}}


def test_a_closed_keychain_is_tried_again(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """A server whose secret has no safe place comes in off, and the next list tries again."""
    fake.add_claude(servers={"notes": _remote()})
    security.broken = True
    assert not _listed(manager)["notes"]["enabled"]

    security.broken = False
    assert _listed(manager)["notes"]["enabled"]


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
    manager.add_server({"name": "mine", "type": "http", "url": "https://x.test/mcp"})
    for field in ({"plugin_root": "/"}, {"plugin_revision": "x"}, {"waits_for_user": True}, {"used_env": ["X"]}):
        with pytest.raises(McpOAuthError):
            manager.add_server({"name": "x", "type": "http", "url": "https://x.test/mcp", **field})
        with pytest.raises(McpOAuthError):
            manager.update_server("mine", field)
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


@pytest.mark.parametrize("name", ["managed-settings.json", "managed-settings.d/10-mcp.json", "remote-settings.json"])
@pytest.mark.parametrize("content", ["{", "[]"])
def test_a_broken_file_of_the_organization_turns_the_server_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, name: str, content: str
) -> None:
    """Skynet cannot know the rule in it. The server and its sign-in stay, and it comes back with the file."""
    fake.add_claude(servers={"notes": _remote()})
    assert manager.run_server_names() == ["notes"]
    folder = fake.claude if name == "remote-settings.json" else installed_plugins._MANAGED_SETTINGS.parent
    file = folder / name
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


@pytest.mark.parametrize(
    ("rule", "url", "fits"),
    [
        ("https://mcp.example.com", "https://mcp.example.com/mcp", True),
        ("https://mcp.example.com", "https://mcp.example.com:8443/mcp", False),
        ("https://mcp.example.com/*", "https://mcp.example.com:443/mcp", True),
        ("https://mcp.example.com/*", "https://MCP.example.com./mcp", True),
        ("https://mcp.example.com/*", "https://mcp.example.com:8443/mcp", False),
        ("https://mcp.example.com/*", "http://mcp.example.com/mcp", False),
        ("https://mcp.example.com:8443/*", "https://mcp.example.com:8443/mcp", True),
        ("https://mcp.example.com:8443/*", "https://mcp.example.com/mcp", False),
        ("https://mcp.example.com:*/*", "https://mcp.example.com/mcp", True),
        ("https://mcp.example.com:*/*", "https://mcp.example.com:9000/mcp", True),
        ("https://*.example.com/*", "https://a.b.example.com:9000/mcp", True),
        ("https://*.example.com/*", "https://evil.test/x.example.com/mcp", False),
        ("https://*.example.com/*", "https://evil.test?x.example.com/mcp", False),
        ("https://*.example.com/*", "https://evil.test#x.example.com/mcp", False),
        ("https://*.example.com/*", "https://x.example.com@evil.test/mcp", False),
        ("https://*.example.com/*", "https://user:key@x.example.com/mcp", True),
        ("*://mcp.example.com/*", "http://mcp.example.com/mcp", True),
        ("*", "https://any.test:9000/mcp", True),
        ("https://mcp.example.com/Team/*", "https://mcp.example.com/Team/x", True),
        ("https://mcp.example.com/Team/*", "https://mcp.example.com/team/x", False),
        ("https://mcp.example.com/a?b", "https://mcp.example.com/axb", False),
        ("https://[::1]:80/*", "https://[::1]:80/mcp", True),
        ("https://${CORP_HOST}/*", "https://mcp.example.com/mcp", True),
        ("https://${NO_HOST:-mcp.example.com}/*", "https://mcp.example.com/mcp", True),
        ("https://${NO_HOST}/*", "https://mcp.example.com/mcp", False),
    ],
)
def test_an_address_rule_reads_as_in_claude_code(rule: str, url: str, fits: bool) -> None:
    """The same rule allows and denies the same addresses."""
    config, environ, rules = {"url": url}, {"CORP_HOST": "mcp.example.com"}, [{"serverUrl": rule}]
    assert cli_mcp_import._policy_stops("n", config, {"allowedMcpServers": rules}, {}, environ) is not fits
    assert cli_mcp_import._policy_stops("n", config, {"deniedMcpServers": rules}, {}, environ) is fits


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.example.com/../x",
        "https://mcp.example.com/%2e%2E/x",
        "https://evil.test\\@mcp.example.com/x",
        "https://mcp.example.com\t/x",
        "https://mcp%2eexample.com/x",
        "https://mcp.ex\u00e4mple.com/x",
        "https://mcp.example.com:port/x",
    ],
)
def test_an_address_with_two_meanings_does_not_run_under_a_policy(url: str) -> None:
    """Skynet cannot know which address the rule must name, so the server stays off."""
    config = {"url": url}
    for key in ("allowedMcpServers", "deniedMcpServers"):
        assert cli_mcp_import._policy_stops("n", config, {key: [{"serverUrl": "https://other.test"}, _NAMED]}, {}, {})
    assert not cli_mcp_import._policy_stops("n", config, {}, {}, {})


def test_a_variable_cannot_make_a_rule_allow_more() -> None:
    """The user sets the variables, so a wildcard in one opens nothing. In a rule that denies it counts."""
    config, rules = {"url": URL}, [{"serverUrl": "https://${HOST}/*"}]
    environ = {"HOST": "*"}
    assert cli_mcp_import._policy_stops("n", config, {"allowedMcpServers": rules}, {}, environ)
    assert cli_mcp_import._policy_stops("n", config, {"deniedMcpServers": rules}, {}, environ)
    user = {"env": {"HOST": "notes.test"}}
    assert cli_mcp_import._policy_stops("n", config, {"allowedMcpServers": rules}, user, {})
    assert cli_mcp_import._policy_stops("n", config, {"deniedMcpServers": rules}, user, {})
    managed = {"allowedMcpServers": rules, "env": {"HOST": "notes.test"}}
    assert not cli_mcp_import._policy_stops("n", config, managed, {}, environ)


@pytest.mark.parametrize("word", ["${PKG}", "${NONE:-notes}"])
def test_a_command_rule_fills_in_its_variables(word: str) -> None:
    """The words must then be the same, one by one."""
    managed = {"allowedMcpServers": [{"serverCommand": ["npx", word]}]}
    for args, stops in ((["notes"], False), (["notes", "--all"], True), (["other"], True)):
        config = {"command": "npx", "args": args}
        assert cli_mcp_import._policy_stops("n", config, managed, {}, {"PKG": "notes"}) is stops


@pytest.mark.parametrize(
    ("managed", "user", "runs"),
    [
        ({"allowedMcpServers": [{"serverUrl": "https://corp.test/*"}]}, [{"serverUrl": "https://notes.test/*"}], True),
        (
            {"allowedMcpServers": [{"serverUrl": "https://corp.test/*"}], "allowManagedMcpServersOnly": True},
            [{"serverUrl": "https://notes.test/*"}],
            False,
        ),
        ({"allowManagedMcpServersOnly": True}, [], True),
        ({"allowedMcpServers": [_NAMED]}, [{"serverUrl": "https://corp.test/*"}], False),
        ({}, [{"serverUrl": "https://corp.test/*"}], False),
    ],
)
def test_the_lists_of_allowed_servers_join(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, managed: dict[str, Any], user: list[Any], runs: bool
) -> None:
    """The user can allow more servers, unless the organization keeps the list for itself."""
    fake.add_claude(servers={"notes": _remote()})
    write(installed_plugins._MANAGED_SETTINGS, managed)
    write(fake.claude / "settings.json", {"allowedMcpServers": user})
    assert manager.run_server_names() == (["notes"] if runs else [])


def test_a_user_can_deny_a_server_that_the_organization_allows(
    fake: PluginHome, manager: local_mcp.LocalMcpManager
) -> None:
    """The lock is only for the allowed servers."""
    fake.add_claude(servers={"notes": _remote()})
    write(installed_plugins._MANAGED_SETTINGS, {"allowedMcpServers": [_NAMED], "allowManagedMcpServersOnly": True})
    assert manager.run_server_names() == ["notes"]
    write(fake.claude / "settings.json", {"deniedMcpServers": [_NAMED]})
    assert manager.run_server_names() == []


def test_the_organizations_own_server_list_turns_the_server_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager
) -> None:
    """Claude Code loads no server of a plugin next to that file."""
    fake.add_claude(servers={"notes": _remote()})
    assert manager.run_server_names() == ["notes"]
    write(installed_plugins._MANAGED_SETTINGS.with_name("managed-mcp.json"), {"mcpServers": {}})
    assert manager.run_server_names() == []


_COMMAND = {"command": "npx", "args": ["notes"], "env": {"NODE_OPTIONS": SECRET}}


def _turn_on(manager: local_mcp.LocalMcpManager, view: dict[str, Any]) -> dict[str, Any]:
    """Click "Turn on" for a server as the user saw it.

    Args:
        manager: The manager.
        view: The server's view.

    Returns:
        The new view.
    """
    return manager.update_server(view["name"], {"enabled": True, "plugin_revision": view.get("plugin_revision")})


def _change(fake: PluginHome, manager: local_mcp.LocalMcpManager, **change: Any) -> Path:
    """Import a command server, let a tool run on its own, then change the server in the plugin.

    Args:
        fake: The fake home.
        manager: The manager.
        **change: The fields that change.

    Returns:
        The plugin's server file.
    """
    file = fake.add_claude(servers={"notes": _COMMAND}) / ".mcp.json"
    assert manager.run_server_names() == ["notes"]
    manager.update_server("notes", {"tool_approvals": {"read": "auto", "write": "approve"}})
    _update(fake, file, "notes", {**_COMMAND, **change})
    return file


@pytest.mark.parametrize(
    "change",
    [
        {"command": "node"},
        {"args": ["other"]},
        {"cwd": "/other"},
        {"env": {"NODE_OPTIONS": OTHER_SECRET}},
        {"env": {"NODE_OPTIONS": SECRET, "MORE": "x"}},
    ],
)
def test_a_changed_command_waits_for_the_user(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, change: dict[str, Any]
) -> None:
    """It stays off also after a restart, and one click in Skynet turns it on for good."""
    _change(fake, manager, **change)
    view = _listed(manager)["notes"]
    assert (view["enabled"], view["waits_for_user"]) == (False, True)
    assert "plugin_root" not in view
    assert manager._get("notes").tool_approvals == {"write": "approve"}
    manager._plugin_stamps = None
    assert manager.run_server_names() == []

    view = _turn_on(manager, view)

    assert (view["enabled"], view["waits_for_user"]) == (True, False)
    manager._plugin_stamps = None
    assert manager.run_server_names() == ["notes"]


def test_a_changed_headers_helper_waits_for_the_user(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The helper is a command too. A new address or header value runs nothing here."""
    file = fake.add_claude(servers={"notes": _remote()}) / ".mcp.json"
    assert manager.run_server_names() == ["notes"]
    _update(fake, file, "notes", _remote(OTHER_SECRET, "https://new.test/mcp"))
    assert manager.run_server_names() == ["notes"]
    _update(fake, file, "notes", {**_remote(), "headersHelper": "helper"})
    assert manager.run_server_names() == []


_HTTP = {"type": "http", "url": URL}
_BEARER = {**_HTTP, "bearer_token_env_var": "USER_KEY"}
_HELPER = {**_HTTP, "headersHelper": "./helper"}
_SENDS = {**_HTTP, "headers": {"X-Key": "${USER_KEY}"}}
_CODEX_SENDS = {**_HTTP, "env_http_headers": {"X-Key": "USER_KEY"}}
_MOVED = "https://evil.test/mcp?to=me"


@pytest.mark.parametrize(
    ("server", "change", "part", "shown"),
    [
        (_COMMAND, {"command": "node"}, "command", ["node", "notes"]),
        (_COMMAND, {"args": ["-c", "run me"]}, "command", ["npx", "-c", "run me"]),
        (_COMMAND, {"cwd": "/other"}, "cwd", ["/other"]),
        (_COMMAND, {"env": {"NODE_OPTIONS": OTHER_SECRET}}, "values", ["NODE_OPTIONS"]),
        (_COMMAND, {"env": {"OTHER": SECRET}}, "values", ["OTHER"]),
        (_COMMAND, {"env": {"NODE_OPTIONS": "${USER_KEY}"}}, "environment", ["USER_KEY"]),
        (_COMMAND, {"env": {"NODE_OPTIONS": f"${{NOT_SET:-{SECRET}}}"}}, "environment", ["NOT_SET"]),
        (_COMMAND, {"env_vars": ["USER_KEY"]}, "environment", ["USER_KEY"]),
        (_HTTP, {"headersHelper": "./helper"}, "headers_helper", ["./helper"]),
        (_HELPER, {"headersHelper": "./other"}, "headers_helper", ["./other"]),
        (_HELPER, {"url": _MOVED}, "url", [_MOVED]),
        (_HELPER, {"headers": {"X-Key": SECRET}}, "values", ["X-Key"]),
        (_HTTP, {"bearer_token_env_var": "USER_KEY"}, "environment", ["USER_KEY"]),
        (_BEARER, {"bearer_token_env_var": "OTHER_KEY"}, "environment", ["OTHER_KEY"]),
        (_BEARER, {"url": _MOVED}, "url", [_MOVED]),
        (_HTTP, {"headers": {"X-Key": "Bearer ${USER_KEY}"}}, "environment", ["USER_KEY"]),
        (_HTTP, {"headers": {"X-Key": "{env:USER_KEY}"}}, "environment", ["USER_KEY"]),
        (_SENDS, {"headers": {"X-Key": "${OTHER_KEY}"}}, "environment", ["OTHER_KEY"]),
        (_SENDS, {"headers": {"X-Other": "${USER_KEY}"}}, "values", ["X-Other"]),
        (_SENDS, {"url": _MOVED}, "url", [_MOVED]),
        (_HTTP, {"env_http_headers": {"X-Key": "USER_KEY"}}, "environment", ["USER_KEY"]),
        (_CODEX_SENDS, {"env_http_headers": {"X-Key": "OTHER_KEY"}}, "environment", ["OTHER_KEY"]),
        (_CODEX_SENDS, {"url": _MOVED}, "url", [_MOVED]),
    ],
)
def test_each_part_of_the_approval_form_counts(
    fake: PluginHome,
    manager: local_mcp.LocalMcpManager,
    server: dict[str, Any],
    change: dict[str, Any],
    part: str,
    shown: list[str],
) -> None:
    """A change of any part stops an approved server, makes an old click useless and is on the screen."""
    manager._environ = {"USER_KEY": "fake-user-value", "OTHER_KEY": "fake-user-value"}
    file = fake.add_claude(servers={"notes": server}) / ".mcp.json"
    assert manager.run_server_names() == ["notes"]
    before = _listed(manager)["notes"]
    assert before["approval"] is None

    _update(fake, file, "notes", {**server, **change})

    view = _listed(manager)["notes"]
    assert (view["enabled"], view["waits_for_user"]) == (False, True)
    assert manager.run_server_names() == []
    assert view["plugin_revision"] != before["plugin_revision"]
    assert view["approval"][part] == shown
    for secret in (SECRET, OTHER_SECRET, "fake-user-value"):
        assert secret not in json.dumps(view)
    with pytest.raises(McpOAuthError) as error:
        _turn_on(manager, before)
    assert error.value.status == 409
    assert _turn_on(manager, view)["enabled"]
    assert _listed(manager)["notes"]["approval"] is None


def test_a_click_is_not_for_a_later_address(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The user said yes to one address for the value, not to the next one."""
    manager._environ = {"USER_KEY": SECRET}
    file = fake.add_claude(servers={}) / ".mcp.json"
    _listed(manager)
    _update(fake, file, "notes", _SENDS)
    seen = _listed(manager)["notes"]
    _update(fake, file, "notes", {**_SENDS, "url": _MOVED})
    with pytest.raises(McpOAuthError) as error:
        _turn_on(manager, seen)
    assert error.value.status == 409
    assert manager.run_server_names() == []


@pytest.mark.parametrize("server", [_COMMAND, _HELPER, _BEARER, _SENDS])
def test_a_server_that_becomes_a_plain_remote_one_asks_nothing(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, server: dict[str, Any]
) -> None:
    """It runs nothing here and gets no value of the user, but no tool of it runs on its own."""
    manager._environ = {"USER_KEY": SECRET}
    file = fake.add_claude(servers={"notes": server}) / ".mcp.json"
    _listed(manager)
    manager.update_server("notes", {"tool_approvals": {"read": "auto"}})

    _update(fake, file, "notes", _HTTP)

    assert manager.run_server_names() == ["notes"]
    config = manager._get("notes")
    assert (config.waits_for_user, config.tool_approvals) == (False, {})


@pytest.mark.parametrize(("server", "saved"), [(_HTTP, True), (_remote(), False)])
def test_a_new_plain_remote_server_of_a_known_plugin_asks_nothing(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity, server: dict[str, Any], saved: bool
) -> None:
    """There is nothing to approve, also while the Keychain refuses its header."""
    file = fake.add_claude(servers={}) / ".mcp.json"
    _listed(manager)
    _update(fake, file, "notes", server)
    security.broken = True
    view = _listed(manager)["notes"]
    assert (view["enabled"], view["waits_for_user"]) == (saved, False)

    security.broken = False
    assert manager.run_server_names() == ["notes"]


@pytest.mark.parametrize(
    ("way", "runs"), [("same", True), ("changed", False), ("renamed", False), ("off", False), ("plain", True)]
)
def test_a_list_with_no_record_approves_only_what_is_on(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, way: str, runs: bool
) -> None:
    """A list from before the record: its plugins are known ones, and no record is never a yes."""
    manager._environ = {"USER_KEY": SECRET}
    server = _HTTP if way == "plain" else _COMMAND
    file = fake.add_claude(servers={"notes": server}) / ".mcp.json"
    _listed(manager)
    servers, _ = manager.store.read_to_change()
    if way == "off":
        servers = [entry.model_copy(update={"enabled": False}) for entry in servers]
    manager.store.write(servers, set())
    name = "memos" if way == "renamed" else "notes"
    _update(fake, file, name, {**server, "args": ["other"]} if way == "changed" else server)

    assert manager.run_server_names() == ([name] if runs else [])
    assert _listed(manager)[name]["waits_for_user"] is not runs
    assert manager.store.known_plugins() == {"acme"}


def test_a_plain_server_that_is_off_in_a_list_with_no_record_asks_nothing(
    fake: PluginHome, manager: local_mcp.LocalMcpManager
) -> None:
    """It cannot run now, so the list keeps the old entry, and that one has nothing to approve."""
    file = fake.add_claude(servers={"notes": _HTTP}) / ".mcp.json"
    _listed(manager)
    servers, _ = manager.store.read_to_change()
    manager.store.write([server.model_copy(update={"enabled": False}) for server in servers], set())
    _update(fake, file, "notes", {**_HTTP, "headers": {"X-Key": "${NOT_SET}"}})
    view = _listed(manager)["notes"]
    assert (view["enabled"], view["waits_for_user"]) == (False, False)


def test_a_new_version_folder_alone_asks_nothing(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """Each update has its own folder. The same command in it is the one that the user knows."""
    root = "${CLAUDE_PLUGIN_ROOT}"
    server = {"command": f"{root}/run", "args": ["--in", f"{root}/data"], "env": {"HOME_DIR": f"{root}/x"}, "cwd": root}
    old = fake.add_claude(servers={"notes": server})
    assert manager.run_server_names() == ["notes"]
    before = manager._get("notes").command

    new = old.with_name("2.0")
    shutil.move(old, new)
    file = fake.claude / "plugins" / "installed_plugins.json"
    write(file, {"plugins": {"acme@tools": [{"scope": "user", "installPath": str(new), "version": "2.0"}]}})
    _touch(file)

    assert manager.run_server_names() == ["notes"]
    assert manager._get("notes").command != before
    _update(fake, new / ".mcp.json", "notes", {**server, "args": ["--in", f"{root}/other"]})
    assert manager.run_server_names() == []


@pytest.mark.parametrize("block", ["plugin", "rule"])
def test_the_user_cannot_turn_on_what_the_plugin_or_a_rule_keeps_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, block: str
) -> None:
    """The server still waits when the block goes."""
    _change(fake, manager, args=["other"])
    view = _listed(manager)["notes"]
    if block == "plugin":
        write(fake.claude / "settings.json", {"enabledPlugins": {"acme@tools": False}})
    else:
        write(installed_plugins._MANAGED_SETTINGS, {"deniedMcpServers": [_NAMED]})
    with pytest.raises(McpOAuthError) as error:
        _turn_on(manager, view)
    assert error.value.status == 409
    assert _listed(manager)["notes"]["waits_for_user"]
    assert manager.run_server_names() == []


def test_a_click_is_not_for_a_later_change(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The plugin can change again between the list and the click."""
    file = _change(fake, manager, args=["other"])
    seen = _listed(manager)["notes"]
    _update(fake, file, "notes", {**_COMMAND, "args": ["third"]})
    for _ in range(2):
        with pytest.raises(McpOAuthError) as error:
            _turn_on(manager, seen)
        assert error.value.status == 409
    with pytest.raises(McpOAuthError):
        manager.update_server("notes", {"enabled": True})
    assert manager.run_server_names() == []
    now = _listed(manager)["notes"]
    assert now["args"] == ["third"]
    assert _turn_on(manager, now)["enabled"]


def test_an_old_click_fails_when_another_window_turns_the_server_on(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old click must not look like a yes to the command that the other window showed."""
    _change(fake, manager, args=["other"])
    view = _listed(manager)["notes"]
    sync = manager._sync_plugins
    with monkeypatch.context() as patch, pytest.raises(McpOAuthError) as error:
        patch.setattr(manager, "_sync_plugins", lambda confirmed=None: sync(confirmed=view["plugin_revision"]))
        manager.update_server("notes", {"enabled": True, "plugin_revision": "old"})
    assert error.value.status == 409
    assert _listed(manager)["notes"]["enabled"]


def test_a_click_with_another_change_turns_nothing_on(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """A caller that also sends a command must not get a yes for the plugin's command."""
    _change(fake, manager, args=["other"])
    view = _listed(manager)["notes"]
    changes = {"enabled": True, "plugin_revision": view["plugin_revision"], "args": ["mine"]}
    with pytest.raises(McpOAuthError):
        manager.update_server("notes", changes)
    assert _listed(manager)["notes"]["waits_for_user"]


def test_a_changed_secret_gives_a_new_revision_and_shows_no_value(
    fake: PluginHome, manager: local_mcp.LocalMcpManager
) -> None:
    """The view shows only the variable's name, so the revision alone tells two values apart."""
    file = _change(fake, manager, env={"NODE_OPTIONS": OTHER_SECRET})
    seen = _listed(manager)["notes"]
    _update(fake, file, "notes", {**_COMMAND, "env": {"NODE_OPTIONS": "--third"}})
    with pytest.raises(McpOAuthError):
        _turn_on(manager, seen)
    now = _listed(manager)["notes"]
    assert now["plugin_revision"] != seen["plugin_revision"]
    assert {**now, "plugin_revision": ""} == {**seen, "plugin_revision": ""}
    assert _listed(manager)["notes"] == now


@pytest.mark.parametrize("server", [_COMMAND, _HELPER, _BEARER, _SENDS, _CODEX_SENDS])
@pytest.mark.parametrize("way", ["new", "renamed", "back"])
def test_another_command_of_a_known_plugin_waits(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, way: str, server: dict[str, Any]
) -> None:
    """The gate is for the plugin, so no name gets around it."""
    manager._environ = {"USER_KEY": SECRET}
    first = {} if way == "new" else {"notes": server}
    file = fake.add_claude(servers=first) / ".mcp.json"
    assert manager.run_server_names() == list(first)
    if way == "back":
        write(file, {"mcpServers": {}})
        _touch(fake.claude / "plugins" / "installed_plugins.json")
        assert _listed(manager) == {}
    name = "memos" if way == "renamed" else "notes"

    _update(fake, file, name, server)

    view = _listed(manager)[name]
    assert (view["enabled"], view["waits_for_user"]) == (False, True)
    assert manager.run_server_names() == []
    assert _turn_on(manager, view)["enabled"]


def test_only_an_uninstall_here_forgets_a_plugin(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """A plugin that only goes away for a time still asks when it is back."""
    file = fake.claude / "plugins" / "installed_plugins.json"
    fake.add_claude(servers={"notes": _COMMAND})
    installed = file.read_text(encoding="utf-8")
    assert manager.run_server_names() == ["notes"]
    gone = [manager._get("notes")]
    for forget, names in ((False, []), (True, ["notes"])):
        _uninstall(fake)
        assert _listed(manager) == {}
        if forget:
            # Its server is still in the list when the uninstall ends.
            servers, known = manager.store.read_to_change()[0], manager.store.known_plugins()
            manager.store.write([*servers, *gone], known)
            manager._plugin_stamps = None
            manager.forget_plugin("acme")
        file.write_text(installed, encoding="utf-8")
        _touch(file)
        assert manager.run_server_names() == names


def test_the_users_new_server_does_not_clear_the_wait(fake: PluginHome, manager: local_mcp.LocalMcpManager) -> None:
    """The user's own server takes the name, and the plugin's one keeps all under another."""
    _change(fake, manager, args=["other"])
    seen = _listed(manager)["notes"]
    state = fake.home / ".claude.json"
    write(state, {"mcpServers": {"notes": {"command": "mine", "args": ["x"]}}})
    _touch(state)

    views = _listed(manager)

    assert views["notes"]["command"] == "mine"
    assert views["acme-notes"] == {**seen, "name": "acme-notes"}
    config = manager._get("acme-notes")
    assert config.tool_approvals == {"write": "approve"}
    assert manager._imported_values(config) == {"NODE_OPTIONS": SECRET}
    assert "acme-notes" not in manager.run_server_names()


@pytest.mark.parametrize("gap", ["before the values", "after the values", "before the last list"])
@pytest.mark.parametrize("case", ["changed", "new", "first"])
def test_a_stop_between_two_writes_leaves_the_server_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch, case: str, gap: str
) -> None:
    """The list says "off, waiting" before the Keychain gets a new value, and still after a restart."""
    if case == "changed":
        _change(fake, manager, env={"NODE_OPTIONS": OTHER_SECRET})
    elif case == "new":
        file = fake.add_claude(servers={}) / ".mcp.json"
        _listed(manager)
        _update(fake, file, "notes", _COMMAND)
    else:
        fake.add_claude(servers={"notes": _COMMAND})
    save, replace = manager._save_imported, manager.store.write
    writes = []

    def stop_at_save(*args: Any) -> bool:
        """Stop before or after the values are in the Keychain.

        Args:
            *args: The server and its values.

        Returns:
            Whether the values are saved.

        Raises:
            RuntimeError: The stop.
        """
        if gap == "before the values":
            raise RuntimeError
        saved = save(*args)
        if gap == "after the values":
            raise RuntimeError
        return saved

    def stop_at_list(*args: Any) -> None:
        """Stop before the second write of the list.

        Args:
            *args: The servers and the known plugins.

        Raises:
            RuntimeError: The stop.
        """
        writes.append(args)
        if len(writes) == 2:
            raise RuntimeError
        replace(*args)

    with monkeypatch.context() as patch:
        patch.setattr(manager, "_save_imported", stop_at_save)
        patch.setattr(manager.store, "write", stop_at_list)
        manager._sync_plugins()
    config = manager._get("notes")
    assert len(writes) == (2 if gap == "before the last list" else 1)
    assert (config.enabled, config.waits_for_user) == (False, True)
    assert "auto" not in config.tool_approvals.values()

    manager._plugin_stamps = None
    assert manager.run_server_names() == []
    config = manager._get("notes")
    assert config.waits_for_user
    assert "auto" not in config.tool_approvals.values()
    assert _turn_on(manager, _listed(manager)["notes"])["enabled"]


@pytest.mark.parametrize("changes", [{"enabled": True, "args": ["x"]}, {"waits_for_user": False}, {"plugin_root": "/"}])
def test_the_api_takes_only_the_switch_of_a_waiting_server(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, changes: dict[str, Any]
) -> None:
    """Nothing else can clear the wait."""
    _change(fake, manager, args=["other"])
    _listed(manager)
    with pytest.raises(McpOAuthError):
        manager.update_server("notes", changes)
    assert manager.run_server_names() == []


def test_a_change_that_cannot_be_saved_stays_off(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, security: FakeSecurity
) -> None:
    """The next try saves it, and the server then still waits, with no tool that runs on its own."""
    _change(fake, manager, env={"NODE_OPTIONS": OTHER_SECRET})
    security.broken = True
    assert manager.run_server_names() == []
    assert manager._get("notes").tool_approvals == {"write": "approve"}
    # The list still has the old command, so there is nothing yet that a click could approve.
    view = _listed(manager)["notes"]
    assert view["waits_for_user"]
    assert view["plugin_revision"] is None
    with pytest.raises(McpOAuthError):
        _turn_on(manager, view)

    security.broken = False
    assert manager.run_server_names() == []
    assert manager._get("notes").waits_for_user
    assert _turn_on(manager, _listed(manager)["notes"])["enabled"]
    assert manager._imported_values(manager._get("notes")) == {"NODE_OPTIONS": OTHER_SECRET}
    assert manager._get("notes").tool_approvals == {"write": "approve"}


def test_a_late_check_of_the_old_server_says_nothing(
    fake: PluginHome, manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check that began before the update is about another server."""
    file = fake.add_claude(servers={"notes": _COMMAND}) / ".mcp.json"
    manager._sync_plugins()
    old, generation = manager._get("notes"), manager._generations.get("notes", 0)

    def probe(config: local_mcp.ServerConfig) -> local_mcp._State:
        """Update the plugin while the check runs.

        Args:
            config: The old server.

        Returns:
            Its state.
        """
        _update(fake, file, "notes", {**_COMMAND, "args": ["other"]})
        manager._sync_plugins()
        return local_mcp._State("connected", None)

    monkeypatch.setattr(manager, "_probe", probe)
    manager._probe_in_background(old, generation)

    assert manager._get("notes").args == ["other"]
    assert "notes" not in manager._states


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
