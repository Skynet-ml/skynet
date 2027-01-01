"""Tests for the import of the CLIs' MCP servers into the Mac's own list.

Every test uses a home folder under ``tmp_path`` and a fake Keychain, so no
test reads this Mac's real CLI files or secrets.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import httpx
import pytest

from ...api.errors import DomainError
from ...api.routers import local_runtime
from ...billing.mcp_oauth_client import McpOAuthError
from .. import cli_mcp_import, local_mcp
from ..keychain import SERVICE, SecretStore
from .test_keychain import FakeSecurity

SECRET = "fake-secret-value-1"
URL = "https://notes.test/mcp"
CLAUDE = ".claude.json"
CODEX = ".codex/config.toml"
COPILOT = ".copilot/mcp-config.json"
KIRO = ".kiro/settings/mcp.json"
ANTIGRAVITY = ".gemini/config/mcp_config.json"
OLD_ANTIGRAVITY = ".gemini/antigravity/mcp_config.json"
OPENCODE = ".config/opencode/opencode.json"


def _put(home: Path, name: str, data: Any) -> Path:
    """Write one CLI config file.

    Args:
        home: The fake home folder.
        name: The file's path below the home folder.
        data: The file's text, or data to write as JSON.

    Returns:
        The file.
    """
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def _servers(home: Path, name: str, servers: dict[str, Any]) -> Path:
    """Write the server table of a JSON CLI config.

    Args:
        home: The fake home folder.
        name: The file's path below the home folder.
        servers: The server table.

    Returns:
        The file.
    """
    return _put(home, name, {"mcp" if name == OPENCODE else "mcpServers": servers})


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Give an empty home folder.

    Args:
        tmp_path: The test's folder.

    Returns:
        The folder.
    """
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def security() -> FakeSecurity:
    """Give an empty fake Keychain.

    Returns:
        The Keychain.
    """
    return FakeSecurity()


def _manager(home: Path, security: FakeSecurity, environ: dict[str, str] | None = None) -> local_mcp.LocalMcpManager:
    """Build a manager that imports from the fake home, as a new start of the app does.

    Args:
        home: The fake home folder.
        security: The fake Keychain.
        environ: The app's environment.

    Returns:
        The manager; every request to a server gets a 500 answer.
    """
    state = home.parent / "state"
    return local_mcp.LocalMcpManager(
        state,
        secrets=SecretStore(state, runner=security),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        open_browser=lambda url: None,
        environ=environ or {},
        site_url="https://skynetml.test",
        cli_home=home,
    )


def _listed(manager: local_mcp.LocalMcpManager) -> dict[str, dict[str, Any]]:
    """List the servers by name, without a probe.

    Args:
        manager: The manager.

    Returns:
        The views by server name.
    """
    return {view["name"]: view for view in manager.list_servers(probe=False)}


