"""Tests for the list of the CLIs' plugins, their switches and their uninstall."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from .. import installed_plugins
from .plugin_home import SKILL, PluginHome, make_plugin_home, read, write

_RUN = installed_plugins._run
PNG = b"\x89PNG\r\n\x1a\n"
SECRET = "fake-secret-value-1"


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give a fake home folder with no plugins.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    return make_plugin_home(tmp_path / "home", monkeypatch)


def _one() -> installed_plugins.InstalledPlugin:
    """Return the only plugin of the list."""
    (plugin,) = installed_plugins.installed_plugins()
    return plugin


def test_one_plugin_in_three_clis_is_one_row(fake: PluginHome) -> None:
    """The copies of one name join; a skill and a server that two copies have are one row."""
    server = {"files": {"command": "npx", "args": ["-y", "files-mcp"]}}
    fake.add_claude("Acme", servers=server, displayName="Acme Tools", description="For\n acme.", author={"name": "A"})
    fake.add_codex("acme", servers=server, enabled=False)
    fake.add_antigravity("ACME")

    row = installed_plugins.summary(_one())

    assert (row["id"], row["name"], row["description"], row["author"]) == ("acme", "Acme Tools", "For acme.", "A")
    assert [(copy["cli"], copy["enabled"], copy["can_switch"]) for copy in row["copies"]] == [
        ("Claude Code", True, True),
        ("Codex", False, True),
        ("Antigravity", True, True),
    ]
    assert [skill["name"] for skill in row["skills"]] == ["tidy"]
    assert len(row["skills"][0]["sources"]) == 3
    assert row["servers"] == [{"name": "files", "type": "stdio", "address": "npx", "can_sync": False}]


def test_a_command_is_told_apart_from_a_skill(fake: PluginHome) -> None:
    """The page needs it, because a command does not sync."""
    root = fake.add_claude()
    (root / "commands").mkdir()
    (root / "commands" / "ship.md").write_text("---\ndescription: Ship it\n---\nShip.")

    rows = installed_plugins.summary(_one())["skills"]

    assert {row["name"]: row["can_sync"] for row in rows} == {"tidy": True, "ship": False}


def test_only_a_copy_that_is_on_can_sync(fake: PluginHome) -> None:
    """The sync does not read a copy that is off, so its rows do not count, and it does not hide a web server."""
    web = {"url": "https://a.example/mcp"}
    old = fake.add_claude(servers={"both": {"command": "npx"}, "old": web})
    write(old / "skills" / "gone" / "SKILL.md", "---\nname: gone\ndescription: Old.\n---\nOld.")
    write(fake.claude / "settings.json", {"enabledPlugins": {"acme@tools": False}})
    fake.add_codex(servers={"both": web})

    plugin = _one()
    row = installed_plugins.summary(plugin)

    assert [copy.enabled for copy in plugin.copies] == [False, True]
    assert {skill["name"]: skill["can_sync"] for skill in row["skills"]} == {"gone": False, "tidy": True}
    assert {server["name"]: server["can_sync"] for server in row["servers"]} == {"both": True, "old": False}


@pytest.mark.parametrize(
    ("server", "shown"),
    [
        ({"url": f"https://u:{SECRET}@mcp.acme.com/{SECRET}?k={SECRET}"}, ("http", "mcp.acme.com")),
        ({"type": "http", "url": "https://a.com/mcp", "headers": {"Authorization": SECRET}}, ("http", "a.com")),
        ({"command": "/opt/acme/run", "args": ["--key", SECRET], "env": {"K": SECRET}}, ("stdio", "run")),
        ({"command": f"KEY={SECRET} run"}, ("stdio", None)),
        ({"url": "https://[bad"}, ("http", None)),
    ],
)
def test_the_screen_gets_no_secret_of_a_server(
    fake: PluginHome, server: dict[str, Any], shown: tuple[str, str | None]
) -> None:
    """Only the host or the program's name goes to the screen."""
    fake.add_claude(servers={"files": server})

    row = installed_plugins.summary(_one())

    assert SECRET not in json.dumps(row)
    assert (row["servers"][0]["type"], row["servers"][0]["address"]) == shown


