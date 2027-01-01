"""Say how each of the user's CLIs starts for one unattended turn of an optimization run."""

from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models.blackbox import CliSetup
from . import cli_accounts
from .chat_providers.base import ChatMode, McpEndpoint, SessionConfig
from .chat_providers.claude import claude_settings
from .cli_mcp_import import _server_name, config_files
from .cli_probe import cli_folder_env

# The CLIs with no flag for a turn without tools get the rule as text.
_NO_TOOLS_NOTE = "Answer from the text of the message only. Do not use any tool."
# Claude Code refuses a whole settings value when one server name in it has other characters.
_CLAUDE_SERVER_NAME = re.compile(r"[A-Za-z0-9_-]+")
_CODEX_NO_TOOLS = (
    "features.shell_tool=false",
    "features.unified_exec=false",
    "features.view_image=false",
    "features.image_generation=false",
    "features.multi_agent=false",
    'web_search="disabled"',
)


@dataclass(frozen=True)
class RunOptions:
    """What one unattended turn changes in the way that a CLI starts."""

    args: tuple[str, ...] = ()
    # The argument that marks the command of a turn, so that the launcher adds ``args`` to no other command.
    turn_word: str = ""
    env: dict[str, str] = field(default_factory=dict)
    # Text that Skynet adds to the system text, such as a rule that no flag of this CLI can set.
    note: str = ""
    # The data folder of an added OpenCode account, whose sign-in the turn uses.
    sign_in: Path | None = None


def run_options(
    cli: str, *, setup: CliSetup | None, tools: bool, workdir: Path, temp: Path, account: str | None = None
) -> RunOptions:
    """Return the start options of one unattended turn.

    Args:
        cli: The chat provider id, or ``acp:<agent id>``.
        setup: The parts of the user's setup that the run uses; ``None`` for all of them.
        tools: Whether the CLI may use tools. A model call for the metric or the optimizer uses none.
        workdir: The turn's folder.
        temp: The turn's private temporary folder.
        account: The account of the turn, or ``None`` for the CLI's default account.

    Returns:
        The options.
    """
    setup = setup or CliSetup()
    if cli == "claude-code":
        return _claude(setup, tools, workdir, account)
    if cli == "codex-cli":
        return _codex(setup, tools, temp, account)
    if cli == "pi":
        return _pi(setup, tools, workdir)
    note = "" if tools else _NO_TOOLS_NOTE
    if cli == "muse":
        no_tools = () if tools else ("--disable-shell", "--disable-write")
        # Its usual data folder holds the user's own chats, and it does not start without one.
        env = {"XDG_DATA_HOME": str(temp / "data")}
        return RunOptions(args=("--no-session-log", *no_tools), turn_word="serve", env=env, note=note)
    if cli == "opencode":
        # Its usual data folder holds the user's own chats and the output of their commands. Only the sign-in is shared.
        data = temp / "data/opencode"
        data.mkdir(parents=True, exist_ok=True)
        env = {"XDG_DATA_HOME": str(data.parent), "OPENCODE_DB": str(data / "opencode.db")}
        added = cli_accounts.folder_env(cli, account).get("XDG_DATA_HOME") if account else None
        usual = Path(added or Path.home() / ".local/share") / "opencode"
        if added:
            # The account's own state folder is closed to the turn, and nothing in it is needed.
            env["XDG_STATE_HOME"] = str(temp / "state")
        # The second file holds the sign-ins of the user's MCP servers in OpenCode 1.
        for name in ("auth.json", "mcp-auth.json"):
            (data / name).symlink_to(usual / name)
        _copy_opencode_sign_ins(usual / "opencode.db", data / "opencode.db")
        return RunOptions(env=env, note=note, sign_in=usual if added else None)
    # The other CLIs have no proven flag against tools; OpenCode gets the rule from ``SessionConfig.tools`` too.
    return RunOptions(note=note)