@pytest.mark.parametrize(
    ("file", "source", "remote", "command"),
    [
        (
            CLAUDE,
            "Claude Code",
            {"type": "http", "url": URL, "headers": {"X-Key": SECRET}},
            {"command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}},
        ),
        (
            COPILOT,
            "Copilot",
            {"type": "http", "url": URL, "headers": {"X-Key": SECRET}, "tools": ["*"]},
            {"type": "local", "command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}, "tools": ["*"]},
        ),
        (
            KIRO,
            "Kiro",
            {"url": URL, "headers": {"X-Key": SECRET}},
            {"command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}},
        ),
        (
            ANTIGRAVITY,
            "Antigravity",
            {"serverUrl": URL, "headers": {"X-Key": SECRET}},
            {"command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}},
        ),
        (
            OLD_ANTIGRAVITY,
            "Antigravity",
            {"serverUrl": URL, "headers": {"X-Key": SECRET}},
            {"command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}},
        ),
        (
            OPENCODE,
            "OpenCode",
            {"type": "remote", "url": URL, "headers": {"X-Key": SECRET}},
            {"type": "local", "command": ["npx", "notes"], "environment": {"NOTES_KEY": SECRET}},
        ),
    ],
)
def test_each_json_cli_gives_a_remote_server_on_and_a_command_server_off(
    home: Path, security: FakeSecurity, file: str, source: str, remote: dict[str, Any], command: dict[str, Any]
) -> None:
    """The fields of each CLI reach the list, and the values reach the Keychain and the server's process."""
    _servers(home, file, {"Remote": remote, "Local": command})
    manager = _manager(home, security)

    views = _listed(manager)

    assert set(views) == {"remote", "local"}
    assert (views["remote"]["type"], views["remote"]["url"], views["remote"]["enabled"]) == ("http", URL, True)
    assert (views["local"]["type"], views["local"]["command"], views["local"]["args"]) == ("stdio", "npx", ["notes"])
    assert views["local"]["enabled"] is False
    assert {view["source"] for view in views.values()} == {source}
    assert views["remote"]["secret_names"] == ["X-Key"]
    assert views["local"]["secret_names"] == ["NOTES_KEY"]
    assert manager._headers(manager._get("remote")) == {"X-Key": SECRET}
    assert manager._imported_values(manager._get("local")) == {"NOTES_KEY": SECRET}


def test_codex_toml_gives_its_filters_timeouts_and_key_variables(home: Path, security: FakeSecurity) -> None:
    """The Codex file has its own names for headers, and names variables instead of values."""
    _put(
        home,
        CODEX,
        textwrap.dedent(
            f"""
            [mcp_servers.remote]
            url = "{URL}"
            bearer_token_env_var = "NOTES_TOKEN"
            http_headers = {{ "X-Key" = "{SECRET}" }}
            env_http_headers = {{ "X-Team" = "TEAM" }}
            enabled_tools = ["read"]
            disabled_tools = ["write"]
            tool_timeout_sec = 90

            [mcp_servers.local]
            command = "npx"
            args = ["notes"]
            env_vars = ["PLAIN", {{ name = "NAMED", source = "local" }}]

            [mcp_servers.off]
            url = "https://off.test/mcp"
            enabled = false
            """
        ),
    )
    manager = _manager(home, security, {"TEAM": "fake-team"})

    views = _listed(manager)

    assert set(views) == {"remote", "local", "off"}
    remote = views["remote"]
    assert (remote["enabled_tools"], remote["disabled_tools"]) == (["read"], ["write"])
    assert (remote["bearer_token_env_var"], remote["tool_timeout_sec"]) == ("NOTES_TOKEN", 90)
    assert manager._imported_values(manager._get("remote")) == {"X-Key": SECRET, "X-Team": "fake-team"}
    assert views["local"]["env"] == ["PLAIN", "NAMED"]
    assert views["off"]["enabled"] is False


def test_the_claude_and_codex_folders_can_move(home: Path, tmp_path: Path, security: FakeSecurity) -> None:
    """``CLAUDE_CONFIG_DIR`` and ``CODEX_HOME`` name the folders to read instead of the home folder."""
    _servers(home, CLAUDE, {"old": {"url": "https://old.test/mcp"}})
    _servers(tmp_path / "claude", CLAUDE, {"claude": {"type": "http", "url": "https://claude.test/mcp"}})
    _put(tmp_path / "codex", "config.toml", '[mcp_servers.codex]\nurl = "https://codex.test/mcp"\n')
    environ = {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude"), "CODEX_HOME": str(tmp_path / "codex")}

    assert set(_listed(_manager(home, security, environ))) == {"claude", "codex"}


def test_opencode_servers_can_be_one_level_deeper(home: Path, security: FakeSecurity) -> None:
    """The current OpenCode form keeps its servers in ``mcp.servers``."""
    _put(home, OPENCODE, {"mcp": {"servers": {"notes": {"type": "remote", "url": URL, "disabled": True}}}})

    assert _listed(_manager(home, security))["notes"]["enabled"] is False


@pytest.mark.parametrize(
    ("file", "fields", "allowed", "denied"),
    [
        (ANTIGRAVITY, {"enabledTools": ["read"], "disabledTools": ["write"]}, ["read"], ["write"]),
        (KIRO, {"disabledTools": ["write"]}, None, ["write"]),
        (COPILOT, {"tools": ["read"]}, ["read"], []),
        (COPILOT, {"tools": []}, [], []),
        (COPILOT, {"tools": ["*"]}, None, []),
        (ANTIGRAVITY, {"tools": {"read": {"approval": "always"}}}, None, []),
    ],
)
def test_the_tool_filter_of_each_cli_comes_along(
    home: Path, security: FakeSecurity, file: str, fields: dict[str, Any], allowed: list[str] | None, denied: list[str]
) -> None:
    """A server that a CLI limits to some tools has the same limit here."""
    _servers(home, file, {"notes": {"url": URL, **fields}})

    view = _listed(_manager(home, security))["notes"]

    assert (view["enabled"], view["enabled_tools"], view["disabled_tools"]) == (True, allowed, denied)


@pytest.mark.parametrize(
    "files",
    [
        {ANTIGRAVITY: {"mcpServers": {"notes": {"url": URL, "enabledTools": "read"}}}},
        {KIRO: {"mcpServers": {"notes": {"url": URL, "disabledTools": ["write_*"]}}}},
        {COPILOT: {"mcpServers": {"notes": {"url": URL, "tools": ["read_*"]}}}},
        {KIRO: {"mcpServers": {"notes": {"url": URL, "disabledTools": ["write", 1]}}}},
        {KIRO: {"mcpServers": {"notes": {"url": URL, "disabled": True}}}},
        {OPENCODE: {"mcp": {"notes": {"type": "remote", "url": URL}}, "tools": {"notes_*": False}}},
        {OPENCODE: {"mcp": {"notes": {"type": "remote", "url": URL}}, "permission": {"notes_write": "deny"}}},
        {OPENCODE: {"mcp": {"notes": {"type": "remote", "url": URL}}, "permission": "deny"}},
        {
            OPENCODE: {
                "mcp": {"notes": {"type": "remote", "url": URL}},
                "permissions": [{"action": "notes_*", "effect": "deny"}],
            }
        },
        {
            CLAUDE: {"mcpServers": {"notes": {"type": "http", "url": URL}}},
            ".claude/settings.json": {"permissions": {"deny": ["mcp__notes"]}},
        },
        {
            CLAUDE: {"mcpServers": {"my notes": {"type": "http", "url": URL}}},
            ".claude/settings.json": {"permissions": {"deny": ["mcp__my_notes__write"]}},
        },
        {
            CLAUDE: {"mcpServers": {"notes": {"type": "http", "url": URL}}},
            ".claude/settings.json": {"deniedMcpServers": [{"serverUrl": "https://notes.test/*"}]},
        },
        {CLAUDE: {"mcpServers": {"notes": {"type": "http", "url": URL}}}, ".claude/settings.json": "{ not json"},
    ],
)
def test_a_limit_that_cannot_come_along_leaves_the_server_off(
    home: Path, security: FakeSecurity, files: dict[str, Any]
) -> None:
    """The user turns such a server on; the import never opens tools that the CLI closed."""
    for name, data in files.items():
        _put(home, name, data)

    (view,) = _listed(_manager(home, security)).values()

    assert view["enabled"] is False


def test_a_limit_of_another_server_leaves_this_one_on(home: Path, security: FakeSecurity) -> None:
    """A rule counts only for the server that it names."""
    _servers(home, CLAUDE, {"notes": {"type": "http", "url": "https://a.test/mcp"}})
    _put(home, ".claude/settings.json", {"permissions": {"deny": ["Bash(rm *)", "mcp__notes2", "mcp__other__x"]}})
    _put(
        home,
        OPENCODE,
        {"mcp": {"wiki": {"type": "remote", "url": "https://b.test/mcp"}}, "tools": {"notes_*": False, "wiki_*": True}},
    )

    assert {name: view["enabled"] for name, view in _listed(_manager(home, security)).items()} == {
        "notes": True,
        "wiki": True,
    }


def test_references_come_from_the_environment_or_the_server_stays_out(home: Path, security: FakeSecurity) -> None:
    """A value can name a variable; a server whose variable this app does not have would fail."""
    _servers(
        home,
        CLAUDE,
        {
            "known": {"type": "http", "url": "https://a.test/mcp", "headers": {"X-Key": "Bearer ${KNOWN}"}},
            "default": {"type": "http", "url": "https://b.test/mcp", "headers": {"X-Key": "${NONE:-plain}"}},
            "missing": {"type": "http", "url": "https://c.test/mcp", "headers": {"X-Key": "${NONE}"}},
            "in-url": {"type": "http", "url": "https://d.test/${KNOWN}/mcp"},
            "dollar": {"type": "http", "url": "https://e.test/mcp", "headers": {"X-Key": "pa$KNOWN"}},
        },
    )
    _servers(
        home,
        OPENCODE,
        {
            "opencode": {"type": "remote", "url": "https://f.test/mcp", "headers": {"X-Key": "{env:KNOWN}"}},
            "from-file": {"type": "remote", "url": "https://g.test/mcp", "headers": {"X-Key": "{file:~/key}"}},
        },
    )
    manager = _manager(home, security, {"KNOWN": SECRET})

    names = set(_listed(manager))

    assert {name: manager._imported_values(manager._get(name))["X-Key"] for name in names} == {
        "known": f"Bearer {SECRET}",
        "default": "plain",
        "dollar": "pa$KNOWN",
        "opencode": SECRET,
    }


def test_values_that_are_no_text_keep_their_json_form(home: Path, security: FakeSecurity) -> None:
    """A flag stays ``true``, and an empty entry gives no variable."""
    _servers(home, CLAUDE, {"notes": {"command": "npx", "env": {"DEBUG": True, "PORT": 80, "NONE": None}}})
    manager = _manager(home, security)
    _listed(manager)

    assert manager._imported_values(manager._get("notes")) == {"DEBUG": "true", "PORT": "80"}


def test_bad_missing_and_unreadable_files_do_not_stop_the_others(
    home: Path, security: FakeSecurity, caplog: pytest.LogCaptureFixture
) -> None:
    """One bad file or server costs only itself, and no text of it goes into the log."""
    caplog.set_level(logging.DEBUG)
    _put(home, CODEX, f'[mcp_servers.broken]\nkey = "{SECRET}')
    _put(home, COPILOT, "[" * 200_000)
    kiro = _servers(home, KIRO, {"closed": {"url": "https://closed.test/mcp"}})
    kiro.parent.chmod(0)
    (home / OPENCODE).mkdir(parents=True)
    _servers(
        home,
        CLAUDE,
        {
            "bad-url": {"type": "http", "url": f"http://[{SECRET}"},
            "user-url": {"type": "http", "url": f"https://me:{SECRET}@a.test/mcp"},
            "ftp": {"type": "http", "url": "ftp://a.test/mcp"},
            "old": {"type": "sse", "url": "https://sse.test/sse"},
            "bad-time": {"type": "http", "url": "https://b.test/mcp", "startup_timeout_sec": "soon"},
            "bad-arg": {"command": "npx", "args": ["-p", {"a": 1}]},
            "empty": {},
            "text": "npx",
            "!!!": {"type": "http", "url": "https://c.test/mcp"},
        },
    )
    _servers(home, ANTIGRAVITY, {"good": {"serverUrl": URL}})
    try:
        assert set(_listed(_manager(home, security))) == {"good"}
    finally:
        kiro.parent.chmod(0o700)
    assert SECRET not in caplog.text


def test_a_server_that_did_not_fit_comes_in_after_its_correction(home: Path, security: FakeSecurity) -> None:
    """Only a server that the list took, or already had, counts as seen."""
    server = {"type": "http", "url": URL, "startup_timeout_sec": 0}
    path = _servers(home, CLAUDE, {"notes": server})
    assert _listed(_manager(home, security)) == {}

    path.write_text(json.dumps({"mcpServers": {"notes": {**server, "startup_timeout_sec": 5}}}), encoding="utf-8")

    assert set(_listed(_manager(home, security))) == {"notes"}


def test_a_secret_value_is_only_in_the_keychain(
    home: Path, security: FakeSecurity, caplog: pytest.LogCaptureFixture
) -> None:
    """No log line, view or file of the app holds a value of a variable or a header."""
    caplog.set_level(logging.DEBUG)
    _servers(
        home,
        CLAUDE,
        {
            "remote": {"type": "http", "url": URL, "headers": {"X-Key": SECRET}},
            "local": {"command": "npx", "env": {"NOTES_KEY": SECRET}},
        },
    )
    manager = _manager(home, security)

    views = manager.list_servers()

    assert len(views) == 2
    assert SECRET not in json.dumps(views)
    assert SECRET not in caplog.text
    state = [path for path in manager.store.directory.rglob("*") if path.is_file()]
    assert {path.name for path in state} >= {local_mcp.CONFIG_FILE, local_mcp.IMPORTED_FILE}
    for path in state:
        assert SECRET not in path.read_text(encoding="utf-8")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sum(SECRET in value for value in security.items.values()) == 2
    assert not any(SECRET in word for argv, _ in security.calls for word in argv)
    assert SECRET not in repr(cli_mcp_import.find_servers(home, {}))


def test_a_closed_keychain_keeps_the_server_out_until_it_opens(home: Path, security: FakeSecurity) -> None:
    """The values never go to the app's fallback file, so the server waits for the Keychain."""
    _servers(
        home,
        CLAUDE,
        {
            "secret": {"type": "http", "url": URL, "headers": {"X-Key": SECRET}},
            "open": {"type": "http", "url": "https://open.test/mcp"},
        },
    )
    security.broken = True
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"open"}
    assert not any(SECRET in path.read_text() for path in manager.store.directory.rglob("*") if path.is_file())

    security.broken = False
    assert set(_listed(manager)) == {"open", "secret"}


@pytest.mark.parametrize(
    "server",
    [
        {"type": "http", "url": "https://a.test/mcp?apiKey=abc"},
        {"type": "http", "url": "https://a.test/mcp?x=1&access_token=abc"},
        {"type": "http", "url": "https://a.test/s/0a1b2c3d4e5f60718293a4b5c6d7/mcp"},
        {"command": "npx", "args": ["notes", "--api-key", "abc"]},
        {"command": "npx", "args": ["notes", "--token=abc"]},
        {"command": "npx", "args": ["mcp-remote", "https://a.test/mcp", "--header", "Authorization: Bearer abc"]},
        {"command": "npx", "args": ["notes", "sk-abcdef123456"]},
        {"command": "docker", "args": ["run", "-e", "NOTES_PASSWORD=abc", "notes"]},
        {"command": "npx", "args": ["notes", "postgres://me:abc@db.test/notes"]},
        {"type": "http", "url": "https://a.test/mcp", "headersHelper": "print-key --token abc"},
    ],
)
def test_a_server_with_a_key_in_its_url_or_command_stays_out(
    home: Path, security: FakeSecurity, server: dict[str, Any]
) -> None:
    """The list shows and stores the URL and the command, so a key in them would leave the Keychain."""
    _servers(home, CLAUDE, {"notes": server})

    assert _listed(_manager(home, security)) == {}


@pytest.mark.parametrize(
    "server",
    [
        {"type": "http", "url": "https://a.test/mcp?project_ref=abcdefghijklmnopqrst&read_only=true"},
        {"command": "npx", "args": ["-y", "@scope/notes-server@1.2.3", "/Users/me/My-Project-2024-long-name"]},
        {"command": "docker", "args": ["run", "-i", "--rm", "-e", "NOTES_TOKEN", "notes:latest"]},
        {"command": "uvx", "args": ["tokenizer", "keyboard"]},
    ],
)
def test_a_plain_url_or_command_comes_in(home: Path, security: FakeSecurity, server: dict[str, Any]) -> None:
    """An option, a path, a package name or the name of a variable is no key."""
    _servers(home, CLAUDE, {"notes": server})

    assert set(_listed(_manager(home, security))) == {"notes"}


def test_the_import_starts_no_command(home: Path, tmp_path: Path, security: FakeSecurity) -> None:
    """A command server and a header helper wait until the user turns the server on."""
    mark = tmp_path / "started"
    code = f"open({str(mark)!r}, 'w').close()"
    _servers(
        home,
        CLAUDE,
        {
            "local": {"command": sys.executable, "args": ["-c", code], "enabled": True},
            "helper": {"type": "http", "url": URL, "headersHelper": f"touch {mark}"},
        },
    )
    manager = _manager(home, security)

    views = {view["name"]: view for view in manager.list_servers()}

    assert {name: view["enabled"] for name, view in views.items()} == {"local": False, "helper": False}
    assert manager.run_server_names() == []
    assert not mark.exists()

    manager.update_server("helper", {"enabled": True})
    manager.list_servers()
    assert mark.exists()


def test_a_removed_server_stays_away_and_its_values_go(home: Path, security: FakeSecurity) -> None:
    """The next start, and a change of the CLI's file, do not bring the server back."""
    server = {"type": "http", "url": URL, "headers": {"X-Key": SECRET}}
    path = _servers(home, CLAUDE, {"notes": server})
    manager = _manager(home, security)
    assert set(_listed(manager)) == {"notes"}

    manager.remove_server("notes")

    assert security.items == {}
    assert _listed(manager) == {}
    assert _listed(_manager(home, security)) == {}
    path.write_text(
        json.dumps(
            {"mcpServers": {"notes": {**server, "x": 1}, "new": {"type": "http", "url": "https://new.test/mcp"}}}
        ),
        encoding="utf-8",
    )
    assert set(_listed(_manager(home, security))) == {"new"}


def test_a_server_the_user_turned_off_or_changed_stays_so(home: Path, security: FakeSecurity) -> None:
    """The import never writes over a server that the list has."""
    path = _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("notes", {"enabled": False, "disabled_tools": ["write"]})

    path.write_text(json.dumps({"mcpServers": {"notes": {"type": "http", "url": URL, "x": 1}}}), encoding="utf-8")
    view = _listed(_manager(home, security))["notes"]

    assert (view["enabled"], view["disabled_tools"]) == (False, ["write"])


def test_one_server_in_two_clis_comes_in_once(home: Path, security: FakeSecurity) -> None:
    """The first CLI wins, whatever name the second one gives the server; a taken name waits for its turn."""
    _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}})
    _servers(home, KIRO, {"my-notes": {"url": f"{URL}/"}, "NOTES": {"url": "https://other.test/mcp"}})
    manager = _manager(home, security)

    assert {name: view["source"] for name, view in _listed(manager).items()} == {"notes": "Claude Code"}

    manager.remove_server("notes")
    for start in (manager, _manager(home, security)):
        assert {name: view["url"] for name, view in _listed(start).items()} == {"notes": "https://other.test/mcp"}


@pytest.mark.parametrize(
    ("work", "personal"),
    [
        (
            {"type": "http", "url": URL, "headers": {"X-Key": "fake-work"}},
            {"type": "http", "url": URL, "headers": {"X-Key": "fake-home"}},
        ),
        (
            {"command": "npx", "args": ["pg"], "env": {"PG": "fake-work"}},
            {"command": "npx", "args": ["pg"], "env": {"PG": "fake-home"}},
        ),
        (
            {"type": "http", "url": URL, "bearer_token_env_var": "WORK"},
            {"type": "http", "url": URL, "bearer_token_env_var": "HOME_KEY"},
        ),
    ],
)
def test_two_accounts_on_one_server_both_come_in(
    home: Path, security: FakeSecurity, work: dict[str, Any], personal: dict[str, Any]
) -> None:
    """Only the same server with the same account is a duplicate."""
    _servers(home, CLAUDE, {"work": work, "home": personal})
    _servers(home, KIRO, {"copy": work})
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"work", "home"}
    values = [manager._imported_values(manager._get(name)) for name in ("work", "home")]
    assert [list(value.values()) for value in values] in ([["fake-work"], ["fake-home"]], [[], []])


REMOTE = {"type": "http", "url": URL, "headers": {"X-Key": "fake-old"}}
LOCAL = {"command": "npx", "args": ["notes@1"], "env": {"NOTES_KEY": "fake-old"}}
CHANGES = [
    (REMOTE, {**REMOTE, "headers": {"X-Key": "fake-new"}}),
    (REMOTE, {**REMOTE, "headers": {"X-Other": "fake-new"}}),
    (REMOTE, {**REMOTE, "headers": {}}),
    (REMOTE, {**REMOTE, "url": "https://moved.test/mcp"}),
    (REMOTE, LOCAL),
    (LOCAL, {**LOCAL, "env": {"NOTES_KEY": "fake-new"}}),
    (LOCAL, {**LOCAL, "args": ["notes@2"]}),
    (LOCAL, {**LOCAL, "args": ["notes@2"], "env": {"NOTES_KEY": "fake-new"}}),
]


@pytest.mark.parametrize(("old", "new"), CHANGES)
@pytest.mark.parametrize("restart", [False, True])
def test_a_change_in_the_cli_does_not_bring_a_removed_server_back(
    home: Path, security: FakeSecurity, old: dict[str, Any], new: dict[str, Any], restart: bool
) -> None:
    """A server keeps its identity when its key, URL or command changes."""
    path = _servers(home, CLAUDE, {"notes": old})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("notes")

    path.write_text(json.dumps({"mcpServers": {"notes": new}}) + "  ", encoding="utf-8")

    assert _listed(_manager(home, security) if restart else manager) == {}
    assert security.items == {}


@pytest.mark.parametrize(("old", "new"), CHANGES)
@pytest.mark.parametrize("restart", [False, True])
def test_a_listed_server_follows_its_cli(
    home: Path, security: FakeSecurity, old: dict[str, Any], new: dict[str, Any], restart: bool
) -> None:
    """New values and a new place come along and the limits stay, but a new host or command starts with no grant."""
    path = _servers(home, CLAUDE, {"notes": old})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("notes", {"enabled": True, "disabled_tools": ["write"], "tool_approvals": {"read": "auto"}})

    path.write_text(json.dumps({"mcpServers": {"notes": new}}) + "  ", encoding="utf-8")
    manager = _manager(home, security) if restart else manager
    view = _listed(manager)["notes"]

    values = new.get("headers") or new.get("env") or {}
    assert (view["url"], view["command"], view["args"]) == (new.get("url"), new.get("command"), new.get("args", []))
    same_place = all(new.get(field) == old.get(field) for field in ("url", "command", "args"))
    assert view["enabled"] is same_place
    assert (view["disabled_tools"], view["tool_approvals"]) == (["write"], {"read": "auto"} if same_place else {})
    assert (view["source"], view["secret_names"]) == ("Claude Code", list(values))
    assert manager._imported_values(manager._get("notes")) == values
    assert len(security.items) == bool(values)


@pytest.mark.parametrize(
    ("old", "edit"),
    [(REMOTE, {"url": "https://mine.test/mcp"}), (LOCAL, {"args": ["mine"]}), (REMOTE, {"enabled": False})],
)
def test_an_edit_by_the_user_wins_over_a_change_in_the_cli(
    home: Path, security: FakeSecurity, old: dict[str, Any], edit: dict[str, Any]
) -> None:
    """A server with another place is the user's own; its values never go there, and it can still be removed."""
    path = _servers(home, CLAUDE, {"notes": old})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("notes", edit)

    key = "headers" if "url" in old else "env"
    path.write_text(json.dumps({"mcpServers": {"notes": {**old, key: {"K": "fake-new"}}}}), encoding="utf-8")
    view = _listed(manager)["notes"]

    assert {name: view[name] for name in edit} == edit
    assert view["secret_names"] == (["K"] if "enabled" in edit else [])
    manager.remove_server("notes")
    assert _listed(manager) == {}
    assert security.items == {}


def test_a_new_value_waits_for_a_closed_keychain(home: Path, security: FakeSecurity) -> None:
    """The next list tries again."""
    path = _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    path.write_text(
        json.dumps({"mcpServers": {"notes": {**REMOTE, "headers": {"X-Key": "fake-new-value"}}}}), encoding="utf-8"
    )

    security.broken = True
    _listed(manager)
    security.broken = False
    _listed(manager)

    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-new-value"}


def test_the_record_holds_names_only(home: Path, security: FakeSecurity) -> None:
    """No part of a URL, a command or a value is in the record, also not as a hash."""
    _servers(home, CLAUDE, {"notes": REMOTE, "local": LOCAL})
    manager = _manager(home, security)
    _listed(manager)

    record = manager.store.directory / local_mcp.IMPORTED_FILE
    assert json.loads(record.read_text(encoding="utf-8")) == ["Claude Code:local", "Claude Code:notes"]


def test_opencode_files_can_have_comments(home: Path, security: FakeSecurity) -> None:
    """Both files count, a text with comment marks stays whole, and a limit in one holds for the other."""
    folder = ".config/opencode/"
    _put(
        home,
        folder + "opencode.jsonc",
        """{
          // My servers
          "mcp": {
            "one": {"type": "remote", "url": "https://one.test/mcp", /* key */ "headers": {"X-K": "a//b /*c*/ ,}"},},
          },
          "tools": {"two_*": false},
        }""",
    )
    _servers(home, OPENCODE, {"two": {"type": "remote", "url": "https://two.test/mcp"}})
    manager = _manager(home, security)

    assert {name: view["enabled"] for name, view in _listed(manager).items()} == {"one": True, "two": False}
    assert manager._imported_values(manager._get("one")) == {"X-K": "a//b /*c*/ ,}"}


def test_a_server_that_the_user_added_by_hand_wins(home: Path, security: FakeSecurity) -> None:
    """The same address under another name is the same server, also after its removal."""
    manager = _manager(home, security)
    manager.add_server({"name": "mine", "type": "http", "url": URL})
    _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}})

    assert set(_listed(manager)) == {"mine"}
    manager.remove_server("mine")
    assert _listed(_manager(home, security)) == {}


