"""A fake home folder with CLI plugins, and fake ``claude`` and ``codex`` commands that change it."""

from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ...config import settings
from .. import installed_plugins, wsl_home
from . import fake_wsl

SKILL = "---\nname: {name}\ndescription: Does {name}.\n---\nBody of {name}.\n"


def write(path: Path, data: Any) -> Path:
    """Write a file and its folders.

    Args:
        path: The file.
        data: Its text, or data to write as JSON.

    Returns:
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def read(path: Path) -> dict[str, Any]:
    """Read a JSON file.

    Args:
        path: The file.

    Returns:
        Its object, or ``{}`` when there is no file.
    """
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


@dataclass
class PluginHome:
    """The fake home folder.

    Attributes:
        home: The folder.
        commands: Each command that a CLI got, without the program's folder.
        envs: The environment of each command.
        broken: True to make every command fail and change nothing.
    """

    home: Path
    commands: list[list[str]] = field(default_factory=list)
    envs: list[dict[str, str]] = field(default_factory=list)
    broken: bool = False

    @property
    def claude(self) -> Path:
        """Return Claude Code's folder."""
        return self.home / ".claude"

    @property
    def codex(self) -> Path:
        """Return the Codex folder."""
        return self.home / ".codex"

    @property
    def antigravity(self) -> Path:
        """Return Antigravity's config folder."""
        return self.home / ".gemini" / "config"

    def fill(self, root: Path, manifest: str, servers: dict[str, Any] | None = None, **fields: Any) -> Path:
        """Write the files of one plugin.

        Args:
            root: The plugin's folder.
            manifest: The manifest's path in it.
            servers: Its MCP servers.
            **fields: The fields of the manifest.

        Returns:
            The plugin's folder.
        """
        write(root / manifest, fields)
        write(root / "skills" / "tidy" / "SKILL.md", SKILL.format(name="tidy"))
        if servers is not None:
            name = "mcp_config.json" if manifest == "plugin.json" else ".mcp.json"
            write(root / name, {"mcpServers": servers})
        return root

    def add_claude(
        self,
        name: str = "acme",
        marketplace: str = "tools",
        servers: dict[str, Any] | None = None,
        scope: str = "user",
        **fields: Any,
    ) -> Path:
        """Install a plugin in Claude Code.

        Args:
            name: The plugin's name.
            marketplace: Its marketplace.
            servers: Its MCP servers.
            scope: The scope of the install.
            **fields: More fields of its manifest.

        Returns:
            The plugin's folder.
        """
        root = self.claude / "plugins" / "cache" / marketplace / name / "1.0"
        self.fill(root, ".claude-plugin/plugin.json", servers, name=name, **fields)
        file = self.claude / "plugins" / "installed_plugins.json"
        plugins = read(file).get("plugins", {})
        plugins[f"{name}@{marketplace}"] = [{"scope": scope, "installPath": str(root), "version": "1.0"}]
        write(file, {"version": 2, "plugins": plugins})
        return root

    def add_codex(
        self,
        name: str = "acme",
        marketplace: str = "tools",
        servers: dict[str, Any] | None = None,
        enabled: bool = True,
        **fields: Any,
    ) -> Path:
        """Install a plugin in Codex.

        Args:
            name: The plugin's name.
            marketplace: Its marketplace.
            servers: Its MCP servers.
            enabled: True when it is on.
            **fields: More fields of its manifest.

        Returns:
            The plugin's folder.
        """
        root = self.codex / "plugins" / "cache" / marketplace / name / "1.0"
        self.fill(root, ".codex-plugin/plugin.json", servers, name=name, **fields)
        config = self.codex / "config.toml"
        text = config.read_text(encoding="utf-8") if config.exists() else ""
        write(config, f'{text}\n[plugins."{name}@{marketplace}"]\nenabled = {str(enabled).lower()}\n')
        return root

    def add_antigravity(self, name: str = "acme", servers: dict[str, Any] | None = None, **fields: Any) -> Path:
        """Put a plugin folder in Antigravity.

        Args:
            name: The plugin's name.
            servers: Its MCP servers.
            **fields: More fields of its manifest.

        Returns:
            The plugin's folder.
        """
        return self.fill(self.antigravity / "plugins" / name, "plugin.json", servers, name=name, **fields)

    def add_marketplace(self, entries: list[dict[str, Any]], name: str = "tools", source: Any = None) -> Path:
        """Give Claude Code a marketplace.

        Args:
            entries: Its plugins.
            name: Its name.
            source: Where Claude Code took it from.

        Returns:
            The marketplace's folder.
        """
        folder = self.claude / "plugins" / "marketplaces" / name
        write(folder / ".claude-plugin" / "marketplace.json", {"name": name, "plugins": entries})
        file = self.claude / "plugins" / "known_marketplaces.json"
        write(file, {**read(file), name: {"installLocation": str(folder), "source": source or {}}})
        return folder

    def add_codex_marketplace(self, entries: list[Any], name: str = "openai") -> Path:
        """Give Codex its own marketplace.

        Args:
            entries: Its plugins.
            name: Its name.

        Returns:
            The marketplace's folder.
        """
        folder = self.codex / ".tmp" / "plugins"
        write(folder / ".agents" / "plugins" / "marketplace.json", {"name": name, "plugins": entries})
        return folder

    def run(self, args: list[str], *, env: dict[str, str], cwd: Path, timeout: float) -> int:
        """Stand in for a CLI: change the same files that the real command changes.

        Args:
            args: The program and its arguments.
            env: Its environment.
            cwd: Its folder.
            timeout: Not used.

        Returns:
            The exit code.
        """
        binary = Path(args[0]).name
        self.commands.append([binary, *args[1:]])
        self.envs.append(env)
        if self.broken:
            return 1
        verb, target = args[2], args[3]
        name, _, marketplace = target.partition("@")
        if verb == "marketplace" and binary == "claude":
            self.add_marketplace([], "added")
        elif verb == "marketplace":
            write(self.codex / "config.toml", '[marketplaces.added]\nsource_type = "git"\n')
        elif verb in ("enable", "disable"):
            file = self.claude / "settings.json"
            settings = read(file)
            settings.setdefault("enabledPlugins", {})[target] = verb == "enable"
            write(file, settings)
        elif verb == "uninstall":
            file = self.claude / "plugins" / "installed_plugins.json"
            data = read(file)
            del data["plugins"][target]
            write(file, data)
        elif verb == "remove":
            config = self.codex / "config.toml"
            table = rf'\[plugins\."{re.escape(target)}"\]\nenabled = \w+\n'
            write(config, re.sub(table, "", config.read_text(encoding="utf-8")))
        elif binary == "claude":
            self.add_claude(name, marketplace)
        else:
            self.add_codex(name, marketplace)
        return 0


