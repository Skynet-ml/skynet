"""List, switch and uninstall the plugins that the coding CLIs of this computer have.

A plugin is a bundle of skills and MCP servers. Claude Code, Codex and Antigravity each keep their
own copy, so plugins with one name are one entry here with a copy for each CLI. The list only reads
files. A change goes through the CLI's own command when it has one. The files are the truth: after
each change they are read again.

An MCP server entry can hold secrets. Only ``PluginServer.raw`` carries them, and ``summary`` never does.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from ..platform_compat import is_link, kill_tree, new_group_kwargs
from ..service_gateway.agents.skills import (
    SKILL_FILE,
    Skill,
    _add,
    _Found,
    _load_plugin,
    _merged_settings,
    _paths,
    _read_json,
    _skill_dirs,
    _synced_root,
)
from . import claude_policy, cli_settings, wsl_engine, wsl_home
from .claude_code import claude_env, find_cli, search_path
from .cli_probe import cli_folder_env
from .codex_cli import codex_env
from .trash import move_to_trash

logger = logging.getLogger(__name__)

CLAUDE = ("claude-code", "Claude Code")
CODEX = ("codex-cli", "Codex")
ANTIGRAVITY = ("antigravity", "Antigravity")
LOGO_TYPES = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MAX_LOGO_BYTES = 1_000_000
CHANGE_TIMEOUT_SECONDS = 60.0
# One change at a time, for installs too: each CLI rewrites its whole settings file.
CHANGE = threading.Lock()
_MANAGED_SETTINGS = claude_policy.MANAGED_FOLDER / "managed-settings.json"
_MANAGED_SERVERS = "managed-mcp.json"
# Only an id of this form goes into a command, so it can never be read as an option.
PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9_][A-Za-z0-9_.-]*")
_ENABLED_LINE_RE = re.compile(r"(\s*enabled\s*=\s*)(?:true|false)\b")


@dataclass(frozen=True)
class SkillFile:
    """One skill of a plugin.

    Attributes:
        name: Its name without the plugin's prefix.
        skill: The parsed skill.
    """

    name: str
    skill: Skill

    @property
    def id(self) -> str:
        """Return the id that the ``/local/skills/installed`` routes know."""
        return hashlib.sha256(wsl_home.name(self.skill.path).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class PluginServer:
    """One MCP server of a plugin.

    Attributes:
        name: Its name in the plugin.
        raw: Its entry as the CLI reads it, with the plugin's path variables filled in. It can hold secrets.
    """

    name: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class PluginCopy:
    """One CLI's copy of a plugin.

    Attributes:
        id: A stable id for the routes.
        slug: The CLI's logo slug.
        cli: The CLI's name.
        plugin_id: The CLI's own id: ``name@marketplace``, or the folder name in Antigravity.
        root: The plugin's folder.
        enabled: True when it is on in this CLI.
        skills: Its skills.
        servers: Its MCP servers; empty for a copy that works only in one project.
        server_files: The files of the servers that its manifest names.
        name: The plugin's name, which joins the copies.
        title: The name to show, or an empty string.
        description: One line, or an empty string.
        author: Who made it.
        marketplace: Where it comes from.
        version: Its version.
        logo: Its logo file.
        logo_dark: Its logo file for a dark screen.
        can_switch: False when Skynet cannot turn it on and off.
        can_uninstall: False when Skynet cannot remove it.
    """

    id: str
    slug: str
    cli: str
    plugin_id: str
    root: Path
    enabled: bool
    skills: tuple[SkillFile, ...]
    servers: tuple[PluginServer, ...]
    name: str
    title: str = ""
    description: str = ""
    author: str | None = None
    marketplace: str | None = None
    version: str | None = None
    logo: Path | None = None
    logo_dark: Path | None = None
    server_files: tuple[Path, ...] = ()
    can_switch: bool = False
    can_uninstall: bool = False


@dataclass(frozen=True)
class InstalledPlugin:
    """One plugin with its copy in each CLI.

    Attributes:
        id: The lower-case name in a form that a URL can hold.
        name: The name to show.
        copies: The copies, Claude Code first.
    """

    id: str
    name: str
    copies: tuple[PluginCopy, ...]

    @property
    def enabled(self) -> bool:
        """Tell whether any copy is on."""
        return any(copy.enabled for copy in self.copies)

    @property
    def description(self) -> str:
        """Return the first copy's description that is not empty."""
        return next((copy.description for copy in self.copies if copy.description), "")

    @property
    def author(self) -> str | None:
        """Return the first known author."""
        return next((copy.author for copy in self.copies if copy.author), None)

    def logo(self, *, dark: bool = False) -> Path | None:
        """Return the plugin's logo file.

        Args:
            dark: Prefer the logo for a dark screen.

        Returns:
            The file, or ``None`` when no copy has one.
        """
        light = next((copy.logo for copy in self.copies if copy.logo), None)
        on_dark = next((copy.logo_dark for copy in self.copies if copy.logo_dark), None)
        return (on_dark or light) if dark else (light or on_dark)