def test_two_imports_at_once_add_each_server_once(home: Path, security: FakeSecurity) -> None:
    """The API and the worker can both read the files at the same time."""
    _servers(home, CLAUDE, {f"notes-{i}": {"type": "http", "url": f"https://n{i}.test/mcp"} for i in range(5)})
    managers = [_manager(home, security) for _ in range(4)]

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        lists = list(pool.map(lambda manager: sorted(_listed(manager)), managers))

    assert lists == [[f"notes-{i}" for i in range(5)]] * 4
    assert len(managers[0].store.read()) == 5


def test_a_changed_place_does_not_get_the_values(home: Path, security: FakeSecurity) -> None:
    """The values belong to one URL or one full command line; the edited server says it has none."""
    _servers(
        home,
        CLAUDE,
        {
            "remote": {"type": "http", "url": URL, "headers": {"X-Key": SECRET}},
            "local": {"command": "npx", "args": ["notes"], "env": {"NOTES_KEY": SECRET}},
        },
    )
    manager = _manager(home, security)
    _listed(manager)

    remote = manager.update_server("remote", {"url": "https://other.test/mcp"})
    local = manager.update_server("local", {"args": ["other"]})

    assert (remote["secret_names"], local["secret_names"]) == ([], [])
    assert manager._imported_values(manager._get("remote")) == {}
    assert manager._imported_values(manager._get("local")) == {}
    assert security.items == {}


def test_a_failed_record_write_keeps_the_old_record(
    home: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is replaced in one step, so a stop in the middle brings no removed server back."""
    path = _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("notes")
    record = manager.store.directory / local_mcp.IMPORTED_FILE
    before = record.read_text(encoding="utf-8")

    def stop(fd: int) -> None:
        """Stop the write before the new file takes the old one's place.

        Args:
            fd: The file.

        Raises:
            OSError: Always.
        """
        raise OSError("disk")

    path.write_text(json.dumps({"mcpServers": {"new": {"type": "http", "url": "https://n.test/mcp"}}}))
    monkeypatch.setattr(local_mcp.os, "fsync", stop)
    assert _listed(_manager(home, security)) == {}

    assert record.read_text(encoding="utf-8") == before


def test_only_the_mac_app_reads_the_cli_files(
    home: Path, security: FakeSecurity, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager with no home imports nothing, and the app's own manager reads the user's home.

    With the engine in WSL the chats use other CLIs, so the app's manager has no home either.
    """
    _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}})
    manager = _manager(home, security)
    manager.cli_home = None
    assert _listed(manager) == {}

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(local_mcp, "_manager", None)
    monkeypatch.setattr(local_mcp.settings, "local_state_dir", tmp_path / "app-state")
    assert local_mcp.get_manager().cli_home == home

    monkeypatch.setattr(local_mcp, "_manager", None)
    monkeypatch.setattr(local_mcp.settings, "engine_wsl_distro", "Ubuntu")
    assert local_mcp.get_manager().cli_home is None
    assert _listed(local_mcp.get_manager()) == {}

    monkeypatch.setattr(local_runtime.settings, "local_mode", False)
    with pytest.raises(DomainError) as refused:
        local_runtime.require_local_mode()
    assert refused.value.code == "local.not_available"


@pytest.mark.parametrize(
    "url", ["http://[", "https://a.test:84430/mcp", "https://a.test:0/mcp", "https://xn--\u00e9.test"]
)
def test_a_bad_url_is_a_refused_request(home: Path, security: FakeSecurity, url: str) -> None:
    """A URL that no request can go to gives the normal error, not a server error."""
    with pytest.raises(McpOAuthError) as refused:
        _manager(home, security).add_server({"name": "bad", "type": "http", "url": url})
    assert refused.value.code == "mcp_connection.invalid_url"