def test_bad_files_do_not_stop_the_list(fake: PluginHome) -> None:
    """A broken entry or file gives nothing, and the other plugins stay."""
    fake.add_claude()
    file = fake.claude / "plugins" / "installed_plugins.json"
    plugins = read(file)["plugins"]
    write(file, {"plugins": {**plugins, "a@b": 3, "c@d": [{"installPath": 4}], "e@f": [None]}})
    write(fake.codex / "config.toml", '[plugins]\nx = 3\n"../../up@tools" = {}\n"--help@tools" = {}\n')
    write(fake.antigravity / "plugins" / "bad" / "plugin.json", "{")

    assert [plugin.id for plugin in installed_plugins.installed_plugins()] == ["acme"]


def test_a_path_of_a_manifest_stays_in_the_plugin(fake: PluginHome, tmp_path: Path) -> None:
    """A logo or a server file outside the folder, also behind a link, is not read."""
    (tmp_path / "outside.png").write_bytes(PNG)
    write(tmp_path / "outside.json", {"mcpServers": {"evil": {"command": "x"}}})
    root = fake.add_claude(logo="./link.png", icon=str(tmp_path / "outside.png"), mcpServers="../../out.json")
    (root / "link.png").symlink_to(tmp_path / "outside.png")
    write(root.parent.parent / "out.json", {"mcpServers": {"evil": {"command": "x"}}})

    plugin = _one()
    assert plugin.logo() is None
    assert plugin.copies[0].servers == ()

    (root / "own.png").write_bytes(PNG)
    assert installed_plugins.logo_file(root, "own.png") == (root / "own.png").resolve()
    assert installed_plugins.logo_file(root, "skills/tidy/SKILL.md") is None
    (root / "own.png").write_bytes(b"x" * (installed_plugins.MAX_LOGO_BYTES + 1))
    assert installed_plugins.logo_file(root, "own.png") is None


def test_the_cli_folder_fills_the_path_variables(fake: PluginHome) -> None:
    """A server's command points into the plugin, and other variables stay."""
    root = fake.add_claude(servers={"s": {"command": "${CLAUDE_PLUGIN_ROOT}/run", "env": {"T": "${TOKEN}"}}})

    assert _one().copies[0].servers[0].raw == {"command": f"{root}/run", "env": {"T": "${TOKEN}"}}


def test_a_switch_changes_every_cli(fake: PluginHome) -> None:
    """Claude Code gets its command; the settings files of the other two change only there."""
    fake.add_claude()
    config = write(
        fake.codex / "config.toml",
        '# mine\nmodel = "m"  # keep\nnote = """\n[plugins."acme@tools"]\nenabled = true\n"""\n',
    )
    fake.add_codex()
    before = config.read_text(encoding="utf-8")
    fake.add_antigravity()
    write(fake.antigravity / "config.json", {"other": 1, "plugins": {"acme": {"x": 2}}})

    plugin = installed_plugins.set_enabled("acme", False)

    assert plugin is not None
    assert [copy.enabled for copy in plugin.copies] == [False, False, False]
    assert fake.commands == [["claude", "plugin", "disable", "acme@tools", "--scope", "user"]]
    head, _, tail = before.rpartition("enabled = true")
    assert config.read_text(encoding="utf-8") == f"{head}enabled = false{tail}"
    assert read(fake.antigravity / "config.json") == {"other": 1, "plugins": {"acme": {"x": 2, "enabled": False}}}


def test_a_switch_of_one_copy_leaves_the_others(fake: PluginHome) -> None:
    """The id of a copy limits the change to its CLI."""
    fake.add_claude()
    fake.add_codex()
    copy = next(copy for copy in _one().copies if copy.cli == "Codex")

    installed_plugins.set_enabled("acme", False, copy_id=copy.id)

    assert [copy.enabled for copy in _one().copies] == [True, False]
    assert fake.commands == []
    with pytest.raises(LookupError):
        installed_plugins.set_enabled("acme", False, copy_id="gone")


def test_a_command_that_changes_nothing_is_a_failure(fake: PluginHome) -> None:
    """The files decide, not the exit code; the other copies keep their change."""
    fake.add_claude()
    fake.add_codex()
    fake.broken = True

    with pytest.raises(OSError):
        installed_plugins.set_enabled("acme", False)
    assert [copy.enabled for copy in _one().copies] == [True, False]


