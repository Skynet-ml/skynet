"""Tests for the start options that leave parts of the user's setup out of one run."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from core.local import cli_accounts
from core.local.cli_run_options import RunOptions, run_options
from core.models.blackbox import CliSetup

_ALL_OFF = CliSetup(instructions=False, skills=False, hooks=False, mcp_servers=False)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the CLIs an empty home folder.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Moves the home folder.

    Returns:
        The home folder.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return tmp_path


def _options(cli: str, home: Path, setup: CliSetup | None = None, *, tools: bool = True) -> RunOptions:
    """Build the options of one turn.

    Args:
        cli: The CLI.
        home: Holds the turn's folders.
        setup: The run's setup.
        tools: Whether the turn may use tools.

    Returns:
        The options.
    """
    return run_options(cli, setup=setup, tools=tools, workdir=home / "work", temp=home / "temp")


@pytest.mark.parametrize("setup", [None, CliSetup(), _ALL_OFF])
def test_a_turn_keeps_no_history_in_any_setup(home: Path, setup: CliSetup | None) -> None:
    """The turn does not show up in the user's own chats.

    Args:
        home: The home folder.
        setup: The run's setup.
    """
    assert "--no-session-persistence" in _options("claude-code", home, setup).args
    assert 'history.persistence="none"' in _options("codex-cli", home, setup).args
    muse = _options("muse", home, setup)
    assert "--no-session-log" in muse.args
    assert muse.env["XDG_DATA_HOME"] == str(home / "temp/data")


def test_an_opencode_turn_shares_only_the_sign_in(home: Path) -> None:
    """The turn has its own data folder, and a sign-in that the user makes or renews stays the same file (CW-2).

    Args:
        home: The home folder.
    """
    real = home / ".local/share/opencode/auth.json"
    real.parent.mkdir(parents=True)
    env = _options("opencode", home).env
    data = Path(env["XDG_DATA_HOME"]) / "opencode"
    assert data == home / "temp/data/opencode"
    assert Path(env["OPENCODE_DB"]).parent == data
    for name in ("auth.json", "mcp-auth.json"):
        real.with_name(name).write_text("{}")
        assert (data / name).read_text() == "{}"
    assert sorted(path.name for path in data.iterdir()) == ["auth.json", "mcp-auth.json"]


def test_an_opencode_turn_uses_the_sign_in_of_its_account(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn on an added account links that account's files, and never those of the first account.

    Args:
        home: The home folder.
        monkeypatch: Moves Skynet's own folder.
    """
    monkeypatch.setattr(cli_accounts.settings, "local_state_dir", str(home / "skynet"))
    work = cli_accounts.add("opencode").id
    real = Path(cli_accounts.folder_env("opencode", work)["XDG_DATA_HOME"]) / "opencode"
    options = run_options("opencode", setup=None, tools=False, workdir=home / "work", temp=home / "temp", account=work)
    data = Path(options.env["XDG_DATA_HOME"]) / "opencode"
    assert data == home / "temp/data/opencode"
    assert [(data / name).readlink() for name in ("auth.json", "mcp-auth.json")] == [
        real / "auth.json",
        real / "mcp-auth.json",
    ]
    assert options.sign_in == real
    assert options.env["XDG_STATE_HOME"] == str(home / "temp/state")


def test_an_opencode_turn_gets_the_sign_ins_of_the_database(home: Path) -> None:
    """The turn has the user's sign-ins, but no chat and no token that renews a sign-in.

    Args:
        home: The home folder.
    """
    real = home / ".local/share/opencode/opencode.db"
    real.parent.mkdir(parents=True)
    oauth = {"type": "oauth", "access": "a", "refresh": "r", "expires": 5, "metadata": {"server": "s"}}
    key = {"type": "key", "key": "k"}
    copilot = {"type": "oauth", "access": "g", "refresh": "g", "expires": 0}
    with closing(sqlite3.connect(real)) as user, user:
        user.execute("CREATE TABLE migration (id TEXT PRIMARY KEY)")
        user.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, value TEXT NOT NULL, active INTEGER)")
        user.execute("CREATE TABLE message (id TEXT PRIMARY KEY)")
        user.execute("CREATE INDEX message_id ON message (id)")
        user.execute("CREATE VIRTUAL TABLE session_search USING fts5(text)")
        user.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
        user.execute("INSERT INTO kv VALUES ('wellknown:sources', '[]'), ('other', 'x')")
        user.execute("INSERT INTO migration VALUES ('m1')")
        user.execute("INSERT INTO message VALUES ('chat')")
        user.executemany(
            "INSERT INTO credential VALUES (?, ?, ?)",
            [("1", json.dumps(oauth), 1), ("2", json.dumps(key), 0), ("3", json.dumps(copilot), 1)],
        )
    before = real.read_bytes()
    with closing(sqlite3.connect(_options("opencode", home).env["OPENCODE_DB"])) as turn:
        rows = turn.execute("SELECT id, value, active FROM credential ORDER BY id").fetchall()
        assert [(name, json.loads(value), active) for name, value, active in rows] == [
            ("1", {**oauth, "refresh": ""}, 1),
            ("2", key, 0),
            ("3", copilot, 1),
        ]
        assert turn.execute("SELECT key, value FROM kv").fetchall() == [("wellknown:sources", "[]")]
        assert turn.execute("SELECT id FROM migration").fetchall() == [("m1",)]
        assert turn.execute("SELECT id FROM message").fetchall() == []
    assert real.read_bytes() == before