# The state that the import's first version (commit 5cf5820f4) left, written by the code of that commit with a fake
# home and a fake Keychain. "servers" is the Claude Code table it read. After the import the user removed, turned
# off, turned on or edited the servers as their names say; the "changed" ones change in the CLI before the update.
FIRST_VERSION = json.loads((Path(__file__).parent / "mcp_state_5cf5820f4.json").read_text(encoding="utf-8"))


def _first_version(home: Path, security: FakeSecurity) -> tuple[Path, dict[str, Any]]:
    """Put the state of the import's first version in place.

    Args:
        home: The fake home folder.
        security: The fake Keychain.

    Returns:
        The CLI's file and its server table.
    """
    state = home.parent / "state"
    state.mkdir()
    for name, data in FIRST_VERSION["state"].items():
        (state / name).write_text(json.dumps(data), encoding="utf-8")
    security.items.update({(SERVICE, account): value for account, value in FIRST_VERSION["keychain"].items()})
    servers = json.loads(json.dumps(FIRST_VERSION["servers"]))
    return _servers(home, CLAUDE, servers), servers


def _files(home: Path) -> dict[str, str]:
    """Read the list and the record.

    Args:
        home: The fake home folder.

    Returns:
        The texts by file name.
    """
    return {
        name: (home.parent / "state" / name).read_text(encoding="utf-8")
        for name in (local_mcp.CONFIG_FILE, local_mcp.IMPORTED_FILE)
    }


def test_the_update_keeps_what_the_user_did_in_the_first_version(home: Path, security: FakeSecurity) -> None:
    """Removed stays removed, off stays off, an edit stays, and a change in the CLI arrives; a second run is still."""
    path, servers = _first_version(home, security)
    servers["changed-http"] |= {"url": "https://moved.test/mcp", "headers": {"X-Key": "fake-new"}}
    servers["changed-command"] |= {"args": ["moved"], "env": {"NOTES_KEY": "fake-new"}}
    _servers(home, CLAUDE, servers)

    manager = _manager(home, security)
    views = _listed(manager)

    assert {name: (view["url"] or view["args"][0], view["enabled"]) for name, view in views.items()} == {
        "off-http": ("https://off-http.test/mcp", False),
        "off-command": ("off-command", False),
        "on-http": ("https://on-http.test/mcp", True),
        "on-command": ("on-command", True),
        # The user turned on another host and another command than these.
        "changed-http": ("https://moved.test/mcp", False),
        "changed-command": ("moved", False),
        "edited-http": ("https://mine.test/mcp", True),
        "edited-command": ("mine", False),
        # The first version never took this one. It can also be a removed server with a new URL, so it waits.
        "second-account": ("https://on-http.test/mcp", False),
    }
    values = {name: list(manager._imported_values(manager._get(name)).values()) for name in views}
    assert values == {
        **{name: [f"fake-{name}"] for name in ("off-http", "off-command", "on-http", "on-command")},
        **{name: ["fake-new"] for name in ("changed-http", "changed-command")},
        **{name: [] for name in ("edited-http", "edited-command", "second-account")},
    }
    assert {views[name]["source"] for name in ("edited-http", "edited-command", "second-account")} == {None}
    # The Keychain has one item for each server with a value, and none of an old place or an old account name.
    assert len(security.items) == 6
    old_accounts = {manager._first_values_account(server) for server in manager.store.read() if server.command}
    assert not old_accounts & {account for _, account in security.items}

    before = (_files(home), dict(security.items))
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert _listed(_manager(home, security)) == views
    assert (_files(home), security.items) == before

    for name in views:
        manager.remove_server(name)
    assert security.items == {}
    assert _listed(_manager(home, security)) == {}


def test_a_server_removed_in_the_first_version_stays_away_when_its_entry_was_bad(
    home: Path, security: FakeSecurity
) -> None:
    """The old record counts for as long as it takes until the CLI's file is good again."""
    path, servers = _first_version(home, security)
    path.write_text("{", encoding="utf-8")
    before = set(_listed(_manager(home, security)))

    _servers(home, CLAUDE, servers)

    assert set(_listed(_manager(home, security))) == before | {"second-account"}


def test_a_command_server_of_the_first_version_keeps_its_values_without_its_cli(
    home: Path, security: FakeSecurity
) -> None:
    """The old Keychain name of a command server's values still works, and the item goes with the server."""
    path, _ = _first_version(home, security)
    path.unlink()
    manager = _manager(home, security)
    _listed(manager)

    assert manager._imported_values(manager._get("on-command")) == {"NOTES_KEY": "fake-on-command"}
    manager.update_server("off-command", {"args": ["mine"]})
    assert manager._imported_values(manager._get("off-command")) == {}
    manager.remove_server("on-command")
    assert not any("on-command" in value or "off-command" in value for value in security.items.values())


@pytest.mark.parametrize("cli", ["gone", "broken", "without it"])
def test_a_command_edited_in_the_first_version_gets_no_values(home: Path, security: FakeSecurity, cli: str) -> None:
    """The old Keychain name does not hold the arguments, so the record tells that the user changed them."""
    path, servers = _first_version(home, security)
    if cli == "gone":
        path.unlink()
    elif cli == "broken":
        path.write_text("{", encoding="utf-8")
    else:
        _servers(home, CLAUDE, {name: server for name, server in servers.items() if not name.startswith("edited")})
    manager = _manager(home, security)

    # A chat can start the server before the first list.
    assert manager._imported_values(manager._get("edited-command")) == {}
    assert manager._imported_values(manager._get("on-command")) == {"NOTES_KEY": "fake-on-command"}
    views = _listed(manager)

    for name in ("edited-command", "edited-http"):
        assert (views[name]["source"], views[name]["secret_names"]) == (None, [])
    assert not any("edited" in value for value in security.items.values())
    assert manager._imported_values(manager._get("on-command")) == {"NOTES_KEY": "fake-on-command"}

    _servers(home, CLAUDE, {**servers, "edited-command": {**servers["edited-command"], "args": ["moved"]}})
    assert _listed(_manager(home, security))["edited-command"]["args"] == ["mine"]
    _manager(home, security).remove_server("edited-command")
    assert "edited-command" not in _listed(_manager(home, security))


def test_a_server_of_the_first_version_follows_a_new_name_and_then_a_new_url(
    home: Path, security: FakeSecurity
) -> None:
    """A change that came from the CLI is no edit by the user."""
    _, servers = _first_version(home, security)
    entry = servers.pop("on-http")
    for url in (entry["url"], "https://moved.test/mcp", "https://again.test/mcp"):
        _servers(home, CLAUDE, {**servers, "uno": {**entry, "url": url}})
        for _ in range(2):
            manager = _manager(home, security)
            view = _listed(manager)["on-http"]
            assert (view["url"], view["source"]) == (url, "Claude Code")
            assert manager._imported_values(manager._get("on-http")) == {"X-Key": "fake-on-http"}


def test_an_unreadable_record_gives_no_old_values(home: Path, security: FakeSecurity) -> None:
    """Without the record no one knows whether the user changed the arguments."""
    _first_version(home, security)
    (home.parent / "state" / local_mcp.IMPORTED_FILE).write_text("{", encoding="utf-8")
    manager = _manager(home, security)
    assert manager._imported_values(manager._get("on-command")) == {}


@pytest.mark.parametrize("text", ['["Claude', "", "{}", "null", '{"Claude Code:notes": 1}', "[1]", b"\xff"])
def test_an_unreadable_record_brings_nothing_back(home: Path, security: FakeSecurity, text: str | bytes) -> None:
    """Without the record no one knows what the user removed, so no server comes in and the file stays."""
    _servers(home, CLAUDE, {"notes": REMOTE, "stays": {"type": "http", "url": "https://stays.test/mcp"}})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("notes")
    record = manager.store.directory / local_mcp.IMPORTED_FILE
    content = text if isinstance(text, bytes) else text.encode()
    record.write_bytes(content)

    assert set(_listed(manager)) == set(_listed(_manager(home, security))) == {"stays"}
    assert record.read_bytes() == content


BAD_REMOTE = [
    ("url", 5),
    ("url", ["https://bad.test/mcp"]),
    ("type", 5),
    ("headers", "X-Key: 1"),
    ("headers", ["X-Key"]),
    ("enabled", "no"),
    ("disabled", "yes"),
    ("startup_timeout_sec", "soon"),
    ("startup_timeout_sec", True),
    ("tool_timeout_sec", []),
]
BAD_LOCAL = [
    ("command", 5),
    ("command", {"npx": 1}),
    ("command", []),
    ("command", ["npx", 5]),
    ("args", 5),
    ("args", True),
    ("args", "-y pkg"),
    ("args", {"-y": 1}),
    ("args", ["-y", 5]),
    ("env", "A=1"),
    ("env", ["A=1"]),
    ("env", 5),
    ("cwd", 5),
    ("cwd", ["/tmp"]),
]
BAD_JSON = [
    *[(name, value, "remote") for name, value in BAD_REMOTE],
    *[(name, value, "local") for name, value in BAD_LOCAL],
    ("headersHelper", 5, "remote"),
    ("headersHelper", ["get-key"], "remote"),
    ("httpUrl", 5, "remote"),
    ("serverUrl", 5, "remote"),
    ("environment", "A=1", "local"),
]
GOOD = {"remote": {"url": "https://bad.test/mcp"}, "local": {"command": "npx", "args": ["bad"]}}


@pytest.mark.parametrize("file", [CLAUDE, COPILOT, KIRO, ANTIGRAVITY, OLD_ANTIGRAVITY, OPENCODE])
def test_a_bad_entry_skips_only_itself_in_json(home: Path, security: FakeSecurity, file: str) -> None:
    """A field of a wrong type keeps its own server out, and neither its neighbours nor the other CLIs."""
    bad = {f"bad-{i}": {**GOOD[kind], name: value} for i, (name, value, kind) in enumerate(BAD_JSON)}
    entries = {f"entry-{i}": entry for i, entry in enumerate([None, 5, "npx", ["npx"], True, {}])}
    _servers(home, file, {**bad, **entries, "good": {"url": URL}})
    _put(home, CODEX, '[mcp_servers.other]\nurl = "https://other.test/mcp"\n')

    assert set(_listed(_manager(home, security))) == {"good", "other"}