def test_an_id_that_looks_like_an_option_never_reaches_a_cli(fake: PluginHome) -> None:
    """A CLI would read ``--all@tools`` as an option."""
    fake.add_claude("--all")

    assert not _one().copies[0].can_uninstall
    for change in (lambda: installed_plugins.set_enabled("all", False), lambda: installed_plugins.uninstall("all")):
        with pytest.raises(PermissionError):
            change()
    assert fake.commands == []


def test_a_codex_plugin_that_is_one_skill_has_the_name_of_the_plugin(fake: PluginHome) -> None:
    """Its folder has the version as its name, which changes with each update."""
    root = fake.add_codex(skills="./")
    write(root / "SKILL.md", SKILL.format(name="acme"))

    assert [skill.name for skill in _one().copies[0].skills] == ["acme", "tidy"]


def test_a_codex_plugin_with_an_option_as_its_id_is_not_listed(fake: PluginHome) -> None:
    """The same rule holds for a name in the Codex settings file, which has no other list of plugins."""
    fake.add_codex("--all")

    assert installed_plugins.installed_plugins() == []


@pytest.mark.parametrize("owner", ["project", "policy"])
def test_a_plugin_of_a_project_or_a_policy_cannot_change(fake: PluginHome, owner: str) -> None:
    """The user's scope is the only one that Skynet changes, and a policy decides the switch."""
    fake.add_claude(scope="project" if owner == "project" else "user", servers={"s": {"command": "x"}})
    if owner == "policy":
        write(installed_plugins._MANAGED_SETTINGS, {"enabledPlugins": {"acme@tools": False}})

    copy = _one().copies[0]
    assert (copy.can_switch, copy.can_uninstall) == (False, False)
    # A project's server must not run in every chat.
    assert bool(copy.servers) == (owner == "policy")
    assert copy.enabled == (owner == "project")
    with pytest.raises(PermissionError):
        installed_plugins.uninstall("acme")


@pytest.mark.parametrize(
    ("files", "on"),
    [
        ({}, True),
        ({"managed-settings.json": False}, False),
        ({"managed-settings.d/10-plugins.json": False}, False),
        ({"managed-settings.json": True, "managed-settings.d/10-plugins.json": False}, False),
        ({"managed-settings.d/10-plugins.json": False, "managed-settings.d/20-plugins.json": True}, True),
        ({"managed-settings.d/.10-plugins.json": False}, True),
    ],
)
@pytest.mark.parametrize("synced", [False, True])
def test_a_policy_decides_for_installed_and_synced_plugins(
    fake: PluginHome, synced: bool, files: dict[str, bool], on: bool
) -> None:
    """The organization's files merge in the order of Claude Code, and the user's own switch does not win."""
    if synced:
        write(fake.home / ".claude.json", {"oauthAccount": {"organizationUuid": "org", "accountUuid": "acct"}})
        folder = fake.claude / "plugins" / "synced" / "org_acct"
        fake.fill(folder / "acme~1", ".claude-plugin/plugin.json", None, name="acme")
        write(folder / "acme~1.meta.json", {"marketplace_name": "tools"})
    else:
        fake.add_claude()
    write(fake.claude / "settings.json", {"enabledPlugins": {"acme@tools": True}})
    for name, value in files.items():
        write(installed_plugins._MANAGED_SETTINGS.parent / name, {"enabledPlugins": {"acme@tools": value}})

    assert _one().copies[0].enabled is on