def test_the_file_of_an_opencode_turn_keeps_no_removed_token(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite can leave the old bytes of a changed row in the file, and the turn can read that file (CB2-2).

    Args:
        home: The home folder.
        monkeypatch: Turns off the overwriting that some SQLite builds do by default.
    """
    real = home / ".local/share/opencode/opencode.db"
    real.parent.mkdir(parents=True)
    with closing(sqlite3.connect(real)) as user, user:
        user.execute("CREATE TABLE migration (id TEXT PRIMARY KEY)")
        user.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, value TEXT NOT NULL, active INTEGER)")
        for name in ("1", "2"):
            value = {"type": "oauth", "access": "a" * 900, "refresh": f"renewal-{name}-" + "r" * 900, "expires": 5}
            user.execute("INSERT INTO credential VALUES (?, ?, 1)", (name, json.dumps(value)))
    connect = sqlite3.connect

    def plain(*args: Any, **options: Any) -> sqlite3.Connection:
        """Open a database that does not overwrite removed bytes.

        Args:
            *args: The arguments of ``connect``.
            **options: The options of ``connect``.

        Returns:
            The connection.
        """
        connection = connect(*args, **options)
        connection.execute("PRAGMA secure_delete = OFF")
        return connection

    monkeypatch.setattr(sqlite3, "connect", plain)
    turn = Path(_options("opencode", home).env["OPENCODE_DB"])
    assert b"a" * 900 in turn.read_bytes()
    assert b"renewal-" not in b"".join(path.read_bytes() for path in turn.parent.iterdir() if path.is_file())


def test_the_whole_setup_is_the_default(home: Path) -> None:
    """With no choice of the user, nothing of the setup is off.

    Args:
        home: The home folder.
    """
    claude = _options("claude-code", home)
    assert not {"--disable-slash-commands", "--strict-mcp-config"} & set(claude.args)
    assert not {"claudeMdExcludes", "disableAllHooks", "deniedMcpServers", "disableClaudeAiConnectors"} & set(
        json.loads(claude.args[-1])
    )
    assert claude.env == {}
    assert not any("features" in arg or "mcp_servers" in arg for arg in _options("codex-cli", home).args)
    assert not [arg for arg in _options("pi", home).args if arg.startswith("--no-")]


def test_each_part_that_is_off_has_its_switch(home: Path) -> None:
    """A part that the user turned off reaches the CLI as its own switch.

    Args:
        home: The home folder.
    """
    claude = _options("claude-code", home, _ALL_OFF)
    assert {"--disable-slash-commands", "--strict-mcp-config"} <= set(claude.args)
    chosen = json.loads(claude.args[-1])
    assert chosen["disableAllHooks"] is True
    assert any(path.endswith("CLAUDE.md") for path in chosen["claudeMdExcludes"])
    assert claude.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    codex = _options("codex-cli", home, CliSetup(skills=False, hooks=False)).args
    assert {"features.hooks=false", "skills.include_instructions=false"} <= set(codex)
    pi = _options("pi", home, _ALL_OFF).args
    assert {"--no-context-files", "--no-skills", "--no-extensions", "--no-mcp"} <= set(pi)


@pytest.mark.parametrize(("setup", "tools"), [(CliSetup(mcp_servers=False), True), (CliSetup(), False)])
def test_no_mcp_servers_also_means_no_account_connectors(home: Path, setup: CliSetup, tools: bool) -> None:
    """Claude Code gets the connectors of the claude.ai account from the network, not from its MCP files.

    Args:
        home: The home folder.
        setup: The run's setup.
        tools: Whether the turn may use tools.
    """
    chosen = json.loads(_options("claude-code", home, setup, tools=tools).args[-1])
    assert chosen["disableClaudeAiConnectors"] is True


def test_a_turn_reads_the_folder_of_its_own_account(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn of a chat on an added account reads that account's setup, not the default account's.

    Args:
        home: The home folder.
        monkeypatch: Gives each account a folder.
    """
    for name in ("work", "default"):
        (home / name).mkdir()
        (home / name / "config.toml").write_text(f'[mcp_servers.{name}]\ncommand = "a"\n')
    monkeypatch.setattr(cli_accounts, "account_env", lambda _cli: {"CODEX_HOME": str(home / "default")})
    monkeypatch.setattr(cli_accounts, "folder_env", lambda _cli, account: {"CODEX_HOME": str(home / account)})
    setup = CliSetup(mcp_servers=False)
    args = run_options(
        "codex-cli", setup=setup, tools=False, workdir=home / "work", temp=home / "temp", account="work"
    ).args
    assert '"work"={enabled=false}' in " ".join(args)
    assert "default" not in " ".join(args)


def test_mcp_servers_can_be_left_out_one_by_one(home: Path) -> None:
    """Only the servers that the user turned off are left out.

    Args:
        home: The home folder.
    """
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('[mcp_servers.docs]\ncommand = "a"\n[mcp_servers.mail]\ncommand = "b"\n')
    setup = CliSetup(mcp_servers_off=["docs"])
    codex = " ".join(_options("codex-cli", home, setup).args)
    assert '"docs"={enabled=false}' in codex
    assert "mail" not in codex
    chosen = json.loads(_options("claude-code", home, setup).args[-1])
    assert chosen["deniedMcpServers"] == [{"serverName": "docs"}]


def test_a_server_that_claude_code_cannot_leave_out_is_refused(home: Path) -> None:
    """A name that Claude Code's deny list cannot hold stops the turn; the server never stays on in silence.

    Args:
        home: The home folder.
    """
    with pytest.raises(ValueError, match="cannot leave out the MCP server 'my docs'"):
        _options("claude-code", home, CliSetup(mcp_servers_off=["my docs"]))