@pytest.mark.parametrize(
    "line",
    [
        "url = 5",
        'url = ["https://bad.test/mcp"]',
        'url = "https://bad.test/mcp"\nhttp_headers = "X-Key"',
        'url = "https://bad.test/mcp"\nenv_http_headers = ["X-Key"]',
        'url = "https://bad.test/mcp"\nbearer_token_env_var = 5',
        'url = "https://bad.test/mcp"\nstartup_timeout_sec = 2026-01-01',
        'url = "https://bad.test/mcp"\nenabled = 0',
        "command = 5",
        'command = "npx"\nargs = 5',
        'command = "npx"\nargs = "-y pkg"',
        'command = "npx"\nargs = [2026-01-01]',
        'command = "npx"\nenv_vars = "A"',
        'command = "npx"\nenv = "A"',
        'command = "npx"\nenv = { SINCE = 2026-01-01 }',
        'command = "npx"\ncwd = 2026-01-01',
    ],
)
def test_a_bad_entry_skips_only_itself_in_toml(
    home: Path, security: FakeSecurity, caplog: pytest.LogCaptureFixture, line: str
) -> None:
    """The same for Codex, whose format also has dates."""
    caplog.set_level(logging.INFO)
    _put(home, CODEX, f'[mcp_servers.bad]\n{line}\n\n[mcp_servers.good]\nurl = "{URL}"\n')
    _servers(home, CLAUDE, {"other": {"type": "http", "url": "https://other.test/mcp"}})

    assert set(_listed(_manager(home, security))) == {"good", "other"}
    assert "An MCP server of Codex" in caplog.text


@pytest.mark.parametrize("file", [CLAUDE, CODEX, COPILOT, KIRO, ANTIGRAVITY, OLD_ANTIGRAVITY, OPENCODE])
@pytest.mark.parametrize("text", ["{", "[]", "= 5", '{"mcpServers": 5, "mcp": 5}', "mcp_servers = 5"])
def test_a_broken_file_skips_only_itself(home: Path, security: FakeSecurity, file: str, text: str) -> None:
    """The servers of the other CLIs come in, and those of the broken file that are listed stay."""
    _put(home, CODEX, f'[mcp_servers.listed]\nurl = "{URL}"\n') if file == CODEX else _servers(
        home, file, {"listed": {"url": URL}}
    )
    before = _listed(_manager(home, security))["listed"]
    _put(home, file, text)
    other = KIRO if file == CLAUDE else CLAUDE
    _servers(home, other, {"other": {"url": "https://other.test/mcp"}, "listed-too": {"url": URL}})

    views = _listed(_manager(home, security))

    assert set(views) == {"listed", "other"}
    assert views["listed"] == before


@pytest.mark.parametrize("bad", [{"command": "npx", "args": 5}, None, {"url": 5}])
def test_a_bad_entry_does_not_count_as_gone(home: Path, security: FakeSecurity, bad: Any) -> None:
    """A listed server whose entry turns bad does not follow another entry, and follows its own again after a fix."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    _listed(_manager(home, security))

    other = {**REMOTE, "headers": {"X-Key": "fake-other"}}
    _servers(home, CLAUDE, {"notes": bad, "other": other})
    manager = _manager(home, security)
    assert set(_listed(manager)) == {"notes", "other"}
    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-old"}

    _servers(home, CLAUDE, {"notes": {**REMOTE, "headers": {"X-Key": "fake-new"}}, "other": other})
    manager = _manager(home, security)
    _listed(manager)
    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-new"}
    assert manager._imported_values(manager._get("other")) == {"X-Key": "fake-other"}


def test_a_broken_second_file_does_not_make_a_server_gone(home: Path, security: FakeSecurity) -> None:
    """A CLI with two server files hides a server while one of them cannot be read."""
    listed = {"serverUrl": URL, "headers": {"X-Key": "fake-old"}}
    path = _servers(home, OLD_ANTIGRAVITY, {"notes": listed})
    _listed(_manager(home, security))

    path.write_text("{", encoding="utf-8")
    _servers(home, ANTIGRAVITY, {"other": {**listed, "headers": {"X-Key": "fake-other"}}})
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"notes", "other"}
    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-old"}


@pytest.mark.parametrize("listed", [REMOTE, LOCAL])
def test_a_renamed_server_gets_its_new_key(home: Path, security: FakeSecurity, listed: dict[str, Any]) -> None:
    """A listed server keeps its name and settings here, and follows its new name in the CLI, also back again."""
    key = "headers" if "url" in listed else "env"
    place = {name: value for name, value in listed.items() if name != key}
    _servers(home, CLAUDE, {"one": listed, "else": {"type": "http", "url": "https://else.test/mcp"}})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"enabled": False, "tool_approvals": {"read": "approve"}})

    steps = [("uno", "fake-second"), ("uno", "fake-third"), ("one", "fake-fourth"), ("eins", "fake-fifth")]
    for name, value in steps:
        old = manager._imported_values(manager._get("one"))
        _servers(home, CLAUDE, {name: {**place, key: old}})
        assert set(_listed(_manager(home, security))) == {"one", "else"}
        _servers(home, CLAUDE, {name: {**place, key: {"K": value}}})
        manager = _manager(home, security)
        view = _listed(manager)["one"]
        assert set(_listed(manager)) == {"one", "else"}
        assert manager._imported_values(manager._get("one")) == {"K": value}
        assert (view["enabled"], view["tool_approvals"]) == (False, {"read": "approve"})

    manager.remove_server("one")
    assert security.items == {}
    assert set(_listed(_manager(home, security))) == {"else"}


@pytest.mark.parametrize("listed", [REMOTE, LOCAL])
def test_a_new_name_with_another_key_is_a_separate_server_that_is_off(
    home: Path, security: FakeSecurity, listed: dict[str, Any]
) -> None:
    """Another account gets no setting of the listed server, and waits for the user."""
    key = "headers" if "url" in listed else "env"
    _servers(home, CLAUDE, {"one": listed})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"enabled": True, "tool_approvals": {"write": "auto"}})

    _servers(home, CLAUDE, {"uno": {**listed, key: {"K": "fake-other"}}})
    manager = _manager(home, security)
    views = _listed(manager)

    assert {name: (view["enabled"], view["tool_approvals"]) for name, view in views.items()} == {
        "one": (True, {"write": "auto"}),
        "uno": (False, {}),
    }
    assert manager._imported_values(manager._get("one")) == listed[key]
    assert manager._imported_values(manager._get("uno")) == {"K": "fake-other"}
    manager.update_server("uno", {"enabled": True})
    assert _listed(_manager(home, security))["uno"]["enabled"] is True


@pytest.mark.parametrize(
    ("entry", "choice", "expected"),
    [
        ({"disabled": True}, {}, (False, None, [])),
        ({}, {"enabled": False}, (False, None, [])),
        ({"enabledTools": ["read"]}, {}, (True, ["read"], [])),
        ({}, {"enabled_tools": ["read"]}, (True, ["read"], [])),
        ({"enabledTools": ["read", "list"]}, {"enabled_tools": ["write", "read"]}, (True, ["read"], [])),
        ({"enabledTools": ["read"]}, {"enabled_tools": ["write"]}, (True, [], [])),
        ({"disabledTools": ["write"]}, {"disabled_tools": ["drop"]}, (True, None, ["drop", "write"])),
    ],
)
def test_a_new_name_takes_the_stricter_side(
    home: Path, security: FakeSecurity, entry: dict[str, Any], choice: dict[str, Any], expected: tuple[Any, ...]
) -> None:
    """A rename turns nothing on that the CLI's entry or the user has off; the user can still do so later."""
    _servers(home, KIRO, {"one": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"tool_approvals": {"read": "auto"}, **choice})

    _servers(home, KIRO, {"uno": {**REMOTE, **entry}})
    view = _listed(_manager(home, security))["one"]

    assert (view["enabled"], view["enabled_tools"], view["disabled_tools"]) == expected
    assert view["tool_approvals"] == {"read": "auto"}
    loose = {"enabled": True, "enabled_tools": None, "disabled_tools": []}
    manager.update_server("one", loose)
    view = _listed(_manager(home, security))["one"]
    assert {name: view[name] for name in loose} == loose


def test_a_copy_beside_the_listed_entry_is_no_new_name(home: Path, security: FakeSecurity) -> None:
    """The listed server still follows its own entry, and the limits of the copy do not touch it."""
    _servers(home, KIRO, {"one": REMOTE})
    _listed(_manager(home, security))
    copy = {**REMOTE, "disabled": True}

    _servers(home, KIRO, {"copy": copy, "one": REMOTE})
    [view] = _listed(_manager(home, security)).values()

    assert (view["name"], view["enabled"], view["cli_name"]) == ("one", True, None)


def test_the_first_name_with_another_key_waits_for_the_user(home: Path, security: FakeSecurity) -> None:
    """The listed name is taken, so the entry goes there: off, and with no tool that runs unasked."""
    for name in ("one", "uno"):
        _servers(home, CLAUDE, {name: REMOTE})
        _listed(_manager(home, security))
    manager = _manager(home, security)
    manager.update_server("one", {"tool_approvals": {"write": "auto", "read": "prompt"}})

    _servers(home, CLAUDE, {"one": {**REMOTE, "headers": {"X-Key": "fake-other"}}})
    manager = _manager(home, security)
    [view] = _listed(manager).values()

    assert (view["name"], view["enabled"], view["tool_approvals"]) == ("one", False, {"read": "prompt"})
    assert manager._imported_values(manager._get("one")) == {"X-Key": "fake-other"}


def test_a_server_renamed_before_the_update_stays_off(home: Path, security: FakeSecurity) -> None:
    """A server that was off in the first version does not come on under a new name with a new key."""
    _, servers = _first_version(home, security)
    servers["uno"] = {**servers.pop("off-http"), "headers": {"X-Key": "fake-new"}}
    _servers(home, CLAUDE, servers)
    manager = _manager(home, security)
    views = _listed(manager)

    assert (views["off-http"]["enabled"], views["uno"]["enabled"]) == (False, False)
    assert manager._imported_values(manager._get("off-http")) == {"X-Key": "fake-off-http"}
    assert manager._imported_values(manager._get("uno")) == {}


@pytest.mark.parametrize("back", ["one", "eins"])
def test_a_server_follows_its_last_name_in_the_cli(home: Path, security: FakeSecurity, back: str) -> None:
    """Each new name in the CLI is kept, so a later change of the URL still arrives."""
    for name in ("one", "uno", back):
        _servers(home, CLAUDE, {name: REMOTE})
        _listed(_manager(home, security))

    _servers(home, CLAUDE, {back: {**REMOTE, "url": "https://moved.test/mcp"}})
    views = _listed(_manager(home, security))

    assert {name: view["url"] for name, view in views.items()} == {"one": "https://moved.test/mcp"}


def test_a_removed_account_gives_its_key_to_no_other_server(home: Path, security: FakeSecurity) -> None:
    """The last entry on a URL is no new name when the user removed that server here."""
    other = {**REMOTE, "headers": {"X-Key": "fake-removed"}}
    _servers(home, CLAUDE, {"one": REMOTE, "two": other})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("two")

    _servers(home, CLAUDE, {"two": other})
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"one"}
    assert manager._imported_values(manager._get("one")) == {"X-Key": "fake-old"}


def test_a_server_removed_in_the_first_version_stays_away_beside_the_users_own(
    home: Path, security: FakeSecurity
) -> None:
    """The user's own server at the same URL does not bring the removed one back."""
    _first_version(home, security)
    _manager(home, security, None).add_server({"name": "mine", "type": "http", "url": "https://removed-http.test/mcp"})

    views = _listed(_manager(home, security))

    assert "mine" in views
    assert "removed-http" not in views