def _copy_opencode_sign_ins(source: Path, target: Path) -> None:
    """Make the database of one OpenCode turn, with the user's sign-ins and none of their chats.

    OpenCode 2 keeps its sign-ins in its database, next to the chats. An older one has no such table and uses
    ``auth.json``.

    Args:
        source: The user's database.
        target: The database of the turn, which does not exist yet.
    """
    if not source.is_file():
        return
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as user:
        # One read transaction, so that an update of OpenCode cannot come between the tables and their rows.
        user.execute("BEGIN")
        schema = user.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid").fetchall()
        if not {"credential", "migration"} <= {name for name, _ in schema}:
            return
        rows = {name: user.execute(f"SELECT * FROM {name}").fetchall() for name in ("migration", "credential")}
        if "kv" in {name for name, _ in schema}:
            # The servers that give a company's provider config. The copied migrations do not fill this in again.
            rows["kv"] = user.execute("SELECT * FROM kv WHERE key = 'wellknown:sources'").fetchall()
    with closing(sqlite3.connect(target)) as turn, turn:
        # Without this, SQLite can leave the bytes of the old tokens in the file.
        turn.execute("PRAGMA secure_delete = ON")
        for name, sql in schema:
            # OpenCode makes its search index again. SQLite cannot copy the inner tables of one.
            if not name.startswith(("sqlite_", "session_search")):
                turn.execute(sql)
        for name, found in rows.items():
            if found:
                turn.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(found[0]))})", found)
        # A server can accept a renewal token only once, so a renewal in the turn could sign the user out.
        # A sign-in that never ends (``expires`` is 0) is not renewed: GitHub Copilot uses this value as its key.
        turn.execute(
            "UPDATE credential SET value = json_set(value, '$.refresh', '')"
            " WHERE value ->> '$.type' = 'oauth' AND value ->> '$.expires' IS NOT 0"
        )


def _account_folders(cli: str, variable: str, account: str | None) -> dict[str, str]:
    """Return the folder variable of the account that a run uses.

    Args:
        cli: The chat provider id.
        variable: The CLI's folder variable.
        account: The account of the turn, or ``None`` for the CLI's default account.

    Returns:
        The variable, or nothing when the CLI uses its usual folder.
    """
    chosen = cli_accounts.folder_env(cli, account) if account else cli_accounts.account_env(cli)
    return {**cli_folder_env(variable), **chosen}


def _configured_servers(source: str, folders: dict[str, str]) -> list[str]:
    """List the names of the MCP servers in the user's config of one CLI.

    Args:
        source: The CLI's name in ``cli_mcp_import.config_files``.
        folders: The folder variable of the account.

    Returns:
        The names as the CLI writes them; none when the file is missing or damaged.
    """
    path, key = next((path, key) for name, path, key, _ in config_files(Path.home(), folders) if name == source)
    try:
        text = path.read_text(encoding="utf-8")
        data: Any = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError):
        return []
    servers = data.get(key) if isinstance(data, dict) else None
    return list(servers) if isinstance(servers, dict) else []


def _is_off(name: str, off: list[str]) -> bool:
    """Tell whether the run leaves out a server.

    Args:
        name: The name in the CLI's config.
        off: The names that the user turned off, as the app's server list shows them.

    Returns:
        Whether the server is off.
    """
    return name in off or _server_name(name) in off