def make_plugin_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Make the fake home folder and replace every way to the real CLIs.

    Args:
        home: Where to make it.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    home.mkdir(exist_ok=True)
    fake = PluginHome(home.resolve())
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(installed_plugins, "_MANAGED_SETTINGS", home / "managed" / "managed-settings.json")
    monkeypatch.setattr(installed_plugins, "_run", fake.run)
    monkeypatch.setattr(installed_plugins, "find_program", lambda binary: f"/fake/{binary}")
    return fake


def make_linux_home(folder: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Put the engine in the stand-in Linux system, with fake CLIs that change the files there.

    The home folder of Windows has one skill and one plugin that no list may show.

    Args:
        folder: A temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The home folder in the Linux system. ``calls.jsonl`` in ``folder`` gets each command and its folders.
    """
    if shutil.which("node") is None:
        pytest.skip("needs Node.js")
    folder = folder.resolve()
    windows = make_plugin_home(folder / "windows", monkeypatch)
    windows.add_claude("windows-plugin")
    write(windows.claude / "skills" / "windows-skill" / "SKILL.md", SKILL.format(name="windows-skill"))
    monkeypatch.setattr(installed_plugins, "find_program", lambda binary: None)
    monkeypatch.setattr(settings, "local_state_dir", str(folder / "state"))
    (folder / "linux").mkdir()
    home = fake_wsl.turn_on(monkeypatch, folder / "linux")
    programs = folder / "bin"
    for binary in ("claude", "codex"):
        program = write(
            programs / binary,
            f"#!{sys.executable}\n"
            "import json, os, sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(__file__).parents[3])!r})\n"
            "from core.local.tests.plugin_home import PluginHome\n"
            f"with open({str(folder / 'calls.jsonl')!r}, 'a') as file:\n"
            "    variables = {key: os.environ.get(key) for key in ('HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME')}\n"
            "    file.write(json.dumps([Path(sys.argv[0]).name, sys.argv[1:], variables]) + '\\n')\n"
            "sys.exit(PluginHome(Path(os.environ['HOME'])).run(sys.argv, env={}, cwd=Path(), timeout=0))\n",
        )
        program.chmod(0o755)
    monkeypatch.setattr(settings, "engine_wsl_path", f"{programs}:/usr/bin:/bin")
    monkeypatch.setattr(wsl_home, "_MANAGED", str(folder / "etc"))
    monkeypatch.setattr(wsl_home, "_FRESH_SECONDS", 0.0)
    for name, value in {"base": None, "key": (), "look": wsl_home._Look(), "until": 0.0, "failed": 0.0}.items():
        monkeypatch.setattr(wsl_home._Copy, name, value)
    return PluginHome(home)