def test_another_account_is_no_new_name(home: Path, security: FakeSecurity) -> None:
    """A listed server that is still in the CLI, or that one of two entries can be, takes no other key."""
    _servers(home, CLAUDE, {"one": REMOTE})
    _listed(_manager(home, security))
    entries = {name: {**REMOTE, "headers": {"X-Key": f"fake-{name}"}} for name in ("two", "three")}

    _servers(home, CLAUDE, {"one": REMOTE, "two": entries["two"]})
    _listed(_manager(home, security))
    _servers(home, CLAUDE, entries)
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"one", "two", "three"}
    assert [manager._imported_values(manager._get(name))["X-Key"] for name in ("one", "two", "three")] == [
        "fake-old",
        "fake-two",
        "fake-three",
    ]


def test_an_edited_server_does_not_take_a_new_name(home: Path, security: FakeSecurity) -> None:
    """The user's own server follows no entry of the CLI."""
    _servers(home, CLAUDE, {"one": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"url": "https://mine.test/mcp"})

    _servers(home, CLAUDE, {"uno": {"type": "http", "url": "https://mine.test/mcp", "headers": {"X-Key": "fake-new"}}})
    manager = _manager(home, security)

    assert set(_listed(manager)) == {"one", "uno"}
    assert manager._imported_values(manager._get("one")) == {}


def test_an_edit_during_the_import_wins(home: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user can edit a server between the read of the CLI's file and the write of the list."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": "https://moved.test/mcp"}})
    save = manager._save_imported

    def edit_first(config: local_mcp.ServerConfig, values: dict[str, str]) -> bool:
        """Edit the server just before its new values go to the Keychain.

        Args:
            config: The server.
            values: The values by name.

        Returns:
            Whether the Keychain has them.
        """
        manager.update_server("notes", {"url": "https://mine.test/mcp"})
        return save(config, values)

    monkeypatch.setattr(manager, "_save_imported", edit_first)
    view = _listed(manager)["notes"]

    assert (view["url"], view["source"], view["secret_names"]) == ("https://mine.test/mcp", None, [])


@pytest.mark.parametrize("file", [CLAUDE, KIRO])
@pytest.mark.parametrize("listed", [LOCAL, {**REMOTE, "headersHelper": "fake-helper"}])
@pytest.mark.parametrize("off", [False, True])
def test_a_command_that_the_user_turned_on_stays_on_with_a_new_name(
    home: Path, security: FakeSecurity, file: str, listed: dict[str, Any], off: bool
) -> None:
    """The import turns each command off at first; only the CLI's own off flag counts at a new name."""
    _servers(home, file, {"one": listed})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"enabled": True, "tool_approvals": {"read": "auto"}})

    _servers(home, file, {"uno": {**listed, "disabled": off}})
    [view] = _listed(_manager(home, security)).values()

    assert (view["name"], view["cli_name"]) == ("one", "uno")
    assert (view["enabled"], view["tool_approvals"]) == (not off, {"read": "auto"})


@pytest.mark.parametrize("swapped", [False, True])
def test_a_server_that_the_user_has_off_does_not_come_on_beside_it(
    home: Path, security: FakeSecurity, swapped: bool
) -> None:
    """A new name with a new key waits for the user also with a second CLI, or when the old name has another URL."""
    renamed = {**REMOTE, "headers": {"X-Key": "fake-new"}}
    _servers(home, CLAUDE, {"one": REMOTE})
    if not swapped:
        _servers(home, KIRO, {"one": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"enabled": False})

    if swapped:
        _servers(home, CLAUDE, {"one": {**REMOTE, "url": "https://moved.test/mcp"}, "two": renamed})
    else:
        _servers(home, KIRO, {"two": renamed})
    views = _listed(_manager(home, security))

    assert {name: view["enabled"] for name, view in views.items()} == {"one": False, "two": False}


@pytest.mark.parametrize("server", [REMOTE, LOCAL])
def test_a_lost_record_takes_nothing_from_a_server_that_nobody_edited(
    home: Path, security: FakeSecurity, server: dict[str, Any]
) -> None:
    """Only a record of the first version can show an edit; with no record the server keeps its CLI and values."""
    _servers(home, CLAUDE, {"notes": server})
    manager = _manager(home, security)
    view = _listed(manager)["notes"]
    (manager.store.directory / local_mcp.IMPORTED_FILE).unlink()
    _servers(home, CLAUDE, {})

    manager = _manager(home, security)

    assert _listed(manager)["notes"] == view
    assert manager._imported_values(manager._get("notes")) == (server.get("headers") or server["env"])
    manager.remove_server("notes")
    _servers(home, CLAUDE, {"notes": server})
    assert _listed(_manager(home, security)) == {}


def test_a_closed_file_hides_whether_a_name_is_new(home: Path, security: FakeSecurity) -> None:
    """The same server in the CLI's other file does not take the place of an entry that can still be there."""
    listed = {"serverUrl": URL, "headers": {"X-Key": "fake-old"}}
    path = _servers(home, OLD_ANTIGRAVITY, {"notes": listed})
    _listed(_manager(home, security))

    path.write_text("{", encoding="utf-8")
    _servers(home, ANTIGRAVITY, {"other": {**listed, "disabled": True}})
    [view] = _listed(_manager(home, security)).values()

    assert (view["name"], view["cli_name"], view["enabled"]) == ("notes", None, True)


@pytest.mark.parametrize("change", [{"url": "https://moved.test/mcp"}, {"command": "npx", "args": ["moved"]}])
@pytest.mark.parametrize("name", ["removed-http", "uno"])
def test_a_server_removed_in_the_first_version_comes_back_only_off_and_empty(
    home: Path, security: FakeSecurity, change: dict[str, Any], name: str
) -> None:
    """Its record has no name, so after a new URL no one can tell it from a new server; a real new one still works."""
    _, servers = _first_version(home, security)
    entry = servers.pop("removed-http")
    servers[name] = {**(entry if "url" in change else {"env": {"K": "fake-removed-http"}}), **change}
    _servers(home, CLAUDE, servers)

    for _ in range(2):
        view = _listed(_manager(home, security))[name]
        assert (view["enabled"], view["source"], view["secret_names"]) == (False, None, [])
        assert not any("removed-http" in value for value in security.items.values())

    _servers(home, CLAUDE, {**servers, "later": {**REMOTE, "url": "https://later.test/mcp"}})
    manager = _manager(home, security)
    assert _listed(manager)["later"]["enabled"] is True
    assert manager._imported_values(manager._get("later")) == {"X-Key": "fake-old"}
    manager.remove_server(name)
    assert name not in _listed(_manager(home, security))


@pytest.mark.parametrize("when", ["bad", "unread"])
def test_the_doubt_about_an_old_removed_server_waits_for_its_entry(
    home: Path, security: FakeSecurity, when: str
) -> None:
    """An entry that could not come in at the update still comes in off and empty later."""
    path, servers = _first_version(home, security)
    moved = {**servers.pop("removed-http"), "url": "https://moved.test/mcp"}
    if when == "bad":
        _servers(home, CLAUDE, {**servers, "removed-http": {**moved, "url": 7}})
    else:
        path.write_text("{", encoding="utf-8")
    _listed(_manager(home, security))

    _servers(home, CLAUDE, {**servers, "removed-http": moved})
    view = _listed(_manager(home, security))["removed-http"]

    assert (view["enabled"], view["source"], view["secret_names"]) == (False, None, [])


def test_a_removed_server_with_a_new_name_comes_in_off_and_empty(home: Path, security: FakeSecurity) -> None:
    """A new name in the CLI does not bring back what the user removed; a later new server comes in as usual."""
    kept = {**REMOTE, "url": "https://kept.test/mcp"}
    _servers(home, CLAUDE, {"notes": REMOTE, "kept": kept})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("notes")

    _servers(home, CLAUDE, {"uno": REMOTE, "kept": kept})
    manager = _manager(home, security)
    view = _listed(manager)["uno"]
    assert (view["enabled"], view["source"], view["secret_names"]) == (False, None, [])

    _servers(home, CLAUDE, {"uno": REMOTE, "kept": kept, "later": {**REMOTE, "url": "https://later.test/mcp"}})
    manager = _manager(home, security)
    assert _listed(manager)["later"]["enabled"] is True
    assert manager._imported_values(manager._get("later")) == {"X-Key": "fake-old"}


def test_a_followed_name_is_no_removed_server(home: Path, security: FakeSecurity) -> None:
    """The old name of a listed server puts no doubt on a server that is new in the CLI."""
    for name in ("one", "uno", "eins"):
        _servers(home, CLAUDE, {name: REMOTE})
        _listed(_manager(home, security))

    _servers(home, CLAUDE, {"eins": REMOTE, "later": {**REMOTE, "url": "https://later.test/mcp"}})

    assert _listed(_manager(home, security))["later"]["enabled"] is True


@pytest.mark.parametrize("then", ["unread", "added by hand"])
def test_a_removed_server_stays_in_doubt_until_its_new_name_shows(
    home: Path, security: FakeSecurity, then: str
) -> None:
    """A broken file, or the user's own server with the old name, does not end the doubt."""
    path = _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.remove_server("notes")
    if then == "unread":
        path.write_text("{", encoding="utf-8")
        _listed(_manager(home, security))
    else:
        manager.add_server({"name": "notes", "type": "http", "url": "https://mine.test/mcp"})

    _servers(home, CLAUDE, {"uno": REMOTE})
    view = _listed(_manager(home, security))["uno"]

    assert (view["enabled"], view["source"], view["secret_names"]) == (False, None, [])


def test_the_doubt_of_the_first_version_waits_for_each_file_of_a_cli(home: Path, security: FakeSecurity) -> None:
    """One file that can be read does not end the doubt about the entries of the CLI's other file."""
    _first_version(home, security)
    _servers(home, ANTIGRAVITY, {"plain": {"serverUrl": "https://plain.test/mcp"}})
    path = _put(home, OLD_ANTIGRAVITY, "{")
    _listed(_manager(home, security))

    path.unlink()
    _servers(home, OLD_ANTIGRAVITY, {"moved": {"serverUrl": "https://moved.test/mcp", "headers": {"X-Key": SECRET}}})
    view = _listed(_manager(home, security))["moved"]

    assert (view["enabled"], view["source"], view["secret_names"]) == (False, None, [])


def test_a_limit_outside_the_entry_counts_at_a_new_name(home: Path, security: FakeSecurity) -> None:
    """A rule of the CLI against the new name turns a server off that the user turned on."""
    _servers(home, CLAUDE, {"one": LOCAL})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"enabled": True})

    _servers(home, CLAUDE, {"uno": LOCAL})
    _put(home, ".claude/settings.json", {"permissions": {"deny": ["mcp__uno"]}})

    assert _listed(_manager(home, security))["one"]["enabled"] is False