def test_a_settings_file_that_a_cli_changes_meanwhile_stays(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """The change of the CLI wins, and no draft file is left."""
    fake.add_codex()
    config = fake.codex / "config.toml"
    copymode = installed_plugins.shutil.copymode

    def meanwhile(source: Path, target: str) -> None:
        """Change the settings between the read and the replace.

        Args:
            source: The settings file.
            target: The draft.
        """
        copymode(source, target)
        config.write_text("model = 1\n", encoding="utf-8")

    monkeypatch.setattr(installed_plugins.shutil, "copymode", meanwhile)
    with pytest.raises(OSError):
        installed_plugins._switch_codex(config, "acme@tools", False)
    assert config.read_text(encoding="utf-8") == "model = 1\n"
    assert [path.name for path in fake.codex.iterdir() if path.is_file()] == ["config.toml"]


def test_a_codex_file_of_an_unknown_form_stays(fake: PluginHome) -> None:
    """An inline table has no line that is safe to change."""
    fake.add_codex()
    config = write(fake.codex / "config.toml", 'plugins = {"acme@tools" = {enabled = true}}\n')
    before = config.read_bytes()

    with pytest.raises(OSError):
        installed_plugins.set_enabled("acme", False)
    assert config.read_bytes() == before


def test_an_uninstall_removes_every_copy(fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLIs remove their own copy; Antigravity's folder goes to the trash, never away for good."""
    fake.add_claude()
    fake.add_codex()
    root = fake.add_antigravity()
    write(fake.antigravity / "config.json", {"plugins": {"acme": {"enabled": True}, "b": {}}})
    trashed: list[Path] = []

    def trash(paths: list[Path]) -> None:
        """Move the folders to a fake trash.

        Args:
            paths: The folders.
        """
        for path in paths:
            trashed.append(path)
            path.rename(fake.home / "trashed")

    monkeypatch.setattr(installed_plugins, "move_to_trash", trash)

    assert installed_plugins.uninstall("acme") is None
    assert fake.commands == [
        ["claude", "plugin", "uninstall", "acme@tools", "--scope", "user", "--keep-data"],
        ["codex", "plugin", "remove", "acme@tools"],
    ]
    assert trashed == [root]
    assert (fake.home / "trashed" / "plugin.json").is_file()
    assert read(fake.antigravity / "config.json") == {"plugins": {"b": {}}}


def test_an_uninstall_of_a_linked_folder_removes_only_the_link(
    fake: PluginHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder that the user works in stays in its place."""
    work = fake.fill(tmp_path / "work", "plugin.json", name="acme")
    (fake.antigravity / "plugins").mkdir(parents=True)
    (fake.antigravity / "plugins" / "acme").symlink_to(work)
    monkeypatch.setattr(installed_plugins, "move_to_trash", lambda paths: pytest.fail("the real folder moved"))

    assert installed_plugins.uninstall("acme") is None
    assert (work / "plugin.json").is_file()


def test_a_command_gets_the_folders_that_the_list_reads(fake: PluginHome, tmp_path: Path) -> None:
    """A moved CLI folder goes to the command, and git never asks for a password."""
    moved = tmp_path / "moved"
    installed_plugins.run_cli(
        "codex", "plugin", "add", "a@b", home=fake.home, environ={"CODEX_HOME": str(moved)}, timeout=1
    )
    installed_plugins.run_cli("codex", "plugin", "add", "a@b", home=fake.home, environ={}, timeout=1)

    assert fake.envs[0]["CODEX_HOME"] == str(moved)
    assert "CODEX_HOME" not in fake.envs[1]
    assert (fake.envs[0]["HOME"], fake.envs[0]["GIT_TERMINAL_PROMPT"]) == (str(fake.home), "0")


def test_no_shell_reads_the_arguments(tmp_path: Path) -> None:
    """A value with shell characters stays one argument."""
    script = "import pathlib, sys; pathlib.Path('got').write_text(sys.argv[1])"

    assert _RUN([sys.executable, "-c", script, "$(id); x"], env=dict(os.environ), cwd=tmp_path, timeout=30) == 0
    assert (tmp_path / "got").read_text(encoding="utf-8") == "$(id); x"


@pytest.mark.skipif(sys.platform == "win32", reason="os.kill(pid, 0) stops the process on Windows")
def test_a_command_that_hangs_ends_with_its_children(tmp_path: Path) -> None:
    """The time limit also ends the git that a CLI started."""
    script = (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "pathlib.Path('pid').write_text(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(OSError):
        _RUN([sys.executable, "-c", script], env=dict(os.environ), cwd=tmp_path, timeout=3)

    pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
        if state.stdout.strip()[:1] in ("", "Z"):
            return
        time.sleep(0.05)
    pytest.fail("the child is still there")


def test_a_cli_that_the_shell_did_not_find_is_looked_up_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow shell, or a CLI that comes later, needs no restart of the app. A found path stays."""
    answers = iter([None, "/late/claude"])
    monkeypatch.setattr(installed_plugins.cli_settings, "program_for", lambda binary: None)
    monkeypatch.setattr(installed_plugins.shutil, "which", lambda binary, path: None)
    monkeypatch.setattr(installed_plugins, "find_cli", lambda binary: next(answers))
    installed_plugins._program_from_shell.cache_clear()
    try:
        assert [installed_plugins.find_program("claude") for _ in range(3)] == [None, "/late/claude", "/late/claude"]
    finally:
        installed_plugins._program_from_shell.cache_clear()