def places(home: Path | None, environ: Mapping[str, str] | None) -> tuple[Path, Mapping[str, str]]:
    """Fill in the defaults of the two arguments that say where the CLIs keep their files.

    Args:
        home: The user's home folder; the process home by default.
        environ: The environment; by default this process's own, with the folders that the user set in Skynet.

    Returns:
        The home folder and the environment. With neither argument and the engine in WSL, they are those of the Linux
        system, in the copy that :mod:`.wsl_home` keeps.

    Raises:
        OSError: The Linux system did not answer. The files of Windows are never the answer then.
    """
    if home is None and environ is None and wsl_engine.is_on():
        return wsl_home.view()
    if environ is None:
        environ = {**os.environ, **cli_folder_env("CLAUDE_CONFIG_DIR", "CODEX_HOME")}
    return (home or Path.home()).resolve(), environ


def claude_folder(home: Path, environ: Mapping[str, str]) -> Path:
    """Return Claude Code's folder.

    Args:
        home: The user's home folder.
        environ: The environment, which can move it.

    Returns:
        The folder.
    """
    return Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")


def codex_folder(home: Path, environ: Mapping[str, str]) -> Path:
    """Return the Codex folder.

    Args:
        home: The user's home folder.
        environ: The environment, which can move it.

    Returns:
        The folder.
    """
    return Path(environ.get("CODEX_HOME") or home / ".codex")


def slug_id(name: str) -> str:
    """Turn a plugin's name into the id that joins its copies.

    Args:
        name: The name.

    Returns:
        The lower-case name in a form that a URL can hold.
    """
    plain = re.sub(r"[^a-z0-9._-]+", "-", name.casefold()).strip("-.")
    return plain or hashlib.sha256(name.encode()).hexdigest()[:32]


def short_id(*parts: str) -> str:
    """Make a stable id from what names a thing.

    Args:
        parts: The parts of its name.

    Returns:
        32 characters.
    """
    return hashlib.sha256(":".join(parts).encode()).hexdigest()[:32]


def one_line(value: object) -> str:
    """Read a manifest text as one line.

    Args:
        value: The field value.

    Returns:
        The text, or an empty string for a value that is not text.
    """
    return " ".join(value.split()) if isinstance(value, str) else ""


def author_name(value: object) -> str | None:
    """Read a manifest's ``author`` field.

    Args:
        value: A name, or an object with a ``name``.

    Returns:
        The name, or ``None``.
    """
    return one_line(value.get("name") if isinstance(value, dict) else value) or None


def read_toml(path: Path) -> dict[str, Any]:
    """Read a TOML file.

    Args:
        path: The file.

    Returns:
        Its table, or ``{}`` when it is missing or not TOML.
    """
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def table(value: object) -> dict[str, Any]:
    """Read a value that must be an object.

    Args:
        value: The value.

    Returns:
        The value, or ``{}`` when it is something else.
    """
    return value if isinstance(value, dict) else {}