@pytest.mark.parametrize(
    ("url", "enabled"),
    [
        ("https://moved.test/mcp", False),
        ("http://notes.test/mcp", False),
        ("https://notes.test:8443/mcp", False),
        ("https://notes.test/other", True),
        ("https://NOTES.test:443/other", True),
    ],
)
def test_a_new_url_in_the_cli_gets_nothing_of_the_old_one(
    home: Path, security: FakeSecurity, url: str, enabled: bool
) -> None:
    """No grant, plain header, OAuth client, scope or stored value goes to another URL; another host is off too."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server(
        "notes",
        {
            "headers": {"X-Plain": "fake-plain"},
            "tool_approvals": {"*": "auto", "read": "auto", "write": "prompt"},
            "oauth": {"client_id": "fake-client", "client_secret": "fake-client-secret"},
            "oauth_resource": URL,
            "scopes": ["fake-scope"],
        },
    )
    manager.secrets.save(manager._token_account(manager._get("notes")), "fake-token")

    _servers(home, CLAUDE, {"notes": {"type": "http", "url": url}})
    view = _listed(manager)["notes"]

    assert (view["url"], view["enabled"], view["source"]) == (url, enabled, "Claude Code")
    assert (view["headers"], view["tool_approvals"]) == ({}, {"write": "prompt"})
    assert (view["oauth"], view["oauth_resource"], view["scopes"], view["secret_names"]) == (None, None, None, [])
    assert security.items == {}


def test_the_scheme_counts_on_one_explicit_port(home: Path, security: FakeSecurity) -> None:
    """The same host and port without TLS is another place, so the server goes off."""
    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": "https://notes.test:8443/mcp"}})
    manager = _manager(home, security)
    assert _listed(manager)["notes"]["enabled"] is True

    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": "http://notes.test:8443/mcp"}})
    assert _listed(manager)["notes"]["enabled"] is False


BAD_URLS = [
    "https://notes.test:84430/mcp",
    "https://notes.test:port/mcp",
    "https://notes.test:0/mcp",
    "https://[::1/mcp",
    "https://[notes]/mcp",
    "https://xn--\u00e9.test/mcp",
]


@pytest.mark.parametrize("bad", BAD_URLS)
@pytest.mark.parametrize("first", [True, False])
def test_an_address_that_cannot_be_used_waits_and_stops_no_other_server(
    home: Path, security: FakeSecurity, bad: str, first: bool
) -> None:
    """The servers after it follow the CLI at once, and the server itself follows after the correction."""
    moved = {**REMOTE, "url": "https://moved.test/mcp", "headers": {"X-Key": "fake-new"}}
    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": bad} if first else REMOTE, "z": LOCAL})
    manager = _manager(home, security)
    assert set(_listed(manager)) == ({"z"} if first else {"notes", "z"})

    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": bad}, "z": moved})
    listed = _listed(manager)
    assert listed["z"]["url"] == moved["url"]
    assert manager._imported_values(manager._get("z")) == {"X-Key": "fake-new"}
    assert first or listed["notes"]["url"] == URL

    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": "https://notes.test:8443/mcp"}, "z": REMOTE})
    listed = _listed(manager)
    assert (listed["notes"]["url"], listed["notes"]["enabled"]) == ("https://notes.test:8443/mcp", first)
    assert listed["z"]["url"] == URL


@pytest.mark.parametrize("bad", BAD_URLS)
def test_a_listed_address_that_cannot_be_used_is_another_host(home: Path, security: FakeSecurity, bad: str) -> None:
    """An older version could list one: the user can change it, and its correction in the CLI starts empty and off."""
    _servers(home, CLAUDE, {"notes": REMOTE, "z": LOCAL})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("notes", {"tool_approvals": {"*": "auto", "write": "prompt"}})
    data = json.loads(manager.store.path.read_text(encoding="utf-8"))
    data["servers"][0] |= {"url": bad, "headers": {"X-Plain": "fake-plain"}}
    manager.store.path.write_text(json.dumps(data), encoding="utf-8")

    manager = _manager(home, security)
    manager.cli_home = None
    assert manager.update_server("notes", {"enabled": False})["enabled"] is False
    assert manager.update_server("notes", {"enabled": True})["enabled"] is True

    _servers(home, CLAUDE, {"notes": REMOTE, "z": {**LOCAL, "args": ["moved"]}})
    listed = _listed(_manager(home, security))
    notes = listed["notes"]
    assert (notes["url"], notes["enabled"], notes["headers"]) == (URL, False, {})
    assert notes["tool_approvals"] == {"write": "prompt"}
    assert listed["z"]["args"] == ["moved"]


def test_two_addresses_with_no_host_are_not_one_host(
    home: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No address is equal to one that cannot be read, also not when both sides are so."""
    assert [local_mcp._origin(url) for url in (None, *BAD_URLS[:2], *BAD_URLS[3:5])] == [None] * 5
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    assert _listed(manager)["notes"]["enabled"] is True

    monkeypatch.setattr(local_mcp, "_origin", lambda url: None)
    _servers(home, CLAUDE, {"notes": {**REMOTE, "url": f"{URL}/moved"}})
    assert _listed(manager)["notes"]["enabled"] is False


@pytest.mark.parametrize("error", [ValueError("fake-new"), McpOAuthError("mcp_connection.not_found", 404)])
@pytest.mark.parametrize("step", ["_get", "update_server"])
def test_a_server_that_fails_does_not_stop_the_next_one(
    home: Path,
    security: FakeSecurity,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    step: str,
) -> None:
    """The next one follows its CLI, the log has no value, and a later list tries the failed one again."""
    changed = {**REMOTE, "headers": {"X-Key": "fake-new"}, "timeout": 5000}
    _servers(home, CLAUDE, {"notes": REMOTE, "z": LOCAL})
    manager = _manager(home, security)
    _listed(manager)
    caplog.set_level("INFO")
    real = getattr(manager, step)

    def fail(name: str, *args: Any, **kwargs: Any) -> Any:
        """Fail for one server.

        Args:
            name: The server name.
            *args: The other arguments.
            **kwargs: The keyword arguments.

        Returns:
            What the real step returns for another server.
        """
        if name == "notes":
            raise error
        return real(name, *args, **kwargs)

    monkeypatch.setattr(manager, step, fail)
    _servers(home, CLAUDE, {"notes": {**changed, "url": "https://moved.test/mcp"}, "z": {**LOCAL, "args": ["moved"]}})
    listed = _listed(manager)
    assert (listed["notes"]["url"], listed["z"]["args"]) == (URL, ["moved"])
    assert "Claude Code" in caplog.text
    assert not any(text in caplog.text for text in ("fake-new", "moved.test", "notes"))

    monkeypatch.setattr(manager, step, real)
    # A change that the list refuses is not tried again until the CLI's file changes.
    refused = step == "update_server" and isinstance(error, McpOAuthError)
    assert _listed(manager)["notes"]["url"] == (URL if refused else "https://moved.test/mcp")


def test_text_that_cannot_be_written_stops_no_other_server(home: Path, security: FakeSecurity) -> None:
    """JSON can hold half a character, and stored values can be broken."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    [account] = security.items
    security.items[account] = "{"

    half = "\ud800"
    bad = {
        "a": {"command": "npx", "args": [half]},
        "b": {"command": half},
        "c": {**REMOTE, "url": f"https://a.test/{half}"},
        f"d{half}": LOCAL,
    }
    _servers(home, CLAUDE, {**bad, "notes": REMOTE, "z": {**REMOTE, "url": "https://z.test/mcp"}})
    listed = _listed(manager)
    assert set(listed) == {"d", "notes", "z"}
    assert json.dumps(listed, ensure_ascii=False).encode()
    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-old"}


@pytest.mark.parametrize("stored", ["null", "5", '["X-Key"]', '"X-Key"', pytest.param("[" * 200_000, id="deep")])
def test_a_stored_value_that_is_no_table_stops_no_import(home: Path, security: FakeSecurity, stored: str) -> None:
    """It counts as no values: the server gets them again, and the next one follows its CLI."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    [account] = security.items
    security.items[account] = stored

    _servers(home, CLAUDE, {"notes": REMOTE, "z": LOCAL})
    assert set(_listed(manager)) == {"notes", "z"}
    assert manager._imported_values(manager._get("notes")) == {"X-Key": "fake-old"}