def _claude(setup: CliSetup, tools: bool, workdir: Path, account: str | None) -> RunOptions:
    """Return the options of a Claude Code turn.

    Args:
        setup: The parts of the user's setup that the run uses.
        tools: Whether the CLI may use tools.
        workdir: The turn's folder.
        account: The account of the turn, or ``None`` for the default one.

    Returns:
        The options.

    Raises:
        ValueError: When Claude Code cannot leave out a server because of the characters in its name.
    """
    folders = _account_folders("claude-code", "CLAUDE_CONFIG_DIR", account)
    # The CLI uses only its last ``--settings``, so this one repeats what the provider sets.
    config = SessionConfig(model="", cwd=workdir, mode=ChatMode.FULL_ACCESS, mcp=McpEndpoint("", "", ""))
    # Skynet's sandbox is around the CLI, and macOS cannot start one sandbox in another.
    settings = {**claude_settings(config), "sandbox": {"enabled": False}}
    args = ["--no-session-persistence"]
    env = {}
    if not setup.instructions:
        home = Path(folders.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
        settings["claudeMdExcludes"] = [
            str(folder / part) for folder in dict.fromkeys((home, home.resolve())) for part in ("CLAUDE.md", "rules/**")
        ]
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    if not setup.hooks:
        settings["disableAllHooks"] = True
    if not tools:
        args += ["--tools", ""]
    if not setup.skills or not tools:
        args.append("--disable-slash-commands")
    if not setup.mcp_servers or not tools:
        args.append("--strict-mcp-config")
        # The connectors of the claude.ai account come from the network, not from an MCP file.
        settings["disableClaudeAiConnectors"] = True
    elif setup.mcp_servers_off:
        off = setup.mcp_servers_off
        names = {*off, *(name for name in _configured_servers("Claude Code", folders) if _is_off(name, off))}
        for name in names:
            if not _CLAUDE_SERVER_NAME.fullmatch(name):
                raise ValueError(f"Claude Code cannot leave out the MCP server {name!r}")
        settings["deniedMcpServers"] = [{"serverName": name} for name in sorted(names)]
    return RunOptions(args=(*args, "--settings", json.dumps(settings)), turn_word="-p", env=env)


def _codex(setup: CliSetup, tools: bool, temp: Path, account: str | None) -> RunOptions:
    """Return the options of a Codex turn.

    Args:
        setup: The parts of the user's setup that the run uses.
        tools: Whether the CLI may use tools.
        temp: The turn's private temporary folder, which takes Codex's own databases.
        account: The account of the turn, or ``None`` for the default one.

    Returns:
        The options.
    """
    values = ['history.persistence="none"']
    if not setup.hooks:
        values += ["features.hooks=false", "features.codex_hooks=false"]
    if not setup.skills:
        values += ["skills.include_instructions=false", "skills.bundled.enabled=false"]
    no_servers = not setup.mcp_servers or not tools
    if no_servers:
        # Plugins and apps bring MCP servers that are not in ``config.toml``.
        values += ["features.plugins=false", "features.apps=false", "features.connectors=false"]
    if no_servers or setup.mcp_servers_off:
        # Codex refuses to start when a value names a server that ``config.toml`` does not have.
        off = [
            f"{json.dumps(name)}={{enabled=false}}"
            for name in _configured_servers("Codex", _account_folders("codex-cli", "CODEX_HOME", account))
            if no_servers or _is_off(name, setup.mcp_servers_off)
        ]
        values += [f"mcp_servers={{{', '.join(off)}}}"] if off else []
    if not tools:
        values += _CODEX_NO_TOOLS
    args = tuple(argument for value in values for argument in ("-c", value))
    return RunOptions(
        args=args,
        turn_word="app-server",
        env={"CODEX_SQLITE_HOME": str(temp)},
        note="" if tools else _NO_TOOLS_NOTE,
    )


def _pi(setup: CliSetup, tools: bool, workdir: Path) -> RunOptions:
    """Return the options of a Pi turn.

    Args:
        setup: The parts of the user's setup that the run uses.
        tools: Whether the CLI may use tools.
        workdir: The turn's folder.

    Returns:
        The options.
    """
    args = []
    note = ""
    if not setup.instructions:
        args.append("--no-context-files")
        # The flag also drops the repository's own files, which are not a part of the user's setup.
        found = [name for name in ("AGENTS.md", "CLAUDE.md") if (workdir / name).is_file()]
        if tools and found:
            note = f"Before you start, read {found[0]} in the working folder and obey it."
    if not setup.skills:
        args.append("--no-skills")
    if not setup.hooks:
        args.append("--no-extensions")
    if not setup.mcp_servers or not tools:
        args.append("--no-mcp")
    if not tools:
        args.append("--no-tools")
    return RunOptions(args=tuple(args), turn_word="rpc", note=note)