def inside(root: Path, value: object) -> Path | None:
    """Resolve a path from a manifest, which must stay in the plugin's folder.

    Args:
        root: The plugin's folder.
        value: The path as the manifest has it.

    Returns:
        The real path, or ``None`` for a path that leaves the folder, also through a link.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        path = (root / value).resolve()
        return path if path.is_relative_to(root.resolve()) else None
    except (OSError, ValueError, RuntimeError):
        return None


def logo_file(root: Path, *values: object) -> Path | None:
    """Find the first usable logo of a plugin.

    Args:
        root: The plugin's folder.
        values: The logo paths from its manifest, best first.

    Returns:
        An image file in the folder that is not too large, or ``None``.
    """
    for value in values:
        path = inside(root, value)
        try:
            if path and path.suffix.lower() in LOGO_TYPES and path.is_file() and path.stat().st_size <= MAX_LOGO_BYTES:
                return path
        except OSError:
            continue
    return None


def codex_manifest(root: Path) -> dict[str, Any]:
    """Read the manifest of a Codex plugin.

    Args:
        root: The plugin's folder.

    Returns:
        The manifest; Codex also takes a plugin that has only a Claude Code manifest.
    """
    return _read_json(root / ".codex-plugin" / "plugin.json") or _read_json(root / ".claude-plugin" / "plugin.json")


def claude_marketplaces(config: Path) -> dict[str, tuple[Path, list[dict[str, Any]]]]:
    """Read the marketplaces that Claude Code knows.

    Args:
        config: Claude Code's folder.

    Returns:
        Each marketplace's folder and its plugin entries, by the marketplace's name.
    """
    found = {}
    for name, known in _read_json(config / "plugins" / "known_marketplaces.json").items():
        location = table(known).get("installLocation")
        if isinstance(location, str) and location:
            plugins = _read_json(Path(location) / ".claude-plugin" / "marketplace.json").get("plugins")
            entries = [entry for entry in plugins if isinstance(entry, dict)] if isinstance(plugins, list) else []
            found[name] = (Path(location), entries)
    return found


def _skill_files(found: _Found) -> tuple[SkillFile, ...]:
    """Take the plugin's prefix off the skill names.

    Args:
        found: The skills of one plugin.

    Returns:
        The skills, sorted by name.
    """
    files = [SkillFile(skill.name.partition(":")[2] or skill.name, skill) for skill in found.skills]
    return tuple(sorted(files, key=lambda file: file.name.casefold()))


def _folder_skills(root: Path, name: str, listed: object) -> tuple[SkillFile, ...]:
    """Read the skills of a Codex or Antigravity plugin.

    Args:
        root: The plugin's folder.
        name: The plugin's name.
        listed: The manifest's ``skills`` field.

    Returns:
        The skills.
    """
    found = _Found()
    # A folder that is also in the manifest gives nothing twice, because ``_add`` knows its files.
    for folder in [root / "skills", *filter(None, (inside(root, path) for path in _paths(listed)))]:
        if (folder / SKILL_FILE).is_file():
            # The plugin's own folder has the version as its name.
            _add(found, name if folder.samefile(root) else f"{name}:{folder.name}", folder / SKILL_FILE, {})
            continue
        for skill, path in _skill_dirs(folder):
            _add(found, f"{name}:{skill}", path, {})
    return _skill_files(found)


def _server_entries(value: object, root: Path) -> dict[str, dict[str, Any]]:
    """Read MCP servers from any form that a manifest allows.

    Args:
        value: A map of servers, ``{"mcpServers": map}``, the path of a JSON file with one, or a list of these.
        root: The plugin's folder.

    Returns:
        The server entries by name. A web address and an ``.mcpb`` bundle give none.
    """
    if isinstance(value, list):
        return {name: raw for item in value for name, raw in _server_entries(item, root).items()}
    if isinstance(value, str):
        path = inside(root, value)
        value = _read_json(path) if path and path.suffix == ".json" else {}
    servers = table(value)
    servers = table(servers.get("mcpServers")) or servers
    return {name: raw for name, raw in servers.items() if isinstance(raw, dict)}


def _server_files(value: object, root: Path) -> tuple[Path, ...]:
    """List the files that ``_server_entries`` reads.

    Args:
        value: The servers in any form that a manifest allows.
        root: The plugin's folder.

    Returns:
        The paths.
    """
    if isinstance(value, list):
        return tuple(path for item in value for path in _server_files(item, root))
    path = inside(root, value) if isinstance(value, str) else None
    return (path,) if path and path.suffix == ".json" else ()


def _filled(value: Any, variables: Mapping[str, str]) -> Any:
    """Fill the plugin's path variables into a server entry.

    Args:
        value: The entry or a part of it.
        variables: The values by variable name.

    Returns:
        A copy with ``${NAME}`` replaced; other variables stay.
    """
    if isinstance(value, str):
        for name, text in variables.items():
            value = value.replace(f"${{{name}}}", text)
        return value
    if isinstance(value, dict):
        return {key: _filled(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item, variables) for item in value]
    return value


def _servers(
    entries: Mapping[str, dict[str, Any]], root: Path, variables: Mapping[str, str], *, own_cwd: bool
) -> tuple[PluginServer, ...]:
    """Make the servers of one copy ready for the MCP import.

    Args:
        entries: The server entries by name.
        root: The plugin's folder.
        variables: The plugin's path variables.
        own_cwd: The CLI reads a relative ``cwd`` from the plugin's folder.

    Returns:
        The servers.
    """
    servers = []
    for name, entry in entries.items():
        raw = _filled(entry, variables)
        if own_cwd and isinstance(raw.get("cwd"), str):
            folder = PurePosixPath(wsl_home.name(root)) if wsl_home.holds(root) else root
            raw["cwd"] = str(folder / raw["cwd"])
        servers.append(PluginServer(name, raw))
    return tuple(servers)


def _data_folder(folder: Path, plugin_id: str) -> str:
    """Return where a CLI lets a plugin keep its data.

    Args:
        folder: The CLI's folder.
        plugin_id: The plugin's id in the CLI.

    Returns:
        The path.
    """
    return wsl_home.name(folder / "plugins" / "data" / re.sub(r"[^a-zA-Z0-9_-]", "-", plugin_id))


@functools.lru_cache(maxsize=8)
def _program_from_shell(binary: str) -> str:
    """Ask the user's login shell for a program, one time, because a profile can take seconds.

    Args:
        binary: The program's name.

    Returns:
        Its path.

    Raises:
        FileNotFoundError: The shell does not have it. An error stays out of the cache, so a program that
            the user installs later, or a shell that was too slow, gets another try.
    """
    path = find_cli(binary)
    if path is None:
        raise FileNotFoundError(binary)
    return path


def find_program(binary: str) -> str | None:
    """Find the CLI program that the app uses.

    Args:
        binary: The program's name.

    Returns:
        Its path, or ``None`` when it is not on this Mac.
    """
    known = cli_settings.program_for(binary) or shutil.which(binary, path=search_path())
    if known:
        return known
    try:
        return _program_from_shell(binary)
    except FileNotFoundError:
        return None


def program_in(binary: str, home: Path) -> str | None:
    """Find the CLI program that works on the files of a home folder.

    Args:
        binary: The program's name.
        home: The home folder.

    Returns:
        Its path, in WSL for a home folder there; ``None`` when that system does not have it.
    """
    return wsl_home.program(binary) if wsl_home.holds(home) else find_program(binary)


def _managed_folder(home: Path) -> Path:
    """Return the folder with the organization's files for Claude Code.

    Args:
        home: The user's home folder.

    Returns:
        The folder of the system that has the home folder.
    """
    return wsl_home.managed_folder() if wsl_home.holds(home) else _MANAGED_SETTINGS.parent


def managed_files(home: Path, environ: Mapping[str, str]) -> list[Path]:
    """List the files with which an organization limits the plugins of Claude Code.

    Args:
        home: The user's home folder.
        environ: The environment, which can move Claude Code's folder.

    Returns:
        The paths; some may not exist.
    """
    folder = _managed_folder(home)
    return [*claude_policy.policy_files(folder, claude_folder(home, environ)), folder / _MANAGED_SERVERS]


def managed_settings(home: Path, environ: Mapping[str, str]) -> tuple[Mapping[str, Any], bool]:
    """Read the organization's settings for Claude Code.

    Args:
        home: The user's home folder.
        environ: The environment, which can move Claude Code's folder.

    Returns:
        The settings, and whether every file could be read.
    """
    return claude_policy.managed_settings(_managed_folder(home), claude_folder(home, environ))


def only_managed_servers() -> bool:
    """Tell whether the organization brings its own list of servers, and Claude Code then loads none of a plugin.

    Returns:
        Whether the file is there, also as a link that leads nowhere.
    """
    return os.path.lexists(_MANAGED_SETTINGS.parent / _MANAGED_SERVERS)


def _claude_copies(home: Path, environ: Mapping[str, str], only: str | None) -> Iterable[PluginCopy]:
    """Read the plugins of Claude Code: the installed ones, then the ones that the account syncs.

    Args:
        home: The user's home folder.
        environ: The environment, which can move Claude Code's folder.
        only: Read just the plugin with this id.

    Yields:
        The copies.
    """
    config = claude_folder(home, environ)
    settings = _merged_settings(config, [])
    enabled, overrides = settings["enabledPlugins"], settings["skillOverrides"]
    managed = table(managed_settings(home, environ)[0].get("enabledPlugins"))
    entries = {
        f"{entry.get('name')}@{marketplace}": entry
        for marketplace, (_, plugins) in claude_marketplaces(config).items()
        for entry in plugins
    }

    def copy(plugin_id: str, root: Path, name: str, data_id: str, **fields: Any) -> PluginCopy:
        """Read one plugin folder.

        Args:
            plugin_id: The plugin as ``name@marketplace``.
            root: Its folder.
            name: Its name.
            data_id: What names its data folder.
            fields: The fields that do not come from the folder.

        Returns:
            The copy.
        """
        entry = entries.get(plugin_id, {})
        manifest = _read_json(root / ".claude-plugin" / "plugin.json") or _read_json(root / "plugin.json")
        about = {**entry, **manifest}
        found = _Found()
        _load_plugin(found, root, name, overrides, entry)
        variables = {"CLAUDE_PLUGIN_ROOT": wsl_home.name(root), "CLAUDE_PLUGIN_DATA": _data_folder(config, data_id)}
        raw = {
            **_server_entries(".mcp.json", root),
            **_server_entries(entry.get("mcpServers"), root),
            **_server_entries(manifest.get("mcpServers"), root),
        }
        logo = logo_file(root, about.get("icon"), about.get("logo"))
        everywhere = fields.pop("everywhere", True)
        return PluginCopy(
            slug=CLAUDE[0],
            cli=CLAUDE[1],
            plugin_id=plugin_id,
            root=root,
            skills=_skill_files(found),
            servers=_servers(raw, root, variables, own_cwd=False) if everywhere else (),
            server_files=_server_files([entry.get("mcpServers"), manifest.get("mcpServers")], root),
            name=name,
            title=one_line(about.get("displayName")),
            description=one_line(about.get("description")),
            author=author_name(about.get("author")),
            logo=logo,
            **fields,
        )

    installed = table(_read_json(config / "plugins" / "installed_plugins.json").get("plugins"))
    for plugin_id, value in sorted(installed.items()):
        records = [
            record
            for record in (value if isinstance(value, list) else [value])
            if isinstance(record, dict) and isinstance(record.get("installPath"), str) and record["installPath"]
        ]
        if not records:
            continue
        name, _, marketplace = plugin_id.partition("@")
        if only not in (None, slug_id(name)):
            continue
        record = next((record for record in records if record.get("scope", "user") == "user"), records[0])
        scope = str(record.get("scope") or "user")
        version = one_line(record.get("version"))
        # A project's settings, or the owner of the Mac, decide about the other plugins.
        can_change = bool(
            scope == "user"
            and plugin_id not in managed
            and PLUGIN_ID_RE.fullmatch(plugin_id)
            and program_in("claude", home)
        )
        yield copy(
            plugin_id,
            Path(record["installPath"]),
            name,
            plugin_id,
            id=short_id(CLAUDE[0], scope, plugin_id),
            enabled=managed.get(plugin_id, enabled.get(plugin_id)) is not False,
            marketplace=marketplace or None,
            version=None if version == "unknown" else version or None,
            can_switch=can_change,
            can_uninstall=can_change,
            everywhere=scope in ("user", "managed"),
        )
    # Claude Code keeps its global state in the config folder only when CLAUDE_CONFIG_DIR moves it.
    state_file = config / ".claude.json" if environ.get("CLAUDE_CONFIG_DIR") else home / ".claude.json"
    if (synced := _synced_root(config, state_file)) is None:
        return
    for folder in sorted(path for path in synced.iterdir() if path.is_dir()):
        name = folder.name.split("~", 1)[0]
        if only not in (None, slug_id(name)):
            continue
        meta = _read_json(synced / f"{folder.name}.meta.json")
        marketplace = one_line(meta.get("marketplace_name"))
        plugin_id = f"{name}@{marketplace}"
        # The account owns these plugins, and it would bring one back after an uninstall.
        yield copy(
            plugin_id,
            folder,
            name,
            f"{name}-synced",
            id=short_id(CLAUDE[0], "synced", plugin_id),
            enabled=meta.get("installation_preference") != "disabled"
            and managed.get(plugin_id, enabled.get(plugin_id)) is not False,
            marketplace=marketplace or None,
            version=one_line(meta.get("version")) or None,
        )


def _codex_copies(home: Path, environ: Mapping[str, str], only: str | None) -> Iterable[PluginCopy]:
    """Read the plugins in the Codex settings file.

    Args:
        home: The user's home folder.
        environ: The environment, which can move the Codex folder.
        only: Read just the plugin with this id.

    Yields:
        The copies. A plugin that Codex downloaded but does not have in its settings is not one.
    """
    codex = codex_folder(home, environ)
    for plugin_id, value in sorted(table(read_toml(codex / "config.toml").get("plugins")).items()):
        name, _, marketplace = plugin_id.partition("@")
        if not isinstance(value, dict) or not PLUGIN_ID_RE.fullmatch(plugin_id):
            continue
        if only not in (None, slug_id(name)):
            continue
        try:
            versions = [path for path in (codex / "plugins" / "cache" / marketplace / name).iterdir() if path.is_dir()]
            root = max(versions, key=lambda path: path.stat().st_mtime)
        except (OSError, ValueError):
            continue
        manifest = codex_manifest(root)
        interface = table(manifest.get("interface"))
        folder, data = wsl_home.name(root), _data_folder(codex, plugin_id)
        variables = {
            "PLUGIN_ROOT": folder,
            "PLUGIN_DATA": data,
            "CLAUDE_PLUGIN_ROOT": folder,
            "CLAUDE_PLUGIN_DATA": data,
        }
        raw = _server_entries(manifest.get("mcpServers") or ".mcp.json", root)
        for server, choice in table(value.get("mcp_servers")).items():
            if server in raw:
                # The user's own switches for a plugin's server and its tools.
                raw[server] = {**raw[server], **table(choice)}
        yield PluginCopy(
            id=short_id(CODEX[0], "user", plugin_id),
            slug=CODEX[0],
            cli=CODEX[1],
            plugin_id=plugin_id,
            root=root,
            enabled=value.get("enabled") is not False,
            skills=_folder_skills(root, name, manifest.get("skills")),
            servers=_servers(raw, root, variables, own_cwd=True),
            server_files=_server_files(manifest.get("mcpServers"), root),
            name=name,
            title=one_line(interface.get("displayName")),
            description=one_line(interface.get("shortDescription")) or one_line(manifest.get("description")),
            author=one_line(interface.get("developerName")) or author_name(manifest.get("author")),
            marketplace=marketplace,
            version=one_line(manifest.get("version")) or None,
            logo=logo_file(root, interface.get("logo"), interface.get("composerIcon")),
            logo_dark=logo_file(root, interface.get("logoDark")),
            can_switch=True,
            can_uninstall=program_in("codex", home) is not None,
        )


def _antigravity_copies(home: Path) -> Iterable[PluginCopy]:
    """Read the plugin folders of Antigravity.

    Args:
        home: The user's home folder.

    Yields:
        The copies.
    """
    config = home / ".gemini" / "config"
    choices = table(_read_json(config / "config.json").get("plugins"))
    try:
        folders = sorted(path for path in (config / "plugins").iterdir() if path.is_dir())
    except OSError:
        return
    for root in folders:
        manifest = _read_json(root / "plugin.json")
        if not manifest:
            continue
        name = one_line(manifest.get("name")) or root.name
        yield PluginCopy(
            id=short_id(ANTIGRAVITY[0], "user", root.name),
            slug=ANTIGRAVITY[0],
            cli=ANTIGRAVITY[1],
            plugin_id=root.name,
            root=root,
            enabled=table(choices.get(root.name)).get("enabled") is not False,
            skills=_folder_skills(root, name, None),
            servers=_servers(_server_entries("mcp_config.json", root), root, {}, own_cwd=True),
            name=name,
            title=one_line(manifest.get("displayName")),
            description=one_line(manifest.get("description")),
            author=author_name(manifest.get("author")),
            version=one_line(manifest.get("version")) or None,
            logo=logo_file(root, manifest.get("logo")),
            can_switch=True,
            can_uninstall=True,
        )


def installed_plugins(
    *, home: Path | None = None, environ: Mapping[str, str] | None = None, only: str | None = None
) -> list[InstalledPlugin]:
    """List the plugins of every CLI, each name one time.

    Args:
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.
        only: Read just the plugin with this id.

    Returns:
        The plugins, sorted by name. Plugins that are off are in the list too.
    """
    home, environ = places(home, environ)
    copies: dict[str, list[PluginCopy]] = {}
    for copy in [
        *_claude_copies(home, environ, only),
        *_codex_copies(home, environ, only),
        *_antigravity_copies(home),
    ]:
        if only in (None, slug_id(copy.name)):
            copies.setdefault(slug_id(copy.name), []).append(copy)
    plugins = [
        InstalledPlugin(key, next((copy.title for copy in group if copy.title), group[0].name), tuple(group))
        for key, group in copies.items()
    ]
    return sorted(plugins, key=lambda plugin: plugin.name.casefold())


def plugin_files(home: Path, environ: Mapping[str, str]) -> list[Path]:
    """List the files and folders whose change means that the plugins must be read again.

    Args:
        home: The user's home folder.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The paths; some may not exist.
    """
    claude, codex = claude_folder(home, environ), codex_folder(home, environ)
    antigravity = home / ".gemini" / "config"
    return [
        *managed_files(home, environ),
        claude / "settings.json",
        claude / "plugins" / "installed_plugins.json",
        claude / "plugins" / "known_marketplaces.json",
        *sorted((claude / "plugins" / "synced").glob("*")),
        codex / "config.toml",
        *sorted((codex / "plugins" / "cache").glob("*/*")),
        antigravity / "config.json",
        antigravity / "plugins",
        *sorted((antigravity / "plugins").glob("*/mcp_config.json")),
    ]


def server_address(raw: Mapping[str, Any]) -> tuple[str, str | None]:
    """Say what a server is without a secret: a URL's path and query, and arguments, can hold one.

    Args:
        raw: The server's entry.

    Returns:
        ``http`` and the host, or ``stdio`` and the program's name; ``None`` for an unknown one.
    """
    url = raw.get("url") or raw.get("serverUrl") or raw.get("httpUrl")
    if isinstance(url, str) and url:
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        return "http", None if host and "$" in host else host
    command = raw.get("command")
    words = command if isinstance(command, list) else [command]
    program = words[0] if words and isinstance(words[0], str) else ""
    if not Path(program).is_absolute():
        program = (program.split() or [""])[0]
    name = Path(program).name
    return "stdio", None if not name or "=" in name or "$" in name else name


def summary(plugin: InstalledPlugin) -> dict[str, Any]:
    """Describe one plugin for the screen.

    Args:
        plugin: The plugin.

    Returns:
        ``{id, name, description, author, has_logo, enabled, copies, skills, servers}``. A skill or a server
        that two copies have is one row. Its ``can_sync`` says if the sync looks at it.
    """
    skills: dict[str, dict[str, Any]] = {}
    servers: dict[str, dict[str, Any]] = {}
    for copy in plugin.copies:
        source = {"slug": copy.slug, "name": copy.cli}
        for file in copy.skills:
            row = {
                "id": file.id,
                "name": file.name,
                "description": file.skill.description,
                "sources": [],
                "can_sync": False,
            }
            shown = skills.setdefault(file.name, row)
            # The sync reads only the copies that are on. It sends the folder of a skill, and a command is one file.
            if copy.enabled and file.skill.path.name == SKILL_FILE:
                shown["can_sync"] = True
            sources = shown["sources"]
            if source not in sources:
                sources.append(source)
        for server in copy.servers:
            kind, address = server_address(server.raw)
            row = {"name": server.name, "type": kind, "address": address, "can_sync": False}
            shown = servers.setdefault(server.name, row)
            if copy.enabled and kind == "http":
                shown["can_sync"] = True
    return {
        "id": plugin.id,
        "name": plugin.name,
        "description": plugin.description,
        "author": plugin.author,
        "has_logo": plugin.logo() is not None,
        "enabled": plugin.enabled,
        "copies": [
            {
                "id": copy.id,
                "slug": copy.slug,
                "cli": copy.cli,
                "marketplace": copy.marketplace,
                "version": copy.version,
                "enabled": copy.enabled,
                "can_switch": copy.can_switch,
                "can_uninstall": copy.can_uninstall,
            }
            for copy in plugin.copies
        ],
        "skills": sorted(skills.values(), key=lambda row: row["name"].casefold()),
        "servers": sorted(servers.values(), key=lambda row: row["name"].casefold()),
    }


def find_plugin(
    plugin_id: str, *, home: Path | None = None, environ: Mapping[str, str] | None = None
) -> InstalledPlugin | None:
    """Find one plugin of the list.

    Args:
        plugin_id: Its id.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The plugin, or ``None`` when it is gone.
    """
    return next(iter(installed_plugins(home=home, environ=environ, only=plugin_id)), None)


def _run(args: list[str], *, env: dict[str, str], cwd: Path, timeout: float) -> int:
    """Run one CLI command with no shell and no input.

    Args:
        args: The program and its arguments.
        env: Its whole environment.
        cwd: Its folder.
        timeout: The most seconds it may take.

    Returns:
        The exit code.

    Raises:
        OSError: It did not start or took too long.
    """
    process = subprocess.Popen(
        args,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **new_group_kwargs(),
    )
    try:
        return process.wait(timeout)
    except subprocess.TimeoutExpired as error:
        # A plugin command starts git; without the group kill, git would go on alone.
        kill_tree(process)
        process.wait()
        raise TimeoutError(args[0]) from error


def run_cli(
    binary: str, *args: str, home: Path, environ: Mapping[str, str], timeout: float = CHANGE_TIMEOUT_SECONDS
) -> int:
    """Run a plugin command of a CLI on the same folders that this module reads.

    The caller must read the files again to see what changed.

    Args:
        binary: ``claude`` or ``codex``.
        args: The arguments.
        home: The user's home folder.
        environ: The environment that names the CLI folders.
        timeout: The most seconds it may take.

    Returns:
        The exit code.

    Raises:
        OSError: The program is missing, did not start or took too long.
    """
    program = program_in(binary, home)
    if program is None:
        raise FileNotFoundError(binary)
    if wsl_home.holds(home):
        code = wsl_home.run([program, *args], timeout)
        logger.info("%s %s in WSL ended with code %d", binary, " ".join(args[:2]), code)
        return code
    folder = "CLAUDE_CONFIG_DIR" if binary == "claude" else "CODEX_HOME"
    env = {**(claude_env() if binary == "claude" else codex_env()), "HOME": str(home), "GIT_TERMINAL_PROMPT": "0"}
    env.pop(folder, None)
    if environ.get(folder):
        env[folder] = environ[folder]
    # The output can hold a token from a git address, so only the exit code is in the log.
    code = _run([program, *args], env=env, cwd=home, timeout=timeout)
    logger.info("%s %s ended with code %d", binary, " ".join(args[:2]), code)
    return code


def _replace_file(path: Path, before: bytes | None, text: str) -> None:
    """Replace a settings file in one step.

    Args:
        path: The file.
        before: What it held when the caller read it; ``None`` for a new file.
        text: The new content.

    Raises:
        OSError: The file cannot change, or a CLI changed it in the meantime.
    """
    if wsl_home.holds(path):
        wsl_home.write(path, before, text)
        return
    descriptor, draft = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(text.encode())
        if before is not None:
            shutil.copymode(path, draft)
        if (path.read_bytes() if path.exists() else None) != before:
            raise OSError("changed")
        Path(draft).replace(path)
    except BaseException:
        Path(draft).unlink(missing_ok=True)
        raise


def _switch_codex(path: Path, plugin_id: str, enabled: bool) -> None:
    """Change only the ``enabled`` value of one plugin in the Codex settings file.

    Codex has no command for it. The file holds the user's comments and order, so every other byte stays.

    Args:
        path: The settings file.
        plugin_id: The plugin as ``name@marketplace``.
        enabled: The new value.

    Raises:
        OSError: The file has a form that this cannot change safely.
    """
    path = path.resolve()
    before = path.read_bytes()
    try:
        text = before.decode()
        wanted = tomllib.loads(text)
        wanted["plugins"][plugin_id]["enabled"] = enabled
    except (ValueError, KeyError, TypeError) as error:
        raise OSError("config.toml") from error
    value = "true" if enabled else "false"
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("[") or not _is_table(line, plugin_id):
            continue
        end = next((n for n in range(index + 1, len(lines)) if lines[n].lstrip().startswith("[")), len(lines))
        row = next((n for n in range(index + 1, end) if _ENABLED_LINE_RE.match(lines[n])), None)
        if row is None:
            ending = "\r" if line.endswith("\r") else ""
            changed = [*lines[: index + 1], f"enabled = {value}{ending}", *lines[index + 1 :]]
        else:
            changed = [*lines[:row], _ENABLED_LINE_RE.sub(rf"\g<1>{value}", lines[row], count=1), *lines[row + 1 :]]
        result = "\n".join(changed)
        try:
            # A line of a long text can look like the table, so only the whole file decides.
            good = tomllib.loads(result) == wanted
        except ValueError:
            good = False
        if good:
            _replace_file(path, before, result)
            return
    raise OSError("config.toml")


def _is_table(line: str, plugin_id: str) -> bool:
    """Tell whether a line starts the table of one plugin.

    Args:
        line: A line of the Codex settings file.
        plugin_id: The plugin as ``name@marketplace``.

    Returns:
        True for its table, in any way that TOML can write the name.
    """
    try:
        return tomllib.loads(line.rstrip("\r")) == {"plugins": {plugin_id: {}}}
    except ValueError:
        return False


def _change_antigravity(path: Path, change: Callable[[dict[str, Any]], object]) -> None:
    """Change the ``plugins`` part of the Antigravity settings file.

    Args:
        path: The settings file.
        change: Changes the ``plugins`` object in its place.

    Raises:
        OSError: The file is not a JSON object, or it cannot change.
    """
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.read_bytes() if path.exists() else None
    try:
        data = json.loads(before) if before is not None else {}
    except ValueError as error:
        raise OSError("config.json") from error
    if not isinstance(data, dict) or not isinstance(data.setdefault("plugins", {}), dict):
        raise OSError("config.json")
    change(data["plugins"])
    _replace_file(path, before, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _switch_copy(copy: PluginCopy, enabled: bool, home: Path, environ: Mapping[str, str]) -> None:
    """Turn one copy on or off.

    Args:
        copy: The copy.
        enabled: True to turn it on.
        home: The user's home folder.
        environ: The environment that names the CLI folders.

    Raises:
        OSError: The command or the file did not work.
    """
    if copy.slug == CLAUDE[0]:
        verb = "enable" if enabled else "disable"
        run_cli("claude", "plugin", verb, copy.plugin_id, "--scope", "user", home=home, environ=environ)
    elif copy.slug == CODEX[0]:
        _switch_codex(codex_folder(home, environ) / "config.toml", copy.plugin_id, enabled)
    else:

        def change(plugins: dict[str, Any]) -> None:
            """Set the switch and keep what else Antigravity knows about the plugin.

            Args:
                plugins: The ``plugins`` object of the settings file.
            """
            plugins[copy.plugin_id] = {**table(plugins.get(copy.plugin_id)), "enabled": enabled}

        _change_antigravity(home / ".gemini" / "config" / "config.json", change)


def _uninstall_copy(copy: PluginCopy, home: Path, environ: Mapping[str, str]) -> None:
    """Remove one copy.

    Args:
        copy: The copy.
        home: The user's home folder.
        environ: The environment that names the CLI folders.

    Raises:
        OSError: The command or a file did not work.
    """
    if copy.slug == CLAUDE[0]:
        args = ("plugin", "uninstall", copy.plugin_id, "--scope", "user", "--keep-data")
        run_cli("claude", *args, home=home, environ=environ)
    elif copy.slug == CODEX[0]:
        run_cli("codex", "plugin", "remove", copy.plugin_id, home=home, environ=environ)
    else:
        if wsl_home.holds(copy.root):
            wsl_home.remove([copy.root])
        elif is_link(copy.root):
            copy.root.unlink()
        else:
            move_to_trash([copy.root])
        settings_file = home / ".gemini" / "config" / "config.json"
        if copy.plugin_id in table(_read_json(settings_file).get("plugins")):
            _change_antigravity(settings_file, lambda plugins: plugins.pop(copy.plugin_id, None))


def _change_copies(
    plugin_id: str,
    copy_id: str | None,
    home: Path,
    environ: Mapping[str, str],
    *,
    allowed: Callable[[PluginCopy], bool],
    done: Callable[[PluginCopy | None], bool],
    change: Callable[[PluginCopy], None],
) -> InstalledPlugin | None:
    """Change one copy, or every copy that Skynet can change, and check the result in the files.

    Args:
        plugin_id: The plugin's id.
        copy_id: The one copy to change, or ``None`` for all.
        home: The user's home folder.
        environ: The environment that names the CLI folders.
        allowed: Tells whether Skynet can change a copy.
        done: Tells whether a copy is as the user wants it; it gets ``None`` for a copy that is gone.
        change: Changes one copy.

    Returns:
        The plugin after the change, or ``None`` when no copy is left.

    Raises:
        LookupError: There is no such plugin or copy.
        OSError: No copy can change, or one did not change. The others keep their change.
    """
    with CHANGE:
        plugin = find_plugin(plugin_id, home=home, environ=environ)
        copies = [copy for copy in plugin.copies if copy_id in (None, copy.id)] if plugin else []
        if not copies:
            raise LookupError(plugin_id)
        targets = [copy for copy in copies if allowed(copy)]
        if not targets:
            raise PermissionError(plugin_id)
        for copy in targets:
            if done(copy):
                continue
            try:
                change(copy)
            except OSError as error:
                # The files below tell what failed; the other copies still get their change.
                logger.warning("A plugin change in %s failed: %s", copy.cli, type(error).__name__)
        plugin = find_plugin(plugin_id, home=home, environ=environ)
        now = {copy.id: copy for copy in plugin.copies} if plugin else {}
        if not all(done(now.get(copy.id)) for copy in targets):
            raise OSError(plugin_id)
        return plugin


def set_enabled(
    plugin_id: str,
    enabled: bool,
    *,
    copy_id: str | None = None,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> InstalledPlugin | None:
    """Turn a plugin on or off, in one CLI or in every CLI that has it.

    Args:
        plugin_id: The plugin's id.
        enabled: True to turn it on.
        copy_id: The one copy to change, or ``None`` for all that Skynet can change.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The plugin after the change.

    Raises:
        LookupError: There is no such plugin or copy.
        OSError: A copy did not change.
    """
    home, environ = places(home, environ)
    return _change_copies(
        plugin_id,
        copy_id,
        home,
        environ,
        allowed=lambda copy: copy.can_switch,
        done=lambda copy: copy is not None and copy.enabled == enabled,
        change=lambda copy: _switch_copy(copy, enabled, home, environ),
    )


def uninstall(
    plugin_id: str,
    *,
    copy_id: str | None = None,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> InstalledPlugin | None:
    """Uninstall a plugin from one CLI or from every CLI that has it.

    Args:
        plugin_id: The plugin's id.
        copy_id: The one copy to remove, or ``None`` for all that Skynet can remove.
        home: The user's home folder; the process home by default.
        environ: The environment, which can move the Claude Code and Codex folders.

    Returns:
        The plugin with the copies that are left, or ``None`` when it is gone.

    Raises:
        LookupError: There is no such plugin or copy.
        OSError: A copy is still there.
    """
    home, environ = places(home, environ)
    return _change_copies(
        plugin_id,
        copy_id,
        home,
        environ,
        allowed=lambda copy: copy.can_uninstall,
        done=lambda copy: copy is None,
        change=lambda copy: _uninstall_copy(copy, home, environ),
    )