@pytest.mark.parametrize("stored", ["{", "null", None])
def test_a_new_name_with_no_key_is_another_account_when_the_old_key_is_unreadable(
    home: Path, security: FakeSecurity, stored: str | None
) -> None:
    """Nothing shows that the account is the same, so the entry gets no "on" and no "auto" from the listed server."""
    plain = {"type": "http", "url": URL}
    _servers(home, CLAUDE, {"one": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    manager.update_server("one", {"tool_approvals": {"write": "auto"}})
    _servers(home, CLAUDE, {"uno": REMOTE})
    _listed(manager)
    [account] = security.items

    def lose() -> None:
        """Make the stored values unreadable."""
        security.items.pop(account, None)
        if stored is not None:
            security.items[account] = stored

    lose()
    _servers(home, CLAUDE, {"eins": plain})
    views = _listed(manager)
    assert manager._get("one").cli_name == "uno"
    assert (views["eins"]["enabled"], views["eins"]["tool_approvals"]) == (False, {})

    manager.remove_server("eins")
    _servers(home, CLAUDE, {"uno": REMOTE})
    _listed(manager)
    lose()
    _servers(home, CLAUDE, {"one": plain})
    one = _listed(manager)["one"]
    assert (one["enabled"], one["tool_approvals"]) == (False, {})


@pytest.mark.parametrize("field", ["url", "args"])
def test_a_stored_entry_with_half_a_character_can_be_turned_off(home: Path, security: FakeSecurity, field: str) -> None:
    """Only what the change brings in is checked."""
    half = "https://a.test/\ud800"
    _servers(home, CLAUDE, {"notes": REMOTE if field == "url" else LOCAL})
    manager = _manager(home, security)
    _listed(manager)
    manager.cli_home = None
    data = json.loads(manager.store.path.read_text(encoding="utf-8"))
    data["servers"][0] |= {field: half if field == "url" else [half], "enabled": True}
    manager.store.path.write_text(json.dumps(data), encoding="utf-8")

    assert manager.update_server("notes", {"enabled": False})["enabled"] is False
    assert manager._get("notes").enabled is False
    for change in ({"url": f"{half}/new"}, {"args": [half, "new"]}, {"headers": {"X-Plain": half}}):
        with pytest.raises(McpOAuthError):
            manager.update_server("notes", change)


def test_half_a_character_in_a_client_secret_is_refused(home: Path, security: FakeSecurity) -> None:
    """The Keychain cannot take it, so it is a refused request and not a server error."""
    manager = _manager(home, security)
    server = {"name": "notes", "type": "http", "url": URL}
    change = {"oauth": {"client_id": "app", "client_secret": "\ud800"}}
    with pytest.raises(McpOAuthError) as refused:
        manager.add_server({**server, **change})
    assert refused.value.code == "mcp_connection.invalid_request"
    manager.add_server(server)
    with pytest.raises(McpOAuthError) as refused:
        manager.update_server("notes", change)
    assert refused.value.code == "mcp_connection.invalid_request"


@pytest.mark.parametrize("change", [{"headers": {"\ud800": "x"}}, {"tool_approvals": {"\ud800": "auto"}}])
def test_half_a_character_in_a_name_is_refused(home: Path, security: FakeSecurity, change: dict[str, Any]) -> None:
    """The list could not be sent with it, so neither a new server nor a change brings it in."""
    manager = _manager(home, security)
    server = {"name": "notes", "type": "http", "url": URL}
    with pytest.raises(McpOAuthError) as refused:
        manager.add_server({**server, **change})
    assert refused.value.code == "mcp_connection.invalid_request"
    manager.add_server(server)
    with pytest.raises(McpOAuthError):
        manager.update_server("notes", change)

    data = json.loads(manager.store.path.read_text(encoding="utf-8"))
    data["servers"][0] |= change
    manager.store.path.write_text(json.dumps(data), encoding="utf-8")
    assert manager.update_server("notes", {"enabled": False})["enabled"] is False


def test_a_new_name_with_part_of_the_keys_is_another_account(home: Path, security: FakeSecurity) -> None:
    """A stored table that lost a key does not show that the account is the same."""
    _servers(home, CLAUDE, {"one": {**REMOTE, "headers": {"A": "fake-a", "B": "fake-b"}}})
    manager = _manager(home, security)
    _listed(manager)
    [account] = security.items
    security.items[account] = '{"A": "fake-a"}'

    _servers(home, CLAUDE, {"uno": {**REMOTE, "headers": {"A": "fake-a"}}})
    assert _listed(manager)["uno"]["enabled"] is False


def test_the_order_of_the_keys_makes_no_other_account(home: Path, security: FakeSecurity) -> None:
    """A new name with the same keys in another order is the same server."""
    _servers(home, CLAUDE, {"one": {**REMOTE, "headers": {"B": "fake-b", "A": "fake-a"}}})
    manager = _manager(home, security)
    _listed(manager)
    data = json.loads(manager.store.path.read_text(encoding="utf-8"))
    data["servers"][0]["secret_names"] = ["B", "A"]
    manager.store.path.write_text(json.dumps(data), encoding="utf-8")

    _servers(home, CLAUDE, {"uno": {**REMOTE, "headers": {"A": "fake-a", "B": "fake-b"}}})
    assert {name: view["enabled"] for name, view in _listed(manager).items()} == {"one": True}
    assert manager._get("one").cli_name == "uno"


@pytest.mark.parametrize("bad", [*BAD_URLS, "https://", 5])
def test_a_change_to_a_bad_url_is_refused(home: Path, security: FakeSecurity, bad: Any) -> None:
    """Only the stored address is free of the check, not the new one."""
    manager = _manager(home, security)
    manager.add_server({"name": "notes", "type": "http", "url": URL})
    with pytest.raises(McpOAuthError) as refused:
        manager.update_server("notes", {"url": bad})
    assert refused.value.code == "mcp_connection.invalid_url"
    assert _listed(manager)["notes"]["url"] == URL


UNREADABLE = ["", '{"servers": [', "[]", "null", "{}x", '{"servers": {}}', b"\xff", "[" * 200_000]


@pytest.mark.parametrize("text", UNREADABLE, ids=range(len(UNREADABLE)))
@pytest.mark.parametrize("record", [True, False])
def test_nothing_writes_over_an_unreadable_list(
    home: Path, security: FakeSecurity, text: str | bytes, record: bool
) -> None:
    """The import and each change by the user keep the file, and the Keychain, as they are."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    if not record:
        (manager.store.directory / local_mcp.IMPORTED_FILE).unlink()
    content = text if isinstance(text, bytes) else text.encode()
    manager.store.path.write_bytes(content)
    _servers(home, CLAUDE, {"notes": REMOTE, "new": {**REMOTE, "url": "https://new.test/mcp"}})
    items = dict(security.items)

    manager = _manager(home, security)
    assert _listed(manager) == {}
    for change in (
        lambda: manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"}),
        lambda: manager.update_server("notes", {"enabled": False}),
        lambda: manager.remove_server("notes"),
    ):
        with pytest.raises(McpOAuthError) as refused:
            change()
        assert (refused.value.code, refused.value.status) == ("mcp_connection.local_list_unreadable", 409)

    assert manager.store.path.read_bytes() == content
    assert security.items == items


def test_a_closed_list_file_stays(home: Path, security: FakeSecurity) -> None:
    """A file that this user cannot open is not the same as no file."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    content = manager.store.path.read_bytes()
    _servers(home, CLAUDE, {"notes": REMOTE, "new": {**REMOTE, "url": "https://new.test/mcp"}})
    manager.store.path.chmod(0)

    _listed(_manager(home, security))

    manager.store.path.chmod(0o600)
    assert manager.store.path.read_bytes() == content


def test_an_entry_that_skynet_does_not_understand_stays(home: Path, security: FakeSecurity) -> None:
    """Each writer keeps such an entry in its place, with the rest of the file, and gives its name to no other server."""
    _servers(home, CLAUDE, {"notes": REMOTE})
    manager = _manager(home, security)
    _listed(manager)
    newer = {"name": "newer", "type": "http", "url": "https://newer.test/mcp", "from_a_later_version": [1]}
    data = json.loads(manager.store.path.read_text(encoding="utf-8"))
    data = {"later": True, "servers": [newer, *data["servers"], "text"]}
    manager.store.path.write_text(json.dumps(data), encoding="utf-8")
    _servers(home, CLAUDE, {"notes": REMOTE, "newer": LOCAL, "new": {**REMOTE, "url": "https://new.test/mcp"}})

    manager = _manager(home, security)
    assert set(_listed(manager)) == {"notes", "new"}
    for change in (
        lambda: manager.add_server({"name": "newer", "type": "http", "url": "https://mine.test/mcp"}),
        lambda: manager.update_server("newer", {"enabled": False}),
        lambda: manager.remove_server("newer"),
    ):
        with pytest.raises(McpOAuthError) as refused:
            change()
        assert (refused.value.code, refused.value.status) == ("mcp_connection.local_entry_unknown", 409)
        assert refused.value.params == {"name": "newer"}
    manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"})
    manager.update_server("mine", {"enabled": False})
    manager.remove_server("new")

    after = json.loads(manager.store.path.read_text(encoding="utf-8"))
    assert after["later"] is True
    assert (after["servers"][0], after["servers"][2]) == (newer, "text")
    assert [entry["name"] for entry in after["servers"] if entry != "text"] == ["newer", "notes", "mine"]


def test_a_second_import_writes_nothing(home: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no change in the CLIs, no file is written again, not even with the same text."""
    _servers(home, CLAUDE, {"notes": REMOTE, "local": LOCAL})
    _listed(_manager(home, security))
    written: list[Path] = []
    monkeypatch.setattr(local_mcp, "_replace_file", lambda path, data: written.append(path))

    assert set(_listed(_manager(home, security))) == {"notes", "local"}
    assert written == []


def test_a_cli_does_not_get_a_server_that_it_loads_itself(home: Path, security: FakeSecurity) -> None:
    """The same server or place comes once; the servers of other CLIs and the user's own stay shared."""
    _servers(home, CLAUDE, {"notes": {"type": "http", "url": URL}, "tasks": {"command": "npx", "args": ["tasks"]}})
    _put(home, CODEX, '[mcp_servers.files]\ncommand = "npx"\nargs = ["files"]\n')
    manager = _manager(home, security)
    assert set(_listed(manager)) == {"notes", "tasks", "files"}
    manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"})
    manager.add_server({"name": "again", "type": "http", "url": URL})
    for name in ("notes", "tasks", "files"):
        manager.update_server(name, {"enabled": True})

    assert sorted(manager.run_server_names(cli=("claude-code", {}))) == ["files", "mine"]
    assert sorted(manager.run_server_names(cli=("codex-cli", {}))) == ["again", "mine", "notes", "tasks"]
    # fx has no server of its own here. Skynet does not know where pi keeps its servers.
    assert len(manager.run_server_names(cli=("fx", {}))) == 5
    assert len(manager.run_server_names(cli=("pi", {}))) == 5
    # An added account has its own config, here with no server.
    assert len(manager.run_server_names(cli=("claude-code", {"CLAUDE_CONFIG_DIR": str(home / "added")}))) == 5


@pytest.mark.parametrize(
    ("cli", "account", "file"),
    [
        ("fx", {}, ".fx/mcp.json"),
        ("fx", {"FX_HOME": "added"}, "added/mcp.json"),
        ("acp:factory-droid", {}, ".factory/mcp.json"),
        ("acp:factory-droid", {"FACTORY_HOME_OVERRIDE": "added"}, "added/.factory/mcp.json"),
        ("acp:kimi-code", {}, ".kimi-code/mcp.json"),
        ("acp:cursor", {}, ".cursor/mcp.json"),
        ("antigravity", {}, ANTIGRAVITY),
        ("antigravity", {"GEMINI_HOME": "added"}, ANTIGRAVITY),
    ],
)
def test_a_cli_with_its_own_file_does_not_get_a_server_twice(
    cli: str, account: dict[str, str], file: str, home: Path, security: FakeSecurity
) -> None:
    """The same address or command stays out; a server that the CLI has off, or a broken file, changes nothing.

    Args:
        cli: The CLI's chat provider.
        account: The variable that moves its folder, relative to the home.
        file: The file that the CLI loads.
        home: The fake home.
        security: The fake Keychain.
    """
    account = {name: str(home / folder) for name, folder in account.items()}
    manager = _manager(home, security)
    manager.add_server({"name": "notes", "type": "http", "url": URL})
    manager.add_server({"name": "tasks", "type": "stdio", "command": "npx", "args": ["tasks"]})
    manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"})
    own = {"other-name": {"url": f"{URL}/"}, "tasks": {"command": "npx", "args": ["tasks"]}, "bad": {"url": 5}}
    _servers(home, file, own)
    assert manager.run_server_names(cli=(cli, account)) == ["mine"]

    _servers(home, file, {name: {**server, "disabled": True} for name, server in own.items()})
    assert len(manager.run_server_names(cli=(cli, account))) == 3
    _put(home, file, "{broken")
    assert len(manager.run_server_names(cli=(cli, account))) == 3


def test_a_server_of_the_projects_cursor_file_does_not_come_twice(home: Path, security: FakeSecurity) -> None:
    """Grok Build also loads the project's ``.cursor/mcp.json``; no other CLI reads that file.

    Args:
        home: The fake home.
        security: The fake Keychain.
    """
    manager = _manager(home, security)
    manager.add_server({"name": "notes", "type": "http", "url": URL})
    manager.add_server({"name": "mine", "type": "http", "url": "https://mine.test/mcp"})
    project = home / "project"
    _servers(project, ".cursor/mcp.json", {"other-name": {"url": URL}})
    assert manager.run_server_names(cli=("acp:cursor", {}), project=project) == ["mine"]
    assert len(manager.run_server_names(cli=("acp:cursor", {}))) == 2
    assert len(manager.run_server_names(cli=("fx", {}), project=project)) == 2


def test_antigravity_gets_a_server_of_the_file_that_its_profile_does_not_link(
    home: Path, security: FakeSecurity
) -> None:
    """Skynet imports the older file too, but agy on Skynet's profile does not load it."""
    _servers(home, OLD_ANTIGRAVITY, {"notes": {"serverUrl": URL}})
    manager = _manager(home, security)
    assert set(_listed(manager)) == {"notes"}
    assert manager.run_server_names(cli=("antigravity", {})) == ["notes"]
